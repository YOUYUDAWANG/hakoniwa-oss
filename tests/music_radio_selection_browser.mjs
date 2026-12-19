// Actual radio dislike and refresh actions over isolated draft media.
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
let radioResponse=null,feedbackResponse=null;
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
 import {buildRadioCockpitPage} from '/static/space/music-radio-view.js';
 window.player=musicPlayer;window.radio=musicRadio;musicPlayer.audio.muted=true;
 const view=createMusicStageView({});document.querySelector('main').append(view.root);view.reveal();
 const render=async()=>{document.querySelector('#station').replaceChildren(...await buildRadioCockpitPage({rerender:render,openQueue:()=>{},setAvoid:()=>{}}));window.renderCount=(window.renderCount||0)+1;};
 document.querySelector('#station').style.cssText='position:relative;width:800px;z-index:100';
 document.querySelector('main').style.display='none';
 window.renderRadio=render;
 await render();
 </script>`);
 if(url.pathname==='/api/music/radio/feedback') {feedbackResponse=res;server.emit('feedback-pending');return;}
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
 await page.addInitScript(()=>localStorage.setItem('hakoniwa.music.v1',JSON.stringify({queue:Array.from({length:7},(_,i)=>
  ({id:'draft-'+i,title:'电台草稿'+i,suffix:'wav',duration:300,radioStation:'personal',radioTag:'YouTube Music'})),index:0,position:0,savedAt:1})));
 await page.goto(`http://127.0.0.1:${server.address().port}/#/space/music`);
 await page.getByRole('button',{name:'继续听',exact:true}).click();
 await page.waitForFunction(()=>player.meta().status==='playing');
 const feedback=once(server,'feedback-pending');
 await page.getByRole('button',{name:'不喜欢 · 立刻换路数',exact:true}).click();await feedback;
 const incoming=once(server,'radio-pending');
 await page.getByRole('button',{name:'换一批队列',exact:true}).click();await incoming;
 radioResponse.writeHead(200,{'Content-Type':'application/json'}).end(JSON.stringify({songs:Array.from({length:7},(_,i)=>({id:'fresh-'+i,title:'新电台草稿'+i,suffix:'wav',duration:300,radioStation:'personal',radioTag:i===0?'箱庭混合':'YouTube Music'}))}));
 await page.waitForFunction(()=>!radio.state().busy&&player.snapshot().queue.some(s=>s.id==='fresh-0'));
 const rendersBeforeFeedback=await page.evaluate(()=>window.renderCount);
 feedbackResponse.writeHead(200,{'Content-Type':'application/json'}).end(JSON.stringify({songs:[{id:'obsolete-feedback',title:'过期反馈草稿',suffix:'wav',duration:300,radioStation:'draft'}]}));
 // The real button handler rerenders only after processing its feedback result.
 await page.waitForFunction(before=>window.renderCount>before,rendersBeforeFeedback);
 assert.equal(await page.evaluate(()=>player.snapshot().queue.some(s=>s.id==='obsolete-feedback')),false);
 assert.ok(await page.evaluate(()=>player.snapshot().queue.some(s=>s.id==='fresh-0')));
 assert.equal(await page.evaluate(()=>player.current().id),'draft-1');
 assert.equal(await page.evaluate(()=>player.meta().status),'playing');
 const source=page.locator('.spm-cockpit-kicker em');
 assert.equal(await source.textContent(),'YouTube Music');
 await page.evaluate(async()=>{await player.next();await window.renderRadio();});
 assert.equal(await source.textContent(),'箱庭混合');
 await page.evaluate(async()=>{await player.next();await window.renderRadio();});
 assert.equal(await source.textContent(),'YouTube Music');
 assert.deepEqual(errors,[]);
 if(process.argv[2])await page.screenshot({path:process.argv[2]});
 console.log('PASS: actual newer radio refresh cannot be undone by delayed dislike feedback.');
} finally {await browser.close();server.closeAllConnections();await new Promise(resolve=>server.close(resolve));}
