"""Reagents' tidy-up (mister_plis/tidy.py): format and spelling checks, notes from the lab read by a (fake) local
model, what is applied by itself, applying and rejecting proposals, the schedule; and the notebook's automatic
sync and the nightly code update settings."""

import json
import time

import pytest
from openpyxl import load_workbook

from modules.inventory import tidy as tidy_mod
from mister_plis import updater
from mister_plis.errors import ToolError
from modules.inventory.tidy import Tidy
from test_reagents import XLSX, _git, inv  # noqa: F401  (the inventory fixture)


class FakeOllama:
    """Answers like Ollama's /api/chat with structured output: one queued answer per call."""

    def __init__(self, answers=None, up=True):
        self.url, self.answers, self.calls, self.up = "http://127.0.0.1:11434", list(answers or []), [], up

    enabled = True

    def models(self):
        if not self.up:
            raise ToolError("Ollama isn't answering at http://127.0.0.1:11434 (refused). Is it running?")
        return ["qwen3:32b"]

    def chat(self, model, messages, schema, timeout=900):
        self.calls.append(list(messages))
        out = self.answers.pop(0)
        self.last = {"content": json.dumps(out), "thinking": f"thought {len(self.calls)}"}
        return out


def _edit(inv, rid, **cells):
    """Write cells straight into the workbook, as Excel or a script would, and commit."""
    wb = load_workbook(inv.repo / XLSX)
    ws = wb["reagents"]
    head = [c.value for c in ws[1]]
    row = next(r for r in range(2, ws.max_row + 1) if str(ws.cell(r, 1).value) == str(rid))
    for k, v in cells.items():
        ws.cell(row, head.index(k) + 1).value = v
    wb.save(inv.repo / XLSX)
    inv._book = None
    inv.commit("edit in Excel", "t")


@pytest.fixture
def tidy(inv):  # noqa: F811
    t = Tidy(inv, "")
    t.ollama = FakeOllama()
    return t


def _by_kind(rec, kind):
    return [p for p in rec["proposals"] if p["kind"] == kind]


def test_format_checks_and_problems(inv, tidy):  # noqa: F811
    _edit(inv, 1, storage_exact_location="brak danych", producer_1_containers_count="3", ghs02_flammable="TRUE",
          storage_categories="A; G", disposed_date="5.11.2026", hazard_priority="wysoki", cas_no="  67-64-1  ")
    _edit(inv, 3, hazard_priority="ŚREDNI")  # not an allowed value: for a person
    tidy.save_settings(apply="none")
    rec = tidy.run("Ola")
    assert rec["ok"] and rec["model"] == ""
    (p,) = _by_kind(rec, "format")
    got = {c["column"]: (c["old"], c["new"]) for c in p["changes"]}
    assert got == {"storage_exact_location": ("brak danych", None), "producer_1_containers_count": ("3", 3),
                   "ghs02_flammable": ("TRUE", True), "storage_categories": ("A; G", "A;G"), "disposed_date": ("5.11.2026", "2026-11-05"),
                   "hazard_priority": ("wysoki", "WYSOKI"), "cas_no": ("  67-64-1  ", "67-64-1")}
    assert p["status"] == "waiting" and [x["column"] for x in rec["problems"]] == ["hazard_priority"]
    assert inv.get("1")["storage_exact_location"] == "brak danych"  # nothing applied: apply = none

    rec = tidy.decide(p["id"], "apply", "Ola")
    assert rec["proposals"][0]["status"] == "applied"
    r = inv.get("1")
    assert r["storage_exact_location"] is None and r["producer_1_containers_count"] == 3 and r["ghs02_flammable"] is True
    assert r["disposed_date"] == "2026-11-05" and r["hazard_priority"] == "WYSOKI"
    log = _git(inv.repo, "log", "-1", "--format=%an%n%B")
    assert log.startswith("Ola\nlabel_no 1 aceton: tidy-up of ") and "Action: tidy" in log and "Proposed-by: Tidy-up" in log
    assert "Reagent: 1" in log and _git(inv.repo, "status", "--porcelain") == ""
    assert tidy.run()["proposals"] == []  # tidy now


def test_checks_apply_by_themselves_and_producers_get_one_spelling(inv, tidy):  # noqa: F811
    _edit(inv, 2, producer_1_name="Sigma Aldrich", storage_exact_location="-")
    _edit(inv, 3, producer_2_name="sigma-aldrich")
    _edit(inv, 1, producer_2_name="Sigma Aldrich")
    rec = tidy.run()  # apply = checks (the default)
    (sp,) = _by_kind(rec, "spelling")
    assert sp["status"] == "applied" and {c["new"] for c in sp["changes"]} == {"Sigma Aldrich"}
    assert inv.get("3")["producer_2_name"] == "Sigma Aldrich" and inv.get("2")["storage_exact_location"] is None
    assert all(p["status"] == "applied" for p in rec["proposals"])
    assert "Tidy-up" in _git(inv.repo, "log", "--format=%an")


