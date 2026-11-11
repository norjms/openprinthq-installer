// The install API client. The UI is only a client of the API (V1-MGR-04): every change goes through it,
// and every call that changes something returns the whole state.

const BASE = '/api/v1/install';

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
 * @param {string} method
 * @param {string} path
 * @param {unknown} [body]
 */
export async function call(method, path, body) {
  let response;
  try {
    response = await fetch(`${BASE}${path}`, {
      method,
      headers: body === undefined ? {} : { 'content-type': 'application/json' },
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
    throw new ApiError(payload?.error ?? { ...UNREACHABLE, detail: `HTTP ${response.status}` });
  }
  return payload;
}

export const getState = () => call('GET', '/state');
export const post = (/** @type {string} */ path, /** @type {unknown} */ body) =>
  call('POST', path, body ?? {});

/**
 * A step's action (V1-AUTH-06): a POST to its path under the install API. The answer carries a `link` to
 * open, such as the one-time page where the owner chooses Authentik's administrator password. The link is
 * only handed to the screen, never kept.
 * @param {string} path
 * @returns {Promise<{ link: string, expires_in_minutes?: number }>}
 */
export const runAction = (path) => post(`/${path.replace(/^\/+/, '')}`);
