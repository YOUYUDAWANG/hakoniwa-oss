import {synthetic} from './_books_vertical_fixture.mjs';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const base=live?'https://hakoniwa.example.com':'http://127.0.0.1:42463';
const book={id:7,title:'合成书架里的阅读样品',readable:true,extension:'epub',file_name:'fixture.epub'};
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/ui/components.css"><link rel="stylesheet" href="/static/app.css">
<style>html,body{height:100%;margin:0}#root{height:100%}</style><div id="toast-host" popover="manual"></div><div id="root"></div>
<script type="module">
window.EventSource=class{addEventListener(){} close(){}};
import openSpace from '/static/space/space-shell.js';
await openSpace(document.getElementById('root'));
</script>`;
const epub=synthetic();
const browser=await launchChromium();
try{
 for(const width of [412,1024]){
  const page=await browser.newPage({viewport:{width,height:850},reducedMotion:'reduce'});
  const errors=[];
  let release, ready=false, shelf=[book];
  const main={id:71,title:'合成主聊',pin:'main',last_at:'2026-12-07T00:00:00Z'};
  const sends=[];
  const chatHistory = Promise.withResolvers();
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url());
   if(u.origin!==base)return route.abort();
   if(u.pathname==='/fixture')return route.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/api/books/library')return route.fulfill({json:{books:shelf}});
   if(u.pathname==='/api/books/7/reading')return route.fulfill({json:{book,state:{},highlights:[]}});
   if(u.pathname==='/api/books/7/file'){
    if(ready)return route.fulfill({contentType:'application/epub+zip',body:epub});
    await new Promise(r=>{release=r;});
    try{return await route.fulfill({status:404,json:{}});}catch{return;}
   }
   if(u.pathname==='/api/chat/current'){
    await chatHistory.promise;
    return route.fulfill({json:{thread:main,main_thread:main,fresh:true}});
   }
   if(u.pathname==='/api/chat/threads')return route.fulfill({json:{pinned:[main],threads:[main],more:false}});
   if(u.pathname==='/api/chat/threads/71')return route.fulfill({json:{thread:main,messages:[],has_more:false}});
   if(u.pathname==='/api/chat/models')return route.fulfill({json:{models:['slot/chat'],default:'slot/chat'}});
   if(u.pathname==='/api/chat/bubble'){
    sends.push(req.postDataJSON());
    return route.fulfill({status:503,json:{error:'offline'}});
   }
   if(u.pathname==='/api/sanctuary/creations')return route.fulfill({json:[]});
   if(u.pathname==='/api/music/foryou')return route.fulfill({json:null});
   if(u.pathname.startsWith('/api/'))return route.fulfill({json:{}});
   if(!u.pathname.startsWith('/static/'))return route.abort();
   if(live)return route.continue();
   const mime=u.pathname.endsWith('.css')?'text/css':u.pathname.endsWith('.js')?'text/javascript':'application/octet-stream';
   try{return await route.fulfill({contentType:mime,body:await readFile(new URL('../hakoniwa'+u.pathname,import.meta.url))});}
   catch{return route.abort();}
  });
  await page.goto(base+'/fixture#/space/books');
  await page.getByRole('button',{name:'开始读',exact:true}).click();
  await page.locator('.bk-reader').waitFor({state:'visible'});
  for(let i=0;i<100&&!release;i++)await new Promise(resolve=>setTimeout(resolve,20));
  assert.equal(typeof release,'function');
  await page.evaluate(()=>{location.hash='#/space/sanctuary';});
  await page.locator('.hk-space-root[data-posture=sanctuary]').waitFor();
  assert.equal(await page.locator('.bk-reader').count(),0,'leaving books closes the pending reader overlay before the response');
  release?.();
  await page.waitForTimeout(250);
  assert.equal(await page.locator('.bk-reader').count(),0);
  assert.equal(new URL(page.url()).hash,'#/space/sanctuary');
  assert.deepEqual(errors,[]);
  console.log('BOOKS_SHELL_LEAVE_PENDING',width);
  // 打开成功后也要能离开再回来。问同一段不要重填，点另一段不能把未发稿换到新选段名下。
  ready=true;
  const input=page.locator('.sp-omni-input');
  const open=async()=>{
   await page.evaluate(()=>{location.hash='#/space/books';});
   await page.locator('.hk-space-root[data-posture=books]').waitFor();
   await page.getByRole('button',{name:/开始读|继续读/}).first().click();
   await page.waitForFunction(()=>document.querySelector('foliate-view')?.lastLocation?.cfi);
  };
  const cfi=()=>page.evaluate(()=>document.querySelector('foliate-view').lastLocation.cfi);
  const ask=async index=>{
   await page.evaluate(i=>{
    const doc=document.querySelector('foliate-view').renderer.getContents()[0].doc;
    const n=doc.querySelectorAll('p')[i].firstChild,range=doc.createRange();
    range.setStart(n,0);range.setEnd(n,12);
    const sel=doc.getSelection();sel.removeAllRanges();sel.addRange(range);
    doc.dispatchEvent(new PointerEvent('pointerup',{bubbles:true}));
   },index);
   await page.getByRole('button',{name:'问小夏',exact:true}).first().click();
   await input.waitFor({state:'visible'});
  };
  await open();
  const start=await cfi();
  const started = page.waitForRequest('**/api/chat/current?main=1');
  await ask(0);
  const historyRequest = await started;
  assert.match(await input.inputValue(),/第1段/);
  await input.click();
  await input.press('ControlOrMeta+a');
  const selection = () => input.evaluate(i=>[i.selectionStart,i.selectionEnd,i.value.length]);
  const length = (await input.inputValue()).length;
  assert.deepEqual(await selection(),[0,length,length],'the real select-all keystroke worked');
  chatHistory.resolve();
  await (await historyRequest.response()).finished();
  await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  assert.deepEqual(await selection(),[0,length,length],'late priming must not undo a full selection');
  const edited='不保留模板文字：这里到底是谁在说话？';
  await page.keyboard.insertText(edited);
  assert.equal(await input.inputValue(),edited);
  await input.press('Escape');
  await input.waitFor({state:'hidden'});
  await ask(0);
  assert.equal(await input.inputValue(),edited);
  assert.equal(await cfi(),start);
  await page.evaluate(()=>{location.hash='#/space/sanctuary';});
  await page.locator('.hk-space-root[data-posture=sanctuary]').waitFor();
  await open();
  await ask(1);
  assert.equal(await input.inputValue(),edited);
  assert.equal(await cfi(),start);
  assert.equal(sends.length,0);
  const attempt=async(text)=>{
    const count=sends.length;
    const sent=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/chat/bubble');
    await page.locator('.sp-omni-send-btn').click();
    await sent;
    await page.locator('.sp-omni-send-btn:not(.is-stop)').waitFor();
    await page.waitForFunction(s=>document.querySelector('.sp-omni-input')?.value===s,text);
    assert.equal(sends.length,count+1);
    assert.equal(sends.at(-1).text,text);
    return sends.at(-1);
  };
  const original=await attempt(edited);
  assert.deepEqual(original.scope,{area:'books',object:'7'});
  assert.match(original.focus.summary,/第1段/);

  // 从整页返回时书架焦点已换成同名另一册，旧稿或保留原段，或按用户选择不带。
  const roundTrip=async(remove)=>{
    await page.locator('.sp-omni-hist-btn').click();
    const chip=page.locator('.ask-topic-x');
    await chip.waitFor();
    assert.equal(await page.locator('.ask-input').inputValue(),edited);
    if(remove)await chip.click();
    shelf=[{...book,id:8,reading:{last_read_at:'2026-12-13T00:00:00Z',chapter_title:'另一本'}},book];
    await page.locator('.ask-input').blur();
    await page.keyboard.press('Escape');
    await page.locator('.hk-space-root[data-posture=books]').waitFor();
    await page.locator('.sp-bk-item[data-book-id="8"]').waitFor({state:'attached'});
    await input.waitFor();
    assert.equal(await input.inputValue(),edited);
  };
  await roundTrip(false);
  const retry=await attempt(edited);
  assert.deepEqual(retry.scope,original.scope);
  assert.deepEqual(retry.focus,original.focus);
  const topic=page.locator('.sp-omni-topic-chip:visible');
  if(width===412)await roundTrip(true);
  else await topic.click();
  assert.equal(await topic.count(),0);
  const removed=await attempt(edited);
  assert.equal(removed.scope,undefined);
  assert.equal(removed.focus,undefined);
  // 明确退到书架。清空重写后跟随当下书架，不复活旧段，也不永久关闭引用。
  await page.evaluate(()=>{location.hash='#/space/sanctuary';});
  await page.locator('.hk-space-root[data-posture=sanctuary]').waitFor();
  await page.evaluate(()=>{location.hash='#/space/books';});
  await page.locator('.hk-space-root[data-posture=books]').waitFor();
  await page.locator('.sp-bk-item[data-book-id="8"]').waitFor({state:'attached'});
  if(!await input.isVisible())await page.locator('.sp-chat-toggle').click();
  await input.waitFor();
  assert.equal(await input.inputValue(),edited);
  assert.equal(await topic.count(),0);
  await input.fill('');
  await input.fill('这本呢？');
  const fresh=await attempt('这本呢？');
  assert.deepEqual(fresh.scope,{area:'books',object:'8'});
  assert.match(fresh.focus.summary,/另一本/);
  assert.doesNotMatch(fresh.focus.summary,/第1段/);
  assert.deepEqual(errors,[]);
  console.log('BOOKS_SHELL_KEEP_DRAFT',width);
  await page.close();
 }
}finally{await browser.close();}
