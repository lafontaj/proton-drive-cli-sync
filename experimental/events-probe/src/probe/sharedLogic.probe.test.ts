import { describe, expect, test } from 'bun:test';

import { EVENT, initialize, type ProbeEvent, type ProbeNode, type ProbeState } from './changesLogic';
import {
    FORGET_AFTER_MS,
    type FolderRecord,
    runShared,
    type ScopeRecord,
    type SharedNode,
    type SharedSdk,
    type SharedStore,
    splitPathSegments,
} from './sharedLogic';

/**
 * In-memory Drive with two volumes: "vol" ("My files": folders A, B, C) and
 * "vol2" (another section: folder D, under /devices).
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

class MemoryStore implements SharedStore {
    folders = new Map<string, FolderRecord>();
    scopes = new Map<string, ScopeRecord>();
    legacies = new Map<string, ProbeState>();
    checks = new Map<string, { uid: string; scopeId?: string; seen: number }>();
    fresh = new Map<string, string>();
    touched = new Map<string, number>();
    now = 1_000_000_000_000;

    folder(p: string) {
        return this.folders.get(p) ?? null;
    }
    saveFolder(r: FolderRecord) {
        this.folders.set(r.folderPath, structuredClone(r));
        this.touched.set(r.folderPath, this.now);
    }
    dropFolder(p: string) {
        this.folders.delete(p);
    }
    touchFolder(p: string) {
        if (this.folders.has(p)) {
            this.touched.set(p, this.now);
        }
    }
    scope(id: string) {
        return this.scopes.get(id) ?? null;
    }
    saveScope(r: ScopeRecord) {
        this.scopes.set(r.scopeId, { ...r });
    }
    dropScope(id: string) {
        this.scopes.delete(id);
    }
    checked(p: string) {
        const c = this.checks.get(p);
        return c ? { uid: c.uid, scopeId: c.scopeId } : null;
    }
    saveChecked(p: string, uid: string, scopeId: string) {
        this.checks.set(p, { uid, scopeId, seen: this.now });
    }
    freshness(id: string) {
        return this.fresh.get(id) ?? null;
    }
    saveFreshness(id: string, last: string) {
        this.fresh.set(id, last);
    }
    dropChecked(p: string) {
        this.checks.delete(p);
    }
    legacy(p: string) {
        return this.legacies.get(p) ?? null;
    }
    dropLegacy(p: string) {
        this.legacies.delete(p);
    }
    forget(named: Set<string>, olderThanMs: number) {
        const out: string[] = [];
        for (const [p] of this.folders) {
            if (!named.has(p) && (this.touched.get(p) ?? 0) < this.now - olderThanMs) {
                this.folders.delete(p);
                out.push(p);
            }
        }
        for (const [p, c] of [...this.checks]) {
            if (!named.has(p) && c.seen < this.now - olderThanMs) {
                this.checks.delete(p);
            }
        }
        const used = new Set([...this.folders.values()].map((r) => r.scopeId));
        for (const id of [...this.scopes.keys()]) {
            if (!used.has(id)) {
                this.scopes.delete(id);
            }
        }
        return out;
    }
}

const A = '/my-files/A';
const B = '/my-files/B';
const C = '/my-files/C';
const D = '/devices/D';

/** Every folder listed and recorded, one per run as the rule wants. */
async function started(drive: FakeDrive, store: MemoryStore, folders: string[]) {
    for (let i = 0; i < folders.length; i++) {
        await runShared(drive, store, folders, false);
    }
    drive.reads.clear();
    drive.listings = 0;
}

