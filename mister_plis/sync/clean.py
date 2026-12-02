"""A job a computer sends (``commit``), made safe before it is shown to anyone (docs/AUDIT_2026-12.md S1, S3).

A paired device could send any record: raw HTML in its results (shown to everyone as the result page draws it), links
to files elsewhere, a date in the future to stay on top of every list, or an input claiming a colleague's upload. The
server keeps what a result *is* and makes again what it *shows*: no raw ``html`` (a Markdown text or an alert is drawn
again from its ``md`` with the server's own renderer, which shows HTML as text), file links only to the job's own files,
dates no later than now, and only the inputs whose upload id is the computer's own.
"""

from __future__ import annotations

import html
import re
import time
from urllib.parse import unquote

from ..outputs import MD_EXTENSIONS, _markdown
from . import manifest

LEVELS = ("info", "success", "warning", "error")
FILE_KINDS = ("image", "file", "video")
TEXT_KEYS = ("title", "caption", "unit", "help", "description", "label", "name", "value", "level", "text", "md")


def _text(v, limit: int = 100_000) -> str:
    return str(v if v is not None else "")[:limit]


def _plain(markup: str) -> str:
    """HTML without its tags: what a raw HTML result says, as text."""
    return html.unescape(re.sub(r"<[^>]*>", " ", markup or "")).strip()


def clean_output(o, job_id: str, files: set[str]) -> dict | None:
    """One result as the server will show it, or None when it can't be shown safely."""
    if not isinstance(o, dict):
        return None
    kind = o.get("kind")
    if kind in ("html", "alert"):
        md = o.get("md")
        if not isinstance(md, str):  # raw HTML (outputs.HTML): kept as its text only
            return {"kind": "text", "title": "", "text": _plain(_text(o.get("html")))}
        out = {"kind": kind, "md": _text(md), "html": _markdown(_text(md), MD_EXTENSIONS[kind])}
        if kind == "alert":
            out["level"] = o.get("level") if o.get("level") in LEVELS else "info"
        return out
    if kind == "text":
        return {"kind": "text", "title": _text(o.get("title"), 300), "text": _text(o.get("text"))}
    if kind == "metric":
        out = {k: _text(o.get(k), 300) for k in ("label", "value", "unit", "help") if o.get(k) is not None}
        raw = o.get("raw")
        return {"kind": "metric", **out, "raw": raw if isinstance(raw, (int, float, str)) and not isinstance(raw, bool) else None,
                "highlight": bool(o.get("highlight"))}
    if kind in ("table", "plot"):
        out = {k: v for k, v in o.items() if k not in ("html",)}
        for k in ("title", "caption"):
            if k in out:
                out[k] = _text(out[k], 300)
        return out
    if kind in FILE_KINDS:
        url = str(o.get("url") or "")
        prefix = f"/api/jobs/{job_id}/files/"
        rel = manifest.safe_path(unquote(url[len(prefix):])) if url.startswith(prefix) else None
        if rel is None or rel not in files:
            return None  # a link elsewhere, or to a file the job doesn't have
        out = {"kind": kind, "url": prefix + rel, "name": _text(o.get("name"), 300), "title": _text(o.get("title"), 300),
               "size": o.get("size") if isinstance(o.get("size"), int) else 0}
        for k in ("caption", "label", "description"):
            if o.get(k) is not None:
                out[k] = _text(o.get(k), 1000)
        if kind == "file":
            out["primary"] = bool(o.get("primary"))
        return out
    return None


def clean_record(rec: dict, job_id: str, files: set[str], foreign_upload, now: float | None = None) -> dict:
    """``rec`` (a computer's job record) made safe: see the module's text. ``files``: the paths the job came with;
    ``foreign_upload(id)``: whether an upload id is someone else's on this server (an upload here, another job's input)."""
    now = time.time() if now is None else now
    rec = dict(rec)
    rec["outputs"] = [c for c in (clean_output(o, job_id, files) for o in rec.get("outputs") or []) if c is not None]
    for k in ("created", "started", "finished"):
        v = rec.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            rec[k] = min(float(v), now)
        elif v is not None:
            rec[k] = None if k != "created" else now
    inputs = rec.get("inputs") if isinstance(rec.get("inputs"), dict) else {}
    kept: dict[str, list] = {}
    for name, entries in inputs.items():
        good = []
        for e in entries if isinstance(entries, list) else []:
            if not isinstance(e, dict):
                continue
            uid = str(e.get("id") or "")
            if uid and foreign_upload(uid):
                continue  # claims an upload this computer didn't send
            if e.get("kept") and str(e.get("path") or "") not in files:
                e = {**e, "kept": False, "path": ""}  # its copy didn't come with the job
            good.append(e)
        kept[str(name)] = good
    rec["inputs"] = kept
    return rec
