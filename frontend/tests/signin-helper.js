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

// What comes before the keys (V2-OWNER-02): the outside accounts the choices need, then Guide and verify.
/** @param {import('@playwright/test').Page} page */
export async function passAccounts(page) {
  await expect(page.getByTestId('stage-heading')).toHaveText('Create these accounts first');
  await page.getByRole('button', { name: 'I have them, continue' }).click();
  await expect(page.getByTestId('stage-heading')).toHaveText('Guide and verify');
}

// The person's own login, as the first step asks it (V2-OWNER-01), and backups left for later.
/** @param {import('@playwright/test').Page} page */
export async function fillLogin(page) {
  const card = page.locator('[data-step="owner.account"]');
  await card.getByLabel('Username').fill('ada');
  await card.getByLabel('Your name').fill('Ada Lovelace');
  await card.getByLabel('Your email').fill('ada@workshop.example');
  await card.getByLabel('Password', { exact: true }).fill('a-long-test-password');
  await card.getByLabel('Password again').fill('a-long-test-password');
  await card.getByRole('button', { name: 'Verify' }).click();
  await expect(card.getByTestId('step-status')).toHaveText('Passed');
  const backup = page.locator('[data-step="backup.setup"]');
  await backup.getByRole('button', { name: 'Do this later' }).click();
  await expect(backup.getByTestId('step-status')).toHaveText('Left for later');
}

/**
 * Once installed, the page is the installation's settings: open one of its sections (by its name in the list).
 * @param {import('@playwright/test').Page} page
 * @param {string} name
 */
export async function openSection(page, name) {
  await page.getByTestId('settings-nav').getByRole('button', { name, exact: true }).click();
  await expect(page.getByTestId('stage-heading')).toHaveText(name);
}
