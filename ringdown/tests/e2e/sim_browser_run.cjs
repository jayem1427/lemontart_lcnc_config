// Manual end-to-end check: start `RINGDOWN_HOME=/tmp/rdhome ringdown serve --sim --no-window`, then `node sim_browser_run.cjs`.
// Connects, arms X and Y, jogs, runs a simultaneous tune on the C simulator and screenshots each screen.
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1920, height: 1080 } });
  const errs = [];
  p.on('console', m => { if (m.type() === 'error') errs.push(m.text()); });
  p.on('pageerror', e => errs.push('PAGEERR ' + e.message));
  const api = async (m, u, body) => p.evaluate(async ([m,u,body]) => {
    const r = await fetch(u, {method:m, headers:{'content-type':'application/json'}, body: body?JSON.stringify(body):undefined});
    return [r.status, await r.text()];
  }, [m,u,body]);
  await p.goto('http://127.0.0.1:8765/');
  await p.waitForTimeout(1000);
  console.log('connect', await api('POST','/api/connect'));
  await p.waitForTimeout(1500);
  for (const a of ['X','Y']) console.log('arm', a, await api('POST',`/api/axes/${a}/arm`));
  console.log('jog', await api('POST','/api/axes/X/jog',{distance:2}));
  await p.waitForTimeout(1500);
  await p.screenshot({ path: 'connect.png' });
  await p.click('text=Jog'); await p.waitForTimeout(800); await p.screenshot({ path: 'jog.png' });
  await p.click('text=Drive parameters'); await p.waitForTimeout(1200); await p.screenshot({ path: 'params.png' });
  await p.click('nav >> text=Tune'); await p.waitForTimeout(500);
  console.log('tune', await api('POST','/api/tune',{axes:['X','Y'],mode:'simultaneous',profile:'balanced'}));
  await p.waitForTimeout(25000); await p.screenshot({ path: 'tune-running.png' });
  for (let i=0;i<60;i++){ const s = JSON.parse((await api('GET','/api/status'))[1]); if(!s.tune.running) break; await p.waitForTimeout(5000);}
  await p.waitForTimeout(1500); await p.screenshot({ path: 'tune-done.png', fullPage:true });
  await p.click('nav >> text=Runs'); await p.waitForTimeout(1500); await p.screenshot({ path: 'runs.png' });
  await p.click('nav >> text=Limits'); await p.waitForTimeout(1000); await p.screenshot({ path: 'limits.png' });
  console.log('status', (await api('GET','/api/status'))[1].slice(0,400));
  console.log('ERRS', errs.slice(0,20));
  await b.close();
})();
