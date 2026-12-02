"""Reagents: a scheduled tidy-up of the inventory, with a model running on this machine (Ollama).

It runs inside the server, so every correction goes the same way as a person's edit: checked against the
workbook's `columns` sheet, saved under the inventory's lock, committed, and sent to GitHub with the usual
cell-by-cell sync. Nothing outside the server writes to the inventory's folder, so nothing can clash with the lab.

One run (on the schedule, or **Run now** on Settings → Reagents & consumables):

1. Sync with GitHub (so the run starts from everyone's newest edits; a failed sync stops the run).
2. **Format checks** (no model): filler such as "brak danych" emptied, TRUE/FALSE and numbers stored as text made
   real, dates as yyyy-mm-dd, lists as ``B;C``, spaces, an allowed value written in another case. Values that
   can't be fixed this way are listed for a person.
3. **Spelling of producers** (no model): one manufacturer written several ways ("Sigma Aldrich", "Sigma-Aldrich")
   becomes the spelling used most.
4. **Consistency checks** (no model, checks.py): a wrong CAS check digit, the same reagent twice, a molar mass that
   doesn't fit the formula, an H statement without its pictogram. Listed for a person.
5. **PubChem** (no model, pubchem.py, if turned on): empty identity cells filled from PubChem.
6. **Recent edits** (the model): each reagent changed since the last run is shown with what changed; the model
   proposes a fix only for an obvious mistake.
7. **Info from the lab** (the model): each note still ``new`` is read with the inventory, and the model says
   which cells to change (a new producer goes into an empty producer slot). Every change is checked like an edit
   (the reagent exists, the column exists, the value fits its type); a model that proposes something that doesn't
   fit is told why and asked once more. A note the model finds unclear gets its question in ``agent_note`` and
   stays ``new`` for a person (AGENTS.md: don't guess). A note that needs facts from the web becomes a task for B.
8. **The web agent (B)** (webtasks.py, if turned on): its answers (``agent-results/``, read after the sync) become
   proposals that always wait for a person; the open tasks are written to ``agent-tasks/<date>.md``.

What is applied by itself is a lab-wide choice (``apply``): nothing (everything waits on the page for someone to
apply or reject it), the checks only (the default: format and spelling; the rest waits), or everything but B's
answers. An applied proposal is one commit; a person who applies a waiting one is its author. The instructions of
both agents can be changed on the Settings page (``prompt_a``, ``prompt_b``; "" = the built-in ones below). See
docs/TIDY_AGENTS.md.

Kept in ``<data>/modules/inventory/tidy/``: ``settings.json``, ``last_run.json`` (the newest run with its proposals),
``model_log.json`` (what the model answered in that run, and its reasoning), ``runs.json`` (a short summary of the
last 60 runs), ``web_tasks.json`` (B's tasks) and ``pubchem.json`` (a cache).
"""

from __future__ import annotations

import datetime as dt
import json
import re
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

from mister_plis.errors import ToolError
from mister_plis.text import fold

from . import checks, reader, webtasks
from .pubchem import COLUMNS as PUBCHEM_COLUMNS
from .pubchem import PubChem, same_formula
from .service import N_SLOTS, Book, Inventory, _line, _nfc, _read_json, _write_json, convert, key_str, version

SCHEDULES = ("off", "daily", "weekdays")
APPLY = ("none", "checks", "all")
DEFAULTS = {"model": "", "schedule": "off", "at": "02:30", "until": "", "apply": "checks", "pubchem": False, "web_tasks": False,
            "think": False, "prompt_a": "", "prompt_b": ""}
MAX_NOTES = 25  # notes read by the model in one run
MAX_REVIEW = 15  # reagents edited since the last run, checked by the model in one run
MAX_PROMPT = 20000
CARRIED = {"note", "review", "web"}  # waiting proposals a new run keeps (the others are found again by every run)
AUTO = {"none": set(), "checks": {"format", "spelling"}, "all": {"format", "spelling", "pubchem", "review", "note"}}
MAX_PROBLEMS = 300
KEEP_RUNS = 60
MAX_THINKING = 20000  # characters of a model's reasoning kept in the run's model log
NUM_CTX = 32768  # the most context asked for; each call asks only for what its prompt needs (Ollama.context)
MIN_CTX = 8192
KEEP_ALIVE = "10m"  # the model stays loaded between the calls of one run; unloaded when the run ends
FILLER = {"brak danych", "brak", "b.d.", "b/d", "bd.", "-", "--", "---", "—", "–", "?", "??", "???", "n/a", "none", "null",
          "nan", "unknown", "nieznany", "nieznane", "nieznana", "tbd", "todo"}
TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _now() -> float:
    return time.time()


def _today(t: float | None = None) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(_now() if t is None else t))


# ---- the model --------------------------------------------------------------------------------------------

