/**
 * "Stream only" mode: read the event stream and report it, keeping no map.
 *
 * The engine of proton-drive-cli-sync keeps, in its own database, the id and
 * path of every Proton item its listings showed. It is that database, not the
 * probe, that attaches an event to a mapping and a path. So this mode:
 *
 *   - keeps NO state of its own: the bookmark of each volume comes from the
 *     caller and goes back to it (the caller records it only once it has
 *     applied the events, so an interrupted run loses nothing);
 *   - reads each volume's stream FIRST, so that the SDK's cache is current
 *     before any node is looked up (same order as the shared mode);
 *   - then checks where each mapping's root folder is (there, in the trash,
 *     moved, gone), exactly as `--check-only` does;
 *   - reports every event about an item the caller knows (or below one),
 *     decrypting that one item only; the others are only counted.
 *
 * Read-only: nothing is written to Drive.
 */

import { EVENT, type ProbeEvent, type ProbeNode } from './changesLogic';
import { type Missing, resolveWatched, type SharedSdk } from './sharedLogic';

export type StreamInput = {
    /** The mapping roots to check, with the id the caller last saw there. */
    roots: { path: string; uid?: string }[];
    /** Volume (tree scope) id → event id to read from. */
    bookmarks: Record<string, string>;
    /** Ids of the items the caller knows (folders and files). */
    known: string[];
};

export type StreamRoot =
    | { path: string; uid: string; scopeId: string }
    | { path: string; error: string; missing: Missing; nowAt?: string; uid?: string; scopeId?: string };

export type StreamEvent = {
    eventId: string;
    type: string;
    nodeUid?: string;
    parentNodeUid?: string;
    isTrashed?: boolean;
    /** The item as it is now (created or updated events about a known area). */
    node?: ProbeNode;
    /** The item no longer exists (it was looked up and not found). */
    gone?: boolean;
};

export type StreamScope = {
    scopeId: string;
    /** The bookmark it was read from; null when the stream starts here. */
    from: string | null;
    /** The bookmark to give next time. */
    last: string;
    /** True when there was no bookmark: nothing was read, the stream starts now. */
    started: boolean;
    eventsRead: number;
    /** Events about items the caller does not know, only counted. */
    ignored: number;
    events: StreamEvent[];
    /** The stream could not be read: why. The bookmark is then not moved. */
    error?: string;
};

export type StreamResult = { roots: StreamRoot[]; scopes: StreamScope[] };

/** The latest event id of a volume, read without any event (fast forward). */
async function latestEventId(sdk: SharedSdk, scopeId: string): Promise<string> {
    let last: string | undefined;
    for await (const event of sdk.iterateEvents(scopeId)) {
        last = event.eventId;
    }
    if (!last) {
        throw new Error('Proton did not return a starting event id');
    }
    return last;
}

function errorText(error: unknown): string {
    return error instanceof Error ? error.message : String(error);
}

export async function runStream(sdk: SharedSdk, input: StreamInput): Promise<StreamResult> {
    const relevant = new Set(input.known);
    const read = new Map<string, { events: ProbeEvent[]; error?: string }>();

    // 1. The streams first, from the caller's bookmarks.
    for (const [scopeId, from] of Object.entries(input.bookmarks)) {
        const events: ProbeEvent[] = [];
        try {
            for await (const event of sdk.iterateEvents(scopeId, from)) {
                events.push(event);
            }
            read.set(scopeId, { events });
        } catch (error: unknown) {
            // A tree_remove comes right before the error: keep what was read.
            read.set(scopeId, { events, error: errorText(error) });
        }
    }

    // 2. Where is each root?
    const roots: StreamRoot[] = [];
    const seen = new Set<string>();
    for (const root of input.roots) {
        if (seen.has(root.path)) {
            continue;
        }
        seen.add(root.path);
        const found = await resolveWatched(sdk, root.path, root.uid);
        if ('error' in found) {
            roots.push({ path: root.path, ...found });
            continue;
        }
        roots.push({ path: root.path, uid: found.uid, scopeId: found.scopeId });
        relevant.add(found.uid);
    }

    // 3. Each volume: its events, or the start of its stream.
    const scopes: StreamScope[] = [];
    for (const [scopeId, from] of Object.entries(input.bookmarks)) {
        const got = read.get(scopeId)!;
        const scope: StreamScope = {
            scopeId,
            from,
            last: from,
            started: false,
            eventsRead: got.events.length,
            ignored: 0,
            events: [],
        };
        for (const event of got.events) {
            scope.last = event.eventId && event.eventId !== 'none' ? event.eventId : scope.last;
            const reported = await report(sdk, event, relevant);
            if (reported) {
                scope.events.push(reported);
            } else {
                scope.ignored++;
            }
        }
        if (got.error !== undefined) {
            scope.error = got.error;
            scope.last = from;      // not moved: the same events come again
        }
        scopes.push(scope);
    }
    const started = new Set(Object.keys(input.bookmarks));
    for (const root of roots) {
        const scopeId = root.scopeId;
        if (!scopeId || started.has(scopeId)) {
            continue;
        }
        started.add(scopeId);
        scopes.push({
            scopeId,
            from: null,
            last: await latestEventId(sdk, scopeId),
            started: true,
            eventsRead: 0,
            ignored: 0,
            events: [],
        });
    }
    return { roots, scopes };
}

/** What to say about one event, or null when it concerns nothing known. */
async function report(sdk: SharedSdk, event: ProbeEvent, relevant: Set<string>): Promise<StreamEvent | null> {
    const base: StreamEvent = { eventId: event.eventId, type: event.type };
    if (event.nodeUid !== undefined) {
        base.nodeUid = event.nodeUid;
    }
    if (event.parentNodeUid !== undefined) {
        base.parentNodeUid = event.parentNodeUid;
    }
    if (event.isTrashed !== undefined) {
        base.isTrashed = event.isTrashed;
    }
    switch (event.type) {
        case EVENT.NodeCreated:
        case EVENT.NodeUpdated: {
            const uid = event.nodeUid;
            if (!uid || !(relevant.has(uid) || (event.parentNodeUid && relevant.has(event.parentNodeUid)))) {
                return null;
            }
            const node = await sdk.nodeById(uid);
            if (!node) {
                base.gone = true;
                return base;
            }
            const { scopeId: _scope, ...plain } = node;
            base.node = plain;
            // A folder created or moved into a known area: what happens in it
            // later in the same stream concerns the caller too.
            if (node.type === 'folder' && !node.trashed) {
                relevant.add(uid);
            }
            return base;
        }
        case EVENT.NodeDeleted:
            return event.nodeUid && relevant.has(event.nodeUid) ? base : null;
        case EVENT.FastForward:
            // No event on the volume, only a newer bookmark: nothing to say.
            return null;
        default:
            // tree_refresh (Proton asks to read everything again), tree_remove
            // (the volume is no longer readable) and anything new: always told.
            return base;
    }
}
