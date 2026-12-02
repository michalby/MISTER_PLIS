"""The server itself (Settings → Server & updates): its state, git sync and branches, updates and snapshots, restart,
the GitHub tokens, and the storage folder. The lab's server's only."""

from __future__ import annotations

import asyncio
import platform
import shutil
import socket
import subprocess
import sys
import time

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse

from .. import __version__, access, credentials, install, storage, updater
from ..config import settings
from ..errors import ToolError
from ..i18n import tr
from ..prefs import from_cookies
from ..services import svc
from . import SETTINGS

router = APIRouter()


def steps_tr(d):
    """Step names of a sync ("git fetch", "12 notes from 2 folder(s) ready") in the viewer's language."""
    if isinstance(d, dict) and isinstance(d.get("steps"), list):
        d["steps"] = [dict(s, name=tr(s.get("name"))) if isinstance(s, dict) else s for s in d["steps"]]
    return d


def local_hostname() -> str:
    """The name other computers on the network can use, e.g. "mac-studio.local" (on a Mac), else the host name."""
    if sys.platform == "darwin":
        try:
            name = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True, timeout=2,
                                  encoding="utf-8", errors="replace").stdout.strip()
            if name:
                return f"{name}.local"
        except (OSError, subprocess.SubprocessError):
            pass
    return socket.gethostname()


def reach(request: Request) -> list[str]:
    """The addresses to give a new person (Settings → Server & updates): the one this page was opened with, this
    computer's name on the network (on a Mac, ``<name>.local``) and its IP addresses — any device on the lab's network
    can use them, with nothing set up on it (access.known_host knows them all)."""
    out = []
    here = request.base_url
    if here.hostname not in ("localhost", "127.0.0.1", "::1"):
        out.append(str(here).rstrip("/"))
    name = local_hostname()
    if name.endswith(".local"):
        out.append(f"http://{name}:{settings.port}")
    out += [f"http://{ip}:{settings.port}" for ip in access.network_addresses() if ":" not in ip]  # IPv4
    return list(dict.fromkeys(out)) or [f"http://{name}:{settings.port}"]


def _server_info() -> dict:
    disk = shutil.disk_usage(settings.data_path)
    host = local_hostname()
    return {
        "hostname": host,
        "url_hint": f"http://{host}:{settings.port}",
        "python": sys.version.split()[0],
        "platform": platform.platform(terse=True),
        "uptime_s": time.time() - updater.STARTED_AT,
        "data_dir": str(settings.data_path),
        "disk_free": disk.free,
        "disk_total": disk.total,
        "tools": len(svc.registry.tools),
        "broken": [b.__dict__ for b in svc.registry.broken],
        "active_jobs": [j.to_dict(logs=False) | {"outputs": []} for j in svc.jobs.active() if j.record],
        "version": __version__,
        "install": install.describe(),
    }


def _busy_answer():
    active = [j for j in svc.jobs.active() if j.record]
    return JSONResponse({"ok": False, "needs_confirm": True, "active": [j.to_dict(logs=False) | {"outputs": []} for j in active]},
                        status_code=409) if active else None


@router.get("/api/system", dependencies=SETTINGS)
async def api_system():
    git = await asyncio.to_thread(updater.status)
    return {"git": git, "server": _server_info()}


@router.post("/api/system/check", dependencies=SETTINGS)
async def api_check():
    return {"git": await asyncio.to_thread(updater.check)}


@router.post("/api/system/sync", dependencies=SETTINGS)
async def api_sync(body: dict = Body(default={})):
    busy = _busy_answer()
    if busy is not None and not body.get("force"):
        return busy
    try:
        result = steps_tr(await asyncio.to_thread(svc.channel().update))  # a snapshot of the settings, then git pull
    except (ToolError, OSError) as e:
        return JSONResponse({"ok": False, "error": tr(str(e)), "steps": []}, status_code=422)
    if result["ok"] and result.get("restart"):
        result["restarting"] = updater.schedule_restart()
    return result


@router.get("/api/system/branches", dependencies=SETTINGS)
async def api_branches():
    return await asyncio.to_thread(updater.branches)


@router.post("/api/system/branch", dependencies=SETTINGS)
async def api_switch_branch(body: dict = Body(default={})):
    """Run another branch from GitHub on this server (e.g. a test branch on a client), then restart."""
    busy = _busy_answer()
    if busy is not None and not body.get("force"):
        return busy
    branch = str(body.get("branch") or "").strip()
    if not updater.BRANCH_NAME.match(branch) or ".." in branch:  # nothing to snapshot for
        return steps_tr(updater.switch(branch))
    try:
        result = steps_tr(await asyncio.to_thread(svc.channel().update, branch))
    except (ToolError, OSError) as e:
        return JSONResponse({"ok": False, "error": tr(str(e)), "steps": []}, status_code=422)
    if result["ok"]:
        result["restarting"] = updater.schedule_restart() if result.get("restart") else False
    return result


@router.get("/api/system/updates", dependencies=SETTINGS)
async def api_updates():
    """How this instance is updated, and what the release feed has that is newer (updates.py)."""
    st = await asyncio.to_thread(lambda: svc.channel().status())
    st.pop("git", None)
    return {**st, "how": tr(st["how"]), "notes": tr(st["notes"]) if st.get("notes") else ""}


