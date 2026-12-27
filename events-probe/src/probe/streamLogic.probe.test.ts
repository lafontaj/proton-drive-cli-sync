import { describe, expect, test } from 'bun:test';

import { EVENT, type ProbeEvent, type ProbeNode } from './probeTypes';
import { type SharedNode, type SharedSdk, splitPathSegments } from './placeLogic';
import { runStream, type StreamInput } from './streamLogic';

/**
 * In-memory Drive with two volumes: "vol" ("My files": folders A, B, C) and
 * "vol2" (another section: folder D, under /devices), with a few helpers for
 * the stream mode.
 */
class FakeDrive implements SharedSdk {
    nodes = new Map<string, ProbeNode & { scope: string }>();
    events = new Map<string, ProbeEvent[]>([
        ['vol', []],
        ['vol2', []],
    ]);
    seq = 0;
    /** Reads of the event stream after a bookmark, per volume. */
    reads = new Map<string, number>();
    listings = 0;

    constructor() {
        this.add({ uid: 'root', name: 'root', type: 'folder' }, 'vol');
        for (const name of ['A', 'B', 'C']) {
            this.add({ uid: name, parentUid: 'root', name, type: 'folder' }, 'vol');
        }
        this.add({ uid: 'root2', name: 'root2', type: 'folder' }, 'vol2');
        this.add({ uid: 'D', parentUid: 'root2', name: 'D', type: 'folder' }, 'vol2');
    }

    add(n: Partial<ProbeNode> & { uid: string; name: string; type: string }, scope = 'vol'): void {
        this.nodes.set(n.uid, { trashed: false, ...n, scope } as ProbeNode & { scope: string });
    }

    emit(type: string, nodeUid?: string): void {
        this.seq++;
        const node = nodeUid ? this.nodes.get(nodeUid) : undefined;
        const scope = node?.scope ?? 'vol';
        this.events.get(scope)!.push({ type, eventId: `e${this.seq}`, nodeUid, parentNodeUid: node?.parentUid });
    }

    /** Adds a file in a folder and says so on the event stream. */
    create(uid: string, parent: string, name: string): void {
        this.add({ uid, parentUid: parent, name, type: 'file', size: 1 }, this.nodes.get(parent)!.scope);
        this.emit(EVENT.NodeCreated, uid);
    }

    async getHierarchy(uid: string): Promise<ProbeNode[] | null> {
        const chain: ProbeNode[] = [];
        let cur = this.live(uid);
        if (!cur) {
            return null;
        }
        while (cur) {
            chain.unshift(cur);
            cur = cur.parentUid ? this.live(cur.parentUid) : undefined;
        }
        return chain;
    }

    async listChildren(folderUid: string): Promise<ProbeNode[]> {
        this.listings++;
        return [...this.nodes.values()].filter((n) => n.parentUid === folderUid);
    }

    async *iterateEvents(scope: string, last?: string): AsyncIterable<ProbeEvent> {
        const log = this.events.get(scope)!;
        if (!last) {
            yield { type: EVENT.FastForward, eventId: log.length ? log[log.length - 1]!.eventId : `${scope}-0` };
            return;
        }
        this.reads.set(scope, (this.reads.get(scope) ?? 0) + 1);
        const start = last.startsWith(`${scope}-`) ? 0 : log.findIndex((e) => e.eventId === last) + 1;
        for (const e of log.slice(start)) {
            if (e.nodeUid) {
                this.cache.delete(e.nodeUid); // what the SDK's cache listener does
            }
            yield e;
        }
    }

    /** Lookups by id and by path, counted. */
    byId = 0;
    byPath = 0;
    /**
     * Like the SDK: with `caching`, a node read once is served from a cache
     * until the event stream says something about it.
     */
    caching = false;
    cache = new Map<string, ProbeNode & { scope: string }>();

