import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30728';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {artistPage} from '/static/space/music-artist.js';
const view = await artistPage({library:'fixture'}, {navigate(){},backBtn:()=>null,nowId:()=>null});
document.body.append(...view);
</script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage();
  page.setDefaultTimeout(5500);
  let releaseFirst, requestedFirst;
  const late = new Promise(resolve => { releaseFirst = resolve; });
  const firstStarted = new Promise(resolve => { requestedFirst = resolve; });
  let changed = false, moreCalls = 0;
  const track = (id,title) => ({id,title,artist:'样本歌手',hot:1});
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (u.pathname === '/api/music/artist-page/fixture') return route.fulfill({json:{artist:{name:'样本歌手'}}});
    if (u.pathname === '/api/music/artist-link') {
      changed = true;
      return route.fulfill({json:{ok:true}});
    }
    if (u.pathname === '/api/music/online/browse') {
      return route.fulfill({json:{artists:[{id:'new-ref', title:'新关联样本'}]}});
    }
    if (u.pathname === '/api/music/artist-online') {
      if (u.searchParams.has('more')) {
        if (++moreCalls === 1) {
          requestedFirst(); await late;
          return route.fulfill({json:{available:true,songs:[track('stale','旧分页样本')]}});
        }
        return route.fulfill({json:{available:true,songs:[track('after','新分页样本')]}});
      }
      return route.fulfill({json:{available:true,songs:[changed ? track('new','新歌单样本') : track('old','旧歌单样本')],sources:{netease:{more:true}}}});
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const f = path.resolve(root,u.pathname.slice('/static/'.length));
      if (f.startsWith(root) && fs.existsSync(f)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const more = page.getByRole('button',{name:/继续加载更多/});
  await more.click();
  await firstStarted;
  await page.getByRole('button',{name:'对应的网上歌手',exact:true}).click();
  await page.getByRole('button',{name:'找一位',exact:true}).first().click();
  await page.getByRole('menuitem',{name:'新关联样本',exact:true}).click();
  await page.getByText('新歌单样本',{exact:true}).waitFor();
  const staleResponse = page.waitForResponse(r => new URL(r.url()).searchParams.has('more'));
  releaseFirst();
  await staleResponse;
  await page.waitForTimeout(130);
  assert.equal(await page.getByText('旧分页样本',{exact:true}).count(),0);
  assert.equal(await more.count(),1,'切换关联后加载更多必须可再次点击');
  await more.click();
  await page.getByText('新分页样本',{exact:true}).waitFor();
  assert.equal(moreCalls,2);
  console.log('music_artist_pagination_refresh_behavior OK');
} finally {
  await browser.close();
}
