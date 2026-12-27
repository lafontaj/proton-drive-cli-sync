import { type ActionArgs, type Command, sanitizeTerminalText } from '../cli';
import { type AuthStatus, classifyFailure, describe, exitCodeFor, signedIn } from './authStatus';

type AccountAddresses = {
    getOwnPrimaryAddress(): Promise<{ email: string }>;
    getOwnAddresses(): Promise<{ email: string }[]>;
};

/**
 * Says whether the probe has a working session, and for which account.
 *
 * Reads the account's addresses, which needs a valid session and the key
 * password: a stored session that Proton no longer accepts is reported as
 * signed out. Writes nothing to Drive and reads no folder. The only change it
 * can cause is the SDK's own: a session Proton refuses to renew is forgotten,
 * as it would be by any other command.
 */
export class CommandAuthStatus implements Command {
    group = 'auth';
    name = 'status';
    help =
        'Says whether the probe is signed in, and to which account. Exit code: 0 signed in, 3 signed out, 4 could not check.';
    isAuthAction = true;

    async action(actionArgs: ActionArgs) {
        const {
            auth,
            options: { json },
        } = actionArgs;
        // The session object carries the account addresses; ActionArgs does not name them.
        const addresses = (actionArgs as ActionArgs & { addresses: AccountAddresses }).addresses;

        let status: AuthStatus;
        if (!auth.isLoggedIn()) {
            status = { signedIn: false, reason: 'no-session' };
        } else {
            try {
                const primary = await addresses.getOwnPrimaryAddress();
                const all = await addresses.getOwnAddresses();
                status = signedIn(
                    primary.email,
                    all.map((a) => a.email),
                );
            } catch (error: unknown) {
                status = classifyFailure(error, auth.isLoggedIn());
            }
        }

        console.log(sanitizeTerminalText(json ? JSON.stringify(status) : describe(status)));
        process.exitCode = exitCodeFor(status);
    }
}
