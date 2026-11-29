"""The sync between a lab's server and the laptops that run MISTER PLIS on their own (docs/CLIENT_PLAN.md).

- **On the server** (``role = "server"``, the default): devices and their tokens (:mod:`.devices`), the change journal
  (:mod:`.journal`) and the sync API at ``/api/sync/v1/`` (:mod:`.server`).
- **On a laptop** (``role = "client"`` in config.toml): the sync engine (:mod:`.client`), which only ever connects to
  the server — the server never connects to a laptop.

Both sides check every file they take in (its size and SHA-256, :mod:`.manifest`) before it is used, and nothing is
sent twice: every upload and every change has an id.
"""

SYNC_API = 1  # the sync's own version: a laptop and a server sync only when they have the same one
DEVICE_PREFIX = "mpd_"  # a device token
