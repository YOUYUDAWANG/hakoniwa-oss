import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';
import { createServer } from 'node:http';
import { createRequire } from 'node:module';
import path from 'node:path';
const STATIC = process.env.CINEMA_STATIC || fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const entry = process.env.CINEMA_DIST_MODULE || '/static/space/cinema-view.js';
const ready = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/space/space-cinema.css"><script type="module">
import {createCinemaView} from '${entry}';
window.fixture = { cinema: createCinemaView() };
const root=document.createElement('main');root.className='hk-space-root';document.body.append(root);root.append(window.fixture.cinema.root);
</script><body><div id="toast-host" popover="manual"></div></body>`;
// Produce the local media fixture without loading the user's library or adding a binary to Git.
const film = execFileSync(process.env.FFMPEG || 'ffmpeg', [
  '-nostdin', '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=c=navy:s=256x144:r=10',
  '-t', '24', '-c:v', 'libvpx-vp9', '-b:v', '70k', '-f', 'webm', 'pipe:1',
]);
const mime = {'.js':'text/javascript','.css':'text/css'};
const pending=[], calls=[]; let saved=0;
function media(req,res,buf,type) {
  const m=/^bytes=(\d+)-(\d*)$/.exec(req.headers.range || '');
  res.setHeader('Content-Type',type);res.setHeader('Accept-Ranges','bytes');
  if(m){
    const from=+m[1], to=Math.min(m[2]?+m[2]:buf.length-1,buf.length-1);
    if(from>to){res.writeHead(416,{'Content-Range':`bytes */${buf.length}`});return res.end();}
    res.writeHead(206,{'Content-Range':`bytes ${from}-${to}/${buf.length}`,'Content-Length':to-from+1});
    return res.end(buf.subarray(from,to+1));
  }
  res.setHeader('Content-Length',buf.length);return res.end(buf);
}
const server=createServer((req,res)=>{
  const p=new URL(req.url,'http://localhost').pathname;
  const json=(d,count=200)=>{res.writeHead(count,{'Content-Type':'application/json'});res.end(JSON.stringify(d));};
  if(p==='/'){res.writeHead(200,{'Content-Type':'text/html'});return res.end(ready);}
  if(p==='/favicon.ico'){res.writeHead(204);return res.end();}
  if(p.startsWith('/static/')){
    try{const data=readFileSync(path.join(STATIC,p.slice(8)));res.setHeader('Content-Type',mime[path.extname(p)]||'application/octet-stream');return res.end(data);}
    catch{res.writeHead(404);return res.end();}
  }
  if(p==='/api/space/stream'){res.writeHead(204);return res.end();}
  if(p.startsWith('/api/music/cover/')){res.writeHead(204);return res.end();}
  if(p.startsWith('/api/cinema/sub/')){
    res.setHeader('content-type','text/vtt; charset=utf-8');return res.end('WEBVTT\n\n00:00:04.000 --> 00:00:06.000\n这是合成字幕。\n');
  }
  if(p==='/api/cinema/prefs/show'&&req.method==='POST'){
    let raw='';req.on('data',chunk=>raw+=chunk);return req.on('end',()=>{
      const payload=JSON.parse(raw);calls.push(payload);
      pending.push(ok=>{if(ok){saved=payload.sub_offset;return json({ok:true});}
      return json({error:'fixture_unavailable'},503);});
    });
  }
  if(p.startsWith('/api/cinema/stream/'))return media(req,res,film,'video/webm');
  if(p.startsWith('/api/cinema/play/')){
    const id=p.split('/').at(-1);
    const answer=()=>id==='broken'?json({detail:'fixture failure'},503):json({id,label:`合成片 ${id}`,series_name:'合成电影',series_id:'show',subtitles:[{index:0,label:'合成字幕',lang:'zh'}],source:'synthetic',start:0,duration:24,container:'webm',playable:true,...(id==='one'?{next:{id:'two'}}:{})});
    return answer();
  }
  return json({ok:true,logged_in:true,owner:true});
});
await new Promise(r=>server.listen(0,'127.0.0.1',r));
const root=`http://127.0.0.1:${server.address().port}`;


