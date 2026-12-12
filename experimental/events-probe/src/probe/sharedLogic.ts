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
 *
 * A watched folder is found again by the id it had, and its place is checked on
 * every run: the folder itself or one of its parents in the trash, or the folder
 * no longer at the path it is watched under (renamed or moved, itself or a
 * parent), answers an error with `missing` set, instead of being followed
 * wherever it went. A folder only to be checked (`checkOnly`) gets the same
 * check and nothing else: it is never listed nor read in the event stream; only
 * its id is kept, to tell where it went.
 *
 * The event stream of a volume is read BEFORE any place is checked. The SDK
 * keeps a cache of the nodes it has seen, and only what it reads in the stream
 * makes an entry stale: a folder trashed since the last read is still "in
 * place" in that cache. So the volume of each watched folder is read first,
 * from its bookmark (the read the change detection then uses, not a second
 * one), and the volume of each folder only checked from a bookmark of its own,
 * kept for that alone.
 */

import {
    type Change,
    detectChanges,
    EVENT,
    type EventLogEntry,
    type KnownEntry,
    listSubtree,
    type ProbeEvent,
    type ProbeNode,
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
    /** The id (and volume) last found for a folder only checked, or null. */
    checked(path: string): { uid: string; scopeId?: string } | null;
    /** Records them and that a run named the folder now. */
    saveChecked(path: string, uid: string, scopeId: string): void;
    dropChecked(path: string): void;
    /** Where the stream of a volume of checked folders was last read to, or null. */
    freshness(scopeId: string): string | null;
    saveFreshness(scopeId: string, lastEventId: string): void;
    /** A single-folder state waiting to be taken over, or null. */
    legacy(path: string): ProbeState | null;
    dropLegacy(path: string): void;
    /**
     * Removes the folders not named in `named` and not touched for
     * `olderThanMs`, then the bookmarks no folder uses any more, then the
     * checked folders not named for as long. Returns the paths of the watched
     * folders removed.
     */
    forget(named: Set<string>, olderThanMs: number): string[];
}

/**
 * Why a watched folder is not where it is watched:
 * - gone: nothing (or no folder) at its path, and the id it had is gone too;
 * - trashed: the folder itself or one of its parents is in the trash;
 * - moved: the folder is elsewhere (itself or a parent renamed or moved);
 *   `nowAt` is where, when it is still in "My files".
 */
export type Missing = 'gone' | 'trashed' | 'moved';

/**
 * A watched folder, found by the id it had (or by path). Not in place, it still
 * gives its id and volume when it was found (in the trash, or elsewhere): the
 * volume's stream must keep being read, or the SDK's cache would go on saying
 * "in the trash" once it is back.
 */
export type Resolved =
    | { uid: string; scopeId: string }
    | { error: string; missing: Missing; nowAt?: string; uid?: string; scopeId?: string };

export type SharedNode = ProbeNode & { scopeId: string };

export interface SharedSdk extends ProbeSdk {
    /** The node with this id, or null when it no longer exists. */
    nodeById(uid: string): Promise<SharedNode | null>;
    /** The node at this path, or why there is none; network errors are thrown. */
    nodeByPath(path: string): Promise<{ node: SharedNode } | { error: string }>;
    /** The id of the "My files" root folder. */
    myFilesRootUid(): Promise<string>;
}

const MY_FILES = 'my-files';

/** A remote path in segments: unescaped `/` separates them, `\/` is a `/` in a name. */
export function splitPathSegments(path: string): string[] {
    const segments: string[] = [];
    let current = '';
    for (let i = 0; i < path.length; i++) {
        const char = path[i]!;
        if (char === '\\' && path[i + 1] === '/') {
            current += '/';
            i++;
            continue;
        }
        if (char === '/') {
            segments.push(current);
            current = '';
            continue;
        }
        current += char;
    }
    segments.push(current);
    return segments;
}

/**
 * What is wrong with the place of `node` for a folder watched under `path`, or
 * null when it is where it should be. A parent in the trash is checked for every
 * path; the path itself is compared for "My files" only, the one section whose
 * paths can be rebuilt from the folder's parents.
 */
type Problem = { error: string; missing: Missing; nowAt?: string; uid?: string; scopeId?: string };

async function placeProblem(sdk: SharedSdk, node: SharedNode, path: string): Promise<Problem | null> {
    const chain = await sdk.getHierarchy(node.uid);
    if (!chain || chain.length === 0) {
        return { error: `${path} was not found`, missing: 'gone' };
    }
    const found = { uid: node.uid, scopeId: node.scopeId };
    if (node.trashed || chain.some((n) => n.trashed)) {
        return { error: `${path} is in the trash (itself or a parent folder)`, missing: 'trashed', ...found };
    }
    const expected = splitPathSegments(path).filter((s) => s !== '');
    if (expected[0] !== MY_FILES) {
        return null;
    }
    const rootUid = await sdk.myFilesRootUid();
    const below = chain.slice(1);
    if (chain[0]!.uid !== rootUid) {
        return { error: `${path} was moved out of My files`, missing: 'moved', ...found };
    }
    const wanted = expected.slice(1);
    const same = wanted.length === below.length && wanted.every((seg, i) => seg === below[i]!.name || seg === below[i]!.uid);
    if (same) {
        return null;
    }
    const nowAt = `/${MY_FILES}/${below.map((n) => n.name.replaceAll('/', '\\/')).join('/')}`;
    return { error: `${path} was moved to ${nowAt}`, missing: 'moved', nowAt, ...found };
}

/**
 * The folder watched under `path`: read by `knownUid` when given, and kept when
 * it is still in place. When it is not, a folder now at `path` is taken instead
 * (another one created there: the caller sees its id changed); with none, the
 * answer says what happened to the one it had.
 */
