import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30749';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createObservatoryView} from '/static/space/observatory-view.js';
const model = amount => ({generatedAt:'2026-12-05T22:00:00Z',personalFinance:{
  monthSpent:amount,monthSpentByCurrency:{JPY:amount},monthSpentInJpy:true,
  budgetTotal:5000,budgetByCurrency:{JPY:5000},budgetRemaining:5000-amount,
  series:[{date:'12/3',fullDate:'2026-12-03',amount:111},{date:'12/4',fullDate:'2026-12-04',amount:222},
          {date:'12/5',fullDate:'2026-12-05',amount}],
}});
const view = createObservatoryView({snapshot:model(111),initialBoard:'economy',companionPulse:{}});
document.body.append(view.root);
window.setFixtureAmount = n => view.update(model(n),{});
</script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage();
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
  const tab = label => page.getByRole('tab',{name:label,exact:true});
  const focused = loc => loc.evaluate(el=>document.activeElement===el);
  await tab('代购').focus();
  await page.keyboard.press('Enter');
  assert.equal(await tab('代购').getAttribute('aria-selected'),'true');
  assert.equal(await focused(tab('代购')),true,'换分轨后键盘仍可继续操作');
  await tab('个人收支').click();
  const earlier = page.getByRole('button',{name:/^12\/3 /});
  await earlier.focus();
  const readout = page.locator('.sp-chart-readout');
  assert.match(await readout.innerText(),/111/);
  assert.match(await earlier.getAttribute('class'),/is-selected/,'高亮点必须和当前读数对应');
  await page.evaluate(()=>window.setFixtureAmount(444));
  assert.equal(await focused(earlier),true,'后台刷新不能抢走正在查看的历史日期');
  assert.match(await readout.innerText(),/111/,'保持同一历史日期的读数');
  console.log('space_economy_focus_continuity_behavior OK');
} finally {
  await browser.close();
}
