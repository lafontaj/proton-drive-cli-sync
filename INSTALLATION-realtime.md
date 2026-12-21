🇬🇧 English | 🇫🇷 [Français](INSTALLATION-realtime_fr.md)

# Installation — Real time

> The watchers detect the changes made **here** (on the computer or on the NAS).
> The changes made **on Proton** are picked up by the events probe, every 30 s,
> for the two-way mappings (see "The two-way poll").

Companion to `INSTALLATION-systemd.md`. The real-time layer adds **three daemons**
on top of scheduling: two on the **desktop** (driven from the editor) and one on
the **NAS** (installed on the NAS with two commands, which the application provides).

Guiding principle: **systemd everywhere; each machine keeps its own daemons
alive.** The GUI only drives the local daemons (desktop); it **observes** the NAS
watcher through the NFS queue, without SSH.

## Requirements

- **`pyinotify`** — required on **every machine that watches folders**, whether or
  not you use a NAS. Without it the real-time watcher will not start.

  ```bash
  sudo apt install python3-pyinotify     # Debian / Ubuntu / Mint
  # or: pip3 install pyinotify
  ```

- **The Proton CLI binary must be in place first** (the daemons run it): see
  "Before you start: where to put the Proton CLI binary" in
  `INSTALLATION-systemd.md`.

- **The events probe**, for the two-way mappings and for tracking changes made on
  Proton: see "The events probe" in `README.md`. Without it, upload mappings work
  normally in real time.

---

## 1. Desktop — local watcher + consumer (via the GUI)

Nothing to copy by hand. In the mappings editor:

1. Open the mappings file (`mappings-me.json`…).
2. **"⚡ Real-time…"** button.
3. **"💾 Install / Update"**: creates and starts the two `--user` services,
   pointed at the active mappings file:
   - `proton-watch.service`   → `local_watcher.py`
   - `proton-consume.service` → `realtime_consumer.py`

They restart automatically at session login (`WantedBy=default.target`,
`Restart=on-failure`).

Manual equivalent (for reference), once the `.service` files are written to
`~/.config/systemd/user/`:

```bash
systemctl --user daemon-reload
systemctl --user enable --now proton-watch.service proton-consume.service
# Code update: "enable --now" does NOT restart an already-running service.
# The application does this by itself; by hand, force the reload:
systemctl --user restart proton-watch.service proton-consume.service
systemctl --user status proton-consume.service
journalctl --user -u proton-consume.service -n 50 --no-pager
```

### Persistence outside the session (linger)

As with scheduling, without **linger** the `--user` daemons stop at
logout. The real-time window shows the linger state and reminds you of the
command (admin, once):

```bash
sudo loginctl enable-linger <user>
```

---

## 2. NAS — NAS watcher (on the NAS)

> **Only if you use a NAS.** By default, a fresh install runs in **local-only**
> mode: folders sync straight to Proton Drive, with no NAS. In that case, **skip
> sections 2 and 3** — none of the following is needed. A NAS is enabled explicitly
> in Configuration ("Use a NAS").

The NAS watcher runs **on the NAS** as a **system** service (it must start at boot
without an open session), under a NAS account that can read the backed-up folders
and write into the shared folder. The GUI does not drive it: it sends the watcher
its files, then observes it through the shared folder.

> **Why a system service (not `--user`) and no linger?** The local machine uses
> `--user` services plus *linger* because they live in your graphical session.
> The NAS is different: **no one ever opens a session on it**. A `--user` service
> there would have no session to attach to, and linger is irrelevant. A **system**
> service (`/etc/systemd/system/`, enabled with plain `sudo systemctl enable`)
> starts at boot, runs under its own account, and needs no session and no linger —
> exactly what a headless NAS requires. Do **not** use `systemctl --user` or
> `enable-linger` on the NAS.

**The shared folder.** It is an NFS mount on the desktop, any folder the NAS exports.
The application keeps its files in `proton-sync/` inside it: the watcher scripts,
`locale/`, `settings.json` (the interface language — the NAS never reads
`~/.config`), the service file `proton-nas-watch.service`, and the `config/`
(mapping copies) and `queue/` (markers) folders. The watcher finds `config/` and
`queue/` next to itself: no path is imposed on the NAS.

**With the assistant.** The editor's "Setup assistant…" button (it opens by itself
on the first launch, and the application offers it when you tick "Use a NAS") leads
to the three NAS pages: the shared folder, the path correspondences, then the
watcher. On the watcher page, give the NAS account that will run the service and
click "Send to the NAS": the scripts and the service file, built for that account,
land in `proton-sync/`. The assistant then shows the two commands to run on the NAS,
with the real paths, and "Check the watcher" waits for its answer and tests each
correspondence.

