"""The lab notebook on the laptops that run MISTER PLIS on their own (mister_plis/modules.py, SyncSpec;
docs/CLIENT_PLAN.md §4.3): read-only there too. The server sends the folders it shows (its sparse copy of the vault,
without git) at its commit; a laptop keeps them and indexes them as the server does."""

from __future__ import annotations

import json

from mister_plis.modules import SyncSpec


def revision(nb) -> str:
    if not nb.enabled or not nb.cloned():
        return ""
    commit = nb._commit() or {}
    return f"{commit.get('commit', '')}:{','.join(nb.folders())}"


def shown_files(nb) -> list[str]:
    """What a laptop may have: the notes of the folders the lab shows, and the pictures and files they use — never
    another folder of the vault, whatever the server's own copy holds."""
    idx = nb.index
    files = {n.path for n in idx.notes.values()} | set(idx.attachments)
    return sorted(f for f in files if (nb.vault / f).is_file())


def snapshot(nb):
    import io
    import tarfile
    import time

    rev = revision(nb)
    if not rev:
        return None
    mark = json.dumps({"commit": nb._commit(), "folders": nb.folders()}, ensure_ascii=False).encode("utf-8")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo(nb.COPY_MARK)
        info.size, info.mtime = len(mark), int(time.time())
        tar.addfile(info, io.BytesIO(mark))
        for rel in shown_files(nb):
            tar.add(nb.vault / rel, arcname=rel, recursive=False)
    return rev, buf.getvalue()


def apply_snapshot(nb, rev: str, data: bytes) -> None:
    from mister_plis.sync.server import untar_into

    untar_into(data, nb.vault)
    try:
        mark = json.loads((nb.vault / nb.COPY_MARK).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        mark = {}
    if isinstance(mark.get("folders"), list):
        nb._save_settings(folders=[str(f) for f in mark["folders"]])
    nb.index = nb.build_index()


SYNC = SyncSpec(on_laptop="copy", revision=revision, snapshot=snapshot, apply_snapshot=apply_snapshot)
