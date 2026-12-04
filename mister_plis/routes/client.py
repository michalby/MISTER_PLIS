"""A client's own pages and requests (role = "client"): its Lab server page (/sync), and ``/api/client/*`` for that
page and for the client app (docs/CLIENT.md). Mounted on a client only; ``/api/client/status`` is in :mod:`.pages`
(the server answers it with its role). ``own``: what the app asks of standalone too (its notifications, Quit)."""

from __future__ import annotations

import asyncio
import os
import platform
import socket
import subprocess
import sys
import threading

from fastapi import APIRouter, Body, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .. import labsetup
from ..errors import ToolError
from ..i18n import tr
from ..services import svc
from ..web.render import page
from . import WORK

router = APIRouter()
own = APIRouter()  # what the MISTER PLIS app asks of any MISTER PLIS it runs: a client's, or one on its own (standalone)


def _client():
    return svc.sync_client


def computer_name() -> str:
    """This computer's name as its person knows it ("Ola's MacBook Air"), for the pairing form."""
    if sys.platform == "darwin":
        try:
            name = subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, text=True, timeout=2,
                                  encoding="utf-8", errors="replace").stdout.strip()
            if name:
                return name[:60]
        except (OSError, subprocess.SubprocessError):
            pass
    return (socket.gethostname().split(".")[0] or "")[:60]


@router.get("/sync", response_class=HTMLResponse)
def sync_page(request: Request):
    return page(request, "sync.html", sync=_client().status(), computer=computer_name())


@own.get("/api/client/notifications")
def api_client_notifications():
    """For the MISTER PLIS app (docs/CLIENT.md): the notifications it hasn't shown yet, from the last hour, as the
    person chose them on Settings → You. Each is given once; the app shows them as the computer's own."""
    from ..notify import Viewer

    return {"items": svc.notifications.deliver(Viewer("me", admin=True))}


@router.get("/api/client/discover")
def api_client_discover():
    """The lab servers this computer finds on its local network (Bonjour), each checked by asking it who it is."""
    import httpx

    from .. import discovery

    def hello(address: str) -> dict | None:
        try:
            r = httpx.get(f"{address}/api/sync/v1/hello", timeout=2.0, follow_redirects=False)
            return r.json() if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None

    error = ""
    try:
        servers = discovery.verified(discovery.browse(), hello)
    except Exception as e:  # noqa: BLE001 - no network, or multicast refused: the address can still be typed
        servers, error = [], str(e)
    # …and a server on this computer itself, which a server started for this computer only doesn't announce
    own = labsetup.read_state().get("instance", {}).get("id", "")
    servers += discovery.on_this_computer(hello, {s["id"] for s in servers} | {own})
    return {"servers": servers, **({"error": error} if error else {})}


@router.post("/api/client/pair", dependencies=WORK)
async def api_client_pair(body: dict = Body(default={})):
    client = _client()
    try:
        st = await asyncio.to_thread(client.pair, str(body.get("address") or ""), str(body.get("name") or ""),
                                     str(body.get("password") or ""), str(body.get("device") or ""), platform.system())
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    client.wake()
    return st


@router.post("/api/client/unpair", dependencies=WORK)
async def api_client_unpair():
    client = _client()
    await asyncio.to_thread(client.unpair)
    return client.status()


@router.post("/api/client/sync", dependencies=WORK)
async def api_client_sync():
    client = _client()
    r = await asyncio.to_thread(client.sync_once)
    if r.get("error"):
        r["error"] = tr(r["error"])
    return {**r, "status": client.status()}


@router.get("/api/client/server-jobs")
async def api_client_server_jobs(scope: str = "mine"):
    """The person's (or the lab's) jobs on the server, while it is reachable."""
    from ..sync.client import Offline

    try:
        rows = await asyncio.to_thread(_client().lab_jobs, "lab" if scope == "lab" else "mine")
    except Offline:
        return JSONResponse({"error": tr("They show up here when this computer reaches the lab's server."),
                             "offline": True}, status_code=503)
    except Exception as e:
        return JSONResponse({"error": tr("The lab's server can't be reached: {why}", why=str(e))}, status_code=503)
    here = {j.id for j in svc.jobs.recent(10**9)}
    return {"jobs": [{**r, "here": r["id"] in here} for r in rows]}


