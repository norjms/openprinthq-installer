import { expect, test } from '@playwright/test';
import { FAKE, passAccounts, signIn } from './signin-helper.js';

// Email in the interview (V2-MAIL-01), against the real install API over fakes
// (backend/tests/support/uiserver.py).

test('Resend is checked again on its own, with a countdown, until the domain is verified @V2-MAIL-02', async ({
  page,
  request,
}) => {
  // B21: the first check finds the domain not verified yet; the card counts down and checks again itself.
  const response = await request.post(`${FAKE}/__test/scenario/resend-wait`);
  expect(response.ok()).toBeTruthy();
  await signIn(page);
  await page.goto('/');
  await expect(page.getByTestId('stage-heading')).toHaveText('Guide and verify');
  const card = page.locator('section[data-step="mail.resend"]');
  await card.getByLabel('Resend API key').fill('re_test_key');
  await card.getByLabel('Send from').fill('Workshop Shop <orders@workshop.example>');
  await card.getByLabel('Send a test message to').fill('owner@example.net');
  await card.getByRole('button', { name: 'Verify' }).click();
  await expect(card.getByTestId('step-status')).toHaveText('Not yet');
  await expect(card.getByTestId('recheck')).toHaveText(/^Checking again in [12] s\.$/);
  await expect(card.getByTestId('step-status')).toHaveText('Passed', { timeout: 10000 });
  await expect(card.getByTestId('recheck')).toHaveCount(0);
});

test.describe('the email question', () => {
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
    await page.getByLabel("Your shop's name").fill('Mail workshop');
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
    const mail = page.locator('fieldset[data-component="mail"]');
    await expect(mail.getByRole('radio', { name: /Send with Resend/ })).toBeVisible();
    await expect(mail.getByRole('radio', { name: 'My own mail server' })).toBeVisible();
    await mail.getByRole('radio', { name: 'Not yet' }).check();
    await expect(mail.getByText("the store's order emails may not arrive")).toBeVisible();
    await mail.getByRole('radio', { name: /Send with Resend/ }).check();
    await page.getByRole('button', { name: 'Continue' }).click();

    await passAccounts(page);
    await expect(heading).toHaveText('Guide and verify');
    const review = page.getByRole('region', { name: 'What will be installed' });
    await expect(review.locator('[data-review="mail"]')).toHaveText('Send with Resend');
    await expect(page.getByRole('heading', { name: 'Send email with Resend' })).toBeVisible();
    await expect(page.getByLabel('Resend API key')).toBeVisible();
  });
});
