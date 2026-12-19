// Actual station tile and playback transport controls over isolated draft media.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import {once} from 'node:events';
import {launchChromium} from './_playwright_helper.mjs';
const root=path.resolve('hakoniwa/static');
const wave=Buffer.alloc(44+300*8000*2);
wave.write('RIFF');wave.writeUInt32LE(wave.length-8,4);wave.write('WAVEfmt ',8);wave.writeUInt32LE(16,16);
wave.writeUInt16LE(1,20);wave.writeUInt16LE(1,22);wave.writeUInt32LE(8000,24);wave.writeUInt32LE(16000,28);
wave.writeUInt16LE(2,32);wave.writeUInt16LE(16,34);wave.write('data',36);wave.writeUInt32LE(wave.length-44,40);
let radioResponse=null;
const server=http.createServer((req,res)=>{
 const url=new URL(req.url,'http://localhost');
 if(url.pathname==='/')return res.writeHead(200,{'Content-Type':'text/html; charset=utf-8'}).end(`<!doctype html>
 <link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/ui/components.css">
 <link rel="stylesheet" href="/static/app.css"><link rel="stylesheet" href="/static/space/space.css">
 <link rel="stylesheet" href="/static/space/space-music.css">
 <style>body{margin:0;background:#27394c;color:white}.hk-space-root{height:100vh}.spm-root{height:100%}#station{position:fixed;top:80px;right:20px;z-index:100;width:200px}</style>
 <main class="hk-space-root" data-posture="music"></main><section id="station"></section>
 <script type="module">
 import {createMusicStageView} from '/static/space/music-stage-view.js';
 import {musicPlayer,musicRadio} from '/static/views/os-music.js';
 import {buildStationGrid} from '/static/space/music-radio-view.js';
 window.player=musicPlayer;window.radio=musicRadio;musicPlayer.audio.muted=true;
 const view=createMusicStageView({});document.querySelector('main').append(view.root);view.reveal();
 document.querySelector('#station').append(buildStationGrid([{id:'draft',title:'草稿电台',kind:'theme'}]));
 </script>`);
 if(url.pathname==='/api/music/radio/next') {radioResponse=res;server.emit('radio-pending');return;}
 if(url.pathname.startsWith('/api/music/stream/')) {
  const match=/bytes=(\d+)-(\d*)/.exec(req.headers.range||'');const start=match?Number(match[1]):0;
  const end=match&&match[2]?Math.min(Number(match[2]),wave.length-1):wave.length-1;
  res.writeHead(match?206:200,{'Content-Type':'audio/wav','Accept-Ranges':'bytes','Content-Length':end-start+1,
   ...(match?{'Content-Range':`bytes ${start}-${end}/${wave.length}`}:{})});res.end(wave.subarray(start,end+1));return;
 }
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
 const page=await browser.newPage({viewport:{width:1280,height:900}});const errors=[];
 page.on('pageerror',error=>errors.push(String(error)));
 await page.addInitScript(()=>localStorage.setItem('hakoniwa.music.v1',JSON.stringify({queue:[
  {id:'manual-a',title:'草稿一',suffix:'wav',duration:300},{id:'manual-b',title:'草稿二',suffix:'wav',duration:300}],index:0,position:0,savedAt:1})));
 await page.goto(`http://127.0.0.1:${server.address().port}/#/space/music`);
 await page.getByRole('button',{name:'播放',exact:true}).filter({visible:true}).click();
 await page.waitForFunction(()=>player.meta().status==='playing');
 for(const action of ['next','pause']) {
  const incoming=once(server,'radio-pending');
  await page.getByRole('button',{name:/草稿电台/}).click({timeout:3000});await incoming;
  if(action==='next')await page.getByRole('button',{name:/下一首/}).filter({visible:true}).first().click();
  else await page.getByRole('button',{name:'暂停',exact:true}).filter({visible:true}).click();
  await page.waitForFunction(action=>player.current()?.id==='manual-b'&&player.meta().status===(action==='next'?'playing':'paused'),action);
  radioResponse.writeHead(200,{'Content-Type':'application/json'}).end(JSON.stringify({station:{id:'draft',title:'草稿电台'},songs:[{id:'obsolete',title:'过期草稿',suffix:'wav',duration:300}]}));
  await page.waitForFunction(()=>!radio.state().busy);
  assert.deepEqual(await page.evaluate(()=>({ids:player.snapshot().queue.map(s=>s.id),id:player.current().id,status:player.meta().status,active:radio.state().active})),
   {ids:['manual-a','manual-b'],id:'manual-b',status:action==='next'?'playing':'paused',active:false});
 }
 assert.deepEqual(errors,[]);
 if(process.argv[2])await page.screenshot({path:process.argv[2]});
 console.log('PASS: actual radio tile cannot override newer Next or Pause controls.');
} finally {await browser.close();server.closeAllConnections();await new Promise(resolve=>server.close(resolve));}
