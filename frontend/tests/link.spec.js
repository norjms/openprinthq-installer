import { expect, test } from '@playwright/test';
import { FAKE, signIn, openSection } from './signin-helper.js';

// OpenPrintHQ Link for printers on another network (B33), against the real install API over fakes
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
  await openSection(page, 'Printers');
  const step = page.getByTestId('printer-sites').locator('section[data-step="link.site"]');
  await expect(step.getByRole('heading', { name: 'Connect printers on another network' })).toBeVisible();
  await expect(
    step.getByRole('link', { name: 'Download OpenPrintHQ Link for Windows or Mac' }),
  ).toHaveAttribute('href', 'https://github.com/norjms/openprinthq-link/releases/latest');
  await step.getByRole('button', { name: 'Make a pairing code' }).click();
  await expect(step.getByLabel('The pairing code, shown this once')).toHaveValue('KX7P-29QD-MV4A');
  await expect(step.getByLabel('Windows', { exact: true })).toHaveValue(/Restart-Service OpenPrintHQLink$/);
  await expect(step.getByLabel('Mac', { exact: true })).toHaveValue(
    'sudo openprinthq-link connect https://hub.workshop.lan KX7P-29QD-MV4A',
  );
  const command = step.getByLabel('Linux with Docker');
  await expect(command).toHaveValue(/docker run -d --name artisanhub-link .*--network host/);
  await expect(command).toHaveValue(/LINK_HUB=https:\/\/hub\.workshop\.lan -e LINK_PAIR_CODE=KX7P-29QD-MV4A/);
  // Checked on its own every 15 seconds, and lists the address to add the printer by.
  await expect(step.getByTestId('step-status')).toHaveText('Passed', { timeout: 25000 });
  await expect(step).toContainText('P1S at Home');
  await expect(page.locator('body')).not.toContainText('198.18');
});

test('a printer Link sees is added to the farm with its access code, which is not kept @V2-PRINT-01 @V2-PRINT-02', async ({
  page,
}) => {
  await page.goto('/');
  // B45: from now on the installation is run from the hub (said on the settings' Overview).
  await expect(page.getByTestId('manage-url').getByRole('link')).toHaveAttribute(
    'href',
    'https://hub.workshop.lan/manage/',
  );
  await openSection(page, 'Printers');
  const printers = page.getByTestId('printers');
  await expect(printers.getByRole('heading', { name: 'Printers' })).toBeVisible();
  const row = printers.locator('tr[data-printer="198.18.0.1"]');
  await expect(row).toContainText('at Home');
  await row.getByRole('button', { name: 'Add' }).click();
  const form = printers.getByTestId('printer-form');
  await expect(form.getByLabel('Its name in the farm')).toHaveValue('P1S');
  await form.getByLabel('Access code').fill('ZQACCESS7Q9X');
  await form.getByRole('button', { name: 'Add to OpenPrintHQ Farm' }).click();
  await expect(printers.getByTestId('printer-added')).toHaveText('P1S is in OpenPrintHQ Farm.');
  await expect(row).toContainText('In the farm as P1S');
  await expect(printers.getByTestId('printers-count')).toHaveText('Every printer found is in the farm.');
  await expect(page.locator('body')).not.toContainText('ZQACCESS7Q9X');
});

test('a lost printer site is removed after a question that names it and its printers @V2-LINK-08', async ({
  page,
}) => {
  await page.goto('/');
  await openSection(page, 'Printers');
  const printers = page.getByTestId('printers');
  await printers.locator('tr[data-printer="198.18.0.1"]').getByRole('button', { name: 'Add' }).click();
  await printers.getByLabel('Access code').fill('ZQACCESS7Q9X');
  await printers.getByRole('button', { name: 'Add to OpenPrintHQ Farm' }).click();
  const sites = page.getByTestId('sites');
  const home = sites.locator('tr[data-site="a1"]');
  await expect(home).toContainText('Connected');
  await expect(home).toContainText('Paired December 1, 2026');
  await expect(home).toContainText('P1S');
  // Asked first: Cancel leaves it as it is.
  await home.getByRole('button', { name: 'Remove the site Home' }).click();
  const ask = sites.getByTestId('site-remove');
  await expect(ask).toContainText('Remove the site Home?');
  await expect(ask).toContainText('P1S stays in the farm with the print history, but offline.');
  await ask.getByRole('button', { name: 'Cancel' }).click();
  await expect(ask).toHaveCount(0);
  await expect(home).toBeVisible();
  await home.getByRole('button', { name: 'Remove the site Home' }).click();
  await ask.getByRole('button', { name: 'Remove Home' }).click();
  await expect(sites.getByTestId('site-removed')).toHaveText('Home no longer reaches this hub.');
  await expect(home).toHaveCount(0);
  const row = printers.locator('tr[data-printer="198.18.0.1"]');
  await expect(row).toContainText('At no printer site now');
  await expect(row).toContainText('Bambu Lab');
  await expect(row.getByRole('button', { name: 'Remove' })).toBeVisible();
  await expect(page.locator('body')).not.toContainText('198.18');
});
