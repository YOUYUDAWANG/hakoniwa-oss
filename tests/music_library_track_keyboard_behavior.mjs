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
  await page.getByRole('button',{name:'曲库',exact:true}).first().click({timeout:5000});
  await page.getByRole('button',{name:'歌曲',exact:true}).click({timeout:5000});
  const a=page.locator('.spm-tr[data-song-id="a"]');
  const b=page.locator('.spm-tr[data-song-id="b"]');
  await a.waitFor();
  await a.focus();await page.keyboard.press('Enter');
  await page.waitForFunction(()=>window.player.current()?.id==='a');
  await b.focus();await page.keyboard.press('Space');
  assert.equal(await page.evaluate(()=>window.player.current()?.id),'b','Space on a focused song should play that song, not toggle the old one');
  const loads=await page.evaluate(()=>window.streamAssignments);
  await a.focus();await page.keyboard.down('Space');await page.keyboard.down('Space');
  await b.focus();await page.keyboard.up('Space');
  assert.equal(await page.evaluate(()=>window.streamAssignments),loads,'moving focus before releasing Space cancels activation');
  const more=b.getByRole('button',{name:'更多操作'});
  await more.focus();await page.keyboard.press('Enter');
  await page.getByRole('menu',{name:/合成歌曲 b/}).waitFor();
  assert.equal(await page.evaluate(()=>window.streamAssignments),loads,'a nested action must not play the row');
  await page.keyboard.press('Escape');
  await page.evaluate(() => {
    window.playToggles=0;
    window.player.toggle=()=>{ window.playToggles++; };
    document.activeElement.blur();
  });
  await page.keyboard.down('Space');
  await page.keyboard.down('Space');
  await page.keyboard.down('Space');
  await page.keyboard.up('Space');
  assert.equal(await page.evaluate(()=>window.playToggles),1,'holding Space must not toggle playback repeatedly');
  await page.keyboard.press('Space');
  assert.equal(await page.evaluate(()=>window.playToggles),2,'a new press should toggle again');
  const panel=page.locator('.spm-right');
  await page.keyboard.down('q');
  await page.keyboard.down('q');
  await page.keyboard.up('q');
  assert.equal(await panel.getByRole('tab',{name:'播放列表'}).getAttribute('aria-selected'),'true','holding Q selects the queue only once');
  await page.waitForTimeout(230);
  assert.equal(await panel.evaluate(n=>n.hidden),false);
  await page.keyboard.press('q');
  await page.waitForFunction(()=>document.querySelector('.spm-right').hidden,{},{timeout:5000});
  const search=page.getByRole('searchbox',{name:'搜索曲库与全网音乐'}).first();
  await search.focus();
  await page.keyboard.press('Space');
  assert.equal(await page.evaluate(()=>window.playToggles),2,'Space in search stays with the text input');
  console.log('music_library_track_keyboard_behavior OK');
} finally { await browser.close(); }
