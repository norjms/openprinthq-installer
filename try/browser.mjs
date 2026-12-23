// One sign-in in a real browser, against the test copy (keep.py). IDLE seconds as it was put up with.
import { chromium } from 'playwright';
import { mkdirSync } from 'node:fs';
const HUB = process.env.HUB, IDLE = Number(process.env.IDLE || 75), USER = process.env.LOGIN, PW = 'Owner-chooses-this-9!';
const OUT = '/out'; mkdirSync(OUT, { recursive: true });
let bad = 0; const t0 = Date.now();
const ok = (c, what) => { if (!c) bad++; console.log(`${((Date.now() - t0) / 1000).toFixed(0).padStart(4)}s ${c ? 'ok  ' : 'FAIL'} ${what}`); };
const b = await chromium.launch();
const ctx = await b.newContext({ ignoreHTTPSErrors: true, viewport: { width: 1440, height: 900 } });
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const portal = (p) => p.waitForURL(/\/authelia/, { timeout: 30000 });
async function signIn(p, back, user = USER, pw = PW) {
  await portal(p);
  await p.locator('#password-textfield').waitFor();
  const u = p.locator('#username-textfield');
  if (await u.isEditable()) await u.fill(user);
  await p.locator('#password-textfield').fill(pw);
  const answered = p.waitForResponse((r) => /firstfactor/.test(r.url()), { timeout: 8000 }).then((r) => r.status(), () => 'none');
  await p.locator('#sign-in-button').click();
  const a = await answered;
  if (a !== 200) { console.log('first factor:', a); await p.screenshot({ path: OUT + '/stuck.png' }); await p.locator('#sign-in-button').click().catch(() => {}); }
  if (back) await p.waitForURL(back, { timeout: 30000 });
}
const which = new Set((process.env.PARTS || 'idle,out,again').split(','));

const hub = await ctx.newPage();
const seen = [];
hub.on('response', (r) => { if (r.request().resourceType() === 'document') seen.push(`${r.status()} ${new URL(r.url()).pathname}`); });
await hub.goto(HUB + '/devices?x=1#phone', { waitUntil: 'commit' });
await portal(hub);
ok(!seen.some((s) => s === '200 /devices'), 'a stranger never gets the hub\'s page: ' + seen.join(', '));
await signIn(hub, /\/devices\?x=1/);
await hub.getByRole('heading', { name: 'Phone app' }).waitFor();
ok(new URL(hub.url()).pathname === '/devices', 'back on the page asked for: ' + hub.url().replace(HUB, ''));

const tabs = { hub };
const socketsOpen = {};
async function open(name, path) {
  const p = await ctx.newPage(); tabs[name] = p; socketsOpen[name] = 0;
  p.on('websocket', (w) => { socketsOpen[name]++; w.on('close', () => socketsOpen[name]--); });
  await p.goto(HUB + path); await p.waitForTimeout(1500);
  ok(!/authelia/.test(p.url()), `${name} opens without another sign-in: ${p.url().replace(HUB, '')}`);
  return p;
}
await open('farm', '/apps/farm/app');
await open('models', '/apps/models/');
await open('laser', '/apps/laser/');
await open('desktop', '/open/orcaslicer');
const raw = await open('raw', '/apps/orcaslicer/');
ok(/\/open\/orcaslicer\?window=1$/.test(raw.url()), 'the desktop\'s own address opens the hub\'s page for it: ' + raw.url().replace(HUB, ''));
await wait(4000);
console.log('websockets', JSON.stringify(socketsOpen));
ok(socketsOpen.desktop > 0 || socketsOpen.raw > 0, 'a desktop is connected');
for (const [n, p] of Object.entries(tabs)) await p.screenshot({ path: `${OUT}/in-${n}.png` });
await tabs.farm.evaluate(() => { localStorage.setItem('ophq_cam_7', 'picture'); localStorage.setItem('ahub_cam_x', 'picture'); localStorage.setItem('hub.reduce', 'auto'); });

async function allOut(what, ms) {
  const end = Date.now() + ms;
  const left = () => Object.entries(tabs).filter(([, p]) => !p.isClosed() && !/\/authelia/.test(p.url())).map(([n]) => n);
  while (left().length && Date.now() < end) await wait(300);
  ok(!left().length, `${what}: every tab is at the sign-in page (still in: ${left().join(', ') || 'none'})`);
  ok(Object.values(socketsOpen).every((n) => n <= 0), 'no websocket left open ' + JSON.stringify(socketsOpen));
  const kept = await hub.evaluate(() => Object.keys(localStorage));
  ok(!kept.some((k) => /_cam_/.test(k)) && kept.includes('hub.reduce'), 'what pages kept is gone, looks stay: ' + kept.join(','));
}

