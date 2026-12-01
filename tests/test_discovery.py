"""Finding the lab's server on the local network (mister_plis/discovery.py): only a server that answers with the
instance id it announced is offered."""

from types import SimpleNamespace

import pytest


def test_only_a_server_that_is_what_it_announced_is_offered():
    from mister_plis import discovery
    from mister_plis.sync import SYNC_API

    answers = {"http://10.0.0.5:8000": {"sync_api": SYNC_API, "instance_id": "abc", "lab_name": "Smith Lab", "version": "1"},
               "http://10.0.0.6:8000": {"sync_api": SYNC_API, "instance_id": "someone-else"}}
    found = [{"host": "labmac.local", "addresses": ["http://10.0.0.9:8000", "http://10.0.0.5:8000"], "id": "abc"},
             {"host": "imposter.local", "addresses": ["http://10.0.0.6:8000"], "id": "xyz"},  # answers as another
             {"host": "noid.local", "addresses": ["http://10.0.0.5:8000"], "id": ""},
             {"host": "again.local", "addresses": ["http://10.0.0.5:8000"], "id": "abc"}]  # the same server twice
    out = discovery.verified(found, answers.get)
    assert out == [{"address": "http://10.0.0.5:8000", "lab_name": "Smith Lab", "id": "abc", "version": "1",
                    "host": "labmac.local"}]


def test_a_client_lists_the_servers_it_finds(client, monkeypatch):
    import httpx

    from mister_plis import app as app_module, discovery, labsetup

    assert client.get("/api/client/discover").status_code == 409  # a server finds no servers
    me = labsetup.read_state().get("instance", {}).get("id", "")
    monkeypatch.setattr(app_module, "sync_client", SimpleNamespace(state=lambda: {"person": {}}))
    monkeypatch.setattr(discovery, "browse", lambda seconds=2.5: [
        {"host": "labmac.local", "addresses": ["http://testserver"], "id": me}])
    monkeypatch.setattr(httpx, "get", lambda url, **kw: client.get(url.replace("http://testserver", "")))
    servers = client.get("/api/client/discover").json()["servers"]
    assert [s["address"] for s in servers] == ["http://testserver"] and servers[0]["id"] == me


def test_announced_here_is_found_here():
    """The real thing on this computer's network (skipped where multicast isn't allowed, e.g. a container)."""
    from mister_plis import discovery

    if not discovery._lan_addresses() or not discovery.announce(48123, "test-instance-id", "0"):
        pytest.skip("no local network to announce on")
    try:
        found = [f for f in discovery.browse(seconds=3) if f["id"] == "test-instance-id"]
    finally:
        discovery.stop_announcing()
    if not found:
        pytest.skip("multicast didn't come back on this network")
    assert any(a.endswith(":48123") for a in found[0]["addresses"])