    private live(uid: string): (ProbeNode & { scope: string }) | undefined {
        const n = this.nodes.get(uid);
        if (!this.caching || !n) {
            return n;
        }
        if (!this.cache.has(uid)) {
            this.cache.set(uid, structuredClone(n));
        }
        return this.cache.get(uid);
    }

    async nodeById(uid: string): Promise<SharedNode | null> {
        this.byId++;
        const n = this.live(uid);
        return n ? { ...n, scopeId: n.scope } : null;
    }

    /** Walks the path from its section root, as the CLI does; trashed items are not listed. */
    async nodeByPath(path: string): Promise<{ node: SharedNode } | { error: string }> {
        this.byPath++;
        const [, section, ...names] = splitPathSegments(path);
        let cur = this.nodes.get(section === 'my-files' ? 'root' : 'root2')!;
        for (const name of names.filter((x) => x !== '')) {
            const next = [...this.nodes.values()].find((n) => n.parentUid === cur.uid && n.name === name && !n.trashed);
            if (!next) {
                return { error: `Node not found: ${name}` };
            }
            cur = next;
        }
        return { node: { ...cur, scopeId: cur.scope } };
    }

    async myFilesRootUid(): Promise<string> {
        return 'root';
    }
}


/** The ids under My files as the engine's database would know them. */
function input(over: Partial<StreamInput> = {}): StreamInput {
    return { roots: [{ path: '/my-files/A', uid: 'A' }], bookmarks: {}, known: ['A'], ...over };
}

function bookmark(drive: FakeDrive, scope = 'vol'): string {
    const log = drive.events.get(scope)!;
    return log.length ? log[log.length - 1]!.eventId : `${scope}-0`;
}