class Ollama:
    """The few calls of Ollama's HTTP API that are needed (no extra packages). Never through a proxy: the model
    runs on this machine (or one on the lab's network)."""

    def __init__(self, url: str):
        self.url = (url or "").strip().rstrip("/")
        self._open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
        self.think = False  # a reasoning model (qwen3, …) thinks only when asked: much shorter, lighter runs

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    def _call(self, path: str, body: dict | None = None, timeout: float = 5) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, headers={"Content-Type": "application/json"})
        try:
            with self._open(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:500]
            try:
                detail = json.loads(detail).get("error", detail)
            except (ValueError, AttributeError):
                pass
            raise ToolError(f"Ollama answered with an error: {detail}") from None
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            raise ToolError(f"Ollama isn't answering at {self.url} ({getattr(e, 'reason', e)}). Is it running?") from None
        except ValueError:
            raise ToolError("Ollama's answer wasn't JSON.") from None

    def models(self) -> list[str]:
        if not self.enabled:
            return []
        return sorted(m.get("name") or m.get("model") for m in self._call("/api/tags").get("models", []) if m.get("name") or m.get("model"))

    def context(self, messages: list[dict]) -> int:
        """The context a call needs: its prompt (about 3 characters a token) and room for the answer, in steps of 4096.
        Memory grows with the context, so a small inventory doesn't make the model take what a big one would."""
        prompt = sum(len(m.get("content") or "") for m in messages) // 3
        need = prompt + (8192 if self.think else 2048)
        return max(MIN_CTX, min(NUM_CTX, -(-need // 4096) * 4096))

    def unload(self, model: str) -> None:
        """Free the model's memory now (Ollama would otherwise keep it loaded for a while after the run)."""
        if self.enabled and model:
            try:
                self._call("/api/generate", {"model": model, "keep_alive": 0}, timeout=30)
            except ToolError:
                pass

    def chat(self, model: str, messages: list[dict], schema: dict, timeout: float = 900) -> dict:
        """One answer, as JSON following ``schema`` (Ollama's structured outputs). The answer as the model wrote it,
        and its reasoning when it thought, stay in ``self.last`` for the run's model log."""
        self.last = {}
        body = {"model": model, "messages": messages, "format": schema, "stream": False, "keep_alive": KEEP_ALIVE, "think": self.think,
                "options": {"temperature": 0, "num_ctx": self.context(messages)}}
        try:
            r = self._call("/api/chat", body, timeout=timeout)
        except ToolError as e:
            if "think" not in str(e).lower():
                raise
            body.pop("think")  # a model that can't think at all refuses even "think": false
            r = self._call("/api/chat", body, timeout=timeout)
        content = (r.get("message") or {}).get("content") or ""
        self.last = {"content": content, "thinking": (r.get("message") or {}).get("thinking") or ""}
        try:
            out = json.loads(content)
        except ValueError:
            raise ToolError(f"The model's answer wasn't JSON: {content[:300]}") from None
        if not isinstance(out, dict):
            raise ToolError("The model's answer wasn't a JSON object.")
        return out


NOTE_SCHEMA, REVIEW_SCHEMA, RULES = reader.NOTE_SCHEMA, reader.REVIEW_SCHEMA, reader.RULES
# "two more bottles" of an item whose count was never filled in: True = the count becomes 2 ("at least these"),
# False = the model must ask how many there are
ADD_TO_EMPTY = True


def _v(x) -> str:
    return reader._v(x)


# ---- the tidy-up -----------------------------------------------------------------------------------------

class Tidy:
    def __init__(self, inv: Inventory, ollama_url: str):
        self.inv = inv
        self.root: Path = inv.root / "tidy"
        self.ollama = Ollama(ollama_url)
        self.web = webtasks.WebTasks(self.root)
        self.pubchem_opener = None  # tests: a fake urlopen
        self._run_lock = threading.Lock()
        self.progress: dict | None = None  # while a run is going: {"started", "step", "by"}

    # ---- settings ------------------------------------------------------------------------------------
    def settings(self) -> dict:
        d = _read_json(self.root / "settings.json")
        d = d if isinstance(d, dict) else {}
        out = {k: d.get(k, v) for k, v in DEFAULTS.items()}
        if out["schedule"] not in SCHEDULES:
            out["schedule"] = "off"
        if out["apply"] not in APPLY:
            out["apply"] = "checks"
        if not TIME.match(str(out["at"])):
            out["at"] = DEFAULTS["at"]
        for k in ("pubchem", "web_tasks", "think"):
            out[k] = out[k] is True
        if out["until"] and not TIME.match(str(out["until"])):
            out["until"] = ""
        for k in ("prompt_a", "prompt_b"):
            out[k] = out[k] if isinstance(out[k], str) else ""
        out["last_scheduled"] = d.get("last_scheduled", "")
        out["prompts_by"], out["prompts_at"] = d.get("prompts_by", ""), d.get("prompts_at")
        return out

    def prompt(self, which: str) -> str:
        """The instructions in use: the lab's own (Settings page), else the built-in ones."""
        own = self.settings()[f"prompt_{which}"].strip()
        return own or (RULES if which == "a" else webtasks.DEFAULT_B)

    def save_settings(self, _by: str = "", **changes) -> dict:
        d = _read_json(self.root / "settings.json")
        d = d if isinstance(d, dict) else {}
        if "model" in changes:
            d["model"] = _line(changes["model"], 200)
        if "schedule" in changes:
            if changes["schedule"] not in SCHEDULES:
                raise ToolError("Run it every day, on weekdays, or only by hand.")
            d["schedule"] = changes["schedule"]
        if "at" in changes:
            if not TIME.match(str(changes["at"] or "")):
                raise ToolError("Write the time as hh:mm, e.g. 02:30.")
            d["at"] = changes["at"]
        if "apply" in changes:
            if changes["apply"] not in APPLY:
                raise ToolError("Unknown choice of what the tidy-up may change by itself.")
            d["apply"] = changes["apply"]
        if "until" in changes:
            if changes["until"] and not TIME.match(str(changes["until"])):
                raise ToolError("Write the time as hh:mm, e.g. 06:30 — or leave it empty.")
            d["until"] = changes["until"] or ""
        for k in ("pubchem", "web_tasks", "think"):
            if k in changes:
                if not isinstance(changes[k], bool):
                    raise ToolError("Turn it on or off.")
                d[k] = changes[k]
        for k in ("prompt_a", "prompt_b"):
            if k in changes:
                text = _nfc(changes[k] or "").replace("\r\n", "\n").strip()
                if len(text) > MAX_PROMPT:
                    raise ToolError(f"The instructions are too long (at most {MAX_PROMPT} characters).")
                default = RULES if k == "prompt_a" else webtasks.DEFAULT_B
                d[k] = "" if text == default.strip() else text  # the built-in text itself: back to the default
                d["prompts_by"], d["prompts_at"] = _line(_by, 60), round(_now())
        if "schedule" in changes or "at" in changes:  # a time already past today waits for tomorrow
            at = d.get("at", DEFAULTS["at"])
            d["last_scheduled"] = _today() if time.strftime("%H:%M", time.localtime(_now())) >= at else d.get("last_scheduled", "")
        if "last_scheduled" in changes:
            d["last_scheduled"] = changes["last_scheduled"]
        self.root.mkdir(parents=True, exist_ok=True)
        _write_json(self.root / "settings.json", d)
        return self.settings()

    # ---- when ----------------------------------------------------------------------------------------
    def _runs_on(self, day: dt.date, schedule: str) -> bool:
        return schedule == "daily" or (schedule == "weekdays" and day.weekday() < 5)

    def due(self, t: float | None = None) -> bool:
        st = self.settings()
        t = _now() if t is None else t
        lt = time.localtime(t)
        day = dt.date(lt.tm_year, lt.tm_mon, lt.tm_mday)
        return (st["schedule"] != "off" and self._runs_on(day, st["schedule"]) and time.strftime("%H:%M", lt) >= st["at"]
                and st["last_scheduled"] != day.isoformat())

    def next_run(self) -> float | None:
        st = self.settings()
        if st["schedule"] == "off":
            return None
        h, m = (int(x) for x in st["at"].split(":"))
        now = dt.datetime.fromtimestamp(_now())
        for i in range(8):
            day = now.date() + dt.timedelta(days=i)
            when = dt.datetime.combine(day, dt.time(h, m))
            if self._runs_on(day, st["schedule"]) and st["last_scheduled"] != day.isoformat() and (when >= now or i == 0):
                return max(when, now).timestamp()
        return None

    def loop(self) -> None:  # pragma: no cover - a background thread
        while True:
            time.sleep(60)
            try:
                if self.due():
                    self.save_settings(last_scheduled=_today())
                    self.run("MISTER PLIS", "schedule")
            except Exception as e:
                self.inv.last_error = f"Tidy-up: {e}"

    # ---- what the page shows -------------------------------------------------------------------------
    def model_log(self) -> dict:
        """What the model answered in the newest run: {"id": the run, "calls": [...]} (see ``_ask``)."""
        r = _read_json(self.root / "model_log.json")
        return r if isinstance(r, dict) and isinstance(r.get("calls"), list) else {"id": "", "calls": []}

    def last(self) -> dict | None:
        r = _read_json(self.root / "last_run.json")
        return r if isinstance(r, dict) else None

    def runs(self) -> list[dict]:
        r = _read_json(self.root / "runs.json")
        return r if isinstance(r, list) else []

    def status(self, check_model: bool = True) -> dict:
        st = self.settings()
        model = {"url": self.ollama.url, "enabled": self.ollama.enabled, "ok": False, "models": [], "error": ""}
        if check_model and self.ollama.enabled:
            try:
                model["models"] = self.ollama.models()
                model["ok"] = True
            except ToolError as e:
                model["error"] = str(e)
        return {"settings": st, "ollama": model, "running": self.progress, "next_run": self.next_run(),
                "last": self.last(), "runs": self.runs()[:10], "ready": self.inv.book() is not None,
                "defaults": {"prompt_a": RULES, "prompt_b": webtasks.DEFAULT_B}, "web": self.web.summary()}

    # ---- one run -------------------------------------------------------------------------------------
    def start(self, user: str = "") -> bool:
        """Run now, in the background. False if a run is already going."""
        if self.progress is not None:
            return False
        threading.Thread(target=self._run_quietly, args=(user,), daemon=True, name="reagents-tidy").start()
        return True

    def _run_quietly(self, user: str) -> None:  # pragma: no cover - a background thread
        try:
            self.run(user, "by hand")
        except Exception as e:
            self.inv.last_error = f"Tidy-up: {e}"

    def run(self, user: str = "", trigger: str = "by hand") -> dict:
        if not self._run_lock.acquire(blocking=False):
            raise ToolError("A tidy-up is already running.")
        st = self.settings()
        rec = {"id": time.strftime("%Y%m%d-%H%M%S", time.localtime(_now())), "started": round(_now()), "finished": None,
               "trigger": trigger, "by": _line(user, 60), "model": st["model"] if self.ollama.enabled else "", "apply": st["apply"],
               "ok": False, "steps": [], "proposals": [], "problems": [], "unclear": [], "web": {"read": [], "settled": [], "errors": [], "file": ""}}
        self.progress = {"started": rec["started"], "step": "starting", "by": rec["by"]}
        self.model_calls: list[dict] = []
        self.deadline = self._deadline(st, trigger)
        if hasattr(self.ollama, "think"):
            self.ollama.think = st["think"]
        try:
            self._run(rec, st)
        except Exception as e:  # a run that breaks still leaves its log
            rec["steps"].append({"name": "the tidy-up stopped", "ok": False, "output": str(e)})
        finally:
            if rec["model"] and hasattr(self.ollama, "unload"):  # the model's memory back to the computer at once
                self.ollama.unload(rec["model"])
            rec["finished"] = round(_now())
            rec["model_calls"] = len(self.model_calls)
            self._save_run(rec)
            _write_json(self.root / "model_log.json", {"id": rec["id"], "calls": self.model_calls})
            self.progress = None
            self._run_lock.release()
        return rec

    @staticmethod
    def _deadline(st: dict, trigger: str) -> float | None:
        """A scheduled run stops asking the model at the end time (``until``, e.g. 06:30: the next one after the
        start), so a long night's work never runs into the day. A run started by hand has no end time."""
        if trigger != "schedule" or not st.get("until"):
            return None
        h, m = (int(x) for x in st["until"].split(":"))
        now = dt.datetime.fromtimestamp(_now())
        end = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if end <= now:
            end += dt.timedelta(days=1)
        return end.timestamp()

    def _late(self) -> bool:
        return getattr(self, "deadline", None) is not None and _now() >= self.deadline

    def _ask(self, model: str, messages: list[dict], schema: dict, kind: str, ref: str, text: str = "") -> dict:
        """One call to the model, kept in the run's model log: what it was about (``kind`` note|edit, ``ref`` the
        note's id or the label_no, ``text`` the note or the reagent's name), which try, how long it took, its answer
        (or the error, with what it wrote), its reasoning when it thought, and, on a second try, what it was told."""
        log = getattr(self, "model_calls", None)
        t0 = time.monotonic()
        entry = {"kind": kind, "ref": ref, "text": _line(text, 300),
                 "attempt": 1 + sum(1 for c in log or [] if c["kind"] == kind and c["ref"] == ref),
                 "feedback": messages[-1]["content"][:2000] if len(messages) > 2 else "", "answer": None, "error": ""}
        try:
            out = self.ollama.chat(model, messages, schema)
            entry["answer"] = out
            return out
        except ToolError as e:
            entry["error"] = str(e)[:2000]
            raise
        finally:
            last = getattr(self.ollama, "last", None) or {}
            entry["seconds"] = round(time.monotonic() - t0, 1)
            entry["thinking"] = str(last.get("thinking") or "")[:MAX_THINKING]
            if log is not None:
                log.append(entry)

    def _step(self, rec: dict, name: str, ok: bool = True, output: str = "") -> None:
        rec["steps"].append({"name": name, "ok": ok, "output": output})
        if self.progress is not None:
            self.progress["step"] = name

    def _run(self, rec: dict, st: dict) -> None:
        inv = self.inv
        if inv.url:
            self.progress["step"] = "sync with GitHub"
            r = inv.sync("MISTER PLIS")
            failed = [s for s in r.get("steps", []) if not s.get("ok")]
            if not r.get("ok"):
                self._step(rec, "sync with GitHub", False, "\n".join(f"{s['name']}\n{s.get('output', '')}" for s in failed))
                return
            self._step(rec, "sync with GitHub")
        book = inv.book()
        if book is None:
            self._step(rec, "The inventory isn't here yet. Sync with GitHub first (Settings → Reagents & consumables).", False)
            return
        # proposals of the last run still waiting for a person (notes, recent edits, B's answers) are kept
        carried = [dict(p, id="") for p in (self.last() or {}).get("proposals", []) if p.get("status") == "waiting" and p.get("kind") in CARRIED]
        rec["proposals"] += carried
        self._web_answers(rec)
        n = 0
        for p in self.format_checks(rec):
            n += 1
            rec["proposals"].append(p)
        self._step(rec, f"format checks: {n} reagent(s) to tidy, {len(rec['problems'])} value(s) for a person")
        n = 0
        for p in self.producer_spelling():
            n += 1
            rec["proposals"].append(p)
        self._step(rec, f"spelling of producers: {n} to unify")
        found = checks.findings(self.inv._need_book(), self._fields(), self._name)
        room = max(0, MAX_PROBLEMS - len(rec["problems"]))
        rec["problems"] += found[:room]
        self._step(rec, f"consistency checks: {len(found)} thing(s) for a person to look at")
        unknown = self._pubchem(rec, st)
        self._review(rec, st)
        web_asks = self._notes(rec, st)
        self._web_tasks(rec, st, web_asks, unknown)
        for i, p in enumerate(rec["proposals"], 1):
            p["id"] = f"p{i}"
        auto = AUTO[st["apply"]]
        applied = failed = 0
        for p in rec["proposals"]:
            if p["kind"] in auto and p["status"] == "waiting":
                if p.get("note") and not self._made_here(p["note"]):  # a note that came through git waits for a person (S6)
                    p["why"] = (p.get("why") or "") + " — the note came through git, not from this server: a person applies it"
                    continue
                self._apply(p, self.author(rec["model"]))
                applied += p["status"] == "applied"
                failed += p["status"] == "failed"
        waiting = sum(p["status"] == "waiting" for p in rec["proposals"])
        if failed:
            self._step(rec, f"{applied} applied, {waiting} waiting for a person, {failed} failed", False)
        else:
            self._step(rec, f"{applied} applied, {waiting} waiting for a person")
        rec["head"] = inv.git("rev-parse", "HEAD")[1].strip() if inv.has_commits() else ""
        rec["ok"] = True

    def _made_here(self, note_id: str) -> bool:
        made = getattr(self.inv, "made_here", None)
        return True if made is None else bool(made(note_id))

    @staticmethod
    def author(model: str) -> str:
        return f"Tidy-up ({model})" if model else "Tidy-up"

    def _save_run(self, rec: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        _write_json(self.root / "last_run.json", rec)
        summary = {k: rec[k] for k in ("id", "started", "finished", "trigger", "by", "model", "ok")}
        summary.update({k: sum(p["status"] == k for p in rec["proposals"]) for k in ("applied", "waiting", "rejected", "failed")})
        summary["problems"], summary["unclear"] = len(rec["problems"]), len(rec["unclear"])
        _write_json(self.root / "runs.json", ([summary] + [r for r in self.runs() if r.get("id") != rec["id"]])[:KEEP_RUNS])

    # ---- checks without a model ----------------------------------------------------------------------
    def _fields(self) -> dict[str, dict]:
        return {f["key"]: f for f in self.inv._need_book().columns}

    def _name(self, row: dict) -> str:
        t = self.inv.config()["title"].get("pl") or "name_pl"
        return _line(row.get(t) or row.get("name_pl") or "", 80)

    @staticmethod
    def _normal(f: dict, v):
        """(the tidy value, why) — or (v, None) when it is fine. Raises ToolError for a value nobody can fix here."""
        if isinstance(v, str) and fold(" ".join(v.split())) in FILLER:
            return None, "filler — an empty cell means unknown"
        t = f["type"]
        if t == "bool" and isinstance(v, bool):
            return v, None
        if t == "number" and isinstance(v, (int, float)) and not isinstance(v, bool):
            if f.get("integer") and isinstance(v, float) and not v.is_integer():
                raise ToolError(f"“{f['label']}” must be a whole number (got “{v}”).")
            return v, None
        if t in ("text", "url") and isinstance(v, str) and len(v) > 1000:
            return v, None  # longer than an edit keeps: left alone
        try:
            new = convert(f, v)
        except ToolError:
            if t in ("choice", "multi") and f.get("options"):  # an allowed value written in another case
                by_fold = {fold(o): o for o in f["options"]}
                items = [v] if t == "choice" else re.split(r"[;,\n]", str(v))
                mapped = [by_fold.get(fold(_line(i, 120))) for i in items if _line(i, 120)]
                if mapped and all(mapped):
                    return (mapped[0] if t == "choice" else ";".join(dict.fromkeys(mapped))), "an allowed value, spelled as in the list"
            raise
        if new == v and type(new) is type(v):
            return v, None
        if t in ("text", "longtext", "url", "choice", "multi") and not isinstance(v, str) and str(v) == str(new):
            return v, None  # e.g. a catalogue number stored as a number: fine as it is
        why = {"bool": "yes/no as a real TRUE/FALSE", "number": "a real number, not text", "date": "a date as yyyy-mm-dd",
               "multi": "a list separated by ; without spaces"}.get(t, "spaces tidied")
        return new, why

    def format_checks(self, rec: dict | None = None):
        """One proposal per item (reagent or consumable) whose cells can be tidied; values that can't be are added to
        ``rec['problems']``."""
        for book, cat in self._cats().items():
            b = cat._need_book()
            fields = self._cat_fields(cat)
            key = b.key
            for row in b.rows:
                rid = key_str(row[key])
                name = self._cat_name(cat, row)
                changes = []
                for k, v in row.items():
                    f = fields.get(k)
                    if f is None or k == key or v is None:
                        continue
                    try:
                        new, why = self._normal(f, v)
                    except ToolError as e:
                        if rec is not None and len(rec["problems"]) < MAX_PROBLEMS:
                            rec["problems"].append(self._problem(book, rid, name, k, f, v, str(e)))
                        continue
                    if why:
                        changes.append(self._change(book, cat, rid, row, k, v, new, why))
                if changes:
                    yield self._proposal("format", f"{self._title(book, rid)} {name}: tidy the format of {len(changes)} cell(s)",
                                         "; ".join(dict.fromkeys(c["why"] for c in changes)), changes,
                                         {rid if book == "reagents" else reader.code(book, rid): version(row)})

    def producer_spelling(self):
        """A manufacturer written several ways becomes the spelling used most often (in each workbook)."""
        for book, cat in self._cats().items():
            b = cat._need_book()
            slots = [i for i in range(1, N_SLOTS + 1) if f"producer_{i}_name" in b.header]
            if not slots:
                continue
            uses: Counter = Counter()
            for row in b.rows:
                for i in slots:
                    v = row.get(f"producer_{i}_name")
                    if isinstance(v, str) and v.strip():
                        uses[v] += 1
            groups: dict[str, list[str]] = {}
            for name in uses:
                groups.setdefault(re.sub(r"[^a-z0-9]", "", fold(name)), []).append(name)
            for spellings in groups.values():
                if len(spellings) < 2:
                    continue
                best = sorted(spellings, key=lambda s: (-uses[s], s))[0]
                changes, bases = [], {}
                for row in b.rows:
                    rid = key_str(row[b.key])
                    for i in slots:
                        k = f"producer_{i}_name"
                        v = row.get(k)
                        if v in spellings and v != best:
                            changes.append(self._change(book, cat, rid, row, k, v, best, "the spelling used most"))
                            bases[rid if book == "reagents" else reader.code(book, rid)] = version(row)
                others = ", ".join(f"“{s}”" for s in spellings if s != best)
                yield self._proposal("spelling", f"Producer {others} → “{best}”", f"the spelling used by {uses[best]} item(s)", changes, bases)

    @staticmethod
    def _proposal(kind: str, title: str, why: str, changes: list, bases: dict, note: dict | None = None, **extra) -> dict:
        return {"id": "", "kind": kind, "title": title, "why": why, "changes": changes, "bases": bases,
                "note": (note or {}).get("id", ""), "note_text": (note or {}).get("text", "")[:4000], "note_user": (note or {}).get("user", ""),
                "status": "waiting", "error": "", "commit": "", "decided_by": "", "decided_at": None, **extra}

    # ---- PubChem (no model) -------------------------------------------------------------------------
    def _pubchem(self, rec: dict, st: dict) -> set[str]:
        """Empty identity cells filled from PubChem, one proposal per reagent. The reagents PubChem doesn't know
        (by their CAS number) are returned: a task for B."""
        unknown: set[str] = set()
        if not st["pubchem"]:
            return unknown
        book = self.inv._need_book()
        fields = self._fields()
        cols = {k: c for k, c in PUBCHEM_COLUMNS.items() if c in fields}
        if not cols:
            self._step(rec, "PubChem: the workbook has none of its columns")
            return unknown
        self.progress and self.progress.update(step="PubChem")
        pc = PubChem(self.root / "pubchem.json", self.pubchem_opener)
        n = asked = 0
        error = ""
        for r in book.rows:
            if r.get("is_disposed") is True or r.get("is_polymer_or_mixture") is True:
                continue
            cid, cas = r.get("pubchem_cid"), str(r.get("cas_no") or "").strip()
            if cid in (None, "") and not cas:
                continue
            if all(r.get(c) not in (None, "") for c in cols.values()) and r.get("formula"):
                continue  # nothing to fill
            rid = key_str(r[book.key])
            try:
                got = pc.lookup(cid, cas)
            except ToolError as e:
                error = str(e)
                break
            asked += 1
            if got is None:
                if cas and checks.cas_ok(cas):
                    unknown.add(rid)
                continue
            changes = []
            for k, col in cols.items():
                old, new = r.get(col), got.get(k)
                if new in (None, "") or old not in (None, ""):
                    continue
                try:
                    new = convert(fields[col], new)
                except ToolError:
                    continue
                changes.append({"label_no": rid, "name": self._name(r), "column": col, "label": fields[col]["label"],
                                "label_pl": fields[col]["label_pl"], "old": old, "new": new, "why": f"PubChem CID {got['cid']}"})
            if r.get("formula") and got.get("formula") and not same_formula(r["formula"], got["formula"]) and len(rec["problems"]) < MAX_PROBLEMS:
                f = fields.get("formula", {"label": "formula", "label_pl": "formula"})
                rec["problems"].append({"label_no": rid, "name": self._name(r), "column": "formula", "label": f["label"], "label_pl": f["label_pl"],
                                        "value": r["formula"], "problem": f"PubChem (CID {got['cid']}) gives {got['formula']}", "kind": "pubchem"})
            if changes:
                n += 1
                rec["proposals"].append(self._proposal("pubchem", f"label_no {rid} {self._name(r)}: {len(changes)} cell(s) from PubChem",
                                                       f"PubChem CID {got['cid']}", changes, {rid: version(r)}))
        pc.save()
        self._step(rec, f"PubChem: {asked} reagent(s) looked up, {n} to fill, {len(unknown)} unknown to PubChem", not error, error)
        return unknown

    # ---- the workbooks the model sees: the reagents and the consumables ---------------------------------
    def _cats(self) -> dict[str, Inventory]:
        """{book name: its Inventory}: the reagents, and the consumables when their workbook is here."""
        out = {"reagents": self.inv}
        for o in self.inv.others:
            if getattr(o, "BOOK", "") in reader.CODES and o.BOOK != "reagents":
                try:
                    if o.book() is not None:
                        out[o.BOOK] = o
                except ToolError:
                    pass
        return out

    def _cat_fields(self, cat: Inventory) -> dict[str, dict]:
        return {f["key"]: f for f in cat._need_book().columns}

    def _cat_name(self, cat: Inventory, row: dict) -> str:
        t = cat.config()["title"].get("pl") or "name_pl"
        return _line(row.get(t) or row.get("name_pl") or "", 80)

    def _change(self, book: str, cat: Inventory, rid: str, row: dict, col: str, old, new, why: str) -> dict:
        f = self._cat_fields(cat)[col]
        c = {"label_no": rid, "name": self._cat_name(cat, row), "column": col, "label": f["label"], "label_pl": f["label_pl"],
             "old": old, "new": new, "why": why}
        if book != "reagents":
            c["book"] = book
        return c

    # ---- recent edits, with the model ----------------------------------------------------------------
    def _edits(self) -> list[tuple[str, dict, dict]]:
        """(book, the item now, {column: (old, new)}) for each reagent or consumable changed since the last run's commit."""
        last = self.last() or {}
        base = str(last.get("head") or "")
        if not re.fullmatch(r"[0-9a-f]{7,64}", base):
            return []
        out = []
        for book, cat in self._cats().items():
            cfg = cat.config()
            code, data = self.inv.git("show", f"{base}:{cfg['workbook']}", binary=True)
            if code != 0 or not data:
                continue
            try:
                before = Book(data, cfg["sheet"], cfg["key"]).by_key()
            except Exception:  # noqa: BLE001 - an old version that can't be read: nothing to compare with
                continue
            now = cat._need_book()
            for r in now.rows:
                old = before.get(key_str(r[now.key]), {})
                diff = {k: (old.get(k), v) for k, v in r.items() if k != now.key and (old.get(k) != v or type(old.get(k)) is not type(v))
                        and not (old.get(k) in (None, "") and v in (None, ""))}
                if diff:
                    out.append((book, r, diff))
        return out

    @staticmethod
    def _implausible(col: str, new, row: dict, producers: set[str]) -> str:
        """An edit that is wrong whatever a model says (no model needed): a brand typed as a place, a size no
        container has, a count below zero, an opened date in the future."""
        if col in ("storage_exact_location", "storage_place") and isinstance(new, str) and fold(new).strip() in producers:
            return f"“{new}” is a producer's name, typed as the place"
        m = re.fullmatch(r"producer_(\d+)_container_size", col)
        if m and isinstance(new, (int, float)) and not isinstance(new, bool):
            unit = fold(str(row.get(f"producer_{m.group(1)}_container_unit") or "")).strip()
            limit = {"l": 60, "kg": 60, "g": 25000, "ml": 25000, "mg": 1e6, "ul": 1e6, "µl": 1e6}.get(unit)
            if limit and new > limit:
                return f"a container of {new:g} {row.get(f'producer_{m.group(1)}_container_unit')} can't be right"
        if col.endswith("containers_count") and isinstance(new, (int, float)) and not isinstance(new, bool) and new < 0:
            return "a count below zero"
        if col.endswith("opened_date") and isinstance(new, str) and new > _today():
            return f"opened on {new}, a day still to come"
        return ""

    def _review(self, rec: dict, st: dict) -> None:
        edits = self._edits()
        if not edits:
            self._step(rec, "recent edits: nothing changed since the last run")
            return
        cats = self._cats()
        producers = {fold(str(r.get(f"producer_{i}_name"))).strip() for cat in cats.values() for r in cat._need_book().rows
                     for i in range(1, N_SLOTS + 1) if r.get(f"producer_{i}_name")}
        waiting = {(c.get("book", "reagents"), c["label_no"]) for p in rec["proposals"] if p["kind"] == "review" and p["status"] == "waiting"
                   for c in p["changes"]}
        left, flagged = [], 0
        for book, row, diff in edits:
            cat = cats[book]
            rid = key_str(row[cat._need_book().key])
            if (book, rid) in waiting:
                continue
            found = [(col, why) for col, (_, new) in diff.items() if (why := self._implausible(col, new, row, producers))]
            if found:
                flagged += 1
                for col, why in found:
                    if len(rec["problems"]) < MAX_PROBLEMS:
                        f = self._cat_fields(cat).get(col, {"label": col, "label_pl": col})
                        rec["problems"].append(self._problem(book, rid, self._cat_name(cat, row), col, f, diff[col][1], why, "review"))
                continue
            left.append((book, row, diff))
        if not self.ollama.enabled or not st["model"] or not left:
            self._step(rec, f"recent edits: {len(edits)} item(s) changed, {flagged} look wrong" + (
                f", {len(left)} not checked (no model)" if left and (not self.ollama.enabled or not st["model"]) else ""))
            return
        try:
            self.ollama.models()
        except ToolError as e:
            self._step(rec, f"recent edits: {len(edits)} item(s) changed — the model isn't available", False, str(e))
            return
        done = 0
        for book, row, diff in left[:MAX_REVIEW]:
            if self._late():
                self._step(rec, "the end time has come: the rest waits for the next run")
                break
            cat = cats[book]
            rid = key_str(row[cat._need_book().key])
            if self.progress is not None:
                self.progress["step"] = f"checking edit {done + 1} of {min(len(left), MAX_REVIEW)}"
            try:
                kind, out = self.read_edit(row, diff, st["model"], book)
            except ToolError as e:
                self._step(rec, f"{reader.code(book, rid)}: the model failed", False, str(e))
                continue
            done += 1
            if kind == "fine":
                continue
            flagged += 1
            if kind == "question" and len(rec["problems"]) < MAX_PROBLEMS:
                col = next(iter(diff))
                f = self._cat_fields(cat).get(col, {"label": col, "label_pl": col})
                rec["problems"].append(self._problem(book, rid, self._cat_name(cat, row), col, f, diff[col][1], out, "review"))
            elif kind == "fix":
                rec["proposals"].append(out)
        rest = len(left) - min(len(left), MAX_REVIEW)
        self._step(rec, f"recent edits: {len(edits)} item(s) changed, {done} checked by {st['model']}, {flagged} look wrong"
                   + (f", {rest} left unchecked" if rest else ""))

    @staticmethod
    def _problem(book: str, rid: str, name: str, col: str, f: dict, value, problem: str, kind: str = "") -> dict:
        p = {"label_no": rid, "name": name, "column": col, "label": f["label"], "label_pl": f["label_pl"],
             "value": value if isinstance(value, (str, int, float, bool)) or value is None else str(value), "problem": problem}
        if kind:
            p["kind"] = kind
        if book != "reagents":
            p["book"] = book
        return p

    def read_edit(self, row: dict, diff: dict, model: str, book: str = "reagents") -> tuple[str, object]:
        """("fine", None), ("question", the question) or ("fix", a proposal)."""
        cat = self._cats().get(book, self.inv)
        b = cat._need_book()
        rid = key_str(row[b.key])
        item = reader.code(book, rid)
        producers = sorted({str(r.get(f"producer_{i}_name")) for r in b.rows for i in range(1, N_SLOTS + 1) if r.get(f"producer_{i}_name")})
        task = reader.review_text(_today(), item, diff, reader.describe(book, row, b.key, self._cat_fields(cat)), producers)
        messages = [{"role": "system", "content": self._review_rules()}, {"role": "user", "content": task}]
        for attempt in (1, 2):
            out = reader.normalise(self._ask(model, messages, self._schema(reader.REVIEW_SCHEMA), "edit", item, self._cat_name(cat, row)))
            problem = _line(out.get("problem") or "", 300)
            if not problem:
                return "fine", None
            changes, bases, errors = self._check_changes(out.get("changes") or [], only=(book, rid))
            if not changes and not errors:
                return "question", _line(out.get("question") or problem, 1000)
            if not errors:
                return "fix", self._proposal("review", f"{self._title(book, rid)} {self._cat_name(cat, row)}: {problem}", problem, changes, bases)
            if attempt == 1:
                messages += [{"role": "assistant", "content": json.dumps(out, ensure_ascii=False)},
                             {"role": "user", "content": "These changes can't be made:\n- " + "\n- ".join(errors[:20])
                              + "\nAnswer again. If you aren't sure, leave changes empty and ask in question."}]
        return "question", problem

    @staticmethod
    def _title(book: str, rid: str) -> str:
        return f"label_no {rid}" if book == "reagents" else f"{book[:-1]} {rid}"

    # ---- info from the lab, with the model -----------------------------------------------------------
    def _notes(self, rec: dict, st: dict) -> list[dict]:
        """Read the new notes (about the reagents and the consumables); returns the web tasks the model asked for."""
        asks: list[dict] = []
        notes = [i for i in reversed(self.inv.infos()) if i.get("status") != "done" and not i.get("agent_note")]
        if not notes:
            self._step(rec, "info from the lab: nothing new")
            return asks
        if not self.ollama.enabled or not st["model"]:
            self._step(rec, f"info from the lab: {len(notes)} new note(s) wait — choose a model to read them", True)
            return asks
        try:
            self.ollama.models()
        except ToolError as e:
            self._step(rec, f"info from the lab: {len(notes)} new note(s) wait — the model isn't available", False, str(e))
            return asks
        waiting = {p["note"] for p in rec["proposals"] if p.get("note") and p["status"] == "waiting"}
        asked = {t.get("note") for t in self.web.load()["tasks"] if t.get("note") and t["status"] == "open"}
        done = 0
        for note in notes[:MAX_NOTES]:
            if self._late():
                self._step(rec, "the end time has come: the rest waits for the next run")
                break
            if self.progress is not None:
                self.progress["step"] = f"reading note {done + 1} of {min(len(notes), MAX_NOTES)}"
            if note["id"] in waiting or note["id"] in asked:  # already proposed or asked of B: not read again
                done += 1
                continue
            try:
                kind, out, tasks = self.read_note(note, st["model"])
            except ToolError as e:
                self._step(rec, f"note {note['id']}: the model failed", False, str(e))
                continue
            done += 1
            asks += tasks
            if kind == "unclear":
                rec["unclear"].append({"note": note["id"], "text": note.get("text", "")[:4000], "user": note.get("user", ""), "question": out})
                if st["apply"] != "none":
                    self.inv.update_info(note["id"], self.author(st["model"]), agent_note=out)
            elif kind == "note":
                rec["proposals"].append(out)
            elif kind == "web" and st["apply"] != "none":
                self.inv.update_info(note["id"], self.author(st["model"]), agent_note=out)
        rest = len(notes) - min(len(notes), MAX_NOTES)
        self._step(rec, f"info from the lab: {done} note(s) read by {st['model']}" + (f", {rest} left for the next run" if rest else ""))
        return asks

    def _index(self) -> reader.Index:
        return reader.Index([(book, cat._need_book()) for book, cat in self._cats().items()])

    def _context(self, note: dict) -> str:
        """What the model is told about a note: the note, the items it may be about (reader.candidates), the columns."""
        cats = self._cats()
        page = (("reagents", str(note["reagent"])) if note.get("reagent") else
                ("consumables", str(note["consumable"])) if note.get("consumable") else None)
        found = self._index().candidates(note.get("text", ""), page)
        items = [reader.describe(book, row, cats[book]._need_book().key, self._cat_fields(cats[book])) for book, row in found]
        books = list(dict.fromkeys([b for b, _ in found] or list(cats)))
        cols = [reader.columns_text(b, self._cat_fields(cats[b]), cats[b]._need_book().key) for b in books]
        note = dict(note, when=time.strftime("%Y-%m-%d %H:%M", time.localtime(note.get("created") or 0)))
        return reader.task_text(_today(), note, items, cols, reader.code(*page) if page else "")

    def _rules(self) -> str:
        """The instructions (the lab's own or the built-in ones), plus the inventory's own (AGENTS.md, its part about
        notes from the lab)."""
        rules = self.prompt("a")
        p = self.inv.repo / "AGENTS.md"
        try:
            text = p.read_text(encoding="utf-8")
        except OSError:
            return rules
        m = re.search(r"^##[^\n]*(?:Notes from the lab|info/)[^\n]*\n(.*?)(?=^## |\Z)", text, re.S | re.M | re.I)
        return rules + ("\n\nThe inventory's own instructions (AGENTS.md):\n" + m.group(1).strip()[:3000] if m else "")

    def _review_rules(self) -> str:
        return reader.REVIEW_RULES

    def _schema(self, schema: dict) -> dict:
        return schema

    def _web_asks(self, note: dict, asked: list) -> tuple[list[dict], list[str]]:
        """The web tasks a model asked for, checked: an existing reagent, columns that exist. (Consumables have none:
        the web agent looks up reagents only.)"""
        book = self.inv._need_book()
        rows, fields = book.by_key(), self._fields()
        out, errors = [], []
        for t in asked[:10] if isinstance(asked, list) else []:
            if not isinstance(t, dict):
                continue
            which, rid = reader.parse_item(t.get("item") or t.get("label_no") or "")
            if which == "consumables":
                errors.append(f"{reader.code(which, rid)}: web tasks are only for reagents — ask the person in question instead")
                continue
            cols = [str(c).strip() for c in (t.get("columns") or []) if str(c).strip() in fields and str(c).strip() != book.key
                    and str(c).strip() not in webtasks.NEVER]
            ask = _line(t.get("ask") or "", 600)
            if rid in rows and cols and ask:
                out.append({"kind": "note", "label_no": rid, "name": self._name(rows[rid]), "ask": ask, "columns": cols[:20],
                            "known": self.web.known(rows[rid], fields, cols), "note": note["id"], "note_text": note.get("text", "")[:2000]})
            else:
                errors.append(f"web task {t.get('item')!r}: name a listed reagent (R…) and columns that exist")
        return out, errors

    def read_note(self, note: dict, model: str) -> tuple[str, object, list]:
        """("note", a proposal, web tasks), ("web", a remark, web tasks) or ("unclear", the question, []). The model
        gets a second try when its answer doesn't fit."""
        messages = [{"role": "system", "content": self._rules()}, {"role": "user", "content": self._context(note)}]
        errors: list[str] = []
        for attempt in (1, 2):
            out = reader.normalise(self._ask(model, messages, self._schema(reader.NOTE_SCHEMA), "note", note["id"], note.get("text", "")))
            question = _line(out.get("question") or "", 1000)
            changes, bases, errors = self._check_changes(out.get("changes") or [], note=note)
            tasks, task_errors = self._web_asks(note, out.get("web_tasks"))
            if not errors and changes:
                summary = _line(out.get("summary") or "", 200) or "corrections from a note"
                keys = list(dict.fromkeys((c.get("book", "reagents"), c["label_no"]) for c in changes))
                where = ", ".join(f"{self._title(b, r)} {next(c['name'] for c in changes if (c.get('book', 'reagents'), c['label_no']) == (b, r))}"
                                  for b, r in keys[:3])
                why = summary + (f" — still to ask: {question}" if question else "")
                return "note", self._proposal("note", f"{where}: {summary}", why, changes, bases, note, question=question), tasks
            if not errors and question:
                return "unclear", question, []
            if not errors and tasks:
                return "web", "Asked the web agent: " + "; ".join(f"label_no {t['label_no']}: {t['ask']}" for t in tasks)[:1500], tasks
            errors += task_errors
            if not errors:
                errors = ["no changes, no web task and no question — say what changes, or ask the person in question"]
            if attempt == 1:
                messages += [{"role": "assistant", "content": json.dumps(out, ensure_ascii=False)},
                             {"role": "user", "content": "These changes can't be made:\n- " + "\n- ".join(errors[:20])
                              + "\nAnswer again, following the rules. If you aren't sure, make no changes and ask in question."}]
        return "unclear", "The model's corrections didn't fit the inventory: " + "; ".join(errors[:5]), []

    def _check_changes(self, proposed: list, only: tuple[str, str] | None = None, note: dict | None = None) -> tuple[list, dict, list]:
        """The model's changes (``item``, ``column``, ``op``, ``value``) checked like an edit: the item and the column
        exist, the value fits, ``add`` has a number to add to; for a note, everything is grounded in the note."""
        cats = self._cats()
        changes, bases, errors = [], {}, []
        rows_of = {b: c._need_book().by_key() for b, c in cats.items()}
        for c in proposed[:60]:
            if not isinstance(c, dict):
                continue
            book, rid = reader.parse_item(c.get("item") or c.get("label_no") or "")
            if not book:  # a bare number: the item that has it, if only one book does
                having = [b for b in cats if rid in rows_of[b]]
                book = having[0] if len(having) == 1 else ""
                if not book:
                    errors.append(f"{rid!r}: write the item as R<label_no> (a reagent) or C<item_no> (a consumable)")
                    continue
            cat = cats.get(book)
            row = rows_of.get(book, {}).get(rid) if cat else None
            item, col = reader.code(book, rid), str(c.get("column") or "").strip()
            if row is None:
                errors.append(f"there is no item {item}")
                continue
            if only and (book, rid) != only:
                errors.append(f"{item}: only {reader.code(*only)} may be changed here")
                continue
            fields = self._cat_fields(cat)
            f = fields.get(col)
            if f is None or col == cat._need_book().key or f.get("virtual"):
                errors.append(f"{item}: there is no column {col!r} that can be changed")
                continue
            raw, op = c.get("value"), str(c.get("op") or "set").strip().lower()
            old = row.get(col)
            why = ""
            if op == "add":
                try:
                    delta = float(str(raw).replace(",", ".").replace("+", "").strip())
                except ValueError:
                    errors.append(f"{item}, {col}: “add” needs a number, not {raw!r}")
                    continue
                if f["type"] != "number":
                    errors.append(f"{item}, {col}: only a number can be added to; use op “set”")
                    continue
                if old in (None, ""):
                    if delta < 0 or not ADD_TO_EMPTY:
                        errors.append(f"{item}, {col} is empty (never counted): can't add {raw} — set the count only if the note says how many there are, else ask")
                        continue
                    base, why = 0, "the count was empty: now at least these"
                else:
                    try:
                        base = float(old)
                    except (TypeError, ValueError):
                        errors.append(f"{item}, {col}: the current value {old!r} isn't a number")
                        continue
                total = base + delta
                if total < 0:
                    errors.append(f"{item}, {col}: {old} {raw} would be below zero")
                    continue
                raw = str(int(total)) if total.is_integer() else str(total)
                why = why or f"{_v(old)} {'+' if delta >= 0 else '−'} {abs(delta):g}"
            try:
                new = None if raw is None or (isinstance(raw, str) and not raw.strip()) else convert(f, raw)
            except ToolError as e:
                errors.append(f"{item}, {col}: {e}")
                continue
            if new == old and type(new) is type(old):
                continue
            changes.append(self._change(book, cat, rid, row, col, old, new, why or _line(c.get("why") or "", 300)))
            bases[reader.code(book, rid) if book != "reagents" else rid] = version(row)
        if note is not None:  # what a model can't make up: the item comes from the note, and so does every text
            errors += self._grounded(changes, note)
            errors += self._unambiguous(changes, note, rows_of)
        # producer slots: a new producer only into an empty slot, and an empty slot only with its producer's name
        for book, rid in dict.fromkeys((c.get("book", "reagents"), c["label_no"]) for c in changes):
            row = rows_of[book][rid]
            item = reader.code(book, rid)
            mine = {c["column"]: c["new"] for c in changes if (c.get("book", "reagents"), c["label_no"]) == (book, rid)}
            for i in range(1, N_SLOTS + 1):
                p = f"producer_{i}_"
                if not any(k.startswith(p) for k in mine):
                    continue
                had, name = row.get(p + "name"), mine.get(p + "name", row.get(p + "name"))
                same = next((j for j in range(1, N_SLOTS + 1) if j != i and row.get(f"producer_{j}_name")
                             and self._same_producer(name, row[f"producer_{j}_name"])), None) if name and not had else None
                if had and p + "name" in mine and _line(mine[p + "name"], 200).casefold() != _line(had, 200).casefold():
                    errors.append(f"{item}: producer slot {i} holds “{had}” — a new producer goes into the next free slot")
                elif same:
                    errors.append(f"{item}: “{name}” is the producer already in slot {same} (“{row[f'producer_{same}_name']}”) — "
                                  f"change producer_{same}_* instead of filling slot {i}")
                elif not name:
                    errors.append(f"{item}: producer slot {i} is empty — set producer_{i}_name too, or use the slot of the producer the note names")
        if errors:
            return [], {}, errors
        return changes, bases, errors

    @staticmethod
    def _same_producer(a, b) -> bool:
        """"Roth" and "Carl Roth", "Sigma" and "Sigma-Aldrich (Merck)": one producer, written shorter."""
        wa = {w for w in re.findall(r"[a-z0-9]{3,}", fold(str(a or ""))) if w not in ("gmbh", "inc", "ltd", "and", "the", "chemie", "chemicals")}
        wb = {w for w in re.findall(r"[a-z0-9]{3,}", fold(str(b or ""))) if w not in ("gmbh", "inc", "ltd", "and", "the", "chemie", "chemicals")}
        return bool(wa and wb and (wa <= wb or wb <= wa))

    @staticmethod
    def _stems(text) -> set[str]:
        """The words of a text, cut to 5 letters, so Polish endings don't matter ("acetonu" and "aceton": "aceto")."""
        return {w[:5] for w in re.findall(r"[a-z0-9]{3,}", fold(str(text or "")))}

    def _unambiguous(self, changes: list, note: dict, rows_of: dict) -> list[str]:
        """What a small model does instead of asking: the same change made to several items the note names only
        once ("SDS się kończy" and three SDS), or a slot picked when the item has several producers and the note
        names none of them ("otworzyłem DMSO", DMSO from Roth and from Sigma). Both are questions for a person."""
        text = note.get("text", "")
        said = self._stems(text)
        errors = []
        by_col: dict[str, list[tuple[str, str]]] = {}
        for c in changes:
            col = re.sub(r"^producer_\d+_", "producer_N_", c["column"])
            key = (c.get("book", "reagents"), c["label_no"])
            if key not in by_col.setdefault(col, []):
                by_col[col].append(key)
        for col, items in by_col.items():
            if len(items) < 2:
                continue
            names = {k: self._stems(" ".join(str(rows_of[k[0]][k[1]].get(n) or "") for n in ("name_pl", "name_en"))) & said for k in items}
            shared = set.intersection(*names.values())
            if shared and all(v == shared for v in names.values()):  # the note's words fit each of them alike
                listed = ", ".join(f"{reader.code(*k)} {self._cat_name(self._cats()[k[0]], rows_of[k[0]][k[1]])}" for k in items)
                errors.append(f"the note names one thing, but {col} was changed on {len(items)} items ({listed}) — "
                              "ask which one is meant")
        if note.get("reagent") or note.get("consumable"):
            return errors  # sent from the item's page: its slot is often the only one meant… still checked below
        for c in changes:
            m = re.match(r"producer_(\d+)_(.+)$", c["column"])
            if not m or m.group(2) == "name":
                continue
            book, rid = c.get("book", "reagents"), c["label_no"]
            row = rows_of[book][rid]
            slot_name = row.get(f"producer_{m.group(1)}_name")
            others = [row.get(f"producer_{j}_name") for j in range(1, N_SLOTS + 1) if row.get(f"producer_{j}_name")]
            if not slot_name or len(others) < 2:
                continue
            words = {w for w in re.findall(r"[a-z0-9]{3,}", fold(str(slot_name)))}
            if not any(w[:5] in said for w in words):
                listed = "; ".join(f"slot {j}: {row.get(f'producer_{j}_name')}" for j in range(1, N_SLOTS + 1) if row.get(f"producer_{j}_name"))
                errors.append(f"{reader.code(book, rid)} has several producers ({listed}) and the note doesn't say which — ask")
                break
        return errors

    def _grounded(self, changes: list, note: dict) -> list[str]:
        """Each item a note's corrections touch is named in the note (a word of its names, its CAS, label or item
        number, or the note was sent from its page), and each new text value is in the note or already in the
        inventory (a producer spelled as the lab spells it). A small model that guesses is told so, and asks."""
        text = note.get("text", "")
        said, flat = self._stems(text), re.sub(r"[^a-z0-9]", "", fold(text))
        said4 = {w[:4] for w in re.findall(r"[a-z0-9]{3,}", fold(text))}
        words4 = {w[:4] for w in re.findall(r"[a-z]{3,}", fold(text))}
        numbers = set(re.findall(r"\d+", text))
        cats = self._cats()
        page = {("reagents", str(note.get("reagent") or "")), ("consumables", str(note.get("consumable") or ""))}
        errors = []
        for book, rid in dict.fromkeys((c.get("book", "reagents"), c["label_no"]) for c in changes):
            cat = cats[book]
            r = cat._need_book().by_key()[rid]
            text_of = " ".join(str(r.get(k) or "") for k in reader.NAME_COLS)
            names = self._stems(text_of)
            names4 = {w[:4] for w in re.findall(r"[a-z0-9]{3,}", fold(text_of))}
            cas = re.sub(r"[^0-9]", "", str(r.get("cas_no") or ""))
            if (book, rid) not in page and not (names & said) and not ((names4 & said4) - {"kwas", "chlo", "sodu", "pota"}) \
                    and rid not in numbers and not (cas and cas in flat):
                errors.append(f"{reader.code(book, rid)} ({self._cat_name(cat, r)}) isn't named in the note — change only the items the note is about")
        known: dict[tuple, set[str]] = {}
        for c in changes:
            book = c.get("book", "reagents")
            cat = cats[book]
            fields = self._cat_fields(cat)
            f = fields[c["column"]]
            if f["type"] not in ("text", "longtext") or not isinstance(c["new"], str):
                continue
            value = re.sub(r"[^a-z0-9]", "", fold(c["new"]))
            if not value or value in flat:
                continue
            tokens = re.findall(r"[a-z]+|\d+", fold(c["new"]))
            if tokens and all((t in numbers) if t.isdigit() else (len(t) < 3 or t[:4] in words4) for t in tokens):
                continue  # the note's words, inflected ("do szafy B" → "szafa B")
            col = c["column"] if not f.get("slot") else None
            if (book, col) not in known:
                keys = [col] if col else [k for k, g in fields.items() if g.get("slot_key") == f.get("slot_key")]
                known[(book, col)] = {re.sub(r"[^a-z0-9]", "", fold(str(r.get(k) or ""))) for cc in cats.values()
                                      for r in cc._need_book().rows for k in keys} - {""}
            ident = re.search(r"(catalog_no|lot_no|cas_no|_url)$", c["column"])  # another item's number is still made up
            if ident or value not in known[(book, col)]:
                errors.append(f"{reader.code(book, c['label_no'])}, {c['column']}: “{c['new']}” is neither in the note nor in the inventory — don't make values up")
        return errors

    # ---- the web agent (B) ---------------------------------------------------------------------------
    def _web_answers(self, rec: dict) -> None:
        """B's new answers (``agent-results/``): one proposal per answered task, always waiting for a person."""
        files = self.web.new_results(self.inv.repo)
        if not files:
            return
        book, fields = self.inv._need_book(), self._fields()
        n = 0
        for path in files:
            props, errors, settled = self.web.read_results(path, book, fields, self._name)
            rec["web"]["read"].append(f"{webtasks.RESULTS_DIR}/{path.name}")
            rec["web"]["errors"] += errors[:50]
            rec["web"]["settled"] += settled
            for x in props:
                rows = book.by_key()
                note = next((i for i in self.inv.infos() if i.get("id") == x["note"]), None) if x["note"] else None
                if note is not None and note.get("status") == "done":
                    note = None
                why = x["b_note"] or "found on the web"
                p = self._proposal("web", f"label_no {x['label_no']} {x['name']}: {why}", why, x["changes"],
                                   {x["label_no"]: version(rows[x["label_no"]])}, note, task=x["task"], sources=x["sources"])
                rec["proposals"].append(p)
                n += 1
        self._step(rec, f"answers from the web agent: {len(files)} file(s), {n} to check, {len(rec['web']['errors'])} refused",
                   not rec["web"]["errors"], "\n".join(rec["web"]["errors"][:30]))

    def _web_tasks(self, rec: dict, st: dict, asks: list[dict], unknown: set[str]) -> None:
        """The open tasks for B, written to ``agent-tasks/<date>.md`` (and the answers read, removed) in one commit."""
        inv = self.inv
        read = rec["web"]["read"]
        if not st["web_tasks"] and not read:
            return
        book, fields = inv._need_book(), self._fields()
        added, n_open = 0, 0
        if st["web_tasks"]:
            gaps = self.web.gaps(book, fields, self._name, unknown)
            added, n_open = self.web.add(asks + gaps, book.by_key())
        with inv.lock:
            removed = []
            for r in read:
                if (inv.repo / r).is_file():
                    (inv.repo / r).unlink()
                    removed.append(r)
            name = ""
            if st["web_tasks"]:
                name, gone = self.web.write(inv.repo, fields, self.prompt("b"), inv.branch, inv.config()["workbook"])
                removed += gone
            try:
                inv.commit(f"Tasks for the web agent: {n_open} open" + (f", {len(read)} answer file(s) read" if read else ""),
                           "Tidy-up", ["Action: agent-tasks"])
            except ToolError as e:
                inv.discard_changes()
                self._step(rec, "tasks for the web agent", False, str(e))
                return
        rec["web"]["file"] = name
        if st["web_tasks"]:
            self._step(rec, f"tasks for the web agent: {added} new, {n_open} open" + (f" in {name}" if name else ""))

    # ---- applying -----------------------------------------------------------------------------------
    def _apply(self, p: dict, author: str, proposed_by: str = "") -> dict:
        inv = self.inv
        with inv.lock:
            try:
                cats = self._cats()
                rows_of = {b: c._need_book().by_key() for b, c in cats.items()}
                for c in p["changes"]:  # cell by cell, like the sync: other cells of the item may have changed
                    row = rows_of.get(c.get("book", "reagents"), {}).get(c["label_no"])
                    if row is None:
                        raise ToolError(f"{reader.code(c.get('book', 'reagents'), c['label_no'])} is gone.")
                    cur = row.get(c["column"])
                    if cur != c["old"] or type(cur) is not type(c["old"]):
                        raise ToolError(f"Someone changed label_no {c['label_no']}, {c['column']} since this was proposed. Run the tidy-up again.")
                if p["note"]:
                    info = next((i for i in inv.infos() if i.get("id") == p["note"]), None)
                    if info is None or info.get("status") == "done":
                        raise ToolError("That note was dealt with or deleted meanwhile.")
                by_item: dict[tuple[str, str], dict] = {}
                for c in p["changes"]:
                    by_item.setdefault((c.get("book", "reagents"), c["label_no"]), {})[c["column"]] = c["new"]
                for (book, rid), values in by_item.items():
                    cats[book].save(values, author, rid, commit=False)
                if p["note"]:
                    inv.update_info(p["note"], author, status="done", agent_note=f"{self.author('')}: {p['why']}", commit=False)
                cols = ", ".join(dict.fromkeys(c["column"] for c in p["changes"]))
                cols = cols if len(cols) <= 80 else cols[:79] + "…"
                if p["kind"] == "note" or (p["kind"] == "web" and p["note"]):
                    subject = f"Info {p['note']} → {_line(p['title'], 70)}"
                elif len(by_item) == 1:
                    (book, rid), = by_item
                    subject = f"{self._title(book, rid)} {p['changes'][0]['name']}: tidy-up of {cols}"
                else:
                    subject = f"Tidy-up: {_line(p['title'], 80)} ({len(by_item)} items)"
                trailers = ([f"{cats[b].TRAILER}: {rid}" for b, rid in by_item] + ([f"Info: {p['note']}"] if p["note"] else [])
                            + ["Action: tidy"])
                if p.get("task"):
                    trailers += [f"Agent-task: {p['task']}"] + [f"Source: {u}" for u in p.get("sources", [])[:5]]
                if proposed_by and proposed_by != author:
                    trailers.append(f"Proposed-by: {proposed_by}")
                p["commit"] = inv.commit(subject, author, trailers) or ""
                p["status"], p["error"] = "applied", ""
                if p.get("task"):
                    self.web.mark(p["task"], "applied")
            except ToolError as e:
                inv.discard_changes()
                p["status"], p["error"] = "failed", str(e)
            except Exception as e:  # pragma: no cover - keep the folder clean whatever happened
                inv.discard_changes()
                p["status"], p["error"] = "failed", f"{type(e).__name__}: {e}"
            p["decided_by"], p["decided_at"] = author, round(_now())
        return p

    def decide(self, pid: str, action: str, user: str = "") -> dict:
        """A person applies or rejects a waiting proposal of the last run."""
        if action not in ("apply", "reject"):
            raise ToolError("Apply or reject.")
        if self.progress is not None:
            raise ToolError("A tidy-up is running — wait until it's done.")
        rec = self.last()
        p = next((x for x in (rec or {}).get("proposals", []) if x.get("id") == pid), None)
        if p is None:
            raise ToolError("That proposal is gone — a newer tidy-up replaced it.")
        if p["status"] != "waiting":
            raise ToolError("That proposal was already dealt with.")
        who = _line(user, 60) or "Someone without a name"
        if action == "apply":
            self._apply(p, who, self.author(rec.get("model", "")))
        else:
            p["status"], p["decided_by"], p["decided_at"] = "rejected", who, round(_now())
            if p.get("task"):
                self.web.mark(p["task"], "rejected")
            if p["note"]:  # so the model doesn't propose the same again; the note waits for a person
                try:
                    self.inv.update_info(p["note"], who, agent_note=f"{self.author(rec.get('model', ''))} proposed: {p['why']} — rejected by {who}.")
                except ToolError:
                    pass
        self._save_run(rec)
        return rec

    def apply_all(self, user: str = "") -> dict:
        rec = self.last()
        for p in (rec or {}).get("proposals", []):
            if p.get("status") == "waiting":
                self.decide(p["id"], "apply", user)
        return self.last() or {}
