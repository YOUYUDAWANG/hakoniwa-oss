// Radio queue keyboard dispatch inside the mounted Music Stage.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import {launchChromium} from './_playwright_helper.mjs';
const root=path.resolve('hakoniwa/static');
const server=http.createServer((req,res)=>{
 const url=new URL(req.url,'http://localhost');
 if(url.pathname==='/')return res.writeHead(200,{'Content-Type':'text/html; charset=utf-8'}).end(`<!doctype html>
 <link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/ui/components.css">
 <link rel="stylesheet" href="/static/app.css"><link rel="stylesheet" href="/static/space/space.css">
 <link rel="stylesheet" href="/static/space/space-music.css">
 <style>body{margin:0;background:#27394c;color:white}.hk-space-root{height:100vh}.spm-root{height:100%}</style>
 <main class="hk-space-root" data-posture="music"></main>
 <script type="module">
 import {createMusicStageView} from '/static/space/music-stage-view.js';
 import {musicPlayer} from '/static/views/os-music.js';
 const stage=createMusicStageView({});
 document.querySelector('main').append(stage.root); stage.reveal();
 musicPlayer.audio.muted=true; window.player=musicPlayer;
 </script>`);
 if(url.pathname.startsWith('/api/'))return res.writeHead(200,{'Content-Type':'application/json'}).end(JSON.stringify({commands:[],lines:[],songs:[],albums:[],artists:[],items:[],enabled:false}));
 const relative=url.pathname.replace(/^\/static\//,'');const file=path.resolve(root,relative);
 if(!file.startsWith(root+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile())return res.writeHead(404).end();
 const overridden=process.env.HAKONIWA_TEST_STATIC_OVERRIDE_DIR&&path.resolve(process.env.HAKONIWA_TEST_STATIC_OVERRIDE_DIR,relative);
 const source=overridden&&fs.existsSync(overridden)?overridden:file;
 res.writeHead(200,{'Content-Type':file.endsWith('.js')?'text/javascript':file.endsWith('.css')?'text/css':'application/octet-stream'});fs.createReadStream(source).pipe(res);
});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const browser=await launchChromium();
try {
 for(const width of [390,1280]) {
  const page=await browser.newPage({viewport:{width,height:840}});
  const errors=[];page.setDefaultTimeout(4500);page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>localStorage.setItem('hakoniwa.music.v1',JSON.stringify({queue:Array.from({length:8},(_,i)=>
   ({id:'draft-'+i,title:'电台草稿'+i,suffix:'wav',duration:300,radioStation:'draft'})),index:0,position:0,savedAt:1})));
  await page.goto(`http://127.0.0.1:${server.address().port}/#/space/music`);
  const library=page.getByRole('button',{name:'曲库',exact:true});
  if(await library.isVisible()) await library.click();
  await page.getByLabel('音乐导航').getByRole('button',{name:'电台',exact:true}).click();
  const row=page.locator('.spm-radio-up[data-song-id="draft-2"]');
  const before=await page.evaluate(()=>player.meta().status);
  await row.getByRole('button',{name:'从接下来移除 电台草稿2',exact:true}).press('Space');
  await page.waitForFunction(()=>!player.snapshot().queue.some(s=>s.id==='draft-2'));
  assert.equal(await page.evaluate(()=>player.meta().status),before,'Space on a radio row must not toggle the global player');
  assert.equal(await page.evaluate(()=>player.current().id),'draft-0','the global playback toggle did not choose a track');
  assert.deepEqual(errors,[]);
  console.log('RADIO_NATIVE_SPACE_FULL_STAGE',width);
  await page.close();
 }
}finally {await browser.close();server.closeAllConnections();await new Promise(r=>server.close(r));}
