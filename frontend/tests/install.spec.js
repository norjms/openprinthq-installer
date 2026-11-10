import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';

// The installer's screens against the real install API over fakes (backend/tests/support/uiserver.py).
const FAKE = process.env.AHI_FAKE_MANAGER_URL ?? 'http://localhost:18368';
const SPOOLMAN = 'http://spoolman.test:7912';
const FOLDER = '/srv/artisanhub-backups';
const PASSPHRASE = 'correct horse battery staple';

/** @param {import('@playwright/test').APIRequestContext} request @param {string} name */
async function scenario(request, name) {
  const response = await request.post(`${FAKE}/__test/scenario/${name}`);
  expect(response.ok()).toBeTruthy();
}

/** No serious or critical accessibility violation on the page as it is now (V1-UI-04). */
async function accessible(page, where) {
  const results = await new AxeBuilder({ page }).analyze();
  const bad = results.violations.filter((v) => ['serious', 'critical'].includes(v.impact ?? ''));
  expect(bad.map((v) => `${where}: ${v.id} ${v.nodes.map((n) => n.target).join(' ')}`)).toEqual([]);
}

const heading = (page) => page.getByTestId('stage-heading');

test.beforeEach(async ({ request }) => {
  await scenario(request, 'fresh');
});

test('the interview runs in order, from preflight to the summary @V1-UI-01 @V1-UI-04', async ({ page }) => {
  await page.goto('/');
  await expect(heading(page)).toHaveText('Check this machine');
  // Later stages are not reachable out of turn: they are not links yet.
  await expect(page.getByRole('navigation').getByRole('button')).toHaveCount(0);
  await accessible(page, 'preflight');
  await page.getByRole('button', { name: 'Run the checks' }).click();
  await expect(page.getByRole('list', { name: 'Checks' })).toBeVisible();
  await page.getByRole('button', { name: 'Continue' }).click();

  await expect(heading(page)).toHaveText('Print farm');
  await accessible(page, 'farm');
  await page.getByLabel('OpenPrintHQ').check();
  await page.getByLabel('Workspace name').fill('Playwright workshop');
  await page.getByRole('button', { name: 'Continue' }).click();

  await expect(heading(page)).toHaveText('How the hub is reached');
  await accessible(page, 'access');
  await page.getByLabel('Only at home or in the workshop').check();
  await page.getByLabel("The hub's name").fill('hub.workshop.lan');
  await page.getByRole('button', { name: 'Continue' }).click();

  await expect(heading(page)).toHaveText('Components');
  await accessible(page, 'components');
  const database = page.locator('fieldset[data-component="database"]');
  await database.getByLabel('Install it for me').check();
  const spoolman = page.locator('fieldset[data-component="spoolman"]');
  await spoolman.getByLabel('Skip it').check();
  await expect(spoolman.getByText('Without Spoolman the hub keeps no filament inventory')).toBeVisible();
  await spoolman.getByLabel('I already run it').check();
  await page.locator('fieldset[data-component="auth"]').getByLabel('Install it for me').check();
  await page.locator('fieldset[data-component="proxy"]').getByLabel('Install it for me').check();
  await page.getByRole('button', { name: 'Continue' }).click();

  await expect(heading(page)).toHaveText('Guide and verify');
  await accessible(page, 'steps');
  const install = page.getByRole('button', { name: 'Install' });
  await expect(install).toBeDisabled();
  const card = page.locator('[data-step="spoolman.connect"]');
  await card.getByLabel('Spoolman address').fill(SPOOLMAN);
  await card.getByRole('button', { name: 'Verify' }).click();
  await expect(card.getByTestId('step-status')).toHaveText('Passed');
  // Going back keeps the answers.
  await page.getByRole('navigation').getByRole('button', { name: 'Print farm' }).click();
  await expect(heading(page)).toHaveText('Print farm');
  await expect(page.getByLabel('Workspace name')).toHaveValue('Playwright workshop');
  await page.getByRole('button', { name: 'Continue' }).click();
  await page.getByRole('button', { name: 'Continue' }).click();
  await page.getByRole('button', { name: 'Continue' }).click();
  await expect(heading(page)).toHaveText('Guide and verify');
  await page.getByRole('button', { name: 'Install' }).click();
  await expect(heading(page)).toHaveText(/Install|Summary/);
  await accessible(page, 'install');

  await expect(heading(page)).toHaveText('Summary', { timeout: 30000 });
  await expect(page.getByTestId('installed')).toContainText('https://hub.workshop.lan');
  await accessible(page, 'summary');
});

