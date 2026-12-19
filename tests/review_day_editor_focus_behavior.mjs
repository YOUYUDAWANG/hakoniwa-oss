import assert from 'node:assert/strict';
import fs from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';
const root=new URL('../hakoniwa/static/',import.meta.url);
const base='http://127.0.0.1:30803';
const browser=await launchChromium();
try {
 const page=await browser.newPage({viewport:{width:390,height:844}});
 page.setDefaultTimeout(5000);
 const errors=[],writes=[];
 page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/*',async route=>{
  const p=new URL(route.request().url());
  if(p.origin!==base)return route.abort();
  if(route.request().method()!=='GET')writes.push(p.pathname);
  if(p.pathname==='/')return route.fulfill({contentType:'text/html',body:`<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div><script type="module">
    import {buildThatDaySection} from '/static/space/review-that-day.js';
    const chapters=[{id:'one',title:'合成章节',guess:'合成的旧猜想',feedback:{verdict:'off_mark',note:'合成的原修正'}}];
    document.body.append(buildThatDaySection({page:{techo:{chapters}}},{date:'2026-12-06',llmReady:false}));
  </script>`});
  if(p.pathname==='/static/views/os-music.js')return route.fulfill({contentType:'text/javascript',body:'export const musicPlayer={};'});
  if(p.pathname.startsWith('/static/')){
   const f=new URL(p.pathname.slice('/static/'.length),root);
   if(f.href.startsWith(root.href)&&fs.existsSync(f))return route.fulfill({body:fs.readFileSync(f),contentType:'text/javascript'});
  }
  return route.fulfill({status:404});
 });
 await page.goto(base);
 const main=page.getByRole('button',{name:'想歪了 · 改',exact:true});
 const edit=page.getByRole('button',{name:'修改',exact:true});
 const input=page.getByRole('textbox',{name:'补充当时真实的想法'});
 await main.press('Enter');
 assert.equal(await main.getAttribute('aria-expanded'),'true');
 await input.fill('合成的续写草稿');
 await input.dispatchEvent('keydown',{key:'Escape',isComposing:true});
 assert.equal(await input.isVisible(),true,'an IME Escape is not a drawer dismissal');
 await input.press('Escape');
 assert.equal(await input.count(),0);
 assert.equal(await main.getAttribute('aria-expanded'),'false');
 assert(await main.evaluate(el=>el===document.activeElement),'escape returns focus to the actual opener');
 await edit.press('Enter');
 assert.equal(await main.getAttribute('aria-expanded'),'true','both controls agree on the state');
 assert.equal(await input.inputValue(),'合成的续写草稿');
 await page.getByRole('button',{name:'取消',exact:true}).press('Enter');
 assert.equal(await main.getAttribute('aria-expanded'),'false');
 assert(await edit.evaluate(el=>el===document.activeElement),'closing returns focus to the secondary opener');
 assert.deepEqual(writes,[]);
 assert.deepEqual(errors,[]);
} finally {await browser.close();}
