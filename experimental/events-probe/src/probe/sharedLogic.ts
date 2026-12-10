/**
 * Several watched folders in one run: the event stream of each volume is read
 * once and handed to every watched folder of that volume.
 *
 * The state is split so that a run neither reads nor rewrites the trees of the
 * folders nothing happened in more than it must:
 * - one bookmark per volume (the last event read on it);
 * - one record per watched folder (its id and what it holds).
 *
 * Each record also keeps the last event it took into account. A folder not
 * named in a run is left as it is, even when its volume's bookmark moves on:
 * when it is named again, it first catches up with one read from its own
 * bookmark, then joins the volume's. So a run on some folders only (a
 * restricted pass, a folder that failed) never makes the others miss events.
 * A single-folder state (the layout of `events changes` with one path) is
 * taken over the same way.
 *
 * A folder seen for the first time is listed in full; to keep one long first
 * walk from holding up the others, only one such folder is listed per run, the
 * others wait for their turn.
 *
 * Events read again after a catch-up (between the volume's bookmark and the
 * end of the catch-up read) find the folder already up to date: they give no
 * change, except a "trashed before this probe saw it" removal, which the sync
 * engine checks against its own listing of Proton like any other.
 *
 * The change detection itself is `detectChanges`, unchanged: it is given the
 * events already read instead of reading them.
 */

import {
    type Change,
    detectChanges,
    EVENT,
    type EventLogEntry,
    type KnownEntry,
    listSubtree,
    type ProbeEvent,
    type ProbeSdk,
    type ProbeState,
    STATE_VERSION,
} from './changesLogic';

export const SHARED_VERSION = 1;

/** A watched folder no run has named for this long is forgotten. */
export const FORGET_AFTER_MS = 30 * 24 * 3600 * 1000;

export type FolderRecord = {
    version: number;
    folderUid: string;
    folderPath: string;
    scopeId: string;
    /** The last event this folder took into account. */
    lastEventId: string;
    known: Record<string, KnownEntry>;
};

export type ScopeRecord = {
    version: number;
    scopeId: string;
    lastEventId: string;
};

/** Where the records live (files in the probe's data folder; memory in tests). */
export interface SharedStore {
    folder(path: string): FolderRecord | null;
    saveFolder(record: FolderRecord): void;
    dropFolder(path: string): void;
    /** Marks the folder as named by a run, without rewriting it. */
    touchFolder(path: string): void;
    scope(scopeId: string): ScopeRecord | null;
    saveScope(record: ScopeRecord): void;
    dropScope(scopeId: string): void;
    /** A single-folder state waiting to be taken over, or null. */
    legacy(path: string): ProbeState | null;
    dropLegacy(path: string): void;
    /**
     * Removes the folders not named in `named` and not touched for
     * `olderThanMs`, then the bookmarks no folder uses any more. Returns the
     * paths of the folders removed.
     */
    forget(named: Set<string>, olderThanMs: number): string[];
}

/** A watched folder, found by path (or by the id it had). */
export type Resolved = { uid: string; scopeId: string } | { error: string };

export interface SharedSdk extends ProbeSdk {
    /**
     * The folder at `path`, read by `knownUid` when given and still a folder
     * in place. `error` for a folder that is not there, not a folder or
     * trashed; network and server errors are thrown.
     */
    resolveFolder(path: string, knownUid?: string): Promise<Resolved>;
}

export type FolderOutcome = {
    folder: string;
    initialized: boolean;
    /** Not read this time: it waits for its turn to be listed in full. */
    pending: boolean;
    error?: string;
    eventsRead: number;
    changes: Change[];
    notes: string[];
    events: EventLogEntry[];
    /** Whether what was reported is now recorded (always with --keep off). */
    bookmarkAdvanced: boolean;
    /**
     * Read from its own bookmark (left out of earlier runs, or a single-folder
     * state): until a run without --keep records it, every run reads it apart.
     */
    caughtUp: boolean;
};

export type SharedResult = {
    folders: FolderOutcome[];
    /** Folders forgotten by this run (not named for FORGET_AFTER_MS). */
    forgotten: string[];
};

type Item = {
    path: string;
    uid: string;
    scopeId: string;
    record: FolderRecord | null;
    legacy: ProbeState | null;
    notes: string[];
};

function stateOf(behind: FolderRecord | ProbeState, item: Item): ProbeState {
    return {
        version: STATE_VERSION,
        folderUid: item.uid,
        folderPath: item.path,
        scopeId: item.scopeId,
        lastEventId: behind.lastEventId,
        known: behind.known,
    };
}

function outcome(path: string, fields: Partial<FolderOutcome> = {}): FolderOutcome {
    return {
        folder: path,
        initialized: false,
        pending: false,
        eventsRead: 0,
        changes: [],
        notes: [],
        events: [],
        bookmarkAdvanced: false,
        caughtUp: false,
        ...fields,
    };
}

/** The current end of a volume's event stream. */
async function currentEventId(sdk: ProbeSdk, scopeId: string): Promise<string> {
    let last: string | undefined;
    for await (const event of sdk.iterateEvents(scopeId)) {
        last = event.eventId;
    }
    if (!last) {
        throw new Error('Proton did not return a starting event id');
    }
    return last;
}

