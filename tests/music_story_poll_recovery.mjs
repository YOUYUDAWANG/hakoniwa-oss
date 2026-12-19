import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';
const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const base='http://127.0.0.1:30786';
const ready={scene_no:1,start_ms:0,end_ms:10000,url:'/api/local-img/a',status:'ready',summary:'合成首幕'};
const story={id:1,song_id:'fixture',story_title:'断网合成故事',scene_count:2,ready_count:1,status:'generating',scenes:[
  ready,{scene_no:2,start_ms:10000,end_ms:20000,status:'pending',summary:'合成二幕'},
]};
const done={...story,status:'ready',ready_count:2,scenes:[ready,{...story.scenes[1],url:'/api/local-img/b',status:'ready'}]};
const html=`<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1">
<main class="hk-space-root"></main><script type="module">
import {createStoryPlayer} from '/static/space/music-art-story.js';
window.seenFrames=[];window.spyStory=createStoryPlayer({onShowFrame:url=>seenFrames.push(url)});
document.querySelector('main').append(spyStory.root);
spyStory.syncSong({id:'fixture'});
</script>`;
const browser=await launchChromium();
try {
  const page=await browser.newPage({viewport:{width:390,height:844},reducedMotion:'reduce'});
  page.setDefaultTimeout(5000);
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  let reads=0;
  await page.route('**/*',async route=>{
    const u=new URL(route.request().url());
    if(u.origin!==base)return route.abort();
    if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
    if(u.pathname==='/api/music/song-art/stories'){
      reads++;
      if(reads===2)return route.fulfill({status:503,json:{error:'fixture_down'}});
      return route.fulfill({json:{stories:[reads===1?story:done]}});
    }
    if(u.pathname.startsWith('/api/'))return route.fulfill({status:204});
    if(u.pathname.startsWith('/static/')&&u.pathname.endsWith('.js')){
      const f=path.resolve(root,u.pathname.slice('/static/'.length));
      if(f.startsWith(root)&&fs.existsSync(f))return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f)});
    }
    return route.fulfill({status:404});
  });
  await page.clock.install();
  await page.goto(base);
  await page.waitForFunction(()=>window.spyStory?.stories().length===1);
  await page.evaluate(()=>spyStory.playStory(1));
  const poll=page.waitForResponse(r=>r.url().includes('/stories?')&&r.status()===503);
  await page.clock.fastForward(4100);
  await poll;
  await page.getByText('暂未核对到进度，稍后重试',{exact:true}).waitFor();
  assert.equal(await page.evaluate(()=>seenFrames.at(-1)),'/api/local-img/a','a read failure must preserve the already displayed frame');
  const resumed=page.waitForResponse(r=>r.url().includes('/stories?')&&r.status()===200,{timeout:1600});
  await page.clock.fastForward(9000);
  await resumed;
  await page.waitForFunction(()=>spyStory.activeStory()?.ready_count===2);
  await page.evaluate(()=>spyStory.syncProgress(11));
  assert.equal(await page.evaluate(()=>seenFrames.at(-1)),'/api/local-img/b');
  await page.clock.fastForward(32000);
  assert.equal(reads,3,'polling stops at the verified terminal state');
  assert.deepEqual(errors,[]);
  console.log('music_story_poll_recovery OK');
} finally {await browser.close();}