describe('probe on several folders', () => {
    test('one read of the event stream serves every folder of the volume', async () => {
        const d = new FakeDrive();
        const s = new MemoryStore();
        await started(d, s, [A, B, C]);
        d.create('a1', 'A', 'a1.txt');
        d.create('c1', 'C', 'c1.txt');
        const r = await runShared(d, s, [A, B, C], false);
        expect(d.reads.get('vol')).toBe(1);
        expect(r.folders.map((f) => f.changes.map((c) => c.path))).toEqual([['a1.txt'], [], ['c1.txt']]);
        expect(d.listings).toBe(0);
        // Nothing reported twice once the bookmark moved.
        const again = await runShared(d, s, [A, B, C], false);
        expect(again.folders.every((f) => f.changes.length === 0)).toBe(true);
    });

    test('two volumes: one read each, in the same run', async () => {
        const d = new FakeDrive();
        const s = new MemoryStore();
        await started(d, s, [A, D]);
        d.create('d1', 'D', 'd1.txt');
        const r = await runShared(d, s, [A, D], false);
        expect(d.reads.get('vol')).toBe(1);
        expect(d.reads.get('vol2')).toBe(1);
        expect(r.folders[1]!.changes.map((c) => c.path)).toEqual(['d1.txt']);
    });

    test('only one new folder is listed per run; the others wait their turn', async () => {
        const d = new FakeDrive();
        const s = new MemoryStore();
        const first = await runShared(d, s, [A, B, C], false);
        expect(first.folders.map((f) => [f.initialized, f.pending])).toEqual([
            [true, false],
            [false, true],
            [false, true],
        ]);
        const second = await runShared(d, s, [A, B, C], false);
        expect(second.folders.map((f) => [f.initialized, f.pending])).toEqual([
            [false, false],
            [true, false],
            [false, true],
        ]);
        const third = await runShared(d, s, [A, B, C], false);
        expect(third.folders.map((f) => f.pending)).toEqual([false, false, false]);
    });

    test('a change made while a folder waited is reported once it is read', async () => {
        const d = new FakeDrive();
        const s = new MemoryStore();
        await runShared(d, s, [A, B], false); // A listed, B waits
        d.create('a1', 'A', 'a1.txt');
        const r = await runShared(d, s, [A, B], false); // B listed now
        expect(r.folders[0]!.changes.map((c) => c.path)).toEqual(['a1.txt']);
        expect(r.folders[1]!.initialized).toBe(true);
    });

    test('--keep reports the same changes again and records nothing', async () => {
        const d = new FakeDrive();
        const s = new MemoryStore();
        await started(d, s, [A, B]);
        d.create('b1', 'B', 'b1.txt');
        const k1 = await runShared(d, s, [A, B], true);
        const k2 = await runShared(d, s, [A, B], true);
        expect(k1.folders[1]!.changes).toEqual(k2.folders[1]!.changes);
        expect(k1.folders[1]!.bookmarkAdvanced).toBe(false);
        const ack = await runShared(d, s, [A, B], false);
        expect(ack.folders[1]!.changes.map((c) => c.path)).toEqual(['b1.txt']);
        const after = await runShared(d, s, [A, B], false);
        expect(after.folders[1]!.changes).toEqual([]);
    });

    test('a first listing is recorded even with --keep', async () => {
        const d = new FakeDrive();
        const s = new MemoryStore();
        const r = await runShared(d, s, [A], true);
        expect(r.folders[0]!.initialized).toBe(true);
        d.create('a1', 'A', 'a1.txt');
        const next = await runShared(d, s, [A], true);
        expect(next.folders[0]!.initialized).toBe(false);
        expect(next.folders[0]!.changes.map((c) => c.path)).toEqual(['a1.txt']);
    });

    test('a folder added later is listed while the others go on from the shared bookmark', async () => {
        const d = new FakeDrive();
        const s = new MemoryStore();
        await started(d, s, [A]);
        d.create('a1', 'A', 'a1.txt');
        d.create('c0', 'C', 'c0.txt'); // before C is watched: not a change for it
        const r = await runShared(d, s, [A, C], false);
        expect(r.folders[0]!.changes.map((c) => c.path)).toEqual(['a1.txt']);
        expect(r.folders[1]!.initialized).toBe(true);
        d.create('c1', 'C', 'c1.txt');
        const next = await runShared(d, s, [A, C], false);
        expect(next.folders[1]!.changes.map((c) => c.path)).toEqual(['c1.txt']);
    });

    test('a single-folder state is taken over without listing the folder again', async () => {
        const d = new FakeDrive();
        const s = new MemoryStore();
        d.add({ uid: 'a0', parentUid: 'A', name: 'a0.txt', type: 'file', size: 1 });
        const single = await initialize(d, { uid: 'A', path: A, scopeId: 'vol' });
        s.legacies.set(A, single.newState!);
        d.create('a1', 'A', 'a1.txt'); // after its own bookmark: still to report
        d.listings = 0;
        const k = await runShared(d, s, [A], true);
        expect(k.folders[0]!.changes.map((c) => c.path)).toEqual(['a1.txt']);
        expect(k.folders[0]!.notes).toContain('Taken over from a single-folder state.');
        expect(s.legacies.has(A)).toBe(true); // --keep: taken over on the next run
        const r = await runShared(d, s, [A], false);
        expect(r.folders[0]!.changes.map((c) => c.path)).toEqual(['a1.txt']);
        expect(d.listings).toBe(0);
        expect(s.legacies.has(A)).toBe(false);
        expect(Object.values(s.folders.get(A)!.known).map((e) => e.path).sort()).toEqual(['a0.txt', 'a1.txt']);
        d.create('a2', 'A', 'a2.txt');
        const next = await runShared(d, s, [A], false);
        expect(next.folders[0]!.changes.map((c) => c.path)).toEqual(['a2.txt']);
    });

    test('taking states over does not use the one new listing of the run', async () => {
        const d = new FakeDrive();
        const s = new MemoryStore();
        for (const [uid, path] of [
            ['A', A],
            ['B', B],
        ] as const) {
            s.legacies.set(path, (await initialize(d, { uid, path, scopeId: 'vol' })).newState!);
        }
        const r = await runShared(d, s, [A, B, C], false);
        expect(r.folders.map((f) => [f.initialized, f.pending])).toEqual([
            [false, false],
            [false, false],
            [true, false],
        ]);
    });

    test('a folder that is gone is reported alone; the others are read', async () => {
        const d = new FakeDrive();
        const s = new MemoryStore();
        await started(d, s, [A, B]);
        d.create('a1', 'A', 'a1.txt');
        const r = await runShared(d, s, [A, B, '/my-files/Nope'], false);
        expect(r.folders[2]!.error).toBe('Node not found: Nope');
        expect(r.folders[2]!.missing).toBe('gone');
        expect(r.folders[0]!.changes.map((c) => c.path)).toEqual(['a1.txt']);
    });

    test('a watched folder trashed: reported as such, its record kept until it is back', async () => {
        const d = new FakeDrive();
        const s = new MemoryStore();
        await started(d, s, [A, B]);
        d.nodes.get('B')!.trashed = true;
        d.emit(EVENT.NodeUpdated, 'B');
        let r = await runShared(d, s, [A, B], false);
        expect(r.folders[1]!.missing).toBe('trashed');
        expect(r.folders[1]!.error).toContain('in the trash');
        expect(s.folders.has(B)).toBe(true);
        expect(s.folders.has(A)).toBe(true);
        // Restored: followed again from its record, without listing it again.
        d.nodes.get('B')!.trashed = false;
        d.listings = 0;
        r = await runShared(d, s, [A, B], false);
        expect(r.folders[1]!.error).toBeUndefined();
        expect(d.listings).toBe(0);
    });

    test('a folder not named for 30 days is forgotten, with its unused bookmark', async () => {
        const d = new FakeDrive();
        const s = new MemoryStore();
        await started(d, s, [A, D]);
        s.now += FORGET_AFTER_MS - 1000;
        await runShared(d, s, [A], false);
        expect(s.folders.has(D)).toBe(true); // not yet
        s.now += 2000;
        const r = await runShared(d, s, [A], false);
        expect(r.forgotten).toEqual([D]);
        expect(s.folders.has(D)).toBe(false);
        expect(s.scopes.has('vol2')).toBe(false);
        expect(s.scopes.has('vol')).toBe(true);
    });

    test('a quiet folder named on every run is never forgotten', async () => {
        const d = new FakeDrive();
        const s = new MemoryStore();
        await started(d, s, [A, B]);
        for (let i = 0; i < 5; i++) {
            s.now += FORGET_AFTER_MS / 2;
            d.create(`a${i}`, 'A', `a${i}.txt`);
            const r = await runShared(d, s, [A, B], false);
            expect(r.forgotten).toEqual([]);
        }
        expect(s.folders.has(B)).toBe(true);
    });

    test('a volume no longer accessible: its folders and bookmark start over', async () => {
        const d = new FakeDrive();
        const s = new MemoryStore();
        await started(d, s, [A, B]);
        d.emit(EVENT.TreeRemove, 'A');
        const r = await runShared(d, s, [A, B], false);
        expect(r.folders.every((f) => f.notes.some((n) => n.includes('State reset')))).toBe(true);
        expect(s.folders.size).toBe(0);
        expect(s.scopes.has('vol')).toBe(false);
    });

    test('a lost volume bookmark: each folder catches up from its own', async () => {
        const d = new FakeDrive();
        const s = new MemoryStore();
        await started(d, s, [A]);
        s.scopes.clear();
        d.create('a1', 'A', 'a1.txt');
        const r = await runShared(d, s, [A], false);
        expect(r.folders[0]!.initialized).toBe(false);
        expect(r.folders[0]!.changes.map((c) => c.path)).toEqual(['a1.txt']);
        expect(d.listings).toBe(0);
        d.create('a2', 'A', 'a2.txt');
        const next = await runShared(d, s, [A], false);
        expect(next.folders[0]!.changes.map((c) => c.path)).toEqual(['a2.txt']);
    });

    test('a folder left out of some runs misses nothing: it catches up when named again', async () => {
        const d = new FakeDrive();
        const s = new MemoryStore();
        await started(d, s, [A, B]);
        d.create('b1', 'B', 'b1.txt');
        d.create('a1', 'A', 'a1.txt');
        await runShared(d, s, [A], false); // a restricted run: B is not named
        d.create('a2', 'A', 'a2.txt');
        d.create('b2', 'B', 'b2.txt');
        await runShared(d, s, [A], false);
        d.reads.clear();
        const r = await runShared(d, s, [A, B], false);
        expect(r.folders[1]!.changes.map((c) => c.path)).toEqual(['b1.txt', 'b2.txt']);
        expect(r.folders[1]!.notes).toContain('Caught up from its own bookmark.');
        expect(r.folders.map((f) => f.caughtUp)).toEqual([false, true]);
        expect(r.folders[0]!.changes).toEqual([]);
        // Then both follow the shared read again: one read for the two.
        d.create('b3', 'B', 'b3.txt');
        d.reads.clear();
        const next = await runShared(d, s, [A, B], false);
        expect(d.reads.get('vol')).toBe(1);
        expect(next.folders[1]!.changes.map((c) => c.path)).toEqual(['b3.txt']);
    });

    test('a folder named with --keep only is not moved on by the runs of the others', async () => {
        const d = new FakeDrive();
        const s = new MemoryStore();
        await started(d, s, [A, B]);
        d.create('b1', 'B', 'b1.txt');
        await runShared(d, s, [A, B], true); // B read, its pass fails: no ack for it
        await runShared(d, s, [A], false); // the others acknowledged
        const r = await runShared(d, s, [A, B], true);
        expect(r.folders[1]!.changes.map((c) => c.path)).toEqual(['b1.txt']);
    });
});

