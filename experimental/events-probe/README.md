# proton-sync-events — experimental event probe

A small, **read-only** command-line tool that reports what changed inside
Proton Drive folders since its previous run, read from the Drive event stream
instead of walking the whole tree.

It is an **experiment** for the `twoway` branch of proton-drive-cli-sync, whose
two-way mappings use it. It is not part of a release, and it is a third-party
program, **not officially supported by Proton**.

It is built from the sources of the official Proton Drive CLI, in the
[ProtonDriveApps/sdk](https://github.com/ProtonDriveApps/sdk) repository
(MIT licence, see [LICENSE.md](LICENSE.md)), with its own entry point and two
new commands.

## What it keeps to itself

The probe never touches the official CLI's session, cache or event bookmarks:

- **Its own session**, in its own keyring entry
  (`proton-drive-cli-sync/events-probe`). You sign in once with
  `proton-sync-events auth login`, through the browser, as with the CLI.
- **Its own data folder**: `~/.local/share/proton-sync-events`, or the folder
  named by `PROTON_SYNC_EVENTS_DIR`.
- **Its own identity** towards Proton:
  `external-drive-proton_drive_cli_sync@<version>`.

It writes nothing to Drive.

## Commands

```
proton-sync-events auth login
proton-sync-events auth logout
proton-sync-events auth status [-j]
proton-sync-events events changes [-k] [-e] [-j] <folder>
proton-sync-events events changes -s [-k] [-e] [-j] <folder> [<folder> ...]
```

- `-j`, `--json`: one JSON object per run (below).
- `-k`, `--keep`: report the changes without advancing the bookmark; the next
  run reports them again.
- `-e`, `--events`: also list every event read, including those that do not
  concern the folder.
- `-s`, `--shared`: several folders in one run (implied by two folders or
  more); see below.

The first run on a folder, or a run on another folder than the previous one,
only sets the starting point and reports nothing.

## Several folders in one run (`--shared`)

Proton gives one event stream per volume ("My files" is one volume). With
`--shared`, the stream of each volume is read **once** and handed to every
watched folder of that volume, instead of being read once per folder. The
folders are given on the command line, as many as the system accepts for one
command: 500 always fit, even with paths of 4,096 characters.

- Each folder has its own record, with its own bookmark. A folder left out of a
  run is not moved on: when it is named again, it first catches up from its own
  bookmark, then follows the volume's again. So a run on some folders only never
  makes the others miss an event.
- A folder seen for the first time is listed in full. Only **one** such folder
  is listed per run, so that one long first listing does not hold up the
  others; the others answer `"pending": true` and wait for a later run.
- A folder that the single-folder layout already follows (a `changes-state.json`
  placed in `shared/legacy/`, under any name) is taken over from it, without
  listing it again.
- A folder that is not there, not a folder or in the trash answers `"error"`
  and loses its record; the other folders are read.
- A folder no run has named for **30 days** is forgotten, and so is the bookmark
  of a volume no folder uses any more.

Output (`--json`), one entry per folder, in the order given:

```json
{"shared": true,
 "folders": [
   {"folder": "/my-files/A", "initialized": false, "pending": false,
    "eventsRead": 3, "changes": [...], "notes": [], "bookmarkAdvanced": true},
   {"folder": "/my-files/B", "initialized": false, "pending": true, ...},
   {"folder": "/my-files/C", "error": "Node not found: C", ...}
 ],
 "forgotten": []}
```

The fields of each entry are those of a single-folder run (below).

## Is it signed in? (`auth status`)

Says whether the probe has a working session, and for which account. It reads
the account's addresses, which takes a valid session: a session still stored
here but refused by Proton is reported as signed out. It reads no folder and
writes nothing to Drive.

| Exit code | Meaning | `--json` |
|---|---|---|
| 0 | signed in | `{"signedIn": true, "primaryEmail": "...", "emails": ["...", "..."]}` |
| 3 | signed out: no session, or Proton refused it | `{"signedIn": false, "reason": "no-session" \| "session-rejected"}` |
| 4 | could not check (network, server, proxy) | `{"signedIn": null, "reason": "check-failed", "error": "...", "httpCode": 403}` |
| other | the probe could not start, for example the keyring is locked or unavailable; the message is on standard error | none |

`emails` lists every address of the account, primary first, so that a program
can check that the probe and the official CLI are signed in to the same account
even when files were written from a secondary address.

"Session refused" is only reported when Proton refuses to renew the session, a
case in which the SDK forgets it, as any other command would. An HTTP error on
its own is not taken as a refusal: a 403 can come from a proxy as well as from
Proton. Those cases come out as "could not check".

## Output of `events changes` (`--json`)

```json
{"folder": "/my-files/Some folder", "initialized": false, "eventsRead": 12,
 "changes": [
   {"action": "created|modified|revised|moved|removed",
    "type": "file|folder", "path": "relative/to/the/watched/folder",
    "from": "old/path (moves only)", "size": 123,
    "modificationTime": "2026-10-15T20:41:07.000Z", "sha1": "...",
    "reason": "(some actions only)"}
 ],
 "notes": [], "bookmarkAdvanced": true}
```

- Paths are relative to the watched folder. The output carries **no node ids**.
- `modified`: new content (different SHA-1; without SHA-1, size, date or a new
  version). `revised`: a new version with identical content.
- `moved`: renamed or moved inside the folder, with `from`.
- `removed`: trashed, deleted, or moved out of the folder (`reason` says which).
- `bookmarkAdvanced` is false with `--keep`.

## State, and reading safely

The probe keeps its state in its data folder (`changes-state.json`): the event
bookmark, and what it knows of the watched folder's contents. With `--shared`,
the state is under `shared/`: one bookmark per volume (`scopes/`) and one record
per folder (`folders/`), named by hashes, so no file name shows a folder name.
A lock
(`changes.lock`) prevents two runs at once on the same data folder. A network or
server error fails the run without advancing the bookmark.

Without `--keep`, the bookmark advances as soon as the changes are printed. A
program that applies them should therefore:

1. run with `--keep` and apply the changes;
2. run again **without** `--keep` and apply that output too.

The second run reports the same changes again, plus any that arrived in the
meantime, so applying changes must be idempotent. If the program stops between
the two runs, nothing is lost: the next `--keep` run reports everything again.

## Limits

- **Without `--shared`, one folder per data folder.** Watching another folder
  resets the state. Several data folders (`PROTON_SYNC_EVENTS_DIR`) share the
  same session in the keyring, so **never run them at the same time**: the
  session renewal is not locked between processes.
- Built and used on Linux only.

## Build

You need [Bun](https://bun.sh) **1.4.2**, the version the CLI requires. An older
version installs the dependencies without error but leaves the patched
`@protontech/crypto` package incomplete, and the build then fails.

1. Clone the SDK repository at the tag of the CLI version this application is
   tested with:

   ```
   git clone https://github.com/ProtonDriveApps/sdk.git
   cd sdk
   git checkout cli/v0.9.0
   ```

2. Copy the probe into the CLI sources:

   ```
   cp path/to/events-probe/src/proton-sync-events.ts cli/src/
   mkdir -p cli/src/probe
   cp path/to/events-probe/src/probe/*.ts cli/src/probe/
   cp path/to/events-probe/src/credentials/constants.ts cli/src/credentials/constants.ts
   ```

   `credentials/constants.ts` is the only file of the CLI that changes: it gives
   the probe its own keyring entry. Everything else is new.

3. `cli/bun.lock` points at Proton's internal registry. Point it at the public
   one (same versions, same checksums):

   ```
   sed -i 's#https://pkg.protontech.ch/npm/npm-public/#https://registry.npmjs.org/#g' cli/bun.lock
   ```

4. Install the dependencies, in this order:

   ```
   (cd cli && bun install)
   (cd incubating/account/js && bun install)
   (cd client/js && bun install)
   ```

5. Run the tests (55: 28 for the change detection and 17 for several folders,
   on a fake Drive; 5 for the records on disk; 5 for `auth status`):

   ```
   cd cli
   bun test ./src/probe/
   ```

6. Build a single executable:

   ```
   bun build --compile --bytecode --target=bun-linux-x64-baseline --format=esm --minify --sourcemap=none \
     --define 'APP_VERSION="external-drive-proton_drive_cli_sync@0.4.0-alpha"' \
     --define 'SDK_VERSION="js@cli-v0.9.0"' --define 'SENTRY_DSN=undefined' \
     src/proton-sync-events.ts --outfile=release-probe/proton-sync-events
   ```

   The `baseline` target also runs on processors without AVX2.

## Removing it

```
proton-sync-events auth logout
rm -rf ~/.local/share/proton-sync-events
```

The session may stay listed on Proton's side until it expires; it can be revoked
from the account's security settings.
