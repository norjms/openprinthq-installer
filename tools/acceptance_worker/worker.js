// The license acceptance record service (B16, B18, B19), as a Cloudflare Worker.
//
// POST /v1/acceptances takes one acceptance from an installer: the installation's fingerprint, the agreement's
// version and SHA-256, the time it was accepted and the installer's version, and nothing else. It commits the
// record to the private repository ACCEPTANCES_REPO on GitHub, then answers with a receipt signed with Ed25519.
// The installer accepts the terms only with a receipt whose signature checks against the public key it ships
// with, so an acceptance that was not recorded here cannot pass (B19).
//
// Secrets (wrangler secret / the API): GITHUB_TOKEN, a fine-grained token with Contents read and write on that
// one repository; SIGNING_KEY, the Ed25519 private key as base64 PKCS#8. Variable: ACCEPTANCES_REPO
// (owner/name). No caller address is kept.

export const FIELDS = {
  install: /^[0-9a-f]{64}$/,
  license_version: /^[0-9][0-9A-Za-z.-]{0,19}$/,
  license_sha256: /^[0-9a-f]{64}$/,
  accepted_at: /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\+00:00|Z)$/,
  installer_version: /^[0-9A-Za-z.+-]{0,40}$/,
};
const MAX_BODY = 2048;

/** The record, when the body is exactly one acceptance; otherwise null. */
export function check(body) {
  if (!body || typeof body !== 'object' || Array.isArray(body)) return null;
  const keys = Object.keys(body).sort();
  if (keys.join(',') !== Object.keys(FIELDS).sort().join(',')) return null;
  for (const [k, re] of Object.entries(FIELDS)) {
    if (typeof body[k] !== 'string' || !re.test(body[k])) return null;
  }
  return Object.fromEntries(Object.keys(FIELDS).map((k) => [k, body[k]]));
}

/** What the signature covers: every field the installer sent, the receipt and when it was received. */
export function signedText(record, receipt, receivedAt) {
  return [
    'artisanhub-acceptance-v1',
    record.install,
    record.license_version,
    record.license_sha256,
    record.accepted_at,
    record.installer_version,
    receipt,
    receivedAt,
  ].join('\n');
}

function b64(bytes) {
  let s = '';
  for (const b of new Uint8Array(bytes)) s += String.fromCharCode(b);
  return btoa(s);
}

function unb64(text) {
  return Uint8Array.from(atob(text.trim()), (c) => c.charCodeAt(0));
}

async function sign(env, text) {
  const key = await crypto.subtle.importKey('pkcs8', unb64(env.SIGNING_KEY), { name: 'Ed25519' }, false, ['sign']);
  return b64(await crypto.subtle.sign({ name: 'Ed25519' }, key, new TextEncoder().encode(text)));
}

async function commit(env, record, receipt, receivedAt, fetcher) {
  const day = receivedAt.slice(0, 10).replaceAll('-', '/');
  const path = `acceptances/${day}/${receivedAt.replaceAll(':', '')}-${receipt}.json`;
  const content = JSON.stringify({ ...record, receipt, received_at: receivedAt }, null, 2) + '\n';
  const answer = await fetcher(`https://api.github.com/repos/${env.ACCEPTANCES_REPO}/contents/${path}`, {
    method: 'PUT',
    headers: {
      authorization: `Bearer ${env.GITHUB_TOKEN}`,
      accept: 'application/vnd.github+json',
      'user-agent': 'artisanhub-acceptances',
      'content-type': 'application/json',
    },
    body: JSON.stringify({
      message: `Acceptance ${receipt}: license ${record.license_version}`,
      content: b64(new TextEncoder().encode(content)),
    }),
  });
  return answer.ok;
}

function json(status, body) {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

export async function handle(request, env, fetcher = fetch) {
  const url = new URL(request.url);
  if (request.method === 'GET' && url.pathname === '/health') return json(200, { status: 'ok' });
  if (request.method !== 'POST' || url.pathname !== '/v1/acceptances') return json(404, { error: 'not found' });
  const length = Number(request.headers.get('content-length') || '0');
  if (!(length > 0 && length <= MAX_BODY)) return json(413, { error: 'body too large or missing' });
  let record = null;
  try {
    record = check(JSON.parse(await request.text()));
  } catch {
    record = null;
  }
  if (!record) return json(400, { error: 'not an acceptance record' });
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  const receipt = [...bytes].map((b) => b.toString(16).padStart(2, '0')).join('');
  const receivedAt = new Date().toISOString().replace(/\.\d{3}Z$/, '+00:00');
  // Recorded first: no receipt for an acceptance that is not on record.
  if (!(await commit(env, record, receipt, receivedAt, fetcher))) {
    return json(502, { error: 'the acceptance could not be recorded' });
  }
  const signature = await sign(env, signedText(record, receipt, receivedAt));
  return json(201, { receipt, received_at: receivedAt, signature });
}

export default {
  fetch: (request, env) => handle(request, env),
};
