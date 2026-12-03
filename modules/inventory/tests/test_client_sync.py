"""The inventory and the notebook on a computer (Module.sync): a copy of the server's, the
reagents edited offline and sent back cell by cell, a conflict kept for the person to decide, no git on the computer."""

import subprocess
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from modules.inventory.service import Consumables, Inventory
from modules.inventory.sync import SYNC as INVENTORY_SYNC
from modules.inventory.tests.test_reagents import make_workbook
from modules.notebook.service import Notebook
from modules.notebook.sync import SYNC as NOTEBOOK_SYNC


PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000105fe0ddf7a0000000049454e44ae426082")


class Specs:
    def __init__(self, items):
        self.items = items

    def sync_specs(self):
        return self.items


@pytest.fixture
def pair(client, tmp_path, monkeypatch):
    """The lab's server with an inventory and a notebook of its own, and a computer with copies of them."""
    from mister_plis import app as app_module
    from mister_plis.jobs import JobManager, UploadStore
    from mister_plis.runners import LocalRunner
    from mister_plis.sync.client import SyncClient

    server_inv = Inventory(tmp_path / "server")
    server_inv.ensure()
    make_workbook(server_inv.repo)
    server_inv.commit("start", "t")
    server_svc = SimpleNamespace(inventory=server_inv, consumables=Consumables(server_inv))

    vault = tmp_path / "server-notes" / "vault"
    (vault / "Protocols").mkdir(parents=True)
    (vault / "Protocols" / "Buffer A.md").write_text("# Buffer A\n\nTris 50 mM, see [[Buffer B]].\n", encoding="utf-8")
    (vault / "Protocols" / "Buffer B.md").write_text("# Buffer B\n\nNaCl 150 mM.\n", encoding="utf-8")
    (vault / "Private").mkdir()
    (vault / "Private" / "diary.md").write_text("not shown\n", encoding="utf-8")
    run = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *a],  # noqa: E731
                                    cwd=vault, check=True, capture_output=True)
    run("init", "-q")
    run("add", "-A")
    run("commit", "-qm", "notes")
    nb = Notebook(tmp_path, "", "main", root=vault.parent)
    nb.url = "https://example.invalid/notes.git"  # as if it came from GitHub
    nb._save_settings(folders=["Protocols"])
    nb.index = nb.build_index()  # as the server does after its sync
    monkeypatch.setattr(app_module.modules, "sync_specs",
                        lambda: [("inventory", INVENTORY_SYNC, server_svc), ("notebook", NOTEBOOK_SYNC, nb)])

    computer_inv = Inventory(tmp_path / "computer" / "data", root=tmp_path / "computer" / "inventory")
    computer_inv.copy_mode = True
    computer_svc = SimpleNamespace(inventory=computer_inv, consumables=Consumables(computer_inv))
    computer_nb = Notebook(tmp_path / "computer" / "data", "", "main", root=tmp_path / "computer" / "notebook")
    computer_nb.copy_mode = True
    jobs = JobManager(tmp_path / "computer" / "storage", UploadStore(tmp_path / "computer" / "uploads"), runner=LocalRunner(1))

    def connect(address, token):
        c = TestClient(app_module.app, base_url=address)
        if token:
            c.headers["Authorization"] = f"Bearer {token}"
        return c

    sc = SyncClient(tmp_path / "computer" / "data", tmp_path / "computer" / "secrets", jobs, connect=connect)
    sc.modules = Specs([("inventory", INVENTORY_SYNC, computer_svc), ("notebook", NOTEBOOK_SYNC, computer_nb)])
    sc.pair("http://testserver", "Ola", "", "Ola's MacBook")
    yield SimpleNamespace(sc=sc, server=server_inv, computer=computer_inv, nb=computer_nb)
    app_module.sync_svc.devices.file.unlink(missing_ok=True)


def test_the_computer_gets_a_copy_and_never_calls_git(pair, monkeypatch):
    from mister_plis import gitutil

    calls = []
    real = gitutil.run
    monkeypatch.setattr(gitutil, "run", lambda *a, **k: calls.append(k.get("cwd")) or real(*a, **k))
    assert pair.sc.sync_once()["ok"]
    assert pair.computer.get("1", "pl")["_title"] == "aceton"
    assert not (pair.computer.repo / ".git").exists()
    mine = str(pair.computer.root.parent)  # <tmp>/computer
    assert not [c for c in calls if str(c).startswith(mine)], calls  # git only ever ran in the server's folders
    # the notebook: the shown folders only, indexed, read-only
    assert pair.nb.enabled and set(pair.nb.index.notes) == {"Protocols/Buffer A", "Protocols/Buffer B"}
    assert not (pair.nb.vault / "Private").exists()
    with pytest.raises(Exception, match="lab's server"):
        pair.nb.sync()


