"""What runs in the background while the app is up: the maintenance loop (backups, cleanup), the nightly auto-update,
and, on the lab's server, fetching its tool sources after it started (docs/AUDIT_2026-12.md B10: the server answers at
once, even offline; Settings → Tools shows how the fetch went)."""

from __future__ import annotations

import subprocess
import sys
import threading
import time

from . import role, updater
from .config import settings
from .services import DAY, svc

# The start-up fetch of tool sources (Settings → Tools): "idle", "running", "done" or "failed", and its problem
START: dict = {"state": "idle", "error": "", "started": None, "finished": None}


def maintenance_loop() -> None:  # pragma: no cover - a background thread
    """Every 10 minutes: copy results that are due to the backup folder; every hour: delete old ones (except those
    still waiting for their backup). A client: the server backs up what it sent; the client keeps its newest jobs."""
    for n in range(10**9):
        if not role.can("backups"):
            try:
                if svc.sync_client is not None:
                    svc.sync_client.retention()
                svc.jobs.uploads.cleanup(svc.keep_days()[1] * DAY)
            except Exception as e:
                print(f"cleanup failed: {e}", file=sys.stderr)
            time.sleep(600)
            continue
        try:
            svc.backups.run()
        except Exception as e:
            print(f"backup failed: {e}", file=sys.stderr)
        if n % 6 == 0:
            try:
                job_days, upload_days = svc.keep_days()
                svc.jobs.cleanup(job_days * DAY, upload_days * DAY, keep=svc.backups.pending)
            except Exception as e:
                print(f"cleanup failed: {e}", file=sys.stderr)
        time.sleep(600)


def auto_update_loop() -> None:  # pragma: no cover - a background thread
    """At night, if chosen on Settings → Server & updates: pull new code from GitHub, bring in the lab's own tool
    sources' new commits, and restart (updater.auto_update).
    The lab's server only: a client runs the commit its server runs (the client app installs it)."""
    while True:
        time.sleep(60)
        try:
            if updater.auto_due():
                r = updater.auto_update(busy=any(j.record for j in svc.jobs.active()),
                                        before_sync=lambda: svc.channel().snapshot("before the nightly update"),
                                        tools=svc.toolsources.update_followed)
                if r.get("restart"):
                    updater.schedule_restart()
        except Exception as e:
            print(f"automatic update failed: {e}", file=sys.stderr)


def fetch_tool_sources(reload) -> None:
    """The basic tools on a server running from a git checkout, the lab's tools repository the first time, and the
    packages its tools need — then the tools are loaded again (``reload``). A git or pip that hangs past its timeout
    is reported, never fatal."""
    START.update(state="running", error="", started=time.time(), finished=None)
    problems = []
    for step in (svc.toolsources.ensure_bundled, svc.toolsources.ensure_cloned, svc.toolsources.ensure_requirements):
        try:
            step()
        except subprocess.TimeoutExpired as e:
            problems.append(f"{getattr(step, '__name__', 'step')}: timed out after {e.timeout:.0f} s")
        except Exception as e:  # noqa: BLE001 - one source's trouble mustn't stop the server
            problems.append(f"{getattr(step, '__name__', 'step')}: {e}")
    try:
        reload()
    except Exception as e:  # noqa: BLE001
        problems.append(f"loading the tools: {e}")
    START.update(state="failed" if problems else "done", error="; ".join(problems), finished=time.time())
    if problems:
        print("fetching the tool sources: " + START["error"], file=sys.stderr, flush=True)


def start(reload) -> None:
    """The background threads, once the app has started."""
    threading.Thread(target=maintenance_loop, daemon=True, name="maintenance").start()
    if role.can("updates"):
        threading.Thread(target=auto_update_loop, daemon=True, name="auto-update").start()
    if role.can("tool_sources") and settings.fetch_tool_sources:
        threading.Thread(target=fetch_tool_sources, args=(reload,), daemon=True, name="tool-sources").start()
