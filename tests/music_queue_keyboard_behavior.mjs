import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';
const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const base='http://127.0.0.1:30801';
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
await musicPlayer.play(['a','b','c'].map(id=>({id,title:'合成曲 '+id})));
const view=createMusicStageView({});document.querySelector('main').append(view.root);view.reveal();
</script>`;
const browser=await launchChromium();
try {
  const page=await browser.newPage({viewport:{width:1280,height:900}});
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

  await page.locator('.spm-act-queue').click({timeout:5000});
  const rows=page.locator('.spm-q');
  await rows.nth(2).waitFor();

  const order=()=>page.evaluate(()=>window.player.queue().map(song=>song.id));
  await rows.nth(1).focus();
  await rows.nth(1).getByRole('button',{name:'从播放列表移除'}).focus();
  await page.keyboard.press('Enter');
  await page.waitForFunction(()=>window.player.queue().length===2 || window.player.current()?.id==='b',{},{timeout:5000});
  assert.equal(await page.evaluate(()=>window.player.current().id),'a',
    'Enter on a nested Remove button must not play that track first');
  assert.deepEqual(await order(),['a','c']);
  await page.evaluate(async()=>window.player.play(['a','b','c'].map(id=>({id,title:'合成曲 '+id}))));
  await rows.nth(2).waitFor();
  await rows.nth(1).focus();
  await rows.nth(1).getByRole('button',{name:'从播放列表移除'}).focus();
  await page.keyboard.press('Space');
  await page.waitForFunction(()=>window.player.queue().length===2,{},{timeout:5000});
  assert.deepEqual(await order(),['a','c']);
  assert.equal(await page.evaluate(()=>window.player.current().id),'a','Space on Remove keeps its native action');
  await rows.nth(1).focus();
  await page.keyboard.press('Space');
  assert.equal(await page.evaluate(()=>window.player.current().id),'c',
    'Space on the row itself should play the focused queue track');
  console.log('music_queue_keyboard_behavior OK');
} finally { await browser.close(); }
