import fs from 'node:fs';
import path from 'node:path';
import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { FAKE, signIn, openSection } from './signin-helper.js';

// A standby server (V2-STBY-01 to V2-STBY-07), against the real install API over two pretend machines that share a
// backup folder (backend/tests/support/uiserver.py). With AHI_SHOTS set, each state is saved there.
const SHOTS = process.env.AHI_SHOTS ?? '';
const FOLDER = '/srv/artisanhub-backups';
const PASSPHRASE = 'correct horse battery staple';

async function shot(page, name) {
  if (!SHOTS) return;
  fs.mkdirSync(SHOTS, { recursive: true });
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: path.join(SHOTS, `${name}.png`) });
}
async function accessible(page) {
  const results = await new AxeBuilder({ page }).analyze();
  expect(results.violations.filter((v) => ['serious', 'critical'].includes(v.impact ?? ''))).toEqual([]);
}
const scenario = async (request, name) =>
  expect((await request.post(`${FAKE}/__test/scenario/${name}`)).ok()).toBeTruthy();

test.use({ viewport: { width: 1280, height: 860 } });

test('the main server keeps a standby ready only when told to @V2-STBY-01 @V2-STBY-03', async ({
  page,
  request,
}) => {
  await scenario(request, 'standby-main');
  await signIn(page);
  await page.goto('/');
  await openSection(page, 'Backups');
  const panel = page.getByTestId('standby-main');
  await expect(panel).toContainText('You don’t need one');
  await panel.getByRole('button', { name: 'Keep a standby server ready' }).click();
  await expect(panel.getByTestId('standby-seen')).toContainText('No standby server yet');
  await accessible(page);
  await shot(page, 'standby-main');
  await panel.getByRole('button', { name: 'Stop keeping one ready' }).click();
  await expect(panel).toContainText('You don’t need one');
});

test('a second machine becomes the standby and takes over once the main server is off @V2-STBY-03 @V2-STBY-05', async ({
  page,
  request,
}) => {
  test.setTimeout(90000);
  await scenario(request, 'standby');
  await signIn(page);
  await page.goto('/');
  await page.getByRole('link', { name: 'Make this a standby server instead' }).click();
  await expect(page.getByTestId('standby-heading')).toHaveText('Make this a standby server');
  await page.getByLabel("Where the main server's backups go").fill(FOLDER);
  await page.getByLabel('Backup passphrase').fill('the wrong passphrase');
  await accessible(page);
  await shot(page, 'standby-setup');
  await page.getByRole('button', { name: 'Make this the standby server' }).click();
  await expect(page.getByRole('alert')).toHaveAttribute('data-code', 'BACKUP_BAD_PASSPHRASE');
  await page.getByLabel('Backup passphrase').fill(PASSPHRASE);
  await page.getByRole('button', { name: 'Make this the standby server' }).click();
  await expect(page.getByTestId('standby-heading')).toHaveText('This is the standby server');
  await expect(page.getByTestId('standby-ready')).toHaveText('Ready to take over', { timeout: 20000 });
  await expect(page.getByTestId('main-answers')).toContainText('The main server answers');
  await accessible(page);
  await shot(page, 'standby-ready');

  // The installer's first page leads here now, and nothing happens while the main server answers.
  await page.goto('/');
  await expect(page.getByTestId('standby-heading')).toHaveText('This is the standby server');
  const take = page.getByRole('button', { name: 'Take over' });
  await expect(take).toBeDisabled();
  await page.getByLabel('The main server is switched off').check();
  await take.click();
  await expect(page.getByRole('alert')).toHaveAttribute('data-code', 'STANDBY_MAIN_ANSWERS');

  expect((await request.post(`${FAKE}/__test/standby/main-off`)).ok()).toBeTruthy();
  await page.getByRole('button', { name: 'Check now' }).click();
  await expect(page.getByTestId('main-answers')).toContainText("doesn't answer", { timeout: 20000 });
  await shot(page, 'standby-main-gone');
  await take.click();
  await expect(page.getByTestId('stage-heading')).toHaveText('Overview', { timeout: 30000 });
  await expect(page.getByTestId('installed')).toContainText('https://hub.workshop.lan');
});

test('a server whose hub was taken over says so and offers both ways on @V2-STBY-07', async ({
  page,
  request,
}) => {
  await scenario(request, 'standby-stopped');
  await signIn(page);
  await page.goto('/');
  await expect(page.getByTestId('standby-heading')).toHaveText('The hub runs on another server');
  await accessible(page);
  await page.getByLabel('Run the hub here').check();
  await expect(page.getByRole('button', { name: 'Run the hub here' })).toBeDisabled();
  await shot(page, 'standby-stopped');
  await page.getByLabel('Make this the standby server').check();
  await expect(page.getByTestId('standby-setup')).toContainText('This cannot be undone');
  await accessible(page);
  await page.getByLabel('Run the hub here').check();
  await page.getByLabel('The other server is switched off').check();
  await page.getByRole('button', { name: 'Run the hub here' }).click();
  await expect(page.getByTestId('stage-heading')).toHaveText('Overview', { timeout: 20000 });
});
