import fs from 'node:fs';
import path from 'node:path';
import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { FAKE, signIn, openSection } from './signin-helper.js';

// The installation's settings (V2-SET-01), against the real install API over fakes (backend/tests/support/uiserver.py):
// once installed, the page is settings, one section at a time, at both desktop sizes with no page scroll and
// nothing cut off. With AHI_SHOTS set, each is saved there.
const SHOTS = process.env.AHI_SHOTS ?? '';
const SIZES = [
  { width: 1920, height: 1080 },
  { width: 1280, height: 860 },
];

async function fits(page, where) {
  const box = await page.evaluate(() => {
    const root = document.scrollingElement ?? document.documentElement;
    return { sh: root.scrollHeight, sw: root.scrollWidth, h: innerHeight, w: innerWidth };
  });
  expect(box.sh, `${where}: page scrolls`).toBeLessThanOrEqual(box.h + 1);
  expect(box.sw, `${where}: page scrolls sideways`).toBeLessThanOrEqual(box.w + 1);
  const results = await new AxeBuilder({ page }).analyze();
  const bad = results.violations.filter((v) => ['serious', 'critical'].includes(v.impact ?? ''));
  expect(bad.map((v) => `${where}: ${v.id}`)).toEqual([]);
}

async function shot(page, name, size) {
  if (!SHOTS) return;
  fs.mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: path.join(SHOTS, `${name}-${size.width}x${size.height}.png`) });
}

for (const size of SIZES) {
  test.describe(`at ${size.width} x ${size.height}`, () => {
    test.use({ viewport: size });

    test(`once installed the page is the installation's settings, a section at a time @V2-SET-01`, async ({
      page,
      request,
    }) => {
      expect((await request.post(`${FAKE}/__test/scenario/summary`)).ok()).toBeTruthy();
      await signIn(page);
      await page.goto('/');
      await expect(page.getByTestId('stage-eyebrow')).toHaveText('Settings');
      await expect(page.getByTestId('stage-heading')).toHaveText('Overview');
      await expect(page.getByText("Your hub's installation settings")).toBeVisible();
      await expect(page.getByText(/Step \d+ of/)).toHaveCount(0);
      const nav = page.getByTestId('settings-nav');
      for (const name of ['Overview', 'Apps and crafts', 'Backups']) {
        await expect(nav.getByRole('button', { name, exact: true })).toBeVisible();
      }
      await expect(nav.getByRole('button', { name: 'Overview' })).toHaveAttribute('aria-current', 'page');
      await expect(page.getByTestId('installed')).toBeVisible();
      await expect(page.getByTestId('backups')).toHaveCount(0);
      await page.evaluate(() => document.fonts.ready);
      await fits(page, `settings overview at ${size.width}`);
      await shot(page, 'installer-settings-overview', size);
      await openSection(page, 'Backups');
      await expect(page.getByTestId('backups')).toBeVisible();
      await expect(page.getByRole('link', { name: 'restore from a backup' })).toBeVisible();
      await expect(page).toHaveURL(/#backups$/);
      await fits(page, `settings backups at ${size.width}`);
      await shot(page, 'installer-settings-backups', size);
      // Opened by its name in the address.
      await page.goto('/#apps');
      await expect(page.getByTestId('stage-heading')).toHaveText('Apps and crafts');
      await expect(page.getByTestId('apps-summary')).toBeVisible();
    });

    test(`the owner gives the hub another name @V2-NAME-01`, async ({ page, request }) => {
      expect((await request.post(`${FAKE}/__test/scenario/summary`)).ok()).toBeTruthy();
      await signIn(page);
      await page.goto('/');
      await openSection(page, 'Names and certificates');
      const panel = page.getByTestId('hub-name');
      await expect(panel.getByRole('button', { name: 'Change the name' })).toBeDisabled();
      await panel.getByLabel('New name').fill('https://not-there.invalid/');
      await panel.getByRole('button', { name: 'Change the name' }).click();
      await expect(panel.getByText("can't find the new name")).toBeVisible({ timeout: 15000 });
      await fits(page, `hub name at ${size.width}`);
      await shot(page, 'installer-summary-hub-name', size);
      await panel.getByRole('button', { name: 'Change it anyway' }).click();
      await expect(panel.getByRole('link', { name: 'https://not-there.invalid' })).toBeVisible();
      await expect(async () => {
        await page.goto('/');
        await openSection(page, 'Names and certificates');
        await expect(page.getByTestId('hub-name').locator('b').first()).toHaveText('not-there.invalid', {
          timeout: 2000,
        });
      }).toPass({ timeout: 60000 });
    });
  });
}
