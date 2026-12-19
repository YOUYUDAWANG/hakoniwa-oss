import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';
const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const base='http://127.0.0.1:30784';
const story=(id,song_id,name)=>({id,song_id,story_title:name,status:'ready',scene_count:2,
  scenes:[0,1].map(i=>({scene_no:i+1,start_ms:i*10000,end_ms:(i+1)*10000,url:`/api/fixture/${id}-${i}`,status:'ready',summary:name}))
});
const a=story(1,'a','甲歌故事'), b=story(2,'b','乙歌故事'), fork=story(3,'a','甲歌旧分支'), lateNew=story(4,'a','甲歌迟到的新故事');
const html=`<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="/static/space/space-story.css"><div id="toast-host" popover="manual"></div><main class="hk-space-root"></main>
<script type="module">
import {createStoryPlayer} from '/static/space/music-art-story.js';
window.framesSeen=[];window.spyStory=createStoryPlayer({onShowFrame:url=>framesSeen.push(url)});
document.querySelector('main').append(spyStory.root);
window.switchStory=(song,id)=>{spyStory.syncSong({id:song});spyStory.playStory(id);};
</script>`;
function gate() {
  let mark,release;
  return {started:new Promise(r=>{mark=r;}),held:new Promise(r=>{release=r;}),mark,release};
}
const browser=await launchChromium();
try {
 for (const width of [390,1280]) {
  const page=await browser.newPage({viewport:{width,height:844},reducedMotion:'reduce'});
  page.setDefaultTimeout(5000);
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  let started, release, forkStored=false, newStored=false, branchCalls=0;
  const received=new Promise(r=>{started=r;});
  const held=new Promise(r=>{release=r;});
  let newStarted, newRelease;
  const pendingNew=new Promise(r=>{newStarted=r;});
  const holdNew=new Promise(r=>{newRelease=r;});
  const sameBranch=gate(), redraw=gate(), sentNotes=[];
  const draftFork=story(5,'a','已排队的旧稿分支'), retryFork=story(6,'a','新稿分支');
  const updated={...a,logline:'合成重画回执'};
  await page.route('**/*',async route=>{
    const u=new URL(route.request().url());
    if(u.origin!==base)return route.abort();
    if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
    if(u.pathname==='/api/music/song-art/stories'){
      if(route.request().method()==='POST'){ newStarted(); await holdNew; newStored=true; return route.fulfill({json:{ok:true,story:lateNew}}); }
      return route.fulfill({json:{stories:u.searchParams.get('song_id')==='a'?[...(newStored?[lateNew]:[]),...(forkStored?[fork]:[]),a]:[b]}});
    }
    if(u.pathname==='/api/music/song-art/stories/1/branch'){
      branchCalls++;
      sentNotes.push(route.request().postDataJSON().note);
      if (branchCalls===2) {
        sameBranch.mark(); await sameBranch.held;
        return route.fulfill({json:{ok:true,story:draftFork}});
      }
      if (branchCalls===3) return route.fulfill({json:{ok:true,story:retryFork}});
      started();
      await held;
      forkStored=true;
      return route.fulfill({json:{ok:true,story:fork}});
    }
    if(u.pathname==='/api/music/song-art/stories/1/scenes/1/redraw'){
      sentNotes.push(route.request().postDataJSON().note);
      redraw.mark(); await redraw.held;
      return route.fulfill({json:{ok:true,story:updated}});
    }
    if(u.pathname.startsWith('/api/'))return route.fulfill({status:204});
    if(u.pathname.startsWith('/static/')){
      const f=path.resolve(root,u.pathname.slice('/static/'.length));
      if(f.startsWith(root)&&fs.existsSync(f)&&/\.(js|css)$/.test(f))return route.fulfill({
        contentType:f.endsWith('.js')?'text/javascript':'text/css',body:fs.readFileSync(f)});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  await page.waitForFunction(()=>Boolean(window.switchStory));
  await page.evaluate(a=>switchStory('a',a),a);
  await page.getByRole('button',{name:'从此幕分叉',exact:true}).click();
  const firstDraft=page.locator('.hk-story-inline-input');
  await firstDraft.fill('甲歌备注');
  await firstDraft.dispatchEvent('keydown',{key:'Enter',isComposing:true,bubbles:true});
  await page.waitForTimeout(100);
  assert.equal(branchCalls,0,'IME confirmation must not submit story creation');
  await page.getByRole('button',{name:'开始分叉',exact:true}).click();
  await received;
  await page.evaluate(b=>switchStory('b',b),b);
  await page.getByRole('button',{name:'重画此幕',exact:true}).click();
  const draft=page.locator('.hk-story-inline-input');
  await draft.fill('不要清空乙歌正在编辑的草稿');
  assert.ok(await draft.isVisible());
  const old=page.waitForResponse(r=>r.url().endsWith('/stories/1/branch'));
  release();
  await old;
  await page.waitForTimeout(250);
  assert.equal(await page.evaluate(()=>spyStory.activeStory()?.id),2,'late branch from another song must not change the current story');
  assert.ok(await draft.isVisible(),'late branch must not close the new form');
  assert.equal(await draft.inputValue(),'不要清空乙歌正在编辑的草稿');
  assert.equal(await page.evaluate(()=>framesSeen.at(-1)),'/api/fixture/2-0');
  await page.evaluate(()=>spyStory.syncSong({id:'a'}));
  await page.waitForFunction(()=>spyStory.stories().some(x=>x.id===3));
  assert.equal(await page.evaluate(()=>spyStory.isActive()),false,'completed old request remains discoverable, without taking over playback');
  await page.evaluate(()=>{window.pendingCreation=spyStory.startNewStory({song_id:'a'});});
  await pendingNew;
  await page.evaluate(({a,b})=>{switchStory('b',b);switchStory('a',a);},{a,b});
  newRelease();
  await page.evaluate(()=>window.pendingCreation);
  await page.waitForFunction(()=>spyStory.stories().some(x=>x.id===4));
  assert.equal(await page.evaluate(()=>spyStory.activeStory()?.id),1,'leaving and returning does not let a stale creation take over');
  await page.getByRole('button',{name:'从此幕分叉',exact:true}).click();
  await draft.fill('第一份分叉备注');
  await draft.press('Enter');
  await sameBranch.started;
  await draft.fill('同一故事的新分叉备注');
  sameBranch.release();
  await page.waitForFunction(()=>spyStory.stories().some(x=>x.id===5));
  assert.equal(await page.evaluate(()=>spyStory.activeStory()?.id),1,'a completed fork must not switch the source story under a newer draft');
  assert.ok(await draft.isVisible());
  assert.equal(await draft.inputValue(),'同一故事的新分叉备注');
  assert.equal(await draft.evaluate(el=>el===document.activeElement),true);
  await draft.press('Enter');
  await page.waitForFunction(()=>spyStory.activeStory()?.id===6);
  assert.equal(await draft.isVisible(),false,'an unchanged submitted draft still closes and opens its fork');

  await page.evaluate(a=>switchStory('a',a),a);
  await page.getByRole('button',{name:'重画此幕',exact:true}).click();
  await draft.fill('第一份重画备注');
  await draft.press('Enter');
  await redraw.started;
  await draft.dispatchEvent('compositionstart');
  redraw.release();
  await page.waitForFunction(()=>spyStory.stories().some(x=>x.logline==='合成重画回执'));
  assert.ok(await draft.isVisible(),'an IME composition started while waiting keeps the editor mounted');
  await draft.dispatchEvent('compositionend');
  await draft.fill('输入法选词后继续编辑');
  assert.equal(await draft.inputValue(),'输入法选词后继续编辑');
  assert.deepEqual(sentNotes,['甲歌备注','第一份分叉备注','同一故事的新分叉备注','第一份重画备注']);
  assert.deepEqual(errors,[]);
  await page.close();
  console.log('music_story_action_scope OK',width);
 }
} finally {await browser.close();}
