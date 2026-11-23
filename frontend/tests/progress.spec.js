import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { FAKE, signIn } from './signin-helper.js';

// Each install phase shows its own progress (B10), against the real install API over fakes
// (backend/tests/support/uiserver.py, scenario apply-progress: a download under way).

/**
 * @param {import('@playwright/test').Page} page
 * @param {import('@playwright/test').APIRequestContext} request
 * @param {string} scenario
 */
async function start(page, request, scenario) {
  const response = await request.post(`${FAKE}/__test/scenario/${scenario}`);
  expect(response.ok()).toBeTruthy();
  await signIn(page);
}

test('a wait counts its seconds on the screen between reports @V1-UI-06', async ({ page, request }) => {
  // B20: the manager last reported 4 seconds; the screen keeps counting with the clock from there.
  await start(page, request, 'apply-wait');
  await page.goto('/');
  const phase = page.getByRole('list', { name: 'Installation phases' }).locator('li[data-phase="network"]');
  const detail = phase.getByTestId('phase-detail');
  await expect(detail).toHaveText(/^Waiting for the hub to be ready: \d+ s so far, up to 180 s$/);
  const seconds = async () => Number(/: (\d+) s so far/.exec((await detail.textContent()) ?? '')?.[1]);
  const first = await seconds();
  await expect.poll(seconds, { timeout: 8000 }).toBeGreaterThanOrEqual(first + 3);
  // The bar follows the same time.
  await expect
    .poll(async () => Number(await phase.getByRole('progressbar').getAttribute('aria-valuenow')))
    .toBeGreaterThanOrEqual(3);
});

test('every install phase has its own progress bar @V1-UI-06 @V1-UI-04', async ({ page, request }) => {
  await start(page, request, 'apply-progress');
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
  await expect(phases.getByRole('progressbar')).toHaveCount(20);

  const bad = (await new AxeBuilder({ page }).analyze()).violations.filter((v) =>
    ['serious', 'critical'].includes(v.impact ?? ''),
  );
  expect(bad.map((v) => v.id)).toEqual([]);
});
