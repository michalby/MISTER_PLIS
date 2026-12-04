"""The reagents and consumables on MISTER PLIS on its own (``role = "standalone"``: the MISTER PLIS app without a lab
server), synced with the lab's GitHub repository directly — without git, through GitHub's API (mister_plis/github.py).

It is the client's way (sync.py), with GitHub standing in for the lab's server:

- **This computer edits its copy** (``repo/``: the workbooks, their CSVs, their settings, the notes from the lab) and
  each change waits as an operation in ``client-outbox.json``, as on a client. Nothing needs the network.
- **A sync** reads the branch's newest commit from GitHub, downloads the files the pages use into a work folder
  (``github-work/``: unchanged files come from ``github-cache/``), and applies the waiting changes there with the
  inventory's own code, as the lab's server would (``sync.apply_ops``): **each change one commit on GitHub**, with the
  person's name, its subject and trailers, as the server writes them. A cell changed on GitHub meanwhile is left as it
  is and comes back as a conflict (``client-conflicts.json``: keep yours or GitHub's, on Settings → Reagents &
  consumables). Then the branch is moved forward (never forced); if it moved on GitHub meanwhile, the sync starts
  again from GitHub's newest. Only then is the work folder's copy taken in, and changes made during the sync are put
  on it again.
- **What a server alone does** — a note with files or a reply, a note dealt with or deleted, the columns, starting an
  empty inventory — is done on GitHub at once, the same way (:meth:`GitHubSync.direct`); it needs GitHub reachable.
- **Its state** is ``github.json`` (the commit the copy came from, when it last synced and sent, the last problem).
"""

from __future__ import annotations

import io
import json
import re
import shutil
import tarfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from mister_plis import github
from mister_plis.errors import ToolError

from . import sync as client_sync

STATE = "github.json"
WORK = "github-work"
CACHE = "github-cache"
PERSON = SimpleNamespace(name="")  # each change keeps the name it was made under (op["user"])
TRIES = 4
OWN_FILES = (client_sync.APPLIED, client_sync.GIVEN)  # kept with the copy; the work folder's are taken in on success
SHARED = re.compile(r"mister_plis[^/]*\.json|info/[^/]+\.json")


def _ns(inv):
    return SimpleNamespace(inventory=inv)


