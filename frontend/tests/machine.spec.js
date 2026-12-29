import fs from 'node:fs';
import path from 'node:path';
import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { FAKE, signIn, openSection } from './signin-helper.js';

// This machine (V2-MACH-01 to V2-MACH-03), against the real install API over a pretend machine
// (backend/tests/support/machine.py): what waits, installing it, and the restart it then wants. With AHI_SHOTS set,
// each state is saved there.
const SHOTS = process.env.AHI_SHOTS ?? '';

async function shot(page, name) {
  if (!SHOTS) return;
  fs.mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: path.join(SHOTS, `${name}.png`) });
}

test.use({ viewport: { width: 1280, height: 860 } });

test('the machine is updated and restarted after a yes each @V2-MACH-01 @V2-MACH-02 @V2-MACH-03', async ({
  page,
  request,
}) => {
  test.setTimeout(90000);
  expect((await request.post(`${FAKE}/__test/scenario/machine`)).ok()).toBeTruthy();
  await signIn(page);
  await page.goto('/');
  await openSection(page, 'This machine');
  const panel = page.getByTestId('machine');
  await expect(panel.getByTestId('machine-system')).toContainText('Ubuntu 24.04.5 LTS');
  await expect(panel.getByTestId('machine-updates')).toContainText(
    '3 updates waiting, 2 of them for security.',
  );
  await panel.getByText('What would be installed').click();
  await expect(panel).toContainText('libc6 2.39-0ubuntu8.6 to 2.39-0ubuntu8.7, security');
  await page.evaluate(() => document.fonts.ready);
  const results = await new AxeBuilder({ page }).include('[data-testid="machine"]').analyze();
  expect(results.violations.filter((v) => ['serious', 'critical'].includes(v.impact ?? ''))).toEqual([]);
  await shot(page, 'machine-updates');

  // Nothing happens without a yes.
  await panel.getByRole('button', { name: 'Install updates' }).click();
  await panel.getByRole('button', { name: 'Cancel' }).click();
  await expect(panel.getByTestId('machine-state')).toHaveCount(0);

  await panel.getByRole('button', { name: 'Install updates' }).click();
  await expect(panel.getByTestId('machine-confirm')).toContainText('Install 3 updates now?');
  await panel.getByRole('button', { name: 'Yes, install them' }).click();
  await expect(panel.getByTestId('machine-state')).toContainText('Updates are being installed.');
  await expect(panel.getByTestId('machine-state')).toContainText('need a restart', { timeout: 30000 });
  await expect(panel.getByTestId('machine-updates')).toContainText('No updates are waiting.');
  await panel.getByRole('button', { name: 'Restart the machine' }).click();
  await shot(page, 'machine-restart');
  await panel.getByRole('button', { name: 'Yes, restart it' }).click();
  await expect(panel.getByTestId('machine-state')).toContainText('The machine is restarting.');
});
