import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const origin=live?'https://hakoniwa.example.com':'http://127.0.0.1:30811';
const make=(id,song_id,story_title)=>({id,song_id,story_title,status:'ready',scene_count:1,
 scenes:[{scene_no:1,start_ms:0,end_ms:10000,url:'/api/synthetic-frame/'+id,status:'ready',summary:story_title}]});
const a=make(1,'a','甲歌故事'),b=make(2,'b','乙歌故事');
const fixture='/story-delete-fixture';
const html=`<!doctype html><meta name="viewport" content="width=device-width"><meta charset="utf-8">
<link rel="stylesheet" href="/static/space/space-story.css"><div id="toast-host" popover="manual"></div><main class="hk-space-root"></main>
<script type="module">
import {createStoryPlayer} from '/static/space/music-art-story.js';
window.spyStory=createStoryPlayer({});document.querySelector('main').append(spyStory.root);
window.visitStory=story=>{spyStory.syncSong({id:story.song_id});spyStory.playStory(story);spyStory.openStoryboard();};
</script>`;
const browser=await launchChromium();
try {
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:850},reducedMotion:'reduce'});page.setDefaultTimeout(4500);
  const errors=[],writes=[],releases=[];
  const deleted=new Set();
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url());
   if(u.origin!==origin)return route.abort();
   if(u.pathname===fixture)return route.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/api/music/song-art/stories')return route.fulfill({json:{stories:[a,b].filter(s=>s.song_id===u.searchParams.get('song_id')&&!deleted.has(s.id))}});
   const target=u.pathname.match(/^\/api\/music\/song-art\/stories\/(\d+)$/);
   if(target&&req.method()==='DELETE'){
    const id=Number(target[1]);writes.push(id);
    return new Promise(resolve=>releases.push(async ok=>{
      if(ok)deleted.add(id);
      try{await route.fulfill({status:ok?200:503,json:ok?{ok:true}:{detail:'合成失败'}});}
      finally{resolve();}
    }));
   }
   if(u.pathname.startsWith('/api/'))return route.fulfill({status:404});
   if(!u.pathname.startsWith('/static/')||req.method()!=='GET')return route.abort();
   if(live)return route.continue();
   try{return route.fulfill({contentType:u.pathname.endsWith('.js')?'text/javascript':'text/css',body:await readFile('hakoniwa'+u.pathname)});}
   catch{return route.abort();}
  });
  const waitForWrites=async n=>{
   for(let i=0;i<110&&writes.length<n;i++)await new Promise(r=>setTimeout(r,20));
   assert.equal(writes.length,n);
  };
  await page.goto(origin+fixture);
  await page.waitForFunction(()=>Boolean(window.visitStory));
  const board=page.locator('dialog[open]');
  const del=()=>board.getByRole('button',{name:'删除',exact:true});
  const confirm=()=>board.getByRole('button',{name:'再点一次确认删除',exact:true});
  await page.evaluate(a=>visitStory(a),a);
  await del().click();await confirm().click();await waitForWrites(1);
  await page.evaluate(b=>visitStory(b),b);
  await board.getByText('《乙歌故事》',{exact:true}).waitFor();
  const response=page.waitForResponse(r=>r.url().endsWith('/stories/1')&&r.request().method()==='DELETE');
  await releases[0](true);await response;
  await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  assert.ok(await board.isVisible(),'receipt for the first song must not close a later board');
  assert.equal(await page.evaluate(()=>spyStory.activeStory().id),2);
  await del().click();await confirm().click();await waitForWrites(2);
  assert.equal(await board.getByRole('button',{name:'删除中…',exact:true}).isDisabled(),true);
  await releases[1](false);
  await del().waitFor();
  await del().click();await confirm().click();await waitForWrites(3);
  await releases[2](true);
  await board.waitFor({state:'hidden'});
  assert.equal(await page.evaluate(()=>spyStory.isActive()),false,'removal of the active story still leaves its board');
  assert.deepEqual(writes,[1,2,2]);
  assert.deepEqual(errors,[]);
  console.log('STORY_DELETE_OWNERSHIP',live?'live':'source',width);
  await page.close();
 }
}finally{await browser.close();}
