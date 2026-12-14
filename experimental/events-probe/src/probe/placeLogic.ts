/**
 * Where a mapping's root folder is: in place, in the trash, moved, or gone.
 * Part of an experimental, read-only probe for proton-drive-cli-sync.
 */

import { type ProbeNode, type ProbeSdk } from './probeTypes';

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
