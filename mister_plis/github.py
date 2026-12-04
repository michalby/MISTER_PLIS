"""GitHub without git: its REST API, for MISTER PLIS on its own (``role = "standalone"``, docs/CLIENT.md), where there is
no git to run (the MISTER PLIS app brings Python and nothing else).

What it is used for: a module's repository read and written file by file (the inventory: its workbooks, their CSVs, the
notes from the lab), each change one commit of its own on GitHub, made from blobs and trees (``Commits``), and a tool
source downloaded as GitHub's archive of a commit (:meth:`GitHub.archive`). The token is the instance's own
(mister_plis/credentials.py: Settings → GitHub on its own; the most specific one for the repository wins).

Only github.com and GitHub Enterprise addresses (``https://<host>/<owner>/<repo>``) work: the API is GitHub's.
"""

from __future__ import annotations

import base64
import hashlib
import io
import os
import re
import shutil
import tarfile
import time
from pathlib import Path

from .errors import ToolError

TIMEOUT = 60
UA = "MISTER-PLIS"
ADDRESS = re.compile(r"^(?:https://)?(?P<host>[A-Za-z0-9.-]+\.[A-Za-z]{2,})/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)(?:\.git)?/?$")
SHORT = re.compile(r"^(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)(?:\.git)?$")


class Unreachable(ToolError):
    """GitHub couldn't be reached (no network, a proxy, a time-out): nothing is lost, it is tried again later."""


class Moved(ToolError):
    """The branch moved on GitHub while a change was being made: start again from GitHub's newest."""


def parse(address: str) -> tuple[str, str, str]:
    """(host, owner, repo) of ``https://github.com/owner/repo(.git)``, ``github.com/owner/repo`` or ``owner/repo``."""
    a = str(address or "").strip()
    m = SHORT.match(a)
    if m:  # owner/repo: on github.com
        return "github.com", m["owner"], m["repo"]
    m = ADDRESS.match(a)
    if not m:
        raise ToolError("Give the repository on GitHub: https://github.com/owner/name, or owner/name.")
    return m["host"].lower(), m["owner"], m["repo"]


def address(host: str, owner: str, repo: str) -> str:
    return f"https://{host}/{owner}/{repo}"


def api_root(host: str) -> str:
    return "https://api.github.com" if host == "github.com" else f"https://{host}/api/v3"


def token_for(host: str, owner: str, repo: str) -> str:
    from . import credentials

    return credentials.token_for(host, f"{owner}/{repo}") or os.environ.get(credentials.ENV_TOKEN, "").strip()


