/**
 * The Drive SDK as the probe uses it, and the lock that keeps two runs of the
 * probe apart. Part of an experimental, read-only probe for
 * proton-drive-cli-sync: it never writes anything to Proton Drive.
 */
import fs from 'node:fs';
import path from 'node:path';

import { type NodeEntity, type ProtonDriveClient, ValidationError } from '@protontech/drive-sdk';

import { type ActionArgs, getName } from '../cli';
import { type SharedNode, type SharedSdk } from './placeLogic';
import { type ProbeEvent, type ProbeNode, type ProbeSdk } from './probeTypes';

/** The lock file of a run, in the probe's data folder. */
export const LOCK_FILE = 'changes.lock';

function adaptSdk(sdk: ProtonDriveClient): ProbeSdk {
    return {
        async getHierarchy(nodeUid: string): Promise<ProbeNode[] | null> {
            try {
                const chain = await sdk.getNodeHierarchy(nodeUid);
                return chain.map(toProbeNode);
            } catch (error: unknown) {
                // "Item not found" and friends: the node is gone. Anything else
                // (network, server) must fail the run so the bookmark stays put.
                if (error instanceof ValidationError) {
                    return null;
                }
                throw error;
            }
        },
        async *iterateEvents(scopeId: string, lastEventId?: string): AsyncIterable<ProbeEvent> {
            for await (const event of sdk.iterateEvents(scopeId, lastEventId)) {
                const e = event as {
                    type: string;
                    eventId: string;
                    nodeUid?: string;
                    parentNodeUid?: string;
                    isTrashed?: boolean;
                };
                yield {
                    type: e.type,
                    eventId: e.eventId,
                    nodeUid: e.nodeUid,
                    parentNodeUid: e.parentNodeUid,
                    isTrashed: e.isTrashed,
                };
            }
        },
    };
}

export function adaptSharedSdk(sdk: ProtonDriveClient, paths: ActionArgs['paths']): SharedSdk {
    let rootUid: string | undefined;
    const shared = (node: NodeEntity): SharedNode => ({ ...toProbeNode(node), scopeId: node.treeEventScopeId });
    return {
        ...adaptSdk(sdk),
        async nodeById(uid: string): Promise<SharedNode | null> {
            try {
                return shared(await sdk.getNode(uid));
            } catch (error: unknown) {
                if (error instanceof ValidationError) {
                    return null;
                }
                throw error;
            }
        },
        async nodeByPath(pathString: string): Promise<{ node: SharedNode } | { error: string }> {
            try {
                return { node: shared(await paths.getNode(pathString)) };
            } catch (error: unknown) {
                if (error instanceof ValidationError) {
                    return { error: error.message };
                }
                throw error;
            }
        },
        async myFilesRootUid(): Promise<string> {
            rootUid ??= (await paths.getNode('/my-files')).uid;
            return rootUid;
        },
    };
}

function toProbeNode(node: NodeEntity): ProbeNode {
    const revision = node.activeRevision;
    return {
        uid: node.uid,
        parentUid: node.parentUid,
        name: getName(node),
        type: node.type,
        trashed: !!node.trashTime,
        size: revision?.claimedSize ?? node.totalStorageSize,
        modificationTime: (revision?.claimedModificationTime ?? node.modificationTime)?.toISOString(),
        revisionUid: revision?.uid,
        sha1: revision?.claimedDigests?.sha1,
    };
}

function removeFile(filePath: string): void {
    try {
        fs.unlinkSync(filePath);
    } catch {}
}

export function acquireLock(lockPath: string): boolean {
    fs.mkdirSync(path.dirname(lockPath), { recursive: true, mode: 0o700 });
    try {
        fs.writeFileSync(lockPath, String(process.pid), { flag: 'wx', mode: 0o600 });
        return true;
    } catch {
        // A lock left by a process that no longer exists is taken over.
        try {
            const pid = Number(fs.readFileSync(lockPath, 'utf8'));
            if (pid > 0) {
                process.kill(pid, 0);
                return false;
            }
        } catch {}
        fs.writeFileSync(lockPath, String(process.pid), { mode: 0o600 });
        return true;
    }
}

export function releaseLock(lockPath: string): void {
    removeFile(lockPath);
}
