🇬🇧 English | 🇫🇷 [Français](INSTALLATION-systemd_fr.md)

# Scheduling the Proton Drive sync with systemd (--user timer)

Scheduling runs a **full pass** of every mapping of a file, at a fixed time: upload
mappings and two-way mappings. With real time in place, this pass is a **safety
net**: it reconciles what real time did not handle and builds the tree of the
mappings that are not ready yet.

The pass needs the **secret keyring unlocked**, where the CLI and the events probe
keep their sessions, and so an open graphical session. This is why scheduling is a
systemd `--user` timer, which runs in the context of the user's session, and not a
cron job. If the session is not open when the timer fires, the engine detects it,
exits cleanly (code 2) and tries again at the next trigger — no hang, no corruption.

> **The simplest: the editor's "⏰ Schedule…" window.** It installs and sets up the
> timer in one click — it **generates** `proton-sync.service` and
> `proton-sync.timer`, reloads systemd and enables the timer — and lets you choose
> the **frequency** (daily, **weekly** with day and time, or hourly) as well as
> deletions (Option A or B, see below). The manual procedure below remains valid as
> a **fallback**, or to understand what the application does.
>
> For the **real-time layer**, see `INSTALLATION-realtime.md`.

---

## Before you start: where to put the Proton CLI binary

The application does not sync by itself: it drives the official `proton-drive`
binary, which you download separately. It looks for the binary in this order:

1. the `PROTON_DRIVE_CLI` environment variable, if it is set;
2. the **"Path to the proton-drive binary"** field of the **⚙ Configuration**
   window;
3. `<application folder>/proton-drive`, if that file is executable;
4. the `proton-drive` command, if it is installed on the system (`PATH`).

**The simplest**: put the binary **next to the application** (step 3), or install
it on the system (`PATH`). To keep it elsewhere, fill in the Configuration field.

> **If you change this path AFTER installing the services**, reinstall them
> ("💾 Install / Update" button, or by rewriting the units by hand): the systemd
> units embed the path **when they are created** and would otherwise keep pointing
> at the old location.

The events probe is looked for next to the scripts, then in `~/.local/bin`, then on the `PATH`. `~/.local/bin` is looked at by name, because a service started before the session opens does not always have it on its `PATH`.

---

## Where the settings live

The settings are in `~/.config/proton-drive-cli-sync/settings.json`
(`$XDG_CONFIG_HOME/proton-drive-cli-sync/settings.json` when that variable is set).
A backup of the application folder does not include them: add
`~/.config/proton-drive-cli-sync` too. `PROTON_SYNC_SETTINGS`, when set, names this
file instead.

---

## Manual installation (fallback) — for each Linux user

Run the commands below **in the session of the user concerned** (logged in
graphically, keyring unlocked). Do not use `sudo` — everything happens at user
level. In the examples, the application is in `~/proton-drive-cli-sync` and the
mappings file is called `mappings-me.json`: adapt both.

### 1. Write the service

```bash
mkdir -p ~/.config/systemd/user
nano ~/.config/systemd/user/proton-sync.service
```

Paste this content, adapt the paths of `ExecStart`, then save. `%h` stands for
your home folder.

```ini
[Unit]
Description=Proton Drive sync
After=network-online.target
StartLimitIntervalSec=1h
StartLimitBurst=6

[Service]
Type=exec
ExecStart=/usr/bin/python3 %h/proton-drive-cli-sync/proton_sync.py %h/proton-drive-cli-sync/mappings-me.json
SuccessExitStatus=0 2 4
RestartPreventExitStatus=5
Restart=on-failure
RestartSec=120
RuntimeMaxSec=6h

[Install]
WantedBy=default.target
```

If the CLI binary is neither next to the application nor on the `PATH`, add to the
`[Service]` section a line
`Environment=PROTON_DRIVE_CLI=/path/to/proton-drive`.

### 2. Write the timer

```bash
nano ~/.config/systemd/user/proton-sync.timer
```

Paste this content, then save:

```ini
[Unit]
Description=Triggers the Proton Drive sync

[Timer]
OnCalendar=*-*-* 03:00:00
Persistent=true
RandomizedDelaySec=300

[Install]
WantedBy=timers.target
```

### 3. Reload systemd and enable the timer

```bash
systemctl --user daemon-reload
systemctl --user enable --now proton-sync.timer
```

### 4. Check that the timer is armed

```bash
systemctl --user list-timers proton-sync.timer
```

You should see the next trigger (NEXT).

### 5. Test the service right away

```bash
systemctl --user start proton-sync.service
```

