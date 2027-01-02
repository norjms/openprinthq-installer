import fs from 'node:fs';
import path from 'node:path';
import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { FAKE, signIn, openSection } from './signin-helper.js';

// Crafts (V2-CRAFT-01, V2-CRAFT-04), against the real install API over fakes (backend/tests/support/uiserver.py):
// "What does your shop make?" with the components, and the summary's crafts, at both desktop sizes with no page
// scroll and nothing cut off. With AHI_SHOTS set, each is saved there.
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

    test(`the components screen asks what the shop makes, 3D printing always @V2-CRAFT-01`, async ({
      page,
      request,
    }) => {
      expect((await request.post(`${FAKE}/__test/scenario/fresh`)).ok()).toBeTruthy();
      await signIn(page);
      await page.goto('/');
      await page.getByLabel("Your shop's name").fill('Artisan Prints');
      await page.getByLabel('Only at home or in the workshop').check();
      await page.getByLabel("The hub's name").fill('hub.workshop.lan');
      await page.getByRole('button', { name: 'Continue' }).click();
      await page.getByRole('button', { name: 'Run the checks' }).click();
      await page.getByRole('button', { name: 'Continue' }).click();
      const crafts = page.getByTestId('crafts');
      await expect(crafts).toBeVisible();
      await expect(crafts.getByText('What does your shop make?')).toBeVisible();
      const always = crafts.getByRole('checkbox', { name: /3D Printing/ });
      await expect(always).toBeChecked();
      await expect(always).toBeDisabled();
      for (const name of [/Laser Crafting/, /Graphic Art/]) {
        await expect(crafts.getByRole('checkbox', { name })).not.toBeChecked();
      }
      // no tools, so it is not offered (OPHQ-379)
      await expect(crafts.getByText('Sublimation')).toHaveCount(0);
      await crafts.getByRole('checkbox', { name: /Laser Crafting/ }).check();
      await expect(crafts.getByRole('checkbox', { name: /Laser Crafting/ })).toBeChecked();
      await crafts.scrollIntoViewIfNeeded();
      await page.evaluate(() => document.fonts.ready);
      await fits(page, `components at ${size.width}`);
      await shot(page, 'installer-components-crafts', size);
    });

    test(`the summary adds Laser Crafting, applying again @V2-CRAFT-04`, async ({ page, request }) => {
      expect((await request.post(`${FAKE}/__test/scenario/summary`)).ok()).toBeTruthy();
      await signIn(page);
      await page.goto('/');
      await openSection(page, 'Apps and crafts');
      const panel = page.getByTestId('crafts-summary');
      await expect(panel.getByRole('checkbox', { name: /Laser Crafting/ })).not.toBeChecked();
      await expect(panel.getByRole('button', { name: 'Apply these crafts' })).toBeDisabled();
      await panel.scrollIntoViewIfNeeded();
      await page.evaluate(() => document.fonts.ready);
      await fits(page, `summary at ${size.width}`);
      await shot(page, 'installer-summary-crafts', size);
      await panel.getByRole('checkbox', { name: /Laser Crafting/ }).check();
      await panel.getByRole('button', { name: 'Apply these crafts' }).click();
      await expect(panel.getByRole('checkbox', { name: /Laser Crafting/ })).toBeChecked({ timeout: 30000 });
      await expect(panel.getByRole('button', { name: 'Apply these crafts' })).toBeDisabled({
        timeout: 30000,
      });
    });
  });
}
