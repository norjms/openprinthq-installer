import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { signIn } from './signin-helper.js';

// The sign-in step's action against the real install API over fakes (backend/tests/support/uiserver.py).
const FAKE = process.env.AHI_FAKE_MANAGER_URL ?? 'http://localhost:18368';

test('the owner gets a one-time link to choose the administrator password @V1-AUTH-06 @V1-UI-04', async ({
  page,
  request,
}) => {
  const response = await request.post(`${FAKE}/__test/scenario/summary`);
  expect(response.ok()).toBeTruthy();
  await signIn(page);
  // Record the tab the button opens instead of opening it: the fake Authentik has no page.
  await page.addInitScript(() => {
    // @ts-ignore
    window.__opened = [];
    // @ts-ignore
    window.open = (url) => (window.__opened.push(String(url)), null);
  });
  await page.goto('/');
  await expect(page.getByTestId('stage-heading')).toHaveText('Summary');
  const signin = page.locator('[data-step="auth.signin"]');
  await expect(signin).toContainText('First choose the administrator');
  await expect(signin).not.toContainText('initial setup');
  await expect(
    signin.getByRole('link', { name: 'Authentik at https://hub.workshop.lan/apps/auth/' }),
  ).toHaveAttribute(
    'href',
    'https://hub.workshop.lan/apps/auth/',
  );
  await expect(signin.getByTestId('step-action')).toContainText('Use the same button again');
  await signin.getByRole('button', { name: "Choose the administrator's password" }).click();
  const link = signin.getByTestId('step-action-link');
  await expect(link).toHaveValue(
    /^https:\/\/hub\.workshop\.lan\/apps\/auth\/if\/flow\/artisanhub-set-password\/\?flow_token=/,
  );
  // @ts-ignore
  const opened = await page.evaluate(() => window.__opened);
  expect(opened).toEqual([await link.inputValue()]);
  await expect(signin.getByTestId('step-action-copy')).toBeVisible();
  const results = await new AxeBuilder({ page }).analyze();
  const bad = results.violations.filter((v) => ['serious', 'critical'].includes(v.impact ?? ''));
  expect(bad.map((v) => `sign-in action: ${v.id} ${v.nodes.map((n) => n.target).join(' ')}`)).toEqual([]);
});
