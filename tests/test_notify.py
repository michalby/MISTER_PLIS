"""Notifications (mister_plis/notify.py): who sees which, choosing and deleting them, the pages and the client app's feed."""

import time
from types import SimpleNamespace

import pytest

from mister_plis.notify import DESKTOP, Notifications, Viewer

ADA = Viewer("account:a1", "Ada", "a1", admin=True)
MO = Viewer("account:m1", "Mo", "m1", admin=False)


def _job(**kw):
    d = dict(id="j1", status="done", title="", tool_name="Toy table", tool_id="toy-table", user="Mo", account="m1", error="",
             files={}, started=None, finished=None)
    return SimpleNamespace(**{**d, **kw})


def test_audience_choices_and_deleting(tmp_path):
    shown = []
    n = Notifications(tmp_path / "n.json", desktop=lambda t, b: shown.append(t))
    n.job_finished(_job())
    n.job_finished(_job(id="j2", status="failed", error="Boom\nmore", user="Ada", account="a1"))
    n.job_finished(_job(id="j3", status="cancelled"))  # the person did it: not news
    n.backup_result(SimpleNamespace(last_error="", copied=2), SimpleNamespace(last_error=""))
    titles = lambda v: [i["title"] for i in n.listing(v)["items"]]  # noqa: E731
    # Mo: only his own job (no admin kinds); Ada: her failed job as hers, Mo's under everyone's, and the backup
    assert titles(MO) == ["Toy table finished"]
    assert titles(ADA) == ["Backed up", "Toy table failed", "Mo: Toy table finished"]
    assert n.listing(ADA)["items"][1]["body"] == "Boom" and n.listing(ADA)["items"][1]["level"] == "error"
    # the server's own screen: every admin kind (not "your jobs": it has none)
    assert shown == ["Mo: Toy table finished", "Ada: Toy table failed", "Backed up"]
    # a kind turned off; a non-admin can't turn on an admin kind
    n.set_prefs(ADA, {"backup_ok": False})
    assert "Backed up" not in titles(ADA)
    assert "backup_ok" not in n.set_prefs(MO, {"backup_ok": True})
    # deleting is for oneself only; unread counts
    assert n.listing(MO)["unread"] == 1
    n.mark_read(MO)
    assert n.listing(MO)["unread"] == 0
    first = n.listing(ADA)["items"][0]["id"]
    assert n.delete(ADA, [first]) == 1 and len(n.listing(ADA)["items"]) == 1
    assert n.delete(ADA, everything=True) == 1 and n.listing(ADA)["items"] == []
    assert titles(MO) == ["Toy table finished"]
    # the desktop's own choices
    n.set_prefs(Viewer(DESKTOP, admin=True), {"lab_job_done": False})
    n.job_finished(_job(id="j4"))
    assert shown[-1] == "Backed up"


def test_failures_said_once_and_recovery(tmp_path):
    n = Notifications(tmp_path / "n.json")
    n.sync_result("Lab notebook", True)  # nothing changed: quiet
    n.sync_result("Lab notebook", False, "no network")
    n.sync_result("Lab notebook", False, "no network")  # the same problem again: said once
    n.sync_result("Lab notebook", True)
    n.sync_result("Lab notebook", True, changed=True)
    n.backup_result(SimpleNamespace(last_error="NAS gone", copied=0), SimpleNamespace(last_error=""))
    n.backup_result(SimpleNamespace(last_error="NAS gone", copied=0), SimpleNamespace(last_error="NAS gone"))
    n.backup_result(SimpleNamespace(last_error="", copied=0), SimpleNamespace(last_error="NAS gone"))
    n.add("disk", "The backup folder is almost full", key="disk:backup", every=86400)
    n.add("disk", "The backup folder is almost full", key="disk:backup", every=86400)
    assert [i["title"] for i in reversed(n.listing(ADA)["items"])] == [
        "Lab notebook: sync failed", "Lab notebook: syncing works again", "Lab notebook: synced",
        "The backup failed", "Backups work again", "The backup folder is almost full"]


