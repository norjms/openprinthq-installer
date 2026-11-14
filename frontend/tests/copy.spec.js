import { expect, test } from '@playwright/test';
import { FAKE, signIn } from './signin-helper.js';

// What the screens say, from the review of sha-3104f1b (B27 to B32, round 39), against the real install API
// over fakes (backend/tests/support/uiserver.py).

test.beforeEach(async ({ page, request }) => {
  const response = await request.post(`${FAKE}/__test/scenario/fresh`);
  expect(response.ok()).toBeTruthy();
  await signIn(page);
});

test('step 4 names PostgreSQL, says why Resend, and the tunnel and desktop choices say what they mean @V2-COPY-02 @V2-COPY-03 @V2-COPY-04 @V2-COPY-05 @V2-COPY-06', async ({
  page,
}) => {
  await page.goto('/');
  await page.getByRole('button', { name: 'Run the checks' }).click();
  await page.getByRole('button', { name: 'Continue' }).click();
  await page.getByLabel("Your shop's name").fill('Artisan Prints');
  await page.getByLabel('Only at home or in the workshop').check();
  await page.getByLabel("The hub's name").fill('hub.workshop.lan');
  await page.getByRole('button', { name: 'Continue' }).click();
  await expect(page.getByTestId('stage-heading')).toHaveText('Components');

  const database = page.locator('fieldset[data-component="database"]');
  await expect(database.locator('legend')).toHaveText('Database for the hub: PostgreSQL');
  await expect(page.getByTestId('about-database')).toHaveText(
    /^The installer runs PostgreSQL \d+\.\d+\. A PostgreSQL you already run must be version \d+ or newer\.$/,
  );
  await expect(page.locator('fieldset[data-component="openprinthq"] legend')).toHaveText(
    'ArtisanHub Farm, the print farm: install it, or connect the one you run',
  );
  // B29: OpenPrintHQ is named once, in the line saying ArtisanHub Farm is a fork of it (since the farm screen
  // went with Legacy farm, that line is ArtisanHub Farm's question here).
  await expect(page.getByText(/OpenPrintHQ/)).toHaveCount(1);
  await expect(page.getByTestId('about-openprinthq')).toContainText(
    'ArtisanHub Farm is a fork of OpenPrintHQ',
  );
  await expect(page.getByTestId('about-mail')).toContainText('no mail server to run');
  await expect(page.getByTestId('about-mail')).toContainText('3,000 emails a month and up to 100 a day');

  await page.locator('fieldset[data-component="store"]').getByLabel('Install it for me').check();
  await expect(page.getByTestId('store-reach')).toContainText(
    'it works even when your internet provider blocks incoming connections (CGNAT, blocked ports 80 and 443, or no public address)',
  );
  await page
    .locator('fieldset[data-component="orcaslicer"]')
    .getByRole('radio', { name: 'Install it' })
    .check();
  const desktops = page.getByTestId('orca-desktops-choice');
  await expect(desktops).not.toContainText('their own printers');
  await expect(desktops).toContainText('the printers the owner allows them');
});