@router.post("/api/system/updates", dependencies=SETTINGS)
def api_updates_save(body: dict = Body(default={})):
    """[updates] channel and feed: which releases this instance follows."""
    from .. import updates

    try:
        updates.set_update_settings(body.get("channel"), body.get("feed"))
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return updates.update_settings()


@router.get("/api/system/snapshots", dependencies=SETTINGS)
def api_snapshots():
    from .. import updates

    return {"snapshots": updates.list_snapshots(), "keep": updates.KEEP_SNAPSHOTS}


@router.post("/api/system/snapshots", dependencies=SETTINGS)
async def api_snapshot_now():
    """A snapshot of the lab's settings now (one is made before every update by itself)."""
    from .. import updates

    try:
        r = await asyncio.to_thread(updates.make_snapshot, "by hand", svc.modules.storage_folders(settings.storage_path))
    except (ToolError, OSError) as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return {**r, "snapshots": updates.list_snapshots()}


@router.post("/api/system/snapshots/restore", dependencies=SETTINGS)
async def api_snapshot_restore(request: Request, body: dict = Body(default={})):
    """Bring the lab's settings back from a snapshot, then restart (jobs and the modules' data stay as they are)."""
    from .. import updates

    if any(j.record for j in svc.jobs.active()):
        return JSONResponse({"error": tr("Jobs are running — wait until they finish.")}, status_code=409)
    try:
        r = await asyncio.to_thread(updates.restore_snapshot, str(body.get("name") or ""), from_cookies(request.cookies)["name"])
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return {**r, "restarting": updater.schedule_restart(delay=1.0)}


@router.post("/api/system/auto-update", dependencies=SETTINGS)
def api_auto_update(body: dict = Body(default={})):
    """Update by itself at night (code pushed from elsewhere arrives without pressing Sync with git)."""
    try:
        return {"auto": updater.set_auto(str(body.get("mode") or ""))}
    except ValueError:
        return JSONResponse({"error": tr("Unknown choice.")}, status_code=422)


@router.post("/api/system/go-back", dependencies=SETTINGS)
def api_go_back():
    """Back to the code from before the last update (a snapshot of the settings first; the new code is checked to
    start), then a restart. docs/AUDIT_2026-12.md B1."""
    try:
        r = svc.channel().go_back("")
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    if r.get("ok"):
        r["restarting"] = updater.schedule_restart()
    return r


@router.post("/api/system/restart", dependencies=SETTINGS)
def api_restart():
    return {"restarting": updater.schedule_restart()}


# --- the instance's git tokens (Settings → Server & updates → GitHub access) ------------------------------------------

@router.get("/api/system/credentials", dependencies=SETTINGS)
async def api_credentials():
    """The instance's git tokens, as the GitHub access panel shows them (never a token itself)."""
    return await asyncio.to_thread(credentials.describe)


@router.post("/api/system/credentials", dependencies=SETTINGS)
async def api_credentials_add(body: dict = Body(default={})):
    try:
        await asyncio.to_thread(credentials.set_token, str(body.get("host") or ""), str(body.get("owner") or ""),
                                str(body.get("repo") or ""), str(body.get("token") or ""))
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return await asyncio.to_thread(credentials.describe)


@router.delete("/api/system/credentials", dependencies=SETTINGS)
async def api_credentials_remove(body: dict = Body(default={})):
    try:
        gone = await asyncio.to_thread(credentials.remove_token, str(body.get("host") or ""), str(body.get("owner") or ""),
                                       str(body.get("repo") or ""))
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    if not gone:
        return JSONResponse({"error": tr("There is no such token.")}, status_code=404)
    return await asyncio.to_thread(credentials.describe)


# --- the storage folder (jobs, what tools save) ---------------------------------------------------------------------

@router.get("/api/system/storage")
def api_storage(request: Request):
    """The Storage panel (Settings → Jobs & backup). The server's folders only for an admin (docs/AUDIT_2026-12.md S10)."""
    info = {**storage.info(len(svc.jobs.recent(10**9))), "problems": svc.jobs.store.problems, "migration": svc.jobs.migration}
    if access.current(request).role != "admin":
        info = {k: v for k, v in info.items() if k in ("is_data_dir", "jobs", "disk_free", "disk_total", "network")}
        info.update(path="", config="", chosen={}, problems=[], migration={})
    return info


@router.post("/api/system/storage", dependencies=SETTINGS)
async def api_storage_choose(request: Request, body: dict = Body(default={})):
    """Make another folder the storage folder (moving the jobs there if asked), then restart."""
    busy = any(j.record for j in svc.jobs.active())
    try:
        r = await asyncio.to_thread(storage.choose, str(body.get("dir") or ""), bool(body.get("move", True)), busy,
                                    svc.backups.settings().backup_dir, from_cookies(request.cookies)["name"],
                                    tuple(svc.modules.storage_folders(settings.storage_path)))  # Time Machine's, say
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    for s in r["steps"]:
        s["name"] = tr(s["name"])
    r["restarting"] = updater.schedule_restart(delay=1.5)
    return r
