# Clients: MISTER PLIS on people's own computers, synced with the lab's server

*29 November 2026, written at 0.24.0; the decisions are in §9. **Built in 0.25.0:** phases 1–5 (the base:
mister_plis/sync, `role = "client"`, Module.sync for the notebook and the inventory; the shell:
[mister-plis-client](https://github.com/michalby/mister-plis-client)) — what differs from the plan is in §10. Phase 6
(a cloud folder) is not built. It changes one decision of
[FINAL_VERSION.md](FINAL_VERSION.md) §1 ("one computer", 0.19.0): the lab still has **one server**, but people may also
run MISTER PLIS **on their own Mac or Windows computer — a client —**, offline, and the client syncs with the server whenever it can
reach it. The server never runs jobs on a client, and it never connects to one: only clients connect to it,
which keeps this much simpler than the workers that 0.19.0 removed (FORMATS.md §17).*

## 1. What it is

```
                       ┌──────────────── the lab ──────────────────────────────────────┐
 client (Mac/Windows)  │  Mac Studio: MISTER PLIS server (the wrapper app, as today)   │
 ┌──────────────────┐  │  ├─ every account, settings, tool sources, the lab's history │
 │ MISTER PLIS app  │  │  ├─ Blender (and any tool marked "on the server")            │
 │ ├─ most tools,   │◄─┼─►├─ jobs: the last 6 months                                   │
 │ │  run here      │  │  ├─ Time Machine, the local model (Ollama), tidy-up          │
 │ ├─ last 100 jobs │  │  ├─ the notebook and the inventory (GitHub, as today)        │
 │ ├─ notebook copy │  │  └─ NAS: the permanent backup of every job                   │
 │ └─ reagents copy │  └───────────────────────────────────────────────────────────────┘
 └──────────────────┘   sync: lab Wi-Fi, faculty network, VPN or Tailscale — whatever reaches the server
```

**For the person using it:**

- They open *MISTER PLIS* on their client, a window like any app's, and it works with **no network at all**: the
  tools, their recent results, the lab notebook and the reagents list.
- A tool marked **"runs on the server"** (Blender render, for now) can be set up offline as well. The job waits on the
  client, marked *Waiting for the server*. When the client reaches the server, it sends the files, the server renders,
  and the results come back to the client by themselves.
- Every job run on the client is sent to the server too, so it is in the lab's history, backed up on the NAS, and can
  be kept in Time Machine. The person's jobs run elsewhere (on the server's pages, on another client) come to the
  client.
- Reagent edits made offline are sent when the client reaches the server. If someone changed the same cell in the
  meantime, the person sees both values and chooses.
- A small status line says what is left to send ("3 jobs and 2 reagent changes to send · server last reached 10:42").

**What stays only on the server:** accounts and the lab's settings, Time Machine (it can be opened from the client
while the server is reachable), the local model and the tidy-up, the backups, the GitHub tokens, and tools that need
the server (Blender, a GPU).

### Where each thing lives, and for how long

| What | Client | Server | NAS |
|---|---|---|---|
| Jobs and their results | the last **100** (a setting), plus everything not sent yet, plus jobs the person pins | **6 months** (`keep_days = 183`; a setting already: Settings → Jobs & backup) | **forever** (the backup, as today) |
| Older jobs | still listed, opened from the server on demand | brought back from the NAS on demand (Import from backup, as today) | — |
| Notebook | a read-only copy of the folders the lab shows | a sparse clone of the vault (as today) | — |
| Reagents and consumables | a copy, with the person's own changes waiting to be sent | the clone of the inventory repository (as today), synced with GitHub | — |
| Tools | the lab's tool sources at the **server's** commits | the tool sources (as today) | — |
| Settings, accounts, tokens | only what the client needs: the lab's name, export and printing preferences, which tools run where, its own device token | everything (as today) | the settings' snapshots |

Two rules make the retention safe:

1. **Nothing is deleted before it is safe elsewhere.** The client drops a job only once the server has confirmed it
   received it whole (every file's checksum). The server drops a job only after its NAS backup checks out (FORMATS.md
   §11, as today).
2. **Retention isn't synced.** The client forgetting job 101 doesn't delete it on the server, and the server's 6 months
   don't delete anything on the client. Deleting a job *everywhere* is a separate, deliberate action (§4.4).

