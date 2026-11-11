import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { FAKE, signIn } from './signin-helper.js';

// Each install phase shows its own progress (B10), against the real install API over fakes
// (backend/tests/support/uiserver.py, scenario apply-progress: a download under way).

test.beforeEach(async ({ page, request }) => {
  const response = await request.post(`${FAKE}/__test/scenario/apply-progress`);
  expect(response.ok()).toBeTruthy();
  await signIn(page);
});

test('every install phase has its own progress bar @V1-UI-06 @V1-UI-04', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByTestId('stage-heading')).toHaveText('Install');
  const phases = page.getByRole('list', { name: 'Installation phases' });
  const bar = (/** @type {string} */ id) => phases.locator(`li[data-phase="${id}"]`).getByRole('progressbar');

  await expect(bar('secrets')).toHaveAttribute('aria-valuenow', '100');
  await expect(bar('images')).toHaveAttribute('aria-valuenow', '42');
  await expect(phases.locator('li[data-phase="images"]').getByTestId('phase-detail')).toHaveText(
    'Downloading postgres:16.15-alpine, 3 of 9: 42 MB of 100 MB',
  );
  await expect(bar('network')).toHaveAttribute('aria-valuenow', '0');
  await expect(phases.getByRole('progressbar')).toHaveCount(17);

  const bad = (await new AxeBuilder({ page }).analyze()).violations.filter((v) =>
    ['serious', 'critical'].includes(v.impact ?? ''),
  );
  expect(bad.map((v) => v.id)).toEqual([]);
});
