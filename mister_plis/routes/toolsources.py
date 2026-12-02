"""Settings → Tools: the tool sources (mister_plis/toolsources.py), the catalogue, the settings a tool declares
(toolsettings.py), and which tools clients send to this server. The lab's server's only: a client gets its tools from
it."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import access, background, toolsettings
from ..errors import ToolError
from ..i18n import tr
from ..prefs import from_cookies
from ..services import svc
from ..toolkit import translate_spec
from . import SETTINGS

router = APIRouter()


def _tool_settings_row(tool) -> dict:
    spec = translate_spec({"inputs": [i.spec() for i in tool.settings]})
    return {"id": tool.id, "name": tr(tool.name), "source": tool.source, "inputs": spec["inputs"],
            "values": toolsettings.values(tool), "status": toolsettings.status(tool) or None,  # the tool translates it (tr)
            "changed": {k: toolsettings.record(tool.id).get(k) for k in ("changed_by", "changed_at")}}


@router.get("/api/tools/where")
def api_tools_where():
    """Settings → Tools → From clients: which tools clients send to this server (docs/CLIENT_PLAN.md §4.3)."""
    on = set(svc.toolsources.on_server())
    return {"tools": [{"id": t.id, "name": tr(t.name), "source": t.source, "needs": list(t.needs), "on_server": t.id in on}
                      for t in sorted(svc.registry.tools.values(), key=lambda t: tr(t.name)) if t.history],
            "devices": len(svc.sync_svc.devices.list()) if svc.sync_svc is not None else 0}


@router.post("/api/tools/where", dependencies=SETTINGS)
def api_tools_where_save(body: dict = Body(default={})):
    try:
        on = svc.toolsources.set_on_server([str(i) for i in body.get("on_server") or []])
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return {"on_server": on}


@router.get("/api/tools/settings")
async def api_tool_settings():
    """Every tool that declares settings: their form, values and status (the status may look for a program: a thread)."""
    tools = [t for t in svc.registry.tools.values() if t.settings]
    return {"tools": await asyncio.to_thread(lambda: [_tool_settings_row(t) for t in sorted(tools, key=lambda t: tr(t.name))])}


@router.post("/api/tools/{tool_id}/settings", dependencies=SETTINGS)
def api_tool_settings_save(request: Request, tool_id: str, body: dict = Body(default={})):
    tool = svc.registry.get(tool_id)
    if tool is None or not tool.settings:
        raise HTTPException(404, tr("There is no such tool."))
    try:
        toolsettings.save(tool, dict(body.get("values") or {}), from_cookies(request.cookies)["name"])
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return _tool_settings_row(tool)


def _sources_call(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)


def _for_member(s: dict) -> dict:
    """A source as a member sees it: no folder of the server (a local or bundled source's address is one), no git state."""
    s = dict(s)
    if s.get("local") or s.get("bundled"):
        s["url"] = ""
    s.pop("dirty", None)
    s["error"] = tr("There is a problem with this source: an admin sees what.") if s.get("error") else ""
    return s


@router.get("/api/tools/sources")
async def api_sources(request: Request):
    """The tool sources and their state; ``startup``: how fetching them after the server started went (background.py).
    Folders on the server and problems only for an admin (docs/AUDIT_2026-12.md S10)."""
    sources = await asyncio.to_thread(svc.toolsources.status)
    startup = dict(background.START)
    errors = svc.toolsources.errors
    if access.current(request).role != "admin":
        sources, errors = [_for_member(s) for s in sources], {k: "" for k in errors}
        startup["error"] = ""
    return {"sources": sources, "loaded": {t.id: t.source for t in svc.registry.tools.values()}, "errors": errors,
            "startup": startup, "stale": svc.registry.stale_sources()}


@router.post("/api/tools/sources", dependencies=SETTINGS)
async def api_source_add(body: dict = Body(default={})):
    return await asyncio.to_thread(_sources_call, svc.toolsources.add, str(body.get("url") or ""), str(body.get("name") or ""),
                                   str(body.get("branch") or "main"), bool(body.get("trusted")), str(body.get("token") or ""))


@router.post("/api/tools/sources/{name}/enable", dependencies=SETTINGS)
async def api_source_enable(name: str, body: dict = Body(default={})):
    r = await asyncio.to_thread(_sources_call, svc.toolsources.set_enabled, name, bool(body.get("on")))
    return r if isinstance(r, JSONResponse) else {**r, "restart_needed": True}


@router.post("/api/tools/sources/{name}/check", dependencies=SETTINGS)
async def api_source_check(name: str):
    return await asyncio.to_thread(_sources_call, svc.toolsources.check, name)


@router.post("/api/tools/sources/{name}/update", dependencies=SETTINGS)
async def api_source_update(name: str, body: dict = Body(default={})):
    r = await asyncio.to_thread(_sources_call, svc.toolsources.update, name, str(body.get("to") or ""))
    return r if isinstance(r, JSONResponse) else {**r, "restart_needed": bool(r.get("changed"))}


@router.post("/api/tools/sources/{name}/branch", dependencies=SETTINGS)
async def api_source_branch(name: str, body: dict = Body(default={})):
    r = await asyncio.to_thread(_sources_call, svc.toolsources.switch, name, str(body.get("branch") or ""))
    return r if isinstance(r, JSONResponse) else {**r, "restart_needed": True}


@router.post("/api/tools/sources/{name}/pin", dependencies=SETTINGS)
def api_source_pin(name: str, body: dict = Body(default={})):
    return _sources_call(svc.toolsources.set_pin, name, bool(body.get("pinned")))


@router.delete("/api/tools/sources/{name}", dependencies=SETTINGS)
def api_source_remove(name: str):
    r = _sources_call(svc.toolsources.remove, name)
    return r if isinstance(r, JSONResponse) else {"removed": name, "restart_needed": True}


@router.get("/api/tools/catalogue")
async def api_catalogue():
    """The tool catalogue this lab browses (Settings → Tools → Browse; mister_plis/catalogue.py)."""
    from .. import catalogue

    address = svc.toolsources.catalogue()
    if not address:
        return {"address": "", "sources": [], "error": ""}
    try:
        found = await asyncio.to_thread(catalogue.browse, address, svc.toolsources)
    except ToolError as e:
        return {"address": address, "sources": [], "error": tr(str(e))}
    return {"address": address, "sources": found, "error": ""}


@router.post("/api/tools/catalogue", dependencies=SETTINGS)
def api_catalogue_save(body: dict = Body(default={})):
    try:
        return {"address": svc.toolsources.set_catalogue(str(body.get("address") or ""))}
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)


@router.post("/api/tools/catalogue/add", dependencies=SETTINGS)
async def api_catalogue_add(body: dict = Body(default={})):
    """Add a source the catalogue lists: pinned and switched off, as any source that isn't the lab's own."""
    from .. import catalogue

    try:
        r = await asyncio.to_thread(catalogue.add, svc.toolsources.catalogue(), str(body.get("name") or ""), svc.toolsources)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return r
