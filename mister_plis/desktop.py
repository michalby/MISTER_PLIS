"""A notification on the lab's server's own screen (mister_plis/notify.py): the system's own, on a Mac (Notification
Centre, through ``osascript``), on Windows (a toast, through PowerShell) and on Linux (``notify-send``). A server
without a screen (Docker, a Linux server without a desktop, a Windows service) shows nothing; nothing ever fails.

Off with ``MISTER_PLIS_DESKTOP_NOTIFICATIONS=0`` (the tests set it)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading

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


def available() -> bool:
    """Whether this computer can show one (Settings → Server & updates says so)."""
    if os.environ.get("MISTER_PLIS_DESKTOP_NOTIFICATIONS", "").strip() in ("0", "off", "false", "no"):
        return False
    if os.environ.get("MISTER_PLIS_INSTALL") == "docker":
        return False
    if sys.platform == "darwin":
        return shutil.which("osascript") is not None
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
    args, extra = command(title[:200], body[:500])

    def run() -> None:
        try:
            subprocess.run(args, env={**os.environ, **extra}, capture_output=True, timeout=20,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError) as e:
            print(f"a notification couldn't be shown on this computer: {e}", file=sys.stderr, flush=True)

    threading.Thread(target=run, daemon=True, name="notification").start()
    return True
