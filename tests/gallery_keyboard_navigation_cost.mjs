import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const staticDir = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30798';
const html = `<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/space/space-gallery.css"><style>.sp-gal-posture{height:650px;--gal-gutter:8px}</style><div id="toast-host" popover="manual"></div>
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
  const errors = [];
  page.on('pageerror', (error) => errors.push(String(error)));
  const art = (id,name) => ({id,source:'pixiv',type:'illust',name,src:'/static/sample.svg',
    full:'/static/sample.svg',regular:'/static/sample.svg',w:100,h:55+(Number(id)*53)%170,
    pages:id==='1'?16:1, page_full:id==='1'?Array(16).fill('/static/sample.svg'):[]});
  await page.addInitScript(()=>{
    const scroll = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = function(options) {
      if (this.matches('.sp-wall-card')) window.galleryScrollBehavior = options?.behavior;
      return scroll.call(this, options);
    };
    const scrollTo = Element.prototype.scrollTo;
    Element.prototype.scrollTo = function(options, y) {
      if (this.matches('.gx-reader-thumbs')) window.readerScrollBehavior = options?.behavior;
      return typeof options === 'object' ? scrollTo.call(this, options) : scrollTo.call(this, options, y);
    };
    const original=HTMLElement.prototype.getBoundingClientRect;
    HTMLElement.prototype.getBoundingClientRect=function(){
      if(this.classList.contains('sp-wall-card')) window.readCount=(window.readCount||0)+1;
      return original.call(this);
    };
  });
  await page.route('**/*', async route => {
    const u = new URL(route.request().url());
    if (u.origin !== base) return route.abort();
    if (u.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
    if (u.pathname === '/static/sample.svg') return route.fulfill({contentType:'image/svg+xml',
      body:'<svg xmlns="http://www.w3.org/2000/svg" width="60" height="60"><rect width="60" height="60" fill="blue"/></svg>'});
    if (u.pathname === '/api/gallery/sources') return route.fulfill({json:{pixiv:{connected:true},pinterest:{connected:false}}});
    if (u.pathname === '/api/atelier/static-walls') return route.fulfill({json:{paths:[]}});
    if (u.pathname === '/api/gallery/feed') {
      return route.fulfill({json:{items:Array.from({length:480},(_,i)=>art(String(i+1),'合成图 '+i))}});
    }
    if (u.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if (u.pathname.startsWith('/static/') && /\.(js|css)$/.test(u.pathname)) {
      const f=path.resolve(staticDir,u.pathname.slice('/static/'.length));
      if (f.startsWith(staticDir)&&fs.existsSync(f)) return route.fulfill({contentType:f.endsWith('.js')?'text/javascript':'text/css',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });

  await page.goto(base);
  await page.getByRole('button',{name:'pixiv',exact:true}).click();
  const cards=page.locator('.sp-wall-card');
  await page.waitForFunction(()=>document.querySelectorAll('.sp-wall-card').length===480);
  await page.evaluate(()=>document.activeElement.blur());
  await page.keyboard.press('ArrowDown');
  assert.equal(await page.evaluate(() => window.galleryScrollBehavior), 'auto', '减少动态效果时方向键定位不应平滑滚动');
  let samples=[];
  for(const key of ['ArrowDown','ArrowDown','ArrowUp','ArrowDown','ArrowDown','ArrowUp']){
    const expected=await page.evaluate(key=>{
      const tiles=[...document.querySelectorAll('.sp-wall-card')].sort((a,b)=>Number(a.dataset.idx)-Number(b.dataset.idx));
      const current=document.querySelector('.sp-wall-card.is-sel');
      const a=current.getBoundingClientRect(), ax=a.left+a.width/2, ay=a.top+a.height/2;
      let answer=Number(current.dataset.idx), best=Infinity;
      for(const tile of tiles){
        if(tile===current) continue;
        const b=tile.getBoundingClientRect();
        const dy=b.top+b.height/2-ay;
        const up=key==='ArrowUp';
        if(up?b.bottom>a.top+4:b.top<a.bottom-4)continue;
        const score=(up?-dy:dy)+3*Math.abs(b.left+b.width/2-ax);
        if(score<best){best=score;answer=Number(tile.dataset.idx);}
      }
      window.readCount=0;
      return answer;
    },key);
    await page.keyboard.press(key);
    const found=Number(await page.locator('.sp-wall-card.is-sel').getAttribute('data-idx'));
    assert.equal(found,expected,'rendered masonry geometry must choose the same neighbor');
    samples.push(await page.evaluate(()=>window.readCount));
  }
  assert.ok(Math.max(...samples)<70,'480 tiles: bounded reads per key, got '+samples.join(','));
  await page.setViewportSize({width:390,height:844});
  await page.waitForFunction(()=>document.querySelectorAll('.sp-wall-col').length===3);
  await page.keyboard.press('Escape');
  const expectedFirst=await page.evaluate(()=>{
    const wrap=document.querySelector('.sp-wall-wrap');
    wrap.scrollTop=980;
    const threshold=wrap.getBoundingClientRect().top+100;
    return Math.min(...[...document.querySelectorAll('.sp-wall-card')].filter(n=>n.getBoundingClientRect().bottom>threshold).map(n=>Number(n.dataset.idx)));
  });
  await page.keyboard.press('ArrowDown');
  assert.equal(Number(await page.locator('.sp-wall-card.is-sel').getAttribute('data-idx')),expectedFirst,'after resizing and scrolling, first visible tile stays in feed order');
  assert.equal(await cards.count(),480);
  await page.emulateMedia({reducedMotion: 'no-preference'});
  await page.keyboard.press('ArrowDown');
  assert.equal(await page.evaluate(() => window.galleryScrollBehavior), 'smooth');
  await page.emulateMedia({reducedMotion: 'reduce'});
  await page.locator('.sp-wall-card[data-idx="0"]').click();
  const pageThumbs = page.locator('.gx-reader-thumbs');
  await pageThumbs.getByRole('button', {name:'第 16 页'}).waitFor();
  await page.waitForFunction(() => Boolean(window.readerScrollBehavior));
  assert.equal(await page.evaluate(() => window.readerScrollBehavior), 'auto', '减少动态效果时多页缩略图条不得动画滚动');
  await pageThumbs.getByRole('button', {name:'第 16 页'}).evaluate((node) => node.click());
  await page.waitForFunction(() => document.querySelector('.gx-reader-thumbs').scrollLeft > 0);
  assert.equal(await pageThumbs.locator('.is-cur').last().getAttribute('aria-label'), '第 16 页');
  await page.emulateMedia({reducedMotion: 'no-preference'});
  await pageThumbs.getByRole('button', {name:'第 1 页'}).evaluate((node) => node.click());
  await page.waitForFunction(() => window.readerScrollBehavior === 'smooth');
  assert.deepEqual(errors, []);
  console.log('gallery keyboard geometry reads: '+samples.join(','));
} finally {await browser.close();}