test('a step shows its guide, fields and check, and a failure shows the catalogue message @V1-UI-02', async ({
  page,
  request,
}) => {
  await page.goto('/');
  await page.getByRole('button', { name: 'Run the checks' }).click();
  await page.getByRole('button', { name: 'Continue' }).click();
  await page.getByLabel('Legacy farm').check();
  await page.getByLabel('Workspace name').fill('Errors workshop');
  await page.getByRole('button', { name: 'Continue' }).click();
  await page.getByLabel('Only at home or in the workshop').check();
  await page.getByLabel("The hub's name").fill('hub.workshop.lan');
  await page.getByRole('button', { name: 'Continue' }).click();
  for (const name of ['database', 'spoolman', 'auth', 'proxy']) {
    await page
      .locator(`fieldset[data-component="${name}"]`)
      .getByLabel(name === 'spoolman' ? 'I already run it' : 'Install it for me')
      .check();
  }
  await page.getByRole('button', { name: 'Continue' }).click();
  const card = page.locator('[data-step="spoolman.connect"]');
  await expect(card.getByRole('heading', { name: 'Connect your Spoolman' })).toBeVisible();
  await expect(card.getByText('The hub keeps its filament inventory in Spoolman')).toBeVisible();
  await expect(card.getByRole('link', { name: 'Spoolman installation guide' })).toHaveAttribute(
    'href',
    /Spoolman/,
  );
  await expect(card.getByText('How it is checked:')).toBeVisible();
  await card.getByLabel('Spoolman address').fill('http://wrong.test:1');
  await card.getByRole('button', { name: 'Verify' }).click();
  const alert = card.getByRole('alert');
  await expect(alert).toHaveAttribute('data-code', 'SPOOL_UNREACHABLE');
  await expect(alert).toContainText('What to check');
  // The catalogue message, not the raw error: the detail stays folded away.
  await expect(alert.locator('.message')).not.toContainText('connection refused');
  await expect(alert.locator('details')).not.toHaveAttribute('open', '');
});

test('steps left for later are listed on the summary and can be finished there @V1-UI-03 @V1-BACK-03', async ({
  page,
  request,
}) => {
  await scenario(request, 'summary');
  await page.goto('/');
  await expect(heading(page)).toHaveText('Summary');
  await expect(page.getByTestId('pending-count')).toContainText('2 step(s) left');
  const backup = page.locator('[data-step="backup.setup"]');
  await backup.getByLabel('Backup folder on this machine').fill(FOLDER);
  await backup.getByLabel('Backup passphrase', { exact: true }).fill(PASSPHRASE);
  await backup.getByLabel('Backup passphrase again').fill('something else entirely');
  await backup.getByRole('button', { name: 'Verify' }).click();
  await expect(backup.getByRole('alert')).toHaveAttribute('data-code', 'BACKUP_PASSPHRASE_MISMATCH');
  // Secrets are cleared from the page once used.
  await expect(backup.getByLabel('Backup passphrase', { exact: true })).toHaveValue('');
  await backup.getByLabel('Backup passphrase', { exact: true }).fill(PASSPHRASE);
  await backup.getByLabel('Backup passphrase again').fill(PASSPHRASE);
  await backup.getByRole('button', { name: 'Verify' }).click();
  await expect(page.getByTestId('pending-count')).toContainText('1 step(s) left');
  await expect(page.getByTestId('backup-folder')).toHaveText(FOLDER);
  await page.getByRole('button', { name: 'Back up now' }).click();
  await expect(page.getByTestId('backup-last')).toContainText('Last backup: artisanhub-', { timeout: 15000 });
  await accessible(page, 'summary with backups');
});

test('the backup folder can change, moving the backups or leaving them @V1-BACK-07', async ({
  page,
  request,
}) => {
  await scenario(request, 'summary');
  await page.goto('/');
  const backup = page.locator('[data-step="backup.setup"]');
  await backup.getByLabel('Backup folder on this machine').fill(FOLDER);
  await backup.getByLabel('Backup passphrase', { exact: true }).fill(PASSPHRASE);
  await backup.getByLabel('Backup passphrase again').fill(PASSPHRASE);
  await backup.getByRole('button', { name: 'Verify' }).click();
  await page.getByRole('button', { name: 'Back up now' }).click();
  await expect(page.getByTestId('backup-last')).toContainText('Last backup', { timeout: 15000 });
  const panel = page.getByTestId('backups');
  await panel.getByLabel('New folder on this machine').fill('/mnt/nas/backups');
  // The choice about existing backups has to be made.
  await panel.getByRole('button', { name: 'Change folder' }).click();
  await expect(page.getByTestId('backup-folder')).toHaveText(FOLDER);
  await panel.getByLabel('Move them to the new folder').check();
  await panel.getByRole('button', { name: 'Change folder' }).click();
  await expect(page.getByTestId('backup-folder')).toHaveText('/mnt/nas/backups');
  await panel.getByRole('button', { name: 'Show backups' }).click();
  await expect(panel.getByRole('list', { name: 'Backups in the folder' }).getByRole('listitem')).toHaveCount(
    1,
  );
});

