"""Reagents: consistency checks for the tidy-up (no model). Each finding is listed for a person, never changed by
itself: a CAS number with a wrong check digit, the same reagent twice, a molar mass that doesn't match the formula,
an H statement whose GHS pictogram isn't ticked. See docs/TIDY_AGENTS.md."""

from __future__ import annotations

import re

from mister_plis.text import fold

from .service import Book, key_str

# Standard atomic weights (IUPAC, abridged), enough for the formulas of a lab's reagents
WEIGHTS = {
    "H": 1.008, "He": 4.0026, "Li": 6.94, "Be": 9.0122, "B": 10.81, "C": 12.011, "N": 14.007, "O": 15.999, "F": 18.998,
    "Ne": 20.180, "Na": 22.990, "Mg": 24.305, "Al": 26.982, "Si": 28.085, "P": 30.974, "S": 32.06, "Cl": 35.45,
    "Ar": 39.948, "K": 39.098, "Ca": 40.078, "Sc": 44.956, "Ti": 47.867, "V": 50.942, "Cr": 51.996, "Mn": 54.938,
    "Fe": 55.845, "Co": 58.933, "Ni": 58.693, "Cu": 63.546, "Zn": 65.38, "Ga": 69.723, "Ge": 72.630, "As": 74.922,
    "Se": 78.971, "Br": 79.904, "Kr": 83.798, "Rb": 85.468, "Sr": 87.62, "Y": 88.906, "Zr": 91.224, "Nb": 92.906,
    "Mo": 95.95, "Ru": 101.07, "Rh": 102.91, "Pd": 106.42, "Ag": 107.87, "Cd": 112.41, "In": 114.82, "Sn": 118.71,
    "Sb": 121.76, "Te": 127.60, "I": 126.90, "Xe": 131.29, "Cs": 132.91, "Ba": 137.33, "La": 138.91, "Ce": 140.12,
    "Nd": 144.24, "Sm": 150.36, "Eu": 151.96, "Gd": 157.25, "Tb": 158.93, "Dy": 162.50, "Er": 167.26, "Yb": 173.05,
    "Hf": 178.49, "Ta": 180.95, "W": 183.84, "Re": 186.21, "Os": 190.23, "Ir": 192.22, "Pt": 195.08, "Au": 196.97,
    "Hg": 200.59, "Tl": 204.38, "Pb": 207.2, "Bi": 208.98, "Th": 232.04, "U": 238.03, "D": 2.014,
}
_TOKEN = re.compile(r"([A-Z][a-z]?|\(|\)|\[|\]|\d+(?:\.\d+)?)")

# Which GHS pictogram an H statement calls for (GHS rev. 9 / CLP). GHS07 is left out where a stronger pictogram
# covers it (see _expected).
PICTOGRAM = {
    "01": {200, 201, 202, 203, 204, 240, 241},
    "02": {220, 222, 223, 224, 225, 226, 228, 241, 242, 250, 251, 252, 260, 261},
    "03": {270, 271, 272},
    "04": {280, 281},
    "05": {290, 314, 318},
    "06": {300, 301, 310, 311, 330, 331},
    "07": {302, 312, 315, 317, 319, 332, 335, 336},
    "08": {304, 334, 340, 341, 350, 351, 360, 361, 370, 371, 372, 373},
    "09": {400, 410, 411},
}
H_CODE = re.compile(r"\bH\s?(\d{3})")
H_COLUMN = "ghs_hazard_statements"


def cas_ok(cas: str) -> bool | None:
    """True or False for something written like a CAS number; None if it doesn't look like one at all."""
    m = re.fullmatch(r"(\d{2,7})-(\d{2})-(\d)", (cas or "").strip())
    if not m:
        return None
    digits = (m.group(1) + m.group(2))[::-1]
    return sum((i + 1) * int(d) for i, d in enumerate(digits)) % 10 == int(m.group(3))


def molar_mass(formula: str) -> float | None:
    """The molar mass of a formula such as ``CuSO4·5H2O`` or ``Ca(NO3)2``; None if it can't be read."""
    s = re.sub(r"\s+", "", str(formula or ""))
    if not s or len(s) > 120:
        return None
    total = 0.0
    for part in re.split(r"[·•*∙.]", s):
        m = re.match(r"^(\d+)(?=[A-Z(\[])", part)  # "5H2O"
        mult, part = (int(m.group(1)), part[m.end():]) if m else (1, part)
        if not part:
            return None
        tokens = _TOKEN.findall(part)
        if "".join(tokens) != part:
            return None
        stack: list[float] = [0.0]
        i = 0
        while i < len(tokens):
            t = tokens[i]
            nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
            n = float(nxt) if re.fullmatch(r"\d+(?:\.\d+)?", nxt) else None
            if t in "([":
                stack.append(0.0)
            elif t in ")]":
                if len(stack) < 2:
                    return None
                group = stack.pop() * (n or 1)
                stack[-1] += group
                i += 1 if n is not None else 0
            elif t in WEIGHTS:
                stack[-1] += WEIGHTS[t] * (n or 1)
                i += 1 if n is not None else 0
            else:
                return None
            i += 1
        if len(stack) != 1:
            return None
        total += stack[0] * mult
    return round(total, 3) if total else None


