"""The inventory and the notebook on a laptop (Module.sync; docs/CLIENT_PLAN.md §4.3): a copy of the server's, the
reagents edited offline and sent back cell by cell, a conflict kept for the person to decide, no git on the laptop."""

import subprocess
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from modules.inventory.service import Consumables, Inventory
from modules.inventory.sync import SYNC as INVENTORY_SYNC
from modules.inventory.tests.test_reagents import make_workbook
from modules.notebook.service import Notebook
from modules.notebook.sync import SYNC as NOTEBOOK_SYNC


class Specs:
    def __init__(self, items):
        self.items = items

    def sync_specs(self):
        return self.items


@pytest.fixture
def pair(client, tmp_path, monkeypatch):
    """The lab's server with an inventory and a notebook of its own, and a laptop with copies of them."""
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

    laptop_inv = Inventory(tmp_path / "laptop" / "data", root=tmp_path / "laptop" / "inventory")
    laptop_inv.copy_mode = True
    laptop_svc = SimpleNamespace(inventory=laptop_inv, consumables=Consumables(laptop_inv))
    laptop_nb = Notebook(tmp_path / "laptop" / "data", "", "main", root=tmp_path / "laptop" / "notebook")
    laptop_nb.copy_mode = True
    jobs = JobManager(tmp_path / "laptop" / "storage", UploadStore(tmp_path / "laptop" / "uploads"), runner=LocalRunner(1))

    def connect(address, token):
        c = TestClient(app_module.app, base_url=address)
        if token:
            c.headers["Authorization"] = f"Bearer {token}"
        return c

    sc = SyncClient(tmp_path / "laptop" / "data", tmp_path / "laptop" / "secrets", jobs, connect=connect)
    sc.modules = Specs([("inventory", INVENTORY_SYNC, laptop_svc), ("notebook", NOTEBOOK_SYNC, laptop_nb)])
    sc.pair("http://testserver", "Ola", "", "Ola's MacBook")
    yield SimpleNamespace(sc=sc, server=server_inv, laptop=laptop_inv, nb=laptop_nb)
    app_module.sync_svc.devices.file.unlink(missing_ok=True)


def test_the_laptop_gets_a_copy_and_never_calls_git(pair, monkeypatch):
    from mister_plis import gitutil

    calls = []
    real = gitutil.run
    monkeypatch.setattr(gitutil, "run", lambda *a, **k: calls.append(k.get("cwd")) or real(*a, **k))
    assert pair.sc.sync_once()["ok"]
    assert pair.laptop.get("1", "pl")["_title"] == "aceton"
    assert not (pair.laptop.repo / ".git").exists()
    mine = str(pair.laptop.root.parent)  # <tmp>/laptop
    assert not [c for c in calls if str(c).startswith(mine)], calls  # git only ever ran in the server's folders
    # the notebook: the shown folders only, indexed, read-only
    assert pair.nb.enabled and set(pair.nb.index.notes) == {"Protocols/Buffer A", "Protocols/Buffer B"}
    assert not (pair.nb.vault / "Private").exists()
    with pytest.raises(Exception, match="lab's server"):
        pair.nb.sync()


def test_offline_edits_reach_the_server_cell_by_cell(pair):
    sc, server, laptop = pair.sc, pair.server, pair.laptop
    sc.sync_once()
    laptop.save({"storage_exact_location": "laptop shelf"}, "Ola", "1")
    laptop.save({"storage_exact_location": "from the laptop", "cas_no": "108-95-2"}, "Ola", "3")
    new = laptop.save({"name_pl": "glicerol", "name_en": "glycerol"}, "Ola")
    assert laptop.history() == []  # no history on the laptop: it is the server's
    server.save({"storage_exact_location": "from the server"}, "Ada", "3")  # meanwhile, on the server
    r = sc.sync_once()
    assert r["ok"], r
    assert server.get("1", "pl")["storage_exact_location"] == "laptop shelf"
    assert server.get("3", "pl")["storage_exact_location"] == "from the server"  # theirs kept…
    assert server.get("3", "pl")["cas_no"] == "108-95-2"  # …and the rest of the change went in
    assert server.history("1")[0]["author"] == "Ola"
    assert any(i["_title"] == "glicerol" for i in server.items("pl"))
    assert new["id"] in {i["id"] for i in laptop.items("pl")}
    # the laptop's copy is the server's again, and the clash waits for the person
    assert laptop.get("3", "pl")["storage_exact_location"] == "from the server"
    clashes = sc.conflicts()
    assert len(clashes) == 1 and clashes[0]["yours"] == {"storage_exact_location": "from the laptop"}
    assert clashes[0]["theirs"] == {"storage_exact_location": "from the server"}
    sc.resolve("inventory", clashes[0]["id"], "yours")
    sc.sync_once()
    assert server.get("3", "pl")["storage_exact_location"] == "from the laptop" and sc.conflicts() == []
    assert sc.sync_once()["ok"] and not INVENTORY_SYNC.pending_ops(SimpleNamespace(inventory=laptop))


def test_what_only_the_server_does_is_refused_on_a_laptop(pair):
    pair.sc.sync_once()
    for fn in (lambda: pair.laptop.set_columns([], {}), lambda: pair.laptop.sync("Ola"),
               lambda: pair.laptop.delete_info("x")):
        with pytest.raises(Exception, match="lab's server"):
            fn()
