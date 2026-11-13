import fs from 'node:fs';
import path from 'node:path';
import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { fillLogin, signIn } from './signin-helper.js';

// The shared look (V2-LOOK): every installer screen, the proxy's error and starting pages, and the install
// guide as a web page, at both desktop sizes: no page scroll, nothing cut off, no serious accessibility
// problem. With AHI_SHOTS set, each is saved there as a screenshot.
const FAKE = process.env.AHI_FAKE_MANAGER_URL ?? 'http://localhost:18368';
const SHOTS = process.env.AHI_SHOTS ?? '';
const GOLDEN = path.resolve('..', 'backend', 'tests', 'golden');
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
  // Nothing that should be read is cut off: every heading, button and field is inside the window.
  const outside = await page.evaluate(() =>
    [...document.querySelectorAll('h1, h2, button, a.btn, input, select')]
      .filter(
        (el) => el.getClientRects().length && !el.closest('.scroll, .step, [hidden], details:not([open])'),
      )
      .filter((el) => {
        const r = el.getBoundingClientRect();
        return r.bottom > innerHeight + 1 || r.right > innerWidth + 1 || r.top < -1 || r.left < -1;
      })
      .map((el) => el.textContent?.trim() || el.getAttribute('name') || el.tagName),
  );
  expect(outside, `${where}: cut off`).toEqual([]);
}

async function accessible(page, where) {
  const results = await new AxeBuilder({ page }).analyze();
  const bad = results.violations.filter((v) => ['serious', 'critical'].includes(v.impact ?? ''));
  expect(bad.map((v) => `${where}: ${v.id} ${v.nodes.map((n) => n.target).join(' ')}`)).toEqual([]);
}

async function shot(page, name, size) {
  if (!SHOTS) return;
  fs.mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: path.join(SHOTS, `${name}-${size.width}x${size.height}.png`) });
}

async function check(page, name, size) {
  await page.evaluate(() => document.fonts.ready);
  await fits(page, `${name} at ${size.width}x${size.height}`);
  await accessible(page, name);
  await shot(page, name, size);
}

const heading = (page) => page.getByTestId('stage-heading');