describe('events stream', () => {
    test('without a bookmark, the stream starts now and nothing is read', async () => {
        const drive = new FakeDrive();
        drive.create('f0', 'A', 'before.txt');
        const out = await runStream(drive, input());
        expect(out.roots).toEqual([{ path: '/my-files/A', uid: 'A', scopeId: 'vol' }]);
        expect(out.scopes).toEqual([
            { scopeId: 'vol', from: null, last: bookmark(drive), started: true, eventsRead: 0, ignored: 0, events: [] },
        ]);
        expect(drive.reads.get('vol')).toBeUndefined();
    });

    test('an item created in a known folder is reported with its details', async () => {
        const drive = new FakeDrive();
        const from = bookmark(drive);
        drive.create('f1', 'A', 'new.txt');
        const out = await runStream(drive, input({ bookmarks: { vol: from } }));
        const scope = out.scopes[0]!;
        expect(scope.started).toBe(false);
        expect(scope.last).toBe(bookmark(drive));
        expect(scope.events).toHaveLength(1);
        expect(scope.events[0]!).toMatchObject({
            type: EVENT.NodeCreated,
            nodeUid: 'f1',
            parentNodeUid: 'A',
            node: { uid: 'f1', parentUid: 'A', name: 'new.txt', type: 'file' },
        });
        expect((scope.events[0]!.node as Record<string, unknown>).scopeId).toBeUndefined();
    });

    test('events elsewhere on the volume are only counted', async () => {
        const drive = new FakeDrive();
        const from = bookmark(drive);
        drive.create('f1', 'B', 'other.txt');
        drive.create('f2', 'A', 'mine.txt');
        const out = await runStream(drive, input({ bookmarks: { vol: from } }));
        expect(out.scopes[0]!.eventsRead).toBe(2);
        expect(out.scopes[0]!.ignored).toBe(1);
        expect(out.scopes[0]!.events.map((e) => e.nodeUid)).toEqual(['f2']);
        expect(drive.byId).toBe(2); // the root by its id, then the one item: no walk
    });

    test('a folder created in a known area makes its own content known', async () => {
        const drive = new FakeDrive();
        const from = bookmark(drive);
        drive.add({ uid: 'S', parentUid: 'A', name: 'Sub', type: 'folder' });
        drive.emit(EVENT.NodeCreated, 'S');
        drive.create('f3', 'S', 'inside.txt');
        const out = await runStream(drive, input({ bookmarks: { vol: from } }));
        expect(out.scopes[0]!.events.map((e) => e.nodeUid)).toEqual(['S', 'f3']);
    });

    test('a known item moved out is reported, its new parent unknown', async () => {
        const drive = new FakeDrive();
        drive.add({ uid: 'k', parentUid: 'A', name: 'k.txt', type: 'file' });
        const from = bookmark(drive);
        drive.nodes.get('k')!.parentUid = 'B';
        drive.emit(EVENT.NodeUpdated, 'k');
        const out = await runStream(drive, input({ bookmarks: { vol: from }, known: ['A', 'k'] }));
        expect(out.scopes[0]!.events[0]!).toMatchObject({ nodeUid: 'k', parentNodeUid: 'B', node: { parentUid: 'B' } });
    });

    test('a deleted item is reported when known, without a lookup', async () => {
        const drive = new FakeDrive();
        drive.add({ uid: 'k', parentUid: 'A', name: 'k.txt', type: 'file' });
        const from = bookmark(drive);
        drive.emit(EVENT.NodeDeleted, 'k');
        drive.nodes.delete('k');
        drive.emit(EVENT.NodeDeleted, 'unknown');
        const out = await runStream(drive, input({ bookmarks: { vol: from }, known: ['A', 'k'] }));
        expect(out.scopes[0]!.events).toEqual([
            { eventId: expect.any(String), type: EVENT.NodeDeleted, nodeUid: 'k', parentNodeUid: 'A' },
        ]);
        expect(out.scopes[0]!.ignored).toBe(1);
    });

    test('an item that no longer exists when looked up is said gone', async () => {
        const drive = new FakeDrive();
        const from = bookmark(drive);
        drive.create('f1', 'A', 'brief.txt');
        drive.nodes.delete('f1');
        const out = await runStream(drive, input({ bookmarks: { vol: from } }));
        expect(out.scopes[0]!.events[0]!).toMatchObject({ nodeUid: 'f1', gone: true });
    });

    test('a refresh asked by Proton is always reported', async () => {
        const drive = new FakeDrive();
        const from = bookmark(drive);
        drive.events.get('vol')!.push({ type: EVENT.TreeRefresh, eventId: 'r1' });
        const out = await runStream(drive, input({ bookmarks: { vol: from } }));
        expect(out.scopes[0]!.events).toEqual([{ eventId: 'r1', type: EVENT.TreeRefresh }]);
        expect(out.scopes[0]!.last).toBe('r1');
    });

    test('the stream is read before the roots are looked up (the cache is current)', async () => {
        const drive = new FakeDrive();
        drive.caching = true;
        await drive.nodeById('A'); // in the cache, in place
        const from = bookmark(drive);
        drive.nodes.get('A')!.trashed = true;
        drive.emit(EVENT.NodeUpdated, 'A');
        const out = await runStream(drive, input({ bookmarks: { vol: from } }));
        expect(out.roots[0]!).toMatchObject({ path: '/my-files/A', missing: 'trashed', uid: 'A' });
    });

    test('a moved root says where it went', async () => {
        const drive = new FakeDrive();
        // A distinct id: the fake's folders A, B, C have their name as id, and
        // a path segment equal to the id counts as in place.
        drive.add({ uid: 'uM', parentUid: 'root', name: 'Mv', type: 'folder' });
        drive.nodes.get('uM')!.name = 'Mv2';
        const out = await runStream(drive, input({ roots: [{ path: '/my-files/Mv', uid: 'uM' }] }));
        expect(out.roots[0]!).toMatchObject({ missing: 'moved', nowAt: '/my-files/Mv2', uid: 'uM' });
    });

    test('a stream that fails keeps its bookmark', async () => {
        const drive = new FakeDrive();
        const from = bookmark(drive);
        drive.create('f1', 'A', 'x.txt');
        const broken: SharedSdk = {
            ...drive,
            nodeById: drive.nodeById.bind(drive),
            nodeByPath: drive.nodeByPath.bind(drive),
            myFilesRootUid: drive.myFilesRootUid.bind(drive),
            getHierarchy: drive.getHierarchy.bind(drive),
            async *iterateEvents(scope: string, last?: string): AsyncIterable<ProbeEvent> {
                if (last) {
                    yield* drive.iterateEvents(scope, last);
                    throw new Error('network down');
                }
                yield* drive.iterateEvents(scope);
            },
        };
        const out = await runStream(broken, input({ bookmarks: { vol: from } }));
        expect(out.scopes[0]!.error).toBe('network down');
        expect(out.scopes[0]!.last).toBe(from);
    });

    test('a second volume starts on its own', async () => {
        const drive = new FakeDrive();
        const from = bookmark(drive);
        const out = await runStream(
            drive,
            input({ roots: [{ path: '/my-files/A' }, { path: '/devices/D' }], bookmarks: { vol: from } }),
        );
        expect(out.scopes.map((s) => [s.scopeId, s.started])).toEqual([
            ['vol', false],
            ['vol2', true],
        ]);
    });
});