def test_a_note_becomes_a_correction(inv, tidy):  # noqa: F811
    note = inv.add_info("Zostały dwie butelki acetonu z Rotha, przeniesione do szafy B", "Ola", "1")
    tidy.save_settings(model="qwen3:32b")
    tidy.ollama.answers = [{"clear": True, "summary": "aceton: 2 butelki, szafa B", "changes": [
        {"label_no": "1", "column": "producer_1_containers_count", "value": "2", "why": "dwie butelki"},
        {"label_no": "1", "column": "storage_exact_location", "value": "szafa B", "why": "przeniesione"}]}]
    rec = tidy.run()
    (p,) = _by_kind(rec, "note")
    assert p["status"] == "waiting" and p["note"] == note["id"] and "aceton" in p["note_text"]  # checks only: waits
    prompt = tidy.ollama.calls[0][1]["content"]
    assert "Zostały dwie butelki" in prompt and "page of R1" in prompt and "R1: aceton / acetone" in prompt
    assert "producer_N_containers_count" in prompt and "storage_category_primary (one of [A;C;G])" in prompt
    assert "R2:" not in prompt  # only the items the note may be about

    again = tidy.run()  # still waiting: not asked again
    assert len(tidy.ollama.calls) == 1 and _by_kind(again, "note")[0]["note"] == note["id"]
    pid = _by_kind(again, "note")[0]["id"]
    tidy.decide(pid, "apply", "Michał")
    r = inv.get("1")
    assert r["producer_1_containers_count"] == 2 and r["storage_exact_location"] == "szafa B"
    i = inv.infos()[0]
    assert i["status"] == "done" and i["done_by"] == "Michał" and "szafa B" in i["agent_note"]
    log = _git(inv.repo, "log", "-1", "--format=%B")
    assert f"Info {note['id']}" in log and f"Info: {note['id']}" in log and "Reagent: 1" in log
    assert _git(inv.repo, "show", "--name-only", "--format=", "HEAD").split() == sorted(
        ["info/" + note["id"] + ".json", "wykaz_odczynnikow_kompletny.csv", XLSX])  # one commit: workbook, CSV and note
    with pytest.raises(ToolError, match="already dealt with"):
        tidy.decide(pid, "apply", "Michał")


def test_a_note_about_reagents_and_consumables_with_counts_to_add(inv, tidy):  # noqa: F811
    from modules.inventory.service import Consumables

    cons = Consumables(inv)
    cons.book()
    cons.save({"name_pl": "końcówki do pipet 200 µl", "producer_1_name": "Eppendorf", "producer_1_containers_count": 10}, "Ola")
    cons.save({"name_pl": "rękawiczki nitrylowe M", "producer_1_name": "VWR"}, "Ola")
    cons.save({"name_pl": "rękawiczki nitrylowe S", "producer_1_name": "VWR"}, "Ola")
    note = inv.add_info("dwie kolejne butelki acetonu, a końcówek 200 µl jedno opakowanie mniej", "Ola")
    tidy.save_settings(model="m", apply="all")
    tidy.ollama.answers = [{"summary": "aceton +2, końcówki −1", "changes": [
        {"item": "R1", "column": "producer_1_containers_count", "op": "add", "value": "+2"},
        {"item": "C1", "column": "producer_1_containers_count", "op": "add", "value": "-1"}], "web_tasks": [], "question": ""}]
    rec = tidy.run()
    prompt = tidy.ollama.calls[0][1]["content"]
    assert "R1: aceton" in prompt and "C1: końcówki do pipet 200 µl" in prompt and "C2:" not in prompt and "R3:" not in prompt
    (p,) = _by_kind(rec, "note")
    assert p["status"] == "applied" and {c.get("book", "reagents") for c in p["changes"]} == {"reagents", "consumables"}
    assert inv.get("1")["producer_1_containers_count"] == 4 and cons.get("1")["producer_1_containers_count"] == 9
    log = _git(inv.repo, "log", "-1", "--format=%B")
    assert "Reagent: 1" in log and "Consumable: 1" in log and f"Info: {note['id']}" in log
    # less than nothing, or fewer of a count nobody filled in: told, and asked
    inv.add_info("rękawiczek M jedno pudełko mniej", "Ola")
    minus = {"summary": "x", "changes": [{"item": "C2", "column": "producer_1_containers_count", "op": "add", "value": "-1"}],
             "web_tasks": [], "question": ""}
    tidy.ollama.answers = [minus, {"summary": "", "changes": [], "web_tasks": [], "question": "Ile pudełek było?"}]
    rec = tidy.run()
    assert "is empty (never counted)" in tidy.ollama.calls[-1][-1]["content"] and rec["unclear"][0]["question"] == "Ile pudełek było?"
    # one name, two items: the same change on both is a guess
    inv.add_info("rękawiczki nitrylowe się kończą", "Ola")
    both = {"summary": "x", "changes": [{"item": f"C{i}", "column": "producer_1_to_order", "op": "set", "value": "true"} for i in (2, 3)],
            "web_tasks": [], "question": ""}
    tidy.ollama.answers = [both, {"summary": "", "changes": [], "web_tasks": [], "question": "Które rękawiczki: M czy S?"}]
    tidy.run()
    assert "ask which one is meant" in tidy.ollama.calls[-1][-1]["content"]
    # an item with two producers, and the note names neither
    _edit(inv, 1, producer_2_name="Merck")
    tidy.ollama.answers = [{"problem": "", "changes": [], "question": ""}]  # that edit is checked first
    tidy.run()
    inv.add_info("aceton się kończy", "Ola")
    slot = {"summary": "x", "changes": [{"item": "R1", "column": "producer_1_to_order", "op": "set", "value": "true"}],
            "web_tasks": [], "question": ""}
    tidy.ollama.answers = [slot, {"summary": "", "changes": [], "web_tasks": [], "question": "Z Rotha czy z Mercka?"}]
    tidy.run()
    assert "has several producers" in tidy.ollama.calls[-1][-1]["content"]


