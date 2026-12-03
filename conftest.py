import os
import sys
import tempfile
from pathlib import Path

# Keep test runs away from the real instance: a dev server on this checkout keeps its config.toml, secrets/ (sign-in
# sessions, paired computers' tokens) and logs/ here, and a test run must never sign its people out or unpair them.
# Parallel runs (pytest -n auto): the workers inherit the folders made here by the main process, so each worker makes
# its own; a folder given from outside (not named in MISTER_PLIS_TEST_DIRS) is kept.
_made = os.environ.get("MISTER_PLIS_TEST_DIRS", "").split(",") if os.environ.get("PYTEST_XDIST_WORKER") else []
for _var, _prefix in (("MISTER_PLIS_HOME", "mister_plis_home_"), ("MISTER_PLIS_DATA_DIR", "mister_plis_test_")):
    if _var in _made or _var not in os.environ:
        os.environ[_var] = tempfile.mkdtemp(prefix=_prefix)
        _made.append(_var)
os.environ["MISTER_PLIS_TEST_DIRS"] = ",".join(_made)
# set up already (as if "Skip for now" was pressed), so the pages don't lead to the setup page; tests of it start over
_lab = Path(os.environ["MISTER_PLIS_DATA_DIR"]) / "lab.json"
if not _lab.exists():
    _lab.write_text('{"format": 1, "state": "skipped"}', encoding="utf-8")
ROOT = Path(__file__).resolve().parent
os.environ.setdefault("MISTER_PLIS_MODULE_INVENTORY_REPO", "")  # no GitHub during tests
os.environ.setdefault("MISTER_PLIS_MODULE_NOTEBOOK_REPO", "")
os.environ.setdefault("MISTER_PLIS_SERVER_NAMES", "testserver")  # the name FastAPI's TestClient uses (access.known_host)
os.environ.setdefault("MISTER_PLIS_DESKTOP_NOTIFICATIONS", "0")  # no notifications on the screen of whoever runs them
os.environ.setdefault("MISTER_PLIS_FETCH_TOOL_SOURCES", "0")  # nor tool sources:
os.environ.setdefault("MISTER_PLIS_TOOL_FOLDERS", str(ROOT / "tests" / "fixtures" / "toolsource"))  # the test tools
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))  # shared helpers (test_backup._run…) for every test folder

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402

from mister_plis import toolsources as _toolsources  # noqa: E402

# Nor the tool sources a server on this checkout has fetched into bundled-tools/ (a dev server running beside the tests):
# the tests see an empty bundled folder, as a fresh checkout has.
_toolsources.BUNDLED_DIR = Path(tempfile.mkdtemp(prefix="mister_plis_bundled_"))
_toolsources.sources.bundled_root = _toolsources.BUNDLED_DIR  # the server's own, made when the module was imported


@pytest.fixture(scope="session", autouse=True)
def open_server():
    """A lab server can't be used before its first account (access.first_account_needed): most tests use the server
    without accounts, so this is off for them; tests of it turn it on (``first_account_required``)."""
    from mister_plis import access

    import mister_plis.app  # noqa: F401  (sets access.needs_accounts, which this replaces)

    access.needs_accounts = lambda: False
    yield


@pytest.fixture
def first_account_required():
    """A lab server as it really runs: nothing works until its first account exists."""
    from mister_plis import access

    access.needs_accounts = lambda: True
    yield
    access.needs_accounts = lambda: False


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient

    from mister_plis.app import app

    with TestClient(app) as c:
        c.cookies.set("lang", "en")
        yield c


@pytest.fixture
def client_app(monkeypatch):
    """A client's app (role = "client", as the client app runs it) built in this process, on the tests' services:
    ``make(engine)`` → a TestClient of it, with ``engine`` as its sync engine (a SyncClient, say). The role stays
    "client" until the test ends (mister_plis/role.py)."""
    from fastapi.testclient import TestClient

    from mister_plis import role
    from mister_plis.app import create_app
    from mister_plis.services import svc

    made = []

    def make(engine):
        monkeypatch.setattr(role, "ROLE", role.CLIENT)
        monkeypatch.setattr(svc, "sync_client", engine)
        c = TestClient(create_app(with_modules=False))
        c.cookies.set("lang", "en")
        made.append(c)
        return c

    yield make
    for c in made:
        c.close()


@pytest.fixture
def table_csv(tmp_path):
    rng = np.random.default_rng(1)
    x = np.linspace(0.1, 10, 30)
    df = pd.DataFrame({
        "dose": x,
        "response": 2.5 * x + 1 + rng.normal(0, 0.3, x.size),
        "decay": 5 * np.exp(-0.4 * x) + 0.5 + rng.normal(0, 0.02, x.size),
        "group": np.repeat(["ctrl", "drugA", "drugB"], 10),
    })
    p = tmp_path / "data.csv"
    df.to_csv(p, index=False)
    return p


@pytest.fixture
def accounts_on(client):
    """The lab has accounts (sign-in is on): an admin and a member, each with a password. Returns sign_in(name) → a
    TestClient signed in as them (the session's client stays signed out). Everything is gone afterwards."""
    from fastapi.testclient import TestClient

    from mister_plis import app as app_module

    store = app_module.lab_accounts
    people = app_module.merged_people  # renames and attached names merge names: put back afterwards
    merges, log = dict(people._merged), list(people.log)
    store.create("Ada Admin", "admin", "admin-password", "test")
    store.create("Mo Member", "member", "member-password", "test")
    made = []

    def sign_in(name: str, password: str | None = None) -> TestClient:
        c = TestClient(app_module.app)
        c.cookies.set("lang", "en")
        pw = password or {"Ada Admin": "admin-password", "Mo Member": "member-password"}[name]
        r = c.post("/api/login", json={"name": name, "password": pw})
        assert r.status_code == 200, r.text
        made.append(c)
        return c

    yield sign_in
    for c in made:
        c.close()
    for f in (store.file, store.sessions_file):
        f.unlink(missing_ok=True)
    store._cache, store._sessions = None, None
    app_module.sign_in_throttle.failures.clear()
    people._merged, people.log = merges, log
    people._save()
