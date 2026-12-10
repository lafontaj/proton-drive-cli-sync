import { describe as group, expect, test } from 'bun:test';

import { classifyFailure, describe, exitCodeFor, signedIn } from './authStatus';

group('auth status', () => {
    test('signed in: primary first, no duplicates', () => {
        const s = signedIn('a@x.ch', ['b@x.ch', 'a@x.ch', 'b@x.ch']);
        expect(s).toEqual({ signedIn: true, primaryEmail: 'a@x.ch', emails: ['a@x.ch', 'b@x.ch'] });
        expect(exitCodeFor(s)).toBe(0);
        expect(describe(s)).toBe('Signed in as a@x.ch');
    });

    test('session forgotten during the check: refused', () => {
        const s = classifyFailure(new Error('boom'), false);
        expect(s).toEqual({ signedIn: false, reason: 'session-rejected' });
        expect(exitCodeFor(s)).toBe(3);
    });

    test('an HTTP code alone is not a refusal (403 from a proxy, 401 with a failed renewal)', () => {
        for (const httpCode of [401, 403]) {
            const err = Object.assign(new Error('x'), { httpCode });
            expect(classifyFailure(err, true)).toEqual({ signedIn: null, reason: 'check-failed', error: 'x', httpCode });
        }
    });

    test('network, server error or rate limit: unknown, not signed out', () => {
        for (const err of [
            new TypeError('fetch failed'),
            Object.assign(new Error('Service unavailable'), { httpCode: 503 }),
            Object.assign(new Error('Too many requests'), { httpCode: 429 }),
            'plain string',
            null,
        ]) {
            const s = classifyFailure(err, true);
            expect(s.signedIn).toBeNull();
            expect(exitCodeFor(s)).toBe(4);
        }
    });

    test('no session', () => {
        const s = { signedIn: false as const, reason: 'no-session' as const };
        expect(exitCodeFor(s)).toBe(3);
        expect(describe(s)).toContain('auth login');
    });
});