def test_offline_edits_reach_the_server_cell_by_cell(pair):
    sc, server, computer = pair.sc, pair.server, pair.computer
    sc.sync_once()
    computer.save({"storage_exact_location": "computer shelf"}, "Ola", "1")
    computer.save({"storage_exact_location": "from the computer", "cas_no": "108-95-2"}, "Ola", "3")
    new = computer.save({"name_pl": "glicerol", "name_en": "glycerol"}, "Ola")
    assert computer.history() == []  # no history on the computer: it is the server's
    server.save({"storage_exact_location": "from the server"}, "Ada", "3")  # meanwhile, on the server
    r = sc.sync_once()
    assert r["ok"], r
    assert server.get("1", "pl")["storage_exact_location"] == "computer shelf"
    assert server.get("3", "pl")["storage_exact_location"] == "from the server"  # theirs kept…
    assert server.get("3", "pl")["cas_no"] == "108-95-2"  # …and the rest of the change went in
    assert server.history("1")[0]["author"] == "Ola"
    assert any(i["_title"] == "glicerol" for i in server.items("pl"))
    assert new["id"] in {i["id"] for i in computer.items("pl")}
    # the computer's copy is the server's again, and the clash waits for the person
    assert computer.get("3", "pl")["storage_exact_location"] == "from the server"
    clashes = sc.conflicts()
    assert len(clashes) == 1 and clashes[0]["yours"] == {"storage_exact_location": "from the computer"}
    assert clashes[0]["theirs"] == {"storage_exact_location": "from the server"}
    sc.resolve("inventory", clashes[0]["id"], "yours")
    sc.sync_once()
    assert server.get("3", "pl")["storage_exact_location"] == "from the computer" and sc.conflicts() == []
    assert sc.sync_once()["ok"] and not INVENTORY_SYNC.pending_ops(SimpleNamespace(inventory=computer))


def test_what_only_the_server_does_is_refused_on_a_computer(pair):
    pair.sc.sync_once()
    for fn in (lambda: pair.computer.set_columns([], {}), lambda: pair.computer.sync("Ola"),
               lambda: pair.computer.delete_info("x")):
        with pytest.raises(Exception, match="lab's server"):
            fn()


def test_a_change_made_during_a_sync_stays_in_sight(pair):
    """The new copy from the server doesn't hide a change still waiting to be sent: it is put on the copy again."""
    from modules.inventory import sync as inv_sync

    sc, computer = pair.sc, pair.computer
    sc.sync_once()
    real = inv_sync.ops_done

    def meanwhile(svc, results):  # the person edits while the sync runs: after the push, before the new copy
        real(svc, results)
        computer.save({"storage_exact_location": "edited during the sync"}, "Ola", "2")

    inv_sync.SYNC.ops_done = meanwhile
    try:
        computer.save({"storage_exact_location": "first"}, "Ola", "1")
        assert sc.sync_once()["ok"]
    finally:
        inv_sync.SYNC.ops_done = real
    assert computer.get("2", "pl")["storage_exact_location"] == "edited during the sync"  # still shown
    assert len(inv_sync.pending_ops(SimpleNamespace(inventory=computer))) == 1  # once, not twice
    assert sc.sync_once()["ok"]
    assert pair.server.get("2", "pl")["storage_exact_location"] == "edited during the sync"


def test_an_edit_of_a_row_added_on_the_computer_reaches_that_row(pair):
    """A row added on the computer and edited before the server numbered it: the edit lands on it, never on the row the
    server has under the computer's number — in one batch, and when made while the sync runs."""
    from modules.inventory import sync as inv_sync

    sc, server, computer = pair.sc, pair.server, pair.computer
    sc.sync_once()
    new = computer.save({"name_pl": "glicerol"}, "Ola")
    computer.save({"cas_no": "56-81-5"}, "Ola", new["id"])
    server.save({"name_pl": "etanol"}, "Ada")  # meanwhile the server gave that number to another row
    assert new["id"] == "4" and server.get("4", "pl")["_title"] == "etanol"
    real = inv_sync.ops_done

    def meanwhile(svc, results):  # edited after the server answered, before the new copy came
        real(svc, results)
        computer.save({"storage_exact_location": "szafa G"}, "Ola", "4")

    inv_sync.SYNC.ops_done = meanwhile
    try:
        assert sc.sync_once()["ok"]
    finally:
        inv_sync.SYNC.ops_done = real
    assert sc.sync_once()["ok"]
    gl = next(i for i in server.items("pl") if i["_title"] == "glicerol")
    assert gl["id"] == "5" and gl["cas_no"] == "56-81-5" and gl["storage_exact_location"] == "szafa G"
    assert server.get("4", "pl")["cas_no"] is None and server.get("4", "pl")["storage_exact_location"] is None
    assert sc.conflicts() == [] and computer.get("5", "pl")["_title"] == "glicerol"


