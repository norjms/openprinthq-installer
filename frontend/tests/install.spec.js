import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { fillLogin, passAccounts, signIn, openSection } from './signin-helper.js';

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

test.beforeEach(async ({ page, request }) => {
  await scenario(request, 'fresh');
  await signIn(page);
});

test('the interview runs in order, from the hub to the summary @V1-UI-01 @V1-UI-04', async ({ page }) => {
  await page.goto('/');
  // B34: the hub is named first, then this machine is checked.
  await expect(heading(page)).toHaveText('Your hub');
  await expect(page.getByTestId('stage-eyebrow')).toHaveText('Step 1 of 6');
  // Later stages are not reachable out of turn: they are not links yet.
  await expect(page.getByRole('navigation').getByRole('button')).toHaveCount(0);
  await accessible(page, 'access');
  await page.getByLabel("Your shop's name").fill('Playwright workshop');
  await page.getByLabel('Only at home or in the workshop').check();
  await page.getByLabel("The hub's name").fill('hub.workshop.lan');
  await page.getByRole('button', { name: 'Continue' }).click();

  await expect(heading(page)).toHaveText('Check this machine');
  await accessible(page, 'preflight');
  await page.getByRole('button', { name: 'Run the checks' }).click();
  await expect(page.getByRole('list', { name: 'Checks' })).toBeVisible();
  await page.getByRole('button', { name: 'Continue' }).click();

  await expect(heading(page)).toHaveText('Components');
  await accessible(page, 'components');
  const database = page.locator('fieldset[data-component="database"]');
  await database.getByLabel('Install it for me').check();
  const spoolman = page.locator('fieldset[data-component="spoolman"]');
  // Spoolman is always part of the hub: installed, or the one the user runs (round 29).
  await expect(spoolman.getByLabel('Skip it')).toHaveCount(0);
  await spoolman.getByLabel('I already run it').check();
  await expect(page.locator('fieldset[data-component="auth"]')).toHaveCount(0);
  await page.locator('fieldset[data-component="proxy"]').getByLabel('Install it for me').check();
  await page.locator('fieldset[data-component="openprinthq"]').getByLabel('I already run it').check();
  await page.getByRole('button', { name: 'Continue' }).click();

  await expect(heading(page)).toHaveText('Create these accounts first');
  await accessible(page, 'accounts');
  await passAccounts(page);
  await accessible(page, 'steps');
  const install = page.getByRole('button', { name: 'Install' });
  await expect(install).toBeDisabled();
  const card = page.locator('[data-step="spoolman.connect"]');
  await card.getByLabel('Spoolman address').fill(SPOOLMAN);
  await card.getByRole('button', { name: 'Verify' }).click();
  await expect(card.getByTestId('step-status')).toHaveText('Passed');
  // Going back keeps the answers.
  await page.getByRole('navigation').getByRole('button', { name: 'Your hub' }).click();
  await expect(heading(page)).toHaveText('Your hub');
  await expect(page.getByLabel("Your shop's name")).toHaveValue('Playwright workshop');
  await page.getByRole('button', { name: 'Continue' }).click();
  // The check comes next again, with its results kept.
  await expect(heading(page)).toHaveText('Check this machine');
  await expect(page.getByRole('list', { name: 'Checks' })).toBeVisible();
  await page.getByRole('button', { name: 'Continue' }).click();
  await expect(heading(page)).toHaveText('Components');
  await page.getByRole('button', { name: 'Continue' }).click();
  // Going back before the keys shows the accounts again, since the choices may have changed.
  await passAccounts(page);
  await fillLogin(page);
  await page.getByRole('button', { name: 'Install' }).click();
  await expect(heading(page)).toHaveText(/Install|Summary/);
  await accessible(page, 'install');

  await expect(heading(page)).toHaveText('Overview', { timeout: 30000 });
  await expect(page.getByTestId('installed')).toContainText('https://hub.workshop.lan');
  await accessible(page, 'summary');
});

