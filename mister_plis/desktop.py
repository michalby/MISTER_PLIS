"""A notification on the lab's server's own screen (mister_plis/notify.py): the system's own, on a Mac (Notification
Centre: handed to the MISTER PLIS Server app, which shows it in its own name and with its icon, or else through
``osascript``, which shows it as Script Editor's), on Windows (a toast, through PowerShell) and on Linux
(``notify-send``). A server without a screen (Docker, a Linux server without a desktop, a Windows service) shows
nothing; nothing ever fails.

Off with ``MISTER_PLIS_DESKTOP_NOTIFICATIONS=0`` (the tests set it)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

_MAC = ['on run argv', 'display notification (item 2 of argv) with title (item 1 of argv)', 'end run']
# Windows 10/11: a toast in PowerShell's name (a program needs a registered id to show one; PowerShell has one)
_WINDOWS = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null
$x = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$t = $x.GetElementsByTagName('text')
$t.Item(0).AppendChild($x.CreateTextNode($env:MP_TITLE)) > $null
$t.Item(1).AppendChild($x.CreateTextNode($env:MP_BODY)) > $null
$id = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($id).Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""


def _app_folder() -> Path | None:
    """Where the Mac app (macos/launcher/main.swift) picks up notifications to show, if it started this server."""
    folder = os.environ.get("MISTER_PLIS_NOTIFY_DIR", "").strip()
    return Path(folder) if sys.platform == "darwin" and folder and Path(folder).is_dir() else None


def available() -> bool:
    """Whether this computer can show one (Settings → Server & updates says so)."""
    if os.environ.get("MISTER_PLIS_DESKTOP_NOTIFICATIONS", "").strip() in ("0", "off", "false", "no"):
        return False
    if os.environ.get("MISTER_PLIS_INSTALL") == "docker":
        return False
    if sys.platform == "darwin":
        return _app_folder() is not None or shutil.which("osascript") is not None
    if os.name == "nt":
        return shutil.which("powershell") is not None
    return shutil.which("notify-send") is not None and bool(
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DBUS_SESSION_BUS_ADDRESS"))


def command(title: str, body: str) -> tuple[list[str], dict]:
    """The command that shows it on this system, and its extra environment."""
    if sys.platform == "darwin":
        return ["osascript", *[a for line in _MAC for a in ("-e", line)], title, body], {}
    if os.name == "nt":
        return ["powershell", "-NoProfile", "-NonInteractive", "-Command", _WINDOWS], {"MP_TITLE": title, "MP_BODY": body}
    return ["notify-send", "--app-name=MISTER PLIS", title, body], {}


def show(title: str, body: str = "") -> bool:
    """Show it, in a thread of its own (a slow system mustn't hold up what reports it). False if it can't be shown."""
    if not available():
        return False
    title, body = title[:200], body[:500]
    if (folder := _app_folder()) is not None:
        name = f"{time.time_ns()}-{uuid.uuid4().hex[:8]}.json"
        try:  # written aside first, so the app never reads half of one
            (folder / f".{name}").write_text(json.dumps({"title": title, "body": body}), encoding="utf-8")
            (folder / f".{name}").replace(folder / name)
            return True
        except OSError as e:
            print(f"a notification couldn't be handed to the app: {e}", file=sys.stderr, flush=True)
    args, extra = command(title, body)

    def run() -> None:
        try:
            subprocess.run(args, env={**os.environ, **extra}, capture_output=True, timeout=20,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError) as e:
            print(f"a notification couldn't be shown on this computer: {e}", file=sys.stderr, flush=True)

    threading.Thread(target=run, daemon=True, name="notification").start()
    return True
