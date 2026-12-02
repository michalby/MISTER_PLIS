"""Time Machine and a computer (modules/timemachine/sync.py): the computer gets the lab's projects and which jobs are
kept, and "Add to Time Machine" made offline waits in its queue until the server has the job."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_sync import computer, run_on, server  # noqa: F401 - the fixtures

from modules.timemachine import sync as tmsync
from modules.timemachine.sync import ClientTimeMachine


class Specs:
    def __init__(self, items):
        self.items = items

    def sync_specs(self):
        return self.items


@pytest.fixture
def lab_tm(server):  # noqa: F811
    """The server's Time Machine, with one project; what the test kept is taken out afterwards."""
    tm = server.modules.get("timemachine")
    project = tm.create_project("Kinetics 2026", by="t", color="#22aa88")
    before = set(tm._entries)
    yield tm, project
    for jid in set(tm._entries) - before:
        tm.remove(jid, "t")
    tm.delete_project(project["id"], "t")


@pytest.fixture
def ctm(computer, tmp_path):  # noqa: F811
    c = ClientTimeMachine(tmp_path / "computer" / "data" / "modules" / "timemachine", computer.jobs)
    computer.modules = Specs([("timemachine", tmsync.SYNC, c)])
    computer.pair("http://testserver", "Ola", "", "Ola's MacBook")
    return c


def test_an_addition_made_offline_reaches_time_machine_with_its_project(computer, ctm, lab_tm, server):  # noqa: F811
    tm, project = lab_tm
    assert computer.sync_once()["ok"]
    assert {p["id"]: p["name"] for p in ctm.projects()}[project["id"]] == "Kinetics 2026"

    real = computer.connect
    computer.connect = lambda address, token: real("http://nowhere:1", token)  # offline from here
    job = run_on(computer.jobs)
    assert ctm.request_add(job, [project["id"]], "Ola")["queued"]
    assert ctm.waiting_for(job.id) and not ctm.has(job.id)
    assert not computer.sync_once()["ok"]
    items = computer.queue()
    assert {(i["kind"], i.get("module", "")) for i in items} == {("sync", ""), ("change", "timemachine")}
    tm_item = next(i for i in items if i["kind"] == "change")
    assert tm_item["cancel"] and "Kinetics 2026" in tm_item["title"] and tm_item["state"] == "waiting"
    assert computer.status()["queued"] == 2

    computer.connect = real  # back on the lab's network: the job first, then its addition
    assert computer.sync_once()["ok"]
    assert tm.has(job.id) and tm.entry(job.id)["projects"] == [project["id"]]
    assert tm.entry(job.id)["added_by"] == "Ola"
    assert ctm.has(job.id) and ctm.ops() == [] and computer.queue() == []  # the server's list came in the same sync


def test_an_addition_waits_while_the_server_lacks_the_job_and_a_refusal_waits_for_the_person(computer, ctm, lab_tm):  # noqa: F811
    tm, _ = lab_tm
    person = SimpleNamespace(name="Ola")
    assert tm.jobs.get("20260101-000000-abcdef-elsewhere") is None
    [r] = tmsync.apply_ops(tm, [{"id": "a1", "kind": "add", "job": "20260101-000000-abcdef-elsewhere"}], person)
    assert r["status"] == "waiting"
    [r] = tmsync.apply_ops(tm, [{"id": "a2", "kind": "remove", "job": "x"}], person)
    assert r["status"] == "refused"

    job = run_on(computer.jobs)
    ctm.request_add(job, [], "Ola")
    [op] = ctm.ops()
    tmsync.ops_done(ctm, [{"id": op["id"], "status": "waiting"}])
    assert tmsync.pending_ops(ctm) == [op]
    tmsync.ops_done(ctm, [{"id": op["id"], "status": "refused", "why": "No."}])
    assert tmsync.pending_ops(ctm) == []  # not sent again by itself
    [item] = tmsync.queue_items(ctm)
    assert item["state"] == "failed" and item["message"] == "No."
    computer.cancel_change("timemachine", op["id"])
    assert ctm.ops() == []