describe('place of a watched folder', () => {
    /** "My files" with P/W: W is the watched folder, P its parent. */
    function nested(): FakeDrive {
        const d = new FakeDrive();
        d.add({ uid: 'p-1', parentUid: 'root', name: 'P', type: 'folder' });
        d.add({ uid: 'w-1', parentUid: 'p-1', name: 'W', type: 'folder' });
        return d;
    }
    const W = '/my-files/P/W';

    test('a parent in the trash is seen, though no event touched the folder', async () => {
        const d = nested();
        const s = new MemoryStore();
        await started(d, s, [A, W]);
        d.nodes.get('p-1')!.trashed = true;
        d.emit(EVENT.NodeUpdated, 'P');
        const r = await runShared(d, s, [A, W], false);
        expect(r.folders[1]!.missing).toBe('trashed');
        expect(r.folders[0]!.error).toBeUndefined();
    });

    test('a parent renamed: moved, with where it is now; said again on the next run', async () => {
        const d = nested();
        const s = new MemoryStore();
        await started(d, s, [W]);
        d.nodes.get('p-1')!.name = 'Q';
        for (let i = 0; i < 2; i++) {
            const r = await runShared(d, s, [W], false);
            expect(r.folders[0]!.missing).toBe('moved');
            expect(r.folders[0]!.nowAt).toBe('/my-files/Q/W');
        }
    });

    test('the folder itself moved elsewhere in My files', async () => {
        const d = nested();
        const s = new MemoryStore();
        await started(d, s, [W]);
        d.nodes.get('w-1')!.parentUid = 'A';
        const r = await runShared(d, s, [W], false);
        expect(r.folders[0]!.missing).toBe('moved');
        expect(r.folders[0]!.nowAt).toBe('/my-files/A/W');
    });

    test('moved out of My files: moved, no place given', async () => {
        const d = nested();
        const s = new MemoryStore();
        await started(d, s, [W]);
        d.nodes.get('p-1')!.parentUid = 'root2';
        const r = await runShared(d, s, [W], false);
        expect(r.folders[0]!.missing).toBe('moved');
        expect(r.folders[0]!.nowAt).toBeUndefined();
    });

    test('another folder created at the path after a move is followed instead', async () => {
        const d = nested();
        const s = new MemoryStore();
        await started(d, s, [W]);
        d.nodes.get('p-1')!.name = 'Q';
        await runShared(d, s, [W], false);
        d.add({ uid: 'p-2', parentUid: 'root', name: 'P', type: 'folder' });
        d.add({ uid: 'w-3', parentUid: 'p-2', name: 'W', type: 'folder' });
        const r = await runShared(d, s, [W], false);
        expect(r.folders[0]!.error).toBeUndefined();
        expect(r.folders[0]!.initialized).toBe(true);
        expect(s.folders.get(W)!.folderUid).toBe('w-3');
    });

    test('a name holding a slash is not taken for a move', async () => {
        const d = new FakeDrive();
        d.add({ uid: 's-1', parentUid: 'root', name: 'a/b', type: 'folder' });
        const s = new MemoryStore();
        const path = '/my-files/a\\/b';
        await started(d, s, [path]);
        const r = await runShared(d, s, [path], false);
        expect(r.folders[0]!.error).toBeUndefined();
    });
});

