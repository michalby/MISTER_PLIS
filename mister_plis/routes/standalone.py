"""MISTER PLIS on its own (role = "standalone": the MISTER PLIS app without a lab server; docs/CLIENT.md): Settings →
Tools & GitHub (the tool sources downloaded from GitHub, the GitHub tokens), and what the MISTER PLIS app asks of it
(``/api/client/status`` is in :mod:`.pages`; Sync now here). Mounted only there."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

from .. import credentials, github, locale
from ..errors import ToolError
from ..i18n import tr
from ..services import svc
from . import SETTINGS, WORK

router = APIRouter()


def _error(e: ToolError, status: int = 422) -> JSONResponse:
    return JSONResponse({"error": tr(str(e))}, status_code=status)


def _reload() -> None:
    svc.tool_downloads.on_tools()
    svc.registry.load()
    locale.reload()


def standalone_status() -> dict:
    """For the MISTER PLIS app's icon: the modules that sync with GitHub themselves, together (docs/CLIENT.md)."""
    parts = []
    for _mid, spec, service in svc.modules.standalone_specs():
        try:
            st = spec.standalone_status(service)
        except Exception as e:  # noqa: BLE001 - the icon must answer
            st = {"last_error": str(e)}
        if st:
            parts.append(st)
    syncs = [p.get("last_sync") for p in parts if p.get("last_sync")]
    offline = [p for p in parts if p.get("offline")]
    return {"role": "standalone", "paired": False, "person": {}, "busy": False, "set_up": bool(parts),
            "last_sync": min(syncs) if syncs and len(syncs) == len(parts) else None,
            "last_ok": min(syncs) if syncs and len(syncs) == len(parts) else None,
            "last_error": next((p["last_error"] for p in parts if p.get("last_error")), ""),
            "offline": bool(offline), "offline_why": offline[0].get("offline_why", "") if offline else "",
            "queued": sum(int(p.get("queued") or 0) for p in parts), "waiting": 0, "labels": 0,
            "conflicts": sum(int(p.get("conflicts") or 0) for p in parts), "server_version": "", "server_commit": ""}


@router.post("/api/client/sync", dependencies=WORK)
async def api_standalone_sync():
    """Sync now (the app's menu): each module that syncs with GitHub itself."""
    specs = svc.modules.standalone_specs()
    if not specs or not standalone_status()["set_up"]:
        return JSONResponse({"error": tr("Nothing to sync with GitHub yet: choose a repository on Settings first.")},
                            status_code=409)
    results = []
    for _mid, spec, service in specs:
        if spec.standalone_sync is not None:
            results.append(await asyncio.to_thread(spec.standalone_sync, service))
    return {"ok": all(r.get("ok") for r in results), "status": standalone_status()}


# ---- the tool sources, downloaded from GitHub (mister_plis/tooldownloads.py) ----

@router.get("/api/standalone/tools")
def api_tools():
    return {"sources": svc.tool_downloads.status()}


@router.post("/api/standalone/tools", dependencies=SETTINGS)
async def api_tools_add(body: dict = Body(default={})):
    try:
        await asyncio.to_thread(svc.tool_downloads.add, str(body.get("url") or ""), str(body.get("ref") or "main"))
    except ToolError as e:
        return _error(e)
    await asyncio.to_thread(_reload)
    return {"sources": svc.tool_downloads.status()}


@router.post("/api/standalone/tools/{name}/update", dependencies=SETTINGS)
async def api_tools_update(name: str):
    try:
        await asyncio.to_thread(svc.tool_downloads.update, name)
    except ToolError as e:
        return _error(e)
    await asyncio.to_thread(_reload)
    return {"sources": svc.tool_downloads.status()}


@router.post("/api/standalone/tools/{name}/on", dependencies=SETTINGS)
async def api_tools_on(name: str, body: dict = Body(default={})):
    try:
        svc.tool_downloads.set_on(name, body.get("on") is True)
        if body.get("on") is True:
            await asyncio.to_thread(svc.tool_downloads.ensure)
    except ToolError as e:
        return _error(e, 404)
    await asyncio.to_thread(_reload)
    return {"sources": svc.tool_downloads.status()}


@router.delete("/api/standalone/tools/{name}", dependencies=SETTINGS)
async def api_tools_remove(name: str):
    try:
        svc.tool_downloads.remove(name)
    except ToolError as e:
        return _error(e, 404)
    await asyncio.to_thread(_reload)
    return {"sources": svc.tool_downloads.status()}


# ---- GitHub tokens (mister_plis/credentials.py: the same store a server's GitHub access panel keeps) ----

@router.get("/api/standalone/tokens")
def api_tokens():
    return {"tokens": credentials.list_tokens()}


@router.post("/api/standalone/tokens", dependencies=SETTINGS)
def api_tokens_add(body: dict = Body(default={})):
    """A token for one repository (``https://github.com/owner/repo`` or ``owner/repo``) or for an owner (``owner``)."""
    where = str(body.get("for") or "").strip().rstrip("/")
    try:
        if "/" in where:
            host, owner, repo = github.parse(where)
        else:
            host, owner, repo = "github.com", where, ""
        credentials.set_token(host, owner, repo, str(body.get("token") or ""))
    except ToolError as e:
        return _error(e)
    return {"tokens": credentials.list_tokens()}


@router.post("/api/standalone/tokens/remove", dependencies=SETTINGS)
def api_tokens_remove(body: dict = Body(default={})):
    try:
        credentials.remove_token(str(body.get("host") or ""), str(body.get("owner") or ""), str(body.get("repo") or ""))
    except ToolError as e:
        return _error(e)
    return {"tokens": credentials.list_tokens()}


# ---- changes GitHub didn't take (a cell changed there meanwhile): the person keeps theirs or GitHub's ----

@router.get("/api/standalone/conflicts")
def api_conflicts():
    out = []
    for mid, spec, service in svc.modules.standalone_specs():
        if spec.conflicts is not None:
            out += [{**c, "module": mid} for c in spec.conflicts(service)]
    return {"items": out}


@router.post("/api/standalone/resolve", dependencies=WORK)
def api_resolve(body: dict = Body(default={})):
    keep = str(body.get("keep") or "")
    if keep not in ("yours", "theirs"):
        return JSONResponse({"error": tr("Keep yours or GitHub's.")}, status_code=422)
    for mid, spec, service in svc.modules.standalone_specs():
        if mid == body.get("module") and spec.resolve is not None:
            spec.resolve(service, str(body.get("id") or ""), keep)
            return api_conflicts()
    return JSONResponse({"error": tr("There is no such change.")}, status_code=404)
