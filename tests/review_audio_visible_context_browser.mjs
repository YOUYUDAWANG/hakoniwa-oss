import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const base='http://127.0.0.1:31874';
const date='2026-12-06';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="/static/space/space-review.css"><div id="toast-host" popover="manual"></div><main id="host"></main>
<script type="module">
import {createReviewView} from '/static/space/review-view.js';
import {createOmniConverse} from '/static/space/omni-converse.js';
const omni=createOmniConverse({getSceneContext:()=>view.getTalkContext()});
const view=createReviewView({initialDate:'${date}',initialTab:'audio',onAskNijika:ctx=>omni.askWithContext(ctx)}); window.testReview=view;
document.body.append(omni.root);omni.input.id='audio-draft'; window.omni=omni;
document.getElementById('host').append(view.root); view.reveal();
</script>`;
const session=(id,title)=>({ id,title,session_key:`${date}:demo-${id}`,on_date:date,start_time:'12:00',
  end_time:'12:05',duration_minutes:5,session_kind:'substantive',review_state:'ready',speakers:[],speaker_stats:[],
  chapters:[],analysis:{conclusions:[],four_dimensions:{},promises:[],people_increments:[]},turns:[],clean:{},applied_items:{} });
const first = session(11,'同名会谈'), second = {...session(22,'同名会谈'),start_time:'14:00',end_time:'14:05'};
const browser=await launchChromium();
try {
 for (const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:850},reducedMotion:'reduce'});
  page.setDefaultTimeout(5000);
  const errors=[], outside=[], posted=[];
  let count=0, entered, release;
  const started=new Promise(resolve=>{entered=resolve;});
  const held=new Promise(resolve=>{release=resolve;});
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',route=>{
    const u=new URL(route.request().url());
    if(u.origin===base&&/^\/api\/music\/sessions\/[a-f0-9-]+$/.test(u.pathname))return route.fulfill({json:{}});
    if(u.origin===base && u.pathname==='/api/chat/bubble' && route.request().method()==='POST'){
      posted.push(route.request().postDataJSON());
      return route.fulfill({contentType:'text/event-stream',body:'event: start\ndata: {"thread":{"id":1},"user":{"id":2},"assistant":{"id":3}}\n\nevent: done\ndata: {"message":{"id":3,"status":"done","parts":[]}}\n\n'});
    }
    if(u.origin!==base || route.request().method()!=='GET'){outside.push(u.pathname);return route.abort();}
    if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
    if(u.pathname==='/api/space/review/sessions')return route.fulfill({json:{date,today:date,sessions:[first,second],noise_sessions:[],people:[]}});
    if(u.pathname.endsWith('/sessions/11'))return route.fulfill({json:{session:first,people:[]}});
    if(u.pathname.endsWith('/sessions/22')){
      if(++count===1){entered();return held.then(()=>route.fulfill({status:503,json:{error:'合成暂时打不开'}}));}
      return route.fulfill({json:{session:second,people:[]}});
    }
    if(u.pathname==='/api/space/review/daily')return route.fulfill({json:{date,today:date,mentor:{headline:'合成日页',source:'synthetic'}}});
    if(u.pathname.startsWith('/api/'))return route.fulfill({json:{}});
    const f=path.resolve(root,u.pathname.slice('/static/'.length));
    if(u.pathname.startsWith('/static/')&&f.startsWith(root)&&/\.(js|css)$/.test(f)&&fs.existsSync(f)){
      return route.fulfill({contentType:f.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f)});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  await page.locator('[data-review-session="11"]').getByRole('heading',{name:'同名会谈',exact:true}).waitFor();
  const talk=()=>page.getByRole('button',{name:'聊聊这场'}).click();
  async function sendDraft(){
    const request=page.waitForRequest('**/api/chat/bubble');
    await page.locator('#audio-draft').press('Enter');
    await request;
    await page.waitForFunction(()=>!window.omni.isSending());
  }
  const ctx=()=>page.evaluate(()=>testReview.getTalkContext().scope.object);
  assert.match(await ctx(),/录音#11/);
  const secondPill=page.locator('[data-session-pill="22"]');
  await secondPill.click();
  await started;
  assert.match(await ctx(),/录音#11/,'talk context must describe the scene actually on screen, not a pending ID');
  await talk();
  await sendDraft();
  release();
  await page.getByText('合成暂时打不开',{exact:true}).waitFor();
  assert.match(await ctx(),/录音#11/,'a failed request must not make the wrong scene the conversation context');
  // 在第一场点好草稿，等第二场真正加载后才按回车，仍属于原来那一场。
  await talk();
  await secondPill.click();
  await page.locator('[data-review-session="22"]').getByRole('heading',{name:'同名会谈',exact:true}).waitFor();
  assert.match(await ctx(),/录音#22/);
  await sendDraft();
  await talk();
  await sendDraft();
  assert.equal(posted.length,3);
  assert.match(posted[0].text,/12:00/);
  assert.match(posted[1].text,/12:00/);
  assert.match(posted[2].text,/14:00/);
  assert.deepEqual(posted[0].scope,posted[1].scope);
  assert.notDeepEqual(posted[0].scope,posted[2].scope);
  assert.equal(posted[0].scope.area,'review');
  assert.match(posted[0].scope.object,/录音#11/);
  assert.equal(posted[2].scope.object,await ctx());
  await page.getByRole('tab',{name:'一日总览'}).click();
  await page.getByText('合成日页',{exact:true}).waitFor();
  assert.doesNotMatch(await ctx(),/录音#/);
  assert.deepEqual(errors,[]);
  assert.deepEqual(outside,[]);
  console.log(width,'only the visible, confirmed audio scene contributes chat context');
  await page.close();
 }
}finally{await browser.close();}