def _num(k: str):
    return (0, int(k), "") if k.isdigit() else (1, 0, k)


def _name_key(s) -> str:
    return re.sub(r"[^a-z0-9]", "", fold(str(s or "")))


def _expected(codes: set[int], ticked: set[str]) -> set[str]:
    """The pictograms the H statements call for, with CLP's precedence rules (Art. 26): next to GHS06 there is no
    GHS07; next to GHS05 none for skin or eye irritation; next to GHS08 for respiratory sensitisation none for skin
    sensitisation or irritation; next to GHS01, GHS02 and GHS03 are optional."""
    want = {p for p, hs in PICTOGRAM.items() if codes & hs}
    have = want | ticked
    if "07" in want:
        only07 = codes & PICTOGRAM["07"]
        if "06" in have:
            only07 = set()
        if "05" in have:
            only07 -= {315, 319}
        if 334 in codes:
            only07 -= {315, 317, 319}
        if not only07:
            want.discard("07")
    if "01" in have:
        want -= {"02", "03"}
    return want


def findings(book: Book, fields: dict[str, dict], name) -> list[dict]:
    """Everything that looks wrong, for a person: ``{"label_no", "name", "column", "label", "label_pl", "value",
    "problem", "kind"}``."""
    key = book.key
    out: list[dict] = []

    def add(row, col, value, problem, kind):
        f = fields.get(col, {"label": col, "label_pl": col})
        out.append({"label_no": key_str(row[key]), "name": name(row), "column": col, "label": f["label"], "label_pl": f["label_pl"],
                    "value": value if isinstance(value, (str, int, float, bool)) or value is None else str(value),
                    "problem": problem, "kind": kind})

    live = [r for r in book.rows if r.get("is_disposed") is not True]
    # CAS numbers
    if "cas_no" in fields:
        for r in book.rows:
            v = r.get("cas_no")
            if isinstance(v, str) and v.strip() and cas_ok(v) is False:
                add(r, "cas_no", v, "the CAS number's check digit is wrong", "cas")
    # the same reagent twice: the same name (Polish or English, spelling and case ignored). The same CAS number alone
    # isn't enough — ethanol 70 % and 96 %, or dextran 40 and 70, are different products of one substance
    names = [c for c in ("name_pl", "name_en") if c in fields]
    twins: dict[str, set[str]] = {}
    for col in names:
        groups: dict[str, list[dict]] = {}
        for r in live:
            k = _name_key(r.get(col))
            if k:
                groups.setdefault(k, []).append(r)
        for rows in groups.values():
            for r in rows if len(rows) > 1 else []:
                twins.setdefault(key_str(r[key]), set()).update(key_str(o[key]) for o in rows if o is not r)
    by_key = {key_str(r[key]): r for r in live}
    for rid, others in twins.items():
        r = by_key[rid]
        col = names[0]
        add(r, col, r.get(col), "maybe the same reagent as label_no {others}".replace("{others}", ", ".join(sorted(others, key=_num))), "duplicate")
    # molar mass against the formula
    if "formula" in fields and "molar_mass_g_mol" in fields:
        for r in live:
            mass, formula = r.get("molar_mass_g_mol"), r.get("formula")
            if r.get("is_polymer_or_mixture") is True or not isinstance(mass, (int, float)) or isinstance(mass, bool) or not formula:
                continue
            calc = molar_mass(str(formula))
            if calc and abs(calc - mass) > max(0.6, 0.01 * calc):
                add(r, "molar_mass_g_mol", mass, f"the formula {formula} gives {calc:g} g/mol", "mass")
    # H statements against the pictograms
    pics = {m.group(1): k for k in fields if (m := re.match(r"^ghs(0\d)_", k))}
    if H_COLUMN in fields and pics:
        for r in live:
            codes = {int(c) for c in H_CODE.findall(str(r.get(H_COLUMN) or ""))}
            if not codes:
                continue
            ticked = {p for p, k in pics.items() if r.get(k) is True}
            for p in sorted(_expected(codes, ticked) - ticked):
                if p in pics:
                    add(r, pics[p], r.get(pics[p]), f"the H statements call for GHS{p}, which isn't ticked", "ghs")
    return out
