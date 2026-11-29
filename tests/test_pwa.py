"""MISTER PLIS on a home screen (a PWA): the manifest, the service worker and the page shown offline."""

import json
import re

from mister_plis import access
from mister_plis.app import PKG


def test_the_manifest_names_the_app_and_its_icons_exist(client):
    r = client.get("/manifest.webmanifest")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
    m = json.loads(r.text)
    assert m["short_name"] == "MISTER PLIS" and m["start_url"] == "/" and m["display"] == "standalone"
    sizes = {(i["sizes"], i.get("purpose", "any")) for i in m["icons"]}
    assert {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")} <= sizes
    for icon in m["icons"]:
        assert client.get(icon["src"]).status_code == 200, icon["src"]


def test_every_page_links_the_manifest_and_the_service_worker(client):
    for url in ("/", "/login"):
        html = client.get(url).text
        assert 'rel="manifest" href="/manifest.webmanifest"' in html and "apple-touch-icon" in html, url
        boot = json.loads(re.search(r'id="mp-boot">(.*?)</script>', html, re.S).group(1))
        assert boot["sw"].startswith("/sw.js?v=") and boot["sw"].endswith("&lang=en"), url


def test_the_service_worker_answers_for_the_whole_server_and_keeps_nothing_of_the_lab(client):
    r = client.get("/sw.js?v=1&lang=pl")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/javascript")
    assert r.headers["cache-control"] == "no-cache"  # a new version is picked up at once
    code = (PKG / "static/js/sw.js").read_text(encoding="utf-8")
    assert re.findall(r"cache\.add\w*\(", code) == ["cache.add("] and '"/offline"' in code  # only the offline page


def test_the_offline_page_is_in_the_persons_language(client):
    assert "Can&#39;t reach MISTER PLIS" in client.get("/offline").text
    client.cookies.set("lang", "pl")
    try:
        assert "Brak połączenia z MISTER PLIS" in client.get("/offline").text
    finally:
        client.cookies.set("lang", "en")


def test_signed_out_a_phone_still_gets_what_installs_the_app(client, accounts_on):
    assert access.mode() == "accounts"
    for url in ("/manifest.webmanifest", "/sw.js", "/offline", "/static/icons/apple-touch-icon.png"):
        assert client.get(url, follow_redirects=False).status_code == 200, url
    assert client.get("/", follow_redirects=False).status_code == 303  # the lab's pages still need a sign-in
