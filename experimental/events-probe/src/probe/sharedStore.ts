/**
 * The records of a run on several folders, as files in the probe's data folder:
 *
 *   shared/scopes/<volume>.json            one bookmark per volume
 *   shared/folders/<volume>-<path>.json    one record per watched folder
 *   shared/legacy/*.json                   single-folder states to take over
 *
 * <volume> and <path> are hashes, so a file name never shows a folder name.
 * The volume is in a folder's file name so that the bookmarks still in use are
 * known without opening the records, which hold whole trees. A record's last
 * modification time says when a run last named it.
 */

import { createHash } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

import { type ProbeState, STATE_VERSION } from './changesLogic';
import { type FolderRecord, type ScopeRecord, SHARED_VERSION, type SharedStore } from './sharedLogic';

function hash(text: string): string {
    return createHash('sha1').update(text, 'utf8').digest('hex');
}

function volumeKey(scopeId: string): string {
    return hash(scopeId).slice(0, 16);
}

function readJson<T>(file: string): T | null {
    try {
        return JSON.parse(fs.readFileSync(file, 'utf8')) as T;
    } catch {
        return null;
    }
}

function writeJson(file: string, data: unknown): void {
    fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
    const tmp = `${file}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(data), { mode: 0o600 });
    fs.renameSync(tmp, file);
}

function remove(file: string): void {
    try {
        fs.unlinkSync(file);
    } catch {}
}

function list(dir: string): string[] {
    try {
        return fs.readdirSync(dir).filter((n) => n.endsWith('.json'));
    } catch {
        return [];
    }
}

export class FileSharedStore implements SharedStore {
    private readonly folders: string;
    private readonly scopes: string;
    private readonly legacyDir: string;

    constructor(dataDir: string) {
        const root = path.join(dataDir, 'shared');
        this.folders = path.join(root, 'folders');
        this.scopes = path.join(root, 'scopes');
        this.legacyDir = path.join(root, 'legacy');
    }

    /** The file of a folder's record, whatever its volume; null when there is none. */
    private folderFile(folderPath: string): string | null {
        const suffix = `-${hash(folderPath)}.json`;
        const name = list(this.folders).find((n) => n.endsWith(suffix));
        return name ? path.join(this.folders, name) : null;
    }

    folder(folderPath: string): FolderRecord | null {
        const file = this.folderFile(folderPath);
        const record = file ? readJson<FolderRecord>(file) : null;
        return record &&
            record.version === SHARED_VERSION &&
            record.folderPath === folderPath &&
            record.folderUid &&
            record.scopeId &&
            record.lastEventId &&
            record.known
            ? record
            : null;
    }

    saveFolder(record: FolderRecord): void {
        const old = this.folderFile(record.folderPath);
        const file = path.join(this.folders, `${volumeKey(record.scopeId)}-${hash(record.folderPath)}.json`);
        writeJson(file, record);
        if (old && old !== file) {
            remove(old);
        }
    }

    dropFolder(folderPath: string): void {
        const file = this.folderFile(folderPath);
        if (file) {
            remove(file);
        }
    }

    touchFolder(folderPath: string): void {
        const file = this.folderFile(folderPath);
        if (file) {
            const now = new Date();
            try {
                fs.utimesSync(file, now, now);
            } catch {}
        }
    }

    scope(scopeId: string): ScopeRecord | null {
        const record = readJson<ScopeRecord>(path.join(this.scopes, `${volumeKey(scopeId)}.json`));
        return record && record.version === SHARED_VERSION && record.scopeId === scopeId && record.lastEventId
            ? record
            : null;
    }

    saveScope(record: ScopeRecord): void {
        writeJson(path.join(this.scopes, `${volumeKey(record.scopeId)}.json`), record);
    }

    dropScope(scopeId: string): void {
        remove(path.join(this.scopes, `${volumeKey(scopeId)}.json`));
    }

    /** The legacy files are few and read once: they are matched by content. */
    private legacyFile(folderPath: string): { file: string; state: ProbeState } | null {
        for (const name of list(this.legacyDir)) {
            const file = path.join(this.legacyDir, name);
            const state = readJson<ProbeState>(file);
            if (state && state.folderPath === folderPath) {
                return { file, state };
            }
        }
        return null;
    }

    legacy(folderPath: string): ProbeState | null {
        const found = this.legacyFile(folderPath);
        if (!found) {
            return null;
        }
        const s = found.state;
        return s.version === STATE_VERSION && s.lastEventId && s.folderUid && s.scopeId && s.known ? s : null;
    }

    dropLegacy(folderPath: string): void {
        const found = this.legacyFile(folderPath);
        if (found) {
            remove(found.file);
        }
    }

    forget(named: Set<string>, olderThanMs: number): string[] {
        const keepSuffixes = new Set([...named].map((p) => `-${hash(p)}.json`));
        const limit = Date.now() - olderThanMs;
        const forgotten: string[] = [];
        const volumesInUse = new Set<string>();
        for (const name of list(this.folders)) {
            const file = path.join(this.folders, name);
            const dash = name.indexOf('-');
            const suffix = name.slice(dash);
            let stale = false;
            if (!keepSuffixes.has(suffix)) {
                try {
                    stale = fs.statSync(file).mtimeMs < limit;
                } catch {}
            }
            if (stale) {
                const record = readJson<FolderRecord>(file);
                remove(file);
                forgotten.push(record?.folderPath ?? name);
                continue;
            }
            volumesInUse.add(name.slice(0, dash));
        }
        for (const name of list(this.scopes)) {
            if (!volumesInUse.has(name.slice(0, -'.json'.length))) {
                remove(path.join(this.scopes, name));
            }
        }
        return forgotten;
    }
}
