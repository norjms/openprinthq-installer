import fs from 'node:fs';
import path from 'node:path';
import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { FAKE, signIn } from './signin-helper.js';

// OrcaSlicer in the browser, a desktop for each person (V2-ORCA-09), against the real install API over fakes
// (backend/tests/support/uiserver.py): the interview's choice under "Install it", and the summary's switch,
// at both desktop sizes with no page scroll and nothing cut off. With AHI_SHOTS set, each is saved there.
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

    test(`the interview offers a desktop for each person, chosen by default @V2-ORCA-09`, async ({
      page,
      request,
    }) => {
      expect((await request.post(`${FAKE}/__test/scenario/fresh`)).ok()).toBeTruthy();
      await signIn(page);
      await page.goto('/');
      await page.getByRole('button', { name: 'Run the checks' }).click();
      await page.getByRole('button', { name: 'Continue' }).click();
      await page.getByRole('radio', { name: 'ArtisanHub Farm' }).check();
      await page.getByRole('button', { name: 'Continue' }).click();
      await page.getByLabel("Your shop's name").fill('Artisan Prints');
      await page.getByLabel('Only at home or in the workshop').check();
      await page.getByLabel("The hub's name").fill('hub.workshop.lan');
      await page.getByRole('button', { name: 'Continue' }).click();
      const orca = page.locator('fieldset[data-component="orcaslicer"]');
      await orca.getByRole('radio', { name: 'Install it' }).check();
      const choice = page.getByTestId('orca-desktops-choice');
      await expect(choice.getByRole('radio', { name: /A desktop for each person/ })).toBeChecked();
      await expect(choice.getByRole('radio', { name: /One desktop everyone shares/ })).not.toBeChecked();
      await orca.scrollIntoViewIfNeeded();
      await page.evaluate(() => document.fonts.ready);
      await fits(page, `components at ${size.width}`);
      await shot(page, 'installer-components-orca-desktops', size);
    });

    test(`the summary gives each person a desktop, applying again @V2-ORCA-09`, async ({ page, request }) => {
      expect((await request.post(`${FAKE}/__test/scenario/orca-desktops`)).ok()).toBeTruthy();
      await signIn(page);
      await page.goto('/');
      const panel = page.getByTestId('orca-desktops');
      await expect(panel.getByTestId('orca-desktops-now')).toContainText('Everyone shares one desktop');
      await panel.scrollIntoViewIfNeeded();
      await page.evaluate(() => document.fonts.ready);
      await fits(page, `summary at ${size.width}`);
      await shot(page, 'installer-summary-orca-shared', size);
      await panel.getByRole('button', { name: 'Give each person a desktop' }).click();
      await expect(panel.getByTestId('orca-desktops-now')).toContainText(
        'Each person has a desktop of their own',
        {
          timeout: 30000,
        },
      );
      await expect(panel.getByRole('button', { name: 'Share one desktop' })).toBeVisible();
      await panel.scrollIntoViewIfNeeded();
      await fits(page, `summary, one each, at ${size.width}`);
      await shot(page, 'installer-summary-orca-per-person', size);
    });
  });
}