class GitHub:
    """One repository on GitHub, through its API. ``http``: an httpx-like client (tests give a fake)."""

    def __init__(self, url: str, token: str | None = None, http=None):
        self.host, self.owner, self.repo = parse(url)
        self.token = token_for(self.host, self.owner, self.repo) if token is None else token
        self._http = http

    @property
    def url(self) -> str:
        return address(self.host, self.owner, self.repo)

    def http(self):
        if self._http is None:
            import httpx

            self._http = httpx.Client(timeout=TIMEOUT, follow_redirects=True)
        return self._http

    def request(self, method: str, path: str, json=None, accept: str = "application/vnd.github+json", ok=(200, 201)):
        """``path`` under ``/repos/<owner>/<repo>``. Returns the response; an error is a ToolError that says what to do."""
        headers = {"Accept": accept, "User-Agent": UA, "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        url = f"{api_root(self.host)}/repos/{self.owner}/{self.repo}{path}"
        try:
            r = self.http().request(method, url, json=json, headers=headers)
        except Exception as e:  # httpx.TransportError and the like
            raise Unreachable(f"GitHub can't be reached: {e}") from None
        if r.status_code in ok:
            return r
        raise self._problem(r)

    def _problem(self, r) -> ToolError:
        try:
            msg = str(r.json().get("message") or "")
        except Exception:
            msg = r.text[:200]
        if r.status_code in (401,):
            return ToolError("GitHub didn't take the token: it may have expired. Give a new one (Settings → GitHub).")
        if r.status_code in (403, 404) and not self.token:
            return ToolError(f"GitHub didn't show {self.owner}/{self.repo}: a private repository needs a token "
                             "(Settings → GitHub).")
        if r.status_code in (403, 404):
            return ToolError(f"GitHub didn't let this computer use {self.owner}/{self.repo} ({msg}). The token needs "
                             "this repository, with Contents: Read and write.")
        if r.status_code in (409, 422) and "empty" in msg.lower():
            return ToolError(f"The repository {self.owner}/{self.repo} is empty. Add a first file on GitHub (a README), "
                             "then sync again.")
        if r.status_code >= 500 or r.status_code == 429:
            return Unreachable(f"GitHub didn't answer ({r.status_code}). It is tried again later.")
        return ToolError(f"GitHub answered {r.status_code}: {msg}")

    # ---- reading ----
    def head(self, branch: str) -> str | None:
        """The commit the branch points at, or None when the repository has no such branch (yet)."""
        r = self.request("GET", f"/git/ref/heads/{branch}", ok=(200, 404, 409))
        if r.status_code != 200:
            self.request("GET", "", ok=(200,))  # the repository itself must be there (else: why not)
            return None
        obj = r.json().get("object") or {}
        return str(obj.get("sha") or "") or None

    def tree_of(self, commit: str) -> tuple[str, dict[str, str]]:
        """A commit's tree: its id, and every file in it (path → blob id)."""
        c = self.request("GET", f"/git/commits/{commit}").json()
        tree = str((c.get("tree") or {}).get("sha") or "")
        t = self.request("GET", f"/git/trees/{tree}?recursive=1").json()
        if t.get("truncated"):
            raise ToolError("The repository is too large to be read file by file.")
        return tree, {e["path"]: e["sha"] for e in t.get("tree") or [] if e.get("type") == "blob"}

    def blob(self, sha: str) -> bytes:
        d = self.request("GET", f"/git/blobs/{sha}").json()
        data = base64.b64decode(d.get("content") or "") if d.get("encoding") == "base64" else str(d.get("content") or "").encode()
        if blob_id(data) != sha:
            raise ToolError("A file from GitHub came damaged. Sync again.")
        return data

    def raw(self, path: str, ref: str) -> bytes:
        from urllib.parse import quote

        return self.request("GET", f"/contents/{quote(path)}?ref={quote(ref)}", accept="application/vnd.github.raw",
                            ok=(200,)).content

    def archive(self, ref: str, dest: Path) -> str:
        """GitHub's archive of ``ref`` (a commit, tag or branch) unpacked into ``dest`` (replaced only once whole).
        Returns the commit it was."""
        sha = ref if re.fullmatch(r"[0-9a-f]{40}", ref) else str(self.request("GET", f"/commits/{ref}").json().get("sha") or "")
        if not sha:
            raise ToolError(f"GitHub has no {ref} in {self.owner}/{self.repo}.")
        data = self.request("GET", f"/tarball/{sha}", accept="application/vnd.github+json", ok=(200,)).content
        unpack(data, dest)
        return sha

    # ---- writing ----
    def make_blob(self, data: bytes) -> str:
        return str(self.request("POST", "/git/blobs", json={"content": base64.b64encode(data).decode(),
                                                            "encoding": "base64"}).json()["sha"])

    def make_tree(self, base: str | None, changes: dict[str, str | None]) -> str:
        """A tree: ``base`` with files changed (path → blob id) or deleted (path → None)."""
        entries = [{"path": p, "mode": "100644", "type": "blob", "sha": s} for p, s in sorted(changes.items())]
        body = {"tree": entries, **({"base_tree": base} if base else {})}
        return str(self.request("POST", "/git/trees", json=body).json()["sha"])

    def make_commit(self, message: str, tree: str, parent: str | None, author: str, email: str) -> str:
        when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        body = {"message": message, "tree": tree, "parents": [parent] if parent else [],
                "author": {"name": author, "email": email, "date": when}}
        return str(self.request("POST", "/git/commits", json=body).json()["sha"])

    def move_branch(self, branch: str, commit: str, was: str | None) -> None:
        """Point the branch at ``commit`` (only forward: if it moved meanwhile, :class:`Moved`)."""
        if was is None:
            try:
                self.request("POST", "/git/refs", json={"ref": f"refs/heads/{branch}", "sha": commit})
            except ToolError as e:
                if "422" in str(e):
                    raise Moved("The branch appeared on GitHub meanwhile.") from None
                raise
            return
        try:
            self.request("PATCH", f"/git/refs/heads/{branch}", json={"sha": commit, "force": False}, ok=(200,))
        except ToolError as e:
            if "422" in str(e) or "409" in str(e):
                raise Moved("Someone changed the repository meanwhile.") from None
            raise


def blob_id(data: bytes) -> str:
    """git's id of a file's content (what GitHub's trees list)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def unpack(data: bytes, dest: Path) -> None:
    """GitHub's tarball (one top folder, ``<owner>-<repo>-<sha>/``) into ``dest``: unpacked beside it, then switched.
    Paths that would leave the folder, links and devices are left out."""
    part = dest.with_name(dest.name + ".download")
    shutil.rmtree(part, ignore_errors=True)
    part.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar.getmembers():
            parts = Path(m.name).parts[1:]  # without GitHub's top folder
            if not parts or Path(m.name).is_absolute() or ".." in parts or not (m.isfile() or m.isdir()):
                continue
            target = part.joinpath(*parts)
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tar.extractfile(m)
            if src is not None:
                with target.open("wb") as f:
                    shutil.copyfileobj(src, f)
    old = dest.with_name(dest.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    if dest.exists():
        os.replace(dest, old)
    os.replace(part, dest)
    shutil.rmtree(old, ignore_errors=True)
