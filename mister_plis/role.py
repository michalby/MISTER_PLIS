"""Which role this MISTER PLIS runs in — the lab's **server**, a **client** of it, or **standalone** (the MISTER PLIS app
on its own, without a lab server; docs/CLIENT.md) — and what each may do.

This is the one place that asks. Everything else says ``role.is_client()``, ``role.is_server()`` or, better, what it
needs: ``role.can("accounts")``. A capability names something only some roles have; the server has everything but
what makes a client a client. Standalone is the app on one person's computer like a client (its window only, no
accounts, no lab setup, no git), but with nothing to sync with but GitHub: its tools are downloaded from GitHub
(``tool_downloads``) and the modules that say so sync their data with GitHub directly.

``ROLE`` comes from config.toml / ``MISTER_PLIS_ROLE`` (``settings.role``). Tests may set it (``monkeypatch.setattr(
role, "ROLE", "client")``) before building an app with ``mister_plis.app.create_app()``.
"""

from __future__ import annotations

from .config import settings

SERVER, CLIENT, STANDALONE = "server", "client", "standalone"
ROLES = (SERVER, CLIENT, STANDALONE)
ROLE: str = settings.role if settings.role in ROLES else SERVER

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
    "printer": frozenset({SERVER, STANDALONE}),  # the label printer itself (a client prints through the server)
    "announce": frozenset({SERVER}),  # Bonjour on the local network
    "git": frozenset({SERVER}),  # a client has no git (gitutil.run)
    "files_origin": frozenset({SERVER}),  # stored files from an origin of their own (fileorigin.py)
    # a client only
    "sync_client": frozenset({CLIENT}),  # the sync engine, /sync, /api/client/*
    # the app on one person's computer: a client, or standalone
    "launch_secret": frozenset({CLIENT, STANDALONE}),  # only the MISTER PLIS app's own window may use it
    "own_computer": frozenset({CLIENT, STANDALONE}),  # one person's: no accounts, 127.0.0.1 only, the app's /api/client/*
    # standalone only
    "tool_downloads": frozenset({STANDALONE}),  # tool sources downloaded from GitHub (no git): Settings → Tools & GitHub
}


def is_client() -> bool:
    """A client of a lab's server (not standalone: see :func:`own_computer`)."""
    return ROLE == CLIENT


def is_server() -> bool:
    return ROLE == SERVER


def is_standalone() -> bool:
    return ROLE == STANDALONE


def own_computer() -> bool:
    """The MISTER PLIS app on one person's computer: a client or standalone."""
    return ROLE in (CLIENT, STANDALONE)


def can(name: str) -> bool:
    """Whether this MISTER PLIS has the capability ``name`` (a key of :data:`CAPABILITIES`; an unknown one raises)."""
    try:
        return ROLE in CAPABILITIES[name]
    except KeyError:
        raise KeyError(f"unknown capability {name!r}: one of {', '.join(sorted(CAPABILITIES))}") from None
