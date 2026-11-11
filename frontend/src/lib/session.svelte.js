// Whether this browser is signed in to the installer (V1-MGR-06). 'unknown' until the manager has said;
// 'out' shows the sign-in explanation instead of the screens. Any call answered AUTH_REQUIRED sets 'out'.

// licenseStale: a call was refused with LICENSE_NOT_ACCEPTED, so the layout reads the agreement again (B14).
/** @type {{ status: 'unknown' | 'in' | 'out', licenseStale: boolean }} */
export const session = $state({ status: 'unknown', licenseStale: false });

// The host commands for signing in (docs/running-the-manager.md). Docker needs sudo unless the user is in
// the docker group. Only the newest link works, so the log command keeps the last line (B4, B5).
export const LOGS_COMMAND = 'sudo docker logs artisanhub-manager 2>&1 | grep "Sign in" | tail -1';

/**
 * The command that makes a new link, for the build that is running: the compiled image has no Python.
 * @param {string | undefined} build 'compiled' or 'source', from /health
 */
export function linkCommand(build) {
  return build === 'source'
    ? 'sudo docker exec artisanhub-manager python -m manager signin-link'
    : 'sudo docker exec artisanhub-manager /app/artisanhub-manager signin-link';
}
