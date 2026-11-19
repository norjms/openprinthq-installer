import { expect, test } from '@playwright/test';

test('the placeholder page shows the manager health @V0-SCAF-02 @V0-TRACE-02', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('OpenPrintHQ installer');
  await expect(page.getByTestId('health-status')).toContainText('Manager ok');
  await expect(page.getByTestId('health-status')).toContainText('source build');
});