export async function runShared(
    sdk: SharedSdk,
    store: SharedStore,
    paths: string[],
    keep: boolean,
): Promise<SharedResult> {
    const named = [...new Set(paths)];
    const results = new Map<string, FolderOutcome>();
    const groups = new Map<string, Item[]>();

    // 1. Find every folder, and what is recorded for it.
    for (const path of named) {
        let record = store.folder(path);
        let legacy = record ? null : store.legacy(path);
        const found = await sdk.resolveFolder(path, record?.folderUid ?? legacy?.folderUid);
        if ('error' in found) {
            results.set(path, outcome(path, { error: found.error }));
            // What is recorded no longer describes a folder there.
            store.dropFolder(path);
            continue;
        }
        const notes: string[] = [];
        if (record && (record.folderUid !== found.uid || record.scopeId !== found.scopeId)) {
            notes.push(`The watched folder changed (another folder is now at ${path}).`);
            store.dropFolder(path);
            record = null;
        }
        if (legacy && legacy.folderUid !== found.uid) {
            store.dropLegacy(path);
            legacy = null;
        }
        const item: Item = { path, uid: found.uid, scopeId: found.scopeId, record, legacy, notes };
        const group = groups.get(found.scopeId) ?? [];
        group.push(item);
        groups.set(found.scopeId, group);
    }

    // 2. One read of the event stream per volume, shared by its folders.
    let newTurns = 1;
    for (const [scopeId, items] of groups) {
        const scope = store.scope(scopeId);
        const read: ProbeEvent[] = [];
        let startId: string;
        let endId: string;
        if (scope) {
            for await (const event of sdk.iterateEvents(scopeId, scope.lastEventId)) {
                read.push(event);
            }
            startId = scope.lastEventId;
            endId = read.length > 0 ? read[read.length - 1]!.eventId : startId;
        } else {
            startId = await currentEventId(sdk, scopeId);
            endId = startId;
        }
        const volumeGone = read.some((e) => e.type === EVENT.TreeRemove);
        let listedHere = false;

        for (const item of items) {
            let newKnown: Record<string, KnownEntry> | null;
            let result: FolderOutcome;
            const behind = item.record ?? item.legacy;

            if (behind && scope && behind.lastEventId === startId) {
                // Up to date with its volume: the shared read.
                const r = await detectChanges(
                    sdk,
                    { ...stateOf(behind, item), lastEventId: startId },
                    read,
                );
                result = outcome(item.path, { ...r, notes: [...item.notes, ...r.notes] });
                newKnown = r.newState ? r.newState.known : null;
            } else if (behind) {
                // Behind its volume (not named in some runs, or a single-folder
                // state): one read from its own bookmark.
                const r = await detectChanges(sdk, stateOf(behind, item));
                const said = item.record ? 'Caught up from its own bookmark.' : 'Taken over from a single-folder state.';
                result = outcome(item.path, { ...r, caughtUp: true, notes: [...item.notes, said, ...r.notes] });
                newKnown = r.newState ? r.newState.known : null;
            } else if (newTurns > 0) {
                newTurns--;
                const known = await listSubtree(sdk, item.uid);
                listedHere = true;
                result = outcome(item.path, {
                    initialized: true,
                    notes: [...item.notes, `Starting point set: ${Object.keys(known).length} item(s) known in ${item.path}.`],
                });
                newKnown = known;
            } else {
                results.set(
                    item.path,
                    outcome(item.path, {
                        pending: true,
                        notes: [...item.notes, 'Waits for its turn: one new folder is listed in full per run.'],
                    }),
                );
                continue;
            }

            // 3. Record what was read (always for a first listing, as with one
            // folder). A record joins its volume's bookmark: the end of the
            // shared read, or, with --keep, where that read started.
            if (newKnown === null) {
                store.dropFolder(item.path);
                result.bookmarkAdvanced = true;
            } else if (!keep || result.initialized) {
                store.saveFolder({
                    version: SHARED_VERSION,
                    folderUid: item.uid,
                    folderPath: item.path,
                    scopeId,
                    lastEventId: keep ? startId : endId,
                    known: newKnown,
                });
                result.bookmarkAdvanced = true;
            }
            if (item.legacy && !keep) {
                store.dropLegacy(item.path);
            }
            results.set(item.path, result);
        }

        if (volumeGone) {
            store.dropScope(scopeId);
        } else if (!keep) {
            store.saveScope({ version: SHARED_VERSION, scopeId, lastEventId: endId });
        } else if (!scope && listedHere) {
            // A first listing is recorded even with --keep: its volume needs the
            // bookmark taken before it.
            store.saveScope({ version: SHARED_VERSION, scopeId, lastEventId: startId });
        }
    }

    for (const path of named) {
        store.touchFolder(path);
    }
    const forgotten = keep ? [] : store.forget(new Set(named), FORGET_AFTER_MS);
    return { folders: named.map((p) => results.get(p)!), forgotten };
}
