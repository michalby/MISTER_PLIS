"""Signing in, the lab's accounts and People (accounts.py; Settings → People, Settings → You). The lab's server's only:
a client has no accounts of its own (its person is the one it was paired as)."""

from __future__ import annotations

import asyncio
import re

from fastapi import APIRouter, Body, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from .. import access, setupcode
from .. import accounts as accounts_mod
from ..errors import ToolError
from ..i18n import LANGS, tr
from ..prefs import from_cookies
from ..services import svc
from ..web.render import asset_version, templates
from . import PUBLIC, SETTINGS, WORK

router = APIRouter()


def _session_cookie(response: Response, request: Request, token: str, remember: bool = True) -> None:
    """The session's cookie: kept for IDLE_DAYS ("Remember me"), or only until the browser is closed."""
    response.set_cookie(accounts_mod.COOKIE, token, max_age=accounts_mod.IDLE_DAYS * 86400 if remember else None,
                        httponly=True, samesite="lax", secure=request.url.scheme == "https", path="/")


_UNSAFE_NEXT = re.compile(r"[\x00-\x20\x7f\\]")  # control characters, whitespace (a tab: "/\t/evil.example") and "\"


def next_page(text: str) -> str:
    """Where to go after signing in: a page of this server only (never another site: //evil.example, /\\t/evil…)."""
    text = str(text or "")
    if not text.startswith("/") or text.startswith("//") or _UNSAFE_NEXT.search(text):
        return "/"
    return text


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/", change: int = 0):
    """The sign-in page (and, after an admin reset the password, the page to choose one's own). On a server without
    an account yet, the page that makes the first one, an admin (access.first_account_needed)."""
    first = access.first_account_needed()
    if not svc.lab_accounts.any() and not first:
        return RedirectResponse("/", status_code=303)
    person = access.current(request)
    if person.signed_in and not change:
        return RedirectResponse(next_page(next), status_code=303)
    return templates.TemplateResponse(request, "login.html", {
        "prefs": from_cookies(request.cookies), "langs": LANGS, "lab_name": svc.lab_name, "next": next_page(next),
        "change": bool(change and person.signed_in), "name": person.name, "first": first,
        "first_needs_code": first and not setupcode.from_this_computer(request), "asset_v": asset_version()})


