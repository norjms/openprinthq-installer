import { expect } from '@playwright/test';

// The installer's own sign-in (V1-MGR-06). The fake manager starts signed out and hands out one-time
// codes on a test route, as `signin-link` does on a real host (backend/tests/support/uiserver.py).
export const FAKE = process.env.AHI_FAKE_MANAGER_URL ?? 'http://localhost:18368';

/** A new one-time sign-in code. @param {import('@playwright/test').APIRequestContext} request */
export async function newCode(request) {
  const response = await request.post(`${FAKE}/__test/signin-code`);
  expect(response.ok()).toBeTruthy();
  return (await response.json()).code;
}

/**
 * Sign this page's browser in, through the screens' own call, so the session cookie is the browser's.
 * @param {import('@playwright/test').Page} page
 */
export async function signIn(page) {
  const code = await newCode(page.request);
  const answer = await page.request.post('/api/v1/auth/signin', {
    data: { code },
    headers: { 'x-installer': '1' },
  });
  expect(answer.ok()).toBeTruthy();
}