if (which.has('idle')) {
  // Someone at the desktop keeps the whole thing open; the mouse moves inside its frame.
  const until = Date.now() + (IDLE + 20) * 1000;
  while (Date.now() < until) { await tabs.desktop.mouse.move(500 + Math.random() * 300, 500 + Math.random() * 200); await wait(4000); }
  ok(Object.values(tabs).every((p) => !/authelia/.test(p.url())), `someone working in a desktop for ${IDLE + 20}s keeps every tab open`);
  const began = Date.now();
  let blank = null;
  await wait((IDLE - 25) * 1000);
  await hub.screenshot({ path: `${OUT}/warning.png` });
  await allOut('nobody there', 60000);
  ok(Date.now() - began < (IDLE + 20) * 1000, `it took ${((Date.now() - began) / 1000).toFixed(0)}s of ${IDLE}s`);
  await hub.goBack({ waitUntil: 'commit' }).catch(() => {}); await wait(2500);
  ok(/authelia/.test(hub.url()), 'Back shows the sign-in page: ' + hub.url().replace(HUB, '').slice(0, 60));
  if (/authelia/.test(tabs.farm.url())) await signIn(tabs.farm, /\/apps\/farm\/app/);
  ok(/\/apps\/farm\/app/.test(tabs.farm.url()), 'the farm tab signs in and comes back to its page');
  await wait(3000);
  for (const n of ['hub', 'models', 'laser', 'desktop', 'raw']) { const p = tabs[n]; if (/authelia/.test(p.url())) await p.reload().catch(() => {}); }
  await wait(4000);
  for (const [n, p] of Object.entries(tabs)) ok(!/authelia/.test(p.url()), `${n} is back without typing again: ${p.url().replace(HUB, '').slice(0, 80)}`);
}

if (which.has('out')) {
  const [popup] = await Promise.all([tabs.desktop.waitForEvent('popup'), tabs.desktop.getByTestId('pop-out').click()]);
  tabs.popup = popup; await popup.waitForTimeout(2000);
  ok(/window=1/.test(popup.url()), 'popped out: ' + popup.url().replace(HUB, ''));
  await tabs.farm.evaluate(() => { localStorage.setItem('ophq_cam_7', 'picture'); });
  await hub.bringToFront();
  await hub.getByLabel('Account').click();
  await hub.getByRole('link', { name: 'Sign out' }).click();
  await allOut('signed out in one tab', 15000);
  await hub.goBack({ waitUntil: 'commit' }).catch(() => {}); await wait(2000);
  ok(/authelia/.test(hub.url()), 'Back after signing out: ' + hub.url().replace(HUB, '').slice(0, 60));
}

if (which.has('again')) {
  for (const [n, p] of Object.entries(tabs)) if (n !== 'hub' && !p.isClosed()) await p.close();
  await hub.goto(HUB + '/devices'); if (/authelia/.test(hub.url())) await signIn(hub, /\/devices/);
  await hub.getByRole('button', { name: 'Show QR code' }).waitFor();
  await wait(Number(process.env.FRESH || 12) * 1000 + 1500);
  await hub.mouse.move(400, 400);
  await hub.getByRole('button', { name: 'View only' }).click();
  await hub.getByRole('button', { name: '30 days' }).click();
  await hub.getByRole('button', { name: 'Show QR code' }).click();
  await hub.getByRole('dialog').waitFor();
  await wait(500);
  await hub.screenshot({ path: `${OUT}/sign-in-again.png` });
  ok((await hub.getByRole('dialog').innerText()).startsWith('Sign in again to add a phone'), 'asked before adding a phone');
  ok(!(await hub.locator('.pair-qr').count()), 'no code yet');
  await hub.getByRole('button', { name: 'Sign in again' }).click();
  await portal(hub); await hub.locator('#password-textfield').waitFor({ timeout: 8000 }).catch(async () => { console.log('AT', hub.url().replace(/=[^&]+/g, '=x'), (await hub.innerText('body')).slice(0, 500)); }); await wait(800);
  await hub.screenshot({ path: `${OUT}/password-again.png` });
  ok(!/allow|permission/i.test(await hub.innerText('body')), 'nothing about allowing OpenPrintHQ');
  await hub.getByRole('button', { name: 'Cancel' }).click();
  await hub.waitForURL(HUB + '/devices'); await wait(1500);
  ok(!(await hub.getByRole('dialog').count()) && await hub.getByRole('button', { name: 'Show QR code' }).count() === 1, 'Cancel goes back to Devices, still signed in');
  await hub.getByRole('button', { name: 'View only' }).click(); await hub.getByRole('button', { name: '30 days' }).click();
  await hub.getByRole('button', { name: 'Show QR code' }).click(); await hub.getByRole('button', { name: 'Sign in again' }).click();
  await portal(hub); await hub.locator('#password-textfield').fill(PW); await hub.getByRole('button', { name: 'Sign in' }).click();
  await hub.waitForURL(/\/devices/);
  await hub.locator('.pair-qr svg').first().waitFor({ timeout: 10000 });
  ok(await hub.getByText('30 days').count() > 0, 'back on Devices, with the code for the choice made before');
  await hub.getByRole('button', { name: 'Cancel' }).click();
  // The farm asks the same way.
  const farm = await ctx.newPage(); await farm.goto(HUB + '/apps/farm/app/settings'); await farm.waitForTimeout(2500);
  await farm.screenshot({ path: `${OUT}/farm-settings.png` });
}
await b.close();
console.log(bad ? `${bad} FAILED` : 'all ok'); process.exit(bad ? 1 : 0);
