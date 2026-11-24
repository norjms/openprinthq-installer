import fs from 'node:fs';
import path from 'node:path';
import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { FAKE, signIn, openSection } from './signin-helper.js';

// Desktop apps (V2-APPS-04), against the real install API over fakes (backend/tests/support/uiserver.py): the
// summary's apps in the browser, added and applied, at both desktop sizes with no page scroll and nothing cut
// off. With AHI_SHOTS set, each is saved there.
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

    test(`the summary adds Bambu Studio, applying again @V2-APPS-04`, async ({ page, request }) => {
      expect((await request.post(`${FAKE}/__test/scenario/summary`)).ok()).toBeTruthy();
      await signIn(page);
      await page.goto('/');
      await openSection(page, 'Apps and crafts');
      const panel = page.getByTestId('apps-summary');
      const bambu = panel.getByTestId('app-bambustudio');
      await expect(bambu.getByRole('checkbox', { name: /Bambu Studio/ })).not.toBeChecked();
      await expect(panel.getByTestId('app-orcaslicer')).toBeVisible();
      await expect(panel.getByRole('button', { name: 'Apply these apps' })).toBeDisabled();
      await panel.scrollIntoViewIfNeeded();
      await page.evaluate(() => document.fonts.ready);
      await fits(page, `summary at ${size.width}`);
      await shot(page, 'installer-summary-apps', size);
      await bambu.getByRole('checkbox', { name: /Bambu Studio/ }).check();
      await expect(bambu.getByText('Who uses each desktop')).toBeVisible();
      await panel.getByRole('button', { name: 'Apply these apps' }).click();
      await expect(bambu.getByRole('link', { name: /apps\/bambustudio/ })).toBeVisible({ timeout: 30000 });
      await expect(panel.getByRole('button', { name: 'Apply these apps' })).toBeDisabled({ timeout: 30000 });
    });

    test(`the owner lets the shared desktops share web sign-ins @V2-APPS-08`, async ({ page, request }) => {
      expect((await request.post(`${FAKE}/__test/scenario/summary`)).ok()).toBeTruthy();
      await signIn(page);
      await page.goto('/');
      await openSection(page, 'Apps and crafts');
      const box = page.getByTestId('signins');
      const share = box.getByRole('checkbox', { name: 'Shared desktops share web sign-ins' });
      await expect(share).not.toBeChecked();
      await expect(
        box.getByText('Everyone given any shared desktop can then use those sign-ins.'),
      ).toBeVisible();
      await expect(box.getByRole('button', { name: 'Apply' })).toBeDisabled();
      await share.check();
      await box.getByRole('button', { name: 'Apply' }).click();
      // Applied again: once the summary is back, it says so.
      await expect(async () => {
        await page.goto('/');
        await openSection(page, 'Apps and crafts');
        const again = page.getByTestId('signins');
        await expect(again.getByRole('checkbox', { name: 'Shared desktops share web sign-ins' })).toBeChecked(
          {
            timeout: 2000,
          },
        );
        await expect(again.getByRole('button', { name: 'Apply' })).toBeDisabled({ timeout: 2000 });
      }).toPass({ timeout: 60000 });
      await page.getByTestId('signins').scrollIntoViewIfNeeded();
      await fits(page, `sign-ins at ${size.width}`);
      await shot(page, 'installer-summary-signins', size);
    });

    test(`the owner chooses when idle desktops are parked @V2-APPS-07`, async ({ page, request }) => {
      expect((await request.post(`${FAKE}/__test/scenario/summary`)).ok()).toBeTruthy();
      await signIn(page);
      await page.goto('/');
      await openSection(page, 'Apps and crafts');
      const park = page.getByTestId('parking');
      const select = park.getByLabel('Park desktops nobody has open');
      await expect(select).toHaveValue('5');
      await expect(park.getByRole('button', { name: 'Save' })).toBeDisabled();
      await select.selectOption({ label: 'After 15 minutes' });
      await park.getByRole('button', { name: 'Save' }).click();
      await expect(park.getByRole('button', { name: 'Save' })).toBeDisabled();
      await page.reload();
      await openSection(page, 'Apps and crafts');
      await expect(page.getByTestId('parking').getByLabel('Park desktops nobody has open')).toHaveValue('15');
      await page.getByTestId('parking').scrollIntoViewIfNeeded();
      await fits(page, `parking at ${size.width}`);
      await shot(page, 'installer-summary-parking', size);
      // Back as the scenario had it, for the next test.
      await page
        .getByTestId('parking')
        .getByLabel('Park desktops nobody has open')
        .selectOption({ label: 'After 5 minutes' });
      await page.getByTestId('parking').getByRole('button', { name: 'Save' }).click();
    });
  });
}
