import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';
const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const base='http://127.0.0.1:30800';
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
  const external=await page.evaluateHandle(()=>{const dt=new DataTransfer();dt.setData('text/plain','plain text');return dt;});
  await rows.nth(2).dispatchEvent('dragover',{dataTransfer:external});
  assert.equal(await rows.nth(2).evaluate(el=>el.classList.contains('is-over')),false,
    'dragging other text over the queue must not show a reorder target');
  const empty=await page.evaluateHandle(()=>new DataTransfer());
  await rows.nth(2).dispatchEvent('drop',{dataTransfer:empty});
  assert.deepEqual(await order(),['a','b','c'],'a drop from outside the queue must not be treated as index zero');
  const internal=await page.evaluateHandle(()=>new DataTransfer());
  await rows.nth(0).dispatchEvent('dragstart',{dataTransfer:internal});
  await rows.nth(2).dispatchEvent('dragover',{dataTransfer:internal});
  assert.equal(await rows.nth(2).evaluate(el=>el.classList.contains('is-over')),true);
  await rows.nth(2).dispatchEvent('drop',{dataTransfer:internal});
  assert.deepEqual(await order(),['b','c','a'],'normal queue drag still moves the intended track');
  assert.equal(await page.evaluate(()=>window.player.current().id),'a','moving the current track does not reload it');
  const stale=await page.evaluateHandle(()=>new DataTransfer());
  await rows.nth(0).dispatchEvent('dragstart',{dataTransfer:stale});
  await page.evaluate(async()=>window.player.play(['x','y','z'].map(id=>({id,title:'另一曲 '+id}))));
  await page.waitForFunction(()=>document.querySelector('.spm-q strong')?.textContent.includes('另一曲 x'));
  await rows.nth(2).dispatchEvent('drop',{dataTransfer:stale});
  assert.deepEqual(await order(),['x','y','z'],'an old drag is not allowed to move a replacement queue');
  console.log('music_queue_drop_behavior OK');
} finally { await browser.close(); }
