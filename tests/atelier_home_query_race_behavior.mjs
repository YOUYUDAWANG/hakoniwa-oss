import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30727';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createAtelierView} from '/static/space/atelier-view.js';
const view = createAtelierView();
document.body.append(view.root);
view.reveal();
</script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage();
  page.setDefaultTimeout(5000);
  let releaseOld, requestedOld, releaseFail, requestedFail;
  const old = new Promise(resolve => { releaseOld = resolve; });
  const started = new Promise(resolve => { requestedOld = resolve; });
  const failure = new Promise(resolve => { releaseFail = resolve; });
  const failStarted = new Promise(resolve => { requestedFail = resolve; });
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (u.pathname === '/api/atelier/works') {
      if (u.searchParams.get('starred')) return route.fulfill({json:{works:[{id:3,title:'已收藏样本'}]}});
      if (u.searchParams.get('q') === '新查询') return route.fulfill({json:{works:[{id:4,title:'新查询样本'}]}});
      if (u.searchParams.get('q') === '旧查询') {
        requestedFail(); await failure;
        return route.fulfill({status:503,json:{error:'fixture_unavailable',detail:'旧查询失败'}});
      }
      requestedOld(); await old;
      return route.fulfill({json:{works:[{id:1,title:'未收藏样本'}]}});
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  await started;
  await page.getByRole('tab',{name:'已收藏',exact:true}).click();
  await page.getByText('已收藏样本',{exact:true}).waitFor();
  const stale = page.waitForResponse(r => new URL(r.url()).pathname === '/api/atelier/works' && !new URL(r.url()).searchParams.has('starred'));
  releaseOld();
  await stale;
  await page.waitForTimeout(160);
  assert.equal(await page.getByText('未收藏样本',{exact:true}).count(),0,'旧列表不能覆盖已收藏筛选');
  await page.getByRole('tab',{name:'全部',exact:true}).click();
  const input = page.getByRole('searchbox',{name:'找作品'});
  await input.fill('旧查询');
  await failStarted;
  await input.fill('新查询');
  const staleError = page.waitForResponse(r => new URL(r.url()).searchParams.get('q')==='旧查询' && r.status()===503);
  releaseFail();
  await staleError;
  await page.waitForTimeout(160);
  assert.equal(await page.getByText('作品读不到：',{exact:false}).count(),0,'输入下一次查询后，旧错误不能覆盖列表');
  await page.getByText('新查询样本',{exact:true}).waitFor();
  console.log('atelier_home_query_race_behavior OK');
} finally {
  await browser.close();
}
