import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { FAKE, passAccounts, signIn } from './signin-helper.js';

// The store in the interview (V2-STORE-01, V2-STORE-02), against the real install API over fakes
// (backend/tests/support/uiserver.py).

test.beforeEach(async ({ page, request }) => {
  const response = await request.post(`${FAKE}/__test/scenario/fresh`);
  expect(response.ok()).toBeTruthy();
  await signIn(page);
});

test('the store is asked with its own name and settings, and shows on the review @V2-STORE-01 @V2-STORE-02 @V1-UI-04', async ({
  page,
}) => {
  const heading = page.getByTestId('stage-heading');
  await page.goto('/');
  await page.getByLabel("Your shop's name").fill('Store workshop');
  await page.getByLabel('Only at home or in the workshop').check();
  await page.getByLabel("The hub's name").fill('hub.workshop.lan');
  await page.getByRole('button', { name: 'Continue' }).click();
  await page.getByRole('button', { name: 'Run the checks' }).click();
  await page.getByRole('button', { name: 'Continue' }).click();
  // OpenPrintHQ Farm is always asked about: here, the one you run.
  await page.locator('fieldset[data-component="openprinthq"]').getByLabel('I already run it').check();

  await expect(heading).toHaveText('Components');
  for (const name of ['database', 'proxy']) {
    await page
      .locator(`fieldset[data-component="${name}"]`)
      .getByRole('radio', { name: /Install it for me/ })
      .check();
  }
  await page
    .locator('fieldset[data-component="spoolman"]')
    .getByRole('radio', { name: /Install it for me/ })
    .check();
  const store = page.locator('fieldset[data-component="store"]');
  await store.getByRole('radio', { name: 'Skip it' }).check();
  await expect(store.getByText('Shopify and Etsy shops you already have can be connected')).toBeVisible();
  await store.getByRole('radio', { name: /Install it for me/ }).check();
  const fields = page.getByTestId('store-fields');
  await expect(fields).toBeVisible();
  await expect(fields.getByLabel('Country (and state)')).toHaveValue('US');
  await expect(fields.getByLabel('Weight unit')).toHaveValue('lbs');
  await fields.getByLabel("The store's name").fill('shop.workshop.lan');
  await fields.getByLabel('Shop title').fill('Workshop prints');
  await fields.getByLabel('Shop email, for orders and the administrator').fill('owner@workshop.lan');
  await fields.getByLabel('Customers reach the store from the internet', { exact: false }).uncheck();
  const bad = (await new AxeBuilder({ page }).analyze()).violations.filter((v) =>
    ['serious', 'critical'].includes(v.impact ?? ''),
  );
  expect(bad.map((v) => v.id)).toEqual([]);
  await page.getByRole('button', { name: 'Continue' }).click();

  await passAccounts(page);
  const review = page.getByRole('region', { name: 'What will be installed' });
  await expect(review.locator('[data-review="store-url"]')).toHaveText('https://shop.workshop.lan');
  await expect(review.locator('[data-review="store"]')).toHaveText('Installed for you');
});

test('a public store goes through a Cloudflare Tunnel unless the owner forwards ports @V2-CF-06 @V2-CF-07', async ({
  page,
}) => {
  const heading = page.getByTestId('stage-heading');
  await page.goto('/');
  await page.getByLabel("Your shop's name").fill('Store workshop');
  await page.getByLabel('Only at home or in the workshop').check();
  await page.getByLabel("The hub's name").fill('hub.workshop.lan');
  await page.getByRole('button', { name: 'Continue' }).click();
  await page.getByRole('button', { name: 'Run the checks' }).click();
  await page.getByRole('button', { name: 'Continue' }).click();
  // OpenPrintHQ Farm is always asked about: here, the one you run.
  await page.locator('fieldset[data-component="openprinthq"]').getByLabel('I already run it').check();

  await expect(heading).toHaveText('Components');
  for (const name of ['database', 'proxy', 'spoolman']) {
    await page
      .locator(`fieldset[data-component="${name}"]`)
      .getByRole('radio', { name: /Install it for me/ })
      .check();
  }
  await page
    .locator('fieldset[data-component="store"]')
    .getByRole('radio', { name: /Install it for me/ })
    .check();
  const fields = page.getByTestId('store-fields');
  await fields.getByLabel("The store's name").fill('shop.workshop.example');
  await fields.getByLabel('Shop title').fill('Workshop prints');
  await fields.getByLabel('Shop email, for orders and the administrator').fill('owner@workshop.example');
  const reach = page.getByTestId('store-reach');
  const tunnel = reach.getByRole('radio', { name: /Through a Cloudflare Tunnel/ });
  const direct = reach.getByRole('radio', { name: /Directly: your router forwards ports 80 and 443/ });
  await expect(tunnel).toBeChecked();
  await expect(direct).not.toBeChecked();
  // Only a public store is asked how it is reached.
  await fields.getByLabel('Customers reach the store from the internet', { exact: false }).uncheck();
  await expect(reach).toHaveCount(0);
  await fields.getByLabel('Customers reach the store from the internet', { exact: false }).check();
  await expect(
    page.getByTestId('store-reach').getByRole('radio', { name: /Through a Cloudflare Tunnel/ }),
  ).toBeChecked();
  await page.getByRole('button', { name: 'Continue' }).click();

  await passAccounts(page);
  // The installer makes the tunnel with the Cloudflare token: nothing to make by hand (V2-CF-07).
  const dns = page.locator('section[data-step="dns.cloudflare"]');
  await expect(
    dns.getByRole('heading', { name: 'Let the installer manage your DNS at Cloudflare' }),
  ).toBeVisible();
  await expect(dns).toContainText('Account, Cloudflare Tunnel, Edit');
});
