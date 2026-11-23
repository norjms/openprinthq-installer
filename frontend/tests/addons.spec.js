import { expect, test } from '@playwright/test';
import { FAKE, signIn, openSection } from './signin-helper.js';

// The hub's companions on the summary (V2-ADD-01, V2-ADD-02), against the real install API over fakes
// (backend/tests/support/uiserver.py).

test.beforeEach(async ({ page, request }) => {
  const response = await request.post(`${FAKE}/__test/scenario/summary`);
  expect(response.ok()).toBeTruthy();
  await signIn(page);
});

test('a companion gets its key once, with the hub address, and passes on its own when used @V2-ADD-01 @V2-ADD-02', async ({
  page,
  request,
}) => {
  test.setTimeout(60000);
  await page.goto('/');
  await openSection(page, 'Companions');
  const companions = page.getByTestId('companions');
  await expect(companions.getByRole('heading', { name: "Connect the hub's companions" })).toBeVisible();
  const phone = companions.locator('section[data-step="addon.phone"]');
  const browser = companions.locator('section[data-step="addon.browser"]');
  await expect(browser.getByRole('link', { name: "The hub's Add-on page" })).toHaveAttribute(
    'href',
    'https://hub.workshop.lan/add-on',
  );
  await phone.getByRole('button', { name: 'Make the key' }).click();
  const key = phone.getByLabel('The key, shown this once');
  await expect(key).toHaveValue(/^ahk_app_/);
  await expect(phone.getByTestId('step-action-key').getByText('https://hub.workshop.lan')).toBeVisible();
  await expect(phone.getByTestId('step-status')).toHaveText('To do');

  const used = await request.post(`${FAKE}/__test/use-app-keys`);
  expect(used.ok()).toBeTruthy();
  // Checked on its own every 15 seconds.
  await expect(phone.getByTestId('step-status')).toHaveText('Passed', { timeout: 25000 });
});