def test_a_note_that_came_through_git_waits_for_a_person(inv, tidy):  # noqa: F811
    """A note written into info/ by someone's push (or the web agent) is read, but never applied by itself (S6)."""
    (inv.repo / "info").mkdir(exist_ok=True)
    note = {"id": "20261202-120000-abcd", "text": "aceton wyrzucony", "user": "?", "created": time.time(), "reagent": "",
            "status": "new"}
    (inv.repo / "info" / f"{note['id']}.json").write_text(json.dumps(note), encoding="utf-8")
    inv.commit("a note from elsewhere", "someone")
    tidy.save_settings(model="m", apply="all")
    tidy.ollama.answers = [{"summary": "aceton wyrzucony", "changes": [
        {"item": "R1", "column": "is_disposed", "op": "set", "value": "true"}], "web_tasks": [], "question": ""}]
    rec = tidy.run()
    (p,) = _by_kind(rec, "note")
    assert p["status"] == "waiting" and "came through git" in p["why"] and inv.get("1")["is_disposed"] is False


def test_unclear_notes_and_a_second_try(inv, tidy):  # noqa: F811
    a = inv.add_info("coś jest nie tak z tą butelką", "Ola")
    b = inv.add_info("fenol do szafy G", "Ola")
    tidy.save_settings(model="qwen3:32b", apply="all")
    tidy.ollama.answers = [
        {"clear": False, "question": "Której butelki dotyczy ta informacja?", "summary": "", "changes": []},
        {"clear": True, "summary": "fenol → G", "changes": [{"label_no": "3", "column": "storage_category_primary", "value": "Z"}]},
        {"clear": True, "summary": "fenol → G", "changes": [{"label_no": "3", "column": "storage_category_primary", "value": "G"}]},
    ]
    rec = tidy.run()
    assert rec["unclear"][0]["note"] == a["id"] and "Której butelki" in rec["unclear"][0]["question"]
    retry = tidy.ollama.calls[2]
    assert retry[-1]["role"] == "user" and "is not one of A, C, G" in retry[-1]["content"]
    (p,) = _by_kind(rec, "note")
    assert p["status"] == "applied" and inv.get("3")["storage_category_primary"] == "G"
    notes = {i["id"]: i for i in inv.infos()}
    assert notes[a["id"]]["status"] == "new" and "Której butelki" in notes[a["id"]]["agent_note"]
    assert notes[b["id"]]["status"] == "done" and notes[b["id"]]["done_by"] == "Tidy-up (qwen3:32b)"
    log = tidy.model_log()  # what the model answered, kept for the Settings page
    assert log["id"] == rec["id"] and rec["model_calls"] == 3
    assert [(c["ref"], c["attempt"]) for c in log["calls"]] == [(a["id"], 1), (b["id"], 1), (b["id"], 2)]
    assert "is not one of A, C, G" in log["calls"][2]["feedback"] and log["calls"][0]["feedback"] == ""
    assert log["calls"][2]["answer"]["changes"][0]["value"] == "G" and log["calls"][2]["thinking"] == "thought 3"
    assert tidy.run()["unclear"] == [] and len(tidy.ollama.calls) == 3  # a note with a question isn't asked again


