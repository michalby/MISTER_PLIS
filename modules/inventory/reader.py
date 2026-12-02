"""What the tidy-up's model is shown, and how its answers are read (tidy.py).

A small local model (qwen3:8b on a laptop, a 30B-class one on the lab's server) answers well when it sees little:
the few items a note is about, not the whole inventory. So, for each note:

1. **The items it may be about** are found without the model (``candidates``): the note's words are matched with
   every reagent's and consumable's names (Polish endings ignored: "acetonu" is "aceton"), rarer words counting more,
   and with CAS, label and item numbers. A note sent from an item's page always includes that item. A long note (a
   walk round the lab) is matched clause by clause, so each thing it mentions brings its own items. Items that
   share a name ("SDS" three times) all come along, so the model can see that the note is ambiguous.
2. **The model sees only those items**, each with all it needs (where it is, each producer slot with its count, the
   next free slot), the columns it may change, and a few worked examples (``RULES``).
3. **It answers with operations**, not new values: ``"op": "add", "value": "2"`` for "two more bottles"; the code
   does the sum (``resolve``). The answer's ``summary`` comes first (it says what the model is about to do) and the
   ``question`` last, so a model doesn't decide a note is unclear before it has read it.

Items are written ``R<label_no>`` (a reagent) and ``C<item_no>`` (a consumable).
"""

from __future__ import annotations

import json
import math
import re

from mister_plis.text import fold

from .service import N_SLOTS, key_str

CODES = {"reagents": "R", "consumables": "C"}
BOOKS = {v: k for k, v in CODES.items()}
NAME_COLS = ("name_pl", "name_en", "name_pubchem", "name_iupac", "name_pl_original", "category", "size_spec", "used_for")
MAX_CANDIDATES = 24
PER_CLAUSE = 4
# what a slot shows in the list the model sees, in this order
SLOT_SHOWN = ("catalog_no", "container_size", "container_unit", "containers_count", "opened_date", "expiry_date", "to_order",
              "order_amount", "ordered", "avoid", "notes")
ROW_SHOWN = ("storage_category_primary", "storage_place", "storage_exact_location", "is_borrowed", "borrowed_by", "borrowed_date",
             "stock_min", "order_note", "general_notes")
STOP = {"the", "and", "for", "from", "with", "jest", "sa", "się", "sie", "nie", "the", "of", "to", "do", "na", "od", "ze", "we",
        "po", "za", "jak", "tak", "już", "juz", "tylko", "jeszcze", "trzeba", "mamy", "nam", "nowa", "nowe", "nowy", "nową",
        "jedna", "jeden", "jedno", "dwie", "dwa", "trzy", "more", "one", "two", "three", "have", "there", "are", "is", "a",
        "butelka", "butelki", "butelek", "butelke", "butelkę", "opakowanie", "opakowania", "opakowań", "bottle", "bottles",
        "pack", "packs", "box", "boxes", "pudełko", "pudełka", "pudełek", "sztuk", "szt", "lab", "labie", "półce", "polce",
        "szafie", "szafy", "szafa", "półka", "polka", "zamówić", "zamowic", "order", "check", "sprawdź", "sprawdz",
        "kończy", "konczy", "skończył", "skonczyl", "skończyła", "przyszły", "przyszly", "przyszła", "leży", "lezy", "zostało",
        "zostalo", "więcej", "wiecej", "mniej", "kolejne", "kolejna", "dzisiaj", "dziś", "dzis", "today"}
CLAUSES = re.compile(r"[.;\n]|,\s+|\s+(?:i|a|oraz|and|plus)\s+", re.I)


def code(book: str, rid: str) -> str:
    return f"{CODES.get(book, 'R')}{rid}"


def parse_item(s: str) -> tuple[str, str]:
    """("reagents"|"consumables"|"", the id) from "R85", "C3", "#85", "85"."""
    s = str(s or "").strip().lstrip("#").strip()
    m = re.fullmatch(r"([RrCc])\s*-?\s*(\d+)", s)
    if m:
        return BOOKS[m.group(1).upper()], key_str(m.group(2))
    return "", key_str(s)


