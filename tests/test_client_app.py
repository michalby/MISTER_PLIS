"""The real app started as a client (role = "client", as the client app starts it: docs/CLIENT.md), in a process of its
own: route by route, nothing that changes the lab's settings exists there, nor the server's own pages; the lab
server's app has them all (mister_plis/role.py, mister_plis/app.py create_app)."""

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.routing import APIRoute

ROOT = Path(__file__).resolve().parents[1]
SERVER_ONLY_PAGES = ("/setup", "/login", "/feedback", "/api/sync/v1/hello", "/api/lab", "/api/system/storage",
                     "/api/tools/sources", "/api/setup", "/api/accounts", "/api/activity", "/api/devices",
                     "/api/backup/catalogue", "/api/people", "/reagents")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _example(path: str) -> str:
    """A route's path with something in each of its parameters."""
    import re

    return re.sub(r"\{[^}]+\}", "x", path)


@pytest.fixture(scope="module")
def client_process(tmp_path_factory):
    """MISTER PLIS started as a client, paired already (a token and a lab server's address that doesn't answer): its
    pages are there, offline. The lab it was paired with has only the lab notebook on."""
    home = tmp_path_factory.mktemp("client_home")
    (home / "data" / "sync").mkdir(parents=True)
    (home / "secrets").mkdir()
    (home / "secrets" / "sync-token.json").write_text(json.dumps({"token": "mpd_test", "address": "http://127.0.0.1:9"}))
    (home / "data" / "sync" / "client.json").write_text(json.dumps({
        "format": 1, "server": {"address": "http://127.0.0.1:9", "instance_id": "lab-1", "lab_name": "Test Lab"},
        "device": {"id": "d1", "name": "Test computer", "short": "test"}, "person": {"name": "Ola"},
        "lab": {"lab_name": "Test Lab", "language": "en", "modules_on": ["notebook"]}}))
    port = _free_port()
    env = {**os.environ, "MISTER_PLIS_ROLE": "client", "MISTER_PLIS_HOME": str(home),
           "MISTER_PLIS_DATA_DIR": str(home / "data"), "MISTER_PLIS_SHELL_API": "1"}
    for k in ("MISTER_PLIS_LAUNCH_SECRET", "MISTER_PLIS_SHELL_PID", "MISTER_PLIS_STORAGE_DIR"):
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
                pytest.fail("the client didn't start:\n" + (proc.stdout.read() if proc.stdout else ""))
            time.sleep(0.1)
        else:
            pytest.fail("the client didn't answer in 30 s")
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


def _settings_routes():
    """Every route of the lab server's app (the tests' app: the base's and all the modules') marked as the lab's
    settings, but for the few a client keeps for itself (client_ok)."""
    from mister_plis.app import app

    out = []
    for r in app.routes:
        if not isinstance(r, APIRoute):
            continue
        marks = [d.dependency for d in r.dependencies if hasattr(d.dependency, "access")]
        if any(m.access == "settings" and not getattr(m, "client_ok", False) for m in marks):
            out += [(m, r.path) for m in sorted(r.methods - {"HEAD", "OPTIONS"})]
    return out


def test_a_client_has_no_route_that_changes_the_labs_settings(client_process, client):
    routes = _settings_routes()
    assert len(routes) > 60  # the base's and the modules'
    there = [(m, p, client_process.request(m, _example(p)).status_code) for m, p in routes]
    # 405: the path is another route's (POST /api/jobs/import looks like GET /api/jobs/{id}): that one isn't there either
    assert [t for t in there if t[2] not in (404, 405)] == []


@pytest.mark.parametrize("path", SERVER_ONLY_PAGES)
def test_the_servers_own_pages_arent_on_a_client(client_process, path):
    assert client_process.get(path, follow_redirects=False).status_code == 404


def test_what_a_client_does_have(client_process):
    """Its own pages, from the lab's profile: the lab's name, only the modules the lab has on, the client's status."""
    st = client_process.get("/api/client/status").json()
    assert st["role"] == "client" and st["paired"] and st["lab"]["modules_on"] == ["notebook"]
    assert "conflicts" in st and "queued" in st and "offline" in st
    assert client_process.get("/api/version").json()["shell_api"] == [1]
    home = client_process.get("/")
    assert home.status_code == 200 and "Test Lab" in home.text
    assert 'href="/reagents"' not in home.text and 'href="/feedback"' not in home.text
    assert client_process.get("/sync").status_code == 200 and client_process.get("/settings").status_code == 200
    assert client_process.get("/api/jobs").status_code == 200
    # the Feedback button is there; what is written waits for the lab's server (out of reach here)
    assert 'id="fb-btn"' in home.text
    r = client_process.post("/api/feedback", json={"kind": "bug", "text": "The plot is empty", "page": "/tool/x"})
    assert r.status_code == 200 and r.json()["sent"] is False and "next sync" in r.json()["message"]
    q = client_process.get("/api/client/queue").json()["items"]
    assert [(i["kind"], i["title"]) for i in q] == [("feedback", "The plot is empty")]


def test_the_server_has_them_all(client):
    from mister_plis.app import app

    paths = {r.path for r in app.routes if isinstance(r, APIRoute)}
    for path in SERVER_ONLY_PAGES:
        assert path in paths, path
    assert "/sync" not in paths and "/api/client/pair" not in paths
