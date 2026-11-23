import fs from 'node:fs';
import path from 'node:path';
import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { FAKE, signIn, openSection } from './signin-helper.js';

// Shared folders of OrcaSlicer in the browser on the summary (V2-ORCA-12), against the real install API over
// fakes (backend/tests/support/uiserver.py): the hub keeps the folders; here the owner removes the files of one
// the hub marked for removal, only after typing its name. At both desktop sizes with no page scroll and nothing
// cut off. With AHI_SHOTS set, each is saved there.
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

    test(`the owner removes a marked shared folder's files after typing its name @V2-ORCA-12`, async ({
      page,
      request,
    }) => {
      expect((await request.post(`${FAKE}/__test/scenario/orca-shares`)).ok()).toBeTruthy();
      await signIn(page);
      await page.goto('/');
      await openSection(page, 'Apps and crafts');
      const panel = page.getByTestId('orca-shares');
      await expect(panel.getByTestId('orca-shares-now')).toHaveText('1 shared folder in use.');
      const forms = panel.getByTestId('orca-share-remove');
      await expect(forms).toHaveCount(2);
      const jigs = forms.filter({ hasText: 'Old jigs' });
      await expect(jigs).toContainText('removed on the hub. Its files are still here.');
      await expect(forms.filter({ hasText: 'Spare' })).toContainText('its files are already gone');
      const button = jigs.getByRole('button', { name: 'Remove files' });
      await expect(button).toBeDisabled();
      await jigs.getByLabel('Type Old jigs to remove its files for good').fill('old jigs');
      await expect(button).toBeDisabled();
      await jigs.getByLabel('Type Old jigs to remove its files for good').fill('Old jigs');
      await expect(button).toBeEnabled();
      await panel.scrollIntoViewIfNeeded();
      await page.evaluate(() => document.fonts.ready);
      await fits(page, `summary, shared folders, at ${size.width}`);
      await shot(page, 'installer-summary-orca-shares', size);
      await button.click();
      await expect(forms).toHaveCount(1);
      await expect(panel.getByRole('alert')).toHaveCount(0);
    });
  });
}
