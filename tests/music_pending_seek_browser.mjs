// Real music page controls and HTMLAudioElement; only API data/audio are fixtures.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import {once} from 'node:events';
import path from 'node:path';
import {launchChromium} from './_playwright_helper.mjs';
const root=path.resolve('hakoniwa/static');
const audioFixture=process.env.HAKONIWA_TEST_AUDIO_FIXTURE;
const wave=audioFixture?fs.readFileSync(audioFixture):Buffer.alloc(44+300*8000*2);
if(!audioFixture){
wave.write('RIFF');wave.writeUInt32LE(wave.length-8,4);wave.write('WAVEfmt ',8);wave.writeUInt32LE(16,16);wave.writeUInt16LE(1,20);wave.writeUInt16LE(1,22);wave.writeUInt32LE(8000,24);wave.writeUInt32LE(16000,28);wave.writeUInt16LE(2,32);wave.writeUInt16LE(16,34);wave.write('data',36);wave.writeUInt32LE(wave.length-44,40);
}
let released=false,recoveryReady=false,recoveryHits=0,continueFixture=false,continueResponse=null; const pending=[];
let holdDuration=false;const durationResponses=new Map(),durationClosed=[];
function audio(req,res){
 const m=/bytes=(\d+)-(\d*)/.exec(req.headers.range||'');const start=m?Number(m[1]):0,end=m&&m[2]?Math.min(Number(m[2]),wave.length-1):wave.length-1;
 res.writeHead(m?206:200,{'Content-Type':audioFixture?(audioFixture.endsWith('.webm')?'audio/webm':'audio/mp4'):'audio/wav','Accept-Ranges':'bytes','Content-Length':end-start+1,...(m?{'Content-Range':`bytes ${start}-${end}/${wave.length}`}:{})});res.end(wave.subarray(start,end+1));
}
const server=http.createServer((req,res)=>{
 const u=new URL(req.url,'http://localhost');
 if(u.pathname==='/seed')return res.writeHead(200,{'Content-Type':'text/html'}).end('<!doctype html>');
 if(u.pathname==='/')return res.writeHead(200,{'Content-Type':'text/html'}).end(`<!doctype html><link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/ui/components.css"><link rel="stylesheet" href="/static/app.css"><link rel="stylesheet" href="/static/space/space.css"><link rel="stylesheet" href="/static/space/space-music.css"><link rel="stylesheet" href="/static/space/space-clear.css"><style>body{margin:0;background:#27394c;color:white}.hk-space-root{height:100vh}.spm-root{height:100%}</style><div id="toast-host" popover="manual" class="toast-pop" aria-live="polite"></div><main class="hk-space-root" data-posture="music"></main><script type="module">import {createMusicStageView} from '/static/space/music-stage-view.js';import {musicPlayer} from '/static/views/os-music.js';window.player=musicPlayer;musicPlayer.audio.muted=true;const v=createMusicStageView({});document.querySelector('main').append(v.root);v.reveal();</script>`);
 if(u.pathname.endsWith('/stream/recover')){recoveryHits++;if(recoveryReady)audio(req,res);else res.writeHead(503).end();return;}
 if(u.pathname.startsWith('/api/music/stream/')){if(released && !u.pathname.endsWith('/stall'))audio(req,res);else pending.push([req,res]);return;}
 if(u.pathname==='/api/music/continue' && continueFixture){continueResponse=res;server.emit('continuation');return;}
 if(holdDuration && u.pathname.endsWith('/source-duration')) {
  const id=decodeURIComponent(u.pathname.split('/')[4]);durationResponses.set(id,res);
  res.on('close',()=>{if(!res.writableEnded){durationClosed.push(id);durationResponses.delete(id);}});return;
 }
 if(u.pathname.startsWith('/api/'))return res.writeHead(200,{'Content-Type':'application/json'}).end(JSON.stringify({commands:[],lines:[],songs:[],albums:[],artists:[],items:[],enabled:false}));
 const file=path.resolve(root,'.'+u.pathname.replace(/^\/static(?=\/)/,''));
 if(!file.startsWith(root+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile())return res.writeHead(404).end();
 res.writeHead(200,{'Content-Type':file.endsWith('.js')?'text/javascript':file.endsWith('.css')?'text/css':'application/octet-stream'});fs.createReadStream(file).pipe(res);
});
await new Promise(r=>server.listen(0,'127.0.0.1',r));
let browser;
try{
 browser=await launchChromium();const page=await browser.newPage({viewport:{width:1280,height:900}});const errors=[];page.on('pageerror',e=>errors.push(String(e)));
 await page.addInitScript(()=>localStorage.setItem('hakoniwa.music.v1',JSON.stringify({queue:[{id:'fixture',title:'断点验收',duration:300,suffix:'wav'}],index:0,position:60,savedAt:1})));
 await page.goto(`http://127.0.0.1:${server.address().port}/#/space/music`,{waitUntil:'domcontentloaded'});
 const slider=page.locator('input[aria-label="播放进度"]:visible').first();await slider.waitFor();
 assert.equal(await page.evaluate(()=>player.audio.readyState),0);
 await slider.press('Home');
 for(let i=0;i<10;i++)await slider.press('ArrowRight');
 const wanted=await slider.inputValue();assert.equal(wanted,'10');
 released=true;for(const args of pending)audio(...args);
 await page.waitForFunction(()=>player.audio.readyState>=1 && Math.abs(player.audio.currentTime-3)<0.1);
 assert.ok(Math.abs(await page.evaluate(()=>player.time())-3)<0.1);
 await slider.press('Home');await page.evaluate(()=>player.flushSave());
 assert.equal(await page.evaluate(()=>JSON.parse(localStorage.getItem('hakoniwa.music.v1')).position),0);
 fs.mkdirSync('artifacts',{recursive:true});await page.screenshot({path:'artifacts/pending-seek-browser.png'});
 assert.deepEqual(errors,[]);
 console.log('PASS: actual music page keyboard seek before metadata survives load (saved 60s → selected 3s), Home persists 0s; real HTMLAudioElement, no page errors.');
 // A held slider belongs to the song where it started, even after a media-key Next.
 const box = await slider.boundingBox();
 assert.ok(box);
 await page.mouse.move(box.x + box.width * .65, box.y + box.height / 2);
 await page.mouse.down();
 assert.ok(Number(await slider.inputValue()) > 500, 'drag previews a later position on the old song');
 await page.evaluate(async () => {
   await player.command('enqueue', {song:{id:'new-drag-fixture',title:'拖动中切歌',duration:300,suffix:'wav'}});
   await player.next();
 });
 await page.waitForFunction(() => player.current()?.id === 'new-drag-fixture' && player.audio.readyState >= 1);
 await page.mouse.up();
 assert.ok(await page.evaluate(() => player.time() < 5), 'a delayed mouse release cannot seek the new song');
 await page.evaluate(async () => player.play([{id:'fixture',title:'断点验收',duration:300,suffix:'wav'}]));
 if (process.argv.includes('--seek-owner-only')) {
   console.log('PASS: held progress slider cannot seek the next track');
 } else {
 if(!process.argv.includes('--recovery-only')){
 await page.evaluate(()=>player.command('enqueue',{song:{id:'stall',title:'超时验收',duration:300,suffix:'wav'}}));
 await page.getByRole('button',{name:'下一首',exact:true}).filter({visible:true}).click();
 await page.waitForFunction(()=>player.meta().status==='loading');
 assert.equal(await page.evaluate(()=>{player.audio.dispatchEvent(new Event('playing'));return player.meta().status;}),'loading');
 await page.locator('input[aria-label="音量"]:visible').first().press('Home');
 await page.getByRole('button',{name:'循环：关',exact:true}).filter({visible:true}).click();
 await page.waitForFunction(()=>player.meta().status==='error',null,{timeout:15000});
 assert.equal(await page.evaluate(()=>player.audio.paused),true);
 await page.getByRole('button',{name:'播放',exact:true}).filter({visible:true}).waitFor();
 await page.screenshot({path:'artifacts/play-timeout-browser.png'});
 assert.deepEqual(errors,[]);
 console.log('PASS: actual Next → volume + repeat while network stalls → 12s playback timeout restores the Play button, pauses media; no endless loading.');
 }
 await page.evaluate(()=>player.command('enqueue',{song:{id:'recover',title:'失败后恢复验收',duration:300,suffix:'wav'}}));
 await page.getByRole('button',{name:'下一首',exact:true}).filter({visible:true}).click();
 await page.waitForFunction(()=>player.meta().status==='error');
 const failedHits=recoveryHits;assert.ok(failedHits>0);recoveryReady=true;
 await page.getByRole('button',{name:'播放',exact:true}).filter({visible:true}).click();
 await page.waitForFunction(()=>player.meta().status==='playing' && player.audio.currentTime>0,null,{timeout:3000});
 await page.waitForFunction(()=>player.audio.readyState>=3);
 assert.equal(await page.evaluate(()=>{player.audio.dispatchEvent(new Event('waiting'));return player.meta().status;}),'playing');
 assert.ok(recoveryHits>failedHits);assert.equal(await page.evaluate(()=>player.current().id),'recover');
 await page.screenshot({path:'artifacts/play-recovery-browser.png'});
 assert.deepEqual(errors,[]);
 console.log('PASS: actual Next gets HTTP 503; ordinary Play refetches and real audio advances. Controlled late waiting/playing events respect current native readyState.');
 continueFixture=true;
 await page.evaluate(async()=>{await player.command('play',{songs:[{id:'last-fixture',title:'续播等待验收',duration:300,suffix:'wav'}]});await player.command('repeat',{mode:'off'});});
 await page.waitForFunction(()=>player.meta().status==='playing');
 await page.getByRole('button',{name:'下一首',exact:true}).filter({visible:true}).click();
 await page.waitForFunction(()=>player.meta().extending===true);
 await page.locator('input[aria-label="音量"]:visible').first().press('ArrowRight');
 assert.ok(continueResponse,'continuation request must be pending');
 continueFixture=false;
 continueResponse.writeHead(200,{'Content-Type':'application/json'}).end(JSON.stringify({on:true,songs:[{id:'continued-fixture',title:'续播成功',duration:300,suffix:'wav'}]}));
 await page.waitForFunction(()=>player.current()?.id==='continued-fixture' && player.meta().status==='playing' && player.audio.currentTime>0,null,{timeout:3000}).catch(async error=>{console.error('continuation state',await page.evaluate(()=>({meta:player.meta(),ready:player.audio.readyState,paused:player.audio.paused,time:player.audio.currentTime,queue:player.queue().map(s=>s.id)})));throw error;});
 assert.deepEqual(errors,[]);
 await page.screenshot({path:'artifacts/play-continuation-browser.png'});
 console.log('PASS: actual Next at queue end waits for continuation; changing volume does not cancel the reply, and real audio advances on the new song.');
 await page.evaluate(()=>player.command('pause'));
 continueFixture=true;
 const oldArrival=once(server,'continuation');
 await page.evaluate(()=>player.command('play',{songs:[{id:'old-request',title:'旧队列',duration:300,suffix:'wav'}]}));
 await page.getByRole('button',{name:'下一首',exact:true}).filter({visible:true}).click();
 await oldArrival;
 const oldResponse=continueResponse,newArrival=once(server,'continuation');
 await page.evaluate(()=>player.command('play',{songs:[{id:'new-request',title:'新队列',duration:300,suffix:'wav'}]}));
 await page.getByRole('button',{name:'下一首',exact:true}).filter({visible:true}).click();
 await newArrival;
 assert.notEqual(continueResponse,oldResponse);
 oldResponse.writeHead(200,{'Content-Type':'application/json'}).end(JSON.stringify({on:false,songs:[]}));
 continueFixture=false;
 continueResponse.writeHead(200,{'Content-Type':'application/json'}).end(JSON.stringify({on:true,songs:[{id:'fresh-after-replace',title:'新队列续播成功',duration:300,suffix:'wav'}]}));
 await page.waitForFunction(()=>player.current()?.id==='fresh-after-replace' && player.meta().status==='playing' && player.audio.currentTime>0,null,{timeout:3000});
 assert.equal(await page.evaluate(async()=>(await import('/static/views/os-music.js')).musicAuto.state().on),true);
 assert.deepEqual(errors,[]);
 console.log('PASS: actual Next requests new recommendations after replacing the queue; the old disabled response neither blocks nor disables new playback.');
 await page.evaluate(()=>player.command('pause'));
 await page.evaluate(async()=>{await player.command('repeat',{mode:'one'});await player.command('play',{songs:[{id:'duplicate',title:'较早的同一首',duration:300,suffix:'wav'},{id:'between',title:'已经听过',duration:300,suffix:'wav'},{id:'duplicate',title:'正在听的这一项',duration:300,suffix:'wav'},{id:'after-duplicate',title:'正确的下一首',duration:300,suffix:'wav'}],index:2});await player.command('seek',{seconds:37});});
 await page.waitForFunction(()=>player.audio.currentTime>=37 && player.meta().status==='playing');
 await page.getByRole('button',{name:'随机播放：关',exact:true}).filter({visible:true}).click();
 await page.getByRole('button',{name:'随机播放：开',exact:true}).filter({visible:true}).click();
 assert.equal(await page.evaluate(()=>player.meta().index),2);
 assert.equal(await page.evaluate(()=>player.current().title),'正在听的这一项');
 assert.ok(await page.evaluate(()=>player.audio.currentTime>=37));
 await page.getByRole('button',{name:'下一首',exact:true}).filter({visible:true}).click();
 await page.waitForFunction(()=>player.current()?.id==='after-duplicate' && player.audio.currentTime>0);
 console.log('PASS: actual shuffle toggle retains the second occurrence and its timeline; Next advances to the following entry instead of replaying history.');
 await page.evaluate(()=>player.command('pause'));
 await page.evaluate(async()=>{
  await player.command('repeat',{mode:'off'});
  await player.command('play',{songs:[{id:'online:qq:sleep-fixture',title:'播完停止验收',duration:150,suffix:'m4a'}]});
 });
 await page.waitForFunction(()=>player.audio.currentTime>0 && player.meta().status==='playing');
 await page.getByRole('button',{name:'睡眠定时',exact:true}).filter({visible:true}).click();
 await page.getByRole('menuitem',{name:'放完这首就停',exact:true}).click();
 await slider.press('End');
 await page.waitForFunction(()=>player.meta().sleep===null && player.meta().status==='paused');
 assert.equal(await page.evaluate(()=>player.audio.paused),true,'sleep must stop native audio at the corrected ending');
 assert.equal(await page.evaluate(()=>player.audio.ended),false,'the fixture must exercise a logical ending before native ended');
 assert.equal(await page.evaluate(()=>player.current().id),'online:qq:sleep-fixture');
 await page.getByRole('button',{name:'播放',exact:true}).filter({visible:true}).waitFor();
 await page.getByRole('menu',{name:'睡眠定时',exact:true}).waitFor({state:'hidden'});
 await page.screenshot({path:'artifacts/sleep-after-song-browser.png'});
 await page.getByRole('button',{name:'播放',exact:true}).filter({visible:true}).click();
 await page.waitForFunction(()=>player.meta().status==='playing' && player.audio.currentTime>0 && player.audio.currentTime<3);
 await page.getByRole('button',{name:'暂停',exact:true}).filter({visible:true}).click();
 assert.deepEqual(errors,[]);
 console.log('PASS: actual finish-current sleep menu pauses native audio at a corrected stream ending; Play restarts the completed song from its beginning.');
 holdDuration=true;
 const waitDuration=async id=>{
  const deadline=Date.now()+2000;
  while(!durationResponses.has(id) && Date.now()<deadline) await new Promise(resolve=>setTimeout(resolve,10));
  assert.ok(durationResponses.has(id),`duration request did not arrive: ${id}`);
 };
 await page.evaluate(()=>player.command('play',{songs:['a','b','c'].map(id=>({id:`cancel-${id}`,title:'快速切歌取消验收',suffix:'flac',duration:300}))}));
 await waitDuration('cancel-a');
 await page.getByRole('button',{name:'下一首',exact:true}).filter({visible:true}).click();await waitDuration('cancel-b');
 await page.getByRole('button',{name:'下一首',exact:true}).filter({visible:true}).click();await waitDuration('cancel-c');
 const cancelDeadline=Date.now()+2000;
 while(durationClosed.length<2 && Date.now()<cancelDeadline) await new Promise(resolve=>setTimeout(resolve,10));
 assert.deepEqual(durationClosed.sort(),['cancel-a','cancel-b']);
 assert.deepEqual([...durationResponses.keys()],['cancel-c']);
 durationResponses.get('cancel-c').writeHead(200,{'Content-Type':'application/json'}).end(JSON.stringify({seconds:300,source:'audio_stream'}));
 durationResponses.clear();holdDuration=false;
 await page.waitForFunction(()=>player.current()?.id==='cancel-c' && player.meta().status==='playing' && player.audio.currentTime>.1);
 await page.screenshot({path:'artifacts/duration-cancel-browser.png'});
 await page.getByRole('button',{name:'暂停',exact:true}).filter({visible:true}).click();
 assert.deepEqual(errors,[]);
 console.log('PASS: actual Next cancels both previous source-duration fetches; only the current probe remains, and current audio keeps playing.');
 for(const [label,local,db,expected] of [
  ['new empty local',{queue:[],index:-1,savedAt:20},{queue:[{id:'old'}],index:0,savedAt:10},[]],
  ['new short local',{queue:[{id:'fresh',title:'最新队列',duration:300}],index:0,savedAt:20},{queue:[{id:'old1'},{id:'old2'}],index:0,savedAt:10},['fresh']],
  ['new empty database',{queue:[{id:'old'}],index:0,savedAt:10},{queue:[],index:-1,savedAt:20},[]],
 ]){
  const restored=await browser.newPage();
  await restored.goto(`http://127.0.0.1:${server.address().port}/seed`);
  await restored.evaluate(async({local,db})=>{
   localStorage.setItem('hakoniwa.music.v1',JSON.stringify(local));
   await new Promise((resolve,reject)=>{
    const req=indexedDB.open('hakoniwa.music.idb',1);
    req.onupgradeneeded=()=>req.result.createObjectStore('kv');req.onerror=()=>reject(req.error);
    req.onsuccess=()=>{const database=req.result,tx=database.transaction('kv','readwrite');tx.objectStore('kv').put(db,'queue.v1');tx.oncomplete=()=>{database.close();resolve()};};
   });
  },{local,db});
  await restored.goto(`http://127.0.0.1:${server.address().port}/#/space/music`);
  await restored.waitForFunction(expected=>window.player && JSON.stringify(player.queue().map(s=>s.id))===JSON.stringify(expected),expected);
  await restored.getByText(expected.length?'最新队列':'还没放歌',{exact:true}).first().waitFor();
  await restored.reload();
  await restored.waitForFunction(expected=>window.player && JSON.stringify(player.queue().map(s=>s.id))===JSON.stringify(expected),expected);
  console.log(`PASS: real IndexedDB + localStorage reload honors ${label}.`);
  await restored.close();
 }
 for(const failure of ['write-failure','open-pending']) {
  const recovered=await browser.newPage();const faults=[];
  recovered.on('pageerror',error=>faults.push(String(error)));
  await recovered.addInitScript(mode=>{
   if(mode==='open-pending') Object.defineProperty(window,'indexedDB',{value:{open:()=>({})}});
   else IDBObjectStore.prototype.put=function(){throw new DOMException('Draft quota exhausted','QuotaExceededError');};
  },failure);
  await recovered.goto(`http://127.0.0.1:${server.address().port}/#/space/music`);
  await recovered.waitForFunction(()=>window.player);
  await recovered.evaluate(async()=>{
   await player.command('play',{songs:Array.from({length:250},(_,i)=>({id:`persist-${i}`,title:`队列保存验收 ${i}`,duration:300})),index:123});
   await player.command('seek',{seconds:47});
  });
  await recovered.getByRole('button',{name:'暂停',exact:true}).filter({visible:true}).click();
  await recovered.waitForFunction(()=>JSON.parse(localStorage.getItem('hakoniwa.music.v1')||'null')?.queue.length===250,null,{timeout:5000});
  // A real reload runs beforeunload/pagehide while the other IDB open is still pending.
  await recovered.reload();
  await recovered.waitForFunction(()=>window.player && player.queue().length===250 && player.current()?.id==='persist-123' && player.audio.readyState>=1 && player.time()>=47);
  assert.equal(await recovered.evaluate(()=>player.audio.paused),true);
  assert.deepEqual(await recovered.evaluate(()=>player.queue().map(song=>song.id)),Array.from({length:250},(_,i)=>`persist-${i}`));
  await recovered.getByRole('button',{name:'播放',exact:true}).filter({visible:true}).click();
  await recovered.waitForFunction(()=>player.audio.currentTime>47 && player.meta().status==='playing');
  await recovered.getByRole('button',{name:'暂停',exact:true}).filter({visible:true}).click();
  assert.deepEqual(faults,[]);
  console.log(`PASS: ${failure} preserves all 250 queue entries, current entry and position across real reload and Play.`);
  await recovered.close();
 }
 const persistenceFailures=[];
 for(const failure of ['abort','closed','open-failure','late-open','transaction-stall','healthy-large']) {
  const recovered=await browser.newPage(),faults=[];
  recovered.on('pageerror',error=>faults.push(String(error)));
  try {
   await recovered.addInitScript(mode=>{
    const originalOpen=indexedDB.open.bind(indexedDB);
    window.__nativeQueueOpen=originalOpen;window.__queueOpenCount=0;
    indexedDB.open=function(...args){
     window.__queueOpenCount++;
     if(mode==='open-failure' && window.__queueOpenCount===1) throw new DOMException('Draft transient open failure','UnknownError');
     const request=originalOpen(...args);
     request.addEventListener('success',()=>{window.__queueDb=request.result;});
     if(mode==='late-open' && !sessionStorage.getItem('draft-late-open')) {
      sessionStorage.setItem('draft-late-open','1');
      Object.defineProperty(request,'onsuccess',{set(callback){
       request.addEventListener('success',()=>setTimeout(()=>{
        callback.call(request,new Event('success'));
        try {request.result.transaction('kv','readonly').abort();window.__lateQueueClosed=false;}
        catch(error) {window.__lateQueueClosed=error.name==='InvalidStateError';}
       },3500));
      }});
     }
     return request;
    };
    if(mode==='abort' || mode==='transaction-stall') {
     window.__abortQueue=mode==='abort';
     window.__stallQueue=mode==='transaction-stall' && !sessionStorage.getItem('draft-stall');
     sessionStorage.setItem('draft-stall','1');
     const put=IDBObjectStore.prototype.put;
     IDBObjectStore.prototype.put=function(...args){
      const tx=this.transaction,request=put.apply(this,args);
      request.addEventListener('success',()=>{
       if(window.__abortQueue)tx.abort();
       const keepAlive=()=>{if(window.__stallQueue)tx.objectStore('kv').get('draft-keepalive').onsuccess=keepAlive;};
       if(window.__stallQueue)keepAlive();
      });
      return request;
     };
    }
   },failure);
   await recovered.goto(`http://127.0.0.1:${server.address().port}/#/space/music`);
   await recovered.waitForFunction(()=>window.player);
   if(failure!=='open-failure') await recovered.waitForFunction(()=>window.__queueDb);
   if(failure==='closed') await recovered.evaluate(()=>window.__queueDb.close());
   const count=failure==='healthy-large'?5000:250,started=Date.now();
   await recovered.evaluate(count=>player.command('play',{songs:Array.from({length:count},(_,i)=>({id:`durable-${i}`,title:'数据库恢复验收',duration:300}))}),count);
   if(['abort','late-open','transaction-stall'].includes(failure)) {
    await recovered.waitForFunction(()=>JSON.parse(localStorage.getItem('hakoniwa.music.v1')||'null')?.queue.length===250,null,{timeout:failure==='transaction-stall'?12000:5000});
    if(failure==='late-open') await recovered.waitForFunction(()=>window.__lateQueueClosed===true,null,{timeout:5000});
    await recovered.evaluate(()=>{window.__abortQueue=false;window.__stallQueue=false;return player.command('enqueue',{song:{id:'durable-250',title:'恢复保存验收',duration:300}});});
   }
   const expected=['abort','late-open','transaction-stall'].includes(failure)?251:count;
   let durable=false;
   const deadline=Date.now()+5000;
   while(!durable && Date.now()<deadline) {
    durable=await recovered.evaluate(async expected=>{
    const saved=await new Promise((resolve,reject)=>{
     const request=window.__nativeQueueOpen('hakoniwa.music.idb',1);
     request.onupgradeneeded=()=>request.result.createObjectStore('kv');
     request.onerror=()=>reject(request.error);
     request.onsuccess=()=>{const db=request.result,tx=db.transaction('kv','readonly'),get=tx.objectStore('kv').get('queue.v1');get.onsuccess=()=>resolve(get.result);tx.oncomplete=()=>db.close();};
    });
    return saved?.queue.length===expected && !localStorage.getItem('hakoniwa.music.v1');
    },expected);
    if(!durable) await new Promise(resolve=>setTimeout(resolve,50));
   }
   assert.ok(durable,`${failure} did not restore IndexedDB persistence`);
   if(failure==='healthy-large')console.log(`PERF: 5000-entry queue durable in ${Date.now()-started}ms including playback start and 400ms debounce.`);
   await recovered.reload();
   await recovered.waitForFunction(expected=>window.player && player.queue().length===expected,expected);
   assert.deepEqual(faults,[]);
   console.log(`PASS: ${failure} recovers durable queue storage and survives reload.`);
  } catch(error) {persistenceFailures.push(`${failure}: ${error.message}`);}
  finally {await recovered.close();}
 }
 assert.deepEqual(persistenceFailures,[]);
 const unavailable=await browser.newPage();
 await unavailable.addInitScript(()=>{
  IDBObjectStore.prototype.put=function(){throw new DOMException('Draft IDB quota','QuotaExceededError');};
  const original=Storage.prototype.setItem;
  Storage.prototype.setItem=function(key,value){if(key==='hakoniwa.music.v1')throw new DOMException('Draft local quota','QuotaExceededError');return original.call(this,key,value);};
 });
 await unavailable.goto(`http://127.0.0.1:${server.address().port}/#/space/music`);
 await unavailable.waitForFunction(()=>window.player);
 await unavailable.evaluate(()=>player.command('play',{songs:Array.from({length:250},(_,i)=>({id:`unsaved-${i}`,title:'保存失败提示验收',duration:300}))}));
 await unavailable.getByText('播放列表暂时保存不了，刷新后可能会丢失',{exact:true}).waitFor();
 await unavailable.screenshot({path:'artifacts/queue-save-failure-browser.png'});
 await unavailable.close();
 console.log('PASS: both unavailable stores produce a visible actionable message without interrupting audio.');

 }
}finally{await browser?.close();server.closeAllConnections();server.close();}
