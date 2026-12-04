"""Every request's checks, in one ordered middleware (docs/ARCHITECTURE.md). In this order:

1. **our names** — a request must use a name of this server (access.known_host, against DNS rebinding);
2. **the first account** — a lab server can't be used before its first account (an admin) exists;
3. **signed in** — once the lab has accounts, every page and request needs a signed-in person (access.PUBLIC lists the
   exceptions); who it is comes from the account;
4. **not too large** — an upload larger than the lab allows is refused before it is read;
5. **the setup code** — until the server is set up, a change needs its setup code (setupcode.py);
6. **to the setup page** — a server not set up yet leads its pages to /setup;
7. **the person's settings** — the browser's cookies (prefs.current_prefs);
8. **from our pages** — a change must come from this server's own pages (access.same_site), and an unsafe /api/
   request must be JSON or multipart, or carry ``X-MP: 1`` (set by MP.api), so a plain HTML form elsewhere can't post;
9. on a client: **its own window** (the launch secret), **its person** (the one it was paired as) and **paired first**
   (nothing but the Lab server page until it is).

Then the safety headers go on every answer (serving.add_headers). Steps 2, 5 and 6 are the lab's server's; step 9 a
client's (mister_plis/role.py).
"""

from __future__ import annotations

import hmac
import os
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from .. import access, labsetup, role, serving, setupcode
from .. import accounts as accounts_mod
from .. import prefs as prefs_mod
from ..config import settings
from ..i18n import tr
from ..prefs import current_prefs, from_cookies
from ..services import svc

LAUNCH_COOKIE = "mp_launch"

# A server that isn't set up yet: its pages lead to the setup page. The API, files and the
# setup page itself don't, and "Skip for now" there lets the app run as it is.
NOT_LED_TO_SETUP = ("/api/", "/static/", "/m/", "/i18n/", "/vendor/", "/setup", "/favicon", "/manifest.webmanifest",
                    "/sw.js", "/offline", "/login")
# A server that isn't set up yet: a change needs its setup code (setupcode.py) — except the code itself
NO_SETUP_CODE = ("/api/setup/code", "/api/accounts/first")  # the first account checks the code itself
# What a client that isn't paired yet may reach: the Lab server page, the files it loads, and what pairing and the
# client app need
BEFORE_PAIRING = ("/sync", "/static/", "/i18n/", "/vendor/", "/favicon", "/manifest.webmanifest", "/sw.js",
                  "/api/version", "/api/client/status", "/api/client/discover", "/api/client/pair", "/api/client/quit")
# …and, once a client was paired and stopped syncing, what stays readable: its jobs on this computer (not new runs)
READABLE_AFTER_UNPAIRING = ("/jobs", "/job/", "/tool/", "/api/jobs", "/api/tools", "/api/uploads/", "/api/client/")
BODY_TYPES = ("application/json", "multipart/form-data")