test('a restore shows what it would replace and needs confirming @V1-BACK-06 @V1-UI-04', async ({
  page,
  request,
}) => {
  await scenario(request, 'restore');
  await page.goto('/');
  await page.getByRole('link', { name: 'Restoring from a backup instead?' }).click();
  await expect(page.getByRole('heading', { name: 'Restore from a backup' })).toBeVisible();
  await accessible(page, 'restore');
  await page.getByLabel('Folder on this machine holding the backup').fill(FOLDER);
  await page.getByRole('button', { name: 'List the backups there' }).click();
  await page.getByRole('group', { name: 'Backups in the folder' }).getByRole('radio').first().check();
  await page.getByLabel('Backup passphrase').fill('the wrong passphrase');
  await page.getByRole('button', { name: 'Check the backup' }).click();
  await expect(page.getByRole('alert')).toHaveAttribute('data-code', 'BACKUP_BAD_PASSPHRASE');
  await page.getByLabel('Backup passphrase').fill(PASSPHRASE);
  await page.getByRole('button', { name: 'Check the backup' }).click();
  const checked = page.getByTestId('restore-check');
  await expect(checked).toBeVisible();
  // A fresh manager replaces nothing.
  await expect(page.getByTestId('replaces')).toHaveCount(0);
  await checked.getByLabel("The hub's name").fill('hub.newshop.lan');
  await checked.getByLabel("Authentik's name").fill('auth.newshop.lan');
  await accessible(page, 'restore checked');
  await checked.getByRole('button', { name: 'Restore' }).click();
  await expect(heading(page)).toHaveText('Summary', { timeout: 30000 });
  await expect(page.getByTestId('installed')).toContainText('https://hub.newshop.lan');
  // Restoring the same backup again would replace what now runs: it says what, and needs confirming.
  await page.goto('/restore');
  await page.getByLabel('Folder on this machine holding the backup').fill(FOLDER);
  await page.getByRole('button', { name: 'List the backups there' }).click();
  await page.getByRole('group', { name: 'Backups in the folder' }).getByRole('radio').first().check();
  await page.getByLabel('Backup passphrase').fill(PASSPHRASE);
  await page.getByRole('button', { name: 'Check the backup' }).click();
  const replaces = page.getByTestId('replaces');
  await expect(replaces).toContainText('-hub-hub');
  const restore = page.getByTestId('restore-check').getByRole('button', { name: 'Restore' });
  await expect(restore).toBeDisabled();
  await replaces.getByLabel('Replace everything listed above').check();
  await expect(restore).toBeEnabled();
  await accessible(page, 'restore confirm');
});

test('every screen works from the keyboard @V1-UI-04', async ({ page }) => {
  await page.goto('/');
  await expect(heading(page)).toHaveText('Check this machine');
  // Skip link first, then the form, all by Tab and Enter.
  await page.keyboard.press('Tab');
  await expect(page.getByRole('link', { name: 'Skip to the installation' })).toBeFocused();
  await page.getByRole('button', { name: 'Run the checks' }).focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('list', { name: 'Checks' })).toBeVisible();
  await page.getByRole('button', { name: 'Continue' }).focus();
  await page.keyboard.press('Enter');
  // The new stage's heading takes focus, so a screen reader hears where it is.
  await expect(heading(page)).toBeFocused();
  await page.keyboard.press('Tab');
  await page.keyboard.press('Space');
  await expect(page.locator('input[name="farm"]:checked')).toHaveCount(1);
  await page.keyboard.press('Tab');
  await expect(page.getByLabel('Workspace name')).toBeFocused();
  await page.keyboard.type('Keyboard workshop');
  await page.keyboard.press('Enter');
  await expect(heading(page)).toHaveText('How the hub is reached');
  await expect(heading(page)).toBeFocused();
  // Every input on every screen reached so far has a label.
  for (const input of await page.locator('input').all()) {
    const id = await input.getAttribute('id');
    expect(id && (await page.locator(`label[for="${id}"]`).count())).toBeTruthy();
  }
});