@router.post("/api/client/bring", dependencies=WORK)
async def api_client_bring(body: dict = Body(default={})):
    from ..sync.client import Offline

    try:
        ok = await asyncio.to_thread(_client().bring, str(body.get("id") or ""))
    except Offline:
        return JSONResponse({"error": tr("Not connected to the lab's server right now: try again when it can be reached."),
                             "offline": True}, status_code=503)
    except Exception as e:
        return JSONResponse({"error": tr("The lab's server can't be reached: {why}", why=str(e))}, status_code=503)
    return {"ok": ok}


@router.post("/api/client/settings", dependencies=WORK)
def api_client_settings(body: dict = Body(default={})):
    """How much this client keeps: the newest N jobs, at most so many GB."""
    changes = {}
    for key, low, high in (("keep_jobs", 10, 5000), ("keep_gb", 1, 2000)):
        if key in body:
            try:
                v = int(body[key])
            except (TypeError, ValueError):
                v = -1
            if not low <= v <= high:
                return JSONResponse({"error": tr("Choose a number from {low} to {high}.", low=low, high=high)}, status_code=422)
            changes[key] = v
    _client().update(**changes)
    return _client().status()


@router.get("/api/client/conflicts")
def api_client_conflicts():
    """Changes made on this client that the server didn't take, because someone changed the same thing meanwhile."""
    return {"conflicts": _client().conflicts()}


@router.post("/api/client/resolve", dependencies=WORK)
def api_client_resolve(body: dict = Body(default={})):
    keep = str(body.get("keep") or "")
    if keep not in ("yours", "theirs"):
        return JSONResponse({"error": tr("Choose yours or theirs.")}, status_code=422)
    try:
        _client().resolve(str(body.get("module") or ""), str(body.get("id") or ""), keep)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return {"conflicts": _client().conflicts()}


@router.get("/api/client/queue")
def api_client_queue():
    """What waits on this client for the lab's server: jobs to run there, jobs to send, labels to print, changes."""
    items = _client().queue()
    for i in items:
        i["message"] = tr(i.get("message") or "")
    return {"items": items}


@router.post("/api/client/queue/label", dependencies=WORK)
def api_client_queue_label(body: dict = Body(default={})):
    """Print queued labels anyway (held because they waited long, or failed), or remove them from the queue."""
    client = _client()
    try:
        client.label_action(str(body.get("id") or ""), str(body.get("action") or ""))
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return {"items": client.queue(), "status": client.status()}


@router.post("/api/client/queue/change", dependencies=WORK)
def api_client_queue_change(body: dict = Body(default={})):
    """Take a module's change (an addition to Time Machine, say) out of the queue before it is sent."""
    client = _client()
    try:
        client.cancel_change(str(body.get("module") or ""), str(body.get("id") or ""))
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return {"items": client.queue(), "status": client.status()}


@router.post("/api/client/held", dependencies=WORK)
def api_client_held(body: dict = Body(default={})):
    """What waited for another lab's server when this client was paired with a new one: send it to this one after all
    (``send``), or drop it (``drop``)."""
    client = _client()
    try:
        client.release_held(str(body.get("action") or ""))
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return client.status()


@router.post("/api/client/pin", dependencies=WORK)
def api_client_pin(body: dict = Body(default={})):
    """Keep a job on this client whatever its age (or stop keeping it)."""
    client = _client()
    jid = str(body.get("id") or "")
    with client.state_lock:
        st = client.state()
        pinned = [p for p in st["pinned"] if p != jid] + ([jid] if body.get("pinned") else [])
        st["pinned"] = pinned
        client.save(st)
    return {"pinned": jid in pinned}


@own.post("/api/client/quit", dependencies=WORK)
def api_client_quit(body: dict = Body(default={})):
    """The client app closes MISTER PLIS (it waits for running jobs unless ``force``)."""
    running = [j for j in svc.jobs.active() if j.record]
    if running and not body.get("force"):
        return JSONResponse({"error": tr("A job is still running."), "running": len(running)}, status_code=409)
    threading.Timer(0.5, lambda: os._exit(0)).start()
    return {"ok": True}
