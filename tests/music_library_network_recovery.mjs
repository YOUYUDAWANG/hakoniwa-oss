import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';
const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const base='http://127.0.0.1:30795';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/space/space.css">
<link rel="stylesheet" href="/static/space/space-music.css">
<main class="hk-space-root" data-posture="music"></main><div id="toast-host" popover="manual"></div>
<script>
HTMLMediaElement.prototype.play=function(){return Promise.resolve();};
Object.defineProperty(HTMLMediaElement.prototype,'src',{set(value){window.streamAssignments=(window.streamAssignments||0)+1;}});
</script><script type="module">
import {createMusicStageView} from '/static/space/music-stage-view.js';
import {musicPlayer} from '/static/views/os-music.js';
window.player=musicPlayer;
const view=createMusicStageView({});document.querySelector('main').append(view.root);view.reveal();
</script>`;
const browser=await launchChromium();
try {
  for (const {kind, label, field, next: cursor, more} of [
    {kind:'songs', label:'歌曲', field:'songs', next:100, more:'再往下'},
    {kind:'albums', label:'专辑', field:'albums', next:48, more:'再来一些'},
  ]) {
    const page=await browser.newPage({viewport:{width:1280,height:900}});
    page.setDefaultTimeout(5000);
    const faults=[], requests=[];
    page.on('pageerror', error => faults.push(error.message));
    await page.route('**/*',async r=>{
      const u=new URL(r.request().url());
      if(u.origin!==base)return r.abort();
      if(u.pathname==='/')return r.fulfill({contentType:'text/html',body:html});
      if(u.pathname===`/api/music/${kind}`){
        const offset=Number(u.searchParams.get('offset'));
        requests.push({offset, seed:u.searchParams.get('seed')});
        const hits=requests.filter(x=>x.offset===offset).length;
        if(hits===1)return r.fulfill({status:503,json:{error:'synthetic outage'}});
        const n=offset===0 ? cursor : 2;
        return r.fulfill({json:{[field]:Array.from({length:n},(_,i)=>({id:`dot-${offset}-${i}`,title:`样例 ${offset}-${i}`,name:`样例 ${offset}-${i}`})),total:cursor+2,next:offset===0?cursor:null}});
      }
      if(u.pathname.startsWith('/api/'))return r.fulfill({json:{}});
      if(u.pathname.startsWith('/static/')){
        const f=path.resolve(root,u.pathname.slice('/static/'.length));
        if(f.startsWith(root)&&fs.existsSync(f)&&/\.(css|js)$/.test(f))return r.fulfill({
          contentType:f.endsWith('.js')?'text/javascript':'text/css',body:fs.readFileSync(f,'utf8'),
        });
      }
      return r.fulfill({status:404});
    });
    await page.goto(base);
    await page.getByRole('button',{name:'曲库',exact:true}).first().click({timeout:5000});
    await page.getByRole('button',{name:label,exact:true}).first().click({timeout:5000});
    await page.waitForTimeout(550); // Give the real IntersectionObserver a chance to fire.
    assert.deepEqual(requests.map(x=>x.offset),[0],`${kind}: failed first page must not auto-retry`);
    const retry=page.getByRole('button',{name:'重试',exact:true});
    await retry.focus();
    await page.keyboard.press('Enter');
    const moreButton=page.getByRole('button',{name:more,exact:true});
    await moreButton.waitFor();
    assert.ok(await moreButton.evaluate(n=>document.activeElement===n),`${kind}: retry should keep keyboard focus`);
    if(kind==='albums'){
      await page.locator('.spm-shelf .spm-card').first().click();
      await page.getByRole('heading',{name:'未命名专辑',exact:true}).waitFor();
      await page.getByRole('button',{name:'返回',exact:true}).last().click();
      await moreButton.waitFor();
      assert.equal(await page.locator('.spm-shelf .spm-card').count(),cursor,'back restores existing cards');
      await moreButton.evaluate(n=>n.focus({preventScroll:true}));
    }
    await page.keyboard.press('Enter');
    await retry.waitFor();
    const selector=kind==='songs'?'.spm-tr[data-song-id]':'.spm-shelf .spm-card';
    assert.equal(await page.locator(selector).count(),cursor);
    await page.setViewportSize({width:390,height:844});
    assert.equal(await page.locator(selector).count(),cursor, 'resize should not replace the existing page');
    assert.ok(await retry.evaluate(n=>document.activeElement===n),`${kind}: failure should keep keyboard focus`);
    await page.waitForTimeout(400);
    assert.deepEqual(requests.map(x=>x.offset),[0,0,cursor],`${kind}: next page remains paused`);
    await page.keyboard.press('Enter');
    if(kind==='songs'){
      // The previous page may have left the render window. Both retried rows must be reachable.
      await page.getByRole('status').last().waitFor();
      await page.locator('.spm-page').evaluate(p=>p.scrollTop=p.scrollHeight);
      await page.locator('[data-song-id="dot-100-1"]').waitFor();
      assert.equal(await page.locator('[data-song-id="dot-100-0"]').count(),1);
    }else{
      await page.waitForFunction(([q,n])=>document.querySelectorAll(q).length===n,[selector,cursor+2]);
    }
    assert.deepEqual(requests.map(x=>x.offset),[0,0,cursor,cursor]);
    if(kind==='songs')assert.equal(new Set(requests.map(x=>x.seed)).size,1,'same random seed after retry');
    assert.equal(await page.evaluate(()=>document.activeElement?.getAttribute('role')),'status');
    assert.equal(await moreButton.count(),0,'no residual load button on the final page');
    assert.deepEqual(faults,[]);
    await page.close();
    console.log(kind+' recovery verified');
  }
} finally { await browser.close(); }
