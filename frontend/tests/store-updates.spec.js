import { expect, test } from '@playwright/test';
import { FAKE, signIn, openSection } from './signin-helper.js';

// The store's updates on the summary (V2-UPD-01, V2-UPD-02), against the real install API over fakes
// (backend/tests/support/uiserver.py).

test.beforeEach(async ({ page, request }) => {
  const response = await request.post(`${FAKE}/__test/scenario/store-updates`);
  expect(response.ok()).toBeTruthy();
  await signIn(page);
});

test('minor releases apply, a major one waits for the owner, and the last update can be rolled back @V2-UPD-01 @V2-UPD-02', async ({
  page,
}) => {
  await page.goto('/');
  await openSection(page, 'Store');
  const panel = page.getByTestId('store-updates');
  await expect(panel.getByTestId('store-updates-last')).toHaveText('Not checked yet.');
  await panel.getByRole('button', { name: 'Check now' }).click();
  await expect(panel.getByTestId('store-updates-last')).toContainText('Updated. WordPress 6.9.1 to 6.9.2.');
  await expect(panel.getByTestId('store-updates-held')).toHaveText('WooCommerce 11.2.2 to 11.3.0 (major)');
  await panel.getByRole('button', { name: 'Roll back to the snapshot before the last update' }).click();
  await expect(panel.getByTestId('store-updates-last')).toHaveText('Rolled back to the snapshot.');
  await expect(panel.getByRole('button', { name: /Roll back/ })).toHaveCount(0);
});
