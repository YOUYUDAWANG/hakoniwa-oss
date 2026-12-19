import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30724';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createCinemaView} from '/static/space/cinema-view.js';
const view = createCinemaView();
document.body.append(view.root);
view.reveal();
</script>`;
const browser = await launchChromium();
try {
  let releaseOld;
  const oldWait = new Promise(resolve => { releaseOld = resolve; });
  let failOld;
  const failedWait = new Promise(resolve => { failOld = resolve; });
  let oldStarted;
  const started = new Promise(resolve => { oldStarted = resolve; });
  const page = await browser.newPage();
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html', body:html});
    if (u.pathname === '/api/cinema') return route.fulfill({json:{
      connected:true,continue:[],shelves:[{id:'fixture',name:'合成片库'}],
    }});
    if (u.pathname === '/api/cinema/library/fixture') {
      const filter = u.searchParams.get('watched');
      const unplayed = filter === 'unplayed';
      if (filter === 'played') { await failedWait; return route.fulfill({status:503,json:{detail:'合成旧错误'}}); }
      if (!unplayed) { oldStarted(); await oldWait; }
      return route.fulfill({json:{total:1,items:[{
        id:unplayed?'new':'old', type:'Movie', name:unplayed?'最新选项':'旧请求结果',
      }]}});
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  const isOldReq = (r) => new URL(r.url()).pathname === '/api/cinema/library/fixture'
    && !new URL(r.url()).searchParams.get('watched');
  const oldAborted = [];
  page.on('requestfailed', (req) => oldAborted.push(req.url()));
  await page.goto(base);
  await page.getByRole('tab',{name:'合成片库',exact:true}).click({timeout:6000});
  await started;
  await page.getByRole('button',{name:'未看',exact:true}).click();
  await page.locator('.sp-cin-grid').getByText('最新选项',{exact:true}).waitFor();
  const alreadyAborted = oldAborted.some((u) => new URL(u).pathname === '/api/cinema/library/fixture' && !new URL(u).searchParams.get('watched'));
  if (!alreadyAborted) {
    const previous = Promise.race([
      page.waitForResponse(isOldReq, { timeout: 4000 }),
      page.waitForEvent('requestfailed', { predicate: isOldReq, timeout: 4000 }),
    ]);
    releaseOld();
    await previous;
  } else {
    releaseOld();
  }
  await page.waitForTimeout(180);
  assert.equal(await page.locator('.sp-cin-grid').getByText('旧请求结果',{exact:true}).count(),0,'较晚返回的旧筛选不能混进当前列表');
  assert.equal(await page.locator('.sp-cin-grid').getByText('最新选项',{exact:true}).count(),1);
  await page.getByRole('button',{name:'已看',exact:true}).click();
  await page.getByRole('button',{name:'未看',exact:true}).click();
  await page.locator('.sp-cin-grid').getByText('最新选项',{exact:true}).waitFor();
  const isPlayedReq = (r) => new URL(r.url()).searchParams.get('watched') === 'played';
  const playedAlreadyAborted = oldAborted.some((u) => new URL(u).searchParams.get('watched') === 'played');
  if (!playedAlreadyAborted) {
    const oldError = Promise.race([
      page.waitForResponse((r) => isPlayedReq(r) && r.status() === 503, { timeout: 4000 }),
      page.waitForEvent('requestfailed', { predicate: isPlayedReq, timeout: 4000 }),
    ]);
    failOld();
    await oldError;
  } else {
    failOld();
  }
  await page.waitForTimeout(180);
  assert.equal(await page.getByText('读不到：',{exact:false}).count(),0,'旧筛选错误也不能覆盖当前计数');
  console.log('cinema_filter_race_behavior OK');
} finally {
  await browser.close();
}
