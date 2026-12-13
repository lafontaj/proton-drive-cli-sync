# proton-sync-events — experimental event probe

A small, **read-only** command-line tool that reports what changed inside
Proton Drive folders since its previous run, read from the Drive event stream
instead of walking the whole tree.

It is an **experiment** for the `twoway` branch of proton-drive-cli-sync, whose
two-way mappings use it, and whose one-way mappings use its "stream only"
mode. It is not part of a release, and it is a third-party
program, **not officially supported by Proton**.

It is built from the sources of the official Proton Drive CLI, in the
[ProtonDriveApps/sdk](https://github.com/ProtonDriveApps/sdk) repository
(MIT licence, see [LICENSE.md](LICENSE.md)), with its own entry point and three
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
proton-sync-events events changes -s [-k] [-j] [--check-only <folder> ...] [<folder> ...]
proton-sync-events events stream [-j] --input <file.json>
```

- `-j`, `--json`: one JSON object per run (below).
- `-k`, `--keep`: report the changes without advancing the bookmark; the next
  run reports them again.
- `-e`, `--events`: also list every event read, including those that do not
  concern the folder.
- `-s`, `--shared`: several folders in one run (implied by two folders or
  more); see below.
- `--check-only <folder>`: a folder whose **place only** is checked, never its
  content (repeat the option for each folder; implies `--shared`); see below.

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
- Each folder is found again by the id it had, and its **place** is checked on
  every run, whatever the events say: the folder itself or one of its parents in
  the trash, or the folder no longer at the path it is watched under (itself or
  a parent renamed or moved), answers `"error"` with `"missing"` set, and is not
  read. The path is compared for "My files" only (the one section whose paths
  can be rebuilt from a folder's parents); the trash is checked everywhere.
  - `"missing": "gone"`: nothing (or no folder) at the path, and the id it had
    is gone too. Its record is dropped.
  - `"missing": "trashed"`: the folder or a parent is in the trash. Its record
    is kept: restored, the folder catches up from it without being listed again.
  - `"missing": "moved"`, with `"nowAt"` (its path now) when it is still in "My
    files". The record is kept, so the next run says the same.
  - In the last two cases, a folder found **at the path** is taken instead (one
    created there since): its id differs, so it is listed anew.
- A folder no run has named for **30 days** is forgotten, and so is the bookmark
  of a volume no folder uses any more.

### Folders only checked (`--check-only`)

The SDK keeps a cache of the nodes it has seen, and only what it reads in the
event stream makes an entry stale. So each run reads the stream of a volume
**before** it checks any place on it: a folder trashed since the last run is
seen on this run, not served "in place" from the cache. The watched folders'
volumes are read from their bookmark (the read the change detection uses, not
a second one); the volumes of folders only checked from a bookmark of their own
(`shared/fresh/`), which serves nothing else.

A folder named with `--check-only` gets the place check above and nothing else:
it is never listed, never read in the event stream, and has no record. Only the
id it was found with is kept (`shared/checked.json`, by path hash), to tell
where it went when it moves. The run costs a few lookups per folder, whatever
its size. An entry carries `"checkOnly": true`, and `"replaced": true` when
another folder than last time is now at the path. A folder given both ways is
watched.
Output (`--json`), one entry per folder, in the order given:

```json
{"shared": true,
 "folders": [
   {"folder": "/my-files/A", "initialized": false, "pending": false,
    "eventsRead": 3, "changes": [...], "notes": [], "bookmarkAdvanced": true},
   {"folder": "/my-files/B", "initialized": false, "pending": true, ...},
   {"folder": "/my-files/C", "error": "Node not found: C", "missing": "gone", ...},
   {"folder": "/my-files/E", "error": "/my-files/E was moved to /my-files/F/E",
    "missing": "moved", "nowAt": "/my-files/F/E", ...},
   {"folder": "/my-files/G", "checkOnly": true, "replaced": false, ...}
 ],
 "forgotten": []}
```

The fields of each entry are those of a single-folder run (below).

## Stream only (`events stream`)

The caller keeps the picture: proton-drive-cli-sync records, in its own sync
database, the id and path of every Proton item its listings showed. This
command keeps **no state of its own** for it: no record, no map, no bookmark.
It is given, in a JSON file (`--input`):

```json
{"roots": [{"path": "/my-files/Backups/Docs", "uid": "<id last seen there>"}],
 "bookmarks": {"<volume id>": "<event id>"},
 "known": ["<item id>", "..."]}
```

and in one run it:

1. reads the event stream of each volume named in `bookmarks`, from that
   bookmark — **first**, so that the SDK's cache is current before any lookup;
2. checks where each root is, exactly as `--check-only` does (there, in the
   trash, moved, gone), by the id given and then by its path;
3. reports every event about an item in `known`, or whose parent is in
   `known` or is a root, with that one item decrypted (name, type, size, date,
   SHA1, revision); a folder created or moved into that area makes its own
   content known for the rest of the run. Other events are only counted, and
   nothing is ever walked;
4. starts the stream of a root's volume that has no bookmark yet: nothing is
   read, the answer carries the latest event id (`"started": true`).

```json
{"roots": [{"path": "/my-files/Backups/Docs", "uid": "…", "scopeId": "…"},
           {"path": "/my-files/Backups/Old", "error": "…", "missing": "trashed", "uid": "…"}],
 "scopes": [{"scopeId": "…", "from": "<bookmark given>", "last": "<bookmark to give next time>",
             "started": false, "eventsRead": 12, "ignored": 9,
             "events": [{"eventId": "…", "type": "node_created", "nodeUid": "…",
                         "parentNodeUid": "…", "isTrashed": false,
                         "node": {"uid": "…", "parentUid": "…", "name": "a.txt", "type": "file",
                                  "trashed": false, "size": 4, "modificationTime": "…",
                                  "revisionUid": "…", "sha1": "…"}}]}]}
```

`tree_refresh` (Proton asks to read everything again) and `tree_remove` (the
volume can no longer be read) are always reported; `fast_forward` (no event,
only a newer bookmark) never is. A stream that fails keeps the bookmark it
was given (`"error"` on that scope). The caller records `last` only once it
has applied the events, so an interrupted run loses nothing.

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
per folder (`folders/`), named by hashes, so no file name shows a folder name;
the folders only checked are in `checked.json`, also by hash, and the
bookmarks of their volumes in `fresh/`.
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

5. Run the tests (88: 28 for the change detection, 37 for several folders
   and their place and 12 for the stream only mode, on a fake Drive; 6 for the
   records on disk; 5 for `auth status`):

   ```
   cd cli
   bun test ./src/probe/
   ```

6. Build a single executable:

   ```
   bun build --compile --bytecode --target=bun-linux-x64-baseline --format=esm --minify --sourcemap=none \
     --define 'APP_VERSION="external-drive-proton_drive_cli_sync@0.6.0-alpha"' \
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