test('a step shows its guide, fields and check, and a failure shows the catalogue message @V1-UI-02', async ({
  page,
  request,
}) => {
  await page.goto('/');
  await page.getByLabel("Your shop's name").fill('Errors workshop');
  await page.getByLabel('Only at home or in the workshop').check();
  await page.getByLabel("The hub's name").fill('hub.workshop.lan');
  await page.getByRole('button', { name: 'Continue' }).click();
  await page.getByRole('button', { name: 'Run the checks' }).click();
  await page.getByRole('button', { name: 'Continue' }).click();
  // OpenPrintHQ Farm is always asked about: here, the one you run.
  await page.locator('fieldset[data-component="openprinthq"]').getByLabel('I already run it').check();
  for (const name of ['database', 'spoolman', 'proxy']) {
    await page
      .locator(`fieldset[data-component="${name}"]`)
      .getByLabel(name === 'spoolman' ? 'I already run it' : 'Install it for me')
      .check();
  }
  await page.getByRole('button', { name: 'Continue' }).click();
  await passAccounts(page);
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
  await expect(heading(page)).toHaveText('Overview');
  await expect(page.getByTestId('pending-count')).toContainText('2 steps left');
  const backup = page.locator('[data-step="backup.setup"]');
  await backup.getByLabel('Where backups go').fill(FOLDER);
  await backup.getByLabel('Backup passphrase', { exact: true }).fill(PASSPHRASE);
  await backup.getByLabel('Backup passphrase again').fill('something else entirely');
  await backup.getByRole('button', { name: 'Verify' }).click();
  await expect(backup.getByRole('alert')).toHaveAttribute('data-code', 'BACKUP_PASSPHRASE_MISMATCH');
  // Secrets are cleared from the page once used.
  await expect(backup.getByLabel('Backup passphrase', { exact: true })).toHaveValue('');
  await backup.getByLabel('Backup passphrase', { exact: true }).fill(PASSPHRASE);
  await backup.getByLabel('Backup passphrase again').fill(PASSPHRASE);
  await backup.getByRole('button', { name: 'Verify' }).click();
  await expect(page.getByTestId('pending-count')).toContainText('1 step left');
  await openSection(page, 'Backups');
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
  await backup.getByLabel('Where backups go').fill(FOLDER);
  await backup.getByLabel('Backup passphrase', { exact: true }).fill(PASSPHRASE);
  await backup.getByLabel('Backup passphrase again').fill(PASSPHRASE);
  await backup.getByRole('button', { name: 'Verify' }).click();
  await openSection(page, 'Backups');
  await page.getByRole('button', { name: 'Back up now' }).click();
  await expect(page.getByTestId('backup-last')).toContainText('Last backup', { timeout: 15000 });
  const panel = page.getByTestId('backups');
  await panel.getByRole('textbox', { name: 'New place' }).fill('/mnt/nas/backups');
  // The choice about existing backups has to be made.
  await panel.getByRole('button', { name: 'Change place' }).click();
  await expect(page.getByTestId('backup-folder')).toHaveText(FOLDER);
  await panel.getByLabel('Move them to the new place').check();
  await panel.getByRole('button', { name: 'Change place' }).click();
  await expect(page.getByTestId('backup-folder')).toHaveText('/mnt/nas/backups');
  await panel.getByRole('button', { name: 'Show backups' }).click();
  await expect(panel.getByRole('list', { name: 'Backups in the folder' }).getByRole('listitem')).toHaveCount(
    1,
  );
});

