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
<style>body{margin:0}.hk-space-root{height:100vh}.spm-root{height:100%}.spm-page{max-height:500px;overflow:auto}</style><main class="hk-space-root" data-posture="music"></main><div id="toast-host" popover="manual"></div>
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
  page.setDefaultTimeout(5500);
  const views=[], errors=[];
  page.on('pageerror', e=>errors.push(e.message));
  let release;
  const delayed=new Promise(resolve=>{release=resolve;});
  const songs=Array.from({length:1800},(_,i)=>({id:'s'+i,title:'曲目 '+i,artist:'样本',duration:203,starred:true}));
  await page.route('**/*',async route=>{
    const u=new URL(route.request().url());
    if(u.origin!==base)return route.abort();
    if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
    if(u.pathname==='/api/music'){
      const view=u.searchParams.get('view');
      views.push(view);
      const home=view==='liked'?{starred_songs:songs}:{recent:[{id:'a',name:'最近专辑'}]};
      return route.fulfill({json:{configured:true,home}});
    }
    if(['/api/music/foryou','/api/music/radio/stations'].includes(u.pathname))await delayed;
    if(u.pathname.startsWith('/api/'))return route.fulfill({json:{}});
    if(u.pathname.startsWith('/static/')){
      const f=path.resolve(root,u.pathname.slice('/static/'.length));
      if(f.startsWith(root)&&fs.existsSync(f)&&/\.(css|js)$/.test(f))return route.fulfill({
        contentType:f.endsWith('.js')?'text/javascript':'text/css',body:fs.readFileSync(f),
      });
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  await page.getByRole('button',{name:'曲库',exact:true}).first().click();
  await page.locator('.spm-page .spm-card').first().waitFor();
  assert.deepEqual(views,['library']);
  assert.equal(await page.locator('.spm-main').evaluate(n=>getComputedStyle(n).backdropFilter),'none',
    '滚动曲库时不能整面实时模糊背景');
  await page.getByRole('button',{name:/喜欢的歌/}).first().click();
  await page.locator('.spm-page [data-song-id="s0"]').waitFor();
  release();
  const surface=page.locator('.spm-page');
  const end=surface.locator('[data-song-id="s1799"]');
  const before=await surface.evaluate(p=>p.scrollTop=p.scrollHeight-p.clientHeight);
  assert.ok(before>80000);
  await end.waitFor();
  await end.locator('.spm-t').click();
  await page.waitForFunction(()=>player.current()?.id==='s1799');
  assert.equal(await page.evaluate(()=>player.queue().length),1800);
  const refresh=page.waitForResponse(r=>r.url().endsWith("view=liked"));
  await page.evaluate(()=>window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed',{detail:{collection:'music_star'}})));
  await refresh;
  await surface.locator('[data-song-id="s1799"].is-now').waitFor();
  assert.deepEqual(views,['library','liked','liked']);
  assert.ok(Math.abs(before-await surface.evaluate(p=>p.scrollTop))<=1);
  await page.evaluate(()=>window.dispatchEvent(new CustomEvent('hk-music-star-change',{detail:{id:'s0',starred:false}})));
  await surface.evaluate(p=>p.scrollTop=0);
  await surface.locator('[data-song-id="s0"]').waitFor();
  assert.equal(await surface.locator('[data-song-id="s0"] .spm-heart').getAttribute('aria-label'),'喜欢');
  assert.ok(await surface.locator('.spm-tr[data-song-id]').count()<250);
  await page.getByRole('button',{name:'现在听',exact:true}).first().click();
  await surface.locator('.spm-continue [data-song-id="s1798"] .spm-t').click();
  await page.waitForFunction(()=>player.current()?.id==='s1798');
  assert.equal(await page.evaluate(()=>player.queue().length),1800,'接着听保留完整队列');
  await page.setViewportSize({width:390,height:844});
  await page.getByRole('button',{name:'更多分类'}).click();
  await page.locator('.spm-categories.is-expanded').waitFor();
  await page.getByRole('button',{name:'专辑',exact:true}).first().click();
  assert.equal(await page.locator('.spm-categories.is-expanded').count(),0);
  assert.deepEqual(errors,[]);
} finally { await browser.close(); }