def _tokens(text) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9µ]+", fold(str(text or ""))) if t not in STOP and len(t) >= 2]


def _stems(text) -> set[str]:
    out = set()
    for t in _tokens(text):
        if t.isdigit():
            out.add("#" + t)
        elif len(t) >= 3:
            out.add(t[:5])
            out.add("~" + t[:4])
            out.add("=" + t)  # the whole word: an exact match counts more
        else:
            out.add(t)  # "ml", "s", "m" (a size): kept whole
    return out


class Index:
    """Every item of the inventory (reagents and consumables), ready to be matched with a note's words."""

    def __init__(self, books: list[tuple[str, object]]):
        """``books``: (book name, Book) for each workbook."""
        self.items: list[tuple[str, dict, set[str], set[str]]] = []  # (book, row, name stems, producer stems)
        self.keys: dict[str, str] = {}
        df: dict[str, int] = {}
        for name, book in books:
            self.keys[name] = book.key
            for r in book.rows:
                names = _stems(" ".join(str(r.get(k) or "") for k in NAME_COLS))
                prods = _stems(" ".join(str(r.get(f"producer_{i}_name") or "") for i in range(1, N_SLOTS + 1)))
                self.items.append((name, r, names, prods))
                for s in names:
                    df[s] = df.get(s, 0) + 1
        n = max(1, len(self.items))
        self.idf = {s: math.log(1 + n / c) for s, c in df.items()}

    def _score(self, said: set[str], names: set[str], prods: set[str]) -> float:
        score = 0.0
        hit = False
        for s in said & names:
            w = self.idf.get(s, 1.0)
            if s.startswith("~"):
                w *= 0.5
            elif s.startswith("="):
                w *= 0.7
            elif s.startswith("#"):
                w *= 0.4
            else:
                hit = True
            score += w
        if not hit and not any(s.startswith(("~", "=")) for s in said & names):
            return 0.0  # a number alone ("2", "4") names nothing
        return score + 0.3 * len({s for s in said & prods if not s.startswith(("#", "~", "="))})

    def candidates(self, text: str, page: tuple[str, str] | None = None, limit: int = MAX_CANDIDATES) -> list[tuple[str, dict]]:
        """The items a note may be about, best first: (book, row)."""
        flat = re.sub(r"[^0-9]", " ", str(text or ""))
        cas = set(re.findall(r"\b\d{2,7}-\d{2}-\d\b", str(text or "")))
        numbers = set(flat.split())
        scored: dict[int, float] = {}
        clauses = [c for c in CLAUSES.split(str(text or "")) if c and c.strip()] or [str(text or "")]
        if len(clauses) > 1:
            clauses.append(str(text or ""))  # the whole note too: a name split by a comma still matches
        for clause in clauses:
            said = _stems(clause)
            if not said:
                continue
            got = []
            for i, (book, r, names, prods) in enumerate(self.items):
                s = self._score(said, names, prods)
                if s > 0:
                    got.append((s, i))
            if not got:
                continue
            got.sort(reverse=True)
            best = got[0][0]
            for s, i in got[:PER_CLAUSE * 3]:
                if s >= 0.6 * best:
                    scored[i] = max(scored.get(i, 0.0), s)
        for i, (book, r, _, _) in enumerate(self.items):
            rid = key_str(r[self.keys[book]])
            if page and page == (book, rid):
                scored[i] = scored.get(i, 0.0) + 100
            if str(r.get("cas_no") or "").strip() in cas:
                scored[i] = scored.get(i, 0.0) + 50
            if re.search(rf"(?:#|\bnr\.?\s*|\bno\.?\s*|\blabel\s*)({re.escape(rid)})\b", str(text or ""), re.I) and rid in numbers:
                scored[i] = scored.get(i, 0.0) + 20
        # a disposed item is shown only when nothing else matches as well (a note rarely is about one)
        ranked = sorted(scored, key=lambda i: (-(scored[i] * (0.5 if self.items[i][1].get("is_disposed") is True else 1)), i))
        out = []
        for i in ranked[:limit]:
            book, r, _, _ = self.items[i]
            out.append((book, r))
        return out


