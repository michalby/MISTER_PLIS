"""The reagents and consumables on the clients that run MISTER PLIS on their own (mister_plis/modules.py, SyncSpec, decision C4: editable offline).

- **The server sends** its copy of the inventory's repository (the workbooks, their settings, the notes from the lab;
  never git's own files) whenever it changed.
- **A client edits its copy** as the server would, and each change waits as an operation in
  ``<data>/modules/inventory/client-outbox.json``: the cells it changed, with what they were before (``base``).
- **The server applies them** through the inventory's own code, as the person: each change one commit, which reaches
  GitHub as any other. A cell someone changed meanwhile (on the server, or from another client) is left as it is and
  comes back as a conflict; the person keeps theirs or the server's (``client-conflicts.json``). The rest of the same
  change goes in.
- New reagents get their number from the server; the client's own number is only until the next sync. A change of a
  row added on the client before the server has it names that row ``new:<its first local number>`` (and the client's
  ``origin``): the server knows which number it gave it (within one batch and in later ones), and once the client
  hears the number, its waiting changes name the row by it (``client-new-rows.json``).
- **The server sends** only what the pages read: the workbooks, their CSVs, their settings and the notes from the lab.
"""

from __future__ import annotations

import io
import json
import re
import secrets
import tarfile
import time
from pathlib import Path

from mister_plis.errors import ToolError
from mister_plis.modules import SyncSpec

OUTBOX = "client-outbox.json"
CONFLICTS = "client-conflicts.json"
APPLIED = "client-ops-applied.json"  # on the server: the operations taken in (an operation sent twice counts once)
KEEP_APPLIED = 5000
NEW_ROWS = "client-new-rows.json"  # on a client: its origin; rows added here: local number → first number → the server's
GIVEN = "client-new-rows-given.json"  # on the server: per client origin and workbook, its first local number → the number given
KEEP_GIVEN = 500
NOT_ADDED = "The row this change is about wasn't added on the lab's server, so the change can't be made."
OWN_NUMBER = ("This change is about a row added on that computer, under a number the lab's server gave to another row. "
              "Open it again after the next sync and make the change again.")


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

