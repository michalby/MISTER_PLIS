"""The pages both a server and a client have (home, a tool, the jobs, Settings, the guide), what the browser loads with
them, and the version (``/api/version``, the health check and the client app's contract: docs/CLIENT.md). The feedback
list is the lab's server's (:data:`feedback`); a client sends what is written there to it (:data:`feedback_client`)."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import markdown
from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from .. import __version__, access, labsetup, role, setupcode, updater
from ..config import ROOT
from ..errors import ToolError
from ..feedback import KINDS as FEEDBACK_KINDS
from ..i18n import LANGS, catalog, tr
from ..prefs import PREFS, from_cookies
from ..services import PKG, SHELL_APIS, shell_api_problem, svc
from ..web.render import page, templates
from . import SETTINGS, WORK

router = APIRouter()
feedback = APIRouter()  # the lab's feedback list: on its server only (role.can("feedback_store"))
feedback_client = APIRouter()  # …on a client, the button sends to it through the sync (role.can("sync_client"))


@router.get("/", response_class=HTMLResponse)
def home(request: Request):
    return page(request, "home.html")


@router.get("/tool/{tool_id}", response_class=HTMLResponse)
def tool_page(request: Request, tool_id: str):
    tool = svc.registry.get(tool_id)
    if not tool:
        job = svc.jobs.get(request.query_params.get("job", ""))
        if job is not None and job.tool_id == tool_id:  # its tool is gone (a tool source removed, say): read it anyway
            source = (job.record_dict().get("tool") or {}).get("source") or ""
            return page(request, "job.html", job_id=job.id, tool_name=svc.tool_name(job), source=source)
        return page(request, "notfound.html", message=tr("There is no tool “{id}”.", id=tool_id))
    # "<" escaped: the spec sits inside a <script> tag and holds text people typed (e.g. saved compound names)
    spec_json = json.dumps(svc.tool_spec(tool, translate=True), ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return page(request, "tool.html", tool=tool, spec_json=spec_json)


@router.get("/jobs", response_class=HTMLResponse)
def jobs_page(request: Request):
    return page(request, "jobs.html")


# The Settings page's tabs: (id, label, icon, order). The modules add their own (mister_plis/modules.py, SettingsTab);
# templates/settings/<id>.html draws each of these.
SETTINGS_TABS = [("you", "You", "user", 10), ("exports", "Exports & printing", "download", 20), ("tools", "Tools", "tool", 30),
                 ("jobs", "Jobs & backup", "folder", 40), ("people", "People", "user", 80), ("server", "Server & updates", "sync", 90)]
CLIENT_TABS = ("you", "exports")  # a client's own settings: the rest are the lab's, changed on its server


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, tab: str = ""):
    """One page, its tabs switched in the browser (#you, #tools…). ``?tab=`` picks the first tab shown when the
    address has no fragment (/system redirects here with ?tab=server, keeping an old #fragment of its own)."""
    tabs = [{"id": i, "label": label, "icon": ic, "order": o, "template": f"settings/{i}.html"} for i, label, ic, o in SETTINGS_TABS]
    tabs += [{**t, "template": "settings/module.html"} for t in svc.modules.settings_tabs()]
    if access.current(request).role != "admin":  # what only admins see: the server itself
        tabs = [t for t in tabs if t["id"] != "server"]
    if not role.can("lab_settings"):  # a client: only its own settings; the lab's are on the lab's server (CLIENT_PLAN §5)
        tabs = [t for t in tabs if t["id"] in CLIENT_TABS]
    tabs.sort(key=lambda t: t["order"])
    default = tab if any(t["id"] == tab for t in tabs) else tabs[0]["id"]
    lab = svc.lab
    extra = {}
    if role.is_server():
        from .system import reach

        extra = {"reach": reach(request), "first_needs_code": not svc.lab_accounts.any() and not setupcode.from_this_computer(request)}
    st = svc.sync_client.status() if svc.sync_client is not None and role.is_client() else {}
    return page(request, "settings.html", tabs=tabs, default_tab=default, pref_options=PREFS, lab=svc.backups.info(),
                label_printer=svc.printer.info(), results_dir=str(svc.jobs.root), retention_days=svc.keep_days()[0],
                setup_state={**lab.state(), "when": time.strftime("%Y-%m-%d %H:%M", time.localtime(lab.state()["at"] or 0))},
                instance_id=lab.state()["instance"].get("id", ""), account_mode=access.mode(),
                lab_server=st.get("server", ""), paired_person=st.get("person", ""), **extra)


@router.get("/system")
def system_page():
    """System & updates is a tab of Settings now. No fragment in the address, so an old /system#storage keeps its own."""
    return RedirectResponse("/settings?tab=server", status_code=307)


@router.get("/guide", response_class=HTMLResponse)
def guide_page(request: Request):
    """How to add a tool (docs/ADDING_TOOLS.md). On a client, the tools come from the lab's server: said first."""
    text = (ROOT / "docs" / "ADDING_TOOLS.md").read_text(encoding="utf-8")
    html = markdown.markdown(text, extensions=["tables", "fenced_code", "toc"])
    return page(request, "guide.html", content=html)


@router.get("/i18n/{language}.js")
def i18n_js(language: str):
    """The translations for the browser's own texts (MP.t), cached until the next version."""
    if language not in LANGS:
        raise HTTPException(404, tr("Unknown language"))
    body = "MP.i18n = " + json.dumps(catalog(language), ensure_ascii=False).replace("<", "\\u003c") + ";"
    return Response(body, media_type="application/javascript; charset=utf-8", headers={"Cache-Control": "public, max-age=604800"})


# --- the app on a home screen (a PWA: docs/DEPLOY_LINUX.md, "On a phone") ------------------------------------------
# Public (access.PUBLIC): a browser asks for the manifest without the person's sign-in. None of it is the lab's but its
# name, which the sign-in page shows too.

@router.get("/manifest.webmanifest")
def web_manifest():
    """What a phone or a computer needs to install MISTER PLIS as an app of its own (its name, icons, colours)."""
    lab = svc.lab_name
    icons = [{"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
             {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png"},
             {"src": "/static/icons/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
             {"src": "/static/favicon.svg", "sizes": "any", "type": "image/svg+xml"}]
    body = {"id": "/", "name": f"MISTER PLIS · {lab}" if lab else "MISTER PLIS", "short_name": "MISTER PLIS",
            "start_url": "/", "scope": "/", "display": "standalone", "background_color": "#f7f4ff",
            "theme_color": "#f7f4ff", "icons": icons}
    return Response(json.dumps(body, ensure_ascii=False), media_type="application/manifest+json",
                    headers={"Cache-Control": "no-cache"})


@router.get("/sw.js")
def service_worker():
    """The service worker (static/js/sw.js), from the server's root so that it may answer for every page."""
    return FileResponse(PKG / "static" / "js" / "sw.js", media_type="application/javascript; charset=utf-8",
                        headers={"Cache-Control": "no-cache"})


@router.get("/offline", response_class=HTMLResponse)
def offline_page(request: Request):
    """What the service worker keeps and shows when the server can't be reached: nothing of the lab's."""
    return templates.TemplateResponse(request, "offline.html", {"prefs": from_cookies(request.cookies)})


@router.get("/vendor/plotly.min.js")
def plotly_js():
    import plotly

    path = Path(plotly.__file__).parent / "package_data" / "plotly.min.js"
    return FileResponse(path, media_type="application/javascript", headers={"Cache-Control": "public, max-age=604800"})


@router.get("/api/version")
def api_version():
    """Ready (the client app waits for this), which version and commit run, the formats it writes, and the client app's
    contracts it speaks (``shell_api``, docs/CLIENT.md); ``shell_problem`` when the app that started it speaks another."""
    from ..formats import WRITES

    out = {"version": __version__, "commit": updater.RUNNING["commit"], "short": updater.RUNNING["short"],
           "started": updater.STARTED_AT, "instance_id": labsetup.read_state().get("instance", {}).get("id", ""),
           "formats": WRITES, "shell_api": SHELL_APIS}
    problem = shell_api_problem()
    if problem:
        out["shell_problem"] = problem
    return out


@router.get("/api/client/status")
def api_client_status():
    """The client app's status line (its tray icon; docs/CLIENT.md). On the lab's server: only its role."""
    if not role.can("sync_client") or svc.sync_client is None:
        return {"role": role.ROLE}
    out = {"role": "client", **svc.sync_client.status()}
    problem = shell_api_problem()
    if problem:
        out["shell_problem"] = problem
    return out


# --- feedback (the button in the top bar; listed on /feedback): the lab's server's ---------------------------------

@feedback.get("/feedback", response_class=HTMLResponse)
def feedback_page(request: Request):
    return page(request, "feedback.html")


@feedback.get("/api/feedback")
def api_feedback_list():
    return {"items": svc.feedback.all(), "kinds": {k: tr(label) for k, (label, _) in FEEDBACK_KINDS.items()}}


@feedback.post("/api/feedback", dependencies=WORK)
def api_feedback_add(request: Request, body: dict = Body(default={})):
    try:
        item = svc.feedback.add(str(body.get("kind") or ""), str(body.get("text") or ""), user=from_cookies(request.cookies)["name"],
                                page=str(body.get("page") or ""), where=str(body.get("where") or ""),
                                account=access.current(request).account)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return item


@feedback_client.post("/api/feedback", dependencies=WORK)
async def api_feedback_send(request: Request, body: dict = Body(default={})):
    try:
        sent = await asyncio.to_thread(svc.sync_client.send_feedback, str(body.get("kind") or ""), str(body.get("text") or ""),
                                       from_cookies(request.cookies)["name"], str(body.get("page") or ""), str(body.get("where") or ""))
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return {"sent": sent, "message": tr("It's on the Feedback page of the lab's server.") if sent
            else tr("It goes to the lab's server with the next sync.")}


@feedback.post("/api/feedback/{item_id}", dependencies=SETTINGS)
def api_feedback_update(item_id: str, body: dict = Body(default={})):
    try:
        return svc.feedback.update(item_id, str(body.get("status") or ""))
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=404)


@feedback.delete("/api/feedback/{item_id}", dependencies=SETTINGS)
def api_feedback_delete(item_id: str):
    try:
        svc.feedback.delete(item_id)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=404)
    return {"ok": True}
