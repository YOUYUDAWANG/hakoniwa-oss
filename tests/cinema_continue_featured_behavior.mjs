import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30739';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createCinemaView} from '/static/space/cinema-view.js';
const view = createCinemaView();
document.body.append(view.root);
view.reveal();
</script>`;
const items = ['甲', '乙', '丙'].map(name => ({id:name, name, type:'Movie', progress:{position:45}}));
items[0].score = 'AniList 87% · Bangumi 7.5';
items[1].rating = 7.8;
const hidden = new Set();
const browser = await launchChromium();
try {
  const page = await browser.newPage();
  page.setDefaultTimeout(4500);
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    if (url.pathname === '/') return route.fulfill({contentType:'text/html', body:html});
    if (url.pathname === '/api/cinema') return route.fulfill({json:{
      connected:true, continue:items.filter(x => !hidden.has(x.id)), shelves:[],
    }});
    if (url.pathname === '/api/cinema/continue/hide') {
      const payload = route.request().postDataJSON();
      if (payload.hide) hidden.add(payload.id); else hidden.delete(payload.id);
      return route.fulfill({json:{ok:true}});
    }
    if (url.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (url.pathname.startsWith('/static/') && url.pathname.endsWith('.js')) {
      const file = path.resolve(root, url.pathname.slice('/static/'.length));
      if (file.startsWith(root) && fs.existsSync(file)) {
        return route.fulfill({contentType:'text/javascript', body:fs.readFileSync(file,'utf8')});
      }
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const hero = page.locator('.sp-cin-hero');
  const heroTitle = name => hero.getByRole('heading',{name,exact:true});
  const remove = async name => {
    await page.getByRole('button',{name:`「${name}」的更多操作`,exact:true}).click();
    await page.getByRole('menuitem',{name:'从继续观看拿掉',exact:true}).click();
    await page.getByRole('button',{name:`「${name}」的更多操作`,exact:true}).waitFor({state:'hidden'});
  };
  await heroTitle('甲').waitFor();
  assert.equal(await hero.locator('.sp-cin-aside').textContent(), '已看 0:45 · ★ 7.5');
  await remove('丙');
  assert.equal(await heroTitle('甲').count(),1,'removing a different tile must not move the featured item');
  await remove('甲');
  await heroTitle('乙').waitFor();
  assert.equal(await hero.locator('.sp-cin-aside').textContent(), '已看 0:45 · Emby 社区 7.8');
  assert.equal(await heroTitle('甲').count(),0,'the removed movie cannot still be offered as the featured action');
  await page.getByRole('button',{name:'撤销',exact:true}).click();
  await heroTitle('甲').waitFor();
  await remove('甲');
  await remove('乙');
  assert.equal(await hero.getByRole('button').count(),0,'no stale featured action after removing the last entry');
  assert.equal(await page.getByRole('tab',{name:'继续观看',exact:true}).count(),0);
  console.log('cinema_continue_featured_behavior OK');
} finally {
  await browser.close();
}