**Without the assistant.** Fill in "NAS account running the watcher" in
"⚙ Configuration…", then click "💾 Install / Update" in the real-time window: the
result is the same, and the closing message gives the command to run. Leave that
field empty if you wrote your service file yourself: nothing is then built or
dropped.

The two commands, on the NAS — here for a shared folder `/home/nasuser`:

```bash
sudo apt install python3-pyinotify
```

```bash
sudo cp /home/nasuser/proton-sync/proton-nas-watch.service /etc/systemd/system/ \
  && sudo systemctl daemon-reload \
  && sudo systemctl enable proton-nas-watch.service \
  && sudo systemctl restart proton-nas-watch.service
```

The second one also applies to an update of the service file. To check the service,
on the NAS:

```bash
systemctl status proton-nas-watch.service
journalctl -u proton-nas-watch.service -n 50 --no-pager
```

**Writing the file yourself.** If you would rather the application did not build
this file, leave the account field empty and create it directly on the NAS. Two
values are specific to your NAS: the account (`User=`) and the `proton-sync` folder
(`WorkingDirectory=` and `ExecStart=`). The example below is for the account
`nasuser` and the shared folder `/home/nasuser`.

On the NAS, open the editor:

```bash
sudo nano /etc/systemd/system/proton-nas-watch.service
```

Paste this content, adapt the two values, then save:

```ini
[Unit]
Description=NAS real-time watcher (Proton Drive) — writes markers
After=network-online.target local-fs.target
Wants=network-online.target

[Service]
Type=simple
User=nasuser
WorkingDirectory=/home/nasuser/proton-sync
ExecStart=/usr/bin/python3 /home/nasuser/proton-sync/nas_watcher.py
Environment=PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Then, on the NAS:

```bash
sudo systemctl daemon-reload \
  && sudo systemctl enable proton-nas-watch.service \
  && sudo systemctl restart proton-nas-watch.service
