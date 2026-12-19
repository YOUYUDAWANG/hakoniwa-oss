import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const base='http://127.0.0.1:31970';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/space/space-music.css">
<main class="hk-space-root" data-posture="music"><button id="outside">合成外部控件</button></main>
<div id="toast-host" popover="manual"></div>
<script type="module">
localStorage.setItem('hk.space.music.mode','library');
import {createMusicStageView} from '/static/space/music-stage-view.js';
const v=createMusicStageView({});
document.querySelector('main').append(v.root);v.reveal();
</script>`;
const browser=await launchChromium();
try {
  for (const width of [390,1280]){
    const page=await browser.newPage({viewport:{width,height:840}});
    page.setDefaultTimeout(5000);
    const errors=[], traffic=[];
    let release, releaseRefresh, reads=0;
    const first=new Promise(r=>{release=r;});
    const refresh=new Promise(r=>{releaseRefresh=r;});
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const req=route.request(),u=new URL(req.url());
      if(u.origin!==base){traffic.push(u.href);return route.abort();}
      if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
      if(/^\/api\/music\/sessions\/[a-f0-9-]+$/.test(u.pathname))return route.fulfill({json:{}});
      if(req.method()!=='GET'){traffic.push(req.method()+' '+u.pathname);return route.abort();}
      if(u.pathname==='/api/music'){
        const read=++reads;
        await (read===1?first:refresh);
        return route.fulfill({json:{home:{playlists:[{id:'synthetic',name:['迟到的合成歌单','已改名的合成歌单','再次改名的合成歌单'][Math.min(read-1,2)]}]}}});
      }
      if(u.pathname==='/api/music/foryou')return route.fulfill({json:null});
      if(u.pathname.startsWith('/api/'))return route.fulfill({json:{}});
      if(u.pathname.startsWith('/static/')){
        const f=path.resolve(root,u.pathname.slice('/static/'.length));
        if(f.startsWith(root)&&fs.existsSync(f)&&/\.(js|css)$/.test(f))return route.fulfill({contentType:f.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f)});
      }
      return route.fulfill({status:404});
    });
    await page.goto(base);
    const radio=page.locator('.spm-nav').getByText('电台',{exact:true}).locator('..');
    await radio.focus();
    release();
    await page.locator('.spm-nav').getByText('迟到的合成歌单',{exact:true}).waitFor();
    assert.equal(await radio.evaluate(el=>document.activeElement===el),true,'nav refresh must not drop a keyboard user to the body');
    await page.keyboard.press('Tab');
    assert.equal(await page.evaluate(()=>document.activeElement.textContent),'云端发现');
    const update=()=>page.evaluate(()=>window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed',{detail:{collection:'music_playlist'}})));
    await page.locator('.spm-nav').getByText('迟到的合成歌单',{exact:true}).locator('..').focus();
    await update();
    releaseRefresh();
    const renamed=page.locator('.spm-nav').getByText('已改名的合成歌单',{exact:true}).locator('..');
    await renamed.waitFor();
    assert.equal(await renamed.evaluate(el=>document.activeElement===el),true,'a renamed playlist keeps its focus by identity');
    const outside=page.locator('#outside');
    await outside.focus();
    await update();
    await page.locator('.spm-nav').getByText('再次改名的合成歌单',{exact:true}).waitFor();
    assert.equal(await outside.evaluate(el=>document.activeElement===el),true,'refresh must not steal focus from another control');
    assert.deepEqual(errors,[]);
    assert.deepEqual(traffic,[]);
    await page.close();
    console.log(width,'background music library updates preserve keyboard position');
  }
}finally{await browser.close();}
