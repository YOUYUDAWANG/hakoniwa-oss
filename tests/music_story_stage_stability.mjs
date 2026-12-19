import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';
const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const base='http://127.0.0.1:30781';
const longTitle='夜晚列车离开山谷以前和遗忘在星河里的许多封未曾寄出的书信';
const html=`<!doctype html><meta charset=utf-8><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/space/space-story.css">
<main class="hk-space-root"></main>
<script type="module">
import {createStoryPlayer} from '/static/space/music-art-story.js';
window.storyFrames=[];
window.storyPlayer=createStoryPlayer({onShowFrame:url=>window.storyFrames.push(url)});
document.querySelector('main').append(storyPlayer.root);
storyPlayer.playStory({id:1,status:'ready',story_title:'${longTitle}',scene_count:3,scenes:[0,1,2].map(i=>({
   scene_no:i+1,start_ms:10000*i,end_ms:10000*(i+1),status:'ready',summary:'合成幕 '+i,url:'/api/synthetic-image/'+i,
}))});
</script>`;
const browser=await launchChromium();
try {
 for (const width of [320,390,861,1280]) {
  const page=await browser.newPage({viewport:{width,height:844},reducedMotion:'reduce'});
  page.setDefaultTimeout(5000);
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
    const u=new URL(route.request().url());
    if(u.origin!==base)return route.abort();
    if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
    if(u.pathname.startsWith('/api/'))return route.fulfill({status:204});
    if(u.pathname.startsWith('/static/')){
      const f=path.resolve(root,u.pathname.slice('/static/'.length));
      if(f.startsWith(root)&&fs.existsSync(f)&&/\.(js|css)$/.test(f))return route.fulfill({contentType:f.endsWith('.js')?'text/javascript':'text/css',body:fs.readFileSync(f)});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const first=page.getByRole('tab',{name:/第 1 幕/});
  const second=page.getByRole('tab',{name:/第 2 幕/});
  await first.waitFor();
  const title=page.locator('.hk-story-title');
  const layout=await title.evaluate(n=>{
    const title=n.getBoundingClientRect(), group=n.parentElement.getBoundingClientRect();
    const bar=n.closest('.hk-story-bar').getBoundingClientRect();
    return {bounded:title.right<=group.right+1&&bar.left>=-1&&bar.right<=innerWidth+1,
      ellipsized:n.scrollWidth>n.clientWidth,
      controlsFit:[...n.closest('.hk-story-bar').querySelectorAll('.hk-story-acts button:not([hidden])')]
        .every(b=>b.getBoundingClientRect().right<=bar.right)};
  });
  assert.deepEqual(layout,{bounded:true,ellipsized:true,controlsFit:true});
  await page.getByRole('button',{name:'故事板',exact:true}).click();
  const board=page.getByRole('dialog');
  await board.waitFor();
  assert.equal(await board.locator('.hk-sb-title').textContent(),'《'+longTitle+'》');
  const bounds=await board.boundingBox();
  assert.ok(bounds.x>=-1&&bounds.x+bounds.width<=width+1);
  await page.keyboard.press('Escape');
  await board.waitFor({state:'hidden'});
  const writes=await page.evaluate(()=>{
    const mo=new MutationObserver(()=>{});
    mo.observe(storyPlayer.root,{attributes:true,subtree:true,childList:true,characterData:true});
    for(let i=0;i<150;i++)storyPlayer.syncProgress(i/60);
    return mo.takeRecords().length;
  });
  assert.equal(writes,0,'unchanged scene must not touch the DOM on every playback tick');
  await second.focus();
  await page.evaluate(()=>storyPlayer.syncProgress(12));
  assert.equal(await second.getAttribute('aria-selected'),'true');
  assert.equal(await first.getAttribute('aria-selected'),'false');
  assert.ok(await second.evaluate(n=>document.activeElement===n),'phase change must not discard the focused tab');
  await page.evaluate(()=>storyPlayer.syncProgress(23));
  assert.ok(await second.evaluate(n=>document.activeElement===n),'focus does not follow playback without user input');
  assert.deepEqual(await page.evaluate(()=>window.storyFrames),['/api/synthetic-image/0','/api/synthetic-image/1','/api/synthetic-image/2'],'all actual scene transitions still dispatch once');
  assert.deepEqual(errors,[]);
  console.log('music story stage stability:',width,writes,'DOM mutations within 150 playback ticks');
  await page.close();
 }
} finally {await browser.close();}
