# The reagents' tidy-up: a local agent (A) and a web agent (B)

How the inventory is kept tidy by two agents that never share a tool: **agent A** is the local model (Ollama) inside
the server, with full access to the inventory and no web; **agent B** is any agent with web access (e.g. a scheduled
Claude Code routine), with no access to the server, that only reads and writes two folders of the inventory's
git repository. The code is `modules/inventory/tidy.py`, `checks.py`, `pubchem.py` and `webtasks.py`.

## 1. One run of the tidy-up (agent A)

On the schedule, or **Run now** (Settings → Reagents & consumables):

1. **Sync** with the repository. B's answers come in here.
2. **Format checks** (no model) — as before: filler emptied, yes/no and numbers made real, dates, lists, spaces,
   an allowed value in the wrong case. Values that can't be fixed are listed for a person.
3. **Producers' spelling** (no model) — as before.
4. **Consistency checks** (no model, `checks.py`), listed for a person, never changed by themselves:
   - a CAS number whose check digit is wrong;
   - the same reagent twice: the same CAS number, or the same name (spelling and case ignored), both not disposed;
   - a molar mass that doesn't match the formula (polymers and mixtures skipped);
   - an H statement whose GHS pictogram isn't ticked.
5. **PubChem** (no model, `pubchem.py`, if turned on): a reagent with a CID or a CAS number gets its empty
   `pubchem_cid`, `name_pubchem`, `name_iupac`, `formula`, `molar_mass_g_mol` filled from PubChem (one proposal per
   reagent). A formula that differs from PubChem's is listed for a person. Answers are cached for 30 days
   (`tidy/pubchem.json`), so a run asks PubChem only about what it hasn't seen.
