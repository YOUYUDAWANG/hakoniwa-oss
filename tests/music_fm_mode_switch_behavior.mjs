import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30733';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {cloudFmPage} from '/static/space/music-online.js';
const view = await cloudFmPage({navigate(){}});
document.body.append(...view);
</script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage();
  page.setDefaultTimeout(5000);
  let releaseOld, startedOld;
  const old = new Promise(resolve => { releaseOld = resolve; });
  const started = new Promise(resolve => { startedOld = resolve; });
  let acgCalls = 0;
  const track = (id,title) => ({id,title,artist:'合成歌手'});
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (u.pathname === '/api/music/online/browse') {
      if (u.searchParams.get('kind') !== 'fm') return route.fulfill({json:{tracks:[]}});
      const mode = u.searchParams.get('mode');
      if (mode === 'FAMILIAR') { startedOld(); await old; return route.fulfill({json:{tracks:[track('f','旧熟悉歌')]}}); }
      if (mode === 'EXPLORE') return route.fulfill({json:{tracks:[track('e','探索歌')]}});
      if (u.searchParams.get('submode') === 'ACG') {
        if (++acgCalls === 1) return route.fulfill({status:503,json:{error:'fixture',detail:'合成失败'}});
        return route.fulfill({json:{tracks:[track('a','ACG歌')]}});
      }
      return route.fulfill({json:{tracks:[track('d','默认歌')]}});
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const button = name => page.getByRole('button',{name,exact:true});
  await button('熟悉').click();
  await started;
  await button('探索').click();
  await page.getByText('探索歌',{exact:true}).waitFor();
  const late = page.waitForResponse(r => new URL(r.url()).searchParams.get('mode') === 'FAMILIAR');
  releaseOld();
  await late;
  await page.waitForTimeout(150);
  assert.equal(await page.getByText('旧熟悉歌',{exact:true}).count(),0,'先选的模式不能覆盖最新选择');
  assert.equal(await page.getByText('探索歌',{exact:true}).count(),1);
  await button('ACG').click();
  await page.getByText('私人漫游没加载，请重试',{exact:true}).waitFor();
  assert.equal(await page.getByText('探索歌',{exact:true}).count(),1);
  assert.equal(await button('探索').getAttribute('aria-pressed'),'true');
  assert.equal(await button('ACG').getAttribute('aria-pressed'),'false');
  await button('ACG').click();
  await page.getByText('ACG歌',{exact:true}).waitFor();
  assert.equal(acgCalls,2);
  console.log('music_fm_mode_switch_behavior OK');
} finally {
  await browser.close();
}
