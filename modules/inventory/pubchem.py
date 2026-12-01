"""Reagents: PubChem lookups for the tidy-up (no model, no key). A reagent with a PubChem CID or a CAS number gets its
empty identity cells filled from PubChem: CID, PubChem name, IUPAC name, formula, molar mass. Answers are cached in
``tidy/pubchem.json`` (30 days; "not found" for 7), so a run only asks about what it hasn't seen. See
docs/TIDY_AGENTS.md and PubChem's PUG REST (https://pubchem.ncbi.nlm.nih.gov/docs/pug-rest)."""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from mister_plis.errors import ToolError

from .service import _read_json, _write_json

BASE = "https://pubchem.ncbi.nlm.nih.gov/rest/pug"
KEEP = 30 * 86400
KEEP_MISSING = 7 * 86400
GAP = 0.25  # PubChem asks for at most 5 requests a second
MAX_ASKS = 120  # requests in one run; the rest waits for the next run
# what PubChem gives → the inventory's column
COLUMNS = {"cid": "pubchem_cid", "title": "name_pubchem", "iupac": "name_iupac", "formula": "formula", "mass": "molar_mass_g_mol"}
PROPS = "Title,IUPACName,MolecularFormula,MolecularWeight"


def _now() -> float:
    return time.time()


class PubChem:
    def __init__(self, cache: Path, opener=None):
        self.cache_file = cache
        self._open = opener or urllib.request.urlopen
        self.asked = 0
        self._last = 0.0
        self._cache: dict | None = None

    # ---- the cache -----------------------------------------------------------------------------------
    def _load(self) -> dict:
        if self._cache is None:
            d = _read_json(self.cache_file)
            self._cache = d if isinstance(d, dict) else {}
        return self._cache

    def save(self) -> None:
        if self._cache is not None:
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
            _write_json(self.cache_file, self._cache)

    def _cached(self, key: str):
        e = self._load().get(key)
        if isinstance(e, dict) and _now() - float(e.get("at") or 0) < (KEEP if e.get("v") is not None else KEEP_MISSING):
            return True, e.get("v")
        return False, None

    def _keep(self, key: str, value) -> None:
        self._load()[key] = {"at": round(_now()), "v": value}

    # ---- PubChem -------------------------------------------------------------------------------------
    def _get(self, path: str):
        if self.asked >= MAX_ASKS:
            raise ToolError("PubChem: enough questions for one run; the rest waits for the next run.")
        wait = GAP - (_now() - self._last)
        if wait > 0:
            time.sleep(wait)
        self.asked += 1
        self._last = _now()
        req = urllib.request.Request(BASE + path, headers={"Accept": "application/json", "User-Agent": "MISTER-PLIS-inventory"})
        try:
            with self._open(req, timeout=20) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise ToolError(f"PubChem answered with an error ({e.code}).") from None
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            raise ToolError(f"PubChem isn't answering ({getattr(e, 'reason', e)}).") from None
        except ValueError:
            raise ToolError("PubChem's answer wasn't JSON.") from None

    def cid_for_cas(self, cas: str) -> int | None:
        cas = cas.strip()
        hit, v = self._cached(f"cas:{cas}")
        if hit:
            return v
        # by name, not by the RN cross-reference: that lists every record naming the number (acetone: 180 and a
        # deuterated one), while the name search gives PubChem's own best match
        d = self._get(f"/compound/name/{urllib.parse.quote(cas)}/cids/JSON")
        cids = list(dict.fromkeys(int(c) for c in ((d or {}).get("IdentifierList") or {}).get("CID", [])))
        cid = cids[0] if len(cids) == 1 else None  # several compounds for one CAS number: not for the code to choose
        self._keep(f"cas:{cas}", cid)
        return cid

    def compound(self, cid: int) -> dict | None:
        hit, v = self._cached(f"cid:{cid}")
        if hit:
            return v
        d = self._get(f"/compound/cid/{int(cid)}/property/{PROPS}/JSON")
        props = (((d or {}).get("PropertyTable") or {}).get("Properties") or [None])[0]
        out = None
        if isinstance(props, dict):
            try:
                mass = round(float(props.get("MolecularWeight")), 3)
            except (TypeError, ValueError):
                mass = None
            out = {"cid": int(cid), "title": props.get("Title") or "", "iupac": props.get("IUPACName") or "",
                   "formula": props.get("MolecularFormula") or "", "mass": mass}
        self._keep(f"cid:{cid}", out)
        return out

    def lookup(self, cid=None, cas: str = "") -> dict | None:
        """PubChem's record of a reagent, by its CID, else its CAS number; None if PubChem doesn't know it."""
        if cid not in (None, ""):
            try:
                return self.compound(int(cid))
            except (TypeError, ValueError):
                return None
        if cas and re.fullmatch(r"\d{2,7}-\d{2}-\d", cas.strip()):
            c = self.cid_for_cas(cas)
            return self.compound(c) if c else None
        return None


def same_formula(a: str, b: str) -> bool:
    """The same formula, written with or without spaces, dots or subscripts."""
    norm = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")
    return re.sub(r"[\s·•*∙.]", "", str(a or "").translate(norm)) == re.sub(r"[\s·•*∙.]", "", str(b or "").translate(norm))
