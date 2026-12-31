// The install API client. The UI is only a client of the API (V1-MGR-04): every change goes through it,
// and every call that changes something returns the whole state.

import { base } from '#lib/base.js';
import { session } from './session.svelte.js';

// Under /manage, on the installer's own port and through the hub's proxy alike (B45).
const BASE = `${base}/api/v1/install`;
const AUTH = `${base}/api/v1/auth`;

/**
 * An error from the manager. It always carries a catalogue entry: a code, a message and things to check.
 * Anything else (a network failure, a page that is not JSON) is turned into the same shape here, so the
 * screens only ever show catalogue messages (V1-DOC-02, V1-UI-02).
 */
export class ApiError extends Error {
  /** @param {{ code: string, message: string, check?: string[], detail?: string }} error */
  constructor(error) {
    super(error.message);
    this.error = error;
  }
}

const UNREACHABLE = {
  code: 'MANAGER_UNREACHABLE',
  message: 'The installer cannot reach the manager.',
  check: [
    'Check the manager is running: docker ps should list it.',
    'Reload this page once it is running again.',
  ],
};

/**
 * A call to the manager. Every call says it comes from the installer's own screens (the header a page on
 * another site cannot send), and an answer that the browser is not signed in shows the sign-in screen.
 * @param {string} method
 * @param {string} url
 * @param {unknown} [body]
 */
async function request(method, url, body) {
  /** @type {Record<string, string>} */
  const headers = { 'x-installer': '1' };
  if (body !== undefined) headers['content-type'] = 'application/json';
  let response;
  try {
    response = await fetch(url, {
      method,
      headers,
      credentials: 'same-origin',
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(UNREACHABLE);
  }
  let payload;
  try {
    payload = await response.json();
  } catch {
    throw new ApiError({ ...UNREACHABLE, detail: `HTTP ${response.status}` });
  }
  if (!response.ok) {
    if (payload?.error?.code === 'AUTH_REQUIRED') {
      // Through the hub's own name, signing in is the hub's: loading the page again leads there and back.
      if (response.headers.get('x-installer-signin') === 'hub') window.location.reload();
      else session.status = 'out';
    }
    // The terms changed while this browser was on another screen (B14): show the agreement again.
    if (payload?.error?.code === 'LICENSE_NOT_ACCEPTED') session.licenseStale = true;
    throw new ApiError(payload?.error ?? { ...UNREACHABLE, detail: `HTTP ${response.status}` });
  }
  // An answer that took long started before its end was known: a refusal then comes inside it.
  if (payload?.failed) throw new ApiError(payload.failed);
  return payload;
}

/**
 * @param {string} method
 * @param {string} path
 * @param {unknown} [body]
 */
export const call = (method, path, body) => request(method, `${BASE}${path}`, body);

/**
 * A call that takes this machine's hub apart and starts it again, such as a restore. Taking the hub's
 * network away cuts the browser's connection to the manager while the work goes on, so a lost answer is not
 * a failure: what the manager says next is.
 * @param {string} path
 * @param {unknown} body
 */
export async function callAndReapply(path, body) {
  const before = JSON.stringify((await getState()).apply ?? null);
  try {
    return await call('POST', path, body);
  } catch (e) {
    if (!(e instanceof ApiError) || e.error.code !== UNREACHABLE.code) throw e;
    for (let tries = 0; tries < 30; tries++) {
      await new Promise((done) => setTimeout(done, 2000));
      let state;
      try {
        state = await getState();
      } catch (again) {
        if (again instanceof ApiError && again.error.code === UNREACHABLE.code) continue;
        throw again;
      }
      if (state.stage === 'apply' || JSON.stringify(state.apply ?? null) !== before) return state;
      break;
    }
    throw e;
  }
}

// Signing in to the installer itself, not to the hub (that is Authelia's).
/** @returns {Promise<{ signed_in: boolean }>} */
export const authStatus = () => request('GET', `${AUTH}/status`);
/** @param {string} code */
export const signIn = (code) => request('POST', `${AUTH}/signin`, { code });
export const signOut = () => request('POST', `${AUTH}/signout`, {});

export const getState = () => call('GET', '/state');

// The installer's license agreement (B9): read it, and accept it once per installation.
export const getLicense = () => call('GET', '/license');
/** @param {string} version */
export const acceptLicense = (version) => call('POST', '/license/accept', { version });
export const post = (/** @type {string} */ path, /** @type {unknown} */ body) =>
  call('POST', path, body ?? {});

/**
 * A step's action (V1-AUTH-06): a POST to its path under the install API. The answer carries a `link` to
 * open, such as the hub's one-time page where the owner chooses the password of their login. The link is
 * only handed to the screen, never kept.
 * @param {string} path
 * @returns {Promise<{ link: string, expires_in_minutes?: number }>}
 */
export const runAction = (path) => post(`/${path.replace(/^\/+/, '')}`);
