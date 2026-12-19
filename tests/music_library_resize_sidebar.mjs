import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';
const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const base='http://127.0.0.1:30795';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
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
  const page=await browser.newPage({viewport:{width:1280,height:900},reducedMotion:'reduce'});
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async r=>{
    const u=new URL(r.request().url());
    if(u.origin!==base)return r.abort();
    if(u.pathname==='/')return r.fulfill({contentType:'text/html',body:html});
    if(u.pathname==='/api/music/songs')return r.fulfill({json:{songs:['a','b'].map(id=>({id,title:'合成歌曲 '+id})),total:2,next:null}});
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
  await page.getByRole('button',{name:'歌曲',exact:true}).click({timeout:5000});
  const a=page.locator('.spm-tr[data-song-id="a"]');
  const b=page.locator('.spm-tr[data-song-id="b"]');
  await a.waitFor();
  await a.focus();await page.keyboard.press('Enter');
  await page.waitForFunction(()=>window.player.current()?.id==='a');
  await b.focus();await page.keyboard.press('Space');
  assert.equal(await page.evaluate(()=>window.player.current()?.id),'b','Space on a focused song should play that song, not toggle the old one');
  const panel=page.locator('.spm-right');
  assert.equal(await panel.evaluate(n=>n.hidden),true,'the art stays unobscured until lyrics or queue is requested');
  await page.evaluate(()=>document.activeElement.blur());
  await page.setViewportSize({width:900,height:850});
  await page.waitForFunction(()=>!document.querySelector('.spm-root').hasAttribute('data-right-open'),{},{timeout:1000});
  await page.waitForFunction(()=>document.querySelector('.spm-right').hidden,{},{timeout:4000});
  assert.equal(await page.evaluate(()=>window.player.current()?.id),'b','resizing does not change playback');
  await page.setViewportSize({width:1300,height:850});
  assert.equal(await panel.evaluate(n=>n.hidden),true,'resizing never opens a panel');
  await page.keyboard.press('l');
  await panel.getByRole('tab',{name:'歌词'}).waitFor();
  await page.evaluate(()=>document.activeElement.blur());
  await page.keyboard.press('q');
  await page.setViewportSize({width:900,height:850});
  assert.equal(await panel.getByRole('tab',{name:'播放列表'}).getAttribute('aria-selected'),'true','a deliberately opened queue survives resize');
  assert.equal(await panel.evaluate(n=>getComputedStyle(n).position),'absolute','the narrow panel is an overlay, not a permanent column');
  await page.keyboard.press('q');
  await page.setViewportSize({width:1300,height:850});
  await page.waitForFunction(()=>document.querySelector('.spm-right').hidden,{},{timeout:4000});
  assert.deepEqual(errors,[]);
  console.log('music_library_resize_sidebar OK');
} finally { await browser.close(); }
