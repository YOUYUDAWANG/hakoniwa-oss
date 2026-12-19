import assert from 'node:assert/strict';
import fs from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';

const base = 'http://127.0.0.1:37135';
const root = new URL('../hakoniwa/static/', import.meta.url);
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<script type="module">
import {createObservatoryView} from '/static/space/observatory-view.js';
const view = createObservatoryView({snapshot:{},initialBoard:'projects',companionPulse:{}});
document.body.append(view.root);
window.refreshProjects = () => view.update({});
</script>`;
const browser = await launchChromium();
try {
  for (const width of [390, 1280]) {
    const page = await browser.newPage({ viewport: {width, height: 840} });
    page.setDefaultTimeout(4500);
    const errors = [], unrelated = [];
    page.on('pageerror', err => errors.push(err.message));
    const goal = {id: 1, title: '合成织布计划', area: '生活', status: '进行中'};
    const others = [{...goal, id: 2, area: '工作'}, {...goal, id: 3, title: '合成植物图鉴'}];
    let heads = 0, release;
    const held = new Promise(resolve => { release = resolve; });
    await page.route('**/*', async route => {
      const req = route.request(), u = new URL(req.url());
      if (u.origin !== base || req.method() !== 'GET') return route.abort();
      if (u.pathname === '/') return route.fulfill({ contentType: 'text/html', body: html });
      if (u.pathname === '/api/c/goals') {
        heads++;
        if (heads === 2) return route.fulfill({status: 422, json:{detail:'合成临时失败'}});
        if (heads === 3) return route.fulfill({json:{items: others}});
        const item = heads === 1 ? goal : {...goal, title:'合成手织旧稿', status:'放弃'};
        return route.fulfill({json:{items: [item, ...others]}});
      }
      if (u.pathname === '/api/c/goals/1') {
        await held;
        return route.fulfill({json:{item: goal}});
      }
      if (u.pathname.startsWith('/api/')) {
        unrelated.push(u.pathname);
        return route.fulfill({json:{items:[]}});
      }
      if (u.pathname.startsWith('/static/')) {
        const f = new URL(u.pathname.slice('/static/'.length), root);
        if (f.href.startsWith(root.href) && fs.existsSync(f)) {
          return route.fulfill({contentType:u.pathname.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f)});
        }
      }
      return route.abort();
    });
    try {
      await page.goto(base);
      const tile = id => page.locator(`.sp-goal-tile[data-goal-id="${id}"]`);
      await tile(1).click();
      const draft = page.getByRole('textbox', {name:'记录目标进展'});
      await draft.fill('不丢草稿');
      await page.waitForLoadState('networkidle');
      unrelated.length = 0;
      const update = () => page.evaluate(() => window.refreshProjects());
      await update();
      await page.locator('.sp-goal-anchor-sub').filter({hasText:'未核实'}).waitFor();
      assert.match(await page.locator('.sp-goals-card .sp-card-caption').innerText(), /未核实/);
      await Promise.all([page.waitForRequest('**/api/c/goals/1'), update()]);
      await update();
      await page.locator('.sp-goal-anchor-sub').filter({hasText:'放弃'}).waitFor();
      release();
      await page.waitForLoadState('networkidle');
      assert.match(await page.locator('.sp-goal-anchor-sub').innerText(), /放弃/);
      assert.equal(await page.locator('.sp-goal-anchor-title').innerText(), '合成手织旧稿');
      assert.equal(await draft.inputValue(), '不丢草稿');
      assert.ok(await draft.evaluate(el => el === document.activeElement));
      assert.equal(await tile(1).count(), 0);
      assert.equal(await tile(2).count(), 1);
      assert.equal(await tile(3).count(), 1);
      assert.equal(heads, 4);
      assert.deepEqual(unrelated, []);
      assert.deepEqual(errors, []);
      console.log(width, 'goal withdrawal verified, delayed fallback ignored, draft and focus retained');
    } finally {
      release();
      await page.close();
    }
  }
} finally { await browser.close(); }
