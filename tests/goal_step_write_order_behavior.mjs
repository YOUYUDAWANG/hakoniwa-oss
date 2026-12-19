import assert from 'node:assert/strict';
import fs from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';
const base='http://127.0.0.1:30797';
const root=new URL('../hakoniwa/static/',import.meta.url);
const browser=await launchChromium();
try{
 const page=await browser.newPage({viewport:{width:390,height:844}});
 page.setDefaultTimeout(5000);
 const errors=[],writes=[];
 let stored=false, release, deferReopen, fail=false, stepReads=0;
 const hold=new Promise(resolve=>{release=resolve;});
 const reopenHold=new Promise(resolve=>{deferReopen=resolve;});
 page.on('pageerror',error=>errors.push(error.message));
 await page.route('**/*',async route=>{
  const u=new URL(route.request().url());
  if(u.origin!==base)return route.abort();
  if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:`<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div><script type="module">
    import {createGoalsChaptersSection} from '/static/space/goals-chapters.js';
    const section=createGoalsChaptersSection(); document.body.append(section.root); await section.refresh();
  </script>`});
  if(u.pathname==='/api/c/goals')return route.fulfill({json:{items:[{id:7,title:'合成目标',area:'生活',status:'进行中'}]}});
  if(u.pathname==='/api/goals/7/steps'){stepReads++;return route.fulfill({json:{steps:[{id:11,title:'合成步骤',done:stored}]}});}
  if(u.pathname==='/api/goals/steps/11'){
   const next=route.request().postDataJSON().done;
   writes.push(next);
   if(writes.length===1)await hold;
   if(writes.length===4)await reopenHold;
   if(fail){fail=false;return route.fulfill({status:422,json:{error:'合成保存失败'}});}
   stored=next;
   return route.fulfill({json:{step:{id:11,done:stored}}});
  }
  if(u.pathname.startsWith('/api/'))return route.fulfill({json:{items:[]}});
  if(u.pathname.startsWith('/static/')){
   const f=new URL(u.pathname.slice('/static/'.length),root);
   if(f.href.startsWith(root.href)&&fs.existsSync(f))return route.fulfill({contentType:u.pathname.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f,'utf8')});
  }
  return route.fulfill({status:404});
 });
 await page.goto(base);
 await page.getByRole('button',{name:/合成目标/}).click();
 const modal=page.getByRole('dialog');
 const step=modal.getByRole('checkbox',{name:'合成步骤'});
 await step.press('Space');
 await step.press('Space');
 await page.waitForTimeout(150);
 assert.deepEqual(writes,[true],'two updates of the same step must not race on the server');
 assert.equal(await step.isChecked(),false,'the last user choice stays visible before confirmation');
 assert.equal(await step.evaluate(el=>el===document.activeElement),true);
 const uncheck=page.waitForResponse(r=>r.url().endsWith('/steps/11')&&r.request().postDataJSON().done===false);
 release();
 await uncheck;
 await modal.getByText('当前步骤（0/1）',{exact:true}).waitFor();
 assert.equal(stored,false);
 assert.equal(await step.isChecked(),false);
 assert.equal(await step.evaluate(el=>el===document.activeElement),true,'the confirmed change keeps keyboard focus');
 fail=true;
 await step.press('Space');
 await page.getByText('合成保存失败',{exact:true}).waitFor();
 assert.equal(await step.isChecked(),false);
 assert.deepEqual(writes,[true,false,true]);
 await step.press('Space');
 await modal.getByText('保存中…',{exact:true}).waitFor();
 await modal.getByRole('button',{name:'关闭档案'}).click();
 await page.getByRole('button',{name:/合成目标/}).click();
 await page.waitForTimeout(150);
 assert.equal(stepReads,1,'reopening does not read an older step while a save is in flight');
 deferReopen();
 await step.waitFor();
 assert.equal(await step.isChecked(),true);
 assert.equal(stepReads,2);
 assert.deepEqual(errors,[]);
}finally{await browser.close();}
