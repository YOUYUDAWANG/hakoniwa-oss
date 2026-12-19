import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30848';
const html = `<!doctype html><div id="toast-host" popover="manual"></div><main></main><script type="module">
import {cloudShelfPage} from '/static/space/music-online.js';
document.querySelector('main').append(...await cloudShelfPage({title:'合成新碟',query:'kind=new-albums'}, {
  navigate(){},backBtn:()=>document.createElement('button'),
}));
</script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage({viewport:{width:390,height:844},reducedMotion:'reduce'});
  page.setDefaultTimeout(5500);
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  const attempted = [];
  let signalFirst, releaseFirst;
  const started = new Promise(resolve => { signalFirst = resolve; });
  const pending = new Promise(resolve => { releaseFirst = resolve; });
  const album = (id,title) => ({id,title,type:'album',provider:'netease'});
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (u.pathname === '/api/music/online/browse') {
      const offset = Number(u.searchParams.get('offset'));
      if (!offset) return route.fulfill({json:{items:[album('first','首张合成专辑')],nextOffset:20}});
      attempted.push(offset);
      if (offset === 20 && attempted.length === 1) {
        signalFirst();
        await pending;
        return route.fulfill({status:503,json:{error:'fixture',detail:'合成网络故障'}});
      }
      if (offset === 20 && attempted.length === 2) {
        return route.fulfill({json:{items:[],error:'合成上游错误'}});
      }
      if (offset === 40) return route.fulfill({json:{items:[album('third','末张合成专辑')],nextOffset:40}});
      return route.fulfill({json:{items:[album('second','第二张合成专辑'),album('second','第二张合成专辑')],nextOffset:40}});
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if(f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f)});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const more = page.getByRole('button', {name:'再往下',exact:true});
  await more.focus();
  await page.keyboard.press('Enter');
  await started;
  await page.keyboard.press('Enter');
  await page.keyboard.press('Enter');
  await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
  assert.deepEqual(attempted,[20],'重按 Enter 不能重复加载同一页');
  assert.equal(await more.evaluate(node=>node === document.activeElement),true,'加载中键盘焦点应留在同一个按钮');
  releaseFirst();
  await page.getByText('没加载完，重试这一页',{exact:true}).waitFor();
  assert.equal(await page.getByText('首张合成专辑',{exact:true}).count(),1);
  await page.keyboard.press('Enter');
  await page.waitForFunction(() => document.querySelector('.spm-more [role="status"]')?.textContent === '没加载完，重试这一页');
  assert.deepEqual(attempted,[20,20],'HTTP 200 内的明确错误也不得当成末页');
  await page.keyboard.press('Enter');
  await page.getByText('第二张合成专辑',{exact:true}).waitFor();
  assert.equal(await page.getByText('第二张合成专辑',{exact:true}).count(),1);
  assert.deepEqual(attempted,[20,20,20]);
  assert.equal(await more.evaluate(node=>node === document.activeElement),true,'继续浏览时不应丢失键盘焦点');
  await page.keyboard.press('Enter');
  await page.getByText('末张合成专辑',{exact:true}).waitFor();
  await more.waitFor({state:'detached'});
  assert.deepEqual(attempted,[20,20,20,40],'返回同一游标后不再提供加载');
  assert.deepEqual(errors,[]);
} finally { await browser.close(); }
