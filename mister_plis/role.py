"""Which role this MISTER PLIS runs in — the lab's **server** or a **client** (docs/CLIENT.md) — and what each may do.

This is the one place that asks. Everything else says ``role.is_client()``, ``role.is_server()`` or, better, what it
needs: ``role.can("accounts")``. A capability names something only one of the two has; the server has everything but
what makes a client a client.

``ROLE`` comes from config.toml / ``MISTER_PLIS_ROLE`` (``settings.role``). Tests may set it (``monkeypatch.setattr(
role, "ROLE", "client")``) before building an app with ``mister_plis.app.create_app()``.
"""

from __future__ import annotations

from .config import settings

SERVER, CLIENT = "server", "client"
ROLE: str = CLIENT if settings.role == CLIENT else SERVER

# name → the roles that have it
CAPABILITIES: dict[str, frozenset[str]] = {
    # the lab's server only
    "accounts": frozenset({SERVER}),  # sign-in, accounts, sessions, the activity log
    "lab_settings": frozenset({SERVER}),  # Settings' lab-wide tabs and every settings_access route
    "lab_setup": frozenset({SERVER}),  # /setup, lab files, the setup code
    "tool_sources": frozenset({SERVER}),  # fetching, adding and updating tool sources
    "backups": frozenset({SERVER}),  # the backup folder, the catalogue, importing from it
    "updates": frozenset({SERVER}),  # git sync, branches, the nightly auto-update, snapshots, restart
    "transfer": frozenset({SERVER}),  # moving a whole server
    "sync_server": frozenset({SERVER}),  # /api/sync/v1, devices, the journal
    "feedback_store": frozenset({SERVER}),  # the lab's feedback list (a client sends its feedback there with the sync)
    "printer": frozenset({SERVER}),  # the label printer itself (a client prints through the server)
    "announce": frozenset({SERVER}),  # Bonjour on the local network
    "git": frozenset({SERVER}),  # a client has no git (gitutil.run)
    "files_origin": frozenset({SERVER}),  # stored files from an origin of their own (fileorigin.py)
    # a client only
    "sync_client": frozenset({CLIENT}),  # the sync engine, /sync, /api/client/*
    "launch_secret": frozenset({CLIENT}),  # only the client app's own window may use it
}


def is_client() -> bool:
    return ROLE == CLIENT


def is_server() -> bool:
    return ROLE != CLIENT


def can(name: str) -> bool:
    """Whether this MISTER PLIS has the capability ``name`` (a key of :data:`CAPABILITIES`; an unknown one raises)."""
    try:
        return ROLE in CAPABILITIES[name]
    except KeyError:
        raise KeyError(f"unknown capability {name!r}: one of {', '.join(sorted(CAPABILITIES))}") from None
