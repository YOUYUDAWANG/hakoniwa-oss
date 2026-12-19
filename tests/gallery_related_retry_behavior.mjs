import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const staticDir = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30735';
const html = `<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div>
<script type="module">
import { createGalleryView } from '/static/space/wallpaper-picker.js';
const view = createGalleryView();
document.body.append(view.root);
view.reveal();
window.galleryFixture = view;
</script>`;
const browser = await launchChromium();
try {
  const page = await browser.newPage({viewport:{width:900,height:650}, reducedMotion:'reduce'});
  page.setDefaultTimeout(5500);
  const art = (id,name) => ({id,source:'pixiv',type:'illust',name,src:'/static/sample.svg',
    full:'/static/sample.svg',regular:'/static/sample.svg',w:60,h:60,pages:1});
  let firstFailed, startedFirst, attemptsForThird = 0;
  const pendingOld = new Promise(resolve=>{ firstFailed=resolve; });
  const requestedOld = new Promise(resolve=>{ startedFirst=resolve; });
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (u.pathname === '/static/sample.svg') return route.fulfill({contentType:'image/svg+xml',
      body:'<svg xmlns="http://www.w3.org/2000/svg" width="60" height="60"><rect width="60" height="60" fill="blue"/></svg>'});
    if (u.pathname === '/api/gallery/sources') return route.fulfill({json:{pixiv:{connected:true},pinterest:{connected:false}}});
    if (u.pathname === '/api/atelier/static-walls') return route.fulfill({json:{paths:[]}});
    if (u.pathname === '/api/gallery/feed') {
      if (u.searchParams.get('feed') !== 'related') return route.fulfill({json:{items:[art('101','甲图'),art('102','乙图'),art('103','丙图')]}});
      const id=u.searchParams.get('id');
      if (id==='101') { startedFirst();await pendingOld;return route.fulfill({status:503,json:{error:'fixture',detail:'甲图旧错误'}}); }
      if (id==='103' && ++attemptsForThird===1) return route.fulfill({status:503,json:{error:'fixture',detail:'丙图暂时失败'}});
      return route.fulfill({json:{items:[art('201',id==='102'?'乙图相似':'丙图相似')]}});
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && u.pathname.endsWith('.js')) {
      const f=path.resolve(staticDir,u.pathname.slice('/static/'.length));
      if (f.startsWith(staticDir)&&fs.existsSync(f)) return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  await page.getByRole('button',{name:'pixiv',exact:true}).click();
  await page.getByRole('listitem',{name:'甲图',exact:true}).click();
  await page.getByRole('button',{name:'相似作品（R）',exact:true}).click();
  await requestedOld;
  await page.evaluate(()=>window.galleryFixture.command('next'));
  await page.getByRole('button',{name:'乙图相似',exact:true}).waitFor();
  const oldFailure=page.waitForResponse(r=>r.url().includes('id=101')&&r.status()===503);
  firstFailed();
  await oldFailure;
  await page.waitForTimeout(150);
  assert.equal(await page.getByRole('button',{name:'乙图相似',exact:true}).count(),1,'旧图的错误不能覆写当前相似结果');
  await page.evaluate(()=>window.galleryFixture.command('next'));
  await page.getByText('丙图暂时失败',{exact:true}).waitFor();
  const retry = page.getByRole('button',{name:'重试相似作品',exact:true});
  await retry.focus();
  await page.keyboard.press('Space');
  assert.equal(await page.locator('.sp-gal-viewer').isVisible(), true, 'Space on the retry button activates it instead of closing the viewer');
  await page.getByRole('button',{name:'丙图相似',exact:true}).waitFor();
  assert.equal(attemptsForThird,2);
  await page.locator('.sp-gal-viewer').focus();
  await page.keyboard.press('Space');
  await page.locator('.sp-gal-viewer').waitFor({state:'hidden'});
  const third = page.getByRole('listitem',{name:'丙图',exact:true});
  assert.equal(await third.evaluate(el => document.activeElement === el), true, 'closing gives focus back to the last viewed tile');
  const first = page.getByRole('listitem',{name:'甲图',exact:true});
  await first.focus();
  await page.keyboard.press('Enter');
  const viewer = page.locator('.sp-gal-viewer');
  await viewer.waitFor();
  assert.equal(await viewer.evaluate(el => document.activeElement === el), true, 'viewer focuses the image region, not a write action');
  assert.match(await viewer.locator('.gx-vtitle').innerText(), /甲图/, 'Enter opens the focused tile, not the old selection');
  await page.keyboard.press('Space');
  await viewer.waitFor({state:'hidden'});
  await first.focus();
  await page.keyboard.down('Space');
  await viewer.waitFor();
  await page.waitForTimeout(310);
  await page.keyboard.up('Space');
  await viewer.waitFor({state:'hidden'});
  console.log('gallery_related_retry_behavior OK');
} finally {
  await browser.close();
}
