import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const staticDir = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30798';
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
  let saves = 0;
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (u.pathname === '/static/sample.svg') return route.fulfill({contentType:'image/svg+xml',
      body:'<svg xmlns="http://www.w3.org/2000/svg" width="60" height="60"><rect width="60" height="60" fill="blue"/></svg>'});
    if (u.pathname === '/api/gallery/sources') return route.fulfill({json:{pixiv:{connected:true},pinterest:{connected:false}}});
    if (u.pathname === '/api/atelier/static-walls') return route.fulfill({json:{paths:[]}});
    if (u.pathname === '/api/gallery/feed') {
      return route.fulfill({json:{items:[art('101','甲图'),art('102','乙图'),art('103','丙图')]}});
    }
    if (u.pathname === '/api/gallery/fav') { saves++; return route.fulfill({json:{ok:true}}); }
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
  const viewer=page.locator('.sp-gal-viewer');
  await viewer.waitFor();
  const clickPicture=async move=>page.evaluate(async move=>{
    const img=document.querySelector('.sp-gal-viewer-img');
    const r=img.getBoundingClientRect();
    img.dispatchEvent(new MouseEvent('click',{bubbles:true,clientX:r.left+r.width/2,clientY:r.top+r.height/2}));
    if(move)await window.galleryFixture.command('next');
  },move);
  await clickPicture(true);
  await page.waitForFunction(()=>document.querySelector('.gx-vtitle').textContent.includes('乙图'));
  await page.waitForTimeout(360);
  assert.equal(await viewer.evaluate(el=>el.classList.contains('is-bare')),false,
    'a pending single click on one picture cannot hide controls of the next picture');
  await clickPicture(false);
  await page.waitForFunction(()=>document.querySelector('.sp-gal-viewer').classList.contains('is-bare'));
  assert.equal(saves,0);
  await page.evaluate(()=>window.galleryFixture.command('next'));
  await page.waitForFunction(()=>document.querySelector('.gx-vtitle').textContent.includes('丙图'));
  const saved=page.waitForResponse(r=>r.url().endsWith('/api/gallery/fav'));
  await page.evaluate(()=>{
    const img=document.querySelector('.sp-gal-viewer-img'),r=img.getBoundingClientRect();
    img.dispatchEvent(new MouseEvent('dblclick',{bubbles:true,clientX:r.left+r.width/2,clientY:r.top+r.height/2}));
  });
  await saved;
  assert.equal(saves,1,'ordinary double click still runs only its intended action in the isolated page');
  console.log('gallery_image_intent_behavior OK');
} finally {await browser.close();}
