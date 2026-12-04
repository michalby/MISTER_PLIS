"""The inventory on MISTER PLIS on its own (role = "standalone", standalone.py): its copy synced with GitHub directly,
through GitHub's API, without git — against a GitHub kept in memory. Each change one commit with the person's name; a
cell changed on GitHub meanwhile comes back as a conflict; a branch that moves during a sync is caught up with; offline,
nothing is lost."""

import base64
import hashlib
import json
import re

import pytest

from mister_plis import github
from modules.inventory import standalone
from modules.inventory import sync as client_sync
from modules.inventory.service import Consumables, Inventory
from modules.inventory.tests.test_reagents import XLSX, make_workbook


class Response:
    def __init__(self, status: int, body=None, content: bytes = b""):
        self.status_code, self._body, self.content = status, body, content
        self.text = json.dumps(body) if body is not None else content.decode("utf-8", "replace")

    def json(self):
        return self._body


class FakeGitHub:
    """Blobs, trees, commits and one branch of owner/repo, as GitHub's API serves them."""

    def __init__(self, files: dict[str, bytes]):
        self.objects: dict[str, dict] = {}
        self.blobs: dict[str, bytes] = {}
        self.ref: str | None = None
        self.offline = False
        self.before_move = None  # called once before the branch is moved (someone else pushes meanwhile)
        if files:
            self.ref = self.commit_files(files, "start", None)

    def _sha(self, kind: str, data: str) -> str:
        return hashlib.sha1(f"{kind}{data}{len(self.objects)}".encode()).hexdigest()

    def add_blob(self, data: bytes) -> str:
        sha = github.blob_id(data)
        self.blobs[sha] = data
        return sha

    def add_tree(self, files: dict[str, str]) -> str:
        sha = self._sha("tree", json.dumps(files, sort_keys=True))
        self.objects[sha] = {"type": "tree", "files": dict(files)}
        return sha

    def add_commit(self, message, tree, parents, author="t") -> str:
        sha = self._sha("commit", message + tree)
        self.objects[sha] = {"type": "commit", "tree": tree, "parents": parents, "message": message, "author": author}
        return sha

    def commit_files(self, files: dict[str, bytes], message: str, parent: str | None, author: str = "t") -> str:
        base = dict(self.objects[self.objects[parent]["tree"]]["files"]) if parent else {}
        base.update({p: self.add_blob(d) for p, d in files.items()})
        return self.add_commit(message, self.add_tree(base), [parent] if parent else [], author)

    def files(self, commit: str | None = None) -> dict[str, bytes]:
        tree = self.objects[self.objects[commit or self.ref]["tree"]]["files"]
        return {p: self.blobs[s] for p, s in tree.items()}

    def log(self) -> list[dict]:
        out, c = [], self.ref
        while c:
            out.append(self.objects[c])
            c = (self.objects[c]["parents"] or [None])[0]
        return out

    def descends(self, commit: str, ancestor: str | None) -> bool:
        while commit:
            if commit == ancestor:
                return True
            commit = (self.objects[commit]["parents"] or [None])[0]
        return False

    # the http client
    def request(self, method, url, json=None, headers=None):
        if self.offline:
            raise OSError("no network")
        path = url.split("/repos/owner/inventory", 1)[1]
        if method == "GET" and path == "":
            return Response(200, {"full_name": "owner/inventory"})
        if method == "GET" and path.startswith("/git/ref/heads/"):
            return Response(200, {"object": {"sha": self.ref}}) if self.ref else Response(404, {"message": "Not Found"})
        if method == "GET" and path.startswith("/git/commits/"):
            c = self.objects[path.rsplit("/", 1)[1]]
            return Response(200, {"tree": {"sha": c["tree"]}})
        if method == "GET" and path.startswith("/git/trees/"):
            t = self.objects[path.rsplit("/", 1)[1].split("?")[0]]
            return Response(200, {"tree": [{"path": p, "sha": s, "type": "blob"} for p, s in t["files"].items()]})
        if method == "GET" and path.startswith("/git/blobs/"):
            data = self.blobs[path.rsplit("/", 1)[1]]
            return Response(200, {"content": base64.b64encode(data).decode(), "encoding": "base64"})
        if method == "GET" and path.startswith("/contents/"):
            p = re.sub(r"\?.*", "", path[len("/contents/"):])
            from urllib.parse import unquote

            data = self.files().get(unquote(p))
            return Response(200, content=data) if data is not None else Response(404, {"message": "Not Found"})
        if method == "POST" and path == "/git/blobs":
            return Response(201, {"sha": self.add_blob(base64.b64decode(json["content"]))})
        if method == "POST" and path == "/git/trees":
            files = dict(self.objects[json["base_tree"]]["files"]) if json.get("base_tree") else {}
            for e in json["tree"]:
                if e["sha"] is None:
                    files.pop(e["path"], None)
                else:
                    files[e["path"]] = e["sha"]
            return Response(201, {"sha": self.add_tree(files)})
        if method == "POST" and path == "/git/commits":
            return Response(201, {"sha": self.add_commit(json["message"], json["tree"], json["parents"], json["author"]["name"])})
        if method == "PATCH" and path.startswith("/git/refs/heads/"):
            if self.before_move is not None:
                hook, self.before_move = self.before_move, None
                hook()
            if not self.descends(json["sha"], self.ref):
                return Response(422, {"message": "Update is not a fast forward"})
            self.ref = json["sha"]
            return Response(200, {"object": {"sha": self.ref}})
        raise AssertionError(f"unexpected {method} {path}")