Then look at the result:

```bash
systemctl --user status proton-sync.service
```

```bash
journalctl --user -u proton-sync.service -n 50 --no-pager
```

---

## Running even without an active graphical session (linger)

By default, `--user` services stop when the user logs out. Enabling *linger* keeps
them alive outside a session, and starts them again when the machine boots. **This
command needs administrator rights (once, per user)**:

```bash
sudo loginctl enable-linger <user>
```

Linger keeps the services running, not the keyring: it stays locked until the
session is opened. With linger alone, the engine therefore runs but exits cleanly
with code 2. This is intended: no hang, just a skipped pass until the session is
opened again.

To check the linger state:

```bash
loginctl show-user <user> | grep Linger
```

---

## Behavior when the session is not open

If the timer fires while the user's session is not open (keyring locked):

1. The engine runs its authentication test (`filesystem list /`) at startup.
2. It fails (keyring locked).
3. The engine shows a clear message and exits with **code 2**.
4. systemd treats it as a success (thanks to `SuccessExitStatus=0 2 4`), so the
   service is not marked "failed".
5. The cache is untouched, the lock is released.
6. At the next trigger, a new attempt.

The events probe needs the same keyring. If only the probe cannot read the stream,
the two-way mappings are paused for that pass, with a line saying why, and the
upload mappings run normally.

---

## Collision with real time (automatic restart)

The scheduled pass and the **real-time consumer** share the lock
`~/.proton-drive-sync/proton_sync.lock`: never two passes in parallel. If the
consumer holds the lock when the timer fires (for example a phone backup in the
middle of the night woke up real time), the scheduled engine exits with a
**failure (code 1)**.

So that this does not skip the whole pass, the service is `Type=exec` with
`Restart=on-failure` and `RestartSec=120`: systemd **restarts it automatically
about 2 minutes later**, the time for the consumer to finish and release the lock.
`StartLimitBurst=6` (over `StartLimitIntervalSec=1h`) bounds the attempts to avoid
any loop if the problem persists. Code 2 (locked keyring) stays a success and
therefore does **not** cause a needless restart.

To watch a restart after a real collision:

```bash
journalctl --user -u proton-sync.service --since today --no-pager
```

You will see a failure (`status=1`) followed, about 2 minutes later, by a new
"Starting…" then a successful "Finished…".

---

## Exit codes

The scheduled service runs a full pass. These are the engine codes that matter for this unit:

| Code | Meaning | systemd |
| --- | --- | --- |
| 0 | Pass finished, nothing failed | success |
| 1 | Lock held by another pass, or the CLI cannot start | `Restart=on-failure` (bounded) |
| 2 | Authentication failed (locked keyring or Proton/network outage) | `SuccessExitStatus`, no restart |
| 4 | Proton account changed; nothing was synced | `SuccessExitStatus`, no restart |
| 5 | Pass finished, but at least one upload, listing, unreadable folder, permission refusal, folder skipped after a stall, trash operation, refused deletion or missing source failed | unit **failed**, `RestartPreventExitStatus=5` so that systemd does not restart it. The next timer, or the real-time cycle, tries again |

Code 3 only concerns `--subpath` when the folder has not been indexed yet, and code 6 the real-time poll when two-way sync is paused. The scheduled unit uses neither.

The last line of a pass is a `[run-result]` JSON object (exit code, mode, counters). `~/.proton-drive-sync/last-run.json` keeps the last full pass and the last `--subpath` pass separately.

Units written by an older version may lack `RestartPreventExitStatus=5`, or carry an outdated description. Opening the mappings editor rewrites them from the mappings file, the time and the `--delete` already installed. The engine path on `ExecStart` and `PROTON_DRIVE_CLI` stay as they are; only "💾 Install / Update" changes those two paths. If you never open the editor, rewrite them once yourself, from the application folder:

```bash
python3 schedule_manager.py --refresh-units
```

```bash
systemctl --user cat proton-sync.service | grep RestartPreventExitStatus
```

You should see `RestartPreventExitStatus=5`.

---

## Run history

The **"📜 Run history…"** button of the Schedule window gives access to the
scheduled service's journal with no command to type:

- **last run** by default — isolated by its **start line** in the journal
  (reliable even after a reboot, unlike systemd's state, which is cleared at each
  reboot);
- **summary** at the top: date and result ("✅ success", "❌ failure (code 1)" =
  lock collision, "⏹ interrupted"), recognized whatever the language of the
  history;
- **date picker** (calendar) for a given day.

