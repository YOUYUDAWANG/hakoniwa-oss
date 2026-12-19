import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30750';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createObservatoryView} from '/static/space/observatory-view.js';
const model = amount => ({generatedAt:'2026-12-05T22:00:00Z',personalFinance:{
  monthSpent:amount,monthSpentByCurrency:{JPY:amount},monthSpentInJpy:true,
  budgetTotal:5000,budgetByCurrency:{JPY:5000},budgetRemaining:5000-amount,
  series:amount === null ? [] : [{date:'12/5',fullDate:'2026-12-05',amount}],
}});
const view = createObservatoryView({snapshot:model(111),initialBoard:'economy',companionPulse:{}});
document.body.append(view.root);
window.setFixtureAmount = n => view.update(model(n),{});
</script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage({viewport:{width:390,height:844},reducedMotion:'reduce'});
  page.setDefaultTimeout(4500);
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html', body:html});
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const chart = page.locator('.sp-obs-chart-card');
  const dots = chart.locator('.sp-curve-dot');
  assert.equal(await dots.count(),1,'one actual point must not be replaced by two invented zeros');
  assert.match(await chart.locator('.sp-chart-readout').innerText(),/111/);
  assert.match(await dots.first().getAttribute('aria-label'),/12\/5/);
  assert.doesNotMatch(await chart.locator('path').first().getAttribute('d') || '',/NaN|Infinity/);
  await page.evaluate(()=>window.setFixtureAmount(0));
  assert.equal(await dots.count(),1,'a reported zero is still a real dated point');
  assert.match(await dots.first().getAttribute('aria-label'),/12\/5/);
  await page.evaluate(()=>window.setFixtureAmount(null));
  await chart.getByText('这段时间还没有可画的记录。',{exact:true}).waitFor();
  assert.equal(await dots.count(),0,'empty chart has no invented clickable records');
  assert.equal(await chart.locator('.sp-chart-readout').count(),0);
  console.log('space_economy_sparse_curve_behavior OK');
} finally {
  await browser.close();
}