def test_the_server_maps_a_new_row_across_batches_and_refuses_a_number_the_client_made(pair):
    from modules.inventory.sync import apply_ops

    svc = SimpleNamespace(inventory=pair.server, consumables=None)
    who = SimpleNamespace(name="Ola")
    pair.server.save({"name_pl": "etanol"}, "Ada")  # the server's 4
    add = {"id": "a", "book": "reagents", "kind": "save", "rid": "", "local_rid": "4", "origin": "o1", "values": {"name_pl": "glicerol"}}
    assert apply_ops(svc, [add], who)[0]["rid"] == "5"
    edit = {"id": "b", "book": "reagents", "kind": "save", "rid": "new:4", "origin": "o1", "values": {"cas_no": "56-81-5"}, "base": {}}
    r = apply_ops(svc, [edit], who)[0]
    assert r["status"] == "applied" and r["rid"] == "5" and pair.server.get("5")["cas_no"] == "56-81-5"
    assert apply_ops(svc, [add], who)[0] == {"id": "a", "status": "applied", "again": True, "rid": "5"}
    assert apply_ops(svc, [{**edit, "id": "c", "origin": "o2"}], who)[0]["status"] == "refused"  # another computer's 4
    # an older client (no origin) naming the row it added in this batch by its own number: refused, not misplaced
    old_add = {"id": "d", "book": "reagents", "kind": "save", "rid": "", "local_rid": "5", "values": {"name_pl": "kwas"}}
    old_edit = {"id": "e", "book": "reagents", "kind": "save", "rid": "5", "values": {"cas_no": "x"}, "base": {}}
    rs = apply_ops(svc, [old_add, old_edit], who)
    assert rs[0]["rid"] == "6" and rs[1]["status"] == "refused" and pair.server.get("5")["cas_no"] == "56-81-5"


def test_the_copy_holds_only_the_inventory(pair):
    (pair.server.repo / "data").mkdir()
    (pair.server.repo / "data" / "scan.pdf").write_bytes(b"%PDF big")
    note = pair.server.add_info("a note", "Ada", files=[("shelf.png", PNG), ("list.pdf", b"%PDF-1.4 x")])
    pair.server.commit("data", "t")
    assert pair.sc.sync_once()["ok"]
    have = {p.relative_to(pair.computer.repo).as_posix() for p in pair.computer.repo.rglob("*") if p.is_file()}
    assert "data/scan.pdf" not in have and "AGENTS.md" not in have
    assert "wykaz_odczynnikow_kompletny.xlsx" in have and any(h.startswith("info/") for h in have)
    assert not any(h.startswith("info/files/") for h in have)  # a note's files: fetched when someone opens one
    pair.computer.fetch_file = lambda rel, dest: pair.sc.module_file("inventory", rel, dest)
    path, media = pair.computer.info_file(note["id"], "list.pdf")
    assert path.read_bytes() == b"%PDF-1.4 x" and media == "application/pdf"
    assert pair.computer.repo not in path.parents  # kept beside the copy: the next snapshot doesn't touch it
    pair.computer.fetch_file = lambda rel, dest: pytest.fail("fetched twice")
    assert pair.computer.info_file(note["id"], "list.pdf")[0] == path
    with pytest.raises(Exception, match="isn't here"):
        pair.computer.info_file(note["id"], "../../secrets.json")
    with pytest.raises(Exception, match="isn't on the lab's server"):
        pair.sc.module_file("inventory", f"info/{note['id']}/nothing.png", path.with_name("x"))
    assert not path.with_name("x").exists()


def test_a_note_with_files_and_a_reply_go_from_the_computer_to_the_server(pair):
    pair.sc.sync_once()
    computer = pair.computer
    with pytest.raises(Exception, match="lab's server"):  # not wired to the server: refused, as before
        computer.add_info("label photo", "Ola", files=[("label.png", PNG)])
    computer.call_server = lambda name, fields, files: pair.sc.module_call("inventory", name, fields, files)
    computer.fetch_file = lambda rel, dest: pair.sc.module_file("inventory", rel, dest)
    note = computer.add_info("label photo", "someone", reagent="1", files=[("label.png", PNG)])
    on_server = next(i for i in pair.server.infos() if i["id"] == note["id"])
    assert on_server["user"] == "Ola" and on_server["files"][0]["name"] == "label.png"  # as the paired person
    assert [i["id"] for i in computer.infos("1")] == [note["id"]]  # shown here before the next sync
    assert computer.info_file(note["id"], "label.png")[0].read_bytes() == pair.server.info_file(note["id"], "label.png")[0].read_bytes()
    computer.reply_info(note["id"], "Ola", "and the SDS", files=[("sds.pdf", b"%PDF-1.4 y")])
    thread = next(i for i in pair.server.infos() if i["id"] == note["id"])["thread"]
    assert thread[-1]["text"] == "and the SDS" and thread[-1]["files"][0]["name"] == "sds.pdf"
    assert computer.infos("1")[0]["thread"][-1]["text"] == "and the SDS"
    computer.add_info("just text", "Ola")  # without files: queued, as before
    assert [o["kind"] for o in INVENTORY_SYNC.pending_ops(SimpleNamespace(inventory=computer))] == ["info"]
    with pytest.raises(Exception, match="doesn't know"):
        pair.sc.module_call("inventory", "delete_info", {"id": note["id"]})
