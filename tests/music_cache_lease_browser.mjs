// Actual music controls and HTMLAudioElement over the real cached-stream route.
import assert from 'node:assert/strict';
import {launchChromium} from './_playwright_helper.mjs';
const browser = await launchChromium();
try {
  // Exercise the compatibility-cache route in Chrome; this is not a Safari test.
  const page = await browser.newPage({userAgent:'Mozilla/5.0 AppleWebKit/605.1.15 Safari/605.1.15',viewport:{width:1280,height:900}});
  const errors = [], streams = [];
  page.on('pageerror', error => errors.push(String(error)));
  page.on('response', response => { if (response.url().includes('/api/music/stream/')) streams.push(response.status()); });
  await page.addInitScript(() => localStorage.setItem('hakoniwa.music.v1', JSON.stringify({
    queue:[{id:'opus',title:'缓存发送验收',duration:30,suffix:'opus'}],index:0,position:0,savedAt:1,
  })));
  await page.goto(process.argv[2]+'/#/space/music',{waitUntil:'domcontentloaded'});
  if(process.argv[4]==='upstream-error') {
    await page.waitForFunction(()=>player.meta().status==='error',null,{timeout:2000});
    assert.ok(streams.includes(502),JSON.stringify(streams));
    streams.length=0;
    console.log('PASS: stalled upstream error becomes retryable within two seconds.');
  }
  await page.getByRole('button',{name:'播放',exact:true}).filter({visible:true}).click();
  try {
    await page.waitForFunction(()=>player.audio.currentTime>0.1 && player.meta().status==='playing',null,
      {timeout:['upstream-encoded','forced-gzip'].includes(process.argv[4])?4000:30000});
  } catch (error) {
    console.error('source playback state',await page.evaluate(()=>({
      status:player.meta().status,mediaError:player.audio.error&&{
        code:player.audio.error.code,message:player.audio.error.message},
      ready:player.audio.readyState,network:player.audio.networkState,
      duration:player.audio.duration,time:player.audio.currentTime,
    })));
    throw error;
  }
  const slider = page.locator('input[aria-label="播放进度"]:visible').first();
  await slider.press('Home');
  for(let i=0;i<50;i++) await slider.press('ArrowRight');
  await page.waitForFunction(()=>player.audio.currentTime>=15 && player.audio.currentTime<20 && player.meta().status==='playing');
  assert.ok(streams.length>0 && streams.every(status=>status===200 || status===206),JSON.stringify(streams));
  if(['m4a-late','m4a-late-gzip'].includes(process.argv[4])) {
    // First playback used the original while the old cache was inspected.
    // A normal later Range request repairs the proven bad derived file.
    await page.waitForTimeout(1200);
    const repaired=await page.evaluate(async()=>{
      const result=await fetch(player.audio.currentSrc,{headers:{Range:'bytes=0-15'}});
      return {status:result.status,bytes:(await result.arrayBuffer()).byteLength,type:result.headers.get('content-type')};
    });
    assert.equal(repaired.status,206);assert.equal(repaired.bytes,16);assert.equal(repaired.type,'audio/mp4');
    console.log('PASS: late corruption fell back, played and sought, then repaired through the ordinary stream route.');
  }
  if(process.argv[4]==='unchanged') {
    const conditional = await page.evaluate(async()=>{
      const url=player.audio.currentSrc;
      const first=await fetch(url,{headers:{Range:'bytes=0-15'}});
      const etag=first.headers.get('etag');await first.arrayBuffer();
      const resumed=await fetch(url,{headers:{Range:'bytes=1000-1015','If-Range':etag}});
      return {status:resumed.status,bytes:(await resumed.arrayBuffer()).byteLength,stable:resumed.headers.get('etag')===etag};
    });
    assert.deepEqual(conditional,{status:206,bytes:16,stable:true});
  }
  if(process.argv[4]==='duration-burst') {
    const result=await page.evaluate(async()=>{
      const before=player.audio.currentTime,start=performance.now();let frames=0,running=true;
      const tick=()=>{if(running){frames++;requestAnimationFrame(tick);}};requestAnimationFrame(tick);
      const values=await Promise.all(Array.from({length:20},()=>fetch('/api/music/song/probe/source-duration').then(r=>r.json())));
      running=false;return {values,frames,elapsedMs:performance.now()-start,advanced:player.audio.currentTime>before};
    });
    assert.ok(result.values.every(value=>value.seconds===30 && value.source==='audio_stream'));
    assert.ok(result.frames>0 && result.advanced,JSON.stringify(result));
    console.log(JSON.stringify({durationBurst:20,frames:result.frames,elapsedMs:result.elapsedMs,playbackAdvanced:result.advanced}));
  }
  if(process.argv[4]==='priority-budget') {
    const result=await page.evaluate(async()=>{
      const before=player.audio.currentTime,start=performance.now();
      const response=await fetch('/api/music/webm/pending?variants=webm&scan_limit=128&limit=50');
      const data=await response.json();
      return {status:response.status,elapsedMs:performance.now()-start,scan:data.scan,
        advanced:player.audio.currentTime>before,playing:player.meta().status==='playing'};
    });
    assert.equal(result.status,200);
    assert.equal(result.scan.cursor,'draft-000');
    assert.ok(result.elapsedMs<3000 && result.advanced && result.playing,JSON.stringify(result));
    console.log(JSON.stringify({priorityScan:result}));
  }
  assert.deepEqual(errors,[]);
  await page.screenshot({path:process.argv[3]});
  await page.getByRole('button',{name:'暂停',exact:true}).filter({visible:true}).click();
  console.log(JSON.stringify({played:true,seeked:true,streams,errors}));
} finally { await browser.close(); }
