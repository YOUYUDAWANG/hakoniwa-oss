import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';

const {chromium,webkit}=createRequire(import.meta.url)('playwright');
const base='http://127.0.0.1:30787', at='2026-12-11T20:00:00Z';
const one={id:7,title:'合成主对话',archived:false,updated_at:at};
const two={...one,id:8,title:'合成另一个对话'};
const task={id:'subconscious:31',kind:'subconscious',phase:'running',title:'桥下新目标',here:true,updated_at:at,status_text:'正在执行'};
const old={id:'receipt:31',outcome:'previous_goal',title:'同名工作',updated_at:at};
const part={id:'receipt:32',outcome:'partial',title:'同名工作',updated_at:at,files:[{file_id:'fixture32',name:'留存的合成成果'}]};
const returned={id:'receipt:33',outcome:'completed',title:'合成回执',updated_at:at};
const hello='<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><body style="margin:0;background:#161716;color:white"><main style="height:100vh;display:flex"></main><script type="module">import {createAskView} from "/static/space/ask-view.js";const a=createAskView();document.querySelector("main").append(a.root);window.nativeAsk=a;a.openThread(7);a.reveal();</script>';
const browser=process.env.WEBKIT_NATIVE?await webkit.launch():await chromium.launch({executablePath:process.env.CHROME_PATH,args:['--no-sandbox']});
try{
  for(const width of [390,1440]){
    let httpError=0, writes=0, seenOptIn=false, deniedCount=0;
    const errors=[];
    const context=await browser.newContext({viewport:{width,height:900},serviceWorkers:'block'});
    const page=await context.newPage();page.setDefaultTimeout(10000);page.on('pageerror',e=>errors.push(e.message));
    await context.route('**/*',route=>{
      const req=route.request(),u=new URL(req.url()),p=u.pathname;
      if(u.origin!==base)return route.abort();
      if(req.method()!=='GET') {writes++;return route.fulfill({status:405,json:{}});}
      if(p==='/')return route.fulfill({contentType:'text/html',body:hello});
      if(p==='/api/auth/state')return route.fulfill({json:{logged_in:true}});
      if(p==='/api/chat/current')return route.fulfill({json:{thread:one,fresh:true}});
      if(p==='/api/chat/models')return route.fulfill({json:{models:['小夏'],default:'小夏'}});
      if(p==='/api/chat/her')return route.fulfill({json:{online:true,ever:true,line:''}});
      if(p==='/api/chat/threads')return route.fulfill({json:{threads:[one,two],pinned:[],more:false}});
      if(p==='/api/chat/threads/7')return route.fulfill({json:{thread:one,messages:[],has_more:false}});
      if(p==='/api/chat/threads/8')return route.fulfill({json:{thread:two,messages:[],has_more:false}});
      if(p==='/api/chat/side'){
        const target=u.searchParams.get('thread');
        if(httpError&&target==='7'){deniedCount++;return route.fulfill({status:httpError,json:{error:'synthetic'}});}
        const found=u.searchParams.get('collaboration')==='1';
        if(target==='7')seenOptIn=found;
        return route.fulfill({json:{topics:[],outline:[],memories:[],remembers:[],remembers_total:0,her:{online:true,ever:true,line:''},
          tasks:target==='7'?[task]:[],made:[],tasks_sampled_at:at,
          ...(found&&target==='7'?{collaboration_receipts:[old,part,returned]}:{})}});
      }
      if(p==='/api/chat/files/fixture32')return route.fulfill({contentType:'text/plain',body:'合成的可打开成果'});
      if(p.startsWith('/api/'))return route.fulfill({json:{}});
      if(p.startsWith('/static/')){
        const root=path.resolve('hakoniwa/static'),f=path.resolve(root,p.slice(8));
        if(f.startsWith(root+path.sep))try{return route.fulfill({body:readFileSync(f),contentType:f.endsWith('.css')?'text/css':'text/javascript'});}catch{}
      }
      return route.fulfill({status:404});
    });
    await page.goto(base);
    await page.waitForFunction(()=>window.nativeAsk?.currentThread()===7);
    const label=page.getByRole('button',{name:'打开上下文面板'});
    if(width===390 || await label.isVisible())await label.click();
    const panel=page.getByRole('complementary',{name:'上下文'});
    const box=panel.getByRole('region',{name:'这段对话的工作回执'});
    await box.getByText('旧目标的结果，不能算作新目标完成').waitFor();
    assert.equal(await box.getByText('同名工作',{exact:true}).count(),2);
    assert.equal(await box.getByRole('link',{name:'留存的合成成果'}).getAttribute('href'),'/api/chat/files/fixture32?protected=09');
    assert.equal(await panel.getByText(task.title,{exact:true}).count(),1);
    assert.equal(seenOptIn,true);
    await box.getByText('执行已结束，成果待核实',{exact:true}).waitFor();
    const bar=page.locator('.ask-tasks-toggle');
    assert.match(await bar.textContent(),/正在执行/);
    assert.equal(await page.evaluate(()=>localStorage.getItem('hakoniwa.lab.collaboration.focus.v1')),null);
    const draft=page.locator('.ask-input').first();
    // A narrow-screen modal intentionally contains focus while opened.
    if(width===390)await panel.getByRole('button',{name:'关闭上下文面板'}).click();
    await draft.fill('正在输入的合成草稿');
    if(width===390)await label.click();

    const refresh=()=>page.evaluate(()=>window.dispatchEvent(new Event('online')));
    // An old result alone says nothing about a stop. Only the matching verified notice adds this distinction.
    const notice='已记录叫停，但这不是停止确认。';
    assert.doesNotMatch(await box.textContent(),/已记录叫停/);
    old.stale_stop_requested=true;
    returned.stale_stop_requested=true; // This flag has no meaning on a different outcome.
    await refresh();
    await box.getByText(notice+'旧目标的结果，不能算作新目标完成',{exact:true}).waitFor();
    assert.equal(await box.getByText(/已记录叫停/).count(),1);
    delete old.stale_stop_requested;
    delete returned.stale_stop_requested;
    await refresh();
    await box.getByText('旧目标的结果，不能算作新目标完成',{exact:true}).waitFor();
    httpError=503;await refresh();
    await panel.getByText('连不上，下面可能不是最新的',{exact:true}).waitFor();
    assert.equal(await box.isVisible(),true);
    assert.match(await bar.textContent(),/进度待核对/);
    assert.doesNotMatch(await panel.textContent(),/正在执行/);
    if(width===390)await panel.getByRole('button',{name:'关闭上下文面板'}).click();
    await bar.click();
    assert.match(await bar.textContent(),/1 待核对/);
    assert.doesNotMatch(await page.locator('.ask-tasks').textContent(),/进行中|失败|当前无运行中任务/);
    await bar.click();
    if(width===390)await label.click();
    httpError=403;await refresh();
    await box.waitFor({state:'detached'});
    assert.equal(await panel.getByText(task.title,{exact:true}).count(),0);
    assert.ok(deniedCount>=2);
    assert.equal(await draft.inputValue(),'正在输入的合成草稿');

    httpError=0;await refresh();await box.getByText('旧目标的结果，不能算作新目标完成').waitFor();
    assert.match(await bar.textContent(),/正在执行/);
    await page.evaluate(()=>window.nativeAsk.openThread(8));
    await page.waitForFunction(()=>window.nativeAsk?.currentThread()===8);
    await box.waitFor({state:'detached'});
    assert.deepEqual(errors,[]);
    assert.equal(writes,0);
    console.log(JSON.stringify({width,engine:process.env.WEBKIT_NATIVE?'webkit':'chromium',nativeReceipts:true,exactSameNameRows:true,accessDeniedClears:true,networkFailureKeepsVerified:true,threadIsolation:true,draftPreserved:true,zeroBusinessWrites:true}));
    await context.close();
  }
}finally{await browser.close();}