No file is created: the application reads the **systemd journal**, which systemd
bounds and purges itself — several months of history in practice. Command-line
equivalents:

```bash
journalctl --user -u proton-sync.service -n 200 --no-pager
```

```bash
journalctl --user -u proton-sync.service --since "YYYY-MM-DD" --until "YYYY-MM-DD 23:59:59"
```

---

## Changing the time or frequency

**The simplest is the "⏰ Schedule…" window** (Frequency menu: Daily / Weekly /
Hourly, plus day and time), then "💾 Install / Update". It rewrites `OnCalendar`
and re-arms the timer. Equivalent manual method: change the `OnCalendar=` line of
`~/.config/systemd/user/proton-sync.timer`, then:

```bash
systemctl --user daemon-reload
systemctl --user restart proton-sync.timer
```

`restart`, not `start`: a `start` does not recompute the next trigger (state
`Trigger: n/a`).

Examples of `OnCalendar` values:
- `*-*-* 03:00:00`        -> every day at 3:00
- `*-*-* 03,15:00:00`     -> every day at 3:00 and 15:00
- `Mon *-*-* 03:00:00`    -> every Monday at 3:00
- `*-*-* *:00:00`         -> every hour on the hour

---

## Deletions in the schedule: Option A or Option B

**Essential to understand**: allowing deletion on a mapping is not enough for the
schedule to delete. The engine propagates deletions **only** if `--delete` is on
the service's `ExecStart` line. So the service decides whether scheduling is
additive or a mirror — whatever the mappings file says.

In the "⏰ Schedule…" window, this is the **"Option B — propagate deletions in the
schedule (--delete)"** checkbox, followed by "💾 Install / Update".

### Option A — additive schedule (checkbox unticked)

`ExecStart` without `--delete`:

```
ExecStart=/usr/bin/python3 %h/proton-drive-cli-sync/proton_sync.py %h/proton-drive-cli-sync/mappings-me.json
```

The scheduled pass uploads but never deletes. Deletions only happen when you run a
pass with "Propagate deletions" (or `--delete` on the command line). Cautious mode,
full control.

### Option B — mirror schedule (checkbox ticked)

`ExecStart` with `--delete`:

```
ExecStart=/usr/bin/python3 %h/proton-drive-cli-sync/proton_sync.py %h/proton-drive-cli-sync/mappings-me.json --delete
```

The scheduled pass becomes a true mirror: what is deleted locally goes to the Proton
trash, for each mapping that allows deletion, subject to the mount guard. Safety
nets: the time before the pass to notice a mistake, and the Proton trash, which
keeps items until you empty it.

This checkbox only governs the scheduled pass. In real time, each mapping decides
through its own deletion checkbox ("Allow this mapping to delete on Proton what was deleted locally" in upload mode, "Allow this mapping to propagate deletions both ways" in two-way).

**Before moving to Option B**:
- run several manual passes with deletion, without surprises;
- check that `mount_check.py` and `mapping_keys.py` are next to `proton_sync.py`
  (without them, every deletion is refused);
- decide for each Linux user: each one has its own service.

---

## Periodic SHA1 check — optional

An ordinary pass does not read again the content of a file whose size and date have
not changed. To also catch a change that kept them, run a `--verify-hash` pass from
time to time (in the editor: "SHA1 check"). On a two-way mapping, this option runs
the full check.

To schedule it, create a second service and timer pair, `proton-verify.service` and
`proton-verify.timer`, on the model of steps 1 and 2. In the service, the
`ExecStart` line carries `--verify-hash`:

```
ExecStart=/usr/bin/python3 %h/proton-drive-cli-sync/proton_sync.py %h/proton-drive-cli-sync/mappings-me.json --verify-hash
```

In the timer, the `OnCalendar` line gives the frequency, for example on the 1st of
each month at 2:00:

```
OnCalendar=*-*-01 02:00:00
```

Then `systemctl --user daemon-reload` and
`systemctl --user enable --now proton-verify.timer`.

---

## Language of the units

The `.service` and `.timer` files are generated with their `Description=` in the
**current language at the time of "💾 Install / Update"**, then frozen (that is how
systemd works). After changing the language in ⚙ Configuration, the scheduled
units the application generated are rewritten in the new language the next time
the editor opens; for the real-time units, run "💾 Install / Update" again in the
Real-time window. The "Started …" lines of the journal will then use the new
language (the history does not change). Units written by hand keep their own
descriptions.

---

## Disabling scheduling

In the "⏰ Schedule…" window: "⏸ Disable the timer". From the command line:

```bash
systemctl --user disable --now proton-sync.timer
```