describe('place of a root folder', () => {
    /** "My files" with P/W: W is the root folder, P its parent. */
    function nested(): FakeDrive {
        const d = new FakeDrive();
        d.add({ uid: 'p-1', parentUid: 'root', name: 'P', type: 'folder' });
        d.add({ uid: 'w-1', parentUid: 'p-1', name: 'W', type: 'folder' });
        return d;
    }
    const W = '/my-files/P/W';
    const at = (d: FakeDrive) => input({ roots: [{ path: W, uid: 'w-1' }], bookmarks: { vol: bookmark(d) } });

    test('a parent in the trash is seen, though no event touched the folder', async () => {
        const d = nested();
        const req = at(d);
        d.nodes.get('p-1')!.trashed = true;
        d.emit(EVENT.NodeUpdated, 'p-1');
        const out = await runStream(d, req);
        expect(out.roots[0]!).toMatchObject({ missing: 'trashed', uid: 'w-1' });
    });

    test('a parent renamed: moved, with where it is now', async () => {
        const d = nested();
        d.nodes.get('p-1')!.name = 'Q';
        const out = await runStream(d, at(d));
        expect(out.roots[0]!).toMatchObject({ missing: 'moved', nowAt: '/my-files/Q/W' });
    });

    test('moved out of My files: moved, no place given', async () => {
        const d = nested();
        d.nodes.get('p-1')!.parentUid = 'root2';
        const out = await runStream(d, at(d));
        expect(out.roots[0]!).toMatchObject({ missing: 'moved' });
        expect((out.roots[0]! as { nowAt?: string }).nowAt).toBeUndefined();
    });

    test('another folder created at the path after a move is followed instead', async () => {
        const d = nested();
        d.nodes.get('p-1')!.name = 'Q';
        d.add({ uid: 'p-2', parentUid: 'root', name: 'P', type: 'folder' });
        d.add({ uid: 'w-3', parentUid: 'p-2', name: 'W', type: 'folder' });
        const out = await runStream(d, at(d));
        expect(out.roots[0]!).toMatchObject({ path: W, uid: 'w-3' });
    });

    test('gone for good: said so', async () => {
        const d = nested();
        d.nodes.delete('w-1');
        const out = await runStream(d, at(d));
        expect(out.roots[0]!).toMatchObject({ missing: 'gone' });
    });

    test('a name holding a slash is not taken for a move', async () => {
        const d = new FakeDrive();
        d.add({ uid: 's-1', parentUid: 'root', name: 'a/b', type: 'folder' });
        const out = await runStream(d, input({ roots: [{ path: '/my-files/a\\/b', uid: 's-1' }] }));
        expect(out.roots[0]!).toMatchObject({ uid: 's-1' });
    });
});

// Keep the imports used by the fake visible to the type checker.
export type _Unused = ProbeNode | SharedNode | typeof splitPathSegments;
