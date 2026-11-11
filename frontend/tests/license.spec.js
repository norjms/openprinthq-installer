import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { FAKE, signIn } from './signin-helper.js';

// The installer's license agreement, its first step once signed in (B9), against the real install API
// over fakes (backend/tests/support/uiserver.py).

test.beforeEach(async ({ page, request }) => {
  const response = await request.post(`${FAKE}/__test/scenario/first-run`);
  expect(response.ok()).toBeTruthy();
  await signIn(page);
});

test('the license agreement comes first and is asked once @V1-LIC-01 @V1-LIC-03 @V1-UI-04', async ({
  page,
}) => {
  await page.goto('/');
  const heading = page.getByTestId('stage-heading');
  await expect(heading).toHaveText('License agreement');
  await expect(page.getByTestId('license-text')).toContainText('What you may do');
  await expect(
    page.getByRole('table', { name: 'Open-source software the installer can set up' }),
  ).toContainText('GNU AGPL-3.0');
  const bad = (await new AxeBuilder({ page }).analyze()).violations.filter((v) =>
    ['serious', 'critical'].includes(v.impact ?? ''),
  );
  expect(bad.map((v) => v.id)).toEqual([]);

  // Accepting needs the box ticked.
  const accept = page.getByRole('button', { name: 'Accept and continue' });
  await expect(accept).toBeDisabled();
  await page.getByLabel(/I have read the ArtisanHub Installer License Agreement and accept it/).check();
  await accept.click();
  await expect(heading).toHaveText('Check this machine');

  // Once accepted, the installer opens straight on its first step.
  await page.reload();
  await expect(page.getByTestId('stage-heading')).toHaveText('Check this machine');
});

test('restoring a backup also waits for the agreement @V1-LIC-02', async ({ page }) => {
  await page.goto('/restore');
  await expect(page.getByTestId('stage-heading')).toHaveText('License agreement');
});
