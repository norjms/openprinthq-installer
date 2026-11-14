import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { FAKE, newCode, signIn } from './signin-helper.js';

// The installer's own sign-in, its service account (V1-MGR-06, V1-MGR-07), against the fake manager
// (backend/tests/support/uiserver.py), which runs the real sign-in.
// The fake manager runs from source, so the page shows the source image's command (B5).
const COMMAND = 'sudo docker exec artisanhub-manager python -m manager signin-link';
const LOGS = 'sudo docker logs artisanhub-manager 2>&1 | grep "Sign in" | tail -1';

/** @param {import('@playwright/test').Page} page @param {string} where */
async function accessible(page, where) {
  const results = await new AxeBuilder({ page }).analyze();
  const bad = results.violations.filter((v) => ['serious', 'critical'].includes(v.impact ?? ''));
  expect(bad.map((v) => `${where}: ${v.id} ${v.nodes.map((n) => n.target).join(' ')}`)).toEqual([]);
}

test.beforeEach(async ({ request }) => {
  const response = await request.post(`${FAKE}/__test/scenario/fresh`);
  expect(response.ok()).toBeTruthy();
});

test('a browser not signed in sees how to sign in, and a link signs it in @V1-MGR-06 @V1-UI-04', async ({
  page,
}) => {
  await page.goto('/');
  const screen = page.getByTestId('signin-screen');
  await expect(screen).toBeVisible();
  await expect(page.getByTestId('signin-heading')).toHaveText('Sign in to the installer');
  await expect(page.getByTestId('signin-logs-command')).toHaveText(LOGS);
  await expect(page.getByTestId('signin-command')).toHaveText(COMMAND);
  await expect(page.getByTestId('stage-heading')).toHaveCount(0);
  await expect(page.getByTestId('signout-button')).toHaveCount(0);
  await accessible(page, 'signed out');

  const code = await newCode(page.request);
  await page.goto(`/signin#${code}`);
  await expect(page.getByTestId('stage-heading')).toHaveText('Your hub');
  expect(new URL(page.url()).hash).toBe('');
  await expect(page.getByTestId('signout-button')).toBeVisible();
  await accessible(page, 'signed in');
  // The browser stays signed in.
  await page.reload();
  await expect(page.getByTestId('stage-heading')).toHaveText('Your hub');
  // B5: opening the link again while signed in goes to the installer, not to an error.
  await page.goto(`/signin#${code}`);
  await expect(page.getByTestId('stage-heading')).toHaveText('Your hub');
  await expect(page.getByTestId('signin-error')).toHaveCount(0);
  // A link works once: in a browser not signed in, the used link is refused.
  await page.context().clearCookies();
  await page.goto(`/signin#${code}`);
  await expect(page.getByTestId('signin-error')).toContainText('That sign-in link does not work');
});

test('a link that does not work, or has no code, shows the command for a new one @V1-MGR-06 @V1-UI-04', async ({
  page,
}) => {
  await page.goto('/signin#not-a-real-code');
  const error = page.getByTestId('signin-error');
  await expect(error).toContainText(
    'That sign-in link does not work. Each link works once, within 24 hours.',
  );
  await expect(error.locator('[data-code]')).toHaveAttribute('data-code', 'AUTH_CODE_INVALID');
  await expect(page.getByTestId('signin-command')).toHaveText(COMMAND);
  expect(new URL(page.url()).hash).toBe('');
  await accessible(page, 'bad link');

  await page.goto('/signin');
  await expect(page.getByTestId('signin-error')).toContainText('Copy the whole link');
  await expect(page.getByTestId('signin-command')).toHaveText(COMMAND);
});

test('sign out returns to the sign-in screen, and so does a session that ended @V1-MGR-07 @V1-MGR-06', async ({
  page,
}) => {
  await signIn(page);
  await page.goto('/');
  await expect(page.getByTestId('stage-heading')).toHaveText('Your hub');
  await page.getByTestId('signout-button').click();
  await expect(page.getByTestId('signin-screen')).toBeVisible();
  await page.reload();
  await expect(page.getByTestId('signin-screen')).toBeVisible();

  // Signed in again, the session then ends elsewhere: the next call shows the sign-in screen.
  await signIn(page);
  await page.goto('/');
  await expect(page.getByTestId('stage-heading')).toHaveText('Your hub');
  await page.context().clearCookies();
  await page.getByLabel("Your shop's name").fill('Session workshop');
  await page.getByLabel('Only at home or in the workshop').check();
  await page.getByLabel("The hub's name").fill('hub.workshop.lan');
  await page.getByRole('button', { name: 'Continue' }).click();
  await expect(page.getByTestId('signin-screen')).toBeVisible();
  await accessible(page, 'session ended');
});
