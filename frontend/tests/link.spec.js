import { expect, test } from '@playwright/test';
import { FAKE, signIn } from './signin-helper.js';

// ArtisanHub Link for printers on another network (B33), against the real install API over fakes
// (backend/tests/support/uiserver.py, scenario link: the Link server reports a connected site with one printer).

test.beforeEach(async ({ page, request }) => {
  const response = await request.post(`${FAKE}/__test/scenario/link`);
  expect(response.ok()).toBeTruthy();
  await signIn(page);
});

test('the Link step makes a pairing code with the Docker command and passes on its own @V2-LINK-04 @V2-LINK-01', async ({
  page,
}) => {
  test.setTimeout(60000);
  await page.goto('/');
  const step = page.getByTestId('printer-sites').locator('section[data-step="link.site"]');
  await expect(step.getByRole('heading', { name: 'Connect printers on another network' })).toBeVisible();
  await expect(step.getByRole('link', { name: 'Download ArtisanHub Link for Windows' })).toHaveAttribute(
    'href',
    'https://github.com/norjms/artisanhub-link/releases',
  );
  await step.getByRole('button', { name: 'Make a pairing code' }).click();
  await expect(step.getByLabel('The pairing code, shown this once')).toHaveValue('KX7P-29QD-MV4A');
  const command = step.getByLabel(/Or run this on a Linux machine with Docker/);
  await expect(command).toHaveValue(/docker run -d --name artisanhub-link .*--network host/);
  await expect(command).toHaveValue(/LINK_HUB=https:\/\/hub\.workshop\.lan -e LINK_PAIR_CODE=KX7P-29QD-MV4A/);
  // Checked on its own every 15 seconds, and lists the address to add the printer by.
  await expect(step.getByTestId('step-status')).toHaveText('Passed', { timeout: 25000 });
  await expect(step).toContainText('add it as 198.18.0.1');
});
