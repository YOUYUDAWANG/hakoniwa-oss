import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30742';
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
  const waits = new Map();
  const delay = id => {
    let release, observed;
    const pending = new Promise(resolve => { release = resolve; });
    const started = new Promise(resolve => { observed = resolve; });
    waits.set(id, {pending, observed});
    return {release, started};
  };
  const titles = {1:'慢作品',2:'快作品',3:'失败作品'};
  const first = delay(1), failed = delay(3);
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (u.pathname === '/api/atelier/works') return route.fulfill({json:{
      works:Object.entries(titles).map(([id,title])=>({id:Number(id),title})),
    }});
    const match = u.pathname.match(/^\/api\/atelier\/works\/(\d+)$/);
    if (match) {
      const id = Number(match[1]);
      const wait = waits.get(id);
      if (wait) { waits.delete(id); wait.observed(); await wait.pending; }
      if (id === 3) return route.fulfill({status:503,json:{detail:'旧失败'}});
      return route.fulfill({json:{work:{id,title:titles[id]},today:0,
        versions:[{id,change:titles[id],images:[],refs:[],segments:{subject:titles[id]}}]}});
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const tile = title => page.locator('.atl-tile').filter({hasText:title});
  const subject = page.getByRole('textbox',{name:'主体',exact:true});
  const check = async title => {
    await subject.waitFor();
    assert.equal(await subject.inputValue(), title, '当前作品不能被迟到的响应覆盖');
  };
  const back = () => page.getByRole('button',{name:/作品/}).filter({visible:true}).first().click();
  await tile('慢作品').click();
  await first.started;
  await tile('快作品').click();
  await check('快作品');
  const old = page.waitForResponse(r=>r.url().endsWith('/works/1'));
  first.release();
  await old;
  await page.waitForTimeout(100);
  await check('快作品');
  await back();
  await tile('失败作品').click();
  await failed.started;
  await tile('快作品').click();
  await check('快作品');
  const oldError = page.waitForResponse(r=>r.url().endsWith('/works/3'));
  failed.release();
  await oldError;
  await page.waitForTimeout(100);
  await check('快作品');
  assert.equal(await page.getByText('旧失败',{exact:true}).count(),0);

  const refresh = delay(2);
  await page.evaluate(()=>window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed',{detail:{collection:'atelier',work_id:2}})));
  await refresh.started;
  await back();
  await tile('慢作品').click();
  await check('慢作品');
  const oldRefresh = page.waitForResponse(r=>r.url().endsWith('/works/2'));
  refresh.release();
  await oldRefresh;
  await page.waitForTimeout(100);
  assert.equal(await page.locator('.atl-rail-item[data-current="1"]').count(),1,'当前版不会被旧作品刷新抹掉');
  await check('慢作品');
  console.log('atelier_work_navigation_scope_behavior OK');
} finally {
  await browser.close();
}