def test_client_app_gets_each_once(tmp_path):
    n = Notifications(tmp_path / "n.json", role="client")
    me = Viewer("me", admin=True)
    n.job_finished(_job(), back=True)
    old = n.add("sync_ok", "Synced with the lab's server")
    data = n._read()
    next(i for i in data["items"] if i["id"] == old["id"])["at"] = time.time() - 7200  # from before the computer slept
    n._write(data)
    assert [i["title"] for i in n.deliver(me)] == ["Back from the lab's server: Toy table"]
    assert n.deliver(me) == []
    n.set_prefs(me, {"job_back": False})
    n.job_finished(_job(id="j5"), back=True)
    assert n.deliver(me) == []
    assert {k for k in n.prefs(me)} == {"job_back", "job_here", "sync_ok", "sync_failed", "conflicts"}
    # a tool run on this computer: only a long one is announced, saying what it was and how long it took
    n.job_finished(_job(id="j6", started=1000, finished=1030))
    n.job_finished(_job(id="j7", tool_name="Blender render", files={"blend": [{"id": "x", "name": "gyroid.blend"}]},
                        started=1000, finished=3190))
    assert [(i["title"], i["body"]) for i in n.deliver(me)] == \
        [("Blender render finished", "gyroid.blend — the results are ready (36 min).")]


def test_client_sync_reports(tmp_path):
    from mister_plis.sync.client import SyncClient

    n = Notifications(tmp_path / "n.json", role="client")
    sc = SyncClient(tmp_path / "data", tmp_path / "secrets", jobs=SimpleNamespace(device_name="", device_short=""))
    sc.notifications = n
    sc._notify_sync({"last_error": ""}, True, "", sent=[], got=[])  # nothing moved (or all announced already): quiet
    sc._notify_sync({"last_error": ""}, True, "", sent=["Toy table (a.csv)"], got=["Spire model", "Toy table: Run 2"])
    sc._notify_sync({"last_error": ""}, False, "Update needed")
    sc._notify_sync({"last_error": "Update needed"}, False, "Update needed")  # still the same: said once
    sc._notify_sync({"last_error": "Update needed"}, True, "")
    sc._notify_sync({"last_error": "can't be reached", "offline_why": "timed out"}, True, "")  # back on the lab's network
    assert [(i["title"], i["body"]) for i in reversed(n.listing(Viewer("me", admin=True))["items"])] == [
        ("Synced with the lab's server", "Sent: Toy table (a.csv). Received: Spire model, Toy table: Run 2."), ("Syncing with the lab's server stopped", "Update needed"),
        ("Syncing with the lab's server works again", "")]


def test_pages_and_routes(client, tmp_path):
    from test_backup import _run

    job = _run(client, tmp_path, name="Nia Notify")
    client.cookies.set("name", "Nia Notify")
    try:
        d = client.get("/api/notifications").json()
        mine = [i for i in d["items"] if i["link"].endswith(job["id"])]
        assert [i["title"] for i in mine] == ["Toy averages finished"]  # hers: not again under everyone's
        client.cookies.set("lang", "pl")
        assert "Powiadomienia" in client.get("/notifications").text
        assert any(i["title"].endswith("— zakończono") for i in client.get("/api/notifications").json()["items"])
        client.cookies.set("lang", "en")
        assert client.post("/api/notifications/delete", json={"ids": [mine[0]["id"]]}).json() == {"deleted": 1}
        prefs = client.get("/api/notifications/prefs").json()
        assert {k["id"] for k in prefs["kinds"]} >= {"job_done", "backup_ok", "sync_failed"} and "desktop" in prefs
        assert client.post("/api/notifications/prefs", json={"job_done": False}).json()["kinds"][0] == \
            {**prefs["kinds"][0], "on": False}
        client.post("/api/notifications/prefs", json={"job_done": True})
        assert client.post("/api/notifications/prefs/desktop", json={"feedback": False}).status_code == 200
        client.post("/api/notifications/prefs/desktop", json={"feedback": True})
    finally:
        client.cookies.set("lang", "en")
        client.cookies.delete("name")


def test_mac_app_shows_them_in_its_own_name(tmp_path, monkeypatch):
    """Started by MISTER PLIS Server.app, the server hands them to the app (not osascript, which shows Script Editor)."""
    import json

    from mister_plis import desktop

    monkeypatch.setattr(desktop.sys, "platform", "darwin")
    monkeypatch.delenv("MISTER_PLIS_DESKTOP_NOTIFICATIONS", raising=False)
    monkeypatch.setenv("MISTER_PLIS_NOTIFY_DIR", str(tmp_path))
    monkeypatch.setattr(desktop.subprocess, "run", lambda *a, **k: pytest.fail("osascript was run"))
    assert desktop.show("Lab notebook: syncing works again", "x" * 900)
    [f] = tmp_path.iterdir()
    assert f.suffix == ".json" and not f.name.startswith(".")
    assert json.loads(f.read_text()) == {"title": "Lab notebook: syncing works again", "body": "x" * 500}
