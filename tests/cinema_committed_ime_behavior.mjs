import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30723';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createCinemaView} from '/static/space/cinema-view.js';
const view = createCinemaView();
document.body.append(view.root);
view.reveal();
window.cinemaFixture = view;
</script>`;
const browser = await launchChromium();
try {
  const queries = [];
  const page = await browser.newPage({reducedMotion: 'reduce'});
  const errors = [];
  page.on('pageerror', (error) => errors.push(String(error)));
  await page.addInitScript(() => {
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = function (options) {
      if (this.querySelector?.('input.sp-cin-search') || this.matches('.sp-cin-search')) {
        window.cinemaScrollBehavior = options?.behavior;
      }
      return original.call(this, options);
    };
  });
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html', body:html});
    if (u.pathname === '/api/cinema/search') {
      queries.push(u.searchParams.get('q'));
      return route.fulfill({json:{items:[]}});
    }
    if (u.pathname === '/api/cinema') return route.fulfill({json:{connected:true,continue:[],shelves:[]}});
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const input=page.locator('.sp-cin-search input, input.sp-cin-search').first();
  await input.waitFor({timeout:5000});
  await page.evaluate(() => window.cinemaFixture.focusSearch());
  assert.equal(await page.evaluate(() => window.cinemaScrollBehavior), 'auto', '减少动态效果时放映厅速查不应平滑滚动');
  assert.equal(await input.evaluate((node) => node === document.activeElement), true);
  await page.emulateMedia({reducedMotion: 'no-preference'});
  await page.evaluate(() => window.cinemaFixture.focusSearch());
  assert.equal(await page.evaluate(() => window.cinemaScrollBehavior), 'smooth', '正常模式保留原本的定位动效');
  const cdp=await page.context().newCDPSession(page);
  await cdp.send('Input.imeSetComposition',{text:'syntheticmovie',selectionStart:14,selectionEnd:14});
  await page.waitForTimeout(400);
  assert.deepEqual(queries, [], '选字前不能将临时拼音提交影片库');
  const response=page.waitForResponse(r=>new URL(r.url()).searchParams.get('q')==='合成影片', {timeout:5000});
  await cdp.send('Input.insertText',{text:'合成影片'});
  await response;
  await page.waitForTimeout(400);
  assert.deepEqual(queries,['合成影片']);
  assert.deepEqual(errors, []);
  console.log('cinema_committed_ime_behavior OK');
} finally {
  await browser.close();
}
