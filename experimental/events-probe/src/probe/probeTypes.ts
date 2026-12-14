/**
 * What the probe reads from the Drive SDK: a node and an event, in the few
 * fields it needs. Part of an experimental, read-only probe for
 * proton-drive-cli-sync: it never writes anything to Proton Drive.
 *
 * Kept apart from the SDK so that the logic can be tested with a fake.
 */

/** Minimal view of a node, as the probe needs it. */
export type ProbeNode = {
    uid: string;
    parentUid?: string;
    name: string;
    type: string;
    trashed: boolean;
    size?: number;
    modificationTime?: string;
    revisionUid?: string;
    sha1?: string;
};

/** Minimal view of a Drive event. */
export type ProbeEvent = {
    type: string;
    eventId: string;
    nodeUid?: string;
    /** Parent of the node after the change, in clear in the event. */
    parentNodeUid?: string;
    isTrashed?: boolean;
};

/** What the logic needs from the SDK. */
export interface ProbeSdk {
    /** Root → node, or null when the node no longer exists. */
    getHierarchy(nodeUid: string): Promise<ProbeNode[] | null>;
    /** Events after `lastEventId`; without it, one FastForward with the current id. */
    iterateEvents(scopeId: string, lastEventId?: string): AsyncIterable<ProbeEvent>;
}

export const EVENT = {
    NodeCreated: 'node_created',
    NodeUpdated: 'node_updated',
    NodeDeleted: 'node_deleted',
    TreeRefresh: 'tree_refresh',
    TreeRemove: 'tree_remove',
    FastForward: 'fast_forward',
} as const;
