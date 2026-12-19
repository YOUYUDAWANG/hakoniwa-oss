import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';
const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const compiled=Boolean(process.env.SEGMENT_STAGE_MODULE);
const base='http://127.0.0.1:30797';
const stageModule=process.env.SEGMENT_STAGE_MODULE||'/static/space/music-stage-view.js';
const playerModule=process.env.PLAYER_MODULE||'/static/views/os-music.js';
const playerName=process.env.PLAYER_EXPORT||'musicPlayer';
const segmentName=process.env.SEGMENT_EXPORT||'musicSegment';
const musicStyle=process.env.SEGMENT_STYLE||'/static/space/space-music.css';
const wave=Buffer.alloc(44+48000*2*4);
wave.write('RIFF',0);wave.writeUInt32LE(wave.length-8,4);wave.write('WAVEfmt ',8);
wave.writeUInt32LE(16,16);wave.writeUInt16LE(1,20);wave.writeUInt16LE(1,22);
wave.writeUInt32LE(48000,24);wave.writeUInt32LE(96000,28);wave.writeUInt16LE(2,32);
wave.writeUInt16LE(16,34);wave.write('data',36);wave.writeUInt32LE(wave.length-44,40);
for(let i=0;i<48000*4;i++){
 const beat=Math.exp(-((i%24000)/2200));
 const freq=Math.floor(i/24000)%2?340:240;
 const sample=Math.round(3500*beat*Math.sin(2*Math.PI*freq*i/48000));
 wave.writeInt16LE(sample,44+i*2);
}
const browser=await launchChromium();
const html=[
  '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">',
  '<link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/ui/components.css">',
  '<link rel="stylesheet" href="/static/app.css"><link rel="stylesheet" href="/static/space/space.css">',
  `<link rel="stylesheet" href="${musicStyle}">`,
  '<style>body{margin:0;background:#211e1b}.hk-space-root{height:100vh}.spm-root{height:100%}</style>',
  '<main class="hk-space-root" data-posture="music"></main><div id="toast-host" popover="manual"></div>',
  compiled?'<script type="application/json" id="hk-dist-manifest">{}</script>':'',
  '<script type="module">',
  `import {createMusicStageView} from '${stageModule}';`,
  `import {${playerName} as musicPlayer,${segmentName} as musicSegment} from '${playerModule}';`,
  'window.player=musicPlayer;window.audio=musicPlayer.audio;window.segment=musicSegment;audio.muted=true;window.jumps=0;',
  "audio.addEventListener('seeked',()=>{if(segment.state?.b!=null && audio.currentTime<.4)window.jumps++;});",
  "const view=createMusicStageView({});document.querySelector('main').append(view.root);view.reveal();",
  "await musicPlayer.play([{id:'one',title:'合成节拍',duration:4},{id:'two',title:'另一合成节拍',duration:4}]);",
  '</script>',
].join('');
try {
  const width=Number(process.env.VIEWPORT_WIDTH)||390;
  const page=await browser.newPage({viewport:{width,height:844},reducedMotion:'reduce'});
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  const moduleRequests=[];
  await page.route('**/*',async r=>{
    const u=new URL(r.request().url());
    if(u.origin!==base)return r.abort();
    if(u.pathname==='/')return r.fulfill({contentType:'text/html',body:html});
    if(u.pathname.startsWith('/api/music/stream/')){
      const range=(r.request().headers()['range']||'').match(/^bytes=(\d+)-(\d*)$/);
      if(range){
        const lo=Number(range[1]),hi=range[2]?Math.min(Number(range[2]),wave.length-1):wave.length-1;
        if(lo>wave.length-1)return r.fulfill({status:416,headers:{'content-range':'bytes */'+wave.length}});
        return r.fulfill({status:206,contentType:'audio/wav',headers:{'accept-ranges':'bytes','content-range':'bytes '+lo+'-'+hi+'/'+wave.length},body:wave.subarray(lo,hi+1)});
      }
      return r.fulfill({contentType:'audio/wav',headers:{'accept-ranges':'bytes'},body:wave});
    }
    if(u.pathname.startsWith('/api/'))return r.fulfill({json:{}});
    if(u.pathname==='/static/space/music-segment-controller.js'||/music-segment-controller-[A-Z0-9]+\.js$/.test(u.pathname)){
      moduleRequests.push(u.searchParams.get('retry')||'');
      if(moduleRequests.length===1)return r.fulfill({status:503,body:'synthetic blocked'});
    }
    if(u.pathname.startsWith('/static/')){
      const f=path.resolve(root,u.pathname.slice('/static/'.length));
      if(f.startsWith(root)&&fs.existsSync(f)&&/\.(css|js)$/.test(f))return r.fulfill({
        contentType:f.endsWith('.js')?'text/javascript':'text/css',body:fs.readFileSync(f,'utf8'),
      });
    }
    return r.fulfill({status:404});
  });
  await page.goto(base);
  await page.waitForFunction(()=>window.audio?.readyState>=1,{},{timeout:8000});
  assert.deepEqual(moduleRequests,[],'playing music must not load its optional loop module until asked');
  const seeks=page.locator('input[aria-label="播放进度"]');
  const marking=()=>seeks.evaluateAll(els=>els.map(el=>el.getAttribute('data-loop')));
  assert.deepEqual(await marking(),[null,null]);
  const slider=page.getByRole('slider',{name:'播放进度',exact:true});
  const before=await slider.boundingBox();
  await page.evaluate(()=>{audio.pause();audio.currentTime=.3;});
  await page.waitForFunction(()=>!audio.seeking&&audio.currentTime>.25);
  await page.locator('.spm-pod-more').click({timeout:5000});
  await page.getByRole('menuitem',{name:'片段循环',exact:true}).click({timeout:5000});
  const menu=page.getByRole('menu',{name:'片段循环',exact:true});
  const retry=menu.getByRole('menuitem',{name:'重试载入片段循环'});
  await retry.waitFor({timeout:5000});
  assert.deepEqual(moduleRequests,['']);
  assert.equal(await menu.getByRole('menuitem',{name:'在这里设 A（起点）',exact:true}).isEnabled(),false);
  await retry.click();
  await retry.waitFor({state:'hidden'});
  assert.deepEqual(moduleRequests,compiled?['','']:['','1']);
  assert.equal(await menu.getByRole('menuitem',{name:'在这里设 A（起点）',exact:true}).isEnabled(),true);
  await menu.getByRole('menuitem',{name:'在这里设 A（起点）',exact:true}).click({timeout:5000});
  assert.deepEqual(await marking(),['point','point'],'the chosen start is visible in both player layouts');
  assert.match(await slider.getAttribute('aria-description'),/已设片段起点/);
  assert.deepEqual(await slider.boundingBox(),before,'marking a point does not resize the seek control');
  assert.equal(await menu.getByRole('menuitem',{name:'在这里设 B（终点）',exact:true}).isEnabled(),true);
  await page.evaluate(()=>{audio.currentTime=.95;});
  await page.waitForFunction(()=>!audio.seeking&&audio.currentTime>.9);
  await menu.getByRole('menuitem',{name:'在这里设 B（终点）',exact:true}).click();
  await menu.getByText(/正在循环/).waitFor();
  assert.deepEqual(await marking(),['range','range']);
  assert.match(await slider.getAttribute('aria-description'),/循环片段.*至/);
  const shifts=await slider.evaluate(el=>[el.style.getPropertyValue('--spm-loop-a'),el.style.getPropertyValue('--spm-loop-b'),getComputedStyle(el).getPropertyValue('--spm-loop-band')]);
  const ends=shifts.slice(0,2).map(Number.parseFloat);
  assert.ok(Math.abs(ends[0]-7.5)<1&&Math.abs(ends[1]-23.75)<1,JSON.stringify(shifts));
  assert.match(shifts[2],/linear-gradient/);
  await page.locator('.hk-space-root').evaluate(el=>el.setAttribute('data-light-stage',''));
  const light=await slider.evaluate(el=>getComputedStyle(el).getPropertyValue('--spm-loop-ink').trim());
  assert.equal(light,'#805018','light player uses a legible darker mark');
  await page.locator('.hk-space-root').evaluate(el=>el.removeAttribute('data-light-stage'));
  const markerWrites=await seeks.evaluateAll(async els=>{
    const observer=new MutationObserver(()=>{});
    for(const seek of els)observer.observe(seek,{attributes:true,attributeFilter:['data-loop','aria-description']});
    for(let i=0;i<120;i++)window.dispatchEvent(new CustomEvent('nijika-music-progress',{detail:{time:.3+i/200,duration:4,playing:false}}));
    const writes=observer.takeRecords().length;
    observer.disconnect();
    return writes;
  });
  assert.equal(markerWrites,0,'normal playback ticks must not replace the segment labels or marker state');
  if(process.env.DOT_SEGMENT_SHOTS)await page.screenshot({path:`${process.env.DOT_SEGMENT_SHOTS}/${width}-loop.png`});
  assert.equal(await page.locator('.spm-pod-more').getAttribute('aria-label'),'片段循环已开启，更多操作');
  await page.evaluate(()=>audio.play());
  await page.waitForFunction(()=>window.jumps>=2,{},{timeout:9000});
  assert.equal(await page.evaluate(()=>window.player.current().id),'one');
  await menu.getByRole('menuitem',{name:'清除片段循环',exact:true}).click();
  await page.waitForFunction(()=>audio.currentTime>1.1&&window.segment.state===null,{},{timeout:6000});
  assert.equal(await page.locator('.spm-pod-more').getAttribute('aria-label'),'更多操作');
  assert.deepEqual(await marking(),[null,null]);
  assert.equal(await slider.getAttribute('aria-description'),null);
  await page.evaluate(()=>{audio.pause();audio.currentTime=.3;});
  await page.waitForFunction(()=>!audio.seeking&&audio.currentTime>.25);
  await menu.getByRole('menuitem',{name:'在这里设 A（起点）',exact:true}).click();
  await page.evaluate(()=>{audio.currentTime=.95;});
  await page.waitForFunction(()=>!audio.seeking&&audio.currentTime>.9);
  await menu.getByRole('menuitem',{name:'在这里设 B（终点）',exact:true}).click();
  await page.evaluate(()=>window.player.command('sleep',{minutes:30}));
  assert.ok(await page.evaluate(()=>Number.isFinite(window.segment.state?.b)),'a time-based sleep timer can coexist with the loop');
  await page.evaluate(()=>window.player.command('sleep',{afterSong:true}));
  assert.equal(await page.evaluate(()=>window.player.meta().sleep?.afterSong),true);
  assert.equal(await page.evaluate(()=>window.segment.state),null,'sleep after this song takes precedence');
  await menu.getByRole('menuitem',{name:'在这里设 A（起点）',exact:true}).click();
  await menu.getByText(/放完这首就停/).waitFor({timeout:3000});
  assert.equal(await page.evaluate(()=>window.segment.state),null,'a new clip must not displace the sleep timer');
  await page.evaluate(()=>window.player.command('sleep',{}));
  await page.evaluate(()=>{audio.pause();audio.currentTime=.3;});
  await page.waitForFunction(()=>!audio.seeking&&audio.currentTime>.25);
  await menu.getByRole('menuitem',{name:'在这里设 A（起点）',exact:true}).click();
  await page.evaluate(()=>window.player.next());
  await page.waitForFunction(()=>window.player.current().id==='two'&&window.segment.state===null);
  assert.deepEqual(await marking(),[null,null],'the next track has no marks from the previous track');
  assert.deepEqual(errors,[]);
  console.log('music_segment_menu_browser OK',width);
} finally {await browser.close();}