test('the backups page says what a backup holds, and the model files have a switch @V1-BACK-09 @V1-BACK-07', async ({
  page,
  request,
}) => {
  await scenario(request, 'summary');
  await page.goto('/');
  // Not set up yet: it says where to do that.
  await openSection(page, 'Backups');
  const panel = page.getByTestId('backups');
  await expect(panel).toContainText('Nothing is backed up yet');
  await panel.getByRole('link', { name: 'Overview' }).click();
  const backup = page.locator('[data-step="backup.setup"]');
  await backup.getByLabel('Where backups go').fill(FOLDER);
  await backup.getByLabel('Backup passphrase', { exact: true }).fill(PASSPHRASE);
  await backup.getByLabel('Backup passphrase again').fill(PASSPHRASE);
  await backup.getByRole('button', { name: 'Verify' }).click();
  await openSection(page, 'Backups');
  await expect(panel.getByTestId('backup-models')).toContainText('The next backup makes the first copy');
  await panel.getByRole('button', { name: 'Back up now' }).click();
  await expect(page.getByTestId('backup-last')).toContainText('Last backup', { timeout: 15000 });
  const models = panel.getByTestId('backup-models');
  await expect(models).toContainText(/files, .* copied /);
  await expect(models.getByLabel('Model files')).toBeChecked();
  await accessible(page, 'what a backup holds');
  if (process.env.AHI_SHOTS) await page.screenshot({ path: `${process.env.AHI_SHOTS}/backups-holds.png` });
  await models.getByLabel('Model files').click();
  await expect(models).toContainText('Not backed up');
  await expect(models.getByLabel('Model files')).not.toBeChecked();
  await models.getByLabel('Model files').click();
  await expect(models.getByLabel('Model files')).toBeChecked();
  // A bucket or a server asks for its keys here too.
  await panel.getByRole('textbox', { name: 'New place' }).fill('s3://my-bucket/openprinthq');
  await expect(panel.getByLabel('S3 secret key')).toBeVisible();
  await panel.getByLabel('Leave them where they are').check();
  await panel.getByRole('button', { name: 'Change place' }).click();
  await expect(page.getByRole('alert')).toHaveAttribute('data-code', 'BACKUP_KEYS_MISSING');
  await panel.getByRole('textbox', { name: 'New place' }).fill('sftp://me@backup.example.com:22/openprinthq');
  await expect(panel.getByLabel('SFTP password')).toBeVisible();
});

test('a wrong name can be corrected after an apply that failed @V2-NAME-01', async ({ page, request }) => {
  await scenario(request, 'name-failed');
  await page.goto('/');
  await expect(page.getByRole('button', { name: 'Try again' })).toBeVisible();
  const name = page.getByTestId('hub-name');
  await name.getByLabel('New name').fill('print.lan');
  await accessible(page, 'a failed change of the name');
  await name.getByRole('button', { name: 'Change the name' }).click();
  await expect(name).toContainText('The hub is moving to print.lan');
});

