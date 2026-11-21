// node --test tools/acceptance_worker: the record service's logic, with GitHub replaced by a fake.
import assert from 'node:assert/strict';
import { generateKeyPairSync, verify, createPublicKey } from 'node:crypto';
import test from 'node:test';
import { check, handle, signedText } from './worker.js';

const { privateKey, publicKey } = generateKeyPairSync('ed25519');
const env = {
  SIGNING_KEY: privateKey.export({ type: 'pkcs8', format: 'der' }).toString('base64'),
  GITHUB_TOKEN: 'token-for-tests',
  ACCEPTANCES_REPO: 'norjms/openprinthq-acceptances',
};
const GOOD = {
  install: 'a'.repeat(64),
  license_version: '3',
  license_sha256: 'b'.repeat(64),
  accepted_at: '2026-11-11T19:00:00+00:00',
  installer_version: '0.0.1',
};

function post(body) {
  const text = JSON.stringify(body);
  return new Request('https://license.example/v1/acceptances', {
    method: 'POST',
    body: text,
    headers: { 'content-type': 'application/json', 'content-length': String(text.length) },
  });
}

test('only an exact acceptance record is taken', () => {
  assert.deepEqual(check(GOOD), GOOD);
  assert.equal(check({ ...GOOD, email: 'x@example.com' }), null);
  assert.equal(check({ ...GOOD, install: 'nope' }), null);
  assert.equal(check([GOOD]), null);
});

test('an acceptance is committed to the private repository, then a signed receipt answers', async () => {
  const calls = [];
  const fake = async (url, init) => {
    calls.push({ url, init });
    return new Response('{}', { status: 201 });
  };
  const answer = await handle(post(GOOD), env, fake);
  assert.equal(answer.status, 201);
  const body = await answer.json();
  assert.match(body.receipt, /^[0-9a-f]{32}$/);
  assert.equal(calls.length, 1);
  assert.match(calls[0].url, /^https:\/\/api\.github\.com\/repos\/norjms\/artisan-hub-acceptances\/contents\/acceptances\/\d{4}\/\d{2}\/\d{2}\//);
  assert.equal(calls[0].init.headers.authorization, 'Bearer token-for-tests');
  const stored = JSON.parse(Buffer.from(JSON.parse(calls[0].init.body).content, 'base64').toString());
  assert.deepEqual(stored, { ...GOOD, receipt: body.receipt, received_at: body.received_at });
  const ok = verify(
    null,
    Buffer.from(signedText(GOOD, body.receipt, body.received_at)),
    createPublicKey(publicKey.export({ type: 'spki', format: 'pem' })),
    Buffer.from(body.signature, 'base64'),
  );
  assert.ok(ok, 'the receipt is signed with the service key');
});

test('no receipt when GitHub does not take the record, and nothing for a bad request', async () => {
  const down = async () => new Response('{}', { status: 500 });
  assert.equal((await handle(post(GOOD), env, down)).status, 502);
  assert.equal((await handle(post({ install: 'x' }), env, down)).status, 400);
  const health = await handle(new Request('https://license.example/health'), env, down);
  assert.equal(health.status, 200);
});
