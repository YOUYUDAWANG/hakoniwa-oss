import assert from 'node:assert/strict';
import fs from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';
const base='http://127.0.0.1:30795';
const root=new URL('../hakoniwa/static/',import.meta.url);
const browser=await launchChromium();
try{
  const page=await browser.newPage({viewport:{width:390,height:844}});
  page.setDefaultTimeout(5000);
  const pause=()=>{
    let start,release;
    const seen=new Promise(resolve=>{start=resolve;});
    const until=new Promise(resolve=>{release=resolve;});
    return {start,release,seen,until};
  };
  const gallery=pause(),steps=pause();
  const errors=[];
  let galleryReads=0;
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
    const u=new URL(route.request().url());
    if(u.origin!==base)return route.abort();
    if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:`<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div><script type="module">
      import {createGoalsChaptersSection} from '/static/space/goals-chapters.js';
      const section=createGoalsChaptersSection();
      document.body.append(section.root);
      await section.refresh();
    </script>`});
    if(u.pathname==='/api/c/goals')return route.fulfill({json:{items:[{id:7,title:'合成目标',area:'生活',status:'进行中'}]}});
    if(u.pathname==='/api/goals/7/steps'){steps.start();await steps.until;return route.fulfill({json:{items:[{id:11,title:'合成步骤'}]}});}
    if(u.pathname==='/api/music/song-art/gallery'){
      galleryReads++;
      if(galleryReads===1){gallery.start();await gallery.until;return route.fulfill({status:422,json:{detail:'合成读取失败'}});}
      return route.fulfill({json:{items:[{url:'/fixture.svg',thumb_url:'/thumb.svg',title:'合成画作'}]}});
    }
    if(u.pathname.startsWith('/api/'))return route.fulfill({json:{items:[]}});
    if(u.pathname==='/fixture.svg'||u.pathname==='/thumb.svg')return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="300" height="200"/>'});
    if(u.pathname.startsWith('/static/')){
      const f=new URL(u.pathname.slice('/static/'.length),root);
      if(f.href.startsWith(root.href)&&fs.existsSync(f))return route.fulfill({contentType:u.pathname.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  await page.getByRole('button',{name:/合成目标/}).click();
  await steps.seen;
  const picker=page.getByRole('button',{name:'挑一张视觉锚点'});
  await picker.click();
  await gallery.seen;
  const input=page.locator('input[type="url"]');
  await input.fill('/fixture.svg');
  const before=await input.elementHandle();
  steps.release();
  await page.getByText('合成步骤',{exact:true}).waitFor();
  assert.equal(await input.inputValue(),'/fixture.svg','loading goal steps must not erase an in-progress link');
  assert(await before.evaluate(el=>el===document.activeElement),'the text field retains its real DOM node and focus');
  await picker.click();
  await picker.click();
  await page.waitForTimeout(100);
  assert.equal(galleryReads,1,'closing and reopening while loading reuses the pending request');
  gallery.release();
  await page.getByRole('button',{name:'重试读取曲绘'}).click();
  const choice=page.getByRole('button',{name:'设为目标视觉锚点：合成画作'});
  await choice.waitFor();
  assert.equal(await choice.locator('img').getAttribute('src'),'/thumb.svg','the picker previews the thumbnail, not the large original');
  assert.equal(await input.inputValue(),'/fixture.svg');
  assert.equal(galleryReads,2);
  const stored=await page.evaluate(()=>localStorage.getItem('hk.goal.anchors.v1'));
  assert.equal(stored,null,'preview and loading never set an anchor');
  await page.getByRole('button',{name:'设为锚点',exact:true}).click();
  assert.deepEqual(await page.evaluate(()=>JSON.parse(localStorage.getItem('hk.goal.anchors.v1'))),{'7':'/fixture.svg'});
  assert((await page.getByRole('button',{name:'换视觉锚点'}).evaluate(el=>el===document.activeElement)),'focus returns to the anchor toggle');
  await page.getByRole('button',{name:'换视觉锚点'}).click();
  assert.equal(await choice.getAttribute('aria-pressed'),'true','the chosen thumbnail is marked on reopen');
  assert.deepEqual(errors,[]);
}finally{await browser.close();}