def _v(x) -> str:
    if x is True:
        return "yes"
    if x is False:
        return "no"
    if isinstance(x, float) and x.is_integer():
        return str(int(x))
    return str(x)


def describe(book: str, row: dict, key: str, fields: dict) -> str:
    """One item as the model sees it: its names, where it is, and each producer slot with what it holds."""
    rid = key_str(row[key])
    names = " / ".join(dict.fromkeys(str(row.get(k)) for k in ("name_pl", "name_en") if row.get(k)))
    extra = [f"{k}={_v(row[k])}" for k in ("category", "size_spec", "cas_no") if row.get(k) not in (None, "")]
    lines = [f"{code(book, rid)}: {names}" + (f" ({', '.join(extra)})" if extra else "") + (" — DISPOSED" if row.get("is_disposed") is True else "")]
    for k in ROW_SHOWN:
        if row.get(k) not in (None, "") and k in fields:
            lines.append(f"   {k} = {_v(row[k])}")
    free = None
    for i in range(1, N_SLOTS + 1):
        p = f"producer_{i}_"
        if p + "name" not in fields:
            break
        if not row.get(p + "name"):
            free = free or i
            continue
        bits = [f"{p}name = {row[p + 'name']}"] + [f"{k}={_v(row[p + k])}" for k in SLOT_SHOWN if row.get(p + k) not in (None, "")]
        if row.get(p + "containers_count") in (None, "") and p + "containers_count" in fields:
            bits.append("containers_count=(empty: never counted)")
        lines.append("   slot " + str(i) + ": " + ", ".join(bits))
    lines.append(f"   next free slot: {free}" if free else "   no free producer slot")
    return "\n".join(lines)


def columns_text(book: str, fields: dict, key: str) -> str:
    out = []
    for k, f in fields.items():
        if k == key or (f.get("slot") or 0) > 1 or f.get("virtual"):
            continue
        name = f"producer_N_{f['slot_key']}" if f.get("slot") else k
        kind = {"bool": "true/false", "number": "integer" if f.get("integer") else "number", "date": "yyyy-mm-dd",
                "choice": "one of", "multi": "list of", "longtext": "text"}.get(f["type"], "text")
        allowed = f" [{';'.join(f['options'])}]" if f.get("options") else ""
        out.append(f"{name} ({kind}{allowed})")
    return f"{book} ({CODES[book]}…): " + ", ".join(out)


