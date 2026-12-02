"""The base's routes, one router per area (docs/ARCHITECTURE.md). Which are mounted depends on the role
(mister_plis/role.py; ``mister_plis.app.create_app``): the lab's server has every one but :mod:`.client`; a client has
:mod:`.pages`, :mod:`.jobs`, :mod:`.labels` and :mod:`.client` — the routes that change the lab's settings don't exist
there (404).

Every route that changes something is marked (mister_plis/access.py; tests/test_access.py finds one without):"""

from fastapi import Depends

from .. import access

PUBLIC = [Depends(access.public_access)]  # signing in and out: no signed-in person needed
SETTINGS = [Depends(access.settings_access)]  # the lab's settings: admins, on the lab's server only
CLIENT_OK = [Depends(access.client_settings_access)]  # …a setting a client keeps for itself, so on a client too
WORK = [Depends(access.work_access)]  # everyday work
