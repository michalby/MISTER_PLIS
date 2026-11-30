"""The reagents and consumables on the clients that run MISTER PLIS on their own (mister_plis/modules.py, SyncSpec;
docs/CLIENT_PLAN.md §4.3, decision C4: editable offline).

- **The server sends** its copy of the inventory's repository (the workbooks, their settings, the notes from the lab;
  never git's own files) whenever it changed.
- **A client edits its copy** as the server would, and each change waits as an operation in
  ``<data>/modules/inventory/client-outbox.json``: the cells it changed, with what they were before (``base``).
- **The server applies them** through the inventory's own code, as the person: each change one commit, which reaches
  GitHub as any other. A cell someone changed meanwhile (on the server, or from another client) is left as it is and
  comes back as a conflict; the person keeps theirs or the server's (``client-conflicts.json``). The rest of the same
  change goes in.
- New reagents get their number from the server; the client's own number is only until the next sync.
"""

from __future__ import annotations

import json
import secrets
import time
from pathlib import Path

from mister_plis.modules import SyncSpec

OUTBOX = "client-outbox.json"
CONFLICTS = "client-conflicts.json"
APPLIED = "client-ops-applied.json"  # on the server: the operations taken in (an operation sent twice counts once)
KEEP_APPLIED = 5000


def _read(path: Path, key: str) -> list:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = d.get(key) if isinstance(d, dict) else None
    return [x for x in items if isinstance(x, (dict, str))] if isinstance(items, list) else []


def _write(path: Path, key: str, items: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"format": 1, key: items}, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    tmp.replace(path)


def _plain(v):
    """A value as JSON keeps it (dates as text)."""
    return json.loads(json.dumps(v, default=str))


def same(a, b) -> bool:
    """Whether two cell values are the same: empty is empty, 2 is 2.0, True is "true"."""
    def norm(v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return ""
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, float) and v.is_integer():
            return str(int(v))
        return str(v).strip()
    return norm(a) == norm(b)


# ---- on a client ------------------------------------------------------------------------------------------------------

def record(cat, op: dict) -> None:
    """A change made on this client, to send (called by the inventory with its lock held)."""
    main = cat.main
    if getattr(main, "replaying", False):  # a waiting change put again on a new copy: it is in the outbox already
        return
    ops = _read(main.root / OUTBOX, "ops")
    ops.append(_plain({**op, "id": f"{time.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(4)}", "book": cat.BOOK,
                       "at": time.time()}))
    _write(main.root / OUTBOX, "ops", ops)


def pending_ops(svc) -> list:
    return [o for o in _read(svc.inventory.root / OUTBOX, "ops") if isinstance(o, dict)]


def ops_done(svc, results: list) -> None:
    inv = svc.inventory
    by_id = {r.get("id"): r for r in results if isinstance(r, dict)}
    with inv.lock:
        ops = pending_ops(svc)
        conflicts = [c for c in _read(inv.root / CONFLICTS, "items") if isinstance(c, dict)]
        keep = []
        for op in ops:
            r = by_id.get(op["id"])
            if r is None:
                keep.append(op)
                continue
            if r.get("status") == "conflict":
                conflicts.append({"id": op["id"], "op": op, "cells": r.get("conflicts") or {}, "title": op.get("title", "")})
            elif r.get("status") == "refused":
                conflicts.append({"id": op["id"], "op": op, "cells": {}, "title": op.get("title", ""), "why": r.get("why", "")})
        _write(inv.root / OUTBOX, "ops", keep)
        _write(inv.root / CONFLICTS, "items", conflicts)


def conflicts(svc) -> list:
    out = []
    for c in _read(svc.inventory.root / CONFLICTS, "items"):
        if not isinstance(c, dict):
            continue
        cells = c.get("cells") or {}
        out.append({"id": c["id"], "title": c.get("title") or "", "why": c.get("why", ""),
                    "yours": {k: v.get("yours") for k, v in cells.items()},
                    "theirs": {k: v.get("theirs") for k, v in cells.items()}})
    return out


def resolve(svc, cid: str, keep: str) -> None:
    """``keep``: "yours" sends the person's values again, over what is on the server now; "theirs" drops them."""
    inv = svc.inventory
    with inv.lock:
        items = [c for c in _read(inv.root / CONFLICTS, "items") if isinstance(c, dict)]
        hit = next((c for c in items if c.get("id") == cid), None)
        if hit is None:
            return
        _write(inv.root / CONFLICTS, "items", [c for c in items if c is not hit])
        if keep == "yours" and hit.get("cells"):
            op = dict(hit["op"])
            cells = hit["cells"]
            op.update(id=f"{time.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(4)}", at=time.time(),
                      values={k: v.get("yours") for k, v in cells.items()},
                      base={k: v.get("theirs") for k, v in cells.items()})
            ops = pending_ops(svc)
            ops.append(op)
            _write(inv.root / OUTBOX, "ops", ops)