def computer(tmp_path, name: str, gh: FakeGitHub) -> Inventory:
    """MISTER PLIS on its own on one computer: the inventory's copy, synced with ``gh``."""
    inv = Inventory(tmp_path / name, "https://github.com/owner/inventory", "main", root=tmp_path / name / "inventory")
    inv.copy_mode = True
    engine = standalone.GitHubSync(inv, http=gh)
    inv.fetch_file, inv.call_server = engine.fetch_file, engine.call
    Consumables(inv)
    return inv


@pytest.fixture
def gh(tmp_path):
    seed = tmp_path / "seed"
    seed.mkdir()
    make_workbook(seed)
    return FakeGitHub({XLSX: (seed / XLSX).read_bytes(), "AGENTS.md": b"notes\n"})


def test_changes_made_here_reach_github_one_commit_each(tmp_path, gh):
    a = computer(tmp_path, "a", gh)
    r = a.sync()
    assert r["ok"], r
    assert a.get("1")["name_pl"] == "aceton"
    assert "consumables.xlsx" in gh.files()  # started on GitHub, as the lab's server starts it
    assert not (a.repo / "AGENTS.md").exists()  # only what the pages read comes here

    a.save({"storage_exact_location": "szafa A"}, "Ola", "1", base={"storage_exact_location": None})
    a.save({"name_pl": "etanol"}, "Ola")  # a new reagent, offline
    assert a.status()["queued"] == 2
    assert a.sync()["ok"]
    assert a.status()["queued"] == 0
    subjects = [c["message"].split("\n")[0] for c in gh.log()]
    assert subjects[0].startswith("Add label_no 4 etanol") and subjects[1].startswith("label_no 1 aceton: storage_exact_location")
    assert gh.log()[0]["author"] == "Ola" and "Reagent: 4" in gh.log()[0]["message"]
    assert a.get("4")["name_pl"] == "etanol" and a.get("1")["storage_exact_location"] == "szafa A"
    assert a.sync()["steps"][0]["name"] == "nothing new on GitHub, nothing to send"