def test_model_mistakes_never_reach_the_inventory(inv, tidy):  # noqa: F811
    inv.add_info("aceton wyrzucony", "Ola")
    tidy.save_settings(model="m", apply="all")
    bad = {"clear": True, "summary": "x", "changes": [{"label_no": "99", "column": "is_disposed", "value": "true"},
                                                      {"label_no": "1", "column": "label_no", "value": "7"}]}
    tidy.ollama.answers = [bad, bad]
    rec = tidy.run()
    assert _by_kind(rec, "note") == [] and "there is no item R99" in rec["unclear"][0]["question"]
    assert inv.get("1")["is_disposed"] is False


def test_a_proposal_is_refused_when_the_cell_changed_meanwhile(inv, tidy):  # noqa: F811
    _edit(inv, 2, storage_exact_location="?")
    tidy.save_settings(apply="none")
    p = _by_kind(tidy.run(), "format")[0]
    inv.save({"storage_exact_location": "szafa G"}, "Ola", "2")
    rec = tidy.decide(p["id"], "apply", "Michał")
    assert rec["proposals"][0]["status"] == "failed" and "since this was proposed" in rec["proposals"][0]["error"]
    assert inv.get("2")["storage_exact_location"] == "szafa G" and _git(inv.repo, "status", "--porcelain") == ""


def test_rejecting_a_note_proposal_leaves_it_for_a_person(inv, tidy):  # noqa: F811
    n = inv.add_info("agar się kończy", "Ola", "2")
    tidy.save_settings(model="m")
    tidy.ollama.answers = [{"clear": True, "summary": "agar do zamówienia",
                            "changes": [{"label_no": "2", "column": "producer_1_to_order", "value": "true"}]}]
    p = _by_kind(tidy.run(), "note")[0]
    tidy.decide(p["id"], "reject", "Michał")
    i = inv.infos()[0]
    assert i["id"] == n["id"] and i["status"] == "new" and "rejected by Michał" in i["agent_note"]
    assert inv.get("2")["producer_1_to_order"] is False


def test_no_model_running(inv, tidy):  # noqa: F811
    inv.add_info("x", "Ola")
    tidy.save_settings(model="m")
    tidy.ollama.up = False
    rec = tidy.run()
    assert rec["ok"] and any("the model isn't available" in s["name"] and not s["ok"] for s in rec["steps"])
    assert tidy.status()["ollama"]["ok"] is False and "isn't answering" in tidy.status()["ollama"]["error"]


def test_schedule(tidy, monkeypatch):
    def at(day, hm):
        return time.mktime(time.strptime(f"{day} {hm}", "%Y-%m-%d %H:%M"))

    monkeypatch.setattr(tidy_mod, "_now", lambda: at("2026-11-06", "01:00"))  # a Friday
    assert not tidy.due()
    tidy.save_settings(schedule="weekdays", at="02:30")
    assert not tidy.due(at("2026-11-06", "02:00")) and tidy.due(at("2026-11-06", "02:31"))
    assert not tidy.due(at("2026-11-07", "03:00"))  # Saturday
    assert tidy.next_run() == at("2026-11-06", "02:30")
    tidy.save_settings(last_scheduled="2026-11-06")
    assert not tidy.due(at("2026-11-06", "05:00")) and tidy.next_run() == at("2026-11-09", "02:30")
    monkeypatch.setattr(tidy_mod, "_now", lambda: at("2026-11-10", "09:00"))
    tidy.save_settings(schedule="daily")  # chosen after today's time: the first run is tomorrow
    assert not tidy.due() and tidy.next_run() == at("2026-11-11", "02:30")
    with pytest.raises(ToolError):
        tidy.save_settings(at="25:00")
    with pytest.raises(ToolError):
        tidy.save_settings(apply="sometimes")


def test_tidy_api(client):
    st = client.get("/api/reagents/tidy").json()
    assert st["settings"]["apply"] == "checks" and "ollama" in st and st["running"] is None
    r = client.post("/api/reagents/tidy/settings", json={"schedule": "nightly"})
    assert r.status_code == 422
    r = client.post("/api/reagents/tidy/p1", json={"action": "apply"})
    assert r.status_code == 422
    assert 'id="rg-tidy"' in client.get("/settings").text