def apply_snapshot(svc, rev: str, data: bytes) -> None:
    from mister_plis.sync.server import untar_into

    inv = svc.inventory
    with inv.lock:
        untar_into(data, inv.repo)
        for cat in inv.catalogues():
            cat._book = None
        replay(svc)


def replay(svc) -> None:
    """Changes still waiting (made while this sync ran, or not taken yet) are put again on the new copy, so the person
    keeps seeing them until the server has them. A change the new copy can't take waits all the same."""
    inv = svc.inventory
    books = {c.BOOK: c for c in inv.catalogues()}
    inv.replaying = True
    try:
        for op in pending_ops(svc):
            cat = books.get(str(op.get("book") or ""))
            if cat is None or op.get("kind") != "save":
                continue
            rid = str(op.get("rid") or "")
            try:
                if rid:
                    cat.save(op.get("values") or {}, str(op.get("user") or ""), rid)
                else:  # a new row: again, under a number of this copy's until the server gives it one
                    cat.save(op.get("values") or {}, str(op.get("user") or ""))
            except Exception:  # a row the server deleted meanwhile: the server says so when the change reaches it
                pass
    finally:
        inv.replaying = False


# ---- on the server ----------------------------------------------------------------------------------------------------

def revision(svc) -> str:
    inv = svc.inventory
    if not inv.xlsx.exists():
        return ""
    code, head = inv.git("rev-parse", "HEAD")
    stamps = [str(int(c.xlsx.stat().st_mtime)) for c in inv.catalogues() if c.xlsx.exists()]
    info = inv.repo / "info"
    if info.is_dir():
        stamps.append(str(len(list(info.glob("*.json")))) + ":" + str(int(info.stat().st_mtime)))
    return f"{head.strip() if code == 0 else ''}:{':'.join(stamps)}"


def snapshot(svc):
    from mister_plis.sync.server import tar_folder

    rev = revision(svc)
    if not rev:
        return None
    inv = svc.inventory
    with inv.lock:
        return rev, tar_folder(inv.repo)


def apply_ops(svc, ops: list, person) -> list:
    inv = svc.inventory
    books = {c.BOOK: c for c in inv.catalogues()}
    results = []
    with inv.lock:
        applied = [x for x in _read(inv.root / APPLIED, "ids") if isinstance(x, str)]
        seen = set(applied)
        for op in ops:
            oid = str(op.get("id") or "")
            if oid in seen:
                results.append({"id": oid, "status": "applied", "again": True})
                continue
            try:
                results.append({"id": oid, **_apply(books, op, person)})
            except Exception as e:  # ToolError: a value the workbook doesn't take, a reagent deleted…
                results.append({"id": oid, "status": "refused", "why": str(e)})
            applied.append(oid)
            seen.add(oid)
        _write(inv.root / APPLIED, "ids", applied[-KEEP_APPLIED:])
    return results


def _apply(books: dict, op: dict, person) -> dict:
    cat = books.get(str(op.get("book") or ""))
    if cat is None:
        return {"status": "refused", "why": "This inventory has no such workbook."}
    who = person.name or str(op.get("user") or "")
    if op.get("kind") == "info":
        cat.main.add_info(str(op.get("text") or ""), who, reagent=str(op.get("reagent") or ""), page=str(op.get("page") or ""),
                          consumable=str(op.get("consumable") or ""))
        return {"status": "applied"}
    values = op.get("values") if isinstance(op.get("values"), dict) else {}
    base = op.get("base") if isinstance(op.get("base"), dict) else {}
    rid = str(op.get("rid") or "")
    if not rid:  # a new row: the server gives it its number
        row = cat.save(values, who)
        return {"status": "applied", "rid": str(row.get("id") or row.get(cat.config()["key"]) or "")}
    current = (cat.book().by_key() if cat.book() else {}).get(rid)
    if current is None:
        return {"status": "conflict", "conflicts": {k: {"yours": v, "theirs": None, "base": base.get(k)} for k, v in values.items()},
                "why": "deleted"}
    take, clash = {}, {}
    for k, v in values.items():
        now = current.get(k)
        if same(now, base.get(k)) or same(now, v):
            take[k] = v
        else:
            clash[k] = {"yours": v, "theirs": _plain(now), "base": base.get(k)}
    if take:
        cat.save(take, who, rid)
    return {"status": "conflict", "conflicts": clash} if clash else {"status": "applied"}


SYNC = SyncSpec(on_client="copy", revision=revision, snapshot=snapshot, apply_snapshot=apply_snapshot,
                pending_ops=pending_ops, apply_ops=apply_ops, ops_done=ops_done, conflicts=conflicts, resolve=resolve)
