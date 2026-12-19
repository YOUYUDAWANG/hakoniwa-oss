import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';
const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30793';
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/static/space/space-music.css"><div id="toast-host" popover="manual"></div><script type="module">
import {songArtGalleryPage} from '/static/space/music-art-gallery.js';
document.body.append(...await songArtGalleryPage({}));
</script>`;
const item = id => ({image_id:id,title:'合成曲绘 '+id,url:'/fixture.svg'});
const browser = await launchChromium();
let releaseFailure;
const failGate = new Promise(resolve => { releaseFailure=resolve; });
const offsets = [];
try {
  const page = await browser.newPage({viewport:{width:Number(process.env.ART_GALLERY_WIDTH||390),height:844}});
  const errors=[];
  page.on('pageerror',err=>errors.push(err.message));
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if(url.origin!==base)return route.abort();
    if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
    if(url.pathname==='/fixture.svg')return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="12" height="8"/>'});
    if(url.pathname==='/api/music/song-art/gallery'){
      const offset=url.searchParams.get('offset'); offsets.push(offset);
      if(offset==='0')return route.fulfill({json:{items:Array.from({length:160},(_,i)=>item(i+1)),next_offset:160,total:163}});
      if(offsets.length===2){await failGate;return route.fulfill({status:503,json:{error:'fixture'}});}
      if(offset==='160')return route.fulfill({json:{items:[item(160),item(161),item(162),item(162)],next_offset:162,total:163}});
      return route.fulfill({json:{items:[item(162),item(163)],next_offset:162,total:163}});
    }
    if(url.pathname.startsWith('/static/')&&/[.](js|css)$/.test(url.pathname)){
      const f=path.resolve(root,url.pathname.slice('/static/'.length));
      if(f.startsWith(root)&&fs.existsSync(f))return route.fulfill({contentType:url.pathname.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const first=page.getByRole('img',{name:'合成曲绘 1',exact:true});
  await first.waitFor();
  await first.evaluate(el=>el.dataset.marker='original');
  const positions=()=>page.locator('.spm-gal-pin').evaluateAll(els=>{
    const origin=document.querySelector('.spm-gal-content').getBoundingClientRect();
    return els.slice(0,160).map(el=>{const r=el.getBoundingClientRect();return [r.x-origin.x,r.y-origin.y];});
  });
  await page.locator('.spm-gal-pin img').evaluateAll(async imgs=>await Promise.all(imgs.map(img=>{img.loading='eager';return img.decode();})));
  const before=await positions();
  const next=page.getByRole('button',{name:/展开更多/});
  await next.press('Enter');
  assert.ok(await next.evaluate(el=>el===document.activeElement),'paging does not discard keyboard focus while pending');
  await page.keyboard.press('Enter');
  releaseFailure();
  await page.waitForFunction(()=>Array.from(document.querySelectorAll('button,p')).some(el=>/读取失败|再试一次加载更多/.test(el.textContent)));
  assert.equal(await first.count(),1,'later page failing must not remove the grid');
  assert.equal(await first.getAttribute('data-marker'),'original','failure must keep original nodes, not rebuild the grid');
  assert.deepEqual(offsets,['0','160']);
  assert.ok(await page.getByRole('button',{name:'再试一次加载更多'}).evaluate(el=>el===document.activeElement));
  await page.getByRole('button',{name:'再试一次加载更多'}).press('Enter');
  await page.getByRole('img',{name:'合成曲绘 162',exact:true}).waitFor();
  assert.equal(await first.getAttribute('data-marker'),'original','success adds tiles without remounting any previous image');
  assert.equal(await page.locator('.spm-gal-pin').count(),162);
  assert.deepEqual(await positions(),before,'appending does not rebalance the first page columns');
  assert.deepEqual(offsets,['0','160','160']);
  assert.ok(await next.evaluate(el=>el===document.activeElement),'keep focus on the same active More button');
  await page.keyboard.press('Enter');
  await page.getByRole('img',{name:'合成曲绘 163',exact:true}).waitFor();
  assert.equal(await next.count(),0,'a server that repeats the current offset ends pagination');
  assert.equal(await page.locator('.spm-gal-pin').count(),163);
  assert.deepEqual(await positions(),before);
  assert.ok(await page.getByRole('img',{name:'合成曲绘 163',exact:true}).evaluate(el=>el.parentElement===document.activeElement),'last page moves focus to the first new tile, not body');
  assert.deepEqual(offsets,['0','160','160','162']);
  assert.deepEqual(errors,[]);
  console.log('music_art_gallery_more_retry OK');
} finally {await browser.close();}
