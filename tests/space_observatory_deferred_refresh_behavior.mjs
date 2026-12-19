import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30748';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<dialog class="sp-dialog"><input aria-label="合成表单"></dialog>
<script type="module">
import {createObservatoryView} from '/static/space/observatory-view.js';
const model = amount => ({generatedAt:'2026-12-05T22:00:00Z',personalFinance:{
  monthSpent:amount,monthSpentByCurrency:{JPY:amount},monthSpentInJpy:true,
  budgetTotal:5000,budgetByCurrency:{JPY:5000},budgetRemaining:5000-amount,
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
  const board = page.locator('.sp-obs-posture');
  await board.getByText(/111/).first().waitFor();
  await page.evaluate(()=>document.querySelector('dialog').showModal());
  const input = page.getByRole('textbox',{name:'合成表单'});
  await input.fill('编辑中，不被刷新打断');
  await page.evaluate(()=>{
    window.setFixtureAmount(222);
    const inner = document.createElement('dialog');
    inner.className = 'sp-dialog inner-fixture';
    document.body.append(inner);
    inner.showModal();
    window.setFixtureAmount(333);
    inner.close();
  });
  assert.equal(await input.inputValue(),'编辑中，不被刷新打断');
  assert.match(await board.innerText(),/111/);
  assert.doesNotMatch(await board.innerText(),/333/);
  await page.evaluate(()=>document.querySelector('dialog').close());
  await board.getByText(/333/).first().waitFor();
  assert.doesNotMatch(await board.innerText(),/222/,'closing shows only the newest snapshot');
  console.log('space_observatory_deferred_refresh_behavior OK');
} finally {
  await browser.close();
}