def test_notes_and_code_update_by_themselves(client, monkeypatch, tmp_path):
    assert client.post("/api/notes/settings", json={"auto_minutes": 7}).status_code == 422
    from mister_plis.app import modules
    notebook = modules.get("notebook")
    assert client.post("/api/notes/settings", json={"auto_minutes": 15}).json() == {"auto_minutes": 15} and notebook.auto_minutes() == 15
    notebook.set_auto(0)

    monkeypatch.setattr(updater, "_auto_file", lambda: tmp_path / "auto_update.json")
    assert client.post("/api/system/auto-update", json={"mode": "always"}).status_code == 422
    assert client.post("/api/system/auto-update", json={"mode": "night"}).json()["auto"]["mode"] == "night"
    three = time.mktime(time.strptime("2026-11-06 03:10", "%Y-%m-%d %H:%M"))
    assert updater.auto_due(three) and not updater.auto_due(three + 3 * 3600)
    monkeypatch.setattr(updater, "check", lambda: {"is_repo": True, "fetch_ok": True, "behind": 2, "dirty": ["x.py"]})
    assert updater.auto_update(busy=True) == {"restart": False, "waiting": True}
    r = updater.auto_update(busy=False)
    assert r["restart"] is False and not r["ok"] and "changed on this machine" in r["result"]
    assert json.loads((tmp_path / "auto_update.json").read_text(encoding="utf-8"))["last_day"] == time.strftime("%Y-%m-%d")
    monkeypatch.setattr(updater, "check", lambda: {"is_repo": True, "fetch_ok": True, "behind": 1, "dirty": []})
    monkeypatch.setattr(updater, "sync", lambda: {"ok": True, "steps": [], "restart": True, "new": {"short": "abc1234", "subject": "New"}})
    assert updater.auto_update(busy=False) == {"restart": True, "ok": True, "result": "Updated to abc1234 New"}


# ---- agent A's new jobs, PubChem and the web agent (B): docs/TIDY_AGENTS.md -----------------------------

def _add_columns(inv, cols):
    """Add columns (key, type, label) to the workbook and its `columns` sheet, as a lab's workbook has them."""
    wb = load_workbook(inv.repo / XLSX)
    ws, cs = wb["reagents"], wb["columns"]
    for key, typ, label in cols:
        ws.cell(1, ws.max_column + 1).value = key
        cs.append([key, typ, "", label, label, "identification", ""])
    for t in list(ws.tables):
        del ws.tables[t]
    wb.save(inv.repo / XLSX)
    inv._book = None
    inv.commit("columns", "t")


def test_consistency_checks(inv, tidy):  # noqa: F811
    from modules.inventory import checks

    assert checks.cas_ok("67-64-1") and checks.cas_ok("67-64-2") is False and checks.cas_ok("aceton") is None
    assert checks.molar_mass("CuSO4·5H2O") == 249.677 and checks.molar_mass("Ca(NO3)2") == 164.086 and checks.molar_mass("Xx2") is None
    assert checks._expected({225, 319, 336}, set()) == {"02", "07"} and checks._expected({334, 317}, set()) == {"08"}
    assert checks._expected({301, 302, 315}, set()) == {"06"}  # no GHS07 next to GHS06 (CLP Art. 26)
    _edit(inv, 3, cas_no="108-95-3")  # phenol is 108-95-2
    _edit(inv, 2, cas_no="67-64-1", name_en="Acetone ")  # the same CAS number and name as label_no 1: one finding each
    rec = tidy.run()
    got = [(x["label_no"], x["kind"]) for x in rec["problems"]]
    assert sorted(got) == [("1", "duplicate"), ("2", "duplicate"), ("3", "cas")]
    assert any(x["problem"] == "maybe the same reagent as label_no 2" for x in rec["problems"] if x["label_no"] == "1")
    assert inv.get("3")["cas_no"] == "108-95-3"  # listed, never changed


def test_a_new_producer_goes_into_a_free_slot(inv, tidy):  # noqa: F811
    inv.add_info("Acetonu jest siedem butelek 2,5 L z Mercka i trzy litrowe z Rotha", "Ola")
    tidy.save_settings(model="qwen3:32b", apply="all")
    slot1 = [{"label_no": "1", "column": "producer_1_name", "value": "Merck"}]  # would overwrite Carl Roth
    good = [{"label_no": "1", "column": "producer_1_containers_count", "value": "3"},
            {"label_no": "1", "column": "producer_1_container_size", "value": "1"},
            {"label_no": "1", "column": "producer_2_name", "value": "Merck"}, {"label_no": "1", "column": "producer_2_container_size", "value": "2.5"},
            {"label_no": "1", "column": "producer_2_container_unit", "value": "L"}, {"label_no": "1", "column": "producer_2_containers_count", "value": "7"}]
    tidy.ollama.answers = [{"clear": True, "summary": "x", "changes": slot1}, {"clear": True, "summary": "aceton: Merck i Roth", "changes": good}]
    rec = tidy.run()
    assert "next free slot: 2" in tidy.ollama.calls[0][1]["content"] and "holds “Carl Roth”" in tidy.ollama.calls[1][-1]["content"]
    assert _by_kind(rec, "note")[0]["status"] == "applied"
    r = inv.get("1")
    assert (r["producer_1_name"], r["producer_1_containers_count"], r["producer_2_name"], r["producer_2_container_size"], r["producer_2_containers_count"]) \
        == ("Carl Roth", 3, "Merck", 2.5, 7)
    # "POCH" is the POCH (Avantor) already in slot 1, not a new producer
    inv.add_info("dwie butelki fenolu z POCH", "Ola")
    poch = {"clear": True, "summary": "x", "changes": [{"label_no": "3", "column": "producer_2_name", "value": "POCH"},
                                                       {"label_no": "3", "column": "producer_2_containers_count", "value": "2"}]}
    tidy.ollama.answers = [poch, poch]
    rec = tidy.run()
    assert "“POCH” is the producer already in slot 1 (“POCH (Avantor)”)" in rec["unclear"][0]["question"]
    assert tidy_mod.Tidy._same_producer("Roth", "Carl Roth") and not tidy_mod.Tidy._same_producer("Merck", "Carl Roth")
    # an empty slot needs its producer's name
    inv.add_info("dwie butelki fenolu", "Ola")
    nameless = {"clear": True, "summary": "x", "changes": [{"label_no": "3", "column": "producer_2_containers_count", "value": "2"}]}
    tidy.ollama.answers = [nameless, nameless]
    rec = tidy.run()
    assert "producer slot 2 is empty" in rec["unclear"][0]["question"] and inv.get("3")["producer_2_containers_count"] is None