def too_large(limit: int) -> JSONResponse:
    return JSONResponse({"error": tr("The file is larger than {mb} MB, the most this lab allows (Settings → Jobs & backup).",
                                     mb=limit // (1024 * 1024))}, status_code=413)


def plain_form(request: Request) -> bool:
    """An unsafe /api/ request that a plain HTML form on another site could send: neither JSON nor multipart (a form
    can't send JSON), and without the header only the app's own scripts set."""
    if request.method not in access.UNSAFE or not request.url.path.startswith("/api/"):
        return False
    h = request.headers
    if not ("origin" in h or "sec-fetch-site" in h or h.get("user-agent", "").startswith("Mozilla/")):
        return False  # not a browser (curl, the command line, the client app): no form of another site
    if request.url.path.startswith(access.DEVICE_ROUTES) or request.headers.get("x-mp") == "1":
        return False  # a client's sync carries its token (no browser), and the app's own pages say who they are
    kind = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    return kind not in BODY_TYPES


def install(app) -> None:
    """Add the one middleware to ``app``. Whether it is the app on one person's computer (a client, or standalone) is
    fixed now (the role when the app is built)."""
    client = role.own_computer()
    paired = role.is_client()  # only a client is paired with a lab's server first

    @app.middleware("http")
    async def pipeline(request: Request, call_next):
        resets: list = []
        try:
            response = await _checks(request, call_next, client, resets, paired)
        finally:
            for var, token in reversed(resets):
                var.reset(token)
        docs = request.url.path.startswith("/api/docs")  # FastAPI's reference page (api_docs = 1): scripts from a CDN
        from .. import fileorigin

        serving.add_headers(response.headers, https=request.url.scheme == "https",
                            policy=serving.FRAME_POLICY if docs else serving.page_policy(fileorigin.origin_for(request)))
        return response


def _set(resets: list, var, value) -> None:
    resets.append((var, var.set(value)))


async def _checks(request: Request, call_next, client: bool, resets: list, paired: bool = True):
    path = request.url.path
    # 1. our names
    name = access.unknown_host(request)
    if name is not None:
        port = request.url.port or settings.port
        message = tr("This server doesn't answer to the name “{name}”. Open it by its IP address instead. A name only "
                     "a proxy gives it goes into server_names in its config.toml (port {port}).", name=name, port=port)
        if path.startswith("/api/"):
            return JSONResponse({"error": message}, status_code=400)
        return Response(message, status_code=400, media_type="text/plain; charset=utf-8")
    asks_page = request.method == "GET" and not path.startswith("/api/")
    there = path + (f"?{request.url.query}" if request.url.query else "")
    # 2. the first account (a lab server)
    if not client and access.first_account_needed() and not path.startswith(access.BEFORE_FIRST_ACCOUNT) \
            and not access.is_module_file(path):
        message = tr("This server has no account yet. Its admin makes the first one: open the server's address in a browser.")
        if path.startswith("/api/sync/"):  # a client: not "unpaired" (401), only not yet
            return JSONResponse({"error": message, "first_account": True}, status_code=403)
        if asks_page:
            return RedirectResponse(f"/login?next={quote(there)}", status_code=303)
        return JSONResponse({"error": message, "first_account": True, "sign_in": True}, status_code=401)
    # 3. signed in (once the lab has accounts)
    if not client and svc.lab_accounts.any():
        acct = svc.lab_accounts.session(request.cookies.get(accounts_mod.COOKIE, ""))
        if acct is not None:
            request.scope["mp_person"] = access.Person(acct["name"], acct["role"], True, acct.get("id", ""))
        _set(resets, prefs_mod.signed_in_name, acct["name"] if acct else "")
        _set(resets, prefs_mod.signed_in_account, acct.get("id", "") if acct else "")
        if not access.is_public(path):
            if acct is None:
                if asks_page:
                    return RedirectResponse(f"/login?next={quote(there)}", status_code=303)
                return JSONResponse({"error": tr("Sign in first."), "sign_in": True}, status_code=401)
            if acct.get("must_change") and path != "/api/account/password":
                if asks_page:
                    return RedirectResponse("/login?change=1", status_code=303)
                return JSONResponse({"error": tr("Choose your own password first."), "change_password": True}, status_code=403)
    # 4. not too large: refused before it is read (it would fill the disk on its way in); /api/uploads checks again
    if request.method == "POST" and path == "/api/uploads":
        limit = svc.backups.max_upload_bytes()
        try:
            length = int(request.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length > limit + 1024 * 1024:  # the form around the file
            return too_large(limit)
    if not client:
        # 5. the setup code: whoever changes something must have it, or be on the server's own computer
        if request.method in access.UNSAFE and not path.startswith(NO_SETUP_CODE) and setupcode.needed(request):
            return JSONResponse({"error": tr("This server isn't set up yet. Enter its setup code on the setup page first."),
                                 "setup_code": True}, status_code=403)
        # 6. to the setup page
        if request.method == "GET" and not path.startswith(NOT_LED_TO_SETUP) and labsetup.is_new():
            return RedirectResponse("/setup", status_code=307)
    # 7. the person's settings, from the browser's cookies (a client's person is set first: their name is the account's;
    # standalone has no account: the name on Settings → You)
    if client and paired:
        person = svc.sync_client.state()["person"] if svc.sync_client is not None else {}
        _set(resets, prefs_mod.signed_in_name, person.get("name") or None)
        _set(resets, prefs_mod.signed_in_account, person.get("account", ""))
    _set(resets, current_prefs, from_cookies(request.cookies))
    # 8. from our pages only
    if not access.same_site(request) or plain_form(request):
        return JSONResponse({"error": tr("This request came from another web site, so it was refused.")}, status_code=403)
    # 9. the app on one person's computer: its own window; a client is paired first
    if client:
        refused = _launched_here(request)
        if refused is not None:
            return refused
    if client and paired:
        refused = _paired_first(request)
        if refused is not None:
            return refused
    return await call_next(request)


def _launched_here(request: Request):
    """On a client, only the client app's own window may use the app: it is started with a
    secret (MISTER_PLIS_LAUNCH_SECRET), which the window brings once in its address (?launch=…) and then as a cookie,
    and the client app itself as a header (X-MP-Launch). Another program or user of the same computer has neither."""
    secret = os.environ.get("MISTER_PLIS_LAUNCH_SECRET", "")
    if not secret or request.url.path == "/api/version":
        return None
    given = request.query_params.get("launch")
    if given is not None and hmac.compare_digest(given, secret):
        r = RedirectResponse(request.url.remove_query_params("launch").path or "/", status_code=303)
        r.set_cookie(LAUNCH_COOKIE, secret, httponly=True, samesite="lax", path="/")  # lax: the window comes from the app's own page
        return r
    have = request.cookies.get(LAUNCH_COOKIE) or request.headers.get("x-mp-launch") or ""
    if not hmac.compare_digest(have, secret):
        return Response(tr("Open MISTER PLIS from its own app."), status_code=403, media_type="text/plain; charset=utf-8")
    return None


def _paired_first(request: Request):
    """On a client: nothing but the Lab server page — the lab server's address and the person's sign-in — until the
    client is paired, from its first start on, so every job is theirs from the first one; afterwards the client works
    offline too. A client that stopped syncing keeps its jobs readable (nothing new runs until it is paired again).
    A page leads to /sync; any other request is refused."""
    path = request.url.path
    sc = svc.sync_client
    if sc is None or path.startswith(BEFORE_PAIRING) or access.is_module_file(path) or sc.paired:
        return None
    if sc.was_paired() and (path == "/" or path.startswith(READABLE_AFTER_UNPAIRING)) \
            and (request.method == "GET" or path.startswith("/api/client/")):
        return None  # its jobs, read-only
    if request.method == "GET" and not path.startswith("/api/"):
        return RedirectResponse("/sync", status_code=303)
    return JSONResponse({"error": tr("Connect to the lab's server first: its address, your name and your password."),
                         "pair": True}, status_code=409)
