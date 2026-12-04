"""The real app started on its own (role = "standalone": the MISTER PLIS app without a lab server, docs/CLIENT.md), in
a process of its own: no sign-in, no pairing, no lab setup; Settings has the person's own tabs, Tools & GitHub and the
inventory's; what only a lab's server or a paired client has isn't there; the app's status and Sync now answer."""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
NOT_HERE = ("/setup", "/login", "/feedback", "/sync", "/api/sync/v1/hello", "/api/lab", "/api/system/storage",
            "/api/tools/sources", "/api/accounts", "/api/devices", "/api/client/pair", "/api/client/queue")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def standalone(tmp_path_factory):
    home = tmp_path_factory.mktemp("standalone_home")
    port = _free_port()
    env = {**os.environ, "MISTER_PLIS_ROLE": "standalone", "MISTER_PLIS_HOME": str(home),
           "MISTER_PLIS_DATA_DIR": str(home / "data"), "MISTER_PLIS_SHELL_API": "1", "MISTER_PLIS_FETCH_TOOL_SOURCES": "0",
           "MISTER_PLIS_TOOL_FOLDERS": str(ROOT / "tests" / "fixtures" / "toolsource")}
    for k in ("MISTER_PLIS_LAUNCH_SECRET", "MISTER_PLIS_SHELL_PID", "MISTER_PLIS_STORAGE_DIR", "MISTER_PLIS_MODULE_INVENTORY_REPO"):
        env.pop(k, None)
    proc = subprocess.Popen([sys.executable, "-m", "mister_plis", "--host", "127.0.0.1", "--port", str(port)], cwd=ROOT,
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(300):
            try:
                if httpx.get(base + "/api/version", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if proc.poll() is not None:
                pytest.fail("it didn't start:\n" + (proc.stdout.read() if proc.stdout else ""))
            time.sleep(0.1)
        else:
            pytest.fail("it didn't answer in 30 s")
        with httpx.Client(base_url=base, timeout=10, cookies={"lang": "en"}) as c:
            yield c
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:  # pragma: no cover
            proc.kill()
        if proc.stdout:
            proc.stdout.close()


def test_it_runs_on_its_own(standalone):
    v = standalone.get("/api/version").json()
    assert v["role"] == "standalone" and "standalone" in v["roles"]
    home = standalone.get("/")
    assert home.status_code == 200 and "/sync" not in str(home.url)  # no pairing, no sign-in, no setup
    settings = standalone.get("/settings").text
    for tab in ('data-tab="you"', 'data-tab="exports"', 'data-tab="github"', 'data-tab="inventory"'):
        assert tab in settings, tab
    assert 'data-tab="server"' not in settings and 'data-tab="people"' not in settings
    assert "/static/js/standalone.js" in settings
    st = standalone.get("/api/client/status").json()
    assert st["role"] == "standalone" and st["queued"] == 0 and not st["set_up"]
    assert standalone.post("/api/client/sync", headers={"X-MP": "1"}).status_code == 409  # no repository yet
    assert standalone.get("/reagents").status_code == 200
    assert standalone.get("/api/standalone/tools").json()["sources"][0]["bundled"]


@pytest.mark.parametrize("path", NOT_HERE)
def test_what_only_a_lab_server_or_a_client_has_isnt_here(standalone, path):
    assert standalone.get(path).status_code in (404, 405)


def test_the_inventorys_repository_and_a_token_are_set_here(standalone):
    h = {"X-MP": "1"}
    r = standalone.post("/api/reagents/repository", json={"repo": "your-lab/inventory", "branch": "main"}, headers=h)
    assert r.status_code == 200, r.text
    st = standalone.get("/api/reagents/status").json()
    assert st["standalone"] and st["repo"] == "https://github.com/your-lab/inventory" and not st["token"]
    r = standalone.post("/api/standalone/tokens", json={"for": "your-lab/inventory", "token": "github_pat_abcd1234"}, headers=h)
    assert r.json()["tokens"][0]["last4"] == "1234"
    assert standalone.get("/api/reagents/status").json()["token"]
    assert standalone.get("/api/client/status").json()["set_up"]


def test_tool_sources_come_as_githubs_archives(tmp_path, monkeypatch):
    """Without git: a tool source is the archive of one commit, unpacked; the basic tools at their pin; updated only
    when asked."""
    import io
    import tarfile

    from mister_plis import toolsources
    from mister_plis.tooldownloads import ToolDownloads

    def tarball(sha: str, files: dict) -> bytes:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for name, text in files.items():
                data = text.encode()
                info = tarfile.TarInfo(f"owner-repo-{sha[:7]}/{name}")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            evil = tarfile.TarInfo("owner-repo/../../evil.py")
            evil.size = 1
            tar.addfile(evil, io.BytesIO(b"x"))
        return buf.getvalue()

    heads = {"main": "a" * 40}
    asked = []

    class Http:
        def request(self, method, url, json=None, headers=None):
            asked.append(url)
            class R:
                status_code = 200
            r = R()
            if "/commits/" in url:
                r.json = lambda: {"sha": heads[url.rsplit("/", 1)[1]]}
            else:
                sha = url.rsplit("/", 1)[1]
                r.content = tarball(sha, {"mister-plis-tools.toml": 'name = "lab"\n', "chlorophyll.py": f"# {sha[:4]}\n"})
            return r

    monkeypatch.setattr(toolsources, "bundled_list", lambda path=None: [
        {"name": "basic", "url": "https://github.com/owner/basic-tools.git", "tag": "v1", "commit": "b" * 40}])
    dl = ToolDownloads(tmp_path, http=Http())
    assert dl.ensure()  # the basic tools, at their pin
    assert any(url.endswith("/tarball/" + "b" * 40) for url in asked)
    s = dl.add("https://github.com/your-lab/lab-tools", "main")
    assert s["commit"] == "a" * 40 and (tmp_path / "tool-downloads" / "lab-tools" / "chlorophyll.py").read_text() == "# aaaa\n"
    assert not (tmp_path / "evil.py").exists() and not (tmp_path / "tool-downloads" / "evil.py").exists()
    assert [p.name for p in dl.folders()] == ["lab-tools", "basic"]  # the lab's own first
    heads["main"] = "c" * 40
    assert not dl.ensure()  # nothing missing: not updated by itself
    dl.update("lab-tools")
    assert (tmp_path / "tool-downloads" / "lab-tools" / "chlorophyll.py").read_text() == "# cccc\n"
    dl.set_on("basic", False)
    assert [p.name for p in dl.folders()] == ["lab-tools"]
