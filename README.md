# File Organizer

Copies, syncs, organizes, and optionally deduplicates your files — across
your computer, cloud drives, and Android phone.

> **⚠️ WARNING — USE AT YOUR OWN RISK**
>
> This tool copies, synchronizes, and can DELETE files across your system.
> - Always keep current backups.
> - Start in **test mode** and review the logs before real runs.
> - Review your config carefully — folder sync and deduplication can
>   delete real files when misconfigured.
> - No warranty is provided.

---

## 📦 Download — no Python needed

Installers for macOS and Windows are built automatically for every
release and attached to the latest
[GitHub Release](https://github.com/pdxrod/file_organizer/releases/latest):

| Platform | Download | Install |
|----------|----------|---------|
| **macOS — Apple Silicon** (M1/M2/M3/M4) | [file_organizer-mac-apple-silicon.zip](https://github.com/pdxrod/file_organizer/releases/latest/download/file_organizer-mac-apple-silicon.zip) | Unzip, then double-click **install.command**. Open a new Terminal and type `organize`. |
| **macOS — Intel** | [file_organizer-mac-intel.zip](https://github.com/pdxrod/file_organizer/releases/latest/download/file_organizer-mac-intel.zip) | Same as above. |
| **Windows** | [FileOrganizerSetup.exe](https://github.com/pdxrod/file_organizer/releases/latest/download/FileOrganizerSetup.exe) | Run it and click through (per-user, no admin). Open a new PowerShell/CMD window and type `organize`. |

**Linux**: clone this repo and run `./organize` (Python 3 + `pip install pyyaml`).

The first `organize` run walks you through the settings with a guided
editor — no YAML editing needed.

First-time notes:

- **macOS**: the installers are unsigned, so macOS may say a file
  *"cannot be opened because the developer cannot be verified"* —
  right-click it in Finder → **Open** → **Open**. (The installer removes
  the quarantine flag from the files it installs, so `organize` itself
  runs without prompts.)
- **Windows**: if SmartScreen warns, click **More info → Run anyway**.
- **rsync** is required for folder sync (`brew install rsync` on macOS;
  MSYS2 or cwRsync on Windows). **adb** is only needed for phone sync
  over USB.

---

## What it does

| Capability | What happens |
|------------|--------------|
| **Organize** | Scans folders and builds a tree of **soft links** under the `organized` folder — inside the `file_organizer` folder by default, anywhere you like via `output_base` — grouped by type, year, and content categories. Original files stay where they are. |
| **Folder sync** | Bidirectionally or one-way synchronizes folder pairs (e.g. computer ↔ Proton Drive, computer → external disk) with `rsync`. |
| **Phone sync** | Copies new files from your Android phone onto your computer (USB) and to the cloud. New files are always copied immediately. |
| **Deduplication** | Optionally finds and removes duplicate real files by content hash. |
| **Auto Git** | Optionally runs `git init` in development folders that don't have one yet. |

The computer program runs on **macOS, Linux, and Windows** (rsync required for
folder sync). The phone program runs on **Android via Termux**, or on macOS.

---

## One program: `organize`

The **only program you run is `./organize`** at the top of this folder
(item 12). It detects whether it is on a phone or a computer and does the
right thing; everything else lives in `src/`. Run it with no arguments 
and it tells you what it does and which commands to use: `./organize`

```bash
./organize              # prints what it does + the commands for THIS device
                        # (if the device's config is missing or invalid, it
                        # opens the guided config editor instead — see 'config' below)

# Every platform
./organize auto         # production scan — just works
./organize test         # dry-run scan (safe) — changes nothing
./organize start        # run in the background
./organize stop         # stop the background program
./organize restart      # stop, wait, start again
./organize status       # is it running?
./organize version      # print the version number
./organize log          # follow the log file (q to stop)
./organize setup        # first-time setup (config + will-it-work report)

# Computer
./organize config       # change config.yaml section by section — a guided
                        # editor, no text editor or YAML knowledge needed.
                        # Enter keeps a value, e edits (a drive's name AND
                        # folder), x quits without saving, s saves and quits
                        # (on a phone the same editor edits phone_sync_config.yaml)
./organize scan         # one production run
./organize full         # EVERYTHING (see below)
./organize sync         # sync folders only
./organize dedupe       # remove duplicate files only
./organize cleanup      # remove broken/stale symlinks
./organize clean        # wipe the organized folder + log, fresh scan
./organize git          # plan: which folders would get 'git init'
./organize git-real     # run auto-git for real
./organize route        # PLAN where files go (by name + content)
./organize route-real   # actually move files into place
./organize route-undo   # put the last moved files back
./organize rename       # plan: content-based names + '(1)' copy-name tidy
./organize rename-real  # actually rename them
./organize gui          # desktop app
./organize web          # web UI
./organize update       # plan an update: git pull + config lockdown +
                        # flood-junk sweep (dry run, nothing changes)
./organize update-real  # do it — quarantines the junk
./organize pull         # pull phone files over USB (adb)
./organize push         # push to the phone over USB
./organize list         # list connected phones

# Phone
./organize scan         # one production scan (alias: scan-once)
./organize stats        # sync database statistics
./organize find-cloud-drives  # locate your cloud drive folders
./organize make-config  # create phone_sync_config.yaml
./organize update       # plan: git pull + sweep flood junk out of
                        # file_organizer_staging (dry run)
./organize update-real  # do it
./organize rename       # rename held files, one by one (d deletes, x stops)
```

The old names `src/manage_organizer.sh` and `src/manage_phone.sh` still work
— they are now thin forwards to `organize`. So is
`tools/organizer-update.sh`: it just runs `./organize update`.

Flags and commands are case-insensitive and dashes are optional —
`organize auto`, `organize AUTO`, `organize --auto`, `organize -Auto` and
`organize update-real --apply` all mean the same things.

---

## One config file for everything

Everything is configured from a single template: **`config_template.yaml`**,
which has two sections:

```
config_template.yaml
├── computer:   settings for the computer program
└── phone:      settings for the phone program (phone_sync)
```

- On the **computer**, `config.yaml` is created automatically from the
  `computer:` section the first time you run the program.
- On the **phone**, `phone_sync_config.yaml` is created automatically from
  the `phone:` section the first time you run `phone_sync`.
- The template uses placeholder paths like `/Users/janedoe` and
  `/Volumes/YourExternalDrive`. If you run the program with an unedited
  config, it **reports every placeholder or missing path loudly and keeps
  running** — those paths are skipped, so nothing is copied from them. It
  will not silently do nothing: the warnings tell you exactly what to
  edit.

### Editing a config file

On the computer, you don't have to edit `config.yaml` by hand — the
guided editor is the easy way:

```bash
./organize config
```

It walks you through every setting in plain words — drives, folders to
scan, sync pairs, one-way backups, the organized folder, feature toggles,
routing, phone pull, excluded names. At any prompt:

- **Enter** keeps the current value
- **e** edits it (for a drive: its name AND its folder)
- **x** quits without saving anything
- **s** saves everything entered so far and exits

The editor never writes a broken file: the result is validated first and
swapped in only if it loads, so your previous `config.yaml` survives any
failure. It writes spaces, never tabs, and placeholder paths like
`janedoe` or `YourExternalDrive` are fixed by editing the drive/folder
values there. The editor also opens automatically when you run plain
`./organize` with a missing or invalid `config.yaml`.

On the phone, the SAME editor edits `phone_sync_config.yaml` the same
way — source folders, the collection folder, cloud sync, the free-space
guard, rename rules, scan timing, filters and
exclusions. It needs no PyYAML: it writes the flat YAML subset the
phone daemon's built-in parser reads, so it works on Termux as-is.
It also opens automatically when plain `./organize` finds the phone
config missing or invalid. `./organize make-config` still just creates
the file from the template with no questions.

Prefer a text editor? Both files are ordinary YAML, so if you know YAML
you can edit them directly: `config.yaml` with **TextEdit** (macOS),
**Notepad** (Windows) or any plain-text editor, and
`phone_sync_config.yaml` with **nano** on the phone. Two rules: use
SPACES for indentation, never tabs, and replace the placeholder paths
(`janedoe`, `YourExternalDrive`) with your real ones. The programs check
the result and tell you plainly when something is wrong.

---

## Quick start — macOS or Linux

```bash
cd /path/to/file_organizer

# 1. First run: this creates config.yaml from the template and prints a
#    "Will it work?" report telling you which paths exist and which
#    placeholders you must edit.
./organize test

# 2. Fix the placeholder paths with the guided editor, then test again.
./organize config
./organize test

# 3. When the test looks right, run for real (one cycle):
./organize test-real

# 4. Or run continuously in the background:
./organize start
```

Watch what it does:

```bash
./organize log        # tail the log (in the file_organizer folder: .file_organizer.log)
./organize status     # is it running?
./organize stop       # stop the background process
```

## Quick start — Windows

1. Install **Python 3.9+**, and **rsync** (e.g. via WSL, Git for Windows, or
   Cygwin).
2. Open a terminal in the `file_organizer` folder and run:

   ```
   py organize scan-once
   ```

   (or `py -m file_organizer scan-once` from inside `src\`)

3. This creates `config.yaml` and prints the "Will it work?" report. Fix
   the placeholder paths with the guided editor (`py organize config`),
   then run the command again.
4. Symlinks in the `organized` folder require Administrator rights or
   Windows Developer Mode.

## Quick start — Android (Termux)

1. Install **Termux** from F-Droid (not the Play Store version).
2. In Termux:

   ```bash
   termux-setup-storage
   pkg install python rsync
   ```

3. Get the files onto the phone (pick one):

   ```bash
   # From a computer over USB — the whole program is 3 things:
   # organize, src/, and config_template.yaml
   adb push organize config_template.yaml /sdcard/Download/
   adb push src /sdcard/Download/file_organizer_src/
   # then, in Termux:
   mkdir -p ~/file_organizer/src
   cp ~/storage/shared/Download/organize ~/file_organizer/
   cp ~/storage/shared/Download/config_template.yaml ~/file_organizer/
   cp -r ~/storage/shared/Download/file_organizer_src/file_organizer ~/file_organizer/src/

   # Or directly on the phone:
   pkg install git
   git clone https://github.com/janedoe/file_organizer.git
   ```

4. First run — creates `phone_sync_config.yaml` from the template's
   `phone:` section and prints a "Will it work?" report:

   ```bash
   cd ~/file_organizer
   ./organize make-config
   ```

5. Change the settings with the guided editor (no text editor needed):

   ```bash
   ./organize config
   ```

6. Test without copying anything:

   ```bash
   ./organize test
   ```

7. Run continuously:

   ```bash
   ./organize start
   ```

> On Samsung phones, a Termux session that stays in the foreground survives
> best. See the note in the Android section below.

---

## How the phone ↔ computer flow works

```
Phone (Termux)                         Computer                        Cloud
┌───────────────────────┐   ┌───────────────────────────┐   ┌──────────────────┐
│ phone_sync            │   │ file_organizer            │   │ Proton Drive /   │
│                       │   │                           │   │ Google Drive     │
│ DCIM/Camera ──────────┼──►│ MAIN_DRIVE/Pictures…     │──►│ misc/…           │
│ DCIM/Screenshots      │   │ MAIN_DRIVE/Music, misc    │   │                  │
│ Pictures ─────────────┤   │         │                 │   │                  │
│ Documents ────────────┤   │         ▼                 │   │                  │
│ Download ─────────────┤   │ organized (soft links)    │   │                  │
└───────────────────────┘   └───────────────────────────┘   └──────────────────┘
```

1. On the phone, `./organize auto` scans the folders you configured,
   skips junk, and copies new files into
   `/storage/emulated/0/file_organizer_staging` (keeping their folder
   structure, e.g. `DCIM/Camera/IMG_001.jpg`).
2. On the computer, `./organize auto` (or `./organize pull` for just the
   files) fetches them over USB or wireless ADB and maps each subfolder
   to a computer folder: a `staging_map:` override first, then a
   same-named folder under MAIN_DRIVE (e.g. the phone's `Music` folder →
   `MAIN_DRIVE/Music`), then `MAIN_DRIVE/misc` (created on demand) for
   anything it can't place. With `phone_pull.auto_pull: true` (the
   default), every production `./organize auto` cycle does this pull
   automatically when a phone is connected — FIRST, before anything
   else, so the pulled files are organized and synced in that same cycle
   — no separate command needed.
3. The computer's sync pairs then mirror those folders to Proton Drive,
   Google Drive, or an external disk.
4. `./organize push` copies files from the cloud back to the phone.

Deleting a photo on the phone removes its saved copy on the next
cleanup.

---

## Everyday commands — computer

```bash
./organize {command}
```

| Command | What it does |
|---------|--------------|
| `start` | Keep it running in the background |
| `stop` / `restart` / `status` | Control the background program |
| `log` | Follow the log (q to stop) |
| `test` | **Guided end-to-end test** — walks the whole phone → computer → cloud pipeline, telling you what to do next |
| `full` | **The one command that does everything** (that's switched ON in config.yaml) — collects the files your phone has ready when a phone is plugged in, then sort, links, sync, auto-git, dedup, routing, naming + tidy, misc sweep |
| `sanity` | A safe dry run — shows what WOULD happen, changes nothing |
| `scan` | One production run |
| `sync` | Sync folders only |
| `dedupe` | Remove duplicate files |
| `clean` | Fresh start — wipe the `organized` folder and the log |
| `cleanup` | Clear out broken shortcuts in `organized` |
| `git` / `git-real` | Plan / run auto-git (init + first commit per folder) |
| `route` / `route-real` | Plan / move new files into their buckets (politics, pictures, videos, documents…) |
| `route-undo` | Put the last routed files back |
| `rename` / `rename-real` | Plan / give files sensible names: reads their content, and tidies up `photo (1).png`-style copy names |
| `tidy` / `tidy-real` | Plan / do the full tidy-up: content names, year folders, folder tidy, misc sweep |
| `gui` / `web` | Desktop app / web page |
| `pull` / `push` / `list` | Phone ↔ computer over USB (adb) |
| `config` | Change your settings, step by step — no text editor needed |
| `setup` | First-time setup (config + will-it-work report) |
| `version` | Print the version number |

One rule to remember: any command that CHANGES things has a twin ending
in `-real`. Run the plain command first to see the plan; add `-real`
when you're happy with it. Old command names (`git-preview`,
`git-init`, `rename-by-content`, `collapse-renames`) still work.

### When things get renamed

`rename` gives files names that say what they are, and it only touches
files whose current names look machine-made (`4665.jpg`, `latest_16.txt`,
`IMG-20240219-WA0000`…). Files you named yourself are never touched.
Images are read with OCR; when no text is found and AI naming is on
(`router.deepseek.ai_names`), the scene is described from its visual
labels. Text files are summarised the same way. A date found in the
content ("Oct 6, 2025") becomes a `20251006-` prefix, and the year-sort
step then files it under the right year folder.

The desktop GUI (`./organize gui`) needs Tk 8.6+ — Apple's bundled
python3 has Tk 8.5, which draws an empty black window on modern macOS.
`organize gui` automatically launches with a newer python3 (e.g.
Homebrew's python-tk@3.x) when one is installed; if none is found it
tells you how to install it:

```bash
brew install python-tk@3.14
```

### Web UI (`./organize web`)

A small web page served on your computer, made for opening from a phone
or tablet on the same Wi-Fi network. It shows the `organized` folder's
categories and links, and has a Run Scan button to trigger one
production cycle. It runs on port 5000:

```bash
./organize web
```

The server prints the addresses to open — use the `this computer` one
in a browser on the computer, the `phone/tablet` one from other devices
on the same network. (Addresses like `utun` or VPN tunnels are not
reachable from a browser — opening one just hangs.)

`organize web` needs flask and launches with a python3 that has it,
installing guidance included:

```bash
brew install python@3.14 && python3.14 -m pip install flask
```

If port 5000 is taken (macOS AirPlay Receiver often claims it), the
server prints how to free it or pick another port.

## Everyday commands — phone

```bash
./organize {command}
```

| Command | What it does |
|---------|--------------|
| `start` / `stop` / `restart` / `status` | Control phone sync |
| `log` | Tail the log |
| `stats` | Show the sync database statistics |
| `test` | Guided end-to-end test — phone half: creates the test files, walks the renames, runs the scan, sends you back to the computer |
| `sanity` | Single **dry-run** scan — no files copied |
| `scan` (alias `auto`) | Single production scan |
| `find-cloud-drives` | Locate your cloud drive folders (Proton Drive, Google Drive, Dropbox, …) |
| `config` | Guided editor for phone_sync_config.yaml — same conversation as on the computer (Enter keeps, `e` edits, `x` quits without saving, `s` saves and quits) |
| `make-config` | Create phone_sync_config.yaml from the template (no questions) |
| `rename` | Rename held app-generated files one by one (`name: X new name (d for delete, x for stop): ` — Enter keeps, `d` deletes, `x` stops the walk; a date in the name is prefilled as `YYYYMMDD-`) |
| `setup` | First-time setup wizard |
| `version` | Print the version number |

## Phone ↔ computer over USB (`organize pull`)

```bash
./organize pull                    # phone → computer (all phones)
./organize push                    # cloud → phone
./organize list                    # connected devices and stats
./organize pull device ID          # one specific phone
./organize pull dry-run            # show what would transfer
```

`./organize auto` already pulls automatically when a phone is connected
(`phone_pull.auto_pull: true` — the default); the commands above are for
manual or one-off use.

(These forward to `src/phone_pull.sh`; you can still call that directly.)
All paths come from the `phone_pull:` section of `config.yaml`. On macOS,
install ADB with `brew install android-platform-tools` and enable USB
Debugging in the phone's Developer Options.

### If the phone shows `unauthorized` (USB debugging)

`unauthorized` means USB debugging is OFF on the phone, or the phone's
"Allow USB debugging?" prompt was not accepted. `./organize auto` and
`./organize pull` detect this and print these steps:

1. Phone: **Settings → About phone → tap "Build number" 7 times**
   (unlocks Developer options).
2. Phone: **Settings → Developer options → turn ON "USB debugging"**.
3. Reconnect the USB cable and accept the **"Allow USB debugging?"**
   prompt on the phone (tick **"Always allow from this computer"**).
4. Run `./organize list` — the phone must show `device`, not
   `unauthorized` or `offline`.

Phones with USB debugging off warn about it themselves: `organize auto`
on the phone checks the setting and prints the same steps.

---

## Test mode

`./organize sanity` runs a full **dry-run** cycle against the folders in
your `config.yaml` — it scans, plans the link tree and the syncs, and
changes nothing, so you can see exactly what the program would do before
you let it near your real files. (On the phone, `./organize sanity` is the
same dry-run scan.)

`./organize test` (on both devices) is different: the **guided end-to-end
test** — one command that walks the whole phone → computer → cloud
pipeline, always telling you what to do next and waiting for Enter.
Details in the next section.

A scripted walkthrough of the whole phone → computer → cloud pipeline is
below: **End-to-end test plan**.

---

## End-to-end test plan — phone → computer → cloud

One command runs the whole thing: **`./organize test`**.

- On the COMPUTER it stops the daemon, creates a few SMALL test files in
  throwaway folders on this computer and on a second folder (a cloud or
  external folder when one is configured), hands over to the phone, runs
  one full cycle against those folders only, checks the results, and
  clears the test files away. Your own files are never moved or deleted,
  and your big folders (Music, dev, ...) are never touched — the whole
  run takes minutes.
- On the PHONE (run it there when the computer says "PHONE TIME") it
  creates the phone test files, walks you through the renames, copies the
  files which are ready onto the computer, and sends you back to it.
- Every step is announced first and waits for Enter, so you always know
  what is happening and what to do next.

### What it proves

With a handful of small files, `./organize test` checks that:

- sync works BOTH ways: each side's test file reaches the other side,
  and a tiny project crosses over WITHOUT its `.git` folder;
- one-way sync copies its source files into the target;
- the phone's files are pulled, and held (app-generated) files
  are NOT;
- the router reroutes a test file out of the downloads folder;
- the second folder (cloud or external) can really be read and written;
  a missing external drive (a starter path like
  `/Volumes/YourExternalDrive`) is simply reported as missing.

### The phone half (run it when the computer says "PHONE TIME")

On the phone, open Termux and `cd` into the `file_organizer` folder:

```bash
git pull
./organize test
```

It creates six files: three ready to copy (`20261111_celtic.png`,
`20261111_phone_notes.txt`, `20261111_phone_download.txt`) and three held
app-generated ones (`Screenshot_20261114_666_X.jpg`,
`Screenshot_20261114_777_X.jpg`, `IMG_20261114_153021.jpg`), then walks
you through the renames:

- `Screenshot_20261114_666_X.jpg` → clear the pre-filled date and type
  `2026114_foo_baz.jpg`
- `Screenshot_20261114_777_X.jpg` → press **Enter** (keep it)
- `IMG_20261114_153021.jpg` → press **Enter** (keep it)

Fresh files are copied immediately — there is no grace period.
`ls file_organizer_test_staging/DCIM/Screenshots` should show your
renamed file and none of the held ones (no 777_X, no 666_X).

### The computer half finishes

Back on the computer (phone still plugged in, USB debugging ON), press
Enter: one full cycle runs against the small test folders, the checks
print PASS/FAIL, the test files are cleared away, and the report points
at `./organize auto` and `./organize start` for everyday use.

---

## One command: everything — `./organize full`

`./organize test` proves the pipeline with throwaway files. For the real
thing, one command does it all:

```bash
./organize full
```

(`full` means full: everything below, in order — but only the parts
switched ON in config.yaml; e.g. with `auto_git: false` it never touches
git.) It walks the whole production pipeline with one Enter-pause per
stage:

1. **Phone files** — when a phone is plugged in (USB debugging ON,
   showing `device` in `./organize list`), it tells you to run on the
   phone, in Termux:

   ```bash
   cd ~/file_organizer
   ./organize full      # the phone's half: rename held files one by
                        # one, make the ready ones ready for the
                        # computer, then send you back here
   ```

   Then you come back to the computer and press Enter. No phone
   connected? It says so, skips the phone files, and runs the computer
   half anyway.

2. **`./organize auto`** — collects the files your phone has ready,
   builds the
   `organized` link tree, syncs your drive pairs, runs auto-git, and
   removes duplicates (including `photo (1).png` copy clutter).

3. **`./organize route-real`** — moves files into their category and
   year folders (changed your mind? `./organize route-undo`).

4. **`./organize tidy-real`** — gives machine-named files sensible
   names, sorts dated files into year subfolders, tidies folders, and
   sweeps loose files into your misc folders.

A background daemon is stopped for the run and started again afterwards.
Everything already done is skipped, so rerunning `full` is safe.

---

## What gets organized / synced — and what never does

The `organized` folder contains only **soft links** — your original files
stay put. It lives inside the `file_organizer` folder by default; set
`output_base` in `config.yaml` to put it anywhere else (item 15).
Links are grouped by file type, year, and meaningful content categories
(short common words like "ready" or "wrote" are filtered out; distinctive
words like "yugoslavia" become categories).

A shared never-copy list lives in the config (both sections). Highlights:

| Kind | Examples | What happens |
|------|----------|--------------|
| Version control | `.git`, `.hg`, `.svn` | Never synced — back these up with `git push` |
| Environments | `.venv`, `venv`, `node_modules` | Never synced — recreate from lock files |
| Build output | `__pycache__`, `dist`, `build`, `.gradle` | Never synced |
| Junk files | `.DS_Store`, `*.pyc`, `*.log`, `*.crypt14`, `.Spotlight-V100` | Never synced |
| Flood junk (hard-filtered) | `*.rst.txt` / `*.rst_1.txt` PyTorch-docs copies, `torch.*.html`, `FXE*.html`, `001207c29d34d15e_0` hash names, `(# Edit conflict 2026-11-19 AbC123x #)` stamps, `events*.jsonl`, `*.ldb`, `LOG*.old`, `*.database_uuid`, `.nomedia`, `.pull_list` | Never copied off the phone or into Proton Drive — `./organize update` sweeps them into quarantine (`MOVES.tsv` log, nothing deleted) |

These safety defaults are always in force — your config can only **add** to
them, never remove them.

## Configuration reference

Everything is documented with comments inside `config_template.yaml`. The
highlights:

**`computer:` section**

| Key | Purpose |
|-----|---------|
| `drives` | Shortcuts like `MAIN_DRIVE`, `PROTON_DRIVE` used elsewhere |
| `sync_pairs` | Bidirectional folder pairs (newest file wins) |
| `one_way_pairs` | One-way pairs (source → target only) |
| `source_folders` / `organize_folders` | Folders scanned for dedup / the `organized` tree |
| `output_base` | Where the `organized` soft-link folder lives (default: inside this folder) |
| `exclude_patterns` | Never-copy list (always merged with the built-in defaults) |
| `scan_interval` | How often the background process runs (seconds) |
| `idle_backoff_factor` / `idle_backoff_max_multiplier` | Sleep longer when cycles change nothing |
| `enable_folder_sync`, `enable_duplicate_detection`, `auto_git` | Feature switches (safe defaults off where dangerous) |
| `dedupe_download_copies` | Auto-on: delete `foo_1`, `foo (1)`, `foo-1`, `foo (1) (1)` copies when an identical plain-named file exists, and rename trailing ` (N)` counters to `_N` before the extension (`foo.m4a (1)` → `foo_1.m4a`, different files kept) |
| `rsync_whole_file` / `rsync_io_timeout_seconds` | Whole-file transfers + stall guard for cloud drives (item 11) |
| `sync_quick_check` | Skip a sync direction when a fast walk shows the target already has every source file (same size/mode/mtime) |
| `rsync_binary` | Optional path to a GNU rsync binary (empty = auto-detect Homebrew rsync) |
| `sync_failure_cooldown_minutes` | A failed cloud sync is remembered and not retried for this long (0 = always retry) |
| `sync_lock_enabled` / `sync_lock_stale_minutes` | One-machine-at-a-time sync: the second machine skips a pair another device is syncing (stale locks are taken over) |
| `run_lock_enabled` / `run_lock_dir` / `run_lock_stale_minutes` | ONE organizer at a time across machines: the second computer backs out of its whole run while another is mid-run (heartbeat + stale takeover) |
| `sync_chunk_subfolders` | Pairs with more subfolders than this are synced one subfolder at a time |
| `phone_pull` | Where phone files land and where push mode reads from |

**`phone:` section**

| Key | Purpose |
|-----|---------|
| `source_directories` | Folders on the phone to monitor. Default: DCIM, Documents, Download, and the common picture-app folders under Pictures (WhatsApp, LINE, Messenger, Twitter, X, PhotosEditor, Instagram, Facebook, Snapchat, Telegram, Signal, Reddit, TikTok, Discord, PicsArt) — listed explicitly so an unlisted Pictures subfolder like a banking app's is never scanned |
| `target_directory` | Where the phone puts files for the computer to collect (`/storage/emulated/0/file_organizer_staging`) |
| `scan_interval_seconds` | How often to check for new files |
| `include_extensions` / `exclude_extensions` | Extension filters |
| `exclude_patterns` / `exclude_folder_names` | Never-copy lists (merged with defaults) |
| `cloud_drive_paths` | Where `find-cloud-drives` looks (any cloud app — Proton, Google, Dropbox, …) |
| `sync_cloud_drives` | Copy new files into every cloud drive found on the phone (into a `file_organizer` subfolder) — on by default |
| `min_free_space_mb` | Free-space guard — the daemon stops copying when the target has less than this |
| `hold_app_generated_names` | Hold `Screenshot_…`, `YYYYMMDD_HHMMSS.jpg` etc. until renamed — rename them with `./organize rename` (item 13) |
| `normalise_leading_dates` | `2026-09-23-party.jpg` → `20260923-party.jpg` on the copy (item 13) |

## Safety checklist before real runs

- [ ] You have current backups of anything important.
- [ ] You ran a dry-run (`test`) and reviewed the output.
- [ ] `config.yaml` has your real paths — no `janedoe` placeholders — and no TABs.
- [ ] Dedup is off, or you understand it deletes **real files** under `source_folders`.
- [ ] You know how to watch the log and stop the process.

If anything is unclear, stay in test mode.

## Running organize on two computers at once

Running `organize` on two computers at the same time used to mean both
machines reading and writing the same cloud drive at once — the classic
way to fight over cloud files. You no longer need to remember "only one
computer at a time":

- **One organizer at a time, across machines.** Before a real run, the
  organizer writes a tiny `.file_organizer.run.lock` marker at the root
  of your shared cloud drive (auto-detected from the `drives:` section —
  e.g. `PROTON_DRIVE` — or set `run_lock_dir` to a shared folder). Every
  computer sees the same marker through the cloud.
- **The second machine backs out.** When computer B starts while A is
  mid-run, B sees the fresh lock, says so in the log, skips its whole
  cycle, and tries again on its next scheduled run. Nothing fights over
  the drive.
- **Crashes heal themselves.** The lock is refreshed (heartbeat) every
  30 seconds while a run is alive. If a machine crashes, the heartbeat
  stops and the other machine takes the lock over after
  `run_lock_stale_minutes` (default 15).
- **Test mode is exempt.** Dry-runs read but write nothing, so they run
  without the lock.

Settings: `run_lock_enabled`, `run_lock_dir`, `run_lock_stale_minutes`.

## Platform support

| Platform | Status |
|----------|--------|
| macOS | Full support (primary platform) |
| Linux | Full support |
| Windows | Supported (symlinks need Developer Mode; rsync via WSL) |
| Android | Supported via Termux (phone sync) |
| iOS | Not planned |

---

License: MIT — see [LICENSE](LICENSE).
