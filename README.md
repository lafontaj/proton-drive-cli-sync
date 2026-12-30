🇬🇧 English | 🇫🇷 [Français](README_fr.md)

# Proton Drive sync via the official CLI (Linux)

> **Updating to the two-way version: read this if you have adapted the application.**
> This version changes the internal mechanics. If you use the application as it is, there is nothing to do: the update happens by itself, your mappings keep their state, and a window shows you what is new at the first start.
> One protection to know about: the **mass-deletion guard** refuses a pass that would send to the trash at least 20 items and more than half of one folder. A new installation starts with it on. An installation updated from an earlier version keeps it as it was, off unless you had turned it on, until you change it in ⚙ Configuration.
> However, read "[Updating from an earlier version](#updating-from-an-earlier-version)" before updating if you have modified the code, if a script of yours reads or writes the cache file (`~/.proton-drive-sync/cache/*.cache`), or if several accounts share a NAS. The cache leaves that file for the sync database. Going back to an earlier version remains possible with `--export-cache-json`.

**Two modes, chosen for each mapping.**

- **Upload** (the default): one-way backup. The software pushes your local
  folders **to** Proton Drive, and nothing else: it downloads nothing and does
  not reconcile the two sides. Anything changed directly on Proton Drive is not
  brought back to your machine, and will be overwritten on the next run if the
  local file has changed.
- **Two-way** (folders only, **experimental**): sync in both directions. A
  change made on one side is carried to the other. Changes made on Proton are
  found by the **events probe**, a small program installed in addition to the
  CLI. Without it, two-way mappings stay paused, and upload works as before.

> **To start the application:** `python3 proton_mapping_editor.py`
>
> This is the **only** script you run: it opens the mappings editor, from which
> everything is driven (sync, priming, scheduling, real-time, configuration). The
> other `.py` files in the folder are internal modules — the engine, the watchers,
> the service managers — called by the application, never directly by you.
>
> On the first launch, the **setup assistant** opens and takes you, step by step and
> checking each one, to a system that only waits for your mappings: CLI, Proton
> sign-in, the events probe, an optional NAS (with the two commands to run on the
> NAS), scheduling and real time. It opens again later from the editor's "Setup assistant…" button.