RULES = """You keep a lab's inventory up to date from short notes people write or dictate, mostly in Polish. The inventory
has REAGENTS (items R<label_no>) and CONSUMABLES (items C<item_no>: pipette tips, membranes, gloves, tubes…). You see
only the items the note may be about, with what each holds now. Say which cells to change.

Each item has producer slots: producer_N_* (N = 1, 2, …) is one producer (brand) with its own catalog_no,
container_size, container_unit, containers_count (how many packs are in the lab), opened_date, to_order,
order_amount, ordered (and for consumables: avoid = don't buy this brand again, notes = how it works).

What notes mean:
- "two more", "another bottle", "dwie kolejne", "przyszły 3" (arrived) → op "add", value "2" / "1" / "3" on
  producer_N_containers_count of the matching slot. "one less", "zużyliśmy jedną", "jedno mniej" → op "add", value "-1".
- "there are 5", "leży 5", "zostało tylko jedno" (only one left) → op "set" the count to that number.
- "used up", "skończył się" (nothing left) → set containers_count "0". It stays in the inventory.
- "running low", "kończy się", "trzeba zamówić" → set producer_N_to_order "true" (and producer_N_order_amount if the
  note says how much, as written: "2 butelki").
- "moved to …", "przeniesiony do …" → set storage_exact_location (reagents) or storage_place (consumables), words
  from the note ("szafa B, półka 2").
- "opened", "otworzyłem" → set producer_N_opened_date to today's date.
- "thrown away", "wyrzuciliśmy", "nie używamy" → set is_disposed "true" and disposed_date today.
- "X borrowed it", "X pożyczył" → set is_borrowed "true", borrowed_by "X", borrowed_date today.
- a brand the item doesn't have yet → its NEXT FREE SLOT: producer_N_name (the brand as the lab spells it elsewhere:
  "Sigmy" → "Sigma-Aldrich", "Roth" → "Carl Roth") plus what the note gives (container_size, container_unit,
  containers_count with op "set").
- the note only asks for facts from the web (hazards, safety data sheet, storage temperature, product page) → no
  changes; a web task for each REAGENT named: what to find ("ask", in English) and the columns to fill.

DON'T GUESS — write a "question" (in the note's language) and no changes when:
- no listed item is the one the note means (a similar name is not the same: 2,4-D is not 2,4-dinitrophenol);
- several listed items fit and the note doesn't say which (two SDS, two producers of DMSO and the note doesn't say
  which slot);
- the note needs a NEW item added to the inventory.
If only part of a note is unclear, make the changes that are clear and ask about the rest in "question".

Values: numbers as digits; true/false; dates yyyy-mm-dd; an allowed value only; text as in the note. Change only what
the note asks for. Never invent catalogue numbers, sizes or names.

Answer JSON: {"summary": one line saying what you'll change, in the note's language,
 "changes": [{"item": "R85", "column": "producer_1_containers_count", "op": "add" or "set", "value": "2"}],
 "web_tasks": [{"item": "R12", "ask": "...", "columns": ["..."]}], "question": "" or what to ask}

EXAMPLES (today is 2026-03-10)
Note: "dwie kolejne butelki acetonu" — R1 aceton, slot 1: Carl Roth, containers_count=3
{"summary": "aceton: +2 butelki", "changes": [{"item": "R1", "column": "producer_1_containers_count", "op": "add", "value": "2"}], "web_tasks": [], "question": ""}
Note: "zostało tylko jedno opakowanie końcówek 200 µl" — C1 końcówki do pipet 200 µl, slot 1: Eppendorf, containers_count=10
{"summary": "końcówki 200 µl: zostało 1 opakowanie", "changes": [{"item": "C1", "column": "producer_1_containers_count", "op": "set", "value": "1"}], "web_tasks": [], "question": ""}
Note: "przyszły 3 butelki glicerolu 1 L od Sigmy" — R10 glicerol, slot 1: Carl Roth; next free slot: 2
{"summary": "glicerol: 3 × 1 L od Sigma-Aldrich w slocie 2", "changes": [{"item": "R10", "column": "producer_2_name", "op": "set", "value": "Sigma-Aldrich"}, {"item": "R10", "column": "producer_2_container_size", "op": "set", "value": "1"}, {"item": "R10", "column": "producer_2_container_unit", "op": "set", "value": "L"}, {"item": "R10", "column": "producer_2_containers_count", "op": "set", "value": "3"}], "web_tasks": [], "question": ""}
Note: "kończy się Tris, zamówić 2 opakowania; i wyrzuciłam stary chloroform" — R46 Tris, slots 1 and 2; R151 chloroform
{"summary": "Tris do zamówienia; chloroform wyrzucony", "changes": [{"item": "R151", "column": "is_disposed", "op": "set", "value": "true"}, {"item": "R151", "column": "disposed_date", "op": "set", "value": "2026-03-10"}], "web_tasks": [], "question": "Tris ma dwóch producentów (Fluka i Sigma-Aldrich) — którego zamówić?"}
Note: "check the hazards of sodium azide" — R123 azydek sodu
{"summary": "web: hazards of sodium azide", "changes": [], "web_tasks": [{"item": "R123", "ask": "Find the GHS pictograms and H statements in the SDS", "columns": ["ghs06_toxic", "ghs_hazard_statements"]}], "question": ""}
Note: "mamy nowy bufor HEPES-KOH" — nothing like it listed
{"summary": "nowy odczynnik", "changes": [], "web_tasks": [], "question": "Nie ma bufora HEPES-KOH w spisie — dodać go jako nowy odczynnik?"}"""