def _rows_state(main) -> dict:
    """This client's ``origin`` (who it is to the server's map of new rows), and its rows added before the server had
    them: ``aliases[book][number shown here] = first local number`` and ``known[book][first local number] = number given
    by the server`` (until the next copy from the server)."""
    try:
        d = json.loads((main.root / NEW_ROWS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    out = {"origin": str(d.get("origin") or "") or secrets.token_hex(8)}
    for k in ("aliases", "known"):
        v = d.get(k)
        out[k] = {str(b): {str(x): str(y) for x, y in m.items()} for b, m in v.items() if isinstance(m, dict)} if isinstance(v, dict) else {}
    return out


def _save_rows_state(main, state: dict) -> None:
    path = main.root / NEW_ROWS
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def record(cat, op: dict) -> None:
    """A change made on this client, to send (called by the inventory with its lock held)."""
    main = cat.main
    if getattr(main, "replaying", False):  # a waiting change put again on a new copy: it is in the outbox already
        return
    if op.get("kind") == "save":
        state = _rows_state(main)
        op = {**op, "origin": state["origin"]}
        if not op.get("rid"):  # a new row: until the server numbers it, it is known by its first local number
            state["aliases"].setdefault(cat.BOOK, {})[str(op["local_rid"])] = str(op["local_rid"])
        else:
            ref = state["aliases"].get(cat.BOOK, {}).get(str(op["rid"]))
            if ref is not None:  # a row added here: the server's number once known, else new:<first number>
                op["rid"] = state["known"].get(cat.BOOK, {}).get(ref) or f"new:{ref}"
        _save_rows_state(main, state)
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
        state = _rows_state(inv)
        keep = []
        for op in ops:
            r = by_id.get(op["id"])
            if r is None:
                keep.append(op)
                continue
            if op.get("kind") == "save" and r.get("rid"):
                if not op.get("rid"):  # the server's number for a row added here
                    state["known"].setdefault(str(op.get("book") or ""), {})[str(op.get("local_rid") or "")] = str(r["rid"])
                elif str(op["rid"]).startswith("new:"):
                    op = {**op, "rid": str(r["rid"])}
            if r.get("status") == "conflict":
                conflicts.append({"id": op["id"], "op": op, "cells": r.get("conflicts") or {}, "title": op.get("title", "")})
            elif r.get("status") == "refused":
                conflicts.append({"id": op["id"], "op": op, "cells": {}, "title": op.get("title", ""), "why": r.get("why", "")})
        for op in keep:  # changes still waiting name the rows added here by the server's numbers now
            rid = str(op.get("rid") or "")
            real = state["known"].get(str(op.get("book") or ""), {}).get(rid[4:]) if rid.startswith("new:") else None
            if real:
                op["rid"] = real
        _save_rows_state(inv, state)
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
        state = _rows_state(inv)  # the numbers shown are the server's now; rows still waiting get theirs again below
        state.update(aliases={}, known={})
        _save_rows_state(inv, state)
        replay(svc)


def replay(svc) -> None:
    """Changes still waiting (made while this sync ran, or not taken yet) are put again on the new copy, so the person
    keeps seeing them until the server has them. A change the new copy can't take waits all the same."""
    inv = svc.inventory
    books = {c.BOOK: c for c in inv.catalogues()}
    state = _rows_state(inv)
    inv.replaying = True
    try:
        for op in pending_ops(svc):
            cat = books.get(str(op.get("book") or ""))
            if cat is None or op.get("kind") != "save":
                continue
            rid = str(op.get("rid") or "")
            aliases = state["aliases"].setdefault(cat.BOOK, {})
            try:
                if rid.startswith("new:"):  # a row added here: under the number this copy gave it now
                    here = next((n for n, ref in aliases.items() if ref == rid[4:]), None)
                    if here is not None:
                        cat.save(op.get("values") or {}, str(op.get("user") or ""), here)
                elif rid:
                    cat.save(op.get("values") or {}, str(op.get("user") or ""), rid)
                else:  # a new row: again, under a number of this copy's until the server gives it one
                    row = cat.save(op.get("values") or {}, str(op.get("user") or ""))
                    aliases[str(row["id"])] = str(op.get("local_rid") or row["id"])
            except Exception:  # a row the server deleted meanwhile: the server says so when the change reaches it
                pass
    finally:
        inv.replaying = False
        _save_rows_state(inv, state)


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


def shared_files(inv) -> list[Path]:
    """What a client's copy needs: the workbooks, their CSVs, how they are shown, and the notes from the lab (not the
    repository's other files: scans, data, scripts)."""
    repo = inv.repo
    names = {n for c in inv.catalogues() for n in (c.config()["workbook"], c.config()["csv"], c.CONFIG_FILE)}
    files = [repo / n for n in sorted(names)] + sorted(repo.glob("mister_plis*.json"))
    info = repo / "info"
    files += sorted(info.glob("*.json")) if info.is_dir() else []
    return [p for p in dict.fromkeys(files) if p.is_file() and not p.is_symlink()]


def snapshot(svc):
    rev = revision(svc)
    if not rev:
        return None
    inv = svc.inventory
    buf = io.BytesIO()
    with inv.lock, tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for p in shared_files(inv):
            tar.add(p, arcname=p.relative_to(inv.repo).as_posix(), recursive=False)
    return rev, buf.getvalue()


def apply_ops(svc, ops: list, person) -> list:
    inv = svc.inventory
    books = {c.BOOK: c for c in inv.catalogues()}
    results = []
    with inv.lock:
        applied = [x for x in _read(inv.root / APPLIED, "ids") if isinstance(x, str)]
        seen = set(applied)
        given = _read_given(inv)
        batch: dict = {}  # (book, first local number) → the number given, in this batch (for clients without an origin)
        for op in ops:
            oid = str(op.get("id") or "")
            if oid in seen:
                again = {"id": oid, "status": "applied", "again": True}
                if op.get("kind") == "save" and not op.get("rid"):
                    rid = given.get(str(op.get("origin") or ""), {}).get(str(op.get("book") or ""), {}).get(str(op.get("local_rid") or ""))
                    if rid:
                        again["rid"] = rid
                results.append(again)
                continue
            try:
                results.append({"id": oid, **_apply(books, op, person, given, batch)})
            except Exception as e:  # ToolError: a value the workbook doesn't take, a reagent deleted…
                results.append({"id": oid, "status": "refused", "why": str(e)})
            applied.append(oid)
            seen.add(oid)
        _write(inv.root / APPLIED, "ids", applied[-KEEP_APPLIED:])
        _write_given(inv, given)
    return results


def _read_given(inv) -> dict:
    try:
        d = json.loads((inv.root / GIVEN).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    g = d.get("given") if isinstance(d, dict) else None
    return {str(o): {str(b): {str(x): str(y) for x, y in m.items()} for b, m in books.items() if isinstance(m, dict)}
            for o, books in g.items() if isinstance(books, dict)} if isinstance(g, dict) else {}


def _write_given(inv, given: dict) -> None:
    for books in given.values():
        for b, m in books.items():
            if len(m) > KEEP_GIVEN:
                books[b] = dict(list(m.items())[-KEEP_GIVEN:])
    path = inv.root / GIVEN
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"format": 1, "given": given}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _apply(books: dict, op: dict, person, given: dict | None = None, batch: dict | None = None) -> dict:
    given = {} if given is None else given
    batch = {} if batch is None else batch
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
    origin, local = str(op.get("origin") or ""), str(op.get("local_rid") or "")
    mine = given.setdefault(origin, {}).setdefault(cat.BOOK, {}) if origin else {}
    if not rid:  # a new row: the server gives it its number, and remembers which it gave
        row = cat.save(values, who)
        real = str(row.get("id") or row.get(cat.config()["key"]) or "")
        if local:
            batch[(cat.BOOK, local)] = real
            if origin:
                mine[local] = real
        return {"status": "applied", "rid": real}
    if rid.startswith("new:"):  # a row the client added before it heard its number
        real = mine.get(rid[4:]) if origin else batch.get((cat.BOOK, rid[4:]))
        if not real:
            return {"status": "refused", "why": NOT_ADDED}
        rid = real
    elif not origin and re.fullmatch(r"\d+", rid) and batch.get((cat.BOOK, rid), rid) != rid:
        # an older client named a row it added in this batch by its own number: that number is another row here
        return {"status": "refused", "why": OWN_NUMBER}
    out = _apply_cells(cat, rid, values, base, who)
    return {**out, "rid": rid} if str(op.get("rid")).startswith("new:") else out


def _apply_cells(cat, rid: str, values: dict, base: dict, who: str) -> dict:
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


def file(svc, rel: str) -> Path | None:
    """A note's file (``info/<note id>/<name>``), for a client that opens it: its copy has the notes, not their files."""
    parts = rel.split("/")
    if len(parts) != 3 or parts[0] != "info":
        return None
    try:
        return svc.inventory.info_file(parts[1], parts[2])[0]
    except ToolError:
        return None


def call(svc, name: str, fields: dict, files: list, person) -> dict:
    """What a client sends while it reaches the server: a note with files, and replies in a note's conversation."""
    inv = svc.inventory
    who = person.name or str(fields.get("user") or "")
    if name == "add_info":
        return inv.add_info(str(fields.get("text") or ""), who, reagent=str(fields.get("reagent") or ""),
                            page=str(fields.get("page") or ""), consumable=str(fields.get("consumable") or ""), files=files)
    if name == "reply_info":
        return inv.reply_info(str(fields.get("id") or ""), who, str(fields.get("text") or ""), files=files,
                              answer_to=str(fields.get("answer_to") or ""), answer=str(fields.get("answer") or ""))
    raise ToolError("The lab's server doesn't know this.")


def standalone_status(svc) -> dict | None:
    """On its own (standalone.py): for the MISTER PLIS app's icon; None while no repository is set."""
    inv = svc.inventory
    if inv.github is None or not inv.url:
        return None
    st = inv.github.status_extra()
    return {"last_sync": st["synced_at"], "last_error": st["last_error"], "offline": st["offline"],
            "offline_why": st["offline_why"], "queued": st["queued"], "conflicts": st["conflicts"]}


def standalone_sync(svc) -> dict:
    return svc.inventory.sync("MISTER PLIS")


SYNC = SyncSpec(on_client="copy", revision=revision, snapshot=snapshot, apply_snapshot=apply_snapshot,
                pending_ops=pending_ops, apply_ops=apply_ops, ops_done=ops_done, conflicts=conflicts, resolve=resolve,
                file=file, call=call, standalone_status=standalone_status, standalone_sync=standalone_sync)
