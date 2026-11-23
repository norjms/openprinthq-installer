import fs from 'node:fs';
import path from 'node:path';
import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { FAKE, signIn, openSection } from './signin-helper.js';

// A newer OrcaSlicer on the summary (V2-ORCA-17), against the real install API over fakes
// (backend/tests/support/uiserver.py): checked, offered, installed when the owner chooses, at both desktop
// sizes. With AHI_SHOTS set, each state is saved there.
const SHOTS = process.env.AHI_SHOTS ?? '';
const SIZES = [
  { width: 1920, height: 1080 },
  { width: 1280, height: 860 },
];

async function shot(page, name, size) {
  if (!SHOTS) return;
  fs.mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: path.join(SHOTS, `${name}-${size.width}x${size.height}.png`) });
}

async function accessible(page, where) {
  const results = await new AxeBuilder({ page }).include('[data-testid="orcaslicer-update"]').analyze();
  const bad = results.violations.filter((v) => ['serious', 'critical'].includes(v.impact ?? ''));
  expect(bad.map((v) => `${where}: ${v.id}`)).toEqual([]);
}

for (const size of SIZES) {
  test.describe(`at ${size.width} x ${size.height}`, () => {
    test.use({ viewport: size });

    test(`a newer OrcaSlicer is offered and installed when the owner chooses @V2-ORCA-17`, async ({
      page,
      request,
    }) => {
      expect((await request.post(`${FAKE}/__test/scenario/orca-update`)).ok()).toBeTruthy();
      await signIn(page);
      await page.goto('/');
      await openSection(page, 'Apps and crafts');
      const panel = page.getByTestId('orcaslicer-update');
      await expect(panel.getByTestId('orcaslicer-update-running')).toContainText(
        'Not checked for a newer release yet.',
      );
      await panel.getByRole('button', { name: 'Check now' }).click();
      await expect(panel.getByRole('heading', { name: 'OrcaSlicer 2.6.0 is ready' })).toBeVisible();
      await expect(panel.getByTestId('orcaslicer-update-offer')).toContainText(
        'Installing 2.6.0-ls60 replaces both.',
      );
      await panel.scrollIntoViewIfNeeded();
      await page.evaluate(() => document.fonts.ready);
      await accessible(page, `offer at ${size.width}`);
      await shot(page, 'installer-orcaslicer-update-offer', size);
      await panel.getByRole('button', { name: 'Install OrcaSlicer 2.6.0' }).click();
      await expect(panel.getByTestId('orcaslicer-update-running')).toContainText(
        'OrcaSlicer 2.6.0 (2.6.0-ls60)',
        {
          timeout: 30000,
        },
      );
      await expect(panel.getByRole('button', { name: /Install OrcaSlicer/ })).toHaveCount(0);
      await panel.scrollIntoViewIfNeeded();
      await shot(page, 'installer-orcaslicer-update-installed', size);
    });
  });
}