test('a first installation that failed lets the answers be changed @V2-NAME-01', async ({
  page,
  request,
}) => {
  await scenario(request, 'install-failed');
  await page.goto('/');
  await expect(page.getByRole('button', { name: 'Try again' })).toBeVisible();
  await expect(page.getByTestId('hub-name')).toHaveCount(0);
  await page.getByRole('button', { name: 'Back', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Try again' })).toHaveCount(0);
});

test('a first installation stopped by its name is corrected where it stopped @V2-NAME-02', async ({
  page,
  request,
}) => {
  await scenario(request, 'first-name-failed');
  await page.goto('/');
  await expect(page.getByRole('button', { name: 'Try again' })).toBeVisible();
  // The answers are kept from here on: the hub has its first account. The name and the place are not.
  await expect(page.getByRole('button', { name: 'Back', exact: true })).toHaveCount(0);
  const name = page.getByTestId('hub-name');
  await expect(name).toContainText('The installation then carries on');
  const correct = name.getByRole('button', { name: 'Correct it and carry on' });
  await expect(correct).toBeDisabled();
  await name.getByLabel('The right name, if it changes').fill('print.lan');
  await name.getByLabel('Only at home or in the workshop').check();
  await accessible(page, 'a first installation stopped by its name');
  await correct.click();
  await expect(page.getByTestId('installed')).toContainText('https://print.lan', { timeout: 30000 });
});

test('the page says so when the installation finishes and its address closes @V1-UI-06', async ({
  page,
  request,
}) => {
  await scenario(request, 'apply-progress');
  await page.goto('/');
  await expect(heading(page)).toHaveText('Install');
  // What the manager answers another computer once the hub is up: its own port is closed to it (B45).
  await page.route('**/api/v1/install/state', (route) =>
    route.fulfill({
      status: 403,
      contentType: 'application/json',
      body: JSON.stringify({
        error: { code: 'INSTALLER_MOVED', message: 'The installer has moved.', check: [], detail: '' },
      }),
    }),
  );
  const finished = page.getByTestId('finished');
  await expect(finished).toContainText('OpenPrintHQ is installed', { timeout: 15000 });
  await accessible(page, 'finished');
});

test('a restore says that the model files come back too @V1-BACK-09', async ({ page, request }) => {
  await scenario(request, 'restore');
  await page.goto('/restore');
  await page.getByLabel('Where the backup is').fill(FOLDER);
  await page.getByRole('button', { name: 'List the backups there' }).click();
  await page.getByRole('group', { name: 'Backups in the folder' }).getByRole('radio').first().check();
  await page.getByLabel('Backup passphrase').fill(PASSPHRASE);
  await page.getByRole('button', { name: 'Check the backup' }).click();
  await expect(page.getByTestId('model-files')).toContainText('come back too: 2 files');
  await accessible(page, 'restore with model files');
});

test('a restore that cuts the connection on its way still shows its progress @V1-BACK-06', async ({
  page,
  request,
}) => {
  // Taking the hub's network away ends every open connection to the manager, while the restore goes on.
  await scenario(request, 'restore');
  await page.goto('/restore');
  await page.getByLabel('Where the backup is').fill(FOLDER);
  await page.getByRole('button', { name: 'List the backups there' }).click();
  await page.getByRole('group', { name: 'Backups in the folder' }).getByRole('radio').first().check();
  await page.getByLabel('Backup passphrase').fill(PASSPHRASE);
  await page.getByRole('button', { name: 'Check the backup' }).click();
  await page.route('**/api/v1/install/restore', async (route) => {
    await route.fetch();
    await route.abort('connectionreset');
  });
  await page.getByTestId('restore-check').getByRole('button', { name: 'Restore' }).click();
  await expect(heading(page)).toHaveText('Overview', { timeout: 30000 });
});

test('a restore shows what it would replace and needs confirming @V1-BACK-06 @V1-UI-04', async ({
  page,
  request,
}) => {
  await scenario(request, 'restore-no-models');
  await page.goto('/');
  await page.getByRole('link', { name: 'Restoring from a backup instead?' }).click();
  await expect(page.getByRole('heading', { name: 'Restore from a backup' })).toBeVisible();
  await accessible(page, 'restore');
  await page.getByLabel('Where the backup is').fill(FOLDER);
  await page.getByRole('button', { name: 'List the backups there' }).click();
  await page.getByRole('group', { name: 'Backups in the folder' }).getByRole('radio').first().check();
  await page.getByLabel('Backup passphrase').fill('the wrong passphrase');
  await page.getByRole('button', { name: 'Check the backup' }).click();
  await expect(page.getByRole('alert')).toHaveAttribute('data-code', 'BACKUP_BAD_PASSPHRASE');
  await page.getByLabel('Backup passphrase').fill(PASSPHRASE);
  await page.getByRole('button', { name: 'Check the backup' }).click();
  const checked = page.getByTestId('restore-check');
  await expect(checked).toBeVisible();
  // A date people read, not an ISO timestamp, and the hub's name asked first (found in the hand restore).
  await expect(checked).not.toContainText(/\d{4}-\d{2}-\d{2}T\d{2}:/);
  const names = await checked.locator('label[for^="host-"]').allInnerTexts();
  expect(names[0]).toBe("The hub's name");
  // A fresh manager replaces nothing.
  await expect(page.getByTestId('replaces')).toHaveCount(0);
  // Nor has it any model files, and this backup does not bring them (V1-BACK-08).
  await expect(checked.getByTestId('model-files')).toContainText('It does not hold the model files');
  await checked.getByLabel("The hub's name").fill('hub.newshop.lan');
  await accessible(page, 'restore checked');
  await checked.getByRole('button', { name: 'Restore' }).click();
  await expect(heading(page)).toHaveText('Overview', { timeout: 30000 });
  await expect(page.getByTestId('installed')).toContainText('https://hub.newshop.lan');
  await expect(page.getByTestId('step-rerun-note').first()).toContainText('new name');
  // Restoring the same backup again would replace what now runs: it says what, and needs confirming.
  await page.goto('/restore');
  await page.getByLabel('Where the backup is').fill(FOLDER);
  await page.getByRole('button', { name: 'List the backups there' }).click();
  await page.getByRole('group', { name: 'Backups in the folder' }).getByRole('radio').first().check();
  await page.getByLabel('Backup passphrase').fill(PASSPHRASE);
  await page.getByRole('button', { name: 'Check the backup' }).click();
  const replaces = page.getByTestId('replaces');
  await expect(replaces).toContainText('-hub-hub');
  // What the backup cannot bring back stays, and the page says so first (V1-BACK-08).
  await expect(replaces.getByTestId('keeps')).toContainText('-hub-library');
  await expect(page.getByTestId('model-files')).toContainText('stay as they are');
  const restore = page.getByTestId('restore-check').getByRole('button', { name: 'Restore' });
  await expect(restore).toBeDisabled();
  await replaces.getByLabel('Replace everything listed above').check();
  await expect(restore).toBeEnabled();
  await accessible(page, 'restore confirm');
});

test('every screen works from the keyboard @V1-UI-04', async ({ page }) => {
  await page.goto('/');
  await expect(heading(page)).toHaveText('Your hub');
  // Skip link first, then the form, all by Tab and Enter.
  await page.keyboard.press('Tab');
  await expect(page.getByRole('link', { name: 'Skip to the installation' })).toBeFocused();
  await page.getByLabel("Your shop's name").focus();
  await page.keyboard.type('Keyboard workshop');
  await page.getByLabel('Only at home or in the workshop').focus();
  await page.keyboard.press('Space');
  await page.getByLabel("The hub's name").focus();
  await page.keyboard.type('hub.workshop.lan');
  await page.getByRole('button', { name: 'Continue' }).focus();
  await page.keyboard.press('Enter');
  // The new stage's heading takes focus, so a screen reader hears where it is.
  await expect(heading(page)).toHaveText('Check this machine');
  await expect(heading(page)).toBeFocused();
  await page.getByRole('button', { name: 'Run the checks' }).focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('list', { name: 'Checks' })).toBeVisible();
  // Every input on every screen reached so far has a label.
  for (const input of await page.locator('input').all()) {
    const id = await input.getAttribute('id');
    expect(id && (await page.locator(`label[for="${id}"]`).count())).toBeTruthy();
  }
});

/** Run the checks and answer the access questions, for a hub used only at home. */
async function toComponents(page) {
  await page.goto('/');
  await page.getByLabel("Your shop's name").fill('Copy workshop');
  await page.getByRole('radio', { name: 'Only at home or in the workshop' }).check();
  await page.getByRole('textbox', { name: "The hub's name" }).fill('hub.workshop.lan');
  await page.getByRole('button', { name: 'Continue' }).click();
  await page.getByRole('button', { name: 'Run the checks' }).click();
  await page.getByRole('button', { name: 'Continue' }).click();
  await expect(heading(page)).toHaveText('Components');
}

test('checks are listed in a fixed order with what each found and needs @V1-PRE-01', async ({ page }) => {
  await page.goto('/');
  await page.getByLabel("Your shop's name").fill('Checks workshop');
  await page.getByLabel('Only at home or in the workshop').check();
  await page.getByLabel("The hub's name").fill('hub.workshop.lan');
  await page.getByRole('button', { name: 'Continue' }).click();
  // The description names only checks that exist.
  const lede = page.getByTestId('preflight-lede');
  await expect(lede).toContainText('Docker Engine and Docker Compose versions');
  await expect(lede).toContainText('memory');
  await page.getByRole('textbox', { name: /printer's address/ }).fill('192.0.2.10:7125');
  await page.getByRole('button', { name: 'Run the checks' }).click();
  const rows = page.getByRole('list', { name: 'Checks' }).locator('li[data-check]');
  // Nothing answers at the documentation address, so the printer check waits out its probes (B3).
  await expect(rows).toHaveCount(8, { timeout: 15_000 });
  const ids = await rows.evaluateAll((items) => items.map((li) => li.getAttribute('data-check')));
  expect(ids).toEqual([
    'preflight.docker_engine',
    'preflight.compose',
    'preflight.arch',
    'preflight.disk',
    'preflight.memory',
    'preflight.port_80',
    'preflight.port_443',
    'preflight.printer',
  ]);
  // Every row says what it found; the threshold comes from the manager.
  await expect(rows.getByTestId('check-detail')).toHaveCount(8);
  await expect(rows.nth(0).getByTestId('check-detail')).toContainText(', needs 24.0 or newer');
  await expect(rows.nth(3).getByTestId('check-detail')).toContainText('GB free, needs 20 GB');
  // B3: a check that passed with a warning says Warning on its chip, not Passed. Nothing answers at the
  // documentation address, so the printer check warns.
  await expect(rows.nth(7).getByTestId('check-status')).toHaveText('Warning');
  await expect(rows.nth(0).getByTestId('check-status')).toHaveText('Passed');
  // B33: a printer this machine cannot reach may be on another network; OpenPrintHQ Link is offered for it.
  const offer = page.getByTestId('link-offer');
  await expect(offer).toContainText('Printers on another network?');
  await expect(offer).toContainText('Connect printers on another network');
  await accessible(page, 'preflight with details');
});

test('there is no farm question, OpenPrintHQ Farm is explained, and the shop name too @V1-FARM-01 @V2-COPY-01 @V2-COPY-03', async ({
  page,
}) => {
  await page.goto('/');
  // OpenPrintHQ Farm is the only farm: the hub's questions come first (B34).
  await expect(heading(page)).toHaveText('Your hub');
  await expect(page.getByRole('navigation').getByRole('button', { name: 'Print farm' })).toHaveCount(0);
  await expect(page.getByText(/Legacy farm/)).toHaveCount(0);
  // The shop's name is asked beside the hub's name, never as a first team (B27).
  await expect(page.getByRole('textbox', { name: "Your shop's name" })).toHaveAccessibleDescription(
    /shop's or business's name/,
  );
  await expect(page.getByText(/first team|workspace/i)).toHaveCount(0);
  await page.getByLabel("Your shop's name").fill('Farm workshop');
  await page.getByLabel('Only at home or in the workshop').check();
  await page.getByLabel("The hub's name").fill('hub.workshop.lan');
  await page.getByRole('button', { name: 'Continue' }).click();
  await page.getByRole('button', { name: 'Run the checks' }).click();
  await page.getByRole('button', { name: 'Continue' }).click();
  await expect(heading(page)).toHaveText('Components');
  // The product is OpenPrintHQ (decision 204); the old name is on no screen (V2-COPY-03).
  await expect(page.getByTestId('about-openprinthq')).toContainText('the standalone OpenPrintHQ project');
  await expect(page.getByText(new RegExp('artisan' + '[ _-]?hub', 'i'))).toHaveCount(0);
  await expect(page.getByText(/Legacy farm/)).toHaveCount(0);
});

test('a hub used only at home is told to use a private name its devices can find @V1-UI-01', async ({
  page,
}) => {
  await page.goto('/');
  const name = page.getByRole('textbox', { name: "The hub's name" });
  await expect(page.getByTestId('home-name-hint')).toHaveCount(0);
  await page.getByLabel("Your shop's name").fill('Home workshop');
  await page.getByRole('radio', { name: 'Only at home or in the workshop' }).check();
  await expect(page.getByTestId('home-name-hint')).toContainText('hub.home.arpa');
  await expect(name).toHaveAttribute('placeholder', 'hub.home.arpa');
  await expect(name).toHaveAccessibleDescription(/find this name at this machine/);
  await accessible(page, 'access at home');
  await page.getByRole('radio', { name: 'Away from home too, over the internet' }).check();
  await expect(page.getByTestId('home-name-hint')).toHaveCount(0);
  await expect(name).toHaveAttribute('placeholder', 'hub.example.org');
});

test('components: the easy path is marked, each name is said once, and the defaults are shown @V1-UI-01', async ({
  page,
}) => {
  await toComponents(page);
  // Nothing is chosen for the user, but the easy path is marked on every component.
  await expect(page.locator('fieldset[data-component] input:checked')).toHaveCount(0);
  for (const name of ['database', 'proxy', 'spoolman']) {
    const group = page.locator(`fieldset[data-component="${name}"]`);
    await expect(group.getByRole('radio', { name: /Install it for me/ })).toBeVisible();
    await expect(group.getByText('Recommended')).toBeVisible();
  }
  // The legend is the visible title: it names the group and appears once in the page.
  const spoolman = page.getByRole('group', { name: 'Spoolman, the filament inventory' });
  await expect(spoolman).toHaveAttribute('data-component', 'spoolman');
  await expect(page.getByText('Spoolman, the filament inventory', { exact: true })).toHaveCount(1);
  await expect(spoolman.getByRole('radio', { name: 'Skip it' })).toHaveCount(0);
  // Signing in is always installed (Authelia), so it is not a question (round 29).
  await expect(page.locator('fieldset[data-component="auth"]')).toHaveCount(0);
  await accessible(page, 'components chosen');
});

test('the last screen before installing reviews what will be installed @V1-UI-01', async ({ page }) => {
  await toComponents(page);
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
  await page
    .locator('fieldset[data-component="openprinthq"]')
    .getByRole('radio', { name: 'I already run it' })
    .check();
  await page.getByRole('button', { name: 'Continue' }).click();
  await passAccounts(page);
  await fillLogin(page);
  const review = page.getByRole('region', { name: 'What will be installed' });
  await expect(review.locator('[data-review="farm"]')).toContainText('OpenPrintHQ Farm, for Copy workshop');
  await expect(review.locator('[data-review="access"]')).toHaveText('Only at home or in the workshop');
  await expect(review.locator('[data-review="hub-name"]')).toHaveText('hub.workshop.lan');
  await expect(review.locator('[data-review="auth-url"]')).toHaveText('https://hub.workshop.lan/authelia');
  // Every installation has the model library, at its path of the hub's name (round 34).
  await expect(review.locator('[data-review="models-url"]')).toHaveText(
    'https://hub.workshop.lan/apps/models/',
  );
  await expect(review.locator('[data-review="database"]')).toHaveText('Installed for you');
  await expect(review.locator('[data-review="spoolman"]')).toHaveText('Installed for you');
  await expect(review).toContainText('downloads each part it installs');
  await expect(page.getByRole('button', { name: 'Install' })).toBeEnabled();
  await accessible(page, 'review');
});

test('a hub used only at home shows how to make its names reach this machine @V1-UI-03', async ({
  page,
  context,
  request,
}) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  await scenario(request, 'summary');
  await page.goto('/');
  await expect(heading(page)).toHaveText('Overview');
  await openSection(page, 'Names and certificates');
  const panel = page.getByRole('region', { name: 'Make the names reach this machine' });
  const names = panel.getByRole('list', { name: 'Names this installation serves' }).getByRole('listitem');
  // One name: Authelia and the farm are paths of the hub's (decision 133).
  await expect(names).toHaveCount(1);
  await expect(names.nth(0)).toContainText('hub.workshop.lan');
  // Opened as localhost, the page cannot know the address devices use, so it says to fill it in.
  await expect(panel.getByTestId('address-note')).toContainText('in place of ADDRESS');
  await expect(panel.getByTestId('hosts-lines')).toHaveText('ADDRESS hub.workshop.lan');
  await panel.getByRole('button', { name: 'Copy the lines' }).click();
  await expect(panel.getByText('Copied.')).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('ADDRESS hub.workshop.lan');
  // The certificate instructions are named for people, not by key.
  const trust = page.getByRole('region', { name: 'Trust this installation on your devices' });
  for (const os of ['Windows', 'macOS', 'Linux', 'iPhone and iPad', 'Android']) {
    await expect(trust.getByText(os, { exact: true })).toBeVisible();
  }
  await accessible(page, 'summary at home');
});

test('the install screen moves on to the summary when it reads a finished install before the stage changes @V1-MGR-05 @V1-UI-01', async ({
  page,
  request,
}) => {
  // Found by an intermittent CI failure: the screen stopped following once the journal said done, and
  // stayed on Install when that read came before the stage became the summary.
  await scenario(request, 'apply-gap');
  await page.goto('/');
  await expect(heading(page)).toHaveText('Install');
  await expect(heading(page)).toHaveText('Overview', { timeout: 15000 });
});

test('OpenPrintHQ Farm can be installed too, at /apps/farm, and the review says so @V1-OPHQ-01', async ({
  page,
}) => {
  await toComponents(page);
  for (const name of ['database', 'proxy', 'openprinthq']) {
    await page
      .locator(`fieldset[data-component="${name}"]`)
      .getByRole('radio', { name: /Install it for me/ })
      .check();
  }
  await page
    .locator('fieldset[data-component="spoolman"]')
    .getByRole('radio', { name: /Install it for me/ })
    .check();
  const help = page.getByTestId('ophq-default');
  await expect(help).toContainText('Installed as OpenPrintHQ Farm, part of OpenPrintHQ, at https://');
  await expect(help).toContainText('/apps/farm.');
  await page.getByRole('button', { name: 'Continue' }).click();
  await passAccounts(page);
  const review = page.getByRole('region', { name: 'What will be installed' });
  await expect(review.locator('[data-review="farm"]')).toContainText('Installed for you');
  await expect(review.locator('[data-review="farm-url"]')).toHaveText(/^https:\/\/[^/]+\/apps\/farm$/);
  await expect(review.locator('[data-review="openprinthq"]')).toHaveText('Installed for you');
  // Printers are added from the Printers page after the install, not verified as a step (B41); printers on
  // another network join through OpenPrintHQ Link first (B33).
  await expect(page.getByText('Connect printers on another network')).toBeVisible();
  await expect(page.getByText('Add your printers to OpenPrintHQ Farm')).toHaveCount(0);
});

test('the OrcaSlicer desktop is optional, not marked recommended, and says what happens without it @V2-ORCA-01', async ({
  page,
}) => {
  await toComponents(page);
  const orca = page.locator('fieldset[data-component="orcaslicer"]');
  await expect(orca.getByRole('radio', { name: 'Install it' })).toBeVisible();
  await expect(orca.getByText('Recommended')).toHaveCount(0);
  await orca.getByRole('radio', { name: 'Not now' }).check();
  await expect(orca.getByText('slices on the server', { exact: false })).toBeVisible();
  await accessible(page, 'orcaslicer question');
});