REVIEW_RULES = """Someone edited an item of a lab's inventory (reagents and consumables). You see the old and new values. Look only
for OBVIOUS mistakes: a value typed into the wrong column (a producer's name as a location, a catalogue number as a
size), a number or unit that can't be right (a 2500 L bottle, a 50 kg reagent jar, a negative count), a brand spelled
unlike everywhere else in the list, an opened date in the future. Most edits are fine: then "problem" is "".

Answer JSON: {"problem": "" or one line saying what is wrong, "changes": [{"item", "column", "op": "set", "value"}] to
fix it (only when the right value is certain, e.g. the old value), "question": "" or what to ask the person}

EXAMPLES
storage_exact_location: "szafa C" → "Sigma-Aldrich"  =>  {"problem": "a producer's name typed as the location", "changes": [{"item": "R71", "column": "storage_exact_location", "op": "set", "value": "szafa C"}], "question": ""}
producer_1_container_size: 2.5 → 2500 (unit L)  =>  {"problem": "a 2500 L bottle can't be right", "changes": [], "question": "2500 L — maybe 2.5 L or 2500 mL?"}
storage_exact_location: "" → "szafa A, półka 3"  =>  {"problem": "", "changes": [], "question": ""}
producer_2_containers_count: 4 → 3  =>  {"problem": "", "changes": [], "question": ""}"""

CHANGE = {"type": "object", "properties": {"item": {"type": "string"}, "column": {"type": "string"},
                                           "op": {"type": "string", "enum": ["set", "add"]}, "value": {"type": "string"}},
          "required": ["item", "column", "op", "value"]}
NOTE_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "changes": {"type": "array", "items": CHANGE},
        "web_tasks": {"type": "array", "items": {"type": "object", "properties": {
            "item": {"type": "string"}, "ask": {"type": "string"}, "columns": {"type": "array", "items": {"type": "string"}}},
            "required": ["item", "ask", "columns"]}},
        "question": {"type": "string"},
    },
    "required": ["summary", "changes", "web_tasks", "question"],
}
REVIEW_SCHEMA = {
    "type": "object",
    "properties": {"problem": {"type": "string"}, "changes": {"type": "array", "items": CHANGE}, "question": {"type": "string"}},
    "required": ["problem", "changes", "question"],
}


def normalise(out: dict) -> dict:
    """An answer in the format of before 0.37 (``clear``, ``ok``, ``label_no``) read like a new one."""
    for c in out.get("changes") or []:
        if isinstance(c, dict) and "item" not in c and "label_no" in c:
            c["item"] = f"R{str(c['label_no']).strip().lstrip('#')}"
        if isinstance(c, dict):
            c.setdefault("op", "set")
    for t in out.get("web_tasks") or []:
        if isinstance(t, dict) and "item" not in t and "label_no" in t:
            t["item"] = f"R{str(t['label_no']).strip().lstrip('#')}"
    if out.get("clear") is False and not out.get("question"):
        out["question"] = out.get("summary") or ""
    if "ok" in out and "problem" not in out:
        out["problem"] = "" if out.get("ok") is True else (out.get("summary") or "a mistake")
    return out


def task_text(today: str, note: dict, items: list[str], cols: list[str], page_item: str = "") -> str:
    when = note.get("when") or ""
    parts = [f"Today is {today}.", "", f"NOTE from {note.get('user') or 'someone'}{', ' + when if when else ''}:", note.get("text", ""), ""]
    if page_item:
        parts += [f"(The note was sent from the page of {page_item}.)", ""]
    parts += ["ITEMS IT MAY BE ABOUT:" if items else "NO ITEM IN THE INVENTORY MATCHES THE NOTE'S WORDS.", *items, "", "COLUMNS:", *cols]
    return "\n".join(parts)


def review_text(today: str, item: str, diff: dict, now: str, producers: list[str]) -> str:
    changed = "\n".join(f"- {k}: {json.dumps(o, ensure_ascii=False, default=str)} → {json.dumps(n, ensure_ascii=False, default=str)}"
                        for k, (o, n) in list(diff.items())[:40])
    return "\n".join([f"Today is {today}.", "", f"EDIT of {item}, old → new:", changed, "", "The item now:", now, "",
                      "Brands as the lab spells them: " + "; ".join(producers[:80])])
