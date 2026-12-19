import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30729';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {cloudPlaylistDetailPage} from '/static/space/music-online.js';
const view = await cloudPlaylistDetailPage({id:'fixture'}, {navigate(){},backBtn:()=>null});
document.body.append(...view);
</script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage();
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  let releasePage, startedPage;
  const delayed = new Promise(resolve => { releasePage = resolve; });
  const started = new Promise(resolve => { startedPage = resolve; });
  let secondCalls = 0, lastCalls = 0;
  const track = (id,title) => ({id,title,artist:'合成歌手'});
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (u.pathname === '/api/music/online/browse') {
      switch (u.searchParams.get('offset')) {
        case '0': return route.fulfill({json:{title:'合成歌单', tracks:[track('one','首页样本')], nextOffset:1}});
        case '1':
          secondCalls++; startedPage(); await delayed;
          return route.fulfill({json:{tracks:[track('two','次页样本')], nextOffset:2}});
        case '2':
          if (++lastCalls === 1) return route.fulfill({status:503,json:{error:'fixture',detail:'临时失败'}});
          return route.fulfill({json:{tracks:[track('three','末页样本')],nextOffset:null}});
      }
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const more = page.getByRole('button',{name:'再往下',exact:true});
  await more.focus();
  await page.keyboard.press('Enter');
  await page.keyboard.press('Enter');
  await started;
  assert.equal(await more.evaluate(node => node === document.activeElement), true, '等待时不能撤掉键盘焦点');
  releasePage();
  await page.getByText('次页样本',{exact:true}).first().waitFor();
  await page.waitForTimeout(130);
  assert.equal(secondCalls,1,'两次快速点击不能重复请求当前分页');
  assert.equal(await page.getByText('次页样本',{exact:true}).count(),1);
  assert.equal(await more.evaluate(node => node === document.activeElement), true, '成功加载之后保留键盘焦点');
  await page.keyboard.press('Enter');
  await page.getByText('歌单没加载完，可以重试',{exact:true}).waitFor();
  assert.equal(await page.getByText('次页样本',{exact:true}).count(),1);
  await page.keyboard.press('Enter');
  await page.getByText('末页样本',{exact:true}).waitFor();
  assert.equal(lastCalls,2);
  assert.equal(await more.count(),0);
  assert.deepEqual(errors, []);
  console.log('music_cloud_playlist_paging_behavior OK');
} finally {
  await browser.close();
}
