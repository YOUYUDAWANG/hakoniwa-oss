import assert from 'node:assert/strict';
import fs from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';
const base='http://127.0.0.1:30798';
const root=new URL('../hakoniwa/static/',import.meta.url);
const browser=await launchChromium();
try {
 const page=await browser.newPage({viewport:{width:390,height:844}});
 page.setDefaultTimeout(5000);
 const writes=[],logs=[],errors=[];
 let start,finish,failNext=false;
 const seen=new Promise(resolve=>{start=resolve;});
 const held=new Promise(resolve=>{finish=resolve;});
 page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/*',async route=>{
  const req=route.request(),u=new URL(req.url());
  if(u.origin!==base)return route.abort();
  if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:`<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div><script type="module">
    import {createGoalsChaptersSection} from '/static/space/goals-chapters.js';
    const section=createGoalsChaptersSection(); document.body.append(section.root); await section.refresh();
  </script>`});
  if(u.pathname==='/api/c/goals')return route.fulfill({json:{items:[{id:7,title:'合成目标',area:'生活',status:'进行中'}]}});
  if(u.pathname==='/api/c/goal_logs'){
   if(req.method()==='POST'){
    const body=req.postDataJSON();writes.push(body.note);
    if(writes.length===1){start();await held;}
    if(failNext){failNext=false;return route.fulfill({status:422,json:{error:'合成记录失败'}});}
    logs.push({id:writes.length,...body});
    return route.fulfill({json:{item:logs.at(-1)}});
   }
   return route.fulfill({json:{items:logs}});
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
 const dlg=page.getByRole('dialog');
 const draft=dlg.getByPlaceholder(/随手记一笔/);
 const submit=dlg.getByRole('button',{name:'记一笔',exact:true});
 await draft.fill('先记这一笔');
 await submit.click();
 await seen;
 assert.equal(await dlg.getByRole('button',{name:'保存中…'}).getAttribute('aria-disabled'),'true');
 await dlg.getByRole('button',{name:'保存中…'}).evaluate(el=>el.click());
 await draft.fill('较晚输入的第二笔');
 await dlg.getByRole('button',{name:'顿悟',exact:true}).click();
 await draft.focus();
 finish();
 await dlg.locator('.sp-chapter-item').filter({hasText:'先记这一笔'}).waitFor();
 assert.equal(await draft.inputValue(),'较晚输入的第二笔','older completion must not erase a new draft');
 assert.equal(await draft.evaluate(el=>el===document.activeElement),true);
 assert.equal(await dlg.getByRole('button',{name:'顿悟',exact:true}).getAttribute('aria-pressed'),'true');
 failNext=true;
 await submit.click();
 await page.getByText('合成记录失败',{exact:true}).waitFor();
 assert.equal(await draft.inputValue(),'较晚输入的第二笔');
 await submit.click();
 await dlg.locator('.sp-chapter-item').filter({hasText:'【顿悟】较晚输入的第二笔'}).waitFor();
 assert.equal(await draft.inputValue(),'');
 assert.deepEqual(writes,['先记这一笔','【顿悟】较晚输入的第二笔','【顿悟】较晚输入的第二笔']);
 assert.equal(logs.length,2);
 assert.deepEqual(errors,[]);
}finally {await browser.close();}
