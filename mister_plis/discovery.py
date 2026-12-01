"""Finding the lab's server on the local network (Bonjour / mDNS, as a phone finds a printer; docs/CLIENT_PLAN.md §4.6).

The server announces ``_mister-plis._tcp`` with its instance id; a client looks for it on the connect page (Lab
server) and asks each one it hears of for ``/api/sync/v1/hello``. Only one that answers with the instance id it
announced is offered, so a stray announcement can't pose as the lab's server — and pairing still asks for the person's
account, as when the address is typed.
"""

from __future__ import annotations

import socket
import threading
import time
from typing import Callable

SERVICE = "_mister-plis._tcp.local."

_announced = None  # (Zeroconf, ServiceInfo) while this server announces itself


def _lan_addresses() -> list[str]:
    """This computer's IPv4 addresses on its networks (not loopback, not self-assigned 169.254.x.x)."""
    import ifaddr

    out = []
    for adapter in ifaddr.get_adapters():
        for ip in adapter.ips:
            if isinstance(ip.ip, str) and not ip.ip.startswith(("127.", "169.254.")) and ip.ip not in out:
                out.append(ip.ip)
    return out


def announce(port: int, instance_id: str, version: str) -> bool:
    """Announce this server on the local network until the process ends; False when it can't (no network, the port
    5353 refused). The name is unique on the network: zeroconf adds a number when another server has it."""
    global _announced
    if _announced is not None:
        return True
    try:
        from zeroconf import IPVersion, ServiceInfo, Zeroconf

        host = socket.gethostname().split(".")[0] or "server"
        addresses = _lan_addresses()
        if not addresses:
            return False
        info = ServiceInfo(SERVICE, f"MISTER PLIS on {host}.{SERVICE}", port=port, parsed_addresses=addresses,
                           server=f"{host}.local.", properties={"id": instance_id, "v": version, "path": "/"})
        zc = Zeroconf(ip_version=IPVersion.V4Only)
        zc.register_service(info, allow_name_change=True)
        _announced = (zc, info)
        return True
    except Exception as e:  # noqa: BLE001 - announcing is a convenience: the server runs without it
        print(f"  Not announced on the local network: {e}", flush=True)
        return False


def stop_announcing() -> None:
    global _announced
    if _announced is not None:
        zc, info = _announced
        _announced = None
        try:
            zc.unregister_service(info)
            zc.close()
        except Exception:  # noqa: BLE001
            pass


def browse(seconds: float = 2.5) -> list[dict]:
    """The MISTER PLIS servers that answer on the local network: [{host, addresses: ["http://…"], id, version}]."""
    from zeroconf import IPVersion, ServiceBrowser, Zeroconf

    names: set[str] = set()
    lock = threading.Lock()

    def changed(zeroconf, service_type, name, state_change) -> None:
        with lock:
            names.add(name)

    zc = Zeroconf(ip_version=IPVersion.V4Only)
    try:
        ServiceBrowser(zc, SERVICE, handlers=[changed])
        time.sleep(seconds)
        found = []
        for name in sorted(names):
            info = zc.get_service_info(SERVICE, name, timeout=1500)
            if info is None or not info.port:
                continue
            props = {k.decode(errors="replace"): (v or b"").decode(errors="replace") for k, v in (info.properties or {}).items()}
            host = (info.server or "").rstrip(".")
            addresses = [f"http://{ip}:{info.port}" for ip in info.parsed_addresses()]
            if host:
                addresses.append(f"http://{host}:{info.port}")
            found.append({"host": host, "addresses": addresses, "id": props.get("id", ""), "version": props.get("v", "")})
        return found
    finally:
        zc.close()


# Where a lab server on this same computer listens when it isn't announced (a server started for this computer only,
# --host 127.0.0.1, can't be heard on the network): the default port.
LOCAL_PORTS = (8000,)


def on_this_computer(hello: Callable[[str], dict | None], skip: set[str], ports: tuple[int, ...] = LOCAL_PORTS) -> list[dict]:
    """The lab servers answering on this computer's own ports (not announced, so asked directly), except the instance
    ids in ``skip`` (this computer's own MISTER PLIS, and servers already found on the network)."""
    from .sync import SYNC_API

    out = []
    for port in ports:
        address = f"http://127.0.0.1:{port}"
        h = hello(address)
        if h and h.get("sync_api") == SYNC_API and h.get("instance_id") and h["instance_id"] not in skip:
            skip.add(h["instance_id"])
            out.append({"address": address, "lab_name": h.get("lab_name", ""), "id": h["instance_id"],
                        "version": h.get("version", ""), "host": "", "set_up": h.get("set_up", True)})
    return out


def verified(found: list[dict], hello: Callable[[str], dict | None]) -> list[dict]:
    """The servers among ``found`` that answer ``hello`` at one of their addresses with the instance id they announced:
    [{address, lab_name, id, version, host, set_up}]. ``hello(address)`` returns the server's /api/sync/v1/hello, or None."""
    from .sync import SYNC_API

    out, seen = [], set()
    for f in found:
        if not f.get("id") or f["id"] in seen:
            continue
        for address in f.get("addresses", []):
            h = hello(address)
            if h and h.get("instance_id") == f["id"] and h.get("sync_api") == SYNC_API:
                seen.add(f["id"])
                out.append({"address": address, "lab_name": h.get("lab_name", ""), "id": f["id"],
                            "version": h.get("version", ""), "host": f.get("host", ""), "set_up": h.get("set_up", True)})
                break
    return out
