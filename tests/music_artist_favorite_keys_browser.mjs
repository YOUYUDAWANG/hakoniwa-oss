import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const base=live?'https://hakoniwa.example.com':'http://127.0.0.1:30796';
const stageModule=process.env.ARTIST_STAGE_MODULE||'/static/space/music-stage-view.js';
const playerModule=process.env.PLAYER_MODULE||'/static/views/os-music.js';
const playerName=process.env.PLAYER_EXPORT||'musicPlayer';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css"><link rel="stylesheet" href="/static/space/space.css">
<link rel="stylesheet" href="/static/space/space-music.css">
<style>body{margin:0}.hk-space-root{height:100vh}.spm-root{height:100%}</style>
<main class="hk-space-root" data-posture="music"></main><div id="toast-host" popover="manual"></div>
<script type="module">
import {createMusicStageView} from '${stageModule}';
import * as players from '${playerModule}';
const stage=createMusicStageView({});
document.querySelector('main').append(stage.root);stage.reveal();
const musicPlayer=players['${playerName}'];
window.shortcutCount=0;
musicPlayer.has=()=>true;
musicPlayer.toggle=()=>{window.shortcutCount++;};
</script>`;
const browser=await launchChromium();
try{
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:720},reducedMotion:'reduce'});
  page.setDefaultTimeout(4500);
  const errors=[],writes=[],otherWrites=[];
  const started=Promise.withResolvers(),release=Promise.withResolvers();
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url());
   if(u.origin!==base)return route.abort();
   if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/api/music/artists')return route.fulfill({json:{artists:[{id:'fixture',name:'样本歌手'}]}});
   if(u.pathname==='/api/music/artist-page/fixture')return route.fulfill({json:{artist:{name:'样本歌手',starred:false},songs:[],albums:[]}});
   if(u.pathname==='/api/music/star/fixture'&&req.method()==='POST'){
    writes.push(req.postDataJSON());
    if(writes.length===1){started.resolve();await release.promise;return route.fulfill({status:500,json:{error:'模拟失败'}});}
    return route.fulfill({json:{ok:true,starred:writes.at(-1).on}});
   }
   if(u.pathname.startsWith('/api/music/sessions/'))return route.fulfill({status:204});
   if(u.pathname.startsWith('/api/')&&req.method()==='GET')return route.fulfill({json:{songs:[],artists:[],items:[],enabled:false}});
   if(u.pathname.startsWith('/api/')){otherWrites.push(u.pathname);return route.abort();}
   if(!/^\/static\/.+\.(?:js|css)$/.test(u.pathname))return route.fulfill({status:404});
   if(live)return route.continue();
   return route.fulfill({contentType:u.pathname.endsWith('.css')?'text/css':'text/javascript',body:await readFile('hakoniwa'+u.pathname)});
  });
  await page.goto(base+'/#/space/music');
  const library=page.getByRole('button',{name:'曲库',exact:true});
  await library.click();
  await page.getByLabel('音乐导航').getByRole('button',{name:'歌手',exact:true}).click();
  await page.locator('.spm-card[title="样本歌手"]').click();
  const heart=page.locator('.spa-heart');
  await heart.press('Space');
  assert.equal(await page.evaluate(()=>window.shortcutCount),0,'space at artist favorite belongs to the button, not playback');
  await Promise.race([started.promise,page.waitForTimeout(1500).then(()=>{throw new Error('artist favorite not posted');})]);
  assert.equal(await heart.getAttribute('aria-pressed'),'false','wait for confirmed state');
  assert.equal(await heart.getAttribute('aria-disabled'),'true');
  await heart.press('Enter');
  await page.waitForTimeout(120);
  assert.deepEqual(writes,[{kind:'artist',on:true}]);
  const failed=page.waitForResponse(r=>r.url().endsWith('/api/music/star/fixture')&&r.status()===500);
  release.resolve();
  await failed;
  await page.waitForFunction(()=>document.querySelector('.spa-heart').getAttribute('aria-disabled')==='false');
  assert.equal(await heart.getAttribute('aria-pressed'),'false');
  assert.ok(await heart.evaluate(el=>el===document.activeElement));
  await heart.press('Space');
  await page.waitForFunction(()=>document.querySelector('.spa-heart').getAttribute('aria-pressed')==='true');
  assert.equal(writes.length,2);
  assert.equal(await heart.getAttribute('aria-label'),'收藏歌手');
  assert.equal(await heart.getAttribute('title'),'取消收藏歌手');
  await heart.press('Space');
  await page.waitForFunction(()=>document.querySelector('.spa-heart').getAttribute('aria-pressed')==='false');
  assert.equal(writes.at(-1).on,false);
  assert.equal(await page.evaluate(()=>window.shortcutCount),0);
  assert.deepEqual(otherWrites,[]);
  assert.deepEqual(errors,[]);
  console.log('ARTIST_STAR_NATIVE_KEYS',width);
  await page.close();
 }
}finally{await browser.close();}
