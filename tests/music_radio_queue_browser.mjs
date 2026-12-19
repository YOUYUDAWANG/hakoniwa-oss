// Actual radio refresh and song menu actions over isolated draft media.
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
 <main class="hk-space-root" data-posture="music"></main><section id="station"></section><button id="manual" style="position:fixed;top:10px;left:10px;z-index:200">草稿歌曲操作</button>
 <script type="module">
 import {createMusicStageView} from '/static/space/music-stage-view.js';
 import {musicPlayer,musicRadio} from '/static/views/os-music.js';
 import {buildRadioCockpitPage} from '/static/space/music-radio-view.js';
 import {openSongMenu} from '/static/space/music-parts.js';
 window.player=musicPlayer;window.radio=musicRadio;musicPlayer.audio.muted=true;
 const view=createMusicStageView({});document.querySelector('main').append(view.root);view.reveal();
 const render=async()=>document.querySelector('#station').replaceChildren(...await buildRadioCockpitPage({rerender:render,openQueue:()=>{},setAvoid:()=>{}}));
 document.querySelector('#station').style.cssText='position:relative;width:min(800px, 100%);z-index:100';
 document.querySelector('main').style.display='none';
 await render();
 const manual=document.querySelector('#manual');
 manual.onclick=()=>openSongMenu(manual,{id:'manual-choice',title:'手选草稿',suffix:'wav',duration:300,radioStation:'draft'});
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
 for(const width of [390,1280]) {
 const page=await browser.newPage({viewport:{width,height:900}});const errors=[];
 page.setDefaultTimeout(4500);
 page.on('pageerror',error=>errors.push(String(error)));
 await page.addInitScript(()=>localStorage.setItem('hakoniwa.music.v1',JSON.stringify({queue:Array.from({length:7},(_,i)=>
  ({id:'draft-'+i,title:'电台草稿'+i,suffix:'wav',duration:300,radioStation:'draft'})),index:0,position:0,savedAt:1})));
 await page.goto(`http://127.0.0.1:${server.address().port}/#/space/music`);
 await page.getByRole('button',{name:'继续听',exact:true}).click();
 await page.waitForFunction(()=>player.meta().status==='playing');
 const incoming=once(server,'radio-pending');
 await page.getByRole('button',{name:'换一批队列',exact:true}).click();await incoming;
 await page.getByRole('button',{name:'草稿歌曲操作',exact:true}).click();
 await page.getByRole('menuitem',{name:'下一首播放',exact:true}).click();
 await page.waitForFunction(()=>player.snapshot().queue[1]?.id==='manual-choice');
 radioResponse.writeHead(200,{'Content-Type':'application/json'}).end(JSON.stringify({songs:[
  {id:'fresh',title:'新电台草稿',suffix:'wav',duration:300,radioStation:'draft'},
  {id:'remove-only',title:'待移除草稿',artist:'草稿歌手',suffix:'wav',duration:300,radioStation:'draft'}
 ]}));
 await page.waitForFunction(()=>!radio.state().busy);
 assert.deepEqual(await page.evaluate(()=>player.snapshot().queue.map(s=>s.id)),['draft-0','manual-choice','fresh','remove-only']);
 assert.equal(await page.evaluate(()=>player.meta().status),'playing');
 assert.equal(await page.evaluate(()=>player.current().id),'draft-0');
 const row=page.locator('.spm-radio-up[data-song-id="remove-only"]');
 const remove=row.getByRole('button',{name:'从接下来移除 待移除草稿 · 草稿歌手'});
 const play=row.getByRole('button',{name:'播放 待移除草稿 · 草稿歌手'});
 assert.equal(await play.evaluate(el=>el.tagName),'BUTTON');
 assert.equal(await remove.evaluate(el=>el.parentElement===el.previousElementSibling.parentElement),true);
 const target=await remove.boundingBox();
 if(width<720) {
  assert(target.width>=44 && target.height>=44);
  assert.ok(await play.getByText('草稿歌手').isVisible());
 }
 if(process.argv[2]) await page.screenshot({path:process.argv[2]+'.'+width+'.png'});
 await remove.press('Space');
 await row.waitFor({state:'detached'});
 assert.equal(await page.evaluate(()=>player.current().id),'draft-0','removing a row by keyboard must not play it');
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
 await page.getByRole('button',{name:'播放 手选草稿'}).press('Enter');
 await page.waitForFunction(()=>player.current()?.id==='manual-choice'&&player.meta().status==='playing',null,{timeout:4500});
 assert.deepEqual(errors,[]);
 console.log('RADIO_QUEUE_KEYBOARD',width);
 await page.close();
 }
} finally {await browser.close();server.closeAllConnections();await new Promise(resolve=>server.close(resolve));}
