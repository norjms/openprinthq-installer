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

test('the license agreement comes first, its accept bar in view, and is asked once @V1-LIC-01 @V1-LIC-03 @V2-LIC-03 @V2-LIC-04 @V1-UI-04', async ({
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

  // However long the text, the accept bar is on screen without scrolling the page (B17), and it says what is
  // sent and kept when accepting (B16).
  const accept = page.getByRole('button', { name: 'Accept and continue' });
  await expect(accept).toBeInViewport();
  await expect(page.getByTestId('license-notice')).toBeInViewport();
  await expect(page.getByTestId('license-notice')).toContainText('fingerprint of this installation');
  await expect(page.getByTestId('license-text')).toContainText('Changes to this agreement');
  // Accepting needs the box ticked.
  await expect(accept).toBeDisabled();
  await page
    .getByLabel(/I have read the ArtisanHub Installer License Agreement, version \d+, and accept it/)
    .check();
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

test('the agreement cannot be accepted while the installer cannot record it @V2-LIC-05', async ({
  page,
  request,
}) => {
  expect((await request.post(`${FAKE}/__test/scenario/offline`)).ok()).toBeTruthy();
  await signIn(page);
  await page.goto('/');
  const heading = page.getByTestId('stage-heading');
  await expect(page.getByTestId('license-notice')).toContainText('must reach our service to accept');
  const box = page.getByLabel(
    /I have read the ArtisanHub Installer License Agreement, version \d+, and accept it/,
  );
  const accept = page.getByRole('button', { name: 'Accept and continue' });
  await box.check();
  await accept.click();
  // Nothing is accepted offline: the error says why, and the installer stays on the agreement.
  await expect(page.getByText('could not record your acceptance')).toBeVisible();
  await page.reload();
  await expect(heading).toHaveText('License agreement');

  // Once the service can be reached, accepting goes through.
  expect((await request.post(`${FAKE}/__test/record-service/up`)).ok()).toBeTruthy();
  await box.check();
  await accept.click();
  await expect(heading).toHaveText('Check this machine');
});
