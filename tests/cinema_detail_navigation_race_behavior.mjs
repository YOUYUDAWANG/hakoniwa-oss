import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30731';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createCinemaView} from '/static/space/cinema-view.js';
const view = createCinemaView();
document.body.append(view.root);
view.reveal();
window.openFixtureTitle = item => view.openTarget({item});
</script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage();
  page.setDefaultTimeout(5000);
  let deferOld, deferFailed, startedOld, startedFailed;
  const old = new Promise(resolve => { deferOld = resolve; });
  const failed = new Promise(resolve => { deferFailed = resolve; });
  const oldRequested = new Promise(resolve => { startedOld = resolve; });
  const failureRequested = new Promise(resolve => { startedFailed = resolve; });
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (u.pathname === '/api/cinema') return route.fulfill({json:{connected:true,continue:[],shelves:[]}});
    const id = u.pathname.match(/^\/api\/cinema\/item\/(.*)$/)?.[1];
    if (id === 'old') { startedOld(); await old; return route.fulfill({json:{id,type:'Movie',name:'旧片详情'}}); }
    if (id === 'failed') {
      startedFailed(); await failed; return route.fulfill({status:503,json:{error:'fixture',detail:'旧片错误'}});
    }
    if (id === 'new') return route.fulfill({json:{id,type:'Movie',name:'新片详情'}});
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  const title = t => page.getByRole('heading',{name:t,exact:true});
  await page.goto(base);
  await page.waitForFunction(() => typeof window.openFixtureTitle === 'function');
  await page.evaluate(() => window.openFixtureTitle('old'));
  await oldRequested;
  await page.getByRole('button',{name:'返回',exact:true}).click();
  await page.evaluate(() => window.openFixtureTitle('new'));
  await title('新片详情').waitFor();
  const late = page.waitForResponse(r=>r.url().endsWith('/item/old'));
  deferOld();
  await late;
  await page.waitForTimeout(130);
  assert.equal(await title('旧片详情').count(),0,'先开的详情不能盖掉后来打开的片');
  assert.equal(await title('新片详情').count(),1);
  await page.evaluate(() => window.openFixtureTitle('failed'));
  await failureRequested;
  await page.evaluate(() => window.openFixtureTitle('new'));
  await title('新片详情').waitFor();
  const lateFailure = page.waitForResponse(r=>r.url().endsWith('/item/failed') && r.status()===503);
  deferFailed();
  await lateFailure;
  await page.waitForTimeout(130);
  assert.equal(await page.getByText('旧片错误',{exact:false}).count(),0,'旧片错误不应替换新详情');
  assert.equal(await title('新片详情').count(),1);
  console.log('cinema_detail_navigation_race_behavior OK');
} finally {
  await browser.close();
}