class GitHubSync:
    def __init__(self, inv, http=None):
        self.inv = inv  # the reagents (the main inventory): owns the copy, the outbox and the settings
        self.http = http  # tests give a fake GitHub
        self.lock = threading.Lock()  # one sync at a time
        self.inv.github = self

    # ---- state ----
    @property
    def state_file(self) -> Path:
        return self.inv.root / STATE

    def state(self) -> dict:
        try:
            d = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        return d if isinstance(d, dict) else {}

    def _save_state(self, **changes) -> None:
        d = {**self.state(), **changes}
        self.inv.root.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
        tmp.replace(self.state_file)

    def gh(self) -> github.GitHub:
        if not self.inv.url:
            raise ToolError("No repository is set: choose one on Settings → Reagents & consumables.")
        return github.GitHub(self.inv.url, http=self.http)

    def has_token(self) -> bool:
        try:
            return bool(self.gh().token)
        except ToolError:
            return False

    def status_extra(self) -> dict:
        st = self.state()
        ops = client_sync.pending_ops(_ns(self.inv))
        return {"standalone": True, "token": self.has_token(), "queued": len(ops),
                "conflicts": len(client_sync.conflicts(_ns(self.inv))), "ahead": len(ops), "behind": 0,
                "waiting_since": min((float(o.get("at") or 0) for o in ops), default=None) if ops else None,
                "synced_at": st.get("synced_at"), "pushed_at": st.get("pushed_at"), "commit": st.get("head") or "",
                "offline": bool(st.get("offline")), "offline_why": st.get("offline_why") or "",
                "last_error": st.get("last_error") or self.inv.last_error, "push": True}

    # ---- the repository ----
    def set_repository(self, url: str, branch: str = "main") -> dict:
        """Another repository (or none). Refused while changes made here haven't reached the current one; the copy
        synced from it is kept, renamed ``repo.before-<date>``."""
        from mister_plis import gitutil

        inv = self.inv
        url = github.address(*github.parse(url)) if str(url or "").strip() else ""
        branch = gitutil.check_branch(branch)
        with self.lock, inv.lock:
            if (url, branch) == (inv.url, inv.branch):
                inv.save_settings(repo=url, branch=branch)
                return {"changed": False, "kept": ""}
            waiting = client_sync.pending_ops(_ns(inv))
            if waiting and inv.url:
                raise ToolError(f"{len(waiting)} change(s) made here haven't reached the current repository yet. Sync "
                                "first, then change the repository.")
            kept = str(gitutil.set_aside(inv.repo)) if inv.repo.exists() and self.state().get("head") else ""
            inv.url, inv.branch = url, branch
            for o in inv.others:
                o.url, o.branch = url, branch
            for c in inv.catalogues():
                c._book = None
            inv.last_error = ""
            for name in (client_sync.CONFLICTS, client_sync.NEW_ROWS, STATE, *OWN_FILES):
                (inv.root / name).unlink(missing_ok=True)
            shutil.rmtree(inv.root / CACHE, ignore_errors=True)
            inv.save_settings(repo=url, branch=branch, synced_at=None, pushed_at=None)
        return {"changed": True, "kept": kept}

    def history(self, rid: str = "", limit: int = 100) -> list[dict]:
        """The branch's newest commits, from GitHub (a row's own history needs the lab's server: none here)."""
        if rid or not self.inv.url:
            return []
        try:
            r = self.gh().request("GET", f"/commits?sha={self.inv.branch}&per_page={max(1, min(limit, 100))}", ok=(200,))
        except ToolError:
            return []
        out = []
        for c in r.json() if isinstance(r.json(), list) else []:
            info = c.get("commit") or {}
            who = info.get("author") or {}
            try:
                at = int(time.mktime(time.strptime(str(who.get("date") or "")[:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone)
            except ValueError:
                at = 0
            out.append({"id": c.get("sha", ""), "short": str(c.get("sha", ""))[:7], "author": who.get("name") or "",
                        "at": at, "subject": str(info.get("message") or "").split("\n", 1)[0]})
        return out

    def fetch_file(self, rel: str, dest: Path) -> None:
        """A note's file (``info/<note id>/<name>``), from GitHub when first opened."""
        parts = rel.split("/")
        if len(parts) != 3 or parts[0] != "info":
            raise ToolError("That file isn't here.")
        data = self.gh().raw(f"info/files/{parts[1]}/{parts[2]}", self.inv.branch)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        tmp.write_bytes(data)
        tmp.replace(dest)

    # ---- syncing ----
    def sync(self, user: str = "") -> dict:
        try:
            out = self._round()
        except github.Unreachable as e:
            self._save_state(offline=True, offline_why=str(e))
            return {"ok": False, "steps": [{"name": "GitHub can't be reached: the changes made here wait", "ok": False,
                                            "output": str(e)}], "status": self.inv.status()}
        except ToolError as e:
            self._save_state(last_error=str(e), offline=False, offline_why="")
            return {"ok": False, "steps": [{"name": "sync with GitHub", "ok": False, "output": str(e)}],
                    "status": self.inv.status()}
        steps = [{"name": s, "ok": True, "output": ""} for s in out["steps"]]
        return {"ok": True, "steps": steps, "status": self.inv.status()}

    def call(self, name: str, fields: dict, files: list) -> dict:
        """A note with files, or a reply: written on GitHub now (it needs GitHub reachable)."""
        return self._round(extra=lambda a: client_sync.call(_ns(a), name, fields, files, PERSON))["result"]

    def direct(self, book: str, method: str, *args, **kw):
        """What only the repository's own copy does (a note dealt with or deleted, the columns, an empty inventory):
        done on GitHub now, then the copy here follows."""
        def act(a):
            cat = {c.BOOK: c for c in a.catalogues()}.get(book)
            if cat is None:
                raise ToolError("This inventory has no such workbook.")
            return getattr(cat, method)(*args, **kw)
        return self._round(extra=act)["result"]

    def _round(self, extra=None) -> dict:
        if not self.lock.acquire(timeout=600):
            raise ToolError("Another sync is still running. Try again in a moment.")
        try:
            for attempt in range(TRIES):
                try:
                    return self._once(extra)
                except github.Moved:
                    if attempt == TRIES - 1:
                        raise ToolError("The repository kept changing on GitHub during the sync. Try again in a moment.") from None
        finally:
            self.lock.release()
        raise AssertionError("unreachable")  # pragma: no cover

    def _once(self, extra) -> dict:
        inv = self.inv
        gh = self.gh()
        head = gh.head(inv.branch)
        ops = client_sync.pending_ops(_ns(inv))
        st = self.state()
        if head and head == st.get("head") and not ops and extra is None and inv.xlsx.exists():
            self._done(st, pushed=False)
            return {"steps": ["nothing new on GitHub, nothing to send"], "result": None}
        tree, listing = gh.tree_of(head) if head else (None, {})
        work = inv.root / WORK
        shutil.rmtree(work, ignore_errors=True)
        (work / "repo").mkdir(parents=True)
        for name in OWN_FILES:
            if (inv.root / name).is_file():
                shutil.copy2(inv.root / name, work / name)
        a = _applier(inv, work)
        cache = inv.root / CACHE
        cache.mkdir(parents=True, exist_ok=True)

        def bring(path: str) -> None:
            sha = listing[path]
            kept = cache / sha
            data = kept.read_bytes() if kept.is_file() else None
            if data is None or github.blob_id(data) != sha:
                data = gh.blob(sha)
                kept.write_bytes(data)
            target = a.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

        for p in [p for p in listing if SHARED.fullmatch(p)]:  # the settings first: they name the workbooks
            bring(p)
        books = {n for c in a.catalogues() for n in (c.config()["workbook"], c.config()["csv"])}
        for p in sorted(books & set(listing)):
            bring(p)
        for c in a.catalogues():
            c._book = None
        files = _files(a.repo)
        chain = {"head": head, "tree": tree, "commits": 0}

        def commit(subject: str, author: str = "", trailers: list[str] | None = None) -> str | None:
            now = _files(a.repo)
            changed = {p: d for p, d in now.items() if files.get(p) != d}
            gone = [p for p in files if p not in now]
            if not changed and not gone:
                return None
            blobs = {p: gh.make_blob(d) for p, d in changed.items()}
            tree2 = gh.make_tree(chain["tree"], {**blobs, **{p: None for p in gone}})
            msg = subject + ("\n\n" + "\n".join(trailers) if trailers else "")
            from .service import EMAIL, _line

            chain["head"] = gh.make_commit(msg, tree2, chain["head"], _line(author, 60) or "Someone without a name", EMAIL)
            chain["tree"] = tree2
            chain["commits"] += 1
            files.clear()
            files.update(now)
            return chain["head"]

        for c in a.catalogues():
            c.commit = commit
        if a.xlsx.exists():  # a workbook the repository hasn't got yet (the consumables') starts, as on the server
            for o in a.others:
                o.book()
        results = client_sync.apply_ops(_ns(a), ops, PERSON) if ops else []
        result = extra(a) if extra is not None else None
        if chain["commits"]:
            gh.move_branch(inv.branch, chain["head"], head)  # github.Moved: the caller starts again
        # GitHub has it: the copy here follows, and what was waiting is done
        for name in OWN_FILES:
            if (work / name).is_file():
                shutil.copy2(work / name, inv.root / name)
        client_sync.ops_done(_ns(inv), results)
        client_sync.apply_snapshot(_ns(inv), chain["head"] or "", _tar(a))
        _prune(cache, listing)
        shutil.rmtree(work, ignore_errors=True)
        self._save_state(head=chain["head"])
        self._done(self.state(), pushed=bool(chain["commits"]))
        steps = []
        if chain["commits"]:
            steps.append(f"{chain['commits']} change(s) sent to GitHub")
        clashes = sum(1 for r in results if r.get("status") in ("conflict", "refused"))
        if clashes:
            steps.append(f"{clashes} change(s) not taken: changed on GitHub meanwhile (see below)")
        steps.append("GitHub's newest copy is here")
        return {"steps": steps, "result": result}

    def _done(self, st: dict, pushed: bool) -> None:
        now = time.time()
        self._save_state(synced_at=now, last_error="", offline=False, offline_why="",
                         **({"pushed_at": now} if pushed else {}))
        self.inv.last_error = ""
        self.inv.save_settings(synced_at=now, **({"pushed_at": now} if pushed else {}))


def _applier(inv, work: Path):
    """The inventory's own code on the work folder, without git: its commits become GitHub's (set by the caller)."""
    from .service import Consumables, Inventory

    a = Inventory(work.parent, "", inv.branch, root=work)
    for o in inv.others:
        if isinstance(o, Consumables):
            Consumables(a)
    for c in a.catalogues():
        c.git = lambda *args, binary=False, **kw: (1, b"" if binary else "")
        c.ensure = lambda: (a.repo.mkdir(parents=True, exist_ok=True), False)[1]
        c.has_commits = lambda: True  # GitHub has them (a new workbook may be started)
        c._push_soon = lambda: None
    return a


def _files(repo: Path) -> dict[str, bytes]:
    out = {}
    for p in sorted(repo.rglob("*")):
        if p.is_file() and not p.is_symlink() and not p.name.startswith(".") and not p.name.endswith(".tmp"):
            out[p.relative_to(repo).as_posix()] = p.read_bytes()
    return out


def _tar(a) -> bytes:
    """What the pages read (sync.shared_files), as the lab's server would send it to a client."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for p in client_sync.shared_files(a):
            tar.add(p, arcname=p.relative_to(a.repo).as_posix(), recursive=False)
    return buf.getvalue()


def _prune(cache: Path, listing: dict) -> None:
    keep = set(listing.values())
    for p in cache.iterdir():
        if p.name not in keep:
            p.unlink(missing_ok=True)