def test_recent_edits_are_checked_for_obvious_mistakes(inv, tidy):  # noqa: F811
    tidy.save_settings(model="m")
    tidy.run()  # remembers where the inventory was
    inv.save({"storage_exact_location": "Sigma-Aldrich"}, "Ola", "3")  # a producer typed into the location: no model needed
    inv.save({"producer_1_containers_count": "4"}, "Ola", "2")
    inv.save({"storage_exact_location": "Roth"}, "Ola", "1")
    tidy.ollama.answers = [  # in the inventory's order: label_no 1, then 2 (3 is caught without the model)
        {"problem": "producent wpisany w lokalizację", "changes": [{"item": "R1", "column": "storage_exact_location", "op": "set", "value": ""}],
         "question": ""},
        {"problem": "", "changes": [], "question": ""}]
    rec = tidy.run()
    (p,) = _by_kind(rec, "review")
    assert p["status"] == "waiting" and p["changes"][0]["old"] == "Roth"  # checks only: waits
    (q,) = [x for x in rec["problems"] if x.get("kind") == "review"]
    assert q["label_no"] == "3" and "producer's name" in q["problem"]
    prompt = tidy.ollama.calls[0][1]["content"]
    assert "EDIT of R1" in prompt and 'storage_exact_location: null → "Roth"' in prompt and "Brands as the lab spells them" in prompt
    assert len(tidy.ollama.calls) == 2
    again = tidy.run()  # nothing new changed; the waiting proposal is kept
    assert len(tidy.ollama.calls) == 2 and _by_kind(again, "review")[0]["status"] == "waiting"


class FakePubChem:
    """Answers like PubChem's PUG REST."""

    def __init__(self):
        self.asked = []

    def __call__(self, req, timeout=20):
        import io
        import urllib.error

        url = req.full_url
        self.asked.append(url)
        if "/compound/name/108-95-2/" in url:
            body = {"IdentifierList": {"CID": [996]}}
        elif "/compound/cid/996/property/" in url:
            body = {"PropertyTable": {"Properties": [{"CID": 996, "MolecularFormula": "C6H6O", "MolecularWeight": "94.11",
                                                      "IUPACName": "phenol", "Title": "Phenol"}]}}
        else:
            raise urllib.error.HTTPError(url, 404, "not found", {}, io.BytesIO(b"{}"))
        resp = io.BytesIO(json.dumps(body).encode())
        resp.__enter__, resp.__exit__ = lambda: resp, lambda *a: None
        return resp


def test_pubchem_fills_empty_identity_cells(inv, tidy, monkeypatch):  # noqa: F811
    from modules.inventory import pubchem

    monkeypatch.setattr(pubchem, "GAP", 0)
    _add_columns(inv, [("pubchem_cid", "integer", "PubChem CID"), ("name_pubchem", "text", "PubChem name"),
                       ("formula", "text", "Formula"), ("molar_mass_g_mol", "number", "Molar mass")])
    _edit(inv, 3, cas_no="108-95-2")
    _edit(inv, 1, formula="C3H6O2")  # acetone: no CID, and its CAS number unknown to the fake PubChem
    tidy.pubchem_opener = FakePubChem()
    tidy.save_settings(pubchem=True)
    rec = tidy.run()
    (p,) = _by_kind(rec, "pubchem")
    assert p["status"] == "waiting" and {c["column"]: c["new"] for c in p["changes"]} == \
        {"pubchem_cid": 996, "name_pubchem": "Phenol", "formula": "C6H6O", "molar_mass_g_mol": 94.11}
    assert any("1 unknown to PubChem" in s["name"] for s in rec["steps"])
    n = len(tidy.pubchem_opener.asked)
    tidy.run()
    assert len(tidy.pubchem_opener.asked) == n  # cached
    tidy.decide(_by_kind(tidy.last(), "pubchem")[0]["id"], "apply", "Ola")
    assert inv.get("3")["pubchem_cid"] == 996 and inv.get("3")["formula"] == "C6H6O"