describe('folders only checked', () => {
    function nested(): FakeDrive {
        const d = new FakeDrive();
        d.add({ uid: 'p-1', parentUid: 'root', name: 'P', type: 'folder' });
        d.add({ uid: 'w-1', parentUid: 'p-1', name: 'W', type: 'folder' });
        return d;
    }
    const W = '/my-files/P/W';

    test('in place: never listed nor read, no record, only its id kept', async () => {
        const d = nested();
        const s = new MemoryStore();
        const r = await runShared(d, s, [], false, [W]);
        expect(r.folders).toHaveLength(1);
        expect(r.folders[0]).toMatchObject({ folder: W, checkOnly: true, replaced: false, initialized: false });
        expect(r.folders[0]!.error).toBeUndefined();
        expect(d.listings).toBe(0);
        expect(d.reads.size).toBe(0);
        expect(s.folders.size).toBe(0);
        expect(s.scopes.size).toBe(0);
        expect(s.checks.get(W)?.uid).toBe('w-1');
    });

    test('checked beside watched folders: the watched ones are read as before', async () => {
        const d = nested();
        const s = new MemoryStore();
        await started(d, s, [A]);
        d.create('a1', 'A', 'a1.txt');
        const r = await runShared(d, s, [A], false, [W]);
        expect(r.folders.map((f) => f.folder)).toEqual([A, W]);
        expect(r.folders[0]!.changes.map((c) => c.path)).toEqual(['a1.txt']);
        expect(r.folders[1]!.checkOnly).toBe(true);
    });

    test('a parent trashed, then renamed: trashed, then moved with the new place', async () => {
        const d = nested();
        const s = new MemoryStore();
        await runShared(d, s, [], false, [W]);
        d.nodes.get('p-1')!.trashed = true;
        let r = await runShared(d, s, [], false, [W]);
        expect(r.folders[0]!.missing).toBe('trashed');
        d.nodes.get('p-1')!.trashed = false;
        d.nodes.get('p-1')!.name = 'Q';
        r = await runShared(d, s, [], false, [W]);
        expect(r.folders[0]!.missing).toBe('moved');
        expect(r.folders[0]!.nowAt).toBe('/my-files/Q/W');
    });

    test('gone: said so, and its id is forgotten', async () => {
        const d = nested();
        const s = new MemoryStore();
        await runShared(d, s, [], false, [W]);
        d.nodes.delete('w-1');
        const r = await runShared(d, s, [], false, [W]);
        expect(r.folders[0]!.missing).toBe('gone');
        expect(s.checks.has(W)).toBe(false);
    });

    test('another folder now at the path: in place, but said to be another one', async () => {
        const d = nested();
        const s = new MemoryStore();
        await runShared(d, s, [], false, [W]);
        d.nodes.delete('w-1');
        d.add({ uid: 'w-2', parentUid: 'p-1', name: 'W', type: 'folder' });
        const r = await runShared(d, s, [], false, [W]);
        expect(r.folders[0]!.error).toBeUndefined();
        expect(r.folders[0]!.replaced).toBe(true);
        expect(s.checks.get(W)?.uid).toBe('w-2');
    });

    test('a folder both watched and checked is only watched', async () => {
        const d = nested();
        const s = new MemoryStore();
        const r = await runShared(d, s, [A], false, [A]);
        expect(r.folders).toHaveLength(1);
        expect(r.folders[0]!.checkOnly).toBe(false);
    });

    test('a checked folder not named for 30 days is forgotten', async () => {
        const d = nested();
        const s = new MemoryStore();
        await runShared(d, s, [], false, [W]);
        s.now += FORGET_AFTER_MS + 1000;
        await runShared(d, s, [A], false);
        expect(s.checks.has(W)).toBe(false);
    });
});