export async function resolveWatched(sdk: SharedSdk, path: string, knownUid?: string): Promise<Resolved> {
    let problem: Problem | null = null;
    if (knownUid) {
        const node = await sdk.nodeById(knownUid);
        if (node && node.type === 'folder') {
            problem = await placeProblem(sdk, node, path);
            if (!problem) {
                return { uid: node.uid, scopeId: node.scopeId };
            }
        }
    }
    const found = await sdk.nodeByPath(path);
    if ('error' in found) {
        return problem ?? { error: found.error, missing: 'gone' };
    }
    const node = found.node;
    if (node.type !== 'folder') {
        return problem ?? { error: `${path} is not a folder`, missing: 'gone' };
    }
    const here = await placeProblem(sdk, node, path);
    if (here) {
        return problem ?? here;
    }
    return { uid: node.uid, scopeId: node.scopeId };
}

export type FolderOutcome = {
    folder: string;
    initialized: boolean;
    /** Not read this time: it waits for its turn to be listed in full. */
    pending: boolean;
    error?: string;
    /** Set with `error` when the folder is not where it is watched. */
    missing?: Missing;
    /** Where the folder is now, for `missing: 'moved'`, when known. */
    nowAt?: string;
    /** Only checked: its place, never its content. */
    checkOnly: boolean;
    /** Checked folder: another folder than last time is now at its path. */
    replaced: boolean;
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
        checkOnly: false,
        replaced: false,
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
    checkOnly: string[] = [],
): Promise<SharedResult> {
    const named = [...new Set(paths)];
    const checks = [...new Set(checkOnly)].filter((p) => !named.includes(p));
    const results = new Map<string, FolderOutcome>();
    const groups = new Map<string, Item[]>();

    // 0. The streams first, so that the SDK's cache is current when the places
    // are checked (see the top of this file).
    const preread = new Map<string, ProbeEvent[]>();
    for (const path of named) {
        const scopeId = (store.folder(path) ?? store.legacy(path))?.scopeId;
        const scope = scopeId ? store.scope(scopeId) : null;
        if (!scopeId || !scope || preread.has(scopeId)) {
            continue;
        }
        const read: ProbeEvent[] = [];
        for await (const event of sdk.iterateEvents(scopeId, scope.lastEventId)) {
            read.push(event);
        }
        preread.set(scopeId, read);
    }
    const checkScopes = new Set<string>();
    for (const path of checks) {
        const scopeId = store.checked(path)?.scopeId;
        if (scopeId) {
            checkScopes.add(scopeId);
        }
    }
    for (const scopeId of checkScopes) {
        const before = preread.get(scopeId);
        if (before) {
            // Read just above for the watched folders: the checked folders'
            // own bookmark follows, so that a later run on them alone (a full
            // pass checks before its two-way part) starts from here.
            const last = before.length > 0 ? before[before.length - 1]!.eventId : store.scope(scopeId)!.lastEventId;
            store.saveFreshness(scopeId, last);
            continue;
        }
        // Their own bookmark, else the watched folders' one on that volume.
        // Only with neither is the stream taken from now on, without a read:
        // the one case where the cache is trusted as it is.
        const from = store.freshness(scopeId) ?? store.scope(scopeId)?.lastEventId ?? null;
        if (!from) {
            store.saveFreshness(scopeId, await currentEventId(sdk, scopeId));
            continue;
        }
        let last = from;
        for await (const event of sdk.iterateEvents(scopeId, from)) {
            last = event.eventId;
        }
        store.saveFreshness(scopeId, last);
    }

    // 1. Find every folder, and what is recorded for it.
    for (const path of named) {
        let record = store.folder(path);
        let legacy = record ? null : store.legacy(path);
        const found = await resolveWatched(sdk, path, record?.folderUid ?? legacy?.folderUid);
        if ('error' in found) {
            results.set(path, outcome(path, { error: found.error, missing: found.missing, nowAt: found.nowAt }));
            // Gone: what is recorded no longer describes a folder there. In the
            // trash or moved, the record is kept: back in place, the folder
            // catches up from it; and the next run still says where it went.
            if (found.missing === 'gone') {
                store.dropFolder(path);
            }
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
            const before = preread.get(scopeId);
            if (before) {
                read.push(...before);
            } else {
                for await (const event of sdk.iterateEvents(scopeId, scope.lastEventId)) {
                    read.push(event);
                }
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

    // 4. The folders only checked: their place, nothing else.
    for (const path of checks) {
        const knownUid = store.checked(path)?.uid ?? null;
        const found = await resolveWatched(sdk, path, knownUid ?? undefined);
        if ('error' in found) {
            results.set(
                path,
                outcome(path, { checkOnly: true, error: found.error, missing: found.missing, nowAt: found.nowAt }),
            );
            if (found.missing === 'gone') {
                store.dropChecked(path);
            } else if (found.uid && found.scopeId) {
                // Kept with its volume, so the next run reads that stream first
                // and sees it come back.
                store.saveChecked(path, found.uid, found.scopeId);
            }
            continue;
        }
        const replaced = knownUid !== null && knownUid !== found.uid;
        store.saveChecked(path, found.uid, found.scopeId);
        results.set(
            path,
            outcome(path, {
                checkOnly: true,
                replaced,
                notes: replaced ? [`Another folder is now at ${path}.`] : [],
            }),
        );
    }

    for (const path of named) {
        store.touchFolder(path);
    }
    const forgotten = keep ? [] : store.forget(new Set([...named, ...checks]), FORGET_AFTER_MS);
    return { folders: [...named, ...checks].map((p) => results.get(p)!), forgotten };
}
