import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const base='http://127.0.0.1:31873';
const dates={first:'2026-12-06',second:'2026-12-05',today:'2026-12-07'};
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/static/space/space-review.css">
<div id="toast-host" popover="manual"></div><main id="host"></main>
<script type="module">
import {createReviewView} from '/static/space/review-view.js';
const view=createReviewView({initialDate:'${dates.first}'}); window.testReview=view;
document.getElementById('host').append(view.root); view.reveal();
</script>`;
const day=(date,label)=>({date,today:dates.today,mentor:{headline:label,source:'synthetic'},timeline:[],kpis:{},ribbon:[]});
const browser=await launchChromium();
try{
 for(const width of [390,1280])for(const kind of ['daily','footprints','rhythm']){
  const page=await browser.newPage({viewport:{width,height:850},reducedMotion:'reduce'});
  page.setDefaultTimeout(5000);
  const errors=[], outside=[];
  let state='initial', started, release, holding;
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
    const u=new URL(route.request().url());
    if(u.origin===base && /^\/api\/music\/sessions\/[a-f0-9-]+$/.test(u.pathname)) return route.fulfill({json:{}});
    if(u.origin!==base||route.request().method()!=='GET'){outside.push(u.pathname);return route.abort();}
    if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
    if(kind!=='daily' && u.pathname==='/api/space/review/'+kind){
      const date=state==='wrong-day'?dates.first:u.searchParams.get('date');
      if(state==='to-previous'){started();await holding;}
      if(state==='revoked')return route.fulfill({status:403,json:{error:'合成分项已撤回'}});
      if(state==='offline')return route.fulfill({status:503,json:{error:'fixture-offline'}});
      const label=kind+' '+date;
      return route.fulfill({json:{date,today:dates.today,days:kind==='rhythm'?14:1,
        ribbon_14d:[{date,tooltip:'该分项信号'}],
        selected_day:kind==='rhythm'?{rings:{walk:{measured:true,value_display:label}}}
          :{unlocated_places:[{name:label,start_time:'11:30'}]}}});
    }
    if(u.pathname==='/api/day-page')return state==='page-revoked'
      ? route.fulfill({status:403,json:{error:'合成日页访问撤回'}})
      : route.fulfill({json:{page:null}});
    if(u.pathname==='/api/space/review/daily'){
      const date=u.searchParams.get('date');
      if(kind!=='daily')return route.fulfill({json:{...day(date,'可见日页 '+date),ribbon_14d:[{date,tooltip:'总览信号'}]}});
      if(state==='to-previous'){
        started();await holding;
        return route.fulfill({json:day(date,'合成日页 B')});
      }
      if(state==='offline'||state==='page-revoked')return route.fulfill({status:503,json:{error:'fixture-offline'}});
      if(state==='revoked')return route.fulfill({status:403,json:{error:'合成访问撤回'}});
      if(state==='wrong-day')return route.fulfill({json:day(dates.first,'不属于当前日的合成记录')});
      return route.fulfill({json:day(date,date===dates.first?'合成日页 A':'合成日页 B')});
    }
    if(u.pathname.startsWith('/api/'))return route.fulfill({json:{}});
    const f=path.resolve(root,u.pathname.slice('/static/'.length));
    if(u.pathname.startsWith('/static/')&&f.startsWith(root)&&/\.(js|css)$/.test(f)&&fs.existsSync(f)){
      return route.fulfill({contentType:f.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f)});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  if(kind!=='daily'){
    await page.getByText('可见日页 '+dates.first,{exact:true}).waitFor();
    const tab=page.getByRole('tab',{name:kind==='rhythm'?'身心节律':'足迹轨迹'});
    await tab.click();
    const a=page.getByText(kind+' '+dates.first,{exact:true}),b=page.getByText(kind+' '+dates.second,{exact:true});
    await a.waitFor();
    const requested=new Promise(resolve=>{started=resolve;});
    holding=new Promise(resolve=>{release=resolve;});
    state='to-previous';
    await page.getByRole('button',{name:'前一天'}).click();
    await requested;
    try{
      assert.equal(await page.locator('input[type=date]').inputValue(),dates.second);
      assert.match(await page.evaluate(()=>testReview.getTalkContext().scope.object),/^2026-12-05 ·/);
      assert.equal(await a.count(),0,'the previous day must not appear beneath a different heading or chat scope');
    }finally{release();}
    await b.waitFor();
    const node=await b.elementHandle();
    state='offline';
    await page.evaluate(()=>testReview.refresh());
    const retry=page.getByRole('button',{name:'重试同步当日'});
    await retry.waitFor();
    assert.equal(await node.evaluate(el=>el.isConnected),true);
    state='initial';
    await retry.click();
    await retry.waitFor({state:'hidden'});
    assert.equal(await b.count(),1);
    const panelSignal=page.locator('[aria-label="该分项信号"]');
    assert.equal(await panelSignal.count(),1);
    state='revoked';
    await page.evaluate(()=>testReview.refresh());
    const denied=page.getByRole('alert').filter({hasText:'合成分项已撤回'});
    await denied.waitFor();
    assert.equal(await panelSignal.count(),0);
    assert.equal(await b.count(),0);
    await page.getByRole('tab',{name:'一日总览'}).click();
    await page.getByText('可见日页 '+dates.second,{exact:true}).waitFor();
    await tab.click();
    await denied.waitFor();
    assert.equal(await page.locator('[aria-label="总览信号"]').count(),1);
    assert.equal(await b.count(),0,'changing tabs must not revive a denied cached record');
    state='wrong-day';
    await page.getByRole('button',{name:'重试',exact:true}).click();
    await page.getByRole('alert').filter({hasText:'返回的日期不匹配'}).waitFor();
    assert.equal(await a.count(),0);
    state='initial';
    await page.getByRole('button',{name:'重试',exact:true}).click();
    await b.waitFor();
    assert.deepEqual(outside,[]);
    assert.deepEqual(errors,[]);
    console.log(width,kind,'date switch, transient retry, revoked tab, mismatched date and recovery');
    await page.close();
    continue;
  }
  const a=page.getByText('合成日页 A',{exact:true}), b=page.getByText('合成日页 B',{exact:true});
  await a.waitFor();
  const requested=new Promise(resolve=>{started=resolve;});
  holding=new Promise(resolve=>{release=resolve;});
  state='to-previous';
  await page.getByRole('button',{name:'前一天'}).click();
  await requested;
  assert.equal(await page.getByRole('textbox',{name:'跳转到指定日期'}).count() || await page.locator('input[type=date]').count(),1);
  assert.equal(await page.locator('input[type=date]').inputValue(),dates.second);
  assert.doesNotMatch(await page.locator('.sp-rev-date-title').innerText(),/null/,'older dates omit the absent today/yesterday label');
  assert.equal(await a.count(),0,'previous-day content must not appear under the newly selected date');
  release();
  await b.waitFor();
  const liveNode=await b.elementHandle();
  state='offline';
  await page.evaluate(()=>window.testReview.refresh());
  const retry=page.getByRole('button',{name:'重试同步当日'});
  await retry.waitFor();
  assert.equal(await liveNode.evaluate(node=>node.isConnected),true,'background transient error must not replace the current readable day');
  state='initial';
  await retry.focus();
  await page.keyboard.press('Enter');
  await retry.waitFor({state:'hidden'});
  assert.equal(await page.evaluate(()=>document.activeElement.id),'sp-rev-panel-daily');
  assert.equal(await b.count(),1);
  state='page-revoked';
  await page.evaluate(()=>window.testReview.refresh());
  await page.getByRole('alert').filter({hasText:'合成日页访问撤回'}).waitFor();
  assert.equal(await b.count(),0,'secondary denial must win over primary transient failure');
  state='initial';
  await page.getByRole('button',{name:'重试',exact:true}).click();
  await b.waitFor();
  state='revoked';
  await page.evaluate(()=>window.testReview.refresh());
  await page.getByRole('alert').filter({hasText:'合成访问撤回'}).waitFor();
  assert.equal(await b.count(),0,'access loss must clear locally cached day content');
  await page.getByRole('tab',{name:'身心节律'}).click();
  await page.getByRole('tab',{name:'一日总览'}).click();
  await page.getByRole('alert').filter({hasText:'合成访问撤回'}).waitFor();
  assert.equal(await b.count(),0,'switching tabs must not resurrect a denied cached day');
  state='wrong-day';
  await page.getByRole('button',{name:'重试',exact:true}).click();
  await page.getByRole('alert').filter({hasText:'返回的日期不匹配'}).waitFor();
  assert.equal(await page.getByText('不属于当前日的合成记录',{exact:true}).count(),0);
  assert.deepEqual(outside,[]);
  assert.deepEqual(errors,[]);
  console.log(width,'date/body linked, transient read keeps same day, denial/wrong date purge');
  await page.close();
 }
}finally{await browser.close();}