def test_a_cell_changed_on_github_meanwhile_is_a_conflict_the_rest_goes_in(tmp_path, gh):
    a, b = computer(tmp_path, "a", gh), computer(tmp_path, "b", gh)
    a.sync()
    b.sync()
    b.save({"storage_exact_location": "szafa B"}, "Ewa", "1", base={"storage_exact_location": None})
    assert b.sync()["ok"]
    a.save({"storage_exact_location": "szafa A", "cas_no": "67-64-1x"}, "Ola", "1",
           base={"storage_exact_location": None, "cas_no": "67-64-1"})
    r = a.sync()
    assert r["ok"] and any("not taken" in s["name"] for s in r["steps"])
    assert a.get("1")["storage_exact_location"] == "szafa B" and a.get("1")["cas_no"] == "67-64-1x"
    c = client_sync.conflicts(standalone._ns(a))
    assert len(c) == 1 and c[0]["yours"] == {"storage_exact_location": "szafa A"}
    client_sync.resolve(standalone._ns(a), c[0]["id"], "yours")  # keep mine: sent again over GitHub's
    assert a.sync()["ok"]
    assert a.get("1")["storage_exact_location"] == "szafa A"


def test_a_branch_moved_during_the_sync_is_caught_up_with(tmp_path, gh):
    a, b = computer(tmp_path, "a", gh), computer(tmp_path, "b", gh)
    a.sync()
    b.sync()
    b.save({"cas_no": "1-1-1"}, "Ewa", "2", base={"cas_no": None})
    a.save({"cas_no": "2-2-2"}, "Ola", "3", base={"cas_no": None})
    gh.before_move = lambda: b.github._once(None)  # Ewa's change lands while Ola's is on its way
    assert a.sync()["ok"]
    assert a.get("2")["cas_no"] == "1-1-1" and a.get("3")["cas_no"] == "2-2-2"
    assert [c["author"] for c in gh.log()[:2]] == ["Ola", "Ewa"]


def test_offline_nothing_is_lost(tmp_path, gh):
    a = computer(tmp_path, "a", gh)
    a.sync()
    a.save({"cas_no": "9-9-9"}, "Ola", "3", base={"cas_no": None})
    gh.offline = True
    r = a.sync()
    assert not r["ok"] and a.status()["offline"] and a.status()["queued"] == 1
    assert a.get("3")["cas_no"] == "9-9-9"  # still shown here
    gh.offline = False
    assert a.sync()["ok"] and a.status()["queued"] == 0 and not a.status()["offline"]


def test_notes_with_files_and_what_only_the_repository_does_go_to_github_at_once(tmp_path, gh):
    a = computer(tmp_path, "a", gh)
    a.sync()
    note = a.add_info("Zostały dwie butelki", "Ola", reagent="1", files=[("label.txt", b"a label")])
    assert f"info/{note['id']}.json" in gh.files() and f"info/files/{note['id']}/label.txt" in gh.files()
    path, _ = a.info_file(note["id"], "label.txt")  # fetched from GitHub when first opened
    assert path.read_bytes() == b"a label"
    a.set_info(note["id"], "done", "Ola")
    assert json.loads(gh.files()[f"info/{note['id']}.json"])["status"] == "done"
    assert a.infos()[0]["status"] == "done"


def test_another_repository_waits_for_the_changes_here(tmp_path, gh):
    a = computer(tmp_path, "a", gh)
    a.sync()
    a.save({"cas_no": "9-9-9"}, "Ola", "3", base={"cas_no": None})
    with pytest.raises(Exception, match="haven't reached"):
        a.set_repository("other/inventory")
    a.sync()
    out = a.set_repository("other/inventory")
    assert out["changed"] and out["kept"] and a.url == "https://github.com/other/inventory"
    assert not a.xlsx.exists()  # the new one comes in at the next sync


def test_addresses():
    assert github.parse("owner/repo") == ("github.com", "owner", "repo")
    assert github.parse("https://github.com/owner/repo.git") == ("github.com", "owner", "repo")
    assert github.parse("github.example.org/a/b") == ("github.example.org", "a", "b")
    with pytest.raises(Exception):
        github.parse("not an address")
