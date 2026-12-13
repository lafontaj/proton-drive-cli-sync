import fs from 'node:fs';
import path from 'node:path';

import { ValidationError } from '@protontech/drive-sdk';

import { type ActionArgs, type Command, type Options, sanitizeTerminalText } from '../cli';
import { adaptSharedSdk, acquireLock, LOCK_FILE, releaseLock } from './commandEventsChanges';
import { runStream, type StreamInput } from './streamLogic';

export class CommandEventsStream implements Command {
    group = 'events';
    name = 'stream';
    help =
        'Reads the event stream of each volume from the bookmark given, checks where each root folder is, and ' +
        'reports every event about an item the caller knows. Keeps no state: the caller gives the bookmarks and ' +
        'records the new ones. Read-only: nothing is written to Drive. ' +
        'Usage: events stream -j --input <file.json>  (the file: {"roots": [{"path", "uid"?}], ' +
        '"bookmarks": {"<volume>": "<event id>"}, "known": ["<item id>", ...]})';
    options: Options = {
        input: {
            type: 'string',
            help: 'The JSON file that says what to read (see above).',
        },
    };

    async action({ sdk, paths, config, options }: ActionArgs) {
        const { json, input } = options as { json: boolean; input?: string };
        if (!input) {
            throw new ValidationError('--input <file.json> is required');
        }
        const request = readInput(input);
        const lockPath = path.join(config.appDir, LOCK_FILE);
        if (!acquireLock(lockPath)) {
            throw new ValidationError(`Another run is in progress (lock: ${lockPath})`);
        }
        try {
            const result = await runStream(adaptSharedSdk(sdk, paths), request);
            if (json) {
                console.log(sanitizeTerminalText(JSON.stringify(result)));
                return;
            }
            for (const root of result.roots) {
                const state = 'error' in root ? `${root.missing}: ${root.error}` : 'in place';
                console.log(sanitizeTerminalText(`Root ${root.path}: ${state}`));
            }
            for (const scope of result.scopes) {
                const head = scope.started
                    ? 'stream starts here'
                    : `${scope.eventsRead} event(s) read, ${scope.events.length} reported, ${scope.ignored} ignored`;
                console.log(sanitizeTerminalText(`Volume ${scope.scopeId}: ${head}`));
                if (scope.error) {
                    console.log(sanitizeTerminalText(`  not read: ${scope.error}`));
                }
                for (const event of scope.events) {
                    const what = event.node ? ` ${event.node.type} ${event.node.name}` : '';
                    console.log(sanitizeTerminalText(`  ${event.type}${what}`));
                }
            }
        } finally {
            releaseLock(lockPath);
        }
    }
}

function readInput(file: string): StreamInput {
    let data: unknown;
    try {
        data = JSON.parse(fs.readFileSync(file, 'utf8'));
    } catch (error: unknown) {
        throw new ValidationError(`The input file cannot be read: ${error instanceof Error ? error.message : error}`);
    }
    const d = (data ?? {}) as Record<string, unknown>;
    const roots: StreamInput['roots'] = [];
    for (const item of Array.isArray(d.roots) ? d.roots : []) {
        const r = item as Record<string, unknown>;
        if (typeof r?.path === 'string' && r.path.startsWith('/')) {
            roots.push(typeof r.uid === 'string' && r.uid ? { path: r.path, uid: r.uid } : { path: r.path });
        }
    }
    const bookmarks: Record<string, string> = {};
    const b = d.bookmarks;
    if (b && typeof b === 'object' && !Array.isArray(b)) {
        for (const [scope, id] of Object.entries(b as Record<string, unknown>)) {
            if (typeof id === 'string' && id) {
                bookmarks[scope] = id;
            }
        }
    }
    const known = Array.isArray(d.known) ? d.known.filter((k): k is string => typeof k === 'string' && !!k) : [];
    if (roots.length === 0 && Object.keys(bookmarks).length === 0) {
        throw new ValidationError('The input file names no root folder and no bookmark');
    }
    return { roots, bookmarks, known };
}
