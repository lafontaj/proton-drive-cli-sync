import { describe, expect, test } from 'bun:test';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

import { STATE_VERSION } from './changesLogic';
import { SHARED_VERSION } from './sharedLogic';
import { FileSharedStore } from './sharedStore';

function tempDir(): string {
    return fs.mkdtempSync(path.join(os.tmpdir(), 'probe-store-'));
}

const record = (folderPath: string, scopeId: string, uid = 'U') => ({
    version: SHARED_VERSION,
    folderUid: uid,
    folderPath,
    scopeId,
    lastEventId: 'e1',
    known: { x: { path: 'x.txt', type: 'file', size: 1 } },
});

describe('records on disk', () => {
    test('a folder record is found by its path, and no file name shows a folder name', () => {
        const dir = tempDir();
        const s = new FileSharedStore(dir);
        s.saveFolder(record('/my-files/Secret name', 'vol'));
        expect(s.folder('/my-files/Secret name')?.known.x?.path).toBe('x.txt');
        expect(s.folder('/my-files/Other')).toBeNull();
        const names = fs.readdirSync(path.join(dir, 'shared', 'folders'));
        expect(names).toHaveLength(1);
        expect(names[0]).not.toContain('Secret');
    });

    test('a folder that moves to another volume keeps a single record', () => {
        const dir = tempDir();
        const s = new FileSharedStore(dir);
        s.saveFolder(record('/my-files/A', 'vol'));
        s.saveFolder(record('/my-files/A', 'vol2', 'U2'));
        expect(fs.readdirSync(path.join(dir, 'shared', 'folders'))).toHaveLength(1);
        expect(s.folder('/my-files/A')?.scopeId).toBe('vol2');
    });

    test('forget removes old records not named, then the bookmarks no record uses', () => {
        const dir = tempDir();
        const s = new FileSharedStore(dir);
        s.saveFolder(record('/my-files/A', 'vol'));
        s.saveFolder(record('/my-files/D', 'vol2'));
        s.saveScope({ version: SHARED_VERSION, scopeId: 'vol', lastEventId: 'e1' });
        s.saveScope({ version: SHARED_VERSION, scopeId: 'vol2', lastEventId: 'e2' });
        const old = new Date(Date.now() - 40 * 24 * 3600 * 1000);
        for (const name of fs.readdirSync(path.join(dir, 'shared', 'folders'))) {
            fs.utimesSync(path.join(dir, 'shared', 'folders', name), old, old);
        }
        s.touchFolder('/my-files/A'); // named now: kept
        expect(s.forget(new Set(), 30 * 24 * 3600 * 1000)).toEqual(['/my-files/D']);
        expect(s.folder('/my-files/A')).not.toBeNull();
        expect(s.scope('vol')).not.toBeNull();
        expect(s.scope('vol2')).toBeNull();
    });

    test('a folder named in the run is never forgotten, however old its file', () => {
        const dir = tempDir();
        const s = new FileSharedStore(dir);
        s.saveFolder(record('/my-files/A', 'vol'));
        const old = new Date(Date.now() - 400 * 24 * 3600 * 1000);
        const [name] = fs.readdirSync(path.join(dir, 'shared', 'folders'));
        fs.utimesSync(path.join(dir, 'shared', 'folders', name!), old, old);
        expect(s.forget(new Set(['/my-files/A']), 30 * 24 * 3600 * 1000)).toEqual([]);
    });

    test('a single-folder state left in legacy/ is matched by the folder it watches', () => {
        const dir = tempDir();
        const legacy = path.join(dir, 'shared', 'legacy');
        fs.mkdirSync(legacy, { recursive: true });
        const state = {
            version: STATE_VERSION,
            folderUid: 'U',
            folderPath: '/my-files/A',
            scopeId: 'vol',
            lastEventId: 'e9',
            known: {},
        };
        fs.writeFileSync(path.join(legacy, 'any-name.json'), JSON.stringify(state));
        fs.writeFileSync(path.join(legacy, 'broken.json'), '{');
        const s = new FileSharedStore(dir);
        expect(s.legacy('/my-files/A')?.lastEventId).toBe('e9');
        expect(s.legacy('/my-files/B')).toBeNull();
        s.dropLegacy('/my-files/A');
        expect(s.legacy('/my-files/A')).toBeNull();
        expect(fs.existsSync(path.join(legacy, 'broken.json'))).toBe(true);
    });

    test('a checked folder keeps its id, without its name in clear, and is forgotten after a while', () => {
        const dir = tempDir();
        const s = new FileSharedStore(dir);
        expect(s.checked('/my-files/Secret name')).toBeNull();
        s.saveChecked('/my-files/Secret name', 'U1', 'vol');
        s.saveChecked('/my-files/Other', 'U2', 'vol');
        expect(s.checked('/my-files/Secret name')).toEqual({ uid: 'U1', scopeId: 'vol' });
        s.saveFreshness('vol', 'e7');
        expect(s.freshness('vol')).toBe('e7');
        expect(s.freshness('other')).toBeNull();
        const raw = fs.readFileSync(path.join(dir, 'shared', 'checked.json'), 'utf8');
        expect(raw).not.toContain('Secret');
        s.dropChecked('/my-files/Other');
        expect(s.checked('/my-files/Other')).toBeNull();
        // Named now: kept, however old; not named and old: forgotten.
        expect(s.forget(new Set(['/my-files/Secret name']), -1)).toEqual([]);
        expect(s.checked('/my-files/Secret name')?.uid).toBe('U1');
        expect(s.freshness('vol')).toBe('e7');
        s.forget(new Set(), -1);
        expect(s.checked('/my-files/Secret name')).toBeNull();
        expect(s.freshness('vol')).toBeNull(); // no checked folder left on that volume
    });
});