describe('the cache of the SDK is read after the stream', () => {
    function nested(): FakeDrive {
        const d = new FakeDrive();
        d.add({ uid: 'p-1', parentUid: 'root', name: 'P', type: 'folder' });
        d.add({ uid: 'w-1', parentUid: 'p-1', name: 'W', type: 'folder' });
        d.caching = true;
        return d;
    }
    const W = '/my-files/P/W';

    test('a checked folder trashed since the last run is seen on this run', async () => {
        const d = nested();
        const s = new MemoryStore();
        await runShared(d, s, [], false, [W]); // id and volume kept
        await runShared(d, s, [], false, [W]); // its stream's bookmark set
        d.nodes.get('p-1')!.trashed = true;
        d.emit(EVENT.NodeUpdated, 'p-1');
        const r = await runShared(d, s, [], false, [W]);
        expect(r.folders[0]!.missing).toBe('trashed');
    });

    test('a watched folder whose parent was trashed is seen on this run', async () => {
        const d = nested();
        const s = new MemoryStore();
        await started(d, s, [W]);
        d.nodes.get('p-1')!.trashed = true;
        d.emit(EVENT.NodeUpdated, 'p-1');
        const r = await runShared(d, s, [W], false);
        expect(r.folders[0]!.missing).toBe('trashed');
    });

    test('the watched folders still get one read of their stream per run', async () => {
        const d = nested();
        const s = new MemoryStore();
        await started(d, s, [A, W]);
        d.create('a1', 'A', 'a1.txt');
        const r = await runShared(d, s, [A, W], false);
        expect(d.reads.get('vol')).toBe(1);
        expect(r.folders[0]!.changes.map((c) => c.path)).toEqual(['a1.txt']);
    });

    test('without reading the stream first, the cache would have said in place', async () => {
        // The trap this order avoids, shown on the fake itself.
        const d = nested();
        await d.nodeById('p-1');
        d.nodes.get('p-1')!.trashed = true;
        expect((await d.nodeById('p-1'))!.trashed).toBe(false);
    });

    test('a checked folder seen in the trash first, then restored, is seen back', async () => {
        // Its volume is noted even while it is not in place: without that, the
        // stream was never read and the cache said "in the trash" for ever.
        const d = nested();
        const s = new MemoryStore();
        s.checks.set(W, { uid: 'w-1', seen: s.now }); // its id known, not its volume
        d.nodes.get('w-1')!.trashed = true;
        await d.nodeById('w-1'); // in the cache, trashed
        let r = await runShared(d, s, [], false, [W]);
        expect(r.folders[0]!.missing).toBe('trashed');
        r = await runShared(d, s, [], false, [W]); // its stream's bookmark set
        expect(r.folders[0]!.missing).toBe('trashed');
        d.nodes.get('w-1')!.trashed = false;
        d.emit(EVENT.NodeUpdated, 'w-1');
        r = await runShared(d, s, [], false, [W]);
        expect(r.folders[0]!.error).toBeUndefined();
    });

    test('checked beside watched folders, then checked alone: the place is current', async () => {
        // A real-time poll names the two-way folders and checks the one-way
        // ones; a full pass then checks the one-way ones alone, before its
        // two-way part. That run must start from where the poll read to.
        const d = nested();
        const s = new MemoryStore();
        await started(d, s, [A]);
        for (let i = 0; i < 2; i++) {
            await runShared(d, s, [A], true, [W]);
        }
        d.nodes.get('p-1')!.name = 'Q';
        d.emit(EVENT.NodeUpdated, 'p-1');
        const r = await runShared(d, s, [], false, [W]);
        expect(r.folders[0]!.missing).toBe('moved');
        expect(r.folders[0]!.nowAt).toBe('/my-files/Q/W');
    });

    test('checked alone without its own bookmark: read from the watched folders\' one', async () => {
        const d = nested();
        const s = new MemoryStore();
        await started(d, s, [A]);
        s.checks.set(W, { uid: 'w-1', scopeId: 'vol', seen: s.now });
        await d.nodeById('p-1');
        d.nodes.get('p-1')!.trashed = true;
        d.emit(EVENT.NodeUpdated, 'p-1');
        const r = await runShared(d, s, [], false, [W]);
        expect(r.folders[0]!.missing).toBe('trashed');
    });
});
