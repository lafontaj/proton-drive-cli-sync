import { describe, expect, test } from 'bun:test';

import { EVENT, initialize, type ProbeEvent, type ProbeNode, type ProbeState } from './changesLogic';
import {
    FORGET_AFTER_MS,
    type FolderRecord,
    type Resolved,
    runShared,
    type ScopeRecord,
    type SharedSdk,
    type SharedStore,
} from './sharedLogic';

/** In-memory Drive with two volumes: "vol" (folders A, B, C) and "vol2" (folder D). */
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
        let cur = this.nodes.get(uid);
        if (!cur) {
            return null;
        }
        while (cur) {
            chain.unshift(cur);
            cur = cur.parentUid ? this.nodes.get(cur.parentUid) : undefined;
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
            yield e;
        }
    }

    async resolveFolder(path: string, knownUid?: string): Promise<Resolved> {
        const name = path.split('/').pop()!;
        const node = (knownUid && this.nodes.get(knownUid)) || [...this.nodes.values()].find((n) => n.name === name);
        if (!node) {
            return { error: 'Node not found' };
        }
        if (node.trashed) {
            return { error: `${path} is in the trash` };
        }
        return { uid: node.uid, scopeId: node.scope };
    }
}

class MemoryStore implements SharedStore {
    folders = new Map<string, FolderRecord>();
    scopes = new Map<string, ScopeRecord>();
    legacies = new Map<string, ProbeState>();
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
const D = '/my-files/D';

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
        expect(r.folders[2]!.error).toBe('Node not found');
        expect(r.folders[0]!.changes.map((c) => c.path)).toEqual(['a1.txt']);
    });

    test('a watched folder trashed: its record is dropped and it starts over', async () => {
        const d = new FakeDrive();
        const s = new MemoryStore();
        await started(d, s, [A, B]);
        d.nodes.get('B')!.trashed = true;
        d.emit(EVENT.NodeUpdated, 'B');
        const r = await runShared(d, s, [A, B], false);
        expect(r.folders[1]!.error).toBe(`${B} is in the trash`);
        expect(s.folders.has(B)).toBe(false);
        expect(s.folders.has(A)).toBe(true);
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