def test_the_web_agent_round_trip(inv, tidy):  # noqa: F811
    tidy.save_settings(web_tasks=True, apply="all", prompt_b="Szukaj tylko na stronach producentów.")
    rec = tidy.run()
    name = rec["web"]["file"]
    assert name.startswith("agent-tasks/") and name.endswith(".md")
    text = (inv.repo / name).read_text(encoding="utf-8")
    assert text.startswith("# Tasks for the web agent") and "Szukaj tylko na stronach producentów." in text
    assert "label_no 2 · agar" in text and "label_no 3 · fenol" in text and "label_no 1 ·" not in text  # acetone has its pictograms
    assert "ghs07_harmful_irritant (true/false)" in text and "agent-results/" in text and "catalogue no. A 5054" in text
    assert text.count("section 2 of the manufacturer's safety data sheet") == 1  # each kind explained once
    assert json.loads(text.rsplit("```json", 1)[1].split("```")[0])["format"] == "mister-plis-agent-tasks"
    tasks = {t["label_no"]: t for t in tidy.web.load()["tasks"]}
    assert _git(inv.repo, "status", "--porcelain") == "" and "Action: agent-tasks" in _git(inv.repo, "log", "-1", "--format=%B")
    # B answers: one good answer, one column it may not fill, one value without a source, one task that doesn't exist
    t3, t2 = tasks["3"]["id"], tasks["2"]["id"]
    (inv.repo / "agent-results").mkdir()
    (inv.repo / "agent-results" / "2026-12-01-0815.json").write_text(json.dumps({
        "format": "mister-plis-agent-results", "version": 1, "results": [
            {"task": t3, "label_no": "3", "status": "done", "note": "SDS POCH: toxic, harmful", "changes": [
                {"column": "ghs07_harmful_irritant", "value": "true", "source": "https://example.com/sds/phenol.pdf", "quote": "GHS07"},
                {"column": "storage_exact_location", "value": "szafa Z", "source": "https://example.com/x"},
                {"column": "hazard_priority", "value": "WYSOKI", "source": ""}]},
            {"task": t2, "label_no": "2", "status": "not_found", "note": "no SDS online"},
            {"task": "T19990101-01", "label_no": "1", "status": "done", "changes": []}]}), encoding="utf-8")
    inv.commit("Agent results for 2026-12-01", "B")
    rec = tidy.run()
    (p,) = _by_kind(rec, "web")
    assert p["status"] == "waiting" and p["task"] == t3  # never applied by itself, even with apply = all
    assert [(c["column"], c["new"]) for c in p["changes"]] == [("ghs07_harmful_irritant", True)]
    errors = "\n".join(rec["web"]["errors"])
    assert "doesn't allow the column 'storage_exact_location'" in errors and "hazard_priority: no source address" in errors
    assert "no open task 'T19990101-01'" in errors
    assert {x["task"]: x["status"] for x in rec["web"]["settled"]} == {t3: "answered", t2: "not_found"}
    assert not (inv.repo / "agent-results" / "2026-12-01-0815.json").exists() and _git(inv.repo, "status", "--porcelain") == ""
    left = (inv.repo / rec["web"]["file"]).read_text(encoding="utf-8")  # agar still has no CAS number: asked about that
    assert t3 not in left and t2 not in left and "label_no 2 · agar" in left and len(list((inv.repo / "agent-tasks").glob("*.md"))) == 1
    tidy.decide(p["id"], "apply", "Michał")
    assert inv.get("3")["ghs07_harmful_irritant"] is True
    log = _git(inv.repo, "log", "-1", "--format=%an%n%B")
    assert log.startswith("Michał") and f"Agent-task: {t3}" in log and "Source: https://example.com/sds/phenol.pdf" in log
    assert {t["id"]: t["status"] for t in tidy.web.load()["tasks"]}[t3] == "applied"
    assert tidy.run()["web"]["read"] == []  # a file is read once


def test_a_note_can_ask_the_web_agent(inv, tidy):  # noqa: F811
    n = inv.add_info("sprawdźcie zagrożenia agaru z Duchefy", "Ola", "2")
    tidy.save_settings(model="m", web_tasks=True)
    tidy.ollama.answers = [{"clear": True, "summary": "", "changes": [], "web_tasks": [  # a reagent not in the list: told, asked again
        {"label_no": "99", "ask": "GHS hazards of Duchefa agar", "columns": ["ghs07_harmful_irritant"]}]},
        {"clear": True, "summary": "", "changes": [], "web_tasks": [
        {"label_no": "2", "ask": "GHS hazards of Duchefa agar from its SDS", "columns": ["ghs07_harmful_irritant", "no_such_column", "label_no"]}]}]
    tidy.run()
    assert "name a listed reagent" in tidy.ollama.calls[1][-1]["content"]
    t = next(t for t in tidy.web.load()["tasks"] if t.get("note"))
    assert t["note"] == n["id"] and t["columns"] == ["ghs07_harmful_irritant"] and t["kind"] == "note"
    text = next((inv.repo / "agent-tasks").glob("*.md")).read_text(encoding="utf-8")
    assert "GHS hazards of Duchefa agar" in text and "sprawdźcie zagrożenia agaru" in text
    assert "Asked the web agent" in inv.infos()[0]["agent_note"]


