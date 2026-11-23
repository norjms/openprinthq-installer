import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { signIn } from './signin-helper.js';

// The sign-in step's action against the real install API over fakes (backend/tests/support/uiserver.py).
const FAKE = process.env.AHI_FAKE_MANAGER_URL ?? 'http://localhost:18368';

test('the person signs in with their own login, and a forgotten password gets a one-time link @V1-AUTH-06 @V1-UI-04 @V2-OWNER-01', async ({
  page,
  request,
}) => {
  const response = await request.post(`${FAKE}/__test/scenario/summary`);
  expect(response.ok()).toBeTruthy();
  await signIn(page);
  // Record the tab the button opens instead of opening it: the fake hub has no page.
  await page.addInitScript(() => {
    // @ts-ignore
    window.__opened = [];
    // @ts-ignore
    window.open = (url) => (window.__opened.push(String(url)), null);
  });
  await page.goto('/');
  await expect(page.getByTestId('stage-heading')).toHaveText('Overview');
  const signin = page.locator('[data-step="auth.signin"]');
  // The login was named before the install (V2-OWNER-01): the step says to sign in with it.
  await expect(signin).toContainText('sign in as ada with the password you chose before the install');
  await expect(signin.getByRole('link', { name: 'The hub at https://hub.workshop.lan/' })).toHaveAttribute(
    'href',
    'https://hub.workshop.lan/',
  );
  await expect(signin.getByTestId('step-action')).toContainText('The link works once, for 30 minutes');
  await signin.getByRole('button', { name: 'Forgot your password? Choose a new one' }).click();
  const link = signin.getByTestId('step-action-link');
  await expect(link).toHaveValue(/^https:\/\/hub\.example\/account\/password\/fake-one-time-\d+$/);
  // @ts-ignore
  const opened = await page.evaluate(() => window.__opened);
  expect(opened).toEqual([await link.inputValue()]);
  await expect(signin.getByTestId('step-action-copy')).toBeVisible();
  const results = await new AxeBuilder({ page }).analyze();
  const bad = results.violations.filter((v) => ['serious', 'critical'].includes(v.impact ?? ''));
  expect(bad.map((v) => `sign-in action: ${v.id} ${v.nodes.map((n) => n.target).join(' ')}`)).toEqual([]);
});
