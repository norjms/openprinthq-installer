import { expect, test } from '@playwright/test';
import { FAKE, signIn } from './signin-helper.js';

// Email in the interview (V2-MAIL-01), against the real install API over fakes
// (backend/tests/support/uiserver.py).

test.beforeEach(async ({ page, request }) => {
  const response = await request.post(`${FAKE}/__test/scenario/fresh`);
  expect(response.ok()).toBeTruthy();
  await signIn(page);
});

test('email is asked with its own choices, left unanswered is not yet, and Resend is a step @V2-MAIL-01', async ({
  page,
}) => {
  const heading = page.getByTestId('stage-heading');
  await page.goto('/');
  await page.getByRole('button', { name: 'Run the checks' }).click();
  await page.getByRole('button', { name: 'Continue' }).click();
  await page.getByRole('radio', { name: 'Legacy farm' }).check();
  await page.getByLabel('Workspace name').fill('Mail workshop');
  await page.getByRole('button', { name: 'Continue' }).click();
  await page.getByLabel('Only at home or in the workshop').check();
  await page.getByLabel("The hub's name").fill('hub.workshop.lan');
  await page.getByRole('button', { name: 'Continue' }).click();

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
  const mail = page.locator('fieldset[data-component="mail"]');
  await expect(mail.getByRole('radio', { name: /Send with Resend/ })).toBeVisible();
  await expect(mail.getByRole('radio', { name: 'My own mail server' })).toBeVisible();
  await mail.getByRole('radio', { name: 'Not yet' }).check();
  await expect(mail.getByText("the store's order emails may not arrive")).toBeVisible();
  await mail.getByRole('radio', { name: /Send with Resend/ }).check();
  await page.getByRole('button', { name: 'Continue' }).click();

  await expect(heading).toHaveText('Guide and verify');
  const review = page.getByRole('region', { name: 'What will be installed' });
  await expect(review.locator('[data-review="mail"]')).toHaveText('Send with Resend');
  await expect(page.getByRole('heading', { name: 'Send email with Resend' })).toBeVisible();
  await expect(page.getByLabel('Resend API key')).toBeVisible();
});