def test_a_project_named_on_a_computer_is_made_by_the_server_with_the_addition(computer, ctm, lab_tm):  # noqa: F811
    tm, project = lab_tm
    assert computer.sync_once()["ok"]
    real = computer.connect
    computer.connect = lambda address, token: real("http://nowhere:1", token)  # offline
    one, two, three = run_on(computer.jobs), run_on(computer.jobs), run_on(computer.jobs)
    with pytest.raises(Exception):
        ctm.request_add(one, [], "Ola", new_project="   ")
    ctm.request_add(one, [], "Ola", new_project="Drought stress")
    [waiting] = [p for p in ctm.projects() if p.get("waiting")]
    assert waiting == {"id": "new:Drought stress", "name": "Drought stress", "color": "", "waiting": True}
    ctm.request_add(two, [waiting["id"]], "Ola")  # the same new project, chosen from the list this time
    ctm.request_add(three, [], "Ola", new_project="kinetics 2026")  # the lab has it already: that one
    assert [o["new_projects"] for o in ctm.ops()] == [["Drought stress"], ["Drought stress"], []]
    assert ctm.ops()[2]["projects"] == [project["id"]] and "(new)" in ctm.ops()[0]["title"]
    assert not computer.sync_once()["ok"]

    computer.connect = real
    try:
        assert computer.sync_once()["ok"]
        made = [p for p in tm.projects() if p["name"] == "Drought stress"]
        assert len(made) == 1 and made[0]["created_by"] == "Ola"
        assert tm.entry(one.id)["projects"] == tm.entry(two.id)["projects"] == [made[0]["id"]]
        assert tm.entry(three.id)["projects"] == [project["id"]]
        assert ctm.ops() == [] and [p["name"] for p in ctm.projects() if p["name"] == "Drought stress"] == ["Drought stress"]
        assert not any(p.get("waiting") for p in ctm.projects())  # now the lab's, from the server's list
    finally:
        for p in [p for p in tm.projects() if p["name"] == "Drought stress"]:
            tm.delete_project(p["id"], "t")


def test_the_computers_time_machine_routes(computer, ctm, lab_tm):  # noqa: F811
    from modules.timemachine import web

    _, project = lab_tm
    computer.sync_once()
    job = run_on(computer.jobs)
    woken = []
    app = FastAPI()
    ctx = SimpleNamespace(work_access=lambda: None, wake_sync=lambda: woken.append(1),
                          job_or_404=lambda jid: computer.jobs.get(jid), who=lambda request: request.cookies.get("name", ""))
    web.register_client(app, ctx, ctm)
    c = TestClient(app)
    assert [p["name"] for p in c.get("/api/tm/projects").json()["projects"]] == ["Kinetics 2026"]
    assert c.get("/api/tm/tasks").json() == {"tasks": []}
    assert c.post(f"/api/jobs/{job.id}/timemachine", json={"projects": ["nope"]}).status_code == 422
    r = c.post(f"/api/jobs/{job.id}/timemachine", json={"projects": [project["id"]]})
    assert r.json() == {"already": False, "queued": True} and woken
    r = c.post(f"/api/jobs/{job.id}/timemachine", json={"projects": []})  # asked again: one addition, the new choice
    assert len(ctm.ops()) == 1 and ctm.ops()[0]["projects"] == []
    r = c.post(f"/api/jobs/{job.id}/timemachine", json={"new_project": "Drought stress"})
    assert r.json()["queued"] and ctm.ops()[0]["new_projects"] == ["Drought stress"]
    assert c.delete(f"/api/jobs/{job.id}/timemachine").json() == {"ok": True}
    assert c.delete(f"/api/jobs/{job.id}/timemachine").status_code == 422


def test_a_computers_job_number_is_a_job_number():
    """Jobs made on a computer end in its short name: Time Machine and the backup catalogue take them too."""
    from mister_plis.backup import JOB_ID

    assert JOB_ID.match("20261019-142301-a1b2c3") and JOB_ID.match("20261201-120311-07475e-ola-s-macbook")
    assert JOB_ID.match("20261201-120311-07475e-ola-s-macbook-2")
    assert not JOB_ID.match("20261201-120311-07475e-") and not JOB_ID.match("20261201-120311-07475e-Ola")
    assert not JOB_ID.match("20261201-120311-07475e/../x") and not JOB_ID.match("projects.json")
