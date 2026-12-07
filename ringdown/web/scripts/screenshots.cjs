// Drives the UI on DemoService and saves one PNG per screen and viewport.
//
//   npm run build && npm run screenshots            -> ../docs/screenshots/
//   node scripts/screenshots.cjs --out .shots       -> scratch folder
//   node scripts/screenshots.cjs --only tune        -> just the names containing "tune"
//
// Needs Playwright with Chromium, and Python with the ringdown package deps.
const { spawn } = require('child_process');
const path = require('path');
const fs = require('fs');
const { chromium } = require('playwright');

const args = process.argv.slice(2);
const opt = (name, dflt) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : dflt; };
const OUT = path.resolve(opt('--out', path.join(__dirname, '..', '..', 'docs', 'screenshots')));
const ONLY = opt('--only', '');
const ROOT = path.resolve(__dirname, '..', '..');
const VIEWPORTS = [{ w: 1920, h: 1080 }, { w: 1366, h: 768 }].filter((v) => !opt('--width') || String(v.w) === opt('--width'));

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function withServer(port, fn) {
  const py = spawn('python3', ['-m', 'ringdown.server.demo', '--no-window', '--port', String(port), '--step', '0.3'], { cwd: ROOT, stdio: 'pipe' });
  let err = '';
  py.stderr.on('data', (d) => (err += d));
  try {
    for (let i = 0; i < 60; i++) {
      try { if ((await fetch(`http://127.0.0.1:${port}/api/status`)).ok) break; } catch { /* not up yet */ }
      await sleep(250);
      if (i === 59) throw new Error('server did not start: ' + err);
    }
    await fn(`http://127.0.0.1:${port}`);
  } finally { py.kill(); }
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch();
  let port = 8790;
  for (const vp of VIEWPORTS) {
    await withServer(port++, async (base) => {
      const ctx = await browser.newContext({ viewport: { width: vp.w, height: vp.h }, deviceScaleFactor: 1 });
      const page = await ctx.newPage();
      const problems = [];
      page.on('console', (m) => { if (m.type() === 'error') problems.push(m.text()); });
      page.on('pageerror', (e) => problems.push(String(e)));
      const shot = async (name) => {
        if (ONLY && !name.includes(ONLY)) return;
        await sleep(350);
        const file = path.join(OUT, `${name}-${vp.w}.png`);
        await page.screenshot({ path: file });
        const over = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
        console.log(`${path.basename(file)}${over ? '   !! horizontal overflow' : ''}`);
      };
      const go = async (id) => { await page.goto(`${base}/#/${id}`); await sleep(250); };
      const click = (name, o = {}) => page.getByRole('button', { name, ...o }).first().click();

      // 1. Connect: a hardware bus with an unknown drive, scanned but not connected
      await page.goto(base + '/');
      await page.getByText('enp3s0').first().click();
      await click('Scan bus');
      await page.getByText('5 slaves').waitFor();
      await shot('01-connect-scan');

      // 2. Connect: the simulator, connected
      await page.getByText('sim://a6x4').first().click();
      await click('Scan bus');
      await page.getByText('4 slaves').waitFor();
      await click('Connect', { exact: true });
      await page.getByText('Working counter').waitFor();
      await sleep(600);
      await shot('02-connect');

      // 3. Machine setup, saved so the warnings show
      await go('setup');
      await page.getByLabel('Toward positive').fill('30');
      await click('Save setup');
      await page.getByText('to check').waitFor();
      await shot('03-setup');
      await page.getByLabel('Toward positive').fill('60');
      await click('Save setup');
      await sleep(300);
      // a change the bus has to be reopened for: the prompt, then back out
      await page.getByLabel('Bus cycle').selectOption('2000');
      await click('Save setup');
      await page.getByText('needs a reconnect').waitFor();
      await shot('03b-setup-reconnect');
      await click('Back');
      await click('Discard changes');
      await sleep(300);

      // 4. Jog: arm all, move X, run a test move
      await go('jog');
      await click('Arm all');
      await sleep(500);
      await page.getByRole('button', { name: '10', exact: true }).click();
      await page.getByRole('button', { name: 'Fast' }).click();
      await page.getByRole('button', { name: 'Jog X positive' }).click();
      await sleep(1500);
      await page.getByRole('button', { name: 'Jog Y positive' }).click();
      await page.getByRole('button', { name: 'X', exact: true }).click();
      await click('Run test move on X');
      await page.getByText('peak').first().waitFor({ timeout: 15000 });
      await sleep(400);
      await shot('04-jog');

      // 5. Limits: press a switch, which latches a stop
      await go('limits');
      await sleep(2500);
      await click('Press Y end stops');
      await page.getByText('Stop latched').first().waitFor();
      await sleep(400);
      await shot('05-limits');
      await click('Release Y end stops');
      await click('Clear stop');
      await sleep(300);

      // 6. Drive parameters: two edits pending
      await go('params');
      await page.locator('#p-C01\\.01').waitFor();
      await page.locator('#p-C01\\.01').fill('45');
      await page.locator('#p-C01\\.00').fill('110');
      await shot('06-params');
      await click('Review and write');
      await shot('07-params-confirm');
      await click('Back');

      // 7. Tune: set up, confirm, run, finish
      await go('tune');
      await page.getByLabel('Tune X').check();
      await page.getByLabel('Tune Y').check();
      await shot('08-tune-setup');
      await click('Review and start');
      await page.getByText('I am at the machine').click();
      await shot('09-tune-confirm');
      await click('Start: the axes move now');
      await page.getByText('Notch 3', { exact: false }).first().waitFor({ timeout: 60000 }).catch(() => {});
      await page.waitForFunction(() => /notch|Position gain\s*\d/.test(document.querySelector('.timeline')?.textContent ?? '') &&
        document.querySelector('li.now')?.textContent?.includes('Position'), null, { timeout: 60000 }).catch(() => {});
      await sleep(900);
      await shot('10-tune-running');
      // the ladder from the keyboard: focus it and step back one
      await page.getByRole('listbox').focus();
      await page.keyboard.press('ArrowLeft');
      await shot('10b-tune-ladder-keyboard');
      await page.getByText('Run finished').waitFor({ timeout: 120000 });
      await sleep(500);
      await shot('11-tune-finished');

      // 8. Runs
      await go('runs');
      await page.getByText('Measurements').waitFor();
      await sleep(500);
      await shot('12-runs');

      if (problems.length) console.log('console problems:', [...new Set(problems)].slice(0, 8));
      await ctx.close();
    });
  }
  await browser.close();
}

main().catch((e) => { console.error(e); process.exit(1); });
