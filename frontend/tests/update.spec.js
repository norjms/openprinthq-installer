import { expect, test } from '@playwright/test';
import { signIn } from './signin-helper.js';

// Applying a new installer build (B50), against the real install API over fakes (backend/tests/support/uiserver.py).
const FAKE = process.env.AHI_FAKE_MANAGER_URL ?? 'http://localhost:18368';

test('the summary offers an update when this build would change the installation, and applies it @V2-UPDATE-01', async ({
  page,
  request,
}) => {
  expect((await request.post(`${FAKE}/__test/scenario/update`)).ok()).toBeTruthy();
  await signIn(page);
  await page.goto('/');
  const panel = page.getByTestId('update-ready');
  await expect(panel).toContainText('An update is ready');
  await expect(panel).toContainText('1 part changes');
  await panel.getByRole('button', { name: 'Apply the update' }).click();
  // The install screen follows it, then the summary again, with nothing left to update.
  await expect(page.getByTestId('stage-heading')).toHaveText('Overview', { timeout: 60000 });
  await expect(page.getByTestId('update-ready')).toHaveCount(0);
});
