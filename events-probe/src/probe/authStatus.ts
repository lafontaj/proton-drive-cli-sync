/**
 * The answer of `auth status`, kept apart from the command so that it can be
 * tested without a session or a network.
 *
 * Three answers, because the application acts differently on each:
 * - signed in: the session works, and these are the account's addresses;
 * - signed out: there is no session, or Proton refused it — sign in again;
 * - unknown: the check itself failed (network, server) — do not ask the user
 *   to sign in again for that; try again later.
 */

export type AuthStatus =
    | { signedIn: true; primaryEmail: string; emails: string[] }
    | { signedIn: false; reason: 'no-session' | 'session-rejected' }
    | { signedIn: null; reason: 'check-failed'; error: string; httpCode?: number };

/** Exit codes: 0 signed in, 3 signed out, 4 unknown. */
export const EXIT_SIGNED_IN = 0;
export const EXIT_SIGNED_OUT = 3;
export const EXIT_UNKNOWN = 4;

export function exitCodeFor(status: AuthStatus): number {
    if (status.signedIn === true) {
        return EXIT_SIGNED_IN;
    }
    return status.signedIn === false ? EXIT_SIGNED_OUT : EXIT_UNKNOWN;
}

export function signedIn(primaryEmail: string, emails: string[]): AuthStatus {
    // Primary first, no duplicates, order kept.
    const all = [primaryEmail, ...emails.filter((e) => e !== primaryEmail)];
    return { signedIn: true, primaryEmail, emails: [...new Set(all)] };
}

/**
 * Classifies a failed check.
 *
 * `stillLoggedIn` is read after the failure. When Proton refuses to renew a
 * session (a 4xx answer to the renewal, other than 429), the SDK forgets it:
 * a session that disappeared during the check was refused. That is the only
 * signal trusted here. An HTTP code alone is not: a 403 can come from a proxy
 * or a captive portal as well as from Proton, and a 401 whose renewal failed
 * on a server error or a rate limit says nothing about the session. Those are
 * reported as "could not check", with the code, rather than as signed out.
 */
export function classifyFailure(error: unknown, stillLoggedIn: boolean): AuthStatus {
    if (!stillLoggedIn) {
        return { signedIn: false, reason: 'session-rejected' };
    }
    const message = error instanceof Error ? error.message : String(error);
    const httpCode = (error as { httpCode?: unknown } | null)?.httpCode;
    return typeof httpCode === 'number'
        ? { signedIn: null, reason: 'check-failed', error: message, httpCode }
        : { signedIn: null, reason: 'check-failed', error: message };
}

export function describe(status: AuthStatus): string {
    if (status.signedIn === true) {
        return `Signed in as ${status.primaryEmail}`;
    }
    if (status.signedIn === false) {
        return status.reason === 'no-session'
            ? 'Not signed in. Run: proton-sync-events auth login'
            : 'The session was refused by Proton (expired or signed out). Run: proton-sync-events auth login';
    }
    return `Could not check the session: ${status.error}`;
}
