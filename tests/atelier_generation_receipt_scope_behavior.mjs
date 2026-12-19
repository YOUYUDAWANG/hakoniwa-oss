import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30741';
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
  let finishGeneration, startGeneration;
  const started = new Promise(resolve => { startGeneration = resolve; });
  const delayed = new Promise(resolve => { finishGeneration = resolve; });
  let finishSecond, startSecond, generationCount = 0;
  const secondStarted = new Promise(resolve => { startSecond = resolve; });
  const secondDelayed = new Promise(resolve => { finishSecond = resolve; });
  const makeWork = () => ({work:{id:1,title:'合成画作'},today:0,
    versions:[{id:1,change:'保留新版草稿',images:[],refs:[],segments:{subject:'甲版原文'}},
              {id:2,change:'发起生成',images:[],refs:[],segments:{subject:'乙版原文'}}]});
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (u.pathname === '/api/atelier/works') return route.fulfill({json:{works:[{id:1,title:'合成画作'}]}});
    if (u.pathname === '/api/atelier/works/1') return route.fulfill({json:makeWork()});
    if (u.pathname === '/api/atelier/versions') {
      assert.equal(route.request().postDataJSON().parent_id,2);
      if (++generationCount === 1) { startGeneration(); await delayed; }
      else if (generationCount === 2) {
        assert.equal(route.request().postDataJSON().segments.subject,'第二次发起时的内容');
        startSecond();
        await secondDelayed;
      }
      return route.fulfill({json:{...makeWork(), version_id:2}});
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  await page.locator('.atl-tile').filter({hasText:'合成画作'}).click();
  const subject = page.getByRole('textbox',{name:'主体',exact:true});
  await page.getByRole('button',{name:'生成',exact:true}).click();
  await started;
  await page.getByRole('button',{name:/保留新版草稿/}).click();
  await subject.fill('我刚写的合成草稿');
  const done = page.waitForResponse(r=>new URL(r.url()).pathname==='/api/atelier/versions');
  finishGeneration();
  await done;
  await page.waitForTimeout(130);
  assert.equal(await subject.inputValue(),'我刚写的合成草稿','旧回执不能切回上一版并冲掉新输入');
  assert.match(await page.locator('.atl-rail-item[data-current="1"]').innerText(),/保留新版草稿/);
  await page.getByRole('button',{name:/发起生成/}).click();
  await subject.fill('第二次发起时的内容');
  await page.getByRole('button',{name:'生成',exact:true}).click();
  await secondStarted;
  await subject.fill('同一版留给下一次的草稿');
  const secondDone = page.waitForResponse(r=>new URL(r.url()).pathname==='/api/atelier/versions');
  finishSecond();
  await secondDone;
  await page.getByText('上一稿已提交，新改动保留',{exact:true}).waitFor();
  assert.equal(await subject.inputValue(),'同一版留给下一次的草稿');
  await page.getByRole('button',{name:'生成',exact:true}).click();
  await page.waitForFunction(() => document.querySelector('textarea[aria-label="主体"]').value === '乙版原文');
  assert.equal(generationCount,3,'normal completion still accepts the returned version');
  console.log('atelier_generation_receipt_scope_behavior OK');
} finally {
  await browser.close();
}