for (const size of SIZES) {
  test.describe(`at ${size.width} x ${size.height}`, () => {
    test.use({ viewport: size });

    test(`every installer screen fits @V2-LOOK-01`, async ({ page, request }) => {
      expect((await request.post(`${FAKE}/__test/scenario/fresh`)).ok()).toBeTruthy();
      await signIn(page);
      await page.goto('/');
      await expect(heading(page)).toHaveText('Check this machine');
      const font = await page.evaluate(() => getComputedStyle(document.body).fontFamily);
      expect(font).toMatch(/^Manrope,/);
      const title = await page.evaluate(() => getComputedStyle(document.querySelector('.title')).fontFamily);
      expect(title).toMatch(/^Sora,/);
      await check(page, 'installer-preflight', size);
      await page.getByRole('button', { name: 'Run the checks' }).click();
      await expect(page.getByRole('list', { name: 'Checks' })).toBeVisible();
      await check(page, 'installer-preflight-checked', size);
      await page.getByRole('button', { name: 'Continue' }).click();

      await expect(heading(page)).toHaveText('Print farm');
      await page.getByRole('radio', { name: 'OpenPrintHQ' }).check();
      await page.getByLabel('Workspace name').fill('Artisan Prints');
      await check(page, 'installer-farm', size);
      await page.getByRole('button', { name: 'Continue' }).click();

      await expect(heading(page)).toHaveText('How the hub is reached');
      await page.getByLabel('Only at home or in the workshop').check();
      await page.getByLabel("The hub's name").fill('hub.workshop.lan');
      await check(page, 'installer-access', size);
      await page.getByRole('button', { name: 'Continue' }).click();

      await expect(heading(page)).toHaveText('Components');
      await page.locator('fieldset[data-component="database"]').getByLabel('Install it for me').check();
      await page.locator('fieldset[data-component="spoolman"]').getByLabel('I already run it').check();
      await page.locator('fieldset[data-component="proxy"]').getByLabel('Install it for me').check();
      await page.locator('fieldset[data-component="openprinthq"]').getByLabel('I already run it').check();
      await check(page, 'installer-components', size);
      await page.getByRole('button', { name: 'Continue' }).click();

      await expect(heading(page)).toHaveText('Create these accounts first');
      await check(page, 'installer-accounts', size);
      await page.getByRole('button', { name: 'I have them, continue' }).click();
      await expect(heading(page)).toHaveText('Guide and verify');
      await fillLogin(page);
      const card = page.locator('[data-step="spoolman.connect"]');
      await card.getByLabel('Spoolman address').fill('http://spoolman.test:7912');
      await card.getByRole('button', { name: 'Verify' }).click();
      await expect(card.getByTestId('step-status')).toHaveText('Passed');
      await check(page, 'installer-steps', size);
      await page.getByRole('button', { name: 'Install' }).click();
      await expect(heading(page)).toHaveText('Summary', { timeout: 30000 });
      await check(page, 'installer-summary', size);
    });

    test(`the proxy's error page fits @V2-LOOK-02`, async ({ page }) => {
      // As Caddy fills it in, for a name used at home.
      const html = fs
        .readFileSync(path.join(GOLDEN, 'pages', 'error.html'), 'utf8')
        .replace(/\{\{if not [^}]*\}\}[\s\S]*?\{\{end\}\}/, '')
        .replace(/\{\{with [^}]*\}\}/, '')
        .replace('{{.}}', 'http://hub.workshop.lan:18367/')
        .replace('{{end}}', '')
        .replace('{{placeholder "http.error.status_code"}}', '502')
        .replace('{{.Host}}', 'hub.workshop.lan')
        .replace(/\{\{now[^}]*\}\}/, '20:58 UTC');
      expect(html).not.toContain('{{');
      await page.setContent(html);
      await expect(page.getByRole('heading', { level: 1 })).toHaveText('The hub is not answering');
      await expect(page.getByRole('link', { name: 'Open the installer' })).toBeVisible();
      await check(page, 'proxy-error', size);
    });

    test(`the starting page fits @V2-LOOK-03`, async ({ page }) => {
      const html = fs
        .readFileSync(path.join(GOLDEN, 'pages', 'starting.html'), 'utf8')
        .replace(/<meta http-equiv="refresh"[^>]*>/, '');
      await page.setContent(html);
      await expect(page.getByRole('heading', { level: 1 })).toHaveText('Starting up');
      await expect(page.getByRole('progressbar')).toBeVisible();
      await check(page, 'proxy-starting', size);
    });

    test(`the desktop gate's pages fit: starting, all in use, refused @V2-ORCA-09`, async ({ page }) => {
      // The manager's "Starting your desktop" page as the gate serves it, its own script answered here.
      const html = fs.readFileSync(path.join(GOLDEN, 'pages', 'desktop-gate.html'), 'utf8');
      let answer = { status: 200, body: { state: 'starting' } };
      await page.route('http://hub.workshop.lan/**', async (route) => {
        const url = route.request().url();
        if (url.includes('/_desktop/')) {
          await route.fulfill({ status: answer.status, json: answer.body });
        } else {
          await route.fulfill({ status: 200, contentType: 'text/html', body: html });
        }
      });
      await page.goto('http://hub.workshop.lan/apps/orcaslicer/');
      await expect(page.getByRole('heading', { level: 1, name: 'Starting your desktop' })).toBeVisible();
      await expect(page.getByRole('progressbar')).toBeVisible();
      await check(page, 'gate-starting', size);
      answer = {
        status: 200,
        body: {
          state: 'busy',
          owner: true,
          running: [
            { person: 'riley', name: 'Riley Chen', idle_minutes: 0 },
            { person: 'owner', name: 'James Norman', idle_minutes: 12 },
          ],
        },
      };
      await page.reload();
      await expect(page.getByRole('heading', { level: 1, name: 'All desktops are in use' })).toBeVisible();
      await expect(page.getByRole('button', { name: 'Stop the desktop of Riley Chen' })).toBeVisible();
      await expect(page.getByText("As the hub's owner, you can stop a desktop")).toBeVisible();
      await check(page, 'gate-busy', size);
      answer = {
        status: 403,
        body: {
          error: {
            code: 'ORCASLICER_DESKTOP_NOT_ALLOWED',
            message:
              "This sign-in may not use OrcaSlicer in the browser, or may not do that to another person's desktop.",
          },
        },
      };
      await page.reload();
      await expect(
        page.getByRole('heading', { level: 1, name: 'Your desktop could not start' }),
      ).toBeVisible();
      await check(page, 'gate-refused', size);
    });

    test(`the install guide page fits, one part at a time @V2-LOOK-04`, async ({ page }) => {
      const file = path.join(GOLDEN, 'manual', 'install-guide.html');
      await page.goto(`file://${file}`);
      const parts = page.locator('.step');
      const count = await parts.count();
      expect(count).toBeGreaterThanOrEqual(7);
      await expect(page.locator('.step:visible')).toHaveCount(1);
      await expect(page.locator('.nav[aria-current="true"]')).toHaveText(/^1\. /);
      await check(page, 'guide-first', size);
      // The Caddy part, as on the design.
      await page.getByRole('link', { name: /Caddy's configuration/ }).click();
      await expect(page.locator('.step:visible h2')).toHaveText("Caddy's configuration");
      await expect(page.locator('.nav[aria-current="true"]')).toContainText("Caddy's configuration");
      await check(page, 'guide-caddy', size);
      await page
        .locator('.step:visible')
        .getByRole('link', { name: /^Next: / })
        .click();
      await expect(page.locator('.step:visible h2')).toHaveText('Checks');
    });
  });
}
