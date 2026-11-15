import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { signIn } from './signin-helper.js';

// The express install (B47) against the real install API over fakes (backend/tests/support/uiserver.py).
const FAKE = process.env.AHI_FAKE_MANAGER_URL ?? 'http://localhost:18368';

test.beforeEach(async ({ page, request }) => {
  expect((await request.post(`${FAKE}/__test/scenario/fresh`)).ok()).toBeTruthy();
  await signIn(page);
});

test('the first page offers an express install that stops where a check fails @V2-EXPRESS-01', async ({
  page,
}) => {
  await page.goto('/');
  await expect(page.getByTestId('stage-heading')).toHaveText('Your hub');
  await page.getByLabel('Express: everything, from one page').check();
  const form = page.getByTestId('express-form');
  await expect(form).toBeVisible();
  const results = await new AxeBuilder({ page }).analyze();
  const bad = results.violations.filter((v) => ['serious', 'critical'].includes(v.impact ?? ''));
  expect(bad.map((v) => `${v.id} ${v.nodes.map((n) => n.target).join(' ')}`)).toEqual([]);

  await form.getByLabel("Your shop's name").fill('Playwright workshop');
  await form.getByLabel('Where people use the hub').selectOption('false');
  await form.getByLabel("The hub's name").fill('hub.workshop.lan');
  await form.getByLabel("The store's name").fill('shop.workshop.lan');
  await form.getByLabel('Customers reach the store from the internet').uncheck();
  await form.getByLabel('Username').fill('ada');
  await form.getByLabel('Your name').fill('Ada Lovelace');
  await form.getByLabel('Email', { exact: true }).fill('ada@workshop.example');
  // Two passwords that differ are caught on the page, before anything is sent.
  await form.getByLabel('Password', { exact: true }).fill('short');
  await form.getByLabel('Password again').fill('other');
  await page.getByRole('button', { name: 'Install everything' }).click();
  await expect(page.getByTestId('express-mismatch')).toBeVisible();
  // A password the login check refuses stops it there, on the step-by-step screen.
  await form.getByLabel('Password again').fill('short');
  await page.getByRole('button', { name: 'Install everything' }).click();
  await expect(page.getByTestId('express-stopped')).toBeVisible();
  await expect(page.getByTestId('stage-heading')).toHaveText('Guide and verify');
  const status = page.locator('[data-step="owner.account"]').getByTestId('step-status');
  await expect(status).toHaveText('Not yet');
  await expect(status).toHaveClass(/bad/);
});
