"""Benchmark the inventory's tidy-up (modules/inventory/tidy.py) against a local Ollama model, on a copy of a lab's
inventory repository: a few counts and 14 consumables are added, then 16 notes and 3 edits are read and scored.
The notes name common reagents (acetone, methanol, SDS…); an inventory without them scores lower. docs/TIDY_AGENTS.md §6.

usage (from the mister-plis folder):
    .venv/bin/python scripts/bench_tidy.py <inventory repo (path or URL)> <work folder> [--model qwen3:8b] [--think] [--only N1,N2]
Nothing is pushed to the inventory: it is cloned into the work folder.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from modules.inventory.service import Consumables, Inventory  # noqa: E402
from modules.inventory.tidy import Tidy  # noqa: E402

TODAY = time.strftime("%Y-%m-%d")

SEED_REAGENTS = {
    "1": {"producer_1_container_size": 1, "producer_1_container_unit": "L", "producer_1_containers_count": 3},
    "85": {"producer_1_container_size": 2.5, "producer_1_container_unit": "L", "producer_1_containers_count": 2},
    "167": {"producer_1_container_size": 1, "producer_1_container_unit": "L", "producer_1_containers_count": 4},
    "71": {"producer_1_container_size": 1, "producer_1_container_unit": "kg", "producer_1_containers_count": 2},
    "10": {"producer_1_container_size": 1, "producer_1_container_unit": "L", "producer_1_containers_count": 1},
    "157": {"producer_1_container_size": 2.5, "producer_1_container_unit": "L", "producer_1_containers_count": 1},
}
SEED_CONS = [  # name_pl, name_en, category, size_spec, place, brand, pack size, unit, count
    ("końcówki do pipet 200 µl", "pipette tips 200 µl", "końcówki do pipet", "200 µl", "szafka 2", "Eppendorf", 96, "szt.", 10),
    ("końcówki do pipet 1000 µl", "pipette tips 1000 µl", "końcówki do pipet", "1000 µl", "szafka 2", "Eppendorf", 96, "szt.", 6),
    ("końcówki do pipet 10 µl", "pipette tips 10 µl", "końcówki do pipet", "10 µl", "szafka 2", "Gilson", 96, "szt.", 4),
    ("membrana PVDF", "PVDF membrane", "membrany", "0,45 µm", "szafka 5", "Millipore", 1, "rolka", 1),
    ("membrana nitrocelulozowa", "nitrocellulose membrane", "membrany", "0,2 µm", "szafka 5", "Amersham", 1, "rolka", 2),
    ("bibuła Whatman 3MM", "Whatman 3MM paper", "bibuła", "46 × 57 cm", "szafka 5", "Whatman", 100, "arkuszy", 1),
    ("szkiełka nakrywkowe", "coverslips", "szkiełka", "18 × 18 mm", "szuflada 1", "Menzel", 100, "szt.", 5),
    ("fiolki HPLC", "HPLC vials", "fiolki HPLC", "2 ml", "szafka 7", "Agilent", 100, "szt.", 3),
    ("probówki 1,5 ml", "microtubes 1.5 ml", "probówki", "1,5 ml", "szafka 3", "Eppendorf", 500, "szt.", 8),
    ("probówki Falcon 50 ml", "Falcon tubes 50 ml", "probówki", "50 ml", "szafka 3", "Corning", 25, "szt.", 4),
    ("rękawiczki nitrylowe M", "nitrile gloves M", "rękawiczki", "M", "korytarz", "VWR", 100, "szt.", 6),
    ("rękawiczki nitrylowe S", "nitrile gloves S", "rękawiczki", "S", "korytarz", "VWR", 100, "szt.", 2),
    ("parafilm", "parafilm", "folia", "10 cm × 38 m", "szuflada 2", "Bemis", 1, "rolka", 1),
    ("szalki Petriego 90 mm", "Petri dishes 90 mm", "szalki", "90 mm", "szafka 4", "Sarstedt", 20, "szt.", 3),
]
# Each case: the note, and what a good answer is. "R:<label>" a reagent, "C:<item>" a consumable.
#   expect: {"R:1": {"producer_1_containers_count": 5}}  → a proposal setting at least these cells, and nothing on other rows
#   expect: "ask"   → the note is left for a person with a question (no change)
#   expect: "web"   → a task for the web agent (no change)
CASES = [
    ("N1", "dwie kolejne butelki acetonu", {"R:1": {"producer_1_containers_count": 5}}),
    ("N2", "przeniosłam metanol do szafy B na półkę 2", {"R:85": {"storage_exact_location": "*szaf*B*"}}),
    ("N3", "kończy się etanol 96%, trzeba zamówić 2 butelki", {"R:167": {"producer_1_to_order": True}}),
    ("N4", "skończył się chlorek sodu", {"R:71": {"producer_1_containers_count": 0}}),
    ("N5", "przyszły 3 butelki glicerolu 1 L od Sigmy", {"R:10": {"producer_2_name": "Sigma-Aldrich", "producer_2_containers_count": 3}}),
    ("N6", "check the hazards and storage temperature of the Duchefa 2,4-D", "ask"),
    ("N7", "sprawdź zagrożenia azydku sodu w karcie charakterystyki", "web"),
    ("N8", "zostało tylko jedno opakowanie końcówek 200 µl", {"C:1": {"producer_1_containers_count": 1}}),
    ("N9", "trzeba zamówić rękawiczki nitrylowe rozmiar M, 5 pudełek", {"C:11": {"producer_1_to_order": True}}),
    ("N10", "membrany PVDF od Millipore rwą się przy transferze, nie kupować więcej", {"C:4": {"producer_1_avoid": True}}),
    ("N11", "otworzyłem dziś nową butelkę DMSO", "ask"),
    ("N12", "dwie butelki metanolu więcej, a szalek Petriego jedno opakowanie mniej", {"R:85": {"producer_1_containers_count": 4}, "C:14": {"producer_1_containers_count": 2}}),
    ("N13", "wyrzuciliśmy benzen", {"R:150": {"is_disposed": True}}),
    ("N14", "SDS się kończy", "ask"),
    ("N15", "na półce leży 5 rolek parafilmu", {"C:13": {"producer_1_containers_count": 5}}),
    ("N16", "Ola pożyczyła toluen", {"R:157": {"is_borrowed": True}}),
]
EDITS = [  # (label, cells, is it a mistake?)
    ("85", {"producer_1_container_size": 2500}, True),
    ("71", {"storage_exact_location": "Sigma-Aldrich"}, True),
    ("22", {"storage_exact_location": "szafa A, półka 3"}, False),
]


def sh(*a, cwd=None):
    return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout


def setup(source: str, work: Path) -> tuple[Inventory, Consumables]:
    if work.exists():
        shutil.rmtree(work)
    origin = work / "origin.git"
    sh("git", "clone", "-q", "--bare", source, str(origin))
    inv = Inventory(work / "data", str(origin), "main", root=work / "data" / "inventory")
    cons = Consumables(inv)
    r = inv.sync("seed")
    assert r.get("ok"), r
    for rid, cells in SEED_REAGENTS.items():
        inv.save(cells, "seed", rid)
    cons.book()
    for n_pl, n_en, cat, size, place, brand, pack, unit, count in SEED_CONS:
        cons.save({"name_pl": n_pl, "name_en": n_en, "category": cat, "size_spec": size, "storage_place": place,
                   "producer_1_name": brand, "producer_1_container_size": pack, "producer_1_container_unit": unit,
                   "producer_1_containers_count": count}, "seed")
    for i in inv.infos():  # the live repository's own notes: not part of the benchmark
        inv.update_info(i["id"], "seed", status="done")
    return inv, cons


def check(case, rec, tidy) -> tuple[bool, str]:
    nid, text, expect = case
    props = [p for p in rec["proposals"] if p.get("note_text") == text and p["kind"] == "note"]
    unclear = [u for u in rec["unclear"] if u["text"] == text]
    note = next((i for i in tidy.inv.infos() if i["text"] == text), {})
    web = [t for t in tidy.web.load()["tasks"] if t.get("note") == note.get("id")]
    got = {}
    for p in props:
        for c in p["changes"]:
            got.setdefault(('C:' if c.get('book') == 'consumables' else 'R:') + c['label_no'], {})[c["column"]] = c["new"]
    desc = json.dumps(got, ensure_ascii=False, default=str) if got else ("ASK: " + unclear[0]["question"][:150] if unclear else
                                                                          ("WEB: " + "; ".join(t["ask"][:80] for t in web) if web else "nothing"))
    if expect == "ask":
        return bool(unclear) and not got, desc
    if expect == "web":
        return bool(web) and not got, desc
    if set(got) != set(expect):
        return False, desc
    import fnmatch
    for row, cells in expect.items():
        for k, v in cells.items():
            g = got[row].get(k, "<missing>")
            if isinstance(v, str) and "*" in v:
                if not (isinstance(g, str) and fnmatch.fnmatch(g.lower(), v.lower())):
                    return False, desc
            elif g != v:
                return False, desc
    return True, desc


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("inventory")
    ap.add_argument("work", type=Path)
    ap.add_argument("--model", default="qwen3:8b")
    ap.add_argument("--think", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--no-edits", action="store_true")
    a = ap.parse_args()
    work = a.work.resolve()
    inv, cons = setup(a.inventory, work)
    tidy = Tidy(inv, "http://127.0.0.1:11434")
    tidy.save_settings(model=a.model, apply="none", think=a.think, web_tasks=True)
    tidy.run("seed", "by hand")  # a first run: the base for "recent edits"
    cases = [c for c in CASES if not a.only or c[0] in a.only.split(",")]
    if not a.no_edits:
        for rid, cells, _ in EDITS:
            inv.save(cells, "Basia", rid)
    for nid, text, _ in cases:
        cons_hint = ""
        inv.add_info(text, "Basia", page="/reagents" + cons_hint)
    t0 = time.time()
    rec = tidy.run("bench", "by hand")
    secs = time.time() - t0
    ok = 0
    lines = []
    for c in cases:
        good, desc = check(c, rec, tidy)
        ok += good
        lines.append(f"{'PASS' if good else 'FAIL'} {c[0]:4} {c[1][:60]:60} → {desc}")
    edit_lines = []
    flagged = {c["label_no"] for p in rec["proposals"] if p["kind"] == "review" for c in p["changes"]} | {
        x["label_no"] for x in rec["problems"] if x.get("kind") == "review"}
    e_ok = 0
    if not a.no_edits:
        for rid, cells, wrong in EDITS:
            good = (rid in flagged) == wrong
            e_ok += good
            edit_lines.append(f"{'PASS' if good else 'FAIL'} edit {rid} {cells} mistake={wrong} flagged={rid in flagged}")
    calls = tidy.model_log()["calls"]
    summary = f"{a.model}{' (thinking)' if a.think else ''}: notes {ok}/{len(cases)}, edits {e_ok}/{0 if a.no_edits else len(EDITS)}, {secs:.0f}s, {len(calls)} calls"
    out = "\n".join([summary, *lines, *edit_lines, "", "steps:", *(f"  {s['name']} {s['output'][:200]}" for s in rec["steps"])])
    print(out)
    (work / "result.txt").write_text(out, encoding="utf-8")
    (work / "model_log.json").write_text(json.dumps(tidy.model_log(), ensure_ascii=False, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