## 2. Three repositories

| Repository | What is in it | Who changes it |
|---|---|---|
| **`mister-plis`** (this one) | the app: the base and its modules. It gains a **client role** (`role = "client"` in `config.toml`) and the **sync API** (§4). The Mac Studio's wrapper app stays here, unchanged (`macos/`, `scripts/build_app.sh`). | as today |
| **`mister-plis-client`** (new) | only the **shell**: the Mac and Windows apps that hold Python, download MISTER PLIS's code (beta or stable), start it on the client and show it in a window, with a tray/menu bar icon and the sync status. It contains no MISTER PLIS logic. | new |
| **the tool repositories** (`mister-plis-basic-tools`, the lab's own) | the tools, as today | as today |

The shell and the app meet through a small, versioned contract (`SHELL_API = 1`, written down in `docs/CLIENT.md` in
this repository once it exists):

- the shell starts `<python> -m mister_plis --role client --home <instance> --host 127.0.0.1 --port <free port>` with
  a one-off **launch secret** in an environment variable (§6);
- the app answers `/api/version` when it is ready (the shell waits up to 60 s);
- `/api/client/status` gives the shell what it shows next to its icon (connected or not, what is waiting, the last
  sync, a job that finished);
- the shell stops the app with `/api/client/quit` (it finishes writing first), and kills it only if that fails.

A shell that is older or newer than the app checks `SHELL_API` and says "update the app" instead of failing silently.

## 3. The shell (`mister-plis-client`)

### 3.1 What it does

1. **First start: a short setup.**
   - Choose the **channel: stable or beta** (stable is the default; beta says what that means).
   - Download the code and install it (§3.3). Progress is shown; it needs the internet once.
   - **Connect to the lab's server:** type its address (`https://labserver.tail1234.ts.net`, `http://192.168.1.20:8000`),
     or pick one found on the network (Bonjour, §4.6). Then sign in with your MISTER PLIS account. Skippable, but the
     client has no tools and no notebook until it has connected once (§4.3).
2. **Every start:** start the app, wait for it, show it in a window. If a newer commit is on the chosen channel, say so
   ("Update now / at next start"), and never update while a job runs.
3. **While running:** an icon in the macOS menu bar or the Windows tray with the sync status, *Sync now*, *Open the
   lab's server* (in the browser, when reachable), *Pause syncing*, and a notification when a server job finishes.
4. **Settings of the shell itself:** the channel, starting at login, where the instance folder is, *Repair* (reinstall
   the current version), *Go back to the previous version*.

### 3.2 Which technology for the window

What you asked for: a way to turn a web app into a Mac and Windows app. There are several, all of which show the
pages in the system's own web view (WebKit on a Mac, Edge WebView2 on Windows) or in a bundled Chromium:

| | Language of the shell | Size | Fits here because… | …but |
|---|---|---|---|---|
| **Tauri 2** (recommended) | Rust (+ a little HTML/JS for the setup) | ~10 MB + Python | native installers (`.dmg`, `.msi`/NSIS), tray icon, single instance, start at login, its own updater for the shell, and "sidecars" (a bundled program it starts and stops: our Python) all built in | needs a Rust toolchain to build; the Windows installer is built on Windows |
| **pywebview** | Python | Python only (~0 extra) | everything stays Python, the shell is a small script run by the bundled Python | tray icons, installers and single-instance are each a separate library (pystray, Inno Setup / `create-dmg`); more glue to write |
| **Electron** | JavaScript | ~150 MB + Python | the most used, very mature | bundles a whole Chromium; heavy for what is a window over `localhost` |
| **Wails**, **Neutralino** | Go, JS | small | similar to Tauri | smaller communities, no sidecar comparable to Tauri's |
| *No window: a tray icon that opens the browser* | any | smallest | simplest; Chrome and Edge can also "install" `http://localhost:<port>` as an app window (the PWA of 0.24.0) | depends on the person's browser; the port must never change |

**Recommendation: Tauri 2.** It does out of the box what the shell needs (installers, tray, single instance, start at
login, sidecar), the code is written by coding agents anyway, and it keeps the shell small and separate from the Python
it updates. **pywebview** is the fallback if Rust turns out to be in the way.

**Unsigned is fine** (your choice): on a Mac, the first start needs *right-click → Open*, or, on macOS 15 and newer,
*System Settings → Privacy & Security → Open Anyway*; on Windows, SmartScreen's *More info → Run anyway*. The setup
instructions for coworkers say so, with screenshots. Signing can be added later without changing anything else.

### 3.3 Fully contained, on Windows too (no Docker, nothing installed separately)

```
macOS:   ~/Library/Application Support/MISTER PLIS Client/
Windows: %LOCALAPPDATA%\MISTER PLIS Client\
    runtime/            Python from python-build-standalone (relocatable; ships inside the installer)
    versions/<commit>/  one installed version: the code at that commit + a virtual environment with its packages
    current             which version runs (a small text file: works the same on Windows)
    instance/           MISTER PLIS's own folder (MISTER_PLIS_HOME): config.toml, data/, storage/, secrets/, logs/
    downloads/          partial downloads, cleaned up
```

- **Python** comes with the installer: python-build-standalone, the same relocatable Python the Mac Studio's wrapper
  app already uses (`scripts/build_app.sh`), for `aarch64-apple-darwin`, `x86_64-apple-darwin` and
  `x86_64-pc-windows-msvc`.
- **The packages** install from `requirements.lock` with `--require-hashes` (docs/RELEASES.md §1; the lock file already
  covers Windows and macOS). Every package MISTER PLIS uses has ready-made wheels for both, so nothing is compiled on
  the client.
- **No git on the client.** The code comes as an archive (§3.4), and the tools, the notebook and the inventory come
  from the lab's server (§4), so the client needs neither git nor a GitHub token. (The client role switches off
  `fetch_tool_sources` and the modules' own git syncs.)
- **The window on Windows** uses WebView2, which is part of Windows 11 and of every updated Windows 10. For a client
  without it, the installer includes Microsoft's small WebView2 bootstrapper (or, to be fully offline, the "fixed
  version" runtime, ~180 MB).
- **Windows details to handle:** long paths (job folders are kept short: `instance\` sits directly in
  `%LOCALAPPDATA%`), files locked by antivirus while a version installs (retry, then say so), and quitting cleanly
  when Windows shuts down.

### 3.4 Updating the code: beta or stable

Today's branches are the channels: **`stable`** and **`beta`** (CONTRIBUTING.md).

1. The shell asks GitHub which commit the chosen branch is at (`api.github.com/repos/michalby/mister-plis/commits/<branch>`;
   public, no token).
2. If it is new: download that commit's archive (`codeload.github.com/…/zip/<commit>`) into `downloads/`, unpack it
   into `versions/<commit>/`, make its virtual environment and install `requirements.lock`.
3. Stop the app, switch `current`, start it. If `/api/version` doesn't answer within 60 s, switch back and say why.
4. Keep the previous version for *Go back*, unless the newer one wrote a format the older one can't read
   (`mister_plis/formats.py`): then *Go back* is refused rather than breaking the data. This is the side-by-side design
   already agreed in FINAL_VERSION.md §3.

**Later:** when releases are published, the shell reads the **signed release feed** (`feed-<channel>.json`,
docs/RELEASES.md §2) instead of the branch, and installs the wheel it lists. Nothing else changes.

**The client and the server may run different versions.** The sync has its own version (`SYNC_API`, §4.1). A client
on beta with a server on stable keeps syncing as long as both speak the same `SYNC_API` and the server can read the
formats the client writes. If not, the client keeps working offline and says exactly what to update.

## 4. The sync (in `mister-plis`)

### 4.1 Principles

- **The client always starts the sync**, over HTTPS (or plain HTTP on the lab's own network, §6), to the server's
  `/api/sync/v1/…`. It syncs when it starts, every few minutes while the server is reachable, when the network
  changes, when a job finishes, and on *Sync now*.
- **Ordered by the server, not by clocks.** The server keeps a **change journal**: every change to something a client
  may hold (a job finished or renamed, a note, an inventory cell, a tool source updated) gets the next sequence number.
  A client asks "what changed since 18 342?". Client clocks are only shown, never compared.
- **Copy, check, then switch** (CLAUDE.md): every file sent either way comes with its size and SHA-256 (the backup
  manifest's format, FORMATS.md §11) and goes in only once it checks out. A broken transfer resumes where it stopped.
- **Every operation can be retried.** Each upload and each change has an id; sending the same one twice does it once.
  A client that lost its Wi-Fi mid-sync just tries again.
- **Old data stays readable.** The sync adds files and fields, never changes an old format (docs/FORMATS.md gets a
  new section, and `tests/fixtures/sync_v1/` frozen fixtures).
- **The base never names a module.** Jobs are the base's. The notebook, the inventory and Time Machine join in through
  a new, optional part of the module interface, `Module.sync` (§4.5), like `hooks` today.

### 4.2 Signing a client in: devices

- **Pairing:** the client sends the person's account name and password once (`POST /api/sync/v1/pair`). The server
  answers with a **device token** (`mpd_…`; only its hash is stored, like the sessions, FORMATS.md §18) and the server's
  **instance id**. The client keeps the token in the macOS Keychain or the Windows Credential Manager.
- **Settings → People → Devices:** the person's clients, when each last synced, *Remove* (the token stops working at
  once). Admins see everyone's. Pairing, removing and every sync go into the activity log.
- **What a device may do:** the person's everyday work (`work_access`) through `/api/sync/…`, never the lab's settings.
  `access.py` gets a third kind of route, `sync_access`, which accepts the device token instead of a session cookie
  (the token is sent in a header, never in a cookie, so other web sites can't use it and `same_site` doesn't apply).
  `tests/test_access.py` learns about it.
- **A person who leaves, or a lost client:** removing the account, or the device, ends its sync. What was on the
  client stays on the client: removing a device doesn't wipe it (say so in the docs).

### 4.3 What syncs, one by one

| What | Direction | How | Conflicts |
|---|---|---|---|
| **Tools** | server → client | `GET /tools`: the server's tool sources at their commits, each as an archive the server makes from its own clone (`git archive`), plus the packages each needs (installed into the client's environment from wheels). The client runs exactly the server's tool versions, so a result means the same on both. | none (the server's win) |
| **Which tools run where** | server → client | a new lab setting per tool: **here** (default), **on the server**, or **either** (Settings → Tools; in the lab file, `labs/template.toml`). Also automatic: a tool whose `needs` (toolkit 1.2, e.g. `("program:blender",)`) the client can't meet runs on the server. | — |
| **The client's own jobs** | client → server | when a job finishes: upload its folder (files first, then `POST /jobs/<id>/commit` with the manifest); the server checks every file, writes the job (copy, check, switch), adds it to the journal and answers *received*. It is then backed up to the NAS like any other job. | ids can't collide (§4.4) |
| **Jobs run on the server** (Blender) | client → server → client | the job is created on the client at once (*Waiting for the server*) with its inputs; once reachable: upload the inputs (resumable, `.blend` files are large), `POST /remote-jobs`, the server queues and runs it; progress and the results come back through the journal; the client downloads the results. Offline in between is fine: the job keeps running on the server. | — |
| **The person's other jobs** | server → client | jobs of the same account run on the server's pages or on another client: their records at once, their files in the background (the newest first, until the client's limit of 100). | — |
| **Changes to a job** (title, keyword, deleting it) | both | small, separate operations with the time and the person; the newest wins per field; the record keeps who changed what. | per field, newest wins |
| **Notebook** | server → client | `GET /notebook/snapshot?have=<rev>`: the folders the lab shows, as an archive, only when changed. Read-only, as on the server. | none |
| **Reagents and consumables** | both | **down:** a snapshot of the workbooks at the server's revision. **Up:** each edit made on the client is an operation `{id, sheet, key, column, was, now, by, at}`. The server applies it through the inventory's own code (one commit per change, by the person, as today), so it reaches GitHub like any other edit. If the cell isn't `was` any more, the server doesn't apply it and answers with the current value: the client shows *Changed on the server meanwhile: keep yours / keep theirs*. New reagents get their number from the server (until then: *new, number on sync*). | per cell, the person decides |
| **The lab's settings** | server → client | only what the client needs (the lab's name, the export and printing preferences, the tools' settings, which tools run where). Never accounts, tokens or the server's own settings. | the server's win |
| **Time Machine** | client → server, as a request | *Keep in Time Machine* on the client is an operation sent after the job itself; Time Machine stays on the server. Browsing it: *Open the lab's server* while reachable. (Built in 0.32.0: the client gets the projects and the kept jobs' ids, and the person picks a project.) | — |

### 4.4 Jobs: ids, limits, deleting

- **Ids:** a job made on the client gets the usual id with the device's short name after it
  (`20261129-142233-a1b2c3-ola-mbp`). The id format already allows it (letters, digits and `-`, under 64 characters,
  `jobstore._valid_id`), so the server, its index, its backups and older versions read it as they are. Two clients
  can't make the same id, and nothing has to be renamed on sync.
- **`job.json`** gets an optional field `device` (the client's name; missing = the server), shown like `worker` was
  (FORMATS.md §10). Optional and additive: older versions ignore it.
- **The client's limit** (Settings → You on the client): *keep the last 100 jobs* and *at most 20 GB*. Above either,
  the oldest jobs that the server has confirmed and that aren't pinned lose their files. Their rows stay, marked
  *On the server*; opening one downloads it again (when reachable). If the server has dropped it too (older than 6
  months), the client offers *Ask the server to bring it back from the backup*.
- **Deleting:** *Remove from this client* is local. *Delete everywhere* is a request to the server, with today's rules
  for who may delete a job. The server keeps a record that it was deleted (so another client doesn't send it back),
  and the NAS backup is untouched, as today.

### 4.5 Modules join in: `Module.sync`

An optional field in `mister_plis/modules.py`, so the base still never names a module (`API` stays 1: a module without
it simply doesn't sync):

```python
@dataclass
class SyncSpec:
    snapshot: Callable[[ctx, str], tuple[str, Path] | None]  # server: (revision, archive) if newer than the one given
    apply_snapshot: Callable[[ctx, str, Path], None]         # client: replace the copy (copy, check, switch)
    apply_ops: Callable[[ctx, list[dict], Person], list[dict]] | None = None  # server: each op → applied / conflict / refused
    pending_ops: Callable[[ctx], list[dict]] | None = None    # client: what waits to be sent
    client_role: Literal["copy", "online-only", "off"] = "copy"  # what the module does on a client
```

The notebook: `snapshot` and `apply_snapshot`. The inventory: all four. Time Machine: `client_role = "online-only"`
(its nav item opens the server). A module added later decides for itself.

### 4.6 Finding the server

The client keeps a list of the server's addresses, tried in order: the one it paired with, the others the server
gives in `hello` (its `server_names` with their schemes), and, on the lab's network, the server found by **Bonjour**
(the server announces `_mister-plis._tcp`, with its instance id, so the client knows it is *its* server). It also
works over Tailscale or the university's VPN: whatever reaches the server works.

### 4.7 The sync API (`/api/sync/v1/`)

| Route | What it does |
|---|---|
| `GET hello` | the server's version, `SYNC_API`, its instance id, the formats it reads, its addresses, what this device may do |
| `POST pair`, `POST unpair` | a device token from a name and password; ending it |
| `GET changes?since=<seq>` | what changed since then: jobs, tools, settings, each module's revision (paged) |
| `GET jobs/<id>/manifest`, `GET jobs/<id>/files/<path>` | a job's files with sizes and checksums; one file (with `Range`, to resume) |
| `PUT uploads/<id>` (+ `PATCH` with an offset) | a file sent in pieces, resumable; checked against its SHA-256 at the end |
| `POST jobs/<id>/commit` | a client's finished job: its manifest; the server checks, writes it, answers *received* |
| `POST remote-jobs` | a job for the server to run, with its inputs (already uploaded) |
| `POST ops` | changes to jobs and the modules' operations, each with its id; the result of each |
| `GET tools`, `GET tools/<source>/<commit>.tar.gz` | the tool sources and their archives |
| `GET modules/<id>/snapshot?have=<rev>` | a module's snapshot (§4.5) |

## 5. Changes to the server (`mister-plis`)

Grouped by where they land. Every new route is marked (`work_access` / `sync_access`), every new text has Polish, and
every new setting goes into the lab file and `labs/template.toml` (CLAUDE.md).

1. **`role`** in `config.toml` (`"server"`, the default, or `"client"`): a setting of the machine, not of the lab. In
   the client role: no accounts or sign-in pages (one person: the device's), listening on `127.0.0.1` only, no backups
   to a NAS, no tool-source fetching, the modules' own git syncs off, the sync loop on, and *Settings* reduced to
   what is the client's own (You, Exports & printing, the client's limits, the server's address).
2. **`mister_plis/sync/`** in the base: the journal (server), the sync API (server), the sync engine (client),
   devices and their tokens (`accounts.py`), the upload store made resumable.
3. **`Module.sync`** in `modules.py`, and its use in the notebook and the inventory (Time Machine: online-only).
4. **Where a tool runs:** the per-tool setting, the *Waiting for the server* state of a job, and the server queuing
   jobs sent by a client under that person's account (and `max_concurrent`, already there, so renders queue).
5. **Retention:** nothing new on the server: `keep_days = 183` on Settings → Jobs & backup (it allows up to 3,650 days)
   and today's rule of deleting only after the backup checks out.
6. **Docs:** `docs/CLIENT.md` (the shell's contract, §2), FORMATS.md (devices, the journal, `device` in `job.json`),
   ARCHITECTURE.md, and a page for coworkers: *Installing MISTER PLIS on your client*.

## 6. Security

- **The client's app listens only on `127.0.0.1`**, and needs the **launch secret** the shell gave it: the shell's
  window gets it as a cookie when it opens, so another program or another user of the same computer can't use the app
  through its port. `known_host` and `same_site` keep working as on the server.
- **HTTPS to the server** whenever the sync leaves the lab's own room (Tailscale's `tailscale serve`, or Caddy:
  DEPLOY_LINUX.md). With Caddy's own certificate (`tls internal`), the client **pins** the certificate it saw when
  pairing, as SSH does, and refuses another one. Plain HTTP is allowed only to a private address, with a warning in
  the shell.
- **No GitHub token on any client.** Tools, the notebook and the inventory come from the server.
- **A client holds the person's data**: their recent jobs, the notebook and the reagents. The instructions for
  coworkers ask for the client's disk encryption (FileVault, BitLocker), which is on by default on most new clients.
- **What a stolen device token can do:** the person's everyday work through the sync API, until *Remove* on the
  Devices page. Never the lab's settings.

## 7. Later: syncing through a cloud folder

The same sync can travel through a folder that Google Drive, OneDrive or iCloud keeps in step, for times when the
client can't reach the server at all for a long while:

- the client writes **only new, never-changed files** into `<cloud folder>/outbox/<device>/`: each finished job as a
  bundle with its manifest, and the operations as numbered files;
- the server reads the outboxes, takes in what checks out, and writes its own answers (the journal's entries, the
  snapshots) into `<cloud folder>/from-server/`.

This works with file-sync tools because no file is ever written by two computers or changed after it is written.
The live data folders (`accounts.json`, the inventory's clone, `data/`) must **never** be in a cloud folder: two
computers writing the same file make "conflicted copies" and lose data. **Before choosing a provider:** check the
University of Warsaw's rules for research data in cloud storage (the university's own Microsoft 365 / OneDrive, or
Google Workspace for Education, are the likely allowed ones).

## 8. Order of work

Each phase is usable on its own, and each ends with the tests passing on macOS and, from phase 2, on a Windows client
(run by hand: no CI, CLAUDE.md).

| Phase | Where | What | Result |
|---|---|---|---|
| **0** | server | HTTPS (Tailscale or Caddy), accounts on, `keep_days = 183`, the network decision (DEPLOY_LINUX.md, "On a phone") | the server can be reached safely from the clients |
| **1** | both | `role = "client"`; devices and pairing; `hello`, `changes`, the job manifest and download; tools from the server; the shell for **macOS** (Tauri: setup, channel, code download and install, window, start/stop) | a Mac client runs the lab's tools offline and shows the person's jobs from the server |
| **2** | both | client → server: resumable uploads, `commit`, ids with the device's name, the client's limits, *Remove from this client*; the shell for **Windows** (installer, WebView2, Credential Manager) | everything run on a client reaches the server and the NAS; Windows works |
| **3** | both | **jobs on the server**: the per-tool setting, *Waiting for the server*, `remote-jobs`, results coming back, the notification | Blender from a client, offline-first |
| **4** | both | `Module.sync`; the notebook's snapshot; the inventory's snapshot and operations with conflicts; label prints sent to the server (C3) | the notebook and the reagents offline, edits included |
| **5** | shell | tray/menu bar status, *Sync now*, Bonjour, start at login, *Go back*, the coworkers' install page | ready to hand to other people |
| **6** | both | the cloud-folder route (§7) | sync without reaching the server |

**Tests:** the sync engine takes its transport as a parameter, so a test can wire a client's engine (its own instance
folder) to the server's `TestClient` in one pytest run: pairing, a job each way, a broken upload resumed, an inventory
conflict, a client on an older `SYNC_API`. Frozen fixtures in `tests/fixtures/sync_v1/`. The shell gets its own tests
in its repository (setup, update and rollback against a local copy of the code).

## 9. Decisions (29 November 2026, the owner)

| # | Question | Decided |
|---|---|---|
| C1 | Which jobs come to a client | **the person's own**, with their files; the lab's list (no files) while the server is reachable |
| C2 | Tools that need a program the client may lack | **run on the server**, chosen automatically from the tool's `needs`; nothing bundled |
| C3 | Printing reagent labels from a client | **always through the server**: the client sends the print as an operation, the server prints |
| C4 | Reagent edits offline | **editable offline from the start**, with *keep yours / keep theirs* on a conflict |
| C5 | Which version a client runs | **the branch chosen at setup** (beta or stable); the sync pauses only on a different `SYNC_API` |
| C6 | The shell's technology | **Tauri 2** |
| C7 | The largest file a client may send | the lab's upload limit (Settings → Jobs & backup) |
| C8 | The client repository's licence | GNU GPL v3.0 or later; the repository is `michalby/mister-plis-client` |
| C9 | Cloud storage for phase 6 | later, the one the university allows |
| C10 | Which clients | **Apple Silicon and Intel Macs** (a universal app), **Windows x64** |

## 10. As built (0.25.0), and what is left

**Differences from the plan above:**

- The device token is kept in `<instance>/secrets/sync-token.json` (readable by the computer's user only), not in the
  Keychain / Credential Manager: the shell never sees it, and MISTER PLIS runs the same on both systems.
- A client's older jobs are removed from the client (not kept as rows); the **Lab server** page lists the person's jobs
  on the server, with *Bring here*.
- Certificate pinning for `tls internal` isn't built: use a certificate the clients trust (Tailscale's `serve`, or a
  name with a public certificate), or plain HTTP on the lab's own network.
- Bonjour discovery (from 0.28.0): the server announces `_mister-plis._tcp` with its instance id; the client's *Lab
  server* page lists the servers that answer `hello` with that id (mister_plis/discovery.py). Elsewhere (a VPN,
  Tailscale, another network) the person types the address once.
- *Go back to the previous version* is automatic only (a new version that doesn't start); there is no menu item.
- Labels from a client that can't reach the server wait in its queue (from 0.31.0; before, they were refused) and
  print at the next sync; kept longer than 12 hours, they wait for the person's *Print* (a late print surprises). Each
  queued print has an id, and the server prints an id once (`<data>/sync/labels-printed.json`). The *Lab server* page
  lists the whole queue: jobs to run on the server, jobs to send, labels, the modules' changes (`GET /api/client/queue`).
- *Add to Time Machine* on a client (from 0.32.0): Time Machine is `on_client = "copy"` with a small client service
  (modules/timemachine/sync.py): the lab's projects and the kept jobs' ids come down; the addition (job, projects) goes
  up after the job and waits while the server doesn't have the finished job. Nothing of Time Machine is browsed on a
  client: no page, no link; tasks are chosen on the server.

**Built after the first version:** a client's changes made *during* a sync stay in sight (put again on the server's new
copy until the server has them); the client app notifies when jobs that ran on the server have come back.

**Left to do:** phase 6 (a cloud folder, §7: after the university's rules are checked, C9); signing the apps
(optional); certificate pinning and Bonjour (above); **feedback from a client** (0.37.0 hides the Feedback button and
page on a client: sending it through the sync is not built); **renaming or deleting a job synced both ways** (a rename
on the server reaches the client; a rename on the client, and deleting a job on either side, don't travel); the shell's
tray reading `conflicts` and `held` (mister-plis-client), and the shell setting `MISTER_PLIS_COMMIT_DATE`.