@router.post("/api/login", dependencies=PUBLIC)
async def api_login(request: Request, body: dict = Body(default={})):
    name, password = str(body.get("name") or ""), str(body.get("password") or "")
    remember = bool(body.get("remember"))
    ip = access.where(request)
    outcome, acct = await accounts_mod.checked_sign_in(svc.sign_in_throttle, svc.lab_accounts, ip, name, password)
    if outcome == "refused":
        svc.lab_accounts.audit(name, "sign-in refused: too many tries", ip)
        return JSONResponse({"error": tr("Too many wrong passwords. Try again in {minutes} min, or ask an admin to reset the password.",
                                    minutes=max(1, int(-(-acct // 60))))},
                            status_code=429)
    if acct is None:
        svc.lab_accounts.audit(name, "sign-in failed", ip)
        return JSONResponse({"error": tr("Wrong name or password.")}, status_code=401)
    svc.lab_accounts.signed_in(acct["name"])
    svc.lab_accounts.audit(acct["name"], "signed in", ip)
    r = JSONResponse({"ok": True, "name": acct["name"], "change": bool(acct.get("must_change"))})
    _session_cookie(r, request, svc.lab_accounts.start_session(acct["name"], remember), remember)
    return r


@router.post("/api/logout", dependencies=PUBLIC)
def api_logout(request: Request, body: dict = Body(default={})):
    """Sign out this browser (``everywhere``: every browser this person is signed in on)."""
    token = request.cookies.get(accounts_mod.COOKIE, "")
    person = access.current(request)
    if body.get("everywhere") and person.signed_in:
        svc.lab_accounts.end_sessions(person.name)
    elif token:
        svc.lab_accounts.end_session(token)
    if person.signed_in:
        svc.lab_accounts.audit(person.name, "signed out" + (" everywhere" if body.get("everywhere") else ""), access.where(request))
    r = JSONResponse({"ok": True})
    r.delete_cookie(accounts_mod.COOKIE, path="/")
    return r


@router.get("/api/account")
def api_account(request: Request):
    """Who is signed in here, and whether the lab has accounts at all."""
    person = access.current(request)
    return {"mode": access.mode(), "name": person.name, "role": person.role, "signed_in": person.signed_in}


WRONG_OLD = "That isn't your current password."


@router.post("/api/account/password", dependencies=WORK)
async def api_account_password(request: Request, body: dict = Body(default={})):
    """One's own new password (with the current one; not after an admin's reset, which the sign-in just used)."""
    person = access.current(request)
    if not person.signed_in:
        return JSONResponse({"error": tr("Sign in first.")}, status_code=401)
    acct = svc.lab_accounts.get(person.name) or {}
    old = None if acct.get("must_change") else str(body.get("old") or "")
    # the current password is checked like a sign-in's: a session left open mustn't let anyone guess it
    keys = accounts_mod.sign_in_keys(access.where(request), person.name)
    if old is not None and svc.sign_in_throttle.begin(*keys) is None:
        return JSONResponse({"error": tr("Too many wrong passwords. Try again in {minutes} min, or ask an admin to reset the password.",
                                         minutes=max(1, int(-(-svc.sign_in_throttle.wait_left(*keys) // 60))))}, status_code=429)
    ok = False
    try:
        await asyncio.to_thread(svc.lab_accounts.set_password, person.name, str(body.get("new") or ""), old,
                                request.cookies.get(accounts_mod.COOKIE, ""))
        ok = True
    except ToolError as e:
        ok = str(e) != WRONG_OLD  # a new password that isn't good enough is no guess
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    finally:
        if old is not None:
            svc.sign_in_throttle.end(*keys, ok)
    return {"ok": True}


def _accounts_info(request: Request) -> dict:
    taken = {a["name"].casefold() for a in svc.lab_accounts.list()}
    return {"mode": access.mode(), "accounts": svc.lab_accounts.list(), "me": access.current(request).name,
            "people": [n for n in svc.people_names() if n.casefold() not in taken],
            "first_needs_code": not svc.lab_accounts.any() and not setupcode.from_this_computer(request)}


@router.get("/api/accounts", dependencies=SETTINGS)
def api_accounts(request: Request):
    return _accounts_info(request)


@router.post("/api/accounts/first", dependencies=SETTINGS)
async def api_accounts_first(request: Request, body: dict = Body(default={})):
    """The lab's first account, an admin — which turns sign-in on. Needs the server's setup code, or being on the
    server's own computer (setupcode.py): otherwise anyone on the network could make themselves the lab's admin."""
    if svc.lab_accounts.any():
        return JSONResponse({"error": tr("The lab has accounts already: an admin adds the next ones.")}, status_code=409)
    if not setupcode.from_this_computer(request) and not setupcode.matches(str(body.get("code") or "")):
        await asyncio.sleep(1)
        return JSONResponse({"error": tr("That isn't this server's setup code.")}, status_code=403)
    if str(body.get("password") or "") != str(body.get("repeat") or ""):
        return JSONResponse({"error": tr("The two passwords differ.")}, status_code=422)
    try:
        await asyncio.to_thread(svc.lab_accounts.create, str(body.get("name") or ""), "admin", str(body.get("password") or ""),
                                "the first account")
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    acct = svc.lab_accounts.get(str(body.get("name") or ""))
    setupcode.forget()
    svc.lab_accounts.signed_in(acct["name"])
    svc.lab_accounts.audit(acct["name"], "turned sign-in on (the first account)", access.where(request))
    r = JSONResponse({"ok": True, "name": acct["name"]})
    remember = bool(body.get("remember", True))
    _session_cookie(r, request, svc.lab_accounts.start_session(acct["name"], remember), remember)
    return r


@router.post("/api/accounts", dependencies=SETTINGS)
async def api_accounts_add(request: Request, body: dict = Body(default={})):
    """A new account, with a temporary password (shown once): its person chooses their own when they first sign in."""
    if not svc.lab_accounts.any():
        return JSONResponse({"error": tr("Make the first account (yours, an admin) first.")}, status_code=409)
    asked = " ".join(str(body.get("name") or "").split())
    if asked and svc.merged_people.canonical(asked).casefold() != asked.casefold():
        return JSONResponse({"error": tr("That name was merged into {name}: use that name, or attach it to that person's account.",
                                         name=svc.merged_people.canonical(asked))}, status_code=422)
    try:
        password = await asyncio.to_thread(svc.lab_accounts.create, str(body.get("name") or ""), str(body.get("role") or "member"),
                                           None, access.current(request).name)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return {**_accounts_info(request), "password": password}


@router.post("/api/accounts/role", dependencies=SETTINGS)
def api_accounts_role(request: Request, body: dict = Body(default={})):
    try:
        svc.lab_accounts.set_role(str(body.get("name") or ""), str(body.get("role") or ""), access.current(request).name)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return _accounts_info(request)


@router.post("/api/accounts/reset", dependencies=SETTINGS)
def api_accounts_reset(request: Request, body: dict = Body(default={})):
    """A temporary password for someone who forgot theirs (shown once); they choose their own when they sign in. Their
    paired computers are removed (accounts.on_password_changed): they sign in on them again."""
    try:
        password = svc.lab_accounts.reset_password(str(body.get("name") or ""), access.current(request).name)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return {**_accounts_info(request), "password": password}


def _attach(request: Request, name: str, earlier: str):
    """Attach a name used before there were accounts to an account: what was under it moves to the account."""
    earlier = " ".join(str(earlier or "").split())
    known = {p["name"].casefold() for p in svc.people()}
    if earlier.casefold() not in known:
        return JSONResponse({"error": tr("Nobody added anything under that name: choose one of the names on the People list.")},
                            status_code=422)
    try:
        acct = svc.lab_accounts.add_name(name, earlier, access.current(request).name)
        old, into = svc.merged_people.merge(earlier, acct["name"], by=access.current(request).name)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return {**_accounts_info(request), "moved": svc.rename_person(old, into), "people": svc.people(), "from": old, "into": into}


@router.post("/api/accounts/attach", dependencies=SETTINGS)
def api_accounts_attach(request: Request, body: dict = Body(default={})):
    """A name its person used before (``earlier``) becomes the account's: their jobs, feedback and kept results move."""
    return _attach(request, str(body.get("name") or ""), str(body.get("earlier") or ""))


@router.post("/api/accounts/rename", dependencies=SETTINGS)
def api_accounts_rename(request: Request, body: dict = Body(default={})):
    """An account's new name: everything under the old one moves with it (its id stays)."""
    acct = svc.lab_accounts.get(str(body.get("name") or ""))
    if acct is None:
        return JSONResponse({"error": tr("There is no such account.")}, status_code=422)
    new = " ".join(str(body.get("new") or "").split())
    if new.casefold() != acct["name"].casefold() and new.casefold() in {p["name"].casefold() for p in svc.people()} \
            and svc.lab_accounts.get(new) is None:
        return JSONResponse({"error": tr("Someone's results are under that name already: attach it to the account instead.")},
                            status_code=422)
    other = svc.lab_accounts.get(new)
    if other is not None and other["id"] != acct["id"]:
        return JSONResponse({"error": tr("There is an account with that name already.")}, status_code=422)
    old, by = acct["name"], access.current(request).name
    try:
        accounts_mod.clean_name(new)
        if new == old:
            return _accounts_info(request)
        svc.merged_people.unmerge(new)  # the new name is in use (again): not read as another one
        if old.casefold() != new.casefold():
            svc.merged_people.merge(old, new, by=by)  # a browser or record still under the old name is read as the new
        svc.lab_accounts.rename(old, new, by)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return {**_accounts_info(request), "moved": svc.rename_person(old, new)}


@router.delete("/api/accounts", dependencies=SETTINGS)
def api_accounts_remove(request: Request, body: dict = Body(default={})):
    """Remove an account: its person can't sign in any more (nor sync a client); their results stay, under their name."""
    acct = svc.lab_accounts.get(str(body.get("name") or ""))
    try:
        svc.lab_accounts.remove(str(body.get("name") or ""), access.current(request).name)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    if acct and acct.get("id") and svc.sync_svc is not None:
        svc.sync_svc.devices.remove_account(account=acct["id"])
    return _accounts_info(request)


@router.get("/api/activity", dependencies=SETTINGS)
def api_activity(limit: int = 200):
    """The newest entries of the activity log: sign-ins, accounts, changes to the lab's settings, and changes to
    someone else's work (a job cancelled or renamed, a kept result deleted…)."""
    return {"entries": svc.lab_accounts.activity(max(1, min(limit, 2000)))}


# --- People: everyone who added anything --------------------------------------------------------------------------

@router.get("/api/people")
def api_people():
    return {"people": svc.people()}


@router.post("/api/people/merge", dependencies=SETTINGS)
def api_people_merge(request: Request, body: dict = Body(default={})):
    """Two names of one person → one: ``from`` goes, ``into`` stays (with all of ``from``'s jobs and feedback). An
    account's name never goes (rename the account instead); a name merged into an account's is attached to it."""
    if svc.lab_accounts.get(str(body.get("from") or "")) is not None:
        return JSONResponse({"error": tr("That is an account's name: rename the account instead (Settings → People → Accounts).")},
                            status_code=422)
    acct = svc.lab_accounts.get(svc.merged_people.canonical(str(body.get("into") or "")))
    if acct is not None:
        return _attach(request, acct["name"], str(body.get("from") or ""))
    try:
        old, into = svc.merged_people.merge(str(body.get("from") or ""), str(body.get("into") or ""),
                                            by=from_cookies(request.cookies)["name"])
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return {"from": old, "into": into, "moved": svc.rename_person(old, into), "people": svc.people()}