This document has two parts. The first says what the application does, how to
install it and how to use it. The second, the [technical guide](#part-2--technical-guide),
describes how it works inside, for anyone who wants to understand it, adapt it or
contribute to it.

---

# Part 1 — Overview

## Screenshots

The mappings editor — the main window: folders to sync, per-mapping exclusions, the shared output pane, and the run controls. A two-way mapping shows `Folder ⇄` in the *Type* column.

![Mappings editor](docs/images/mappings-editor.png)

The *Tracking* column says, for an upload folder mapping, whether the events probe follows its Proton side: ✅ every folder of the mapping has been read since the event stream has been followed, so a change made on Proton will be seen; ⏳ some folders are still to be checked; — not followed (a single-file or two-way mapping, or no probe). This is a state, not an alert. A row with a highlighted background has changes made on Proton by something else than this application: *🔎 Changes on Proton…* lists them.

The bottom of the window separates two kinds of action, because they do not obey the same options:

- **Cache** — *Prime cache* and *Reset mapping*. These are **always real passes**, driven by each mapping's own settings; the *Test (dry-run)* option does **not** apply to them, because the cache can only be armed by a real sync. The box has its own *Stop* button.
- **Manual sync** — *Run sync*, together with the options that affect only it: *Test (dry-run)*, *Propagate deletions*, and the advanced options.

The output pane is shared by both, which is why its view controls (*Errors only*, *Clear output*) sit with the output itself.

The mapping dialog. *Sync mode* chooses between *Upload* and *Two-way* (folders only); with *Two-way*, deletion propagation works both ways.

![Mapping dialog in two-way mode](docs/images/edit-mapping-twoway.png)

*🔎 Changes on Proton…* — for an upload mapping: what was added, modified, renamed or removed on Proton by something else than this application. The next pass puts Proton back in line with the files here. *Folders not verified* counts the folders not read again since the event stream has been followed; *🔍 Check these folders* reads them all once, after which the mapping shows ✅ in *Tracking*.

![Changes on Proton](docs/images/changes-on-proton.png)

Saving an upload mapping with deletion whose Proton folder already holds something: the editor reads that folder once and lists what the first pass would send to the Proton trash, then the subfolders that exist on both sides, whose content was not checked. Three choices: *Enable anyway*, *Save without deletion*, *Back*.

![Content already on Proton](docs/images/content-already-on-proton.png)

The setup assistant's *Events probe* step: install the probe, sign it in, and check that it is the expected version, signed in to the same account as the CLI.

![Setup assistant, events probe step](docs/images/assistant-probe.png)

The real-time window: daemon state, delays, NAS status, and the live event log.

![Real-time window](docs/images/real-time.png)

The schedule window (the systemd timer):

![Schedule window](docs/images/schedule.png)

The configuration dialog — the settings file in use, the Proton account (the CLI and the events probe each have their own session), CLI path and upload settings, the mass-deletion guard, interface language, NAS settings, file extensions, system tray, and the application launcher (applications menu and/or desktop shortcut, opening the editor empty or on the current mappings file):

![Configuration dialog](docs/images/configuration.png)

---

---

## What the application does

**The starting point: the official CLI.** Proton publishes an official command-line
tool for Proton Drive (`proton-drive`), available on Linux, macOS and Windows. It is
**not** a sync engine: it is a tool for single operations (upload, list, create a
folder, move to the trash), meant to be called from scripts. Proton is preparing an
official Linux client, first as a headless daemon; it is not available yet.

**What the application adds.** A Python engine (`proton_sync.py`) decides what to
upload by comparing each file with its copy on Proton, as `robocopy /MIR` would:
only new or modified files are sent, and a local cache avoids reading Proton again
for folders that have not changed. Around this engine:

- **A graphical interface** (`proton_mapping_editor.py`) to describe the folders to
  sync (the *mappings*), run passes, and set everything else. Every option has its
  checkbox or field, with help in plain language: nothing requires editing a file by
  hand.
- **Mirroring, chosen per mapping.** By default a mapping is additive: nothing is
  ever deleted on Proton. When allowed, it carries local deletions to the Proton
  trash, behind several guards (a live network mount, arrival folders shared
  between mappings, mass deletion).
- **Real time.** inotify watchers spot a change as it happens, and the engine
  handles only the folder concerned, within a few tens of seconds.
- **Scheduling.** A systemd timer runs a full pass, which is the safety net behind
  real time.
- **An optional NAS.** Folders can be on the computer or on a NAS mounted over NFS.
  A watcher then runs on the NAS to see what is written there directly. Without a
  NAS, the application runs in *local-only mode*; an unreachable NAS only suspends
  its own mappings.
- **The events probe**, described below, and with it the **two-way mode**.
- **A system tray icon**, which flags what needs your attention: an expired Proton
  session, an unreadable folder, NAS scripts to update.
- **Code updates without a manual restart**: the programs on the computer restart
  on the new files by themselves.
- **Six languages**: English, French, German, Spanish, Italian and Portuguese.

**The events probe.** For each account, Proton keeps an event stream: the list of
what was created, modified, moved or removed on the Drive. The CLI uses it to keep
its own cache, but exposes it through no command. The probe (`proton-sync-events`)
is a small program built from the official sources of the Proton Drive SDK — the
very sources of the CLI — that reads this stream. It is read-only on the Drive and
has its own session, separate from the CLI's. This repository builds and publishes
it, and the application installs it in one click. It brings:

- **the two-way mode**: knowing what changed on Proton without reading the whole
  Drive on every pass, which would make syncing in both directions far too slow;
- **for upload mappings**, a report of what was changed on Proton by something else
  than the application (the web interface, a phone), which the next pass puts back
  in line with the files here;
- **detection of a Proton folder that is gone, trashed or moved**, which stops the
  mapping concerned instead of silently uploading everything again.

Without the probe, upload works as before; only the two-way mode and these reports
are missing.

---

## Installation

### Requirements

- **Linux** with a graphical session and a secret keyring
  (`org.freedesktop.secrets`: the GNOME keyring, active by default on Linux Mint,
  Ubuntu and most desktops). The CLI and the probe keep their sessions there.
- **Python 3** with Tkinter (`python3-tk`).
- **`pyinotify`** (`sudo apt install python3-pyinotify`) on every machine that
  watches folders, for real time.
- For the system tray icon: `python3-gi` and `gir1.2-xapp-1.0`, already present on
  Linux Mint.

Download the application folder, put it wherever you like, and run
`python3 proton_mapping_editor.py`. The setup assistant takes care of the rest; the
sections below say what it does and how to do it by hand.

### The Proton Drive CLI

**Official download**: <https://proton.me/download/drive/cli/index.html>

**Tested CLI version: 0.9.0.** The CLI's behavior changes from one version to the
next, and only this one has been validated. The application checks the installed
version at startup and warns if it differs (older *or* newer), offering to quit so
you can install the tested version. The engine, which also runs unattended from the
timers, only logs a warning line and never interrupts a pass.

The application looks for the binary in this order:

1. the `PROTON_DRIVE_CLI` environment variable, if it is set;
2. the "Path to the proton-drive binary" field in ⚙ Configuration;
3. `<application folder>/proton-drive`, if that file is executable;
4. the `proton-drive` command, if it is installed on the system (`PATH`).

The simplest is to put the binary next to the application. If you change its path
after installing scheduling or real time, run "💾 Install / Update" again: the
systemd units embed the path when they are created.

**Replacing the CLI binary.** Linux refuses to overwrite an executable that is in
use (`Text file busy`), and the engine may well be in the middle of a pass. Rename
the old binary instead of overwriting it — the rename succeeds even while it is in
use, running processes carry on with the old file, and the next launch picks up the
new one:

```bash
cd <application folder>
mv proton-drive proton-drive.old      # frees the name without disturbing anything
cp /path/to/the/new/proton-drive proton-drive
chmod +x proton-drive && ./proton-drive --version
```

Keeping the old binary also gives you an immediate rollback. The application
remembers the detected version together with the binary's fingerprint: a
replacement is picked up at the next launch, with nothing to invalidate.

### The events probe

It installs in three ways, which do the same thing: the editor's
*⬇ Install the events probe* button (shown on the probe's line when it is missing or
not the expected version), the setup assistant's *Events probe* step, or from a
terminal:

```bash
python3 proton_sync.py --install-probe
```

The installation downloads the probe this version of the code expects, checks its
SHA-256 fingerprint and its version, and puts it next to the scripts, or in
`~/.local/bin` when that folder cannot be written (it says so when that folder is
not on the `PATH`). The previous probe is kept as `proton-sync-events.previous`;
nothing is replaced when a check fails. A pass says in one line when the installed
probe is not the version the code expects. How the probe is built is described in
`events-probe/README.md`.

After the installation, every upload folder mapping shows ⏳ in *Tracking*: an
ordinary pass never reads again a folder that has not changed locally. Run
*🔍 Check these folders* (in the *🔎 Changes on Proton…* window) once for each
mapping; it is a full read of its Proton side, about 4 s per folder.

### Signing in to Proton: the CLI and the probe

The CLI and the probe **each have their own session**, kept in the Linux user's
keyring: `ch.proton.drive/drive-sdk-cli` for the CLI,
`proton-drive-cli-sync/events-probe` for the probe. They are never shared: the CLI
renews its session without a lock between processes, and erases its keyring entry
on some refusals; two programs on the same session would end up signing each other
out.

Signing in goes **through the browser**, for both: no credentials pass through this
software (password and 2FA stay between the browser and Proton).

- **From the editor**, *🔑 Sign in to Proton* signs in the CLI, then the probe. An
  indicator says whether each session is valid; it updates at startup, when you
  come back to the window, and when a pass fails to authenticate.
- **The setup assistant** also checks that the probe is signed in **to the same
  Proton account as the CLI**.
- **From a terminal**:

  ```bash
  ./proton-drive auth login
  proton-sync-events auth login
  proton-sync-events auth status
  ```

**The keyring must be unlocked.** It only opens with the graphical session. While it
is locked:

- an engine pass stops at once with **exit code 2** and a clear message, without
  uploading anything or touching the cache; scheduling treats it as a success and
  tries again at the next trigger;
- the real-time consumer writes a "⏳ Proton unreachable — markers kept, no pass
  launched. …" line, keeps its markers and resumes on its own at login ("🔓 Session
  opened — starting the pass.");
- the probe cannot read the stream: two-way mappings are **paused** for that pass,
  with a line saying why, and tried again on the next pass. Nothing is lost: Proton's
  changes wait in the stream.

For unattended passes (at night, after a reboot), keep a graphical session open. A
keyring with an empty password unlocks without a session, but then leaves the
Proton sessions readable at rest: a choice to make knowingly.

**Two Proton accounts on one machine.** The CLI handles one account at a time per
Linux user, since its credentials are in that user's keyring. For two Proton
accounts, use **two Linux accounts**, each with its own graphical session and
keyring. The lock, the cache and the queues live in each user's home folder
(`~/.proton-drive-sync/`): both can run at the same time without getting in each
other's way.

### Running outside a session (linger)

Without *linger*, `systemd --user` services (scheduling and real time) stop at
logout. The real-time window shows its state and reminds you of the command, to run
once per user with administrator rights:

```bash
sudo loginctl enable-linger <user>
```

Linger keeps the services running, not the keyring: without an open session, passes
stop with code 2 as described above.

### The NAS

The NAS is optional: a fresh install starts in **local-only mode**. Tick "Use a
NAS" in ⚙ Configuration to enable it; the assistant then takes you to the shared
folder, the path correspondences, and the installation of the watcher on the NAS
(two commands it provides). The details are in `INSTALLATION-realtime.md`,
section 2.

---

## Use

### Mappings

A *mapping* links a local folder (or file) to a parent folder on Proton: the content
arrives in `<parent folder>/<source name>`. A user's mappings are kept in a JSON
file (for example `mappings-me.json`), which the editor opens, changes and saves;
one user can have several. For each mapping, the edit dialog sets:

- the **type**: a folder, synced recursively, or a single file (useful for a
  whitelist of sensitive files, such as encrypted containers);
- the **sync mode**: *Upload* or *Two-way* (folders only);
- **deletion**: whether the mapping may carry local deletions to the Proton trash;
- what happens to **previous versions**: to the trash, or kept with the file
  (Proton's version history);
- its own **exclusions**, on top of the global exclusions;
- the **source type** (local or NFS), detected and to be confirmed: it is used by
  the mount guard.

Names to exclude (trash folders, temporary files) are managed with the "Global
exclusions" and "Mapping exclusions" buttons. A catalogue of recommended patterns
per software is kept separately in `Temporary-files-exclusions.md`.

### Priming, then the "Ready" indicator

A new mapping must be **primed** once: *🌱 Prime cache* runs a full pass of the
selected mappings (all of them, with no selection), during which real time and
scheduling are paused and then restarted. Until a mapping is primed, real time
does not handle it: it leaves it to the scheduled pass.

The *Ready* column says where each mapping stands:

- **✅**: ready for real time;
- **✅✅**: ready, and its content has been checked by SHA1 (selecting the row shows
  the date in the status bar). An upload mapping gets it after its first pass, then
  after each "SHA1 check" pass; a two-way mapping as soon as it is primed, then
  after each full check;
- **⏳**: to be primed — never analysed or, for an upload mapping, its exclusions changed since;
- **♻**: its Proton folder is gone, trashed or moved; the status bar says what to
  do, and *♻ Reset mapping* recreates it from the files here;
- **—**: a single-file mapping, with no tree to analyse.

Two row colours flag what needs your attention: **yellow**, changes made on Proton
by something other than the application (*🔎 Changes on Proton…* lists them);
**pale red**, a mapping marked ♻, whose Proton folder is gone.

Changing an exclusion turns an upload mapping from ✅ back to ⏳: a reminder that it
must be primed again for the new exclusions to apply. Going back to the earlier
exclusions turns it ✅ again without running anything. A two-way mapping does not
need priming again (see below).

### Two-way mappings

A two-way mapping (folders only, **experimental**) keeps a local folder and its
Proton folder the same: what changes on one side is carried to the other. It needs
the events probe; without it, it is paused, losing nothing, and tried again at the
next pass.

- **The first pass** brings both sides together without deleting anything: what is
  on one side only is copied to the other. A file on both sides with different
  content is handled as a conflict.
- **Conflicts.** When a file changed on both sides, your file is kept and the Proton
  version is saved next to it, as "… (proton conflict)". Keep the version you want
  under the original name and delete the copy: the next pass sends your choice.
- **Deletions** follow the mapping's checkbox, both ways. What is deleted here goes
  to the Proton trash. What is deleted on Proton is deleted here, but only if the
  local file has not changed since the last sync; its version stays in the Proton
  trash. Without the checkbox, nothing is deleted: a file deleted here comes back
  from Proton.
- **Renames and moves** are carried to the other side, with no upload or download
  again.
- **Exclusions.** An excluded name is synced in neither direction. Its copy on
  Proton, if the application sent it there itself, goes to the Proton trash at the
  next pass with deletions; the "Keep already-uploaded files and folders on Proton
  once they are excluded" checkbox keeps it, for the mapping's own exclusions only.
  A change of exclusions is applied at the next pass, which lists the whole Proton
  side again; in real time, within a minute, without priming again.

The details are in the [technical guide](#two-way-mappings-sync_mappings).

### Running a sync by hand

*▶ Run sync* runs a pass on the selected mappings, or on all of them. Its options:

- **Test (dry-run)**: shows what would be done, without transferring anything;
- **Propagate deletions**: enables deletions for the mappings that allow them (see
  "[Deletions](#deletion-propagation---delete)");
- **SHA1 check** (under "Advanced options ▾"): compares the content of every file,
  without trusting the previous pass — the only way to catch a change that kept the
  size and the date. Slower: keep it for an occasional check, once a month for
  example. On a two-way mapping, it runs the full check, which priming already
  does;
- **Verbose** and **❗ Errors only**: two filters of the output pane, which apply to
  the lines to come. The log on disk always keeps everything.

When a pass is refused by the mass-deletion guard, the editor lists the folders
concerned and offers to run that pass again once, with the guard lifted for those
folders only.

### Scheduling

The "⏰ Schedule…" window installs the timer in one click ("💾 Install / Update")
and sets its frequency: daily, weekly (day and time) or hourly. With real time in
place, this pass is mostly a safety net and is often set to weekly.

**Deletions in the schedule.** The "Option B — propagate deletions in the schedule
(--delete)" checkbox decides whether the scheduled pass deletes:

- **unticked (Option A, additive)**: the scheduled pass uploads but never deletes.
  Deletions only go when you run a pass with *Propagate deletions*;
- **ticked (Option B, mirror)**: what is deleted locally goes to the Proton trash on
  the next pass, for each mapping that allows it and subject to the guards.

Start with Option A and run a few manual passes with deletion before moving to
Option B. This checkbox only governs the scheduled pass: in real time, each
mapping's own checkbox decides (see "Real time"). It is set separately for each
Linux user.

The "📜 Run history…" button shows the last scheduled pass, or the one of a chosen
day, with its result. Installation details, exit codes and the manual procedure are
in `INSTALLATION-systemd.md`.

### Real time

The "⚡ Real-time…" window installs and drives the two daemons on the computer (the
watcher and the consumer), sets the delays, pushes the mappings to the NAS and shows
the live log. A local change is handled after a waiting delay (60 s by default,
re-armed by each write): a folder being edited is only sent once the activity has
settled. The full installation, NAS included, is in `INSTALLATION-realtime.md`.

Real time never builds a large unknown tree: a folder that has not been analysed
yet is left to the scheduled pass, which is one of the reasons to keep a schedule
active.

**Deletions in real time.** Each mapping's deletion checkbox decides, and it alone:
the "Option B" checkbox of the Schedule only governs the scheduled pass. The
real-time journal shows "[with deletions]" for a mapping that allows them.

**The poll.** Every 30 s, real time also asks the events probe: a two-way mapping
receives what changed on Proton, and one whose exclusions changed is listed again.
The journal says each time a mapping is listed in full, and why.

### Configuration

The "⚙ Configuration…" dialog sets everything that varies from one installation to
another, each setting with its "?" help button. The full list of keys is in the
[technical guide](#settings-settingsjson). Changes apply the next time the
interface starts and the next time the daemons restart.

---

# Part 2 — Technical guide

This part describes how things work inside: file formats, the engine's decisions,
guards, command line. It is not needed to use the application.

## Architecture

```
mappings-<name>.json        <- folders to sync (one file per set of mappings)

proton_mapping_editor.py    <- Tkinter interface (editing, runs, scheduling, real time)
setup_wizard.py             <- setup assistant
proton_sync.py              <- engine (full passes, --subpath, command line)
twoway.py                   <- engine of the two-way mappings
twoway_events.py            <- reading the event stream through the probe, installing the probe
syncdb.py                   <- sync database (SQLite): two-way, tracking, local cache
local_cache.py              <- where the local cache lives; how the window reads it
mount_check.py              <- mount guard (required for deletions)
mapping_keys.py             <- mapping keys and overlaps (required for deletions)
config.py, paths.py, i18n.py <- settings, paths, translation
schedule_manager.py         <- systemd units of the schedule
code_update.py              <- restarting the programs after a code update
tray_indicator.py           <- system tray icon
proton-sync-events          <- the events probe (binary installed by the application)

# Real-time layer
local_watcher.py            <- inotify watcher of the sources (computer)
nas_watcher.py              <- inotify watcher of the NAS sources (runs on the NAS)
realtime_consumer.py        <- consumer: reads markers, waits, runs the engine
realtime_manager.py         <- daemons, settings, push to the NAS, queues
nas_selftest.py, nas_selftest_watcher.py <- NAS path-correspondence test
proton-nas-watch.service    <- the NAS service (built by the application, placed on the NAS)

~/.config/proton-drive-cli-sync/settings.json  <- settings
~/.proton-drive-sync/       <- data folder (created automatically, one per user)
    proton_sync.lock        <- lock
    cache/                  <- *.cache.pre-migration only: the old cache file, kept 30 days
    *.sync.sqlite           <- sync database (per mappings file), local cache included
    queue/                  <- real-time marker queue (local)
    realtime.conf           <- real-time settings, written by the interface
    status.json, health.json, last-run.json, failures.log
<NAS share>/proton-sync/    <- NAS side over NFS: scripts, config/ (pushed mappings), queue/<account>/
```

## Mappings file format

TWO accepted formats (backward compatibility):

**Old format** — plain list (still supported):

```json
[
  {
    "type": "folder",
    "source": "/media/nas1/Documents/Vers_Proton/Communs",
    "dest_parent": "/my-files"
  },
  {
    "type": "file",
    "source": "/media/nas1/Conteneurs/Veracrypt-e1",
    "dest_parent": "/my-files/Sauvegardes/Conteneurs"
  }
]
```

**New format** — object with optional exclusions:

```json
{
  "exclusions": {
    "names": [".caltrash", "trash", ".Trash-1000"],
    "patterns": ["*.tmp", "~*"]
  },
  "mappings": [
    {
      "type": "folder",
      "source": "/media/nas1/Documents/Vers_Proton/Communs",
      "dest_parent": "/my-files",
      "exclusions": { "names": [".specific-to-this-mapping"] },
      "allow_delete": true,
      "delete_mode": "trash",
      "source_kind": "nfs"
    }
  ]
}
```

Other top-level keys, written by a newer version of the application, are kept as they are when the editor saves the file; this version ignores them otherwise.

- `type: folder` -> the folder's entire content is synchronized recursively.
- `type: file` -> a single file (useful for VeraCrypt containers — a deliberate per-file whitelist choice, so a new sensitive container added later never ends up on Proton by accident).

**Deletion fields (optional, per mapping)** — see the "Deletion propagation" section below:

- `allow_delete`: `true`/`false` (absent = false = additive, never deletes). Allows this mapping to propagate local deletions to Proton.
- `delete_mode`: `"trash"` (Proton trash, recoverable until you empty it) or `"permanent"`
- `conflict_mode`: `"replace"` (default — the previous version goes to the trash) or `"revision"` (it stays **attached to the file**, reachable through right-click → "See version history" in the web app). Revisions count against your quota, with a retention set **globally on the account** on Proton's side (up to 10 years, 200 versions). On a large file rewritten in full at every drop they pile up as complete copies — best kept for small, frequently edited files. Needs Proton CLI **0.8.0** or newer; below that it falls back to `"replace"` with a warning, and the setting is preserved

  **This setting also depends on your Proton account.** Version history is configured **account-wide**, under *Settings → Proton Drive → Version history*: "Don't keep versions", 7 days, 30 days, 180 days, 365 days or 10 years. **If it is turned off, a mapping in `revision` mode keeps nothing** — the upload succeeds normally, with no error and no warning, but no version is retained. The application cannot detect this setting: it only knows the CLI version. So check on Proton's side before relying on revisions. (A change to that setting takes a few minutes to take effect.) (definitive, irreversible). The mapping's mode is authoritative.

- `source_kind`: `"nfs"` or `"local"`. Auto-detected by the GUI, confirmed when editing. Used by the safety guard: an `nfs` source only deletes if the network mount is alive.
- `excluded_remote`: absent (the default) or `"prune"` sends the already-uploaded remote copy of a name excluded **on this mapping** to the Proton trash on the next `--delete` pass. `"keep"` is opt-in — the checkbox in the mapping dialog — and covers only exclusions written on that mapping. A name that matches a **global** exclusion is still trashed. Any other value is treated as `"prune"` with a warning. Applies to full passes, resets and `--subpath`, and to two-way mappings (see "Exclusions").

### Two-way mappings (`sync_mappings`)

A second top-level key, `sync_mappings`, lists folders that sync both ways. `mappings` stays upload-only and is unchanged.

```json
"sync_mappings": [
  {"type": "folder", "source": "/home/me/Shared", "dest_parent": "/my-files", "direction": "twoway"}
]
```

- `direction`: `"twoway"` is the only value for now. An entry with any other direction (or an unknown `type`) is skipped with one log line; it is never run as an upload.
- **No overlaps.** A two-way mapping may not overlap any other mapping, upload or two-way: not the same local folder, not a parent, not a subfolder. On the Proton side the arrival-folder rule above applies too. This is checked each time the file is loaded; a two-way mapping in conflict does not run, and the engine logs one line naming it and the reason. Upload mappings keep their behaviour. The check is `mapping_keys.sync_mapping_conflicts(sync_mappings, upload_mappings)`.
- **Paused when the probe cannot be used.** A two-way mapping always uses the events probe. When the probe is missing, fails, is not signed in, times out or returns output that is not valid, the mapping is paused for that pass with one line saying why, counted in `twoway_paused`, and tried again on the next pass; the whole Proton side is never listed on its own. `--twoway-full-check` lists the whole Proton side and runs the mappings once, also when the probe fails.
- **Folders.** A subfolder deleted on one side is followed on the other: here its files are deleted (only those still at the version last synced: Proton keeps that version in its trash), on Proton the folder goes to the Proton trash. Only with `--delete` and `allow_delete`; a folder that changed on the other side comes back instead, with a line saying why. Excluded names on Proton do not count as a change: they go to the trash with the folder.
- **Renames and moves.** A file or folder renamed or moved on one side is renamed or moved on the other, not uploaded or downloaded again. Proton items are matched by their node id (kept from the previous pass), local ones by inode and SHA-1. It needs no `--delete`, and the mass-deletion guard does not count it. If the new name is already taken, the item is moved out of the mapping, or the row is in conflict, nothing is moved and the pass decides as before. If both sides moved the same item to different names, both names stay and one `ℹ` line says so. A failed rename or move is logged with `❌` and counted in `rename_failed` or `move_failed`.
- **Events trigger.** Once per pass (and on every real-time tick), the events probe (`proton-sync-events`, see `events-probe`) reads the Proton event stream for every mapping of the file, in one run. The engine keeps the bookmarks and the picture of Proton in its sync database, and turns each event into a change of the two-way mapping it falls in (created, modified, revised, moved, removed); the changes wait there until a pass of that mapping completes, so a pass that stops loses nothing. A normal pass then looks only at the folders that matter: the parents of the changed paths, local folders where the disk differs from the last sync (found by walking the disk, no Proton call), and folders holding an item that is not settled. The listing of a folder stays the truth and every guard runs as in a full pass; a change never deletes anything by itself. A quiet pass makes no Proton listing call. One `[events]` line says how many changes there were and how many folders were looked at. The whole Proton side is listed, with a `[full-listing]` line saying why (also relayed to the real-time journal), when nothing is recorded yet for the mapping, when the picture of its Proton folder is not complete (a folder not read since the event stream has been followed: a new mapping, Proton asking to read everything again, a folder that came from elsewhere), when `--twoway-full-check` is given, when the watched folder was trashed or the volume lost, and after a full listing that did not finish. A deletion waiting for `--delete` is kept by its Proton folder: the next passes look at that folder again, no full listing. A single-file mapping always lists. A lost mount stops the pass before any scan; the changes wait for the next pass.
- **Upload mappings and the probe.** With the probe, upload folder mappings are followed too: a change made on Proton by something else than this application is signalled (the row is highlighted, *🔎 Changes on Proton…* lists it) and the next pass puts Proton back in line. A mapping shows ✅ in *Tracking* once every folder of it has been read since the event stream has been followed. Normal passes never read again a folder that did not change locally, so after installing the probe, run *🔍 Check these folders* once per mapping (a full read of its Proton side, about 4 s per folder).
- **In the editor.** Both kinds show in one list; two-way rows end with ` ⇄`. The mapping dialog has a Sync mode choice (Upload or Two-way, folders only). Saving without changing a mapping leaves its entry as it was. Reset and Prime on a two-way mapping run `--twoway-full-check --only-source <source>` instead (no deletion), Move to another file writes it into the target's `sync_mappings` after the same conflict checks, and Wipe is refused: its Proton side can hold files that exist nowhere else.
- **Upload mappings that overlap a two-way mapping** (in this file or in the other service's file) run with deletions held, in memory only, with a `[twoway-conflict]` log line; a remote wipe is refused for them. A two-way mapping that overlaps any mapping of the other service's file does not run.
- **The full check.** A read of the whole Proton side (priming, reset, `--twoway-full-check`, or *SHA1 check*, which triggers it for a two-way mapping) examines every folder on both sides. Every file there is compared by SHA-1 with its last sync: the local SHA-1 is computed again, Proton's is read from its metadata. A change that kept the size and the date is therefore found. A full check that ends without failure is noted, and the mapping shows ✅✅ in *Ready*. An ordinary pass, on the other hand, picks the folders to examine without reading anything: the size, the date and the inode of each file, compared with the last sync.

## Exclusions

Two combined mechanisms, applying to **folders AND files**, by **name** (not full path):

- `names`: EXACT names, case-insensitive (e.g. `.caltrash`, `trash`, `.Trash-1000`)
- `patterns`: shell-style glob patterns, case-insensitive (e.g. `*.tmp`, `.Trash-*`, `~*`)

Two cumulative levels:

- **Global**: apply to all mappings
- **Per mapping**: add to the global ones, for that mapping only (the `exclusions` key inside the entry)

An excluded folder is not visited at all (its entire content is ignored). An important deliberate nuance: we do NOT blindly exclude all hidden files (starting with `.`) — a wanted `.important_config` is kept, while an explicitly listed `.caltrash` is excluded.

**Automatic cleanup with `--delete`** (the default): a file excluded locally but already present on Proton (uploaded before the exclusion was added) is seen as an **orphan** at the next `--delete` pass and goes to the Proton trash (recoverable until you empty it). That is what happens when `excluded_remote` is absent. The mapping dialog has a checkbox, **Keep already-uploaded files and folders on Proton once they are excluded**, which writes `"excluded_remote": "keep"`. It is available only when the mapping is allowed to delete. That checkbox covers only exclusions written on that mapping. A name that matches a **global** exclusion is still trashed, whatever the mapping says. With `"keep"`, a verbose pass prints `kept (excluded)` for a name it left in place. The **cache signature embeds a fingerprint of the exclusion set**, and of the `keep` mode: any exclusion change, and unchecking or checking the box, invalidates `delete_synced` and forces reconciliation at the next `--delete` pass. Trade-off: that first pass after an exclusion change re-checks every folder and compares equal-size files by SHA1 (slower, once), then fast skips resume.

**In two-way**, the same rule applies, with one precaution: only the copy of a name the sync database knows — one that went through this mapping before it was excluded — goes to the Proton trash. An excluded name the database does not know may come from another device: it stays on Proton and is never downloaded. The local copy is never deleted. The "Keep already-uploaded…" checkbox also holds for a two-way mapping, and still only for the mapping's own exclusions. Without deletions for the pass, an `[excluded]` line says the copy stays on Proton. A change of exclusions makes the next pass read the whole Proton side ("its exclusions changed since its last full listing"): an ordinary pass is enough, with no new priming. With real time, the poll runs that pass by itself, within a minute, even when nothing moved here or on Proton. An exclusion changed during a pass only applies from the next pass; the editor says so.

**Real-time safety guard (`sync_subpath`)**: when the watcher targets a subpath directly, the engine tests **every segment** of the path relative to the mapping root — the target itself (`__pycache__`, `logs`) **and its ancestors** (`.Trash-1000/info` is skipped because `.Trash-1000` matches `.Trash-*`). The engine then emits a line carrying the **stable tag `[subpath-excluded]`** (language-independent), which the consumer detects to display "🚫 excluded (name filtered) — nothing to sync" instead of an ambiguous "✓ ok". No upload, no remote creation, no deletion for those paths.

Exclusions are managed in the editor ("Global exclusions" and "Mapping exclusions" buttons). A catalogue of recommended patterns per software is kept separately in `Temporary-files-exclusions.md`.

---

## The upload engine (`proton_sync.py`)

### Detection logic

For each local file, the engine runs `filesystem list -j` on the remote folder (once per folder) and compares the file with its copy on Proton.

**Size first.** `claimedSize` is compared to `os.path.getsize(local)`. If the sizes differ, upload. If the remote size field is missing, **upload to be safe** (prefers uploading too much over missing a change).

**At equal size, the size proves nothing**: a database rewrites within the space it has already reserved, a settings file replaces a value with another of the same length. The engine then decides in this order, from cheapest to safest:

1. The file has the same size **and the same date** as at the last successful pass over this folder: unchanged, nothing is read. These values come from the fingerprint already in the cache.
2. Otherwise, the engine computes the file's SHA1 and compares it to `claimedDigests.sha1`: upload only if they differ. A file rewritten with identical content — the date changes, the content does not — is therefore not sent again.
3. If Proton has no SHA1 for this file, `claimedModificationTime` is compared to the local date, within 2 seconds.
4. If nothing allows a decision, **upload to be safe**.

So the SHA1 is computed only for files whose date changed while their size did not, in scheduled passes and in real time alike. The record of the last pass is trusted only for the same remote folder and the same exclusions: after a change of destination or of exclusions, the content is compared.

`--verify-hash` extends the SHA1 comparison to **all** files of equal size, without trusting the last pass — the only way to catch a change that kept both the size and the date (a rewritten music tag, for instance; equivalent of robocopy's monthly `/MIR /IS`). It reads every file in full and bypasses the cache: reserve it for a periodic check, not daily use. Reading stays much shorter than listing the remote folders (in the order of 100 MiB/s from a NAS over gigabit).

### Local cache (major optimization)

**Problem solved**: without a cache, the engine makes one `filesystem list` call per visited folder, at ~1-2 s each. On a tree of a few thousand folders, a "nothing to do" pass would take tens of minutes to several hours.

**Solution**: a cache kept in the sync database of each mappings file (`~/.proton-drive-sync/<name>.sync.sqlite`, table `local_folders`). For each successfully synced folder, we store a fingerprint: the folder's mtime + the sorted list of (name, size, mtime) of its direct files. On the next pass, if the local fingerprint is identical -> we **skip the CLI call entirely** ("⚡ cache valid") and just descend into subfolders. Result: a no-change pass drops from hours to seconds.

**Safeguards**:

- The cache is NEVER a source of truth, just a shortcut. *♻ Reset mapping* forgets a mapping's entries, which forces a full re-scan of it.
- A folder with a failed upload is NOT cached -> automatically retried at the next pass.
- `--dry-run` never touches the cache.
- Each write is one database transaction, and only the folders that changed are written -> never a corrupted cache, even on a crash. A change the window makes during a pass (a mapping put back to ⏳) is kept: the engine does not write over entries it did not change.
- `--ignore-cache` forces a full pass (and rebuilds the cache on the fly, entry by entry).

**The old cache file.** Up to this version, the cache was a JSON file, `~/.proton-drive-sync/cache/<name>.cache`. The first real pass of the engine moves it into the sync database, in one transaction checked entry by entry before anything is kept, and writes `ℹ [cache] Cache moved into the sync database: N folder(s).` Nothing is recomputed: the mappings stay ✅, none needs priming again. The file is renamed `<name>.cache.pre-migration`, never read again, and deleted 30 days later. If the move fails, nothing changes: the pass uses the file, and the move is tried again at the next pass.

**Going back to an older version.** Before installing it, write the cache back to its file:

```bash
python3 proton_sync.py <mappings file> --export-cache-json
```

The older version then finds an up-to-date cache. If this version is installed again, its next pass moves the file into the database again.

### Checkpoints and progressive persistence

The cache is saved to disk **after each processed mapping entry** (not only at the end). So if the machine crashes or gets a `kill -9`, all the work of already-processed mappings is kept, and the resume skips what is already cached. Tested with `kill -9` mid-pass: clean resume.

The cache is written **incrementally** (throttled), and a signal handler (SIGTERM/SIGINT) saves it before exiting. An interruption (Ctrl+C, service stop, power loss) therefore **no longer restarts from zero**:

- On interruption: "⏹ Interrupted — cache progress saved" (shown only if the write succeeded, never a false promise).
- On startup over a populated cache: "↺ Resuming on an existing cache — work already recorded won't be redone" (covers a power loss where the interruption message could not be shown).

### Lock (no simultaneous runs)

`flock` on `~/.proton-drive-sync/proton_sync.lock`. Prevents two engine instances from running at the same time **under the same user** (e.g. cron firing during a manual pass). The lock is released automatically by the OS at process end — clean exit, kill, Ctrl+C or crash — so no orphan lock. Since it lives in the home folder, two Linux users do not block each other.

### Automatic folder creation

`ensure_remote_path()` creates each missing folder of the remote path via `filesystem create-folder`. No manual pre-creation required.

The engine does not ask Proton again for what it already knows, each CLI call costing several seconds:

- a subfolder that its parent's listing has just shown is listed directly;
- a subfolder that is not in it is created directly, without first asking whether it exists;
- what has been checked once is not checked again during the pass;
- when the parent was not listed — a real-time pass, or a parent skipped by the cache — a folder already synced to that destination is listed directly as well.

If that direct listing fails, the engine falls back to the level-by-level check, which recreates what is missing: a folder deleted on Proton is restored at the first pass that touches it. A pass that re-examines everything (`--verify-hash`, `--ignore-cache`, first priming) thus costs about one call per folder.

### Subtree completeness (`subtree_complete`) — the core guardrail

The cache records, per folder, a **`subtree_complete`** flag: true only if the folder was fully traversed without failure AND all its non-excluded children are themselves complete. Completeness **propagates bottom-up**: a complete root implies its whole tree is complete.

In real time (`--subpath`), the engine accepts the target when **either the target itself or its parent** is complete:

- If the **parent** is complete, a **new** folder created inside it is handled immediately (the reference cache exists).
- If the **target** is complete, it and its whole subtree have already been traversed without failure — stronger evidence still, and nothing unknown to build.
- If neither is complete (an inherited "warm" root whose children were never traversed), real-time **defers to the scheduled pass** (exit code 3, "folder not analyzed yet — deferred"). It never launches a long discovery traversal.

Testing the target as well as the parent matters because completeness propagates bottom-up over *all* non-excluded children: a single failing child makes the parent incomplete. Testing the parent alone would freeze every healthy sibling of a broken folder; the freeze is thus limited to the subtree actually at fault.

A large, never-consolidated mapping therefore does not block real time: it waits for a full pass (priming or scheduling).

### Folders that cannot be read

A folder the engine cannot list — permissions changed at the source, an ACL, a mount — can never be analyzed. Its subtree stays incomplete, completeness never reaches the mapping root, and real-time is disabled for everything above it. The engine detected this and wrote it to the log from the start, but nothing carried the information once the pass ended: the window closes, the log scrolls, and a subtree silently stops being backed up.

The engine therefore **publishes what it found**. At the end of every *full* pass it writes `health.json` in `~/.proton-drive-sync/`: per mapping, its completeness and the list of unreadable folders. The file is rewritten on every full pass **including when it is empty**, so a problem that has been fixed clears itself; a restricted pass (`--only-source`, `--reset-source`) merges instead of replacing, since it has no view of the mappings it did not traverse. A real-time pass never writes it.

Three consumers read that one source:

- The **tray icon** switches to the warning motif and its tooltip names the folders.
- The **GUI** shows a dialog at the end of priming, listing the folders and stating plainly that their contents are not backed up while everything else synced normally.
- The **real-time consumer** stops promising a resume that cannot happen: when a folder is cold *because a neighbouring folder cannot be read*, it says so and names the folder to fix, instead of "will be picked up as soon as its parent folder is indexed".

Only unreadable folders are reported this way. The engine's other failures — a remote listing that fails, an upload refused, an orphan that could not be deleted — are transient and already retried on the next pass; reporting them would spend the warning for nothing.

### Cache priming

The GUI can **prime** one or more selected mappings: a full `--delete` (trash) pass restricted to the chosen mappings via the new engine argument **`--only-source`** (repeatable). Priming sets `subtree_complete` and makes those mappings "ready for real-time" from the very first pass (deletion is operational immediately for mappings that allow it).

Orchestration is fully automatic and announced in the output:
1. Proton session check (hard stop if expired).
2. Stop the **consumer only** — the **watcher stays running**: real local changes on already-ready mappings keep being captured (markers kept, processed when the consumer returns) instead of being missed.
3. Pause the scheduled timer (non-destructive stop).
4. Prime with **visible progress**: count of analyzed folders (read from the cache) + current folder, streamlined display (one path per folder).
5. Restart the consumer, **re-arm the timer** (`restart` recomputes the next `OnCalendar` — a plain `start` would leave `Trigger: n/a`).
6. "X/Y mappings ready" summary.

With no selection, priming covers all mappings. Multiple selection is done with Ctrl+A / Ctrl+click / Shift+click.

### The "Ready" indicator (✅✅/✅/⏳/♻/—)

The mappings table shows a status column:

- **✅**: folder mapping ready for real-time (root `subtree_complete` AND current exclusion fingerprint identical to the one stored in the cache);
- **✅✅**: ready, and its content has been checked by SHA1 (selecting the row shows the date in the status bar). The engine notes it when a full pass ends the mapping without failure after comparing its content at equal size: a "SHA1 check" pass, a `--ignore-cache` pass (command line), or the first pass of a mapping the cache did not know yet. It is only shown, the engine's decisions do not depend on it;
- **⏳**: to be primed (never analyzed, OR exclusions changed since consolidation — see below);
- **♻**: the last pass found its Proton folder gone, trashed or moved (the cache's `__meta__/dest_missing` mark; for a two-way mapping, the two-way engine's note);
- **—**: file-type mapping (no tree to analyze, handled directly in real-time, no priming needed).

For a two-way mapping, ✅ means the sync database knows it, and ✅✅ that a full check ended without failure.

The indicator **recomputes the current effective exclusion fingerprint** (global + mapping-specific, reusing the engine's `Exclusions` class) and compares it to the cached one. Thus, **changing an exclusion immediately flips an upload mapping from ✅ back to ⏳**: a visual reminder that it must be re-primed. It is a comparison, not a write: going back to the earlier exclusions turns it ✅ again. It refreshes on key events (edit mapping, add/remove a global or mapping exclusion, add/remove a mapping), **during priming** (mappings turn ✅ one by one — a per-mapping progress indicator), and via a slow timer (~30 s) to catch consolidations that happened outside the GUI (scheduling, real-time).

### Marker deduplication at write time

The watcher does not re-drop a strictly identical marker (same path AND same deletion intent) if one is already pending. Additions and deletions are never merged. A marker remains an **invitation to look** at a folder, never a guarantee of work: the disk state at processing time is authoritative.

### Authentication

The `--check-auth` probe (independent of the mappings file) can give a false positive when the CLI keeps a cached token. The engine therefore emits a **stable `[auth-failed]` tag** when a real pass fails to authenticate; the interface detects it and turns the indicator to "session expired", which then overrides the startup probe. A locked keyring makes the engine exit with code 2, without uploading anything or touching the cache.

### Error handling

- Local source not found -> skipped, message printed, processing continues.
- Upload failure -> error message, the engine continues with other files, and the folder is not cached (retry at next pass).
- **Proton API 500 errors**: temporary server hiccups. Harmless — since the affected files are not cached, the next pass catches them.
- Ctrl+C interruption -> safe: on the next launch, already-uploaded files are recognized as unchanged and skipped.
- **File names with glob metacharacters (braces, brackets…)**: the Proton CLI applies pattern expansion (glob) on local file paths passed to `filesystem upload`. A name like `{43ed69b5-...}.xpi` (typical of Thunderbird/Firefox extensions) is then interpreted as a pattern, matches no real file, and fails with "No paths matched". **Fix**: the engine automatically escapes the metacharacters `{ } [ ] * ?` by wrapping them in literal glob classes (`{` → `[{]`, etc.) before handing the path to the CLI. This is a Proton CLI bug (it should not glob explicitly provided paths) — worth reporting to Proton; meanwhile the workaround is transparent.

### Performance

- The CLI has a fixed cost per invocation (~1-8 s, mostly network/authentication latency).
- The engine **batches uploads** into a single call per folder (`upload f1 f2 f3 ... destParent`) to amortize that fixed cost.
- The first full pass on a virgin tree takes time (uploads + one creation and one `list` per folder). Subsequent passes are near-instant thanks to the cache.

### Upload robustness, thumbnails and MIME detection (extensions)

Three behaviors added after production observations. They target a backup whose **previews** are visible in Proton (web/mobile), not just recoverable files.

**1. Case-sensitive MIME detection on the extension — automatic normalization.** *Fixed upstream in CLI 0.5.0: the media type is now detected correctly even with an uppercase extension. On first launch with 0.5.0 or later the application therefore turns this normalization **off** and tells you why — renaming your own files is no longer needed. You can turn it back on if you want your extensions normalized anyway, or to repair older uploads sent with an uppercase extension; that choice is then kept for good. The description below applies to older CLI versions.* The Proton CLI derives the MIME type from the **extension**, but **case-sensitively**: a file named `DOC.PDF` or `IMG.JPG` (uppercase extension) is mis-typed (`application/octet-stream`), which breaks **thumbnail, preview AND icon** in the Proton apps at once — silently, with no error. Confirmed side by side: `doc.pdf`/`photo.jpg` (lowercase) get their type and preview, byte-identical `DOC.PDF`/`PHOTO.JPG` do not. Applies to images **and** PDFs (and presumably any preview-able format).
To fix this at the root **and** keep the cache coherent, the engine **renames the SOURCE**: any final extension containing uppercase letters is lowercased (`IMG_1949.JPG → IMG_1949.jpg`, base name unchanged). A single injection point (`sync_folder`) → covers **manual, priming/reset AND real-time**. Safety: directories and **excluded** files are never touched; on a **collision** with an existing target it **never** overwrites (suffix `_ProtonEditExt`, then a counter); `--dry-run` reports without renaming. **Scope (whitelist).** Since the only remaining purpose is to repair *older* uploads, and only preview-able formats ever had a thumbnail, normalization is limited to the extensions listed in `rename_ext_whitelist` (images, video, audio, documents — editable in ⚙ Configuration…). Renaming a router `.CFG` or a phone `.Backup` would modify one of your files without repairing anything — and if an external agent (a phone backup app, `rsync`…) recreates the original name on every pass, the collision guard turns an idempotent overwrite into an **unbounded pile-up**: one extra suffixed copy every night, on disk *and* on the Drive (observed in production, 12 copies of the same 6 KB file). An empty list means no restriction (historical behavior). **Duplicate suffixes** added by external agents are understood: `PHOTO.JPG (1)` is read as a photo and repaired to `PHOTO.jpg (1)`, the ` (1)` being restored untouched — without this, `splitext` yields an extension `.JPG (1)` that matches no list. Every rename is logged to `~/.proton-drive-sync/renamed-extensions.log`. Disable with `--no-rename-ext`. Note: renaming a file previously uploaded with an uppercase extension leaves a remote orphan (old name), cleaned by any `--delete` pass.

> **Transient marker burst (real-time).** The *first* normalization of a tree renames many files at once; each rename is seen by the watcher as a pair of events (`DEL` of the old name + `ADD` of the new one), which drop real-time markers. This is **transient and self-resorbing**: on the next pass the files are already lowercase (no rename, no marker), and new files almost always arrive lowercase already. The consumer's **per-directory deduplication** also bounds the burst — ten files renamed in one folder = **one** sync of that folder, not ten. To avoid the burst entirely, do the first normalization via a **priming/reset** (`--delete` pass, consumer paused) rather than letting real-time discover everything.

**2. Thumbnails impossible for some formats (TIFF/HEIC/AVIF) — auto `--skip-thumbnails`.** Even with a lowercase extension, the CLI **fails thumbnail generation** for these formats on Linux (`Failed to generate thumbnails … format not supported … require the OS codec`), and that failure fails the **whole** batch upload. Installing system codecs (`libheif`, `libaom`, `libdav1d`, `libtiff`) does **not** help — verified: already installed, TIFF still fails; the CLI (TypeScript/Bun) doesn't use the system image libraries. Engine response: on that specific signature it **re-uploads the file with `--skip-thumbnails`** → the file is saved (intact, encrypted; viewable with a third-party viewer or after downloading), only Proton's **built-in** preview is missing. For an in-Proton preview, convert to JPEG/PNG. Affected files are logged `NO-THUMBNAIL` in the failures log, with the exact reason. To send **every** file without a thumbnail, uncheck “Create thumbnails when sending” in ⚙ Configuration (`create_thumbnails`): each upload then passes `--skip-thumbnails`. Files are still backed up in full; only the preview in the Proton apps is missing. Files already on Proton are not touched.

**3. Upload-failure isolation + dedicated log.** On a batch failure the CLI reports only a **count** (`N item(s) failed`), not the culprit — and the real reason is on **stdout** (not stderr). The engine then re-lists the remote (skipping what already landed), retries **file by file** to name the culprit and capture its exact reason, applies the auto-`--skip-thumbnails` above where relevant, and logs everything to `~/.proton-drive-sync/failures.log` (`❌ FAIL` = genuine failure; `⚠ NO-THUMBNAIL` = uploaded without a thumbnail). The GUI has an **"❗ Errors only"** toggle that re-filters the output to error lines only.

**4. The CLI can freeze forever on an upload — engine-side circuit breaker.** Observed in production: on a 2 GiB upload the CLI stopped for **over 4 hours** at the very end of the transfer, holding the engine lock the whole time and stalling every other sync behind it, until a manual `kill`. Diagnosis: the CLI uploads 4 MiB blocks over a **pool of ~20 connections**; when one of them is dropped by an intermediate device during the quiet tail of a transfer, the reply never arrives, the process sleeps in `epoll_wait` and **no TCP timer is armed** — nothing at the network level will ever wake it. The engine therefore watches the upload it started (`Popen` + two pipe-draining threads; without them a full 64 KB buffer would block the CLI, creating the very problem being solved) and stops it after `cli_stall_minutes` of **total inactivity**, returning a failure so markers are kept and the folder is retried. What is sampled is `rchar` in `/proc/<pid>/io` (bytes read **by syscall**): `read_bytes` is unusable — the page cache serves the file, so it stays **frozen for minutes during a perfectly healthy transfer**. Instantaneous throughput does not discriminate either (a healthy final stretch still crawls at a few KB/min, same order as a freeze): **only duration separates them** — measured at 1 min 24 s for a healthy finalization, versus hours for a freeze. `cli_stall_max_kills` bounds *consecutive* attempts on the same destination: past the limit one pass is skipped and the counter resets — the folder is **never** permanently abandoned, since a backup that silently stops backing up is worse than the bandwidth it would save.

**5. A failed remote listing is never taken for an empty folder.** A `filesystem list` with no answer looks like a genuinely empty folder; confusing the two would upload a whole folder again, retry one by one files already uploaded, or announce "0 items" for a folder that could not be counted. The listing therefore carries "did the read succeed", and every caller takes it into account: the folder is skipped (nothing uploaded, nothing deleted, one log line, picked up again on the next pass), the file is skipped, no blind batch retry, the count says "not measured", and the interface's destination browser **retries once** before showing a distinct message, without remembering the failure. The direction of the error is safe anyway: deletions are derived from what exists **remotely**, so an empty listing provides no candidate; a marker only says *"look at this folder"*, it never names a file to delete.

**Observed matrix (three distinct levels).** "No thumbnail" ≠ "not viewable": the MIME type, the thumbnail and the built-in viewer are three separate things. Observed (with a correct lowercase extension):

| Format (lowercase ext) | Type / icon | Thumbnail | Built-in viewer |
|---|---|---|---|
| jpg / png / webp | yes | yes | yes |
| pdf | yes (PDF icon) | — (not an image) | yes |
| bmp | yes | **no** | **yes (opens)** |
| tiff / heic / avif | yes | no (codec) | no ("internal error") |

Cross-cutting rule: **everything depends first on a lowercase extension** (otherwise wrong type → no icon, no thumbnail, no preview). Then, whether a correctly-typed file gets a thumbnail or opens in the viewer depends on Proton's per-format support. BMP is the telling example: correct type, no thumbnail, but viewable.

### Live output

The engine forces immediate output flushing (`line_buffering`), so with `| tee file.log` the log fills live (not in big blocks at the end).

---

## Deletion propagation (`--delete`)

By default, the engine is **additive**: it sends new and modified files, but never deletes anything on Proton. That's a safety net (deleting a file from the NAS doesn't lose it on Proton). The `--delete` mode turns it into a **mirror**: what disappears locally also disappears on Proton.

**Two-level model (important)** — a deletion happens ONLY if BOTH conditions are met:

1. **`--delete` at launch** (the master switch). Without this flag, NO deletion, regardless of the JSON.
2. **`allow_delete: true` on the mapping** (in the JSON, set via the GUI). Without it, that mapping stays additive even with `--delete`.

This double level is deliberate: the JSON declares the intent, the command line arms the mechanism. It prevents a deletion from firing by accident (e.g. a routine scheduled pass).

Who passes `--delete`: a manual pass with *Propagate deletions* ticked, the scheduled pass when the "Option B" checkbox is ticked, and every real-time pass, where the mapping's checkbox therefore decides alone.

**A Proton folder that already holds content.** The first pass of a mirror sends to the Proton trash everything in its Proton folder that is missing locally. So when an upload folder mapping is saved with deletion (a new mapping, deletion just ticked, or its source or destination changed), the editor reads that Proton folder once, first level only, and compares it with the local folder by the engine's rule. If something would go, the *Content already on Proton* dialog lists it, one name per line, along with the subfolders that exist on both sides (their content is not read: what they hold on Proton and is missing locally goes too). *Enable anyway* saves the mapping as a mirror, *Save without deletion* saves it additive, *Back* returns to the dialog. Nothing is said when the folder does not exist yet, is empty, or holds nothing missing locally; a read that fails does not block saving. For the full list, run a pass with *Test (dry-run)* and *Propagate deletions* ticked.

**Deletion mode** — set per mapping via `delete_mode`:

- `"trash"` (default): sent to the Proton trash, recoverable until you empty it.
- ~~`"permanent"`: definitive deletion~~ — **no longer honoured**. The Proton CLI no longer allows deleting permanently in a reliable way: it requires going through the trash, where **only the name identifies an item** — so the wrong file could be erased whenever a namesake is there (several `__pycache__` or `README.md` in one tree). A mapping set this way **now deletes to the trash**; its setting is kept and will take effect again if the CLI ever allows it.

> **This setting only covers files deleted locally.** A **modified** file always sends its previous version to the trash, whatever the `delete_mode`: the Proton CLI imposes it (`--file-conflict-strategy replace` = "trash the remote file, then upload the local copy"), and none of its strategies deletes permanently.
>
> What this means on a working folder, where files change often: the trash fills up with intermediate versions even in permanent mode, and you still have to **empty it yourself** (see "[Emptying the Proton trash](#emptying-the-proton-trash)"). To avoid that, `conflict_mode: "revision"` keeps the previous version **attached to the file** instead of sending it to the trash.

**Mount safety guard (`mount_check.py`)** — the key protection. Before any deletion in a mapping, the engine verifies that the source is "healthy" according to its `source_kind`:

- If `source_kind: "nfs"`, the source MUST currently be backed by a live network mount (nfs/nfs4). If the NAS is disconnected, the path falls back to local (ext4) and appears empty — the engine detects the inconsistency and **blocks all deletions** in that mapping (uploads continue). That's what prevents the catastrophe "NAS down → everything seems deleted → the backup gets emptied".
- If `source_kind: "local"`, we just require the source to exist and be readable.
- If the kind is not declared, or if `mount_check.py` is missing from the folder: deletion refused for safety.

**`mount_check.py` MUST live next to `proton_sync.py`** (same folder). Without it, all deletions are refused (safety guard).

The mount guard also runs again right before each folder's deletions. A healthy verdict is reused for 5 seconds; a refusal is never reused. If the check fails in the middle of a pass, later deletions in that mapping stop, and uploads continue. A refusal is counted in `deletions_refused`, whether the check fails at the start of the pass or in the middle of it, so the pass ends with code 5.

**Mappings that share a Proton folder.** Each mapping puts its content in `dest_parent/<source name>` on Proton: its arrival folder. When two mappings have the same arrival folder, or one arrives inside the other's, a `--delete` pass would send the other mapping's files to the trash, since everything in a mapping's folder with no counterpart in *its* source is an orphan. For such mappings the engine does not propagate deletions, in scheduled passes, resets and real time alike, for both mappings of each pair. Their files are still sent. The engine logs one line per mapping, starting with `[arrival-conflict]` and naming the other mapping, and the pass ends normally. A reset with remote wipe is refused for these mappings too. The setting in the file is not changed: deletions resume by themselves once the conflict is fixed. The first pass after the fix then sends to the trash the copies that the moved mapping left in the old folder; they are uploaded again in its new folder, and stay recoverable from the trash. When it opens such a file, the editor lists the pairs; it refuses to add, edit or move a mapping into a new conflict. A mapping already in conflict can still be edited, so that its other settings can be changed. To fix it, change the destination of one mapping of each pair so that each one arrives in a folder of its own. Names are compared as written, case included, as Proton does: it keeps `Photos` and `photos` as two separate folders. `mapping_keys.py` must live next to `proton_sync.py`; without it, all deletions are refused (safety guard).

**Between the scheduled pass and real time.** When the two services run on two different mappings files, the same check applies between them: a mapping of one file and a mapping of the other that share an arrival folder, or are nested, have their deletions held, and the log line names the other file. Only services in service count: a service disabled in systemd ("⏸ Disable the timer" in the Schedule window, "🚫 Disable autostart" in the Real-time window) does not; a service merely stopped, as during priming, still does. The same mapping in both files (same source, same destination, same effective exclusions, same "keep" setting for excluded items) is not a conflict. A manual pass on a third file is compared with both service files. In the editor, a file in service warns when it opens and refuses a new conflict; installing the schedule or real time on a file in conflict with the other service asks for confirmation. If the service files cannot be determined, all deletions are refused, and so is a reset that empties the Proton folder.

**Cache interaction (the `delete_synced` flag)** — to keep the cache's speed in `--delete` mode, each cache entry carries a flag saying whether the remote side has already been reconciled (orphans handled) during a `--delete` pass. Consequences:

- The **first** `--delete` pass checks the whole remote side (slower), then marks folders as reconciled.
- **Subsequent** `--delete` passes skip folders that are unchanged AND already reconciled (fast, like a normal pass).
- A local deletion changes the folder's fingerprint → it is re-checked at the next `--delete` → the orphan is propagated.
- A pass WITHOUT `--delete` does not mark folders as reconciled → a later `--delete` will catch a deletion made in between. (Backward-compatible with old caches, migrated on the fly.)

**Mass-deletion guard: on for a new installation.** A new installation starts with it on. An installation updated from an earlier version keeps what it had: the choice saved in ⚙ Configuration, or off when nothing was ever saved there, as it was before. The engine tells an earlier installation by its `settings.json` already in place, or, without one, by the cache it had before the sync database. Turned off in ⚙ Configuration, every deletion is taken as intended and there is no such refusal. With it on, in one remote folder, a pass that would trash at least `max_delete_min` items (default 20) **and** more than a share of what that folder holds on Proton (default 50 %, `max_delete_ratio` 0.5) trashes **nothing** there, prints `[delete-guard]`, and does not mark the folder as reconciled. A folder deleted locally counts as itself plus everything under it on Proton, on both sides of the ratio, so the guard covers a deleted folder as well as an emptied one. If such a folder cannot be measured, it is refused too. The refusal is counted in `deletions_refused`, so the pass ends with code 5. Names kept by `excluded_remote: keep` are not counted as deletions. The two thresholds are global (⚙ Configuration, `settings.json`). In ⚙ Configuration the share is typed as a whole percentage from 0 to 100 (“Share of one folder (%)”); `settings.json` keeps the fraction (50 → `0.5`). An invalid value is refused when you save.

The refusal does not go away by itself. A scheduled pass is refused, ends with code 5, and is refused the same way on every later pass. The real-time consumer retries further and further apart (from 1 to 30 minutes) and is refused each time. The folder is cleaned only when you allow it: "Allow this run" in the editor, or `--delete --allow-mass-delete` on the command line. So if you turn the guard on, watch for code 5 and `[delete-guard]` in the log: a cleanup you really want always needs that manual step. When a pass started from the editor is refused, the editor lists the refused folders (path and item count) and offers to run that same pass once more with the guard lifted for those folders only (`--allow-mass-delete-in`); it stays on everywhere else. `--allow-mass-delete` turns it off for a whole run. The mount guard is unchanged (technical failure, not this choice).

> **The trash does not empty itself.** A file stays recoverable there **for as long as you do not empty it** — there is no automatic purge after any delay (the 30 days often quoted apply to Proton Mail, not Drive). Without a manual purge, the trash keeps everything `--delete` passes send to it, and your plan's storage fills up with stale files. See "[Emptying the Proton trash](#emptying-the-proton-trash)".

**`file` mappings**: a single-file mapping whose source disappears locally sees its remote copy deleted too (if `--delete` + `allow_delete`). To keep a file on Proton while removing it from the NAS: remove its mapping entry before the next pass (the order of operations between two passes doesn't matter).

**Recommended test before enabling**: always run `--delete --dry-run` first to see what would be deleted, without erasing anything.

### Emptying the Proton trash

The Proton trash **never empties itself**. A file stays recoverable there **for as
long as you do not empty it**: there is no automatic purge after any delay. The
30-day figure often quoted applies to the **Proton Mail** trash, not Drive's. Until
you empty it, everything `--delete` passes send there keeps taking up your plan's
storage.

In a backup workflow this piles up quickly: every modified file is also sent to the
trash before being replaced by its new version.

**The normal route — the Proton interface.** From the web app or the desktop app,
the trash lets you **choose** what to delete for good, and restore anything you want
to keep. This is the recommended method: you see what you erase before erasing it.

> **From the command line, for automated use:** the CLI exposes
> `proton-drive filesystem empty-trash`.
>
> ⚠ This command takes **no path**: it empties the **entire account trash**,
> including files you put there yourself from the web interface, unrelated to your
> backups. There is no undo. Only use it when you know the trash holds nothing else
> worth keeping.

This application deliberately does not automate that purge: it sends items to the
trash, it does not decide to empty it.

---

## Real time

A full pass sweeps every mapping. The **real-time layer** syncs **as soon as a file changes**, without waiting for the scheduled pass, which becomes a **safety net**. Guiding principle: **real time syncs the day-to-day (targeted changes in areas already known); scheduling reconciles and builds the tree.** Real time never builds a large unknown subtree (see "Subtree completeness").

### Principle and distributed watching

Watching relies on **inotify**, with a split between two watchers dictated by how inotify behaves on top of NFS:

- The **local-machine watcher** (`local_watcher.py`) watches the **local** sources (ext4) **and** the **NFS-mounted NAS** sources (`/media/nas1…`). It reliably captures everything written **from the local machine**, including in-place modifications.
- The **NAS watcher** (`nas_watcher.py`) watches the **NAS's local disk**. It captures what is written **directly on the NAS** (SFTP drops from a phone, local processes, other clients) — which the local machine cannot see.

The two are **complementary**. Subtlety: the NAS's inotify sees **structural** operations (create, delete, rename) performed by the local machine over NFS — because `nfsd` executes them as genuine local operations — but **not** in-place modifications, which only the local machine catches. A given structural operation can therefore be seen by both watchers; the consumer **deduplicates per folder**, with no double upload. Details in `INSTALLATION-realtime.md` ("Who sees what: the two watchers and NFS").

### Layered architecture

```
local_watcher.py     (local machine)  inotify on local AND NAS (NFS) sources -> markers
nas_watcher.py       (NAS)      inotify on the NAS local disk -> writes markers
                                 (shared queue, seen over NFS from the local machine)
realtime_consumer.py (local machine)  reads markers, debounces, deduplicates,
                                 launches the engine on the affected subfolder (--subpath)
realtime_manager.py  (local machine)  GUI backend: daemon install/control, config,
                                 NAS push, version drift, queues
```

### Marker queue

A **marker** is a small JSON file `{"path": "...", "delete": bool}` written by a watcher when a folder changes. For a deletion, the marker points at the **parent folder**: the engine notices the absence during the pass, needing no information about the vanished file.

**Deletions in real time: the mapping's checkbox decides.** Every real-time pass, local pass and poll alike, carries `--delete`; the engine applies it only to the mappings whose deletion checkbox is ticked ("Allow this mapping to delete on Proton what was deleted locally" in upload mode, "Allow this mapping to propagate deletions both ways" in two-way), subject to the usual guards. Neither the kind of marker nor the Schedule's checkbox plays any part. The real-time journal shows "[with deletions]" for a mapping that allows them. Reason: in two-way, a pass without deletions notes "to download again" a file just deleted here, and the next pass would bring it back. A pass asked for an excluded folder, or one inside an excluded folder (the file manager's trash, `.Trash-1000`, where a file "deleted" here goes), looks at nothing: one `[subpath-excluded]` line, as in upload mode.

- Local queue (local machine): `~/.proton-drive-sync/queue/`
- NAS queue: `/home/nasuser/proton-sync/queue/<account>/`, seen over NFS on the local machine as `/media/home_nas/proton-sync/queue/<account>/`

**Identity = the `account_name` setting, neither the Unix login nor the file name.** The `<account>` of the NAS queue is the NAS identity described in "[Settings](#settings-settingsjson)": the NAS watcher writes into `queue/<account>`, the consumer reads there, the interface pushes `config/mappings-<account>.json`.

### The consumer (`realtime_consumer.py`)

Runs in a loop (cycle ~30 s):

- re-reads its config `~/.proton-drive-sync/realtime.conf` (JSON `debounce_seconds`, `cycle_seconds`) **on every cycle** → live tuning, no restart;
- groups markers per folder, applies the **debounce** (lets write bursts settle before acting), merges conflicts with the rule **`delete=true` wins**;
- launches the engine on the single mature subfolder via `--subpath <folder> --mapping-source <source> --delete` — the engine applies deletions only to the mappings that allow them — so no full sweep, just what moved.

A marker is only deleted **after** a successful pass; a failure (typically the lock held by a manual pass) **keeps** the marker for retry at the next cycle.

For a two-way mapping, the consumer runs a pass of the mapping whose local side is limited to the reported folder (`--only-source <source> --twoway-local <folder>`).

**The poll.** Every 30 s (spaced out more and more after failures), the consumer also runs `proton_sync.py <file> --twoway-poll` when the file has a two-way mapping, or when the probe is installed and the file has an upload folder mapping. It reads the event stream, syncs the two-way mappings from Proton, and checks that the Proton folder of each upload mapping is still in place. A full listing of the Proton side is always reported, with the mapping concerned and the reason. A quiet poll leaves no trace; a pause or a failure is reported once, and so is the return to normal.

### Pushing mappings to the NAS (+ version drift)

The NAS watcher must know the mappings to know which folders to watch. The GUI therefore **pushes** a copy of the active mappings file to `/home/nasuser/proton-sync/config/mappings-<account>.json` (the NAS watcher discovers accounts via `glob mappings-*.json` and hot-reloads). This push is **automatic on every save** of the mapping (and available on demand via a button). A **version hash** (sha256, in a `.version` sidecar) lets the GUI display the **drift**: ● (green) up to date / ● (orange) local modified, not pushed / ● (red) NAS unreachable.

### Control window ("⚡ Real-time…")

Button in the GUI toolbar, next to "⏰ Schedule…". Five sections:

1. **Local-machine daemons**: install/update, start, stop, restart, disable autostart.
2. **Delays**: debounce + cycle (applied live).
3. **Mappings to the NAS**: manual push + drift indicator.
4. **NAS watcher (observation)**: reachability light + last activity (read-only).
5. **Marker queues**: count + cleanup.

Plus a **"Real-time events"** area that follows the daemons' journal live (`journalctl --user -f` on both units), and a **linger** reminder. The window auto-refreshes and adapts to the screen resolution.

### Daemons and systemd

- **local machine**: two `systemd --user` services, `proton-watch.service` (→ `local_watcher.py`) and `proton-consume.service` (→ `realtime_consumer.py`), installed and driven **from the GUI** (the "Install / Update" button generates them, reloads systemd and enables them). `Restart=on-failure`, relaunched at session login.
  - **Mount-aware local watcher**: it immediately watches the sources already mounted (local ones right at startup) then **re-scans** the mounts — quickly at boot to pick up NAS sources as soon as they appear (a boot race no longer leaves it blind to the NAS for the whole session), then calmly to handle a mount going down or coming back during the session. Every change is logged (`➕` added, `➖` removed, `🔄` re-scan).
  - **Consumer and locked keyring**: if the session isn't open (keyring locked), the consumer launches no doomed pass; it writes **a single** "⏳ Proton unreachable — markers kept, no pass launched. …" line, which names both possible causes (session not open, or Proton temporarily unavailable), keeps the markers, and **resumes automatically** at login ("🔓 Session opened — starting the pass."). It probes authentication via `proton_sync.py --check-auth`, the same detection as the engine (no duplicated logic).
- **NAS**: one **system** service `proton-nas-watch.service`, under a NAS account, built by the application for that account and installed **on the NAS** with two commands it provides (starts at boot, no session needed). Writing it yourself is also possible: see `INSTALLATION-realtime.md`, section 2. The GUI does not drive it — no SSH, no remote credentials — it **observes** it through the NFS queue. Each machine thus keeps its own daemons alive.
- **Linger**: required for the daemons (and the timer) to run outside an open session. Displayed and reminded by the GUI; enabled with `sudo loginctl enable-linger <user>` (once, admin rights).

**Persistence across a reboot**: for real-time to restart at boot, three links must hold — network at boot, **NAS mounted at boot** (NFS mount in `/etc/fstab` with `_netdev`; a login-time mount would let the daemons start on empty mount points), and the keyring (which only unlocks at graphical session login). Without a session, markers pile up in the queue (nothing lost) and are processed at login. Even in a **boot race** (watcher started before the NFS mount is ready), the local watcher **catches up** the NAS sources as soon as they appear thanks to its re-scan (see above), so no source is lost for the session. Full details, fstab and check commands: `INSTALLATION-realtime.md`, "Persistence across a reboot".

Detailed installation: `INSTALLATION-realtime.md`.

### Interaction with the batch and the lock

Real-time, the scheduled batch and manual launches share the **lock** `~/.proton-drive-sync/proton_sync.lock`: never two passes in parallel under the same user. If a manual pass holds the lock, the consumer **keeps** its markers and retries at the next cycle — safe behavior, observed in production (no loss).

The symmetric case on the **scheduled** side: if the real-time consumer holds the lock when the timer fires, the scheduled pass exits with failure (code 1). Its systemd service therefore uses `Type=exec` with `Restart=on-failure` + `RestartSec=120`: it **automatically retries ~2 minutes later**, once the consumer has finished and released the lock (bounded by `StartLimitBurst` to avoid any loop). Without this, a single collision was enough to skip the whole nightly pass. An exit code 2 (locked keyring) is still treated as success (`SuccessExitStatus=0 2`) and thus triggers no pointless retry.

### Known limitation (exclusions)

The watchers do **not** apply the exclusions: they write a marker for every change, and the **engine** does the filtering. Since the `sync_subpath` guard (see "Exclusions" above), a marker on an excluded path — the target or one of its ancestors — is **cleanly skipped** by the engine (tag `[subpath-excluded]`) and the log shows "🚫 excluded" instead of a misleading "✓ ok". So a bit of **marker noise** remains (one `→ sync` + `🚫 excluded` line per burst of excluded writes), but no upload nor remote folder creation anymore. The watchers cannot yet avoid creating these markers.

---

## Scheduling (systemd)

The CLI needs the secret keyring unlocked, which **cron does not provide** (minimal environment, no graphical session). Scheduling is therefore a **`systemd --user` timer**, which runs in the context of the user's session. The "⏰ Schedule…" window **generates** `proton-sync.service` and `proton-sync.timer` in `~/.config/systemd/user/`, reloads systemd and enables the timer.

Details kept in the generated units:

- `OnCalendar` set from the window (daily, weekly, hourly); `Persistent=true` replays at boot a pass missed while the machine was off; `RandomizedDelaySec=300` staggers by a few minutes two users scheduled at the same time.
- **`--delete` on `ExecStart`** when the "Option B" checkbox is ticked; it is the only switch for scheduled deletions, whatever the mappings file says.
- `Type=exec` with `Restart=on-failure` and `RestartSec=120`: if real time holds the lock at trigger time, the pass exits with code 1 and systemd restarts it 2 minutes later (bounded by `StartLimitBurst=6` over one hour).
- `SuccessExitStatus=0 2 4`: a locked keyring (2) or a changed Proton account (4) is not a failure to retry.
- `RestartPreventExitStatus=5`: a pass that ran to the end with failures shows as failed, without being restarted.
- `RuntimeMaxSec=6h`: a guard against a hang.

**systemd trap.** A `systemctl start` on an `OnCalendar` timer does not recompute its next trigger (state `Trigger: n/a`): `restart` is needed. The application does it by itself.

The "📜 Run history…" reads the systemd journal (bounded and purged by systemd, several months of history in practice): the last run is isolated by its start line, which stays reliable after a reboot, and its summary recognizes the markers of every language. Exit codes, manual installation and commands: `INSTALLATION-systemd.md`.

---

## Settings (settings.json)

Everything that varies from one installation to another is in `settings.json`. The file is `~/.config/proton-drive-cli-sync/settings.json` (`$XDG_CONFIG_HOME/proton-drive-cli-sync/settings.json` when that variable is set). The file beside the scripts is no longer read. If an older install still has that file and the new one does not exist yet, the first run copies it once (mode 0600) and leaves it in place. A backup of the scripts folder no longer includes the configuration: also back up `~/.config/proton-drive-cli-sync`, or `$XDG_CONFIG_HOME/proton-drive-cli-sync` when that variable is set. The editor says this once, the first time it opens after the copy. `PROTON_SYNC_SETTINGS`, when set, selects that file instead and does not start the copy. The **`config.py`** module is the single source of truth, shared by the engine, the GUI and the daemons (tolerant import: without it, every file falls back to its historical defaults). The Configuration window shows the path of the file in use.

**Available settings** (GUI dialog **"⚙ Configuration…"**, each with its own "?" help button written for non-programmers; or edit the JSON directly — see `settings.example.json`):

| Key | Default | Role |
|---|---|---|
| `language` | `"auto"` | Interface language (⚙ Configuration). `"auto"` follows the system language |
| `nas_enabled` | `false` | **NAS mode switch.** When `false` (**local-only** mode), the application **never** tries to reach a NAS: no mappings push, no NAS queue polling in the consumer, NAS sections **hidden** in the Real-time window — a clean cut, not "try then fail" |
| `nas_mount_path` | `"/media/home_nas"` | NFS mount point where the NAS's `proton-sync/config` and `proton-sync/queue` live |
| `proton_cli_path` | `null` | Path to the Proton CLI binary. `null` = default resolution. Priority order shared everywhere: **`PROTON_DRIVE_CLI` environment variable > this setting > `<scripts folder>/proton-drive`**. When set, the generated systemd units use it too |
| `rename_ext_enabled` | `true` | Automatic uppercase-extension fixing (see the "Upload robustness…" section) — durably on/off; `--no-rename-ext` remains the one-shot override |
| `rename_ext_auto_disabled` | `false` | Internal: records that the one-time switch-off of extension normalization (CLI ≥ 0.5.0) has happened, so your own choice is never overridden afterwards |
| `rename_ext_collision_suffix` | `"_ProtonEditExt"` | Suffix inserted on a rename collision (never overwrites). Validated on input: non-empty, no `/ \ " '` |
| `rename_ext_whitelist` | images, video, audio, documents (37 entries) | Extensions the normalization is allowed to touch. Empty list = no restriction (historical behavior) |
| `cli_stall_minutes` | `5` | Minutes of total inactivity after which a frozen upload is stopped. `0` disables the circuit breaker |
| `cli_stall_max_kills` | `0` | Consecutive freezes tolerated on one destination before skipping a pass. `0` = unlimited |
| `mass_delete_guard` | `true` | Mass-deletion guard. Written as `true` when a new installation creates the file. Absent from a file that already exists, it is read as off: an installation from before this setting keeps the guard off, as it was. Every deletion is taken as intended while it is off |
| `max_delete_min` | `20` | With the guard on: minimum number of items in one remote folder that arms the refusal (together with the ratio). A deleted folder counts with everything under it. A bad value falls back to 20 |
| `max_delete_ratio` | `0.5` | With the guard on: fraction of what that folder holds on Proton above which the pass trashes nothing there. Stored as a fraction (0 to 1); ⚙ Configuration shows and takes it as a whole percentage (50). A bad value falls back to 0.5. Applies to every mapping |
| `create_thumbnails` | `true` | The CLI makes a thumbnail when it sends a file it can preview (an image, for example). `false` = every upload passes `--skip-thumbnails` (⚙ Configuration: “Create thumbnails when sending”). Files already on Proton are not touched |
| `tray_enabled` | `false` | Status icon in the system tray (see below) |
| `seen_news` | `0` | Internal: the level of news the editor has already shown. The "What's new in this version" window opens once when it is older than the code's, on an existing installation only |
| `nas_service_account` | `""` | NAS account the NAS watcher runs as. When set, "💾 Install / Update" builds the `proton-nas-watch.service` file for it and drops it with the scripts. Empty = nothing is built: a hand-written service file is left alone |

Changes apply at the **next launch** of the GUI and the **next restart** of the daemons (like the language). The file is written atomically and **preserves unknown keys**.

**Data folder.** The sync database (local cache included), the real-time queue and the logs live under `~/.proton-drive-sync/` (`<name>.sync.sqlite`, `queue/`, `realtime.conf`, `failures.log`, `renamed-extensions.log`, `proton_sync.lock`). `cache/` only keeps the old cache file moved into the database, for 30 days.

**Path hygiene.** The locations of the scripts themselves (engine, watchers, run logs) are **not** settings: each file derives them from its own location (`__file__`, as `i18n.py` always did). Installing the whole folder elsewhere (`/opt/…`, another home) works without configuring anything.

**Status icon in the system tray** (`tray_indicator.py`). A circular double arrow near the clock: **purple** = daemons running + Proton session valid; **purple with an amber "!" badge** = daemons running but NAS scripts are pending deployment (see "NAS script drift alert" below); **grey with a red X** = daemons running but either the session is expired/keyring locked, or some folders are not being backed up (see "Folders that cannot be read"); **grey** = daemons stopped. (Priority: stopped > session expired > folders not backed up > scripts pending > running.) The last two share the red-X motif on purpose — a fifth drawing would have diluted the signal without telling anyone more; the **tooltip lists every condition that is currently true**, not only the one that won the priority chain, and names the folders concerned. Only conditions whose cause can be named are reported: an unreadable folder, or a mapping root that no full pass has ever analyzed (reported after two hours, so that a newly added mapping awaiting its scheduled pass raises nothing). Left click = open the editor; right click = menu. Enabled through the "System tray" checkbox in ⚙ Configuration… (immediate start + session autostart via `~/.config/autostart/`; on disable, the applet shuts itself down). Technically: XApp.StatusIcon (libxapp — native on Cinnamon/MATE/Xfce; packages `python3-gi` + `gir1.2-xapp-1.0`, preinstalled on Mint). The applet **never** contacts Proton: it only reads the `status.json` heartbeat the consumer rewrites every cycle in `~/.proton-drive-sync/` — zero extra probes, zero keyring contention. Accepted nuance: the consumer's auth probe only happens when there is work to do; when idle, the icon reflects the last known state.

**Stable NAS identity (`account_name`).** The configuration copy and marker queue on the NAS carry an identity **decoupled from both the mappings file name and the Proton account**: the persistent `account_name` setting. Default, seeded automatically at the right moment: the existing units' identity on an upgrade (historical installations preserved); otherwise, on a fresh install, a **neutral unique name `user{n}`** claimed on the NAS **at first real use** (first push or service installation) via `mkdir queue/user{n}` — an operation that is **atomic even on NFS**: two workstations bootstrapping at the same instant cannot win the same number. Customizable in ⚙ Configuration; if the old name exists on the NAS, the app then offers a **migration** (a simple rename of the queue and copy — markers preserved), and reminds you to restart the services. Whatever the local file is called, the push always writes `config/mappings-<identity>.json` and the consumer always reads `queue/<identity>`: **one real-time queue per person**, stable for life — renaming the local file is a non-event on the NAS side (no more ghost queues). Daemons never resolve the address themselves (the session may be locked when they start): they read the setting, seeded by the GUI.

**Proton account change (guard rail).** Every cache carries an **account stamp** (reserved `__meta__` key: the address of the account it was built for). At the start of a pass, the engine compares the stamp with the actually connected account: if they differ, it **refuses the pass** (code 4, `[account-changed]` tagged message, nothing touched) — trusting the cache would yield a silently incomplete backup, and ignoring it would re-upload everything unannounced. The way out: **"Prime the cache"** or **"Reset"** from the GUI (these actions pass `--accept-account-change` to the engine) — the old cache is discarded, re-stamped, and the destinations are (re)created on the new Drive. The real-time consumer recognizes the refusal: a single "⛔" waiting line in the journal, markers preserved, grey + X tray icon; automatic resume once resolved. **Old caches without a stamp remain valid as-is**, stamped along the way — no re-priming needed on an existing installation.

**Active file change (guard rail).** At "Install/Update", if the file differs from the one in the units, **every change asks for confirmation** (markers may arrive at any moment — no "zero pending" exemption): the dialog quantifies pending markers, **including those targeting folders NOT covered by the new file** — those will be discarded ("⊘" journal lines) and can only be recovered by reloading the old file for a manual or scheduled pass. Two outcomes: *Confirm the change* or *Cancel (keep the current file)*. The local queue self-cleans (marker with no mapping → ignored, visible "⊘" line); at startup, the NAS watcher reports (without touching) any orphan queue still holding markers — a possible historical leftover.

**Automatic script sync to the NAS.** On every real-time "Install/Update", the workstation pushes to `proton-sync/` on the NAS the files the NAS watcher depends on (`nas_watcher.py`, `local_watcher.py`, `config.py`, `i18n.py`, `paths.py`, `mount_check.py`, `nas_selftest.py`, `nas_selftest_watcher.py`, `mapping_keys.py` + `locale/`), as a differential copy (only changed files), and writes `settings.json` there with the interface language (the only setting the NAS reads). This avoids the partial-deployment trap — a stale `config.py` on the NAS puts the service into a silent crash loop. When `nas_service_account` is set, it also **builds** the `proton-nas-watch.service` file for that account and that folder (the path as the NAS sees it, read from the NFS mount) and drops it next to the scripts. It is never installed remotely (that needs sudo): when its content changes, the install message gives the full command to run on the NAS (copy into `/etc/systemd/system/`, `daemon-reload`, `enable`, `restart`).

**NAS script drift alert.** "Install/Update" is not used day to day (the daemons reload themselves): without an alert, the NAS could keep stale code with nothing saying so. The consumer periodically compares (at startup then every ~5 min, only when the NAS is reachable) the workstation's scripts and catalogs against their NAS copies — by sha256, over the exact same files the push would copy — and records the verdict in `status.json`. On a mismatch: the **tray icon** switches to the purple motif with an **amber "!" badge**, and the **real-time window** shows a warning in section 4 ("⚠ NAS scripts out of date — run Install/Update to push them, then restart the NAS watcher"). Both displays read the **same field** (a single source of truth). A single click on **Install/Update** pushes the files; the next check, seeing them in sync, **clears the alert on its own** (the push happens **before** the daemons restart, so the consumer's startup check already sees the NAS up to date). The alert never lights up in local-only mode or when the NAS is absent — nothing to push by design.

**Restart after a code update (workstation).** A program that keeps running keeps the code it loaded at startup, even after new files are dropped into the application folder. The real-time consumer, the local watcher and the tray icon therefore watch the application's code (date and size of each `.py` and `.mo`) and restart themselves onto it, in place (same process, nothing for systemd to report), once the new files have stayed unchanged for one minute and all compile. The consumer checks between two cycles, never during a pass; the watcher at its periodic mount re-scan; the icon at its refresh. The main window shows a yellow reminder, "The application was updated: close and reopen this window.", and reopens itself as soon as nothing would be lost: no unsaved mapping change, no sync, priming or reset running, no other window open. The next time it opens, it lists once what restarted and when ("Update applied"). The NAS watcher is not concerned: it still needs `sudo systemctl restart proton-nas-watch.service`, and the alert above says so.

**NAS side**: `nas_watcher.py` no longer has a hard-coded prefix list (`/media/nas1`…) — it filters on the **`source_kind == "nfs"`** field already present in every pushed mapping (same information, zero duplication). Its base folder remains configurable via `--config-dir`/`--queue-dir`. With no NAS mapping at all, it waits instead of exiting: it answers correspondence tests, says in its log whether nothing was pushed or every mapping is local, and picks up the first NAS mapping pushed within 30 s.

---

## The command line

```bash
cd <application folder>
python3 proton_sync.py mappings-me.json 2>&1 | tee logs/sync-$(date +%Y%m%d-%H%M).log
```

Options:

- `--dry-run`: shows what would be done without transferring anything (and without touching the cache)
- `--verify-hash`: compares all equal-size files by SHA1, without trusting the last pass (slower, reads every file; bypasses the cache; occasional use, monthly for example). On a two-way mapping, runs the full check (`--twoway-full-check`)
- `--ignore-cache`: forces a full re-check on the Proton side (rebuilds the cache on the fly); without the record of the last pass, equal-size files are compared by SHA1, hence read in full
- `--delete`: **master switch** for deletion propagation. Without it, no deletion. With it, every mapping with `allow_delete: true` propagates its local deletions to the Proton trash, subject to the mount guard. A name excluded on that mapping is removed from Proton too, unless the mapping asks to keep it (`excluded_remote`: `keep`, the checkbox in the mapping dialog). Global exclusions always remove the remote copy. If the mass-deletion guard is on (it is off by default), a folder that would lose too much at once is left untouched. Always test with `--dry-run` first.
- `--allow-mass-delete`: with `--delete`, turns the mass-deletion guard off for this whole run only, even when the setting is on.
- `--allow-mass-delete-in <remote folder>`: like `--allow-mass-delete`, but only for that remote folder (the Proton path shown by `[delete-guard]`). Repeat it for several folders; every other folder stays guarded. The editor passes it after you accept the offer that follows a refusal.
- `--subpath <folder>` + `--mapping-source <source>`: processes only **one subfolder** of a given mapping, instead of sweeping everything. Deletions follow the same rules as a full pass, including `excluded_remote`. Used by the real-time layer (the consumer launches the engine targeted at the folder that just changed).
- `--install-probe`: downloads and installs the events probe that this version of the code expects (see "[The events probe](#the-events-probe)"), then exits — code 0 = installed, code 1 = not installed.
- `--twoway-full-check`: lists the whole Proton side of the two-way mappings and runs them once, also when the probe fails.
- `--check-auth`: probes **only** authentication (is the keyring unlocked?) then exits — code 0 = OK, code 2 = locked. Doesn't take the lock, syncs nothing, doesn't touch the cache. Used by the real-time consumer to avoid launching passes doomed to exit code 2 while the session isn't open (reuses the engine's exact test, no duplicated logic).
- `-v` / `--verbose`: also shows `unchanged` files, cache skips, and the raw JSON of each folder's first element
- `--no-rename-ext`: **disables** extension normalization (see below; on by default).
- `--only-source <source>`: restricts a full pass to the mappings whose source is listed (repeatable). Priming and *Run sync* on a selection use it.
- `--reset-source <source>`: resets these mappings (repeatable): purges their cache entries, then rebuilds them with a targeted `--delete` pass, like priming. `--wipe-remote`, with it only, first moves their Proton folder to the trash.
- `--accept-account-change`: accepts a change of Proton account (see "Proton account change"). Priming and reset pass it by themselves.
- `--check-lock`: only says whether another pass holds the lock — code 0 = free, code 1 = held.
- `--export-cache-json`: before going back to an earlier version, writes the JSON cache file back from the database and removes the migration mark (see "[Local cache](#local-cache-major-optimization)"). Syncs nothing.
- `--twoway-reset`: with `--only-source`, forgets what these two-way mappings remember, then reconciles them as on the first pass: what is only here is uploaded, what is only on Proton is downloaded, nothing is deleted.
- `--twoway-poll` and `--twoway-local <folder>`: used by the real-time consumer (the poll, and a two-way pass limited to one local folder).

**Exit codes**: 0 = finished without failure; 1 = lock held, or the CLI does not start; 2 = authentication impossible; 3 = `--subpath` on a folder not analysed yet; 4 = Proton account changed; 5 = pass finished with at least one failure or one refused deletion; 6 = two-way sync paused (poll); 7 = poll skipped, another pass holds the lock. The last line of a pass is a `[run-result]` JSON object (code, mode, counters); `~/.proton-drive-sync/last-run.json` keeps the last full pass and the last `--subpath` pass.

---

## The Proton CLI: what to know

### Roots available on Proton Drive

`filesystem list /` returns the account roots:

```
/my-files               <- main personal space (the one we use)
/devices                <- files deposited by the official sync clients
                           (contains "Windows DESKTOP-01" and "Windows MYPC_VM"
                            from previous WinBoat installations)
/shared-by-me
/shared-with-me
/trash
/albums
/photos
/photos-shared-by-me
/photos-shared-with-me
/photos-trash
```

**Sync to `/my-files`, not `/devices`.** The `/devices` section is reserved for official sync clients (each subfolder carries its own machine metadata). Writing there via the CLI would risk conflicts with the native Linux client. `/my-files` is the canonical, stable space; sharing with another person is done from the web interface.

### Syncing into a "Shared with me" folder

A mapping can also target a folder someone shared with you (`/shared-with-me/...`) — for instance a collaborative space with one subfolder per person. What works there depends on the CLI version:

- **CLI 0.5.0 and later**: uploads, in-place updates and **deletions** all work. A deleted item goes to the **owner's** trash, not yours.
- **Older CLI**: deletions are not supported there. The mapping editor detects such destinations and locks the mapping to upload-only — not out of caution, but because each attempt would fail one by one while walking down the tree, needlessly lengthening the pass.

> **⚠ Deletion on a shared folder is potentially destructive.** A mapping writes into `<destination>/<name of your source folder>`, so that **subfolder** — not the whole shared folder — is what deletion acts on. With deletion enabled, everything inside it (and its own subfolders) that is missing locally is deleted and sent to the **owner's trash**, including files other people put there. Neither the rest of the shared folder nor the rest of the Drive is affected. Only enable it on a folder you are the sole contributor to, as a one-way delivery to its owner. Any other use risks erasing someone else's work. The application asks for an explicit confirmation when you enable deletion on such a destination, and again if you ask a reset to empty its remote folder.

Two things are unchanged regardless of version. If the owner granted read-only access, nothing can be written at all: rather than attempting every file and failing on each one, the engine stops that mapping at once with a single message inviting you to request access — the rest of the pass continues normally. And top-level locations (`/my-files`, `/shared-with-me`, `/photos`, `/devices`) are fixed virtual roots: they always exist and cannot be created, so the engine never tries and simply descends into them.

### JSON structure returned by the CLI

`filesystem list -j` returns JSON. Key fields to extract (nested `{ok: true, value: ...}` wrappers must be unwrapped):

```json
{
  "name": {"ok": true, "value": "file-name.pdf"},
  "type": "file",
  "totalStorageSize": 1500256,
  "modificationTime": "2026-05-29T16:44:25.000Z",
  "activeRevision": {
    "ok": true,
    "value": {
      "claimedSize": 1500196,
      "claimedModificationTime": "2016-02-29T21:42:04.000Z",
      "claimedDigests": {
        "sha1": "3910e3b8a6898cd995dd324f1cf1a65581b5c516",
        "sha1Verified": false
      }
    }
  }
}
```

**Important pitfalls** (confirmed in practice):

- `totalStorageSize` = the **encrypted** size stored on Proton's side (encryption overhead). Does **not** match the local size of the original file. **Do not use for comparison**: everything would be uploaded again.
- `activeRevision.value.claimedSize` = the size of the original file as declared by the client at upload time. **This is the value to compare** against `os.path.getsize(local)`.
- `claimedDigests.sha1` = SHA1 hash of the original content. Enables content verification independent of the modification date (useful to detect music tag changes that preserve date and size).
- `activeRevision.value.claimedModificationTime` = the modification date the file had **on disk** at upload time, truncated to the millisecond. Not to be confused with `modificationTime` (top level), which is the server's clock on receipt and says nothing about the file.

### Useful CLI commands

```bash
# Authentication (opens the browser)
./proton-drive auth login

# List the account roots
./proton-drive filesystem list /

# Folder creation (parent + name as two separate arguments)
./proton-drive filesystem create-folder /parent/path FolderName

# List with JSON output
./proton-drive filesystem list -j /remote/path

# Upload with conflict strategy
./proton-drive filesystem upload -f replace -d merge file1 file2 /remote/path
```

Available conflict strategies: `merge`, `keep-both`, `replace`, `skip`. `-f` for files, `-d` for folders, `-c` for both.

`upload --file-conflict-strategy replace` uploads the file again unconditionally, even when it is identical on the server: this is why the engine decides beforehand what must go. The CLI treats paths on an NFS mount as local paths.

---

## Internationalization (i18n)

The application is translated into **six languages** (English, French, German, Spanish, Italian, Portuguese), via **GNU gettext** (standard Python module):

- **Source language = English** (the code's strings, `msgid`) — GitHub convention: future translators start from English. Each language has its catalog `locale/<language>/LC_MESSAGES/proton-sync.po` (the translation source, editable with Poedit), compiled into `.mo` (shipped binary); the template is `locale/proton-sync.pot`.
- **Language resolution**, identical everywhere (GUI, engine, daemons) via `i18n.py`: **1)** explicit preference in `settings.json` (`{"language": "fr"}`) → **2)** otherwise the system language (`LANG`) → **3)** otherwise English. The language choice in ⚙ Configuration writes `settings.json`; the change applies at the GUI's **next launch** and at the daemons' **next restart**.
- **NAS case (no GUI)**: the NAS keeps its settings beside its scripts, in `/home/nasuser/proton-sync/settings.json` (the move to `~/.config` is for desktops only). "💾 Install / Update" writes the interface language of the account that pushes into that file, along with the scripts and `locale/`, so the NAS follows the language chosen in ⚙ Configuration with nothing to edit by hand (with "auto", the language the interface is shown in). Restart the NAS watcher to apply it; the install message gives the command. When several accounts share the NAS, the last one to push sets the language. Without that file, the NAS watcher follows the NAS's system language. Without `i18n.py`/`locale/`, nothing breaks: messages stay in English (guarded import, same pattern as `mount_check`).
- **External programs**: zenity (calendar) is launched with an adjusted locale environment (`i18n.subprocess_env()`) so its own UI follows the chosen language rather than the system's. Limitation: displaying a language requires its locale to be **generated** on the system (`locale -a`).
- **systemd unit descriptions**: generated **in the current language at "Install / Update" time**, then frozen inside the `.service`/`.timer` files (the nature of systemd). The scheduled units the application generated are rewritten in the current language the next time the editor opens; for the real-time units, redo an Install/Update after a language change.
- **`build_locales.sh`**: a **development** tool only (recompile the `.po` files after editing; requires the `gettext` package). Never required in production.

**Contributor notes** (lessons learned the hard way):

- **Never use `_` as a throwaway variable** (`ok, _ = f()`) in a marked file: it shadows gettext's `_` for the whole function (`UnboundLocalError`). Use `_err`, `_x`, etc. Systematic audit before shipping.
- **Detections decoupled from displayed text**: everything machine-parsed goes through **stable tags** outside translation (`[subpath-excluded]`) or **multilingual marker lists** (`"Terminé."`/`"Done."` in `_parse_result`) — never through the translated string alone.
- No `_(f"...")`: interpolation would happen before translation. Use `_("... {x}").format(x=...)`.

---

## Project files

- `proton_mapping_editor.py` — the interface: the only script to run
- `setup_wizard.py` — setup assistant
- `proton_sync.py` — engine and command line
- `twoway.py`, `twoway_events.py`, `syncdb.py`, `local_cache.py` — two-way mode, events probe, sync database and the local cache it holds
- `mount_check.py`, `mapping_keys.py` — **required next to `proton_sync.py`**: without them, every deletion is refused
- `config.py`, `paths.py`, `i18n.py`, `code_update.py` — settings, paths, translation, restart after an update (**required next to the other `.py` files**; `config.py`, `paths.py` and `i18n.py` on the NAS too)
- `schedule_manager.py` — systemd units of the schedule
- `local_watcher.py`, `realtime_consumer.py`, `realtime_manager.py` — real time on the computer
- `nas_watcher.py`, `nas_selftest.py`, `nas_selftest_watcher.py` — real time and the correspondence test on the NAS
- `tray_indicator.py` — system tray icon
- `locale/` — translation catalogs (computer and NAS)
- `build_locales.sh` — development tool: recompiles the catalogs
- `build_pdf.py`, `test_glyphes.py` — development tools: PDF of the documentation, glyph display check
- `tests/`, `scripts/test.sh`, `docs/dev/TESTING.md` — the test suite and its documentation
- `events-probe/` — building and publishing the events probe
- `settings.example.json` — example settings
- `INSTALLATION-systemd.md`, `INSTALLATION-realtime.md` — installation guides for scheduling and real time
- `Temporary-files-exclusions.md` — catalogue of exclusion patterns per software

---

## Updating from an earlier version

These points only concern an existing installation, updated from a version older than the one given.

**To the two-way version** (the first one with two-way mappings and the events probe):

- **The cache leaves its file.** The first real pass moves `~/.proton-drive-sync/cache/<name>.cache` into the database `~/.proton-drive-sync/<name>.sync.sqlite` (table `local_folders`, one row per folder, the entry as it was in the file; the old `__meta__` key under `local:meta` in the `meta` table). The file is renamed `<name>.cache.pre-migration`, never read or written again, and deleted 30 days later. A script of yours that read the file must read the database, for instance with `local_cache.read_all()`, which returns the same dictionary as before. A script that wrote it would no longer have any effect. The details are in "[Local cache](#local-cache-major-optimization)".
- **Code changed by hand is replaced.** The update touches the engine, the editor and most modules, and adds new ones (`local_cache.py`, `twoway.py`, `twoway_events.py`, `syncdb.py`). Carry your changes over to the new files rather than the other way round.
- **Several accounts on one NAS.** "💾 Install / Update" pushes the NAS scripts, shared by every account that uses them. If one account stays on an earlier version, its editor reports NAS scripts that differ from its own, and pushing again would put the earlier version back on the NAS for everyone. Update every account, then push once.
- **The probe needs its own sign-in.** At the first start, the "What's new in this version" window offers to install and connect it: Proton asks for your credentials a second time. The *Tracking* column then shows ⏳ until each mapping is checked (*🔍 Check these folders*, about 4 s per folder).
- **The mass-deletion guard stays as it was.** New installations start with it on. Yours keeps the choice saved in ⚙ Configuration, or stays off if you never saved one: the update changes nothing in what a pass does. With it on, a pass that would send to the trash at least 20 items and more than half of one Proton folder is refused in that folder, and so is, in a two-way mapping, the deletion here of that many files removed on Proton. To turn it on: "Enable the mass-deletion guard" in ⚙ Configuration.
- **Going back.** Before installing an earlier version again, run `python3 proton_sync.py <mappings file> --export-cache-json`: the earlier version finds an up-to-date cache.

**Older versions:**

- **Before v1.17.0: run one SHA1 check.** Those versions stopped at the size: a file modified at equal size was not uploaded, and its folder was still recorded in the cache as synced. These stale copies stay on Proton until the file changes again. Run once a pass with "SHA1 check" ticked and "Test (dry-run)" unticked, on all the mappings. The mapping then shows ✅✅ in *Ready*. Checks made before this note existed are taken once from the window's logs (`logs/`, passes from October 3, 2026 on, finished without failure).
- **Before v1.18.0: restart by hand once.** The automatic restart after a code update does not exist yet: after installing a newer version, use "💾 Install / Update" once and restart the tray icon.
- **Old data locations.** At the first launch, the old `~/.proton_sync_cache`, `~/.proton_sync` and `~/.proton_sync.lock` are renamed into `~/.proton-drive-sync/`: instantaneous, content untouched, no cache re-scan.
- **`settings.json` next to the scripts.** It is no longer read; when it is the only one, the first launch copies it once into `~/.config/proton-drive-cli-sync/` (see "Settings"). A backup of the scripts folder no longer holds the settings.
- **Caches without an account stamp**: valid as they are, stamped as passes go.
- **Old mappings file format** (a plain list): still read.

---

## Acknowledgements

Equal-size detection originates from the fork [MehdiMamas/proton-drive-cli-sync](https://github.com/MehdiMamas/proton-drive-cli-sync): its analysis is what found that a file modified without a size change was never sent again, and the order of checks adopted here is its own.
