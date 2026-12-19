import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const origin=live?'https://hakoniwa.example.com':'http://127.0.0.1:37105';
const entry=process.env.GOAL_CHAPTERS_MODULE||'/static/space/goals-chapters.js';
const observatory=process.env.OBSERVATORY_MODULE;
const app=observatory ? `import {createObservatoryView} from '${observatory}';
const view=createObservatoryView({snapshot:{},initialBoard:'projects'});document.body.append(view.root);`
  : `import {createGoalsChaptersSection} from '${entry}';
const section=createGoalsChaptersSection();document.body.append(section.root);await section.refresh();`;
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/space/space.css"><link rel="stylesheet" href="/static/space/space-goals.css">
<div id="toast-host" popover="manual"></div>
<script type="module">${app}</script>`;
const browser=await launchChromium();
const latch=()=>{let mark,release;const started=new Promise(r=>mark=r),until=new Promise(r=>release=r);return {mark,release,started,until};};
try {
 for(const width of [390,1280]){
   const page=await browser.newPage({viewport:{width,height:840},reducedMotion:'reduce'});
   page.setDefaultTimeout(4800);
   const errors=[], unexpected=[]; let stepReads=0;
   const first=latch(),retry=latch(),save=latch();
   const stepMode=!process.argv.includes('--late-note');
   page.on('pageerror',e=>errors.push(e.message));
   await page.route('**/*',async route=>{
     const req=route.request(),u=new URL(req.url());
     if(u.origin!==origin)return route.abort();
     if(u.pathname==='/fixture')return route.fulfill({contentType:'text/html',body:html});
     if(u.pathname==='/api/c/goals')return route.fulfill({json:{items:[{id:7,title:'合成山路',status:'进行中'},{id:8,title:'合成岸边',status:'进行中'}]}});
     if(u.pathname==='/api/c/goal_logs'&&req.method()==='POST'){
       save.mark(); await save.until;
       const body=req.postDataJSON();
       return route.fulfill({json:{item:{id:19,goal_id:body.goal_id,on_date:body.on_date,note:body.note}}});
     }
     if(u.pathname==='/api/goals/7/steps'){
       stepReads++;
       if(stepMode&&stepReads===1){first.mark();await first.until;return route.fulfill({status:422,json:{}});}
       if(stepMode&&stepReads===2){retry.mark();await retry.until;}
       return route.fulfill({json:{items:[{id:61,title:'合成一步',done:false}]}});
     }
     if(u.pathname==='/api/goals/8/steps')return route.fulfill({json:{items:[]}});
     if(u.pathname.startsWith('/api/')&&req.method()==='GET')return route.fulfill({json:{items:[]}});
     if(u.pathname.startsWith('/api/')){unexpected.push(u.pathname);return route.abort();}
     if(!u.pathname.startsWith('/static/')||req.method()!=='GET')return route.abort();
     if(live)return route.continue();
     const mime=u.pathname.endsWith('.css')?'text/css':u.pathname.endsWith('.js')?'text/javascript':'application/octet-stream';
     try{return await route.fulfill({contentType:mime,body:await readFile(new URL('../hakoniwa'+u.pathname,import.meta.url))});}
     catch{return route.abort();}
   });
   await page.goto(origin+'/fixture');
   const goal=(name)=>page.getByRole('button',{name:new RegExp(name)});
   const note=page.getByRole('textbox',{name:'记录目标进展'});
   await goal('合成山路').click();
   if(stepMode){
     await first.started;
     assert.equal(await page.getByText('还没有拆出子步骤。',{exact:true}).count(),0,'pending is not empty');
     await page.getByText('正在读取步骤…',{exact:true}).waitFor();
     first.release();
     const button=page.getByRole('button',{name:'重试读取步骤'});
     await button.waitFor();
     assert.equal(await page.getByText('还没有拆出子步骤。',{exact:true}).count(),0,'a failed response is not empty');
     await note.fill('不应被慢网清掉的草稿');
     await button.press('Enter');
     await retry.started;
     assert.ok(await button.evaluate(el=>el===document.activeElement));
     await button.press('Enter');
     if(width===1280)await note.focus();
     retry.release();
     await page.getByRole('checkbox',{name:'合成一步'}).waitFor();
     assert.equal(await note.inputValue(),'不应被慢网清掉的草稿');
     if(width===1280) {
       assert.ok(await note.evaluate(el=>el===document.activeElement),'step retry cannot steal draft focus');
     } else {
       assert.ok(await page.getByText('当前步骤（0/1）',{exact:true}).evaluate(el=>el===document.activeElement),
         'when the focused retry is no longer needed, move to the steps heading');
     }
     assert.equal(stepReads,2,'duplicate retry does not spawn a request');
     await page.keyboard.press('Escape');
     await goal('合成岸边').click();
     await page.getByText('还没有拆出子步骤。',{exact:true}).waitFor();
     await page.keyboard.press('Escape');
     await goal('合成山路').click();
   }
   await note.fill('上一回合保存的进展');
   await page.getByRole('button',{name:'记一笔',exact:true}).click();
   await save.started;
   await page.keyboard.press('Escape');
   await goal('合成山路').click();
   await note.fill('重新打开后新写的草稿');
   save.release();
   await page.locator('.sp-chapter-item').filter({hasText:'上一回合保存的进展'}).waitFor();
   assert.equal(await note.inputValue(),'重新打开后新写的草稿');
   assert.ok(await note.evaluate(el=>el===document.activeElement),'previous write does not take focus from the new draft');
   assert.deepEqual(errors,[]);
   assert.deepEqual(unexpected,[]);
   console.log('GOAL_DOSSIER_PENDING',width,stepMode);
   await page.close();
 }
}finally{await browser.close();}