6. **Recent edits** (the model): every reagent whose cells changed since the last run (the workbook at the last
   run's commit compared with now: edits here, in Excel, on GitHub) is shown to the model with what changed. It
   proposes a correction only for an obvious mistake (a value in the wrong column, a producer spelled unlike
   everywhere else, a unit or number that can't be right); otherwise it says nothing.
7. **Notes from the lab** (the model) — as before, and now:
   - a producer may be put into an **empty producer slot** ("three 1 L bottles from Roth" when Roth isn't one of
     the reagent's producers yet): name, size, unit and count in the first empty slot;
   - a note that needs facts from the web ("check the hazards of the Duchefa agar") becomes a **task for B**. Such a
     note is *clear* with no changes (0.34.0: the instructions say so; before, the model mostly called it unclear
     and its task was dropped). A web task naming a reagent that isn't in the list is sent back for a second try;
     a note naming a reagent that isn't in the inventory gets a question ("There is no 2,4-D in the inventory…"),
     never a similar-looking one.
8. **Answers from B** (no model, `webtasks.py`): each new file in `agent-results/` is read; every value is checked
   like an edit and must belong to an open task and to one of the columns that task allows, with a source link.
   Each answered task becomes a proposal that **always waits for a person**, whatever "applied by itself" says:
   B reads web pages, and a page can carry text written to mislead an agent.
9. **Tasks for B** (if turned on): the open tasks (from notes, and from gaps: no hazard data, no supplier storage
   temperature, no product page, a CAS number PubChem doesn't know) are written to `agent-tasks/<date>.md` in the
   repository, with B's instructions, and pushed with the usual sync.
10. What may be applied by itself is applied (as before: `none`, `checks` — format, spelling — or `all` — also
    PubChem, recent edits and notes; never B's answers).

Every applied proposal is one commit, as before.

## 2. The hand-over between A and B: two folders of the inventory repository

```
agent-tasks/<YYYY-MM-DD>.md            written by A: B's instructions and every open task (only the newest file is kept)
agent-results/<YYYY-MM-DD-HHMM>.json   written by B: its answers (A removes a file once it has read it)
```

B starts each session with nothing but its short scheduled prompt, e.g.:

> Clone https://github.com/your-lab/inventory (branch main). Open the file in `agent-tasks/` and do what it says.
> If that folder is empty or missing, stop.

Everything else — what to look up, the rules, where to answer and in which format — is in the task file, written
by the server from the **instructions for B** (editable on the Settings page) and the task list. So the routine's
own prompt never needs to change. B keeps no memory: a task stays in every new task file until B answers it, and
an answered task is not asked again.

The formats are in docs/FORMATS.md §5.

## 3. The instructions (editable)

Settings → Reagents & consumables → Tidy-up has the **instructions for the local model (A)** and the **instructions
for the web agent (B)**, each with **Reset to default**. Empty means the built-in default. Only the instructions can
be changed: the answer formats and every check stay in the code, so an edit can't turn a check off. The inventory's
own `AGENTS.md` (its part about notes from the lab) is still added to A's instructions.

The instructions are tuned on the Settings page, not in a lab file: they are long texts changed while the lab
learns what works, not a choice made when a lab is set up.

## 4. Settings

Kept in `<data>/modules/inventory/tidy/settings.json`, and in a lab file's `[module.inventory]`:

- `tidy_until` ("HH:MM" or ""): a scheduled run stops asking the model at this time (e.g. 06:30), so the night's
  work never runs into the day; what is left waits for the next run. A run started by hand has no end time;
- `tidy_think` (true/false, default false): let a reasoning model (qwen3, …) think before answering — more thorough,
  but several times slower and heavier;
- `tidy_pubchem` (true/false): look reagents up in PubChem (the server needs internet access);
- `tidy_web_tasks` (true/false): write tasks for a web agent into `agent-tasks/`;
- `prompt_a`, `prompt_b` (Settings page only): the instructions; "" = the built-in default.

## 5. Light on the computer

The model runs on the same computer as everything else, so the tidy-up keeps it small:

- each call asks Ollama only for the context its prompt needs (8k–32k tokens, in steps of 4k), not always the most;
- the model stays loaded only during a run, and is unloaded the moment the run ends;
- reasoning ("thinking") is off unless `tidy_think` is on;
- the model's own size matters most: its weights must fit in memory next to everything else, or the computer swaps
  and freezes. qwen3:8b (~5 GB) suits a laptop with 16–18 GB; qwen3:32b (~20 GB, ~29 GB loaded with a 32k
  context) needs a Mac Studio with 64 GB;
- run it at night (**When it runs** + **Stop by**), and, if the computer is used at the same time, give Ollama a low
  priority: `renice -n 15 -p $(pgrep -f "ollama serve")` (after each start of Ollama; the model it loads inherits it).

## 6. A trial (2026-12-01)

On a copy of the lab's inventory (167 reagents), with four notes and three edits, on a MacBook (M3 Pro, 18 GB):

- **qwen3:8b, thinking off** (7 min): poor — it put "a new 2,4-D" on an unrelated reagent with a made-up catalogue
  number, and marked a reagent disposed because of a note about pipette tips. That led to the checks that now
  refuse it: a note may only change reagents it names, and a text value must come from the note (or, for a name,
  from the inventory; never another reagent's catalogue number), and a producer already in a slot isn't added again.
- **qwen3:8b, thinking on** (24 min, the laptop stayed usable): the consumables note and the "Sigma-Aldrich" typed
  into a location were rightly left for a person; Merck went into a free slot. Still missed: a 2500 L bottle, a note
  that should have become a web task.
- **The web agent** (played by hand, Carl Roth's product pages): its answers came back with the sync, a column it
  wasn't allowed was refused, the rest waited with their sources.

For the lab: a 30B-class model (qwen3:32b) on the Mac Studio, thinking on, at night. Notes are how people will
mostly keep the inventory up to date ("add another two bottles of acetone"), so they matter most.

**What the model said** (Settings → Reagents & consumables → Tidy-up, after the run's steps): every answer of the
newest run, with the note or reagent it was about, how long it took, what it was told before a second try, and its
reasoning when thinking is on (`tidy/model_log.json`). The place to see why a note ended up unclear.

## 7. Left to do

- Try qwen3:32b on the Mac Studio with the same notes; compare thinking on and off.

- Merging a duplicate is left to a person (the check only lists them).
- B's answers about the consumables: the consumables are not tidied at all yet.