```

The watcher reads the mapping copies in `proton-sync/config/`
(`mappings-<account>.json`, one per person) — that's what **the editor pushes**
via *Real-time → ⬆ Push mappings to the NAS*. It hot-reloads these copies: a new
push is picked up within 30 s, without restarting the service. As long as no mapping
has its source on the NAS, it waits, answers correspondence tests, and says so in
its log ("No NAS target yet").

> **Scripts vs mappings.** This hot-reload applies to **mappings**. Updating the NAS
> **scripts** themselves (`nas_watcher.py`, `config.py`, the `locale/` catalogs…)
> requires, once pushed, a manual restart of the service:
> `sudo systemctl restart proton-nas-watch.service`. The app flags this for you — an
> "!" badge on the tray icon and a warning in the real-time window — after an
> "Install / Update", with the exact command to copy.

---

## 3. Verifying the full chain

0. **⚙ Configuration… → Test** on each correspondence (or "Check the watcher" in the
   assistant): ● (green). The NAS watcher answers, and each pair points to the same
   folder on both sides.
1. **⚡ Real-time… → ⬆ Push mappings to the NAS**: the indicator turns to ● (green)
   "Up to date on the NAS".
2. **NAS watcher (observation)**: ● (green) "NAS reachable".
3. Modify a file inside a watched source → a marker appears in the queue, the
   consumer processes it after the debounce delay.
4. **Marker queues**: the counter drops back to 0 once processed.

---

## Reminder — real-time settings

- **Delays**: `~/.proton-drive-sync/realtime.conf` (JSON `debounce_seconds`,
  `cycle_seconds`), written by the editor, re-read **live** by the consumer on every
  cycle. No restart needed.
- **Queues**: markers in `~/.proton-drive-sync/queue/` (local) and
  `/media/home_nas/proton-sync/queue/<account>/` (NAS over NFS). The editor counts
  them and can clear them.
- **NAS mode**: the "Use a NAS" setting (Configuration) applies **live** — switching
  local ↔ NAS is picked up within ~30-60 s without restarting the daemons.

---

## Instant detection, delayed sending

Two distinct phases, not to be confused:

- **Detection is instantaneous.** The watchers (inotify) are event-driven: as
  soon as a file moves, the kernel notifies them and the marker is written
  **immediately**. There is no grace delay at this level.
- **The delay is downstream, at consumption.** The `debounce` and the `cycle`
  (default 60 s / 60 s) act on the **consumer**: it groups mature markers and
  **waits** before launching the engine towards Proton.

The debounce is **anchored at the first observation** of a folder, but every new
write into that folder **re-arms** the deadline. In other words, as long as a
folder is actively being modified, it is not considered "stable" and the sync
does not fire: it waits ~`debounce_seconds` **after the last modification**. You
can therefore edit a folder (PDF assembly, batch retouching…) as long as you like
without triggering an upload; the sync only fires once the activity settles.

Practical consequence: seeing dozens of markers pile up while you work is
**normal** — that's the queue filling up while waiting for stabilization. They
then merge into a single sync of the folder (see deduplication below). For a
wider margin, increase `debounce` (GUI section 2); 60 s already covers a normal
editing session since the countdown re-arms on every write.

---

## Who sees what: the two watchers and NFS

Watching is **distributed** between two watchers, and their split comes from a
kernel-level subtlety of NFS.

- The **desktop watcher** (`local_watcher.py`) watches the local sources (ext4)
  **and** the NFS-mounted NAS sources (`/media/nas1…`). All its markers go into
  the **local** queue (`~/.proton-drive-sync/queue/`).
- The **NAS watcher** (`nas_watcher.py`) watches the **NAS's local disk** and
  writes into the **NAS** queue (`/home/nasuser/proton-sync/queue/<user>/`, seen from
  the desktop as `/media/home_nas/proton-sync/queue/<user>/`).

**What the NAS sees of the desktop's NFS writes.** Contrary to popular belief,
the NAS's inotify is not completely blind to writes made by the desktop over NFS.
The NFS server (`nfsd`) executes client requests as genuine local operations on
the NAS disk:

- **Creations, deletions, renames** (*structural*, synchronous operations) →
  **seen** by the NAS's inotify.
- **In-place modifications** of an existing file → **not reliably seen** (the NFS
  client caches data writes and transmits them asynchronously).

It is precisely this last gap — the modifications the NAS misses — that justifies
NFS watching **on the desktop side**: it catches what the NAS cannot see. Rule of
thumb: **the NAS sees the desktop's NFS creations / deletions / renames, but not
in-place modifications; desktop-side watching remains indispensable for those.**

**Double observation, no double upload.** For a structural operation (e.g. PDF
Arranger's atomic write: temp file created then renamed onto the target), **both**
watchers write a marker — the desktop via NFS (local queue) and the NAS locally
(NAS queue). This is not a flaw: the consumer **merges per folder and applies the
debounce**, so these markers resolve into **a single** sync of the affected
folder. No file is transferred twice.

---

## The two-way poll

The watchers only see what changes here. For what changes on Proton, the consumer
runs a **poll** every 30 s (`proton_sync.py <file> --twoway-poll`), when the file
has a two-way mapping, or when the probe is installed and the file has an upload
folder mapping:

- the probe reads Proton's event stream, in a single call for all the mappings of
  the file;
- the two-way mappings receive what changed on Proton: only the folders concerned
  are read and reconciled;
- for the upload mappings, the poll checks that their Proton folder is still in
  place, and records the changes made on Proton by something else than the
  application.

The poll, like the local passes, propagates the deletions of the mappings whose
deletion checkbox is ticked ("Allow this mapping to delete on Proton what was deleted locally" in upload mode, "Allow this mapping to propagate deletions both ways" in two-way); the checkbox of the
"⏰ Schedule…" window only governs the scheduled pass. A quiet poll leaves no trace in
the journal. A full listing of the Proton side, long and rare, is always written
there: the "▶" line of the mapping listed, then the `[full-listing]` line giving
the reason; for a local pass, the reason follows the "→ sync" line. The poll also runs by
itself the pass of a two-way mapping whose exclusions changed, without waiting for
a change here or on Proton: the new exclusions apply within a minute.
A pause (probe missing, not signed in, keyring locked) or a failure is written there
once, and so is the return to normal ("⇄ Two-way sync from Proton resumed."); after
failures, the poll spaces out (up to about six and a half minutes) then gets back to
its pace.

A local change in a two-way mapping follows the ordinary path: the watcher drops a
marker, then the consumer runs a pass of the mapping limited to the reported folder.

---

## Exclusions in real time

The watchers write a marker for **every** change (they do not apply the
exclusions); the **engine** does the filtering, with a guard dedicated to the
real-time mode (`--subpath`):

- the engine tests **every segment** of the targeted path under the mapping root —
  the target itself (`__pycache__`, `logs`) **and its ancestors** (a target
  `.Trash-1000/info` is skipped because `.Trash-1000` matches `.Trash-*`);
- an excluded path is skipped **cleanly**: no upload, no remote folder creation,
  no deletion;
- the emitted line carries the **stable tag `[subpath-excluded]`** (outside
  translation), which the consumer detects to display "🚫 excluded (name
  filtered) — nothing to sync" instead of an ambiguous "✓ ok".

The log therefore keeps a trace of every filtered attempt (the `→ sync` +
`🚫 excluded` pair). The watchers cannot yet avoid creating these markers.

---

## Daemon language (i18n)

The daemons read the language preference at **startup** (cascade:
`settings.json` → system language → English). After a language change in ⚙ Configuration,
restart the daemons to apply it:
`systemctl --user restart proton-watch.service proton-consume.service`.
The journal keeps its history in the original language (a mix is normal after a
switch); the **unit descriptions** displayed by systemd ("Started …") are
rewritten in the current language at the next "Install / Update".

---

## Persistence across a reboot

For real-time to restart after a reboot, **three conditions** must hold, in this
order. A single missing link is enough for everything to wait (the daemons run,
but idle).

1. **Network available at boot.** *System* connection profile — the default for
   wired Ethernet. A "for this user only" profile (common with Wi-Fi, key stored
   in the keyring) only comes up at session login. Check:
   `nmcli -f connection.permissions connection show "<name>"` → empty (`--`) =
   system.

2. **NAS mounted at boot.** *This is the main trap.* If the NAS mounts happen at session login (GVfs/Nemo
   mounts), the daemons start on **empty** mount points and see neither the
   sources nor the marker queue — so nothing syncs until someone opens a
   graphical session.

   **Fix: mount the NFS shares in `/etc/fstab` with `_netdev`** (firm mount at
   boot, after the network). Important: do **not** add `x-systemd.automount`,
   which would only mount at the *first access* — a trap for inotify watchers
   that start before that access.

   ```
   192.168.1.10:/media/nas1  /media/nas1      nfs  _netdev,nofail,rw,hard,proto=tcp,nfsvers=3,exec,auto,acl    0 0
   192.168.1.10:/media/nas2  /media/nas2      nfs  _netdev,nofail,rw,hard,proto=tcp,nfsvers=3,exec,auto,acl    0 0
   192.168.1.10:/home/nasuser    /media/home_nas  nfs  _netdev,nofail,rw,hard,proto=tcp,nfsvers=4.2,exec,auto,acl  0 0
   ```

   Dependent **bind** mounts get
   `bind,x-systemd.requires-mounts-for=/media/nasX` (guarantees ordering: the NFS
   mounts before the bind) and `x-gvfs-hide` (keeps Nemo's sidebar uncluttered,
   especially with two users).

   **Extra net — mount-aware watcher.** Even if a boot race remains (the watcher
   starts before the NFS mount is ready), the local watcher **immediately
   watches** whatever is mounted (the local sources) then **re-scans** the mounts
   — quickly at startup — to add the NAS sources as soon as they appear. It therefore
   does not stay blind to the NAS for the whole session. On the console
   at reboot, you either see the full target list right away, or a ramp-up
   `0 NAS → 🔄 Re-scan: N target(s)` within seconds. It also removes a target
   whose mount goes down (`➖`) and picks it back up if it returns (`➕`).

3. **Keyring unlocked.** The CLI and the probe require the keyring, which only
   opens at **graphical session login** — *not* a console/TTY login. As long as
   no graphical session is open, the consumer probes authentication
   (`proton_sync.py --check-auth`), finds it locked, writes **a single**
   "⏳ Proton unreachable — markers kept, no pass launched. …" line and **keeps**
   its markers (nothing lost) —
   without launching passes doomed to exit code 2, hence no failure bursts in the
   journal. At login, it **resumes automatically** ("🔓 Session opened —
   starting the pass.") and drains the queue. Two-way mappings are paused
   meanwhile.

**Practical consequence:** after a reboot, **each user's graphical session** must
be opened for their queue to drain. Files added in the meantime
(e.g. via SFTP from a phone) pile up in the NAS queue and sync when the relevant
session opens. **This is the intended safety net, not a flaw**: the keyring
protects the Proton credentials at rest. (If a keyring has an *empty* password,
its daemon can sync without a graphical login — more convenient, but credentials
readable at rest. A trade-off to accept explicitly.)

### Checking the chain after a reboot (console, BEFORE login: Ctrl+Alt+F2)

```
# 1. NAS reachable without a session?
ping -c2 192.168.1.10

# 2. NAS actually mounted at boot? (the decisive test)
systemctl --type=mount --all | grep -E 'home_nas|nas1|nas2'   # expected: 3x active/mounted
findmnt /media/home_nas /media/nas1 /media/nas2

# 3. Is the queue visible?
ls /media/home_nas/proton-sync/queue/                          # expected: one folder per person
```

If the three mounts are `active/mounted` and the queue visible **without an open
session**, the mounting is right. All that remains is the keyring, which unlocks
at graphical session login — and the queues drain.

> Diagnostic note: `findmnt` can appear empty right after boot while
> `systemctl --type=mount` correctly shows `active/mounted` — `systemctl` is
> authoritative. And a `#` glued to the start of a command line turns it into a
> comment (the shell ignores it without executing anything).
