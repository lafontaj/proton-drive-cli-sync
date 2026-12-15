# proton-sync-events — experimental event probe

A small, **read-only** command-line tool that reads the Proton Drive event
stream for the items a caller knows, so that the caller does not have to walk
the whole tree to learn what changed.

It is an **experiment** for the `twoway` branch of proton-drive-cli-sync,
whose one-way and two-way mappings use it. It is published on its own, as a
pre-release of this repository, and it is a third-party program, **not
officially supported by Proton**.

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
proton-sync-events events stream [-j] --input <file.json>
```

- `-j`, `--json`: one JSON object per run (below).

The probe keeps no state for the caller: proton-drive-cli-sync keeps the
bookmarks and the picture of Proton in its own sync database, and turns the
events into what they mean for each mapping. Versions up to 0.6.0 also had an
`events changes` command, which kept a map of each watched folder; it is gone,
and so are its data files.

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
2. checks where each root is (there, in the trash, moved, gone), by the id
   given and then by its path; a parent in the trash counts, and a folder now
   at the path (another one) is taken instead;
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

## Reading safely

A lock (`changes.lock`, in the data folder) prevents two runs at once on the
same data folder. A network or server error leaves the bookmark of that volume
where it was. The caller records the new bookmarks only once it has applied
the events, so an interrupted run loses nothing.

## Limits

- Several data folders (`PROTON_SYNC_EVENTS_DIR`) share the same session in
  the keyring, so **never run them at the same time**: the session renewal is
  not locked between processes.
- Built and used on Linux only.

## Install a published build

Each version is published as a pre-release named `probe-v<version>`, with the
binary `proton-sync-events-linux-x64`, its SHA-256 fingerprint and this
licence. The application installs the version its code expects, after checking
that fingerprint and the version the binary reports:

```
python3 proton_sync.py --install-probe
```

or the editor's *⬇ Install the events probe* button, or the setup assistant's
*Events probe* step. It goes next to the application's scripts, or into
`~/.local/bin` when that folder cannot be written to. Then sign it in once:

```
proton-sync-events auth login
proton-sync-events auth status
```

## Publish a build

The workflow `.github/workflows/probe-release.yml` builds and publishes the
probe when a tag `probe-v<version>` is pushed. It reads the version and the
SHA-256 fingerprint pinned in `twoway_events.py` (`PROBE_VERSION`,
`PROBE_SHA256`), checks that the tag names that version, builds the probe from
the SDK at the pinned tag and commit with the pinned Bun version (the steps of
*Build* below), runs its tests, and **refuses to publish** when the binary's
fingerprint differs from the pinned one. The build is reproducible: the same
sources, Bun version and output name give the same bytes. To publish a new
version: build it locally, pin its version and fingerprint in
`twoway_events.py`, commit and push, then push the tag.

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

5. Run the tests (23: 18 for the stream only mode and the place of the root
   folders, on a fake Drive; 5 for `auth status`):

   ```
   cd cli
   bun test ./src/probe/
   ```

6. Build a single executable:

   ```
   bun build --compile --bytecode --target=bun-linux-x64-baseline --format=esm --minify --sourcemap=none \
     --define 'APP_VERSION="external-drive-proton_drive_cli_sync@0.7.0-alpha"' \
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
