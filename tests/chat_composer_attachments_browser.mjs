import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';
// Local synthetic attachment fixture. No sending and no real upload target.
const staticRoot=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const o='https://composer-fixture.test';
const def=()=>{let go;const wait=new Promise(r=>go=r);return{go,wait}};
async function test(browser,width){
 const c=await browser.newContext({viewport:{width,height:814},reducedMotion:'reduce',serviceWorkers:'allow'});
 const page=await c.newPage(); page.setDefaultTimeout(7500);
 const errors=[],bad=[],missing=[],requests=[];
 page.on('pageerror',e=>errors.push(e.message));
 const releaseSecond=def();
 const baseHtml=`<!doctype html><html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><body><main></main><script type="module">
 import {createConversationDraft,createDraftComposer} from '/static/space/conversation-draft.js';
 const draft=createConversationDraft({upload:'chat'});
 window.fixture={draft,called:[]};
 const view=createDraftComposer(draft,{onSend:()=>fixture.called.push('send'),onStop:()=>fixture.called.push('stop')});
 document.querySelector('main').append(view.input,view.tray,view.fileInput,view.attachBtn,view.sendBtn);
 </script></body></html>`;

 await c.route(/^https?:/,async route=>{
  const req=route.request(),u=new URL(req.url()),p=u.pathname,m=req.method();
  if(u.origin==='https://fonts.googleapis.com'&&m==='GET'&&req.resourceType()==='stylesheet')return route.fulfill({contentType:'text/css',body:''});
  if(u.origin!==o){bad.push(u.origin);return route.abort();}
  if(p==='/')return route.fulfill({contentType:'text/html',body:baseHtml});
  if(p.startsWith('/static/')){
   const f=path.join(staticRoot,p.slice('/static/'.length));
   if(!fs.existsSync(f)){if(/\.(js|css)$/.test(p))missing.push(p);return route.fulfill({status:404});}
   return route.fulfill({path:f,contentType:f.endsWith('.js')?'text/javascript':f.endsWith('.css')?'text/css':undefined});
  }
  if(p==='/api/space/bootstrap')return route.fulfill({json:{auth:{logged_in:true,device:'合成设备'},desk:{cards:[],curatedCards:[]}}});
  if(p==='/api/auth/state')return route.fulfill({json:{logged_in:true,device:'合成设备'}});
  if(p==='/sw.js'||p==='/api/space/stream')return route.fulfill({status:p==='/sw.js'?404:204});
  if(p==='/api/chat/files'&&m==='POST'){
   const name=u.searchParams.get('name');requests.push(name);
   if(name==='二.txt')await releaseSecond.wait;
   if(name==='失败.txt')return route.fulfill({status:503,json:{error:'合成失败'}});
   return route.fulfill({json:{file:{id:name,name,kind:'file',mime:'text/plain',size:3,chars:3}}});
  }
  if(m!=='GET'&&p!=='/api/space/presence'&&!/^\/api\/music\/sessions\/[a-f0-9-]+$/.test(p)){bad.push(p);return route.abort();}
  return route.fulfill({json:{}});
 });
 try {
  await page.goto(o,{waitUntil:'domcontentloaded'});
  const input=page.getByRole('textbox',{name:'输入消息',exact:true});
  await input.waitFor();
  // Native file-picker control, actual application upload code, entirely synthetic payload/HTTP.
  const file=page.locator('input[type=file][aria-label="选图片或文件"]').first();
  const set=(name)=>file.setInputFiles({name,mimeType:'text/plain',buffer:Buffer.from('xyz')});
  await set('一.txt');
  const one=page.getByRole('button',{name:'不发 一.txt',exact:true});
  const two=page.getByRole('button',{name:'不发 二.txt',exact:true});
  await one.waitFor();
  await one.evaluate(e=>{
   window.firstChip=e;
   const tray=e.closest('.sp-talk-tray'), send=document.querySelector('.sp-omni-send-btn,.sp-talk-send');
   window.moves={tray:0,send:0};
   new MutationObserver(r=>moves.tray+=r.length).observe(tray,{childList:true,subtree:true});
   new MutationObserver(r=>moves.send+=r.length).observe(send,{childList:true,subtree:true});
  });
  await input.pressSequentially('1234567890abcdefghij1234567890abcdefghij');
  assert.equal((await input.inputValue()).length,40);
  const moves=await page.evaluate(()=>({...window.moves}));
  assert.deepEqual(moves,{tray:0,send:0});
  await one.focus();
  // File-selection event arrives without replacing the keyboard's currently focused first chip.
  await set('二.txt');
  await page.getByText('正在识别 二.txt…',{exact:true}).waitFor();
  assert.equal(await one.evaluate(e=>e===document.activeElement),true);
  releaseSecond.go();await two.waitFor();
  assert.deepEqual(await one.evaluate(e=>[e===window.firstChip,e===document.activeElement]),[true,true]);
  await page.keyboard.press('Enter');
  await one.waitFor({state:'hidden'});
  assert.equal(await two.evaluate(e=>e===document.activeElement),true);
  await set('失败.txt');
  await page.getByText(/^失败\.txt：/).waitFor();
  assert.deepEqual(requests,['一.txt','二.txt','失败.txt']);
  await two.focus(); await page.keyboard.press('Enter');
  await two.waitFor({state:'hidden'});
  assert.equal(await input.evaluate(e=>e===document.activeElement),true);
   await page.getByRole('button',{name:'发送',exact:true}).click();
   await page.evaluate(()=>fixture.draft.update({busy:true}));
   await page.getByRole('button',{name:'停下这一轮',exact:true}).click();
   assert.deepEqual(await page.evaluate(()=>fixture.called),['send','stop']);
  assert.deepEqual(errors,[]);assert.deepEqual(missing,[]);assert.deepEqual(bad,[]);
  console.log(JSON.stringify({width,moves,requests,passed:true}));
 }finally{releaseSecond.go();await c.close();}
}
(async()=>{
 const browser=await launchChromium();
 try{for(const width of [390,1280])await test(browser,width);}
 finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1);});