const old=process.env.EXPECT_BUG==='1';
const browser=process.env.WEBKIT_PATH
  ? await createRequire(import.meta.url)('playwright').webkit.launch({ executablePath: process.env.WEBKIT_PATH })
  : await launchChromium({ args: ['--no-sandbox', '--autoplay-policy=no-user-gesture-required'] });
try {
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:820},reducedMotion:'reduce'});
  const errors=[];page.on('pageerror',e=>errors.push(e.message));page.setDefaultTimeout(7000);calls.length=0;saved=0;
  await page.route('**/*',r=>new URL(r.request().url()).origin===root?r.continue():r.abort());
  await page.addInitScript(()=>{
   const nativePlay=HTMLMediaElement.prototype.play;
   HTMLMediaElement.prototype.play=function(){this.muted=true;return nativePlay.call(this);};
  });
  await page.goto(root);await page.waitForFunction(()=>window.fixture);
  await page.evaluate(()=>window.fixture.cinema.command('open',{id:'one'}));
  await page.waitForFunction(()=>document.querySelector('.sp-cin-video')?.textTracks[0]?.cues?.length);
  const cue=()=>page.evaluate(()=>document.querySelector('.sp-cin-video').textTracks[0].cues[0].startTime);
  assert.equal(await cue(),4);
  const subtitles=page.getByRole('button',{name:'字幕设置',exact:true});
  await subtitles.click();
  const half=page.getByRole('button',{name:'+0.5s',exact:true});
  const label=page.locator('.sp-cin-sec-label').filter({hasText:'时间轴校准'});
  const waitN=async n=>{for(let i=0;i<100&&pending.length<n;i++)await new Promise(r=>setTimeout(r,15));assert.equal(pending.length,n);};
  const settle=async (i,ok)=>{
    const got=page.waitForResponse(r=>r.url().endsWith('/api/cinema/prefs/show')&&r.status()===(ok?200:503));
    pending.splice(i,1)[0](ok);await got;
    await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  };
  await half.focus();await page.keyboard.press('Enter');await waitN(1);
  await half.focus();await page.keyboard.press('Enter');
  assert.equal(await cue(),5);assert((await label.textContent()).includes('+1.0s'));
  if(old){
   await waitN(2);await settle(1,true);await settle(0,false);
   assert.equal(await cue(),4);assert((await label.textContent()).includes('+0.0s'));assert.equal(saved,1);
  }else{
   assert.equal(calls.length,1);await settle(0,false);await waitN(1);
   assert.equal(await cue(),5);await settle(0,true);
   assert.equal(await cue(),5);assert((await label.textContent()).includes('+1.0s'));assert.equal(saved,1);
   assert(await half.evaluate(e=>e===document.activeElement));
   // The next two failures leave the last confirmed +1.0 s, not an optimistic midpoint.
   await page.keyboard.press('Enter');await waitN(1);await page.keyboard.press('Enter');await settle(0,false);await waitN(1);await settle(0,false);
   assert.equal(await cue(),5);assert((await label.textContent()).includes('+1.0s'));
   assert.equal(await page.evaluate(()=>localStorage.getItem('hk.cinema.subOffset.one')),'1');
   assert(await half.evaluate(e=>e===document.activeElement));
  }
  const actualCue=await cue();
  if(!old){
    await page.keyboard.press('Enter');await waitN(1);
    await page.evaluate(()=>window.fixture.cinema.command('open',{id:'two'}));
    await page.waitForFunction(()=>document.querySelector('.sp-cin-video')?.src.includes('/two/')&&document.querySelector('.sp-cin-video')?.textTracks[0]?.cues?.length);
    await settle(0,false);
    assert.equal(await cue(),4,'late failure from the first episode cannot change the second');
    assert.equal(await page.evaluate(()=>localStorage.getItem('hk.cinema.subOffset.one')),'1');
  }
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({width,old,originalCue:4,serverOffset:saved,actualCue,verifiedEpisodeIsolation:!old,writes:calls.map(x=>x.sub_offset)}));
  await page.evaluate(()=>window.fixture.cinema.command('close'));await page.close();
 }
}finally{for(const release of pending.splice(0))release(false);await browser.close();await new Promise(r=>server.close(r));}