def test_the_instructions_can_be_changed(inv, tidy):  # noqa: F811
    inv.add_info("x", "Ola")
    tidy.save_settings("Michał", model="m", prompt_a="Odpowiadaj krótko.")
    st = tidy.settings()
    assert st["prompt_a"] == "Odpowiadaj krótko." and st["prompts_by"] == "Michał"
    tidy.ollama.answers = [{"clear": False, "question": "?", "summary": "", "changes": []}]
    tidy.run()
    assert tidy.ollama.calls[0][0]["content"].startswith("Odpowiadaj krótko.")
    tidy.save_settings(prompt_a=tidy_mod.RULES)  # the built-in text itself: back to the default
    assert tidy.settings()["prompt_a"] == "" and tidy.prompt("a") == tidy_mod.RULES
    with pytest.raises(ToolError, match="too long"):
        tidy.save_settings(prompt_b="x" * 30000)
    with pytest.raises(ToolError):
        tidy.save_settings(pubchem="yes")


def test_lighter_on_the_computer(inv, tidy, monkeypatch):  # noqa: F811
    from modules.inventory.tidy import Ollama

    o = Ollama("http://127.0.0.1:11434")
    small = [{"role": "user", "content": "x" * 3000}]
    assert o.context(small) == 8192 and o.context([{"role": "user", "content": "x" * 60000}]) == 24576
    assert o.context([{"role": "user", "content": "x" * 10**6}]) == tidy_mod.NUM_CTX
    o.think = True
    assert o.context([{"role": "user", "content": "x" * 30000}]) == 20480  # room for the thinking
    # a scheduled run stops asking the model at the end time; one started by hand has none
    def at(hm):
        return time.mktime(time.strptime(f"2026-11-06 {hm}", "%Y-%m-%d %H:%M"))

    monkeypatch.setattr(tidy_mod, "_now", lambda: at("02:30"))
    tidy.save_settings(until="06:30", think=True)
    assert tidy._deadline(tidy.settings(), "schedule") == at("06:30") and tidy._deadline(tidy.settings(), "by hand") is None
    for _ in range(3):
        inv.add_info("x", "Ola")
    tidy.save_settings(model="m")
    tidy.ollama.answers = [{"clear": False, "question": "?", "summary": "", "changes": []}] * 3
    unloaded = []
    tidy.ollama.unload = unloaded.append
    tidy.ollama.think = False
    monkeypatch.setattr(tidy_mod, "_now", lambda: at("06:31"))
    tidy.deadline = None
    monkeypatch.setattr(Tidy, "_deadline", staticmethod(lambda st, trigger: at("06:30")))
    rec = tidy.run("", "schedule")
    assert tidy.ollama.calls == [] and any("end time has come" in s["name"] for s in rec["steps"])
    assert unloaded == ["m"] and tidy.ollama.think is True  # the model's memory freed when the run ends
    with pytest.raises(ToolError):
        tidy.save_settings(until="7")


def test_a_model_cant_pick_an_unnamed_reagent_or_make_values_up(inv, tidy):  # noqa: F811
    inv.add_info("Dostaliśmy nowy 2,4-D z Duchefy, 25 g", "Ola")
    tidy.save_settings(model="m", apply="all")
    guess = {"clear": True, "summary": "x", "changes": [
        {"label_no": "3", "column": "producer_2_name", "value": "Duchefa"},
        {"label_no": "3", "column": "producer_2_catalog_no", "value": "A 5054"}]}  # agar's number: in the inventory, still made up
    tidy.ollama.answers = [guess, guess]
    rec = tidy.run()
    q = rec["unclear"][0]["question"]
    assert "R3 (fenol) isn't named in the note" in q and "“A 5054” is neither in the note nor in the inventory" in q
    assert inv.get("3")["producer_2_name"] is None
    # named by an inflected word, a value from the note's own words: fine
    inv.add_info("fenol przeniesiony do szafy G, półka 2", "Ola")
    tidy.ollama.answers = [{"clear": True, "summary": "fenol → szafa G", "changes": [
        {"label_no": "3", "column": "storage_exact_location", "value": "szafa G, półka 2"}]}]
    rec = tidy.run()
    assert _by_kind(rec, "note")[0]["status"] == "applied" and inv.get("3")["storage_exact_location"] == "szafa G, półka 2"
