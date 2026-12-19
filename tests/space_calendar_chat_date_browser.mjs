import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';
const base='http://127.0.0.1:43271';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/ui/components.css"><link rel="stylesheet" href="/static/app.css">
<style>html,body{height:100%;margin:0}#root{height:100%}</style><div id="toast-host" popover="manual"></div><div id="root"></div>
<script type="module">
window.EventSource=class{addEventListener(){} close(){}};
import openSpace from '/static/space/space-shell.js';
await openSpace(document.getElementById('root'));
</script>`;
const main={id:71,title:'合成主聊',pin:'main',last_at:'2026-12-07T00:00:00Z'};
const feb='2027-02-01',march='2027-03-01';
const start='2026-12-06', target='2027-01-17';
const data=date=>({year:+date.slice(0,4),month:date.slice(0,7),selected_date:date,today:start,
 cells:[{date,day:+date.slice(-2),in_month:true}],
 selected_detail:{date,weekday_label:'周日',events:[{id:1,title:date===start?'旧日午餐':'新年计划',source:'local'}]}});
const browser=await launchChromium();
try{
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:844},reducedMotion:'reduce'});
  const errors=[],requests=[],sends=[];
  const february=Promise.withResolvers(), late=Promise.withResolvers();
  let latestTitle='新年计划';
  page.setDefaultTimeout(10000);
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url()),p=u.pathname;
   if(u.origin!==base)return route.abort();
   const ok=json=>route.fulfill({json});
   if(p==='/fixture')return route.fulfill({contentType:'text/html',body:html});
   if(p==='/api/space/calendar'){
    const day=u.searchParams.get('selected')||start;
    requests.push(day);
    const detail=data(day);
    if(day===feb){
     detail.selected_detail.events[0].title=latestTitle;
     await february.promise;
    }
    if(day===march){
     await late.promise;
     return route.fulfill({status:422,json:{detail:'合成日期失败'}});
    }
    return ok(detail);
   }
   if(p==='/api/chat/bubble'){
    sends.push(req.postDataJSON());
    const events=[['start',{thread:main,user:{id:100},assistant:{id:101}}],
     ['done',{message:{id:101,status:'done',parts:[{type:'text',text:'合成答复'},{type:'goto',page:'calendar',date:target,label:'日历'}]}}]];
    return route.fulfill({contentType:'text/event-stream',body:events.map(([ev,d])=>'event: '+ev+'\ndata: '+JSON.stringify(d)+'\n\n').join('')});
   }
   if(p==='/api/chat/threads')return ok({pinned:[main],threads:[main],more:false});
   if(p==='/api/chat/threads/71')return ok({thread:main,messages:[],has_more:false});
   if(p==='/api/chat/current')return ok({thread:main,main_thread:main,fresh:true});
   if(p==='/api/chat/models')return ok({models:['slot/chat'],default:'slot/chat'});
   if(p==='/api/sanctuary/creations')return ok([]);
   if(p==='/api/music/foryou')return ok(null);
   if(p.startsWith('/api/'))return ok({});
   if(!p.startsWith('/static/'))return route.abort();
   const mime=p.endsWith('.css')?'text/css':p.endsWith('.js')?'text/javascript':'application/octet-stream';
   try{return await route.fulfill({contentType:mime,body:await readFile('hakoniwa'+p)});}catch{return route.abort();}
  });
  await page.goto(base+'/fixture#/space/calendar');
  const detail=page.locator('.sp-cal-detail-date');
  await detail.filter({hasText:/6日/}).waitFor();
  await page.locator('.sp-chat-toggle').click();
  const input=page.locator('.sp-omni-input');
  await input.fill('帮我看看下个月十七日');
  const changed=page.waitForResponse(r=>new URL(r.url()).searchParams.get('selected')===target);
  await page.locator('.sp-omni-send-btn').click();
  await changed;
  await page.locator('.sp-cal-detail:not([aria-busy])').waitFor();
  await page.locator('.sp-omni-send-btn:not(.is-stop)').waitFor();
  for(let i=0;i<2 && await page.locator('.hk-space-root.is-chat-summoned').count();i++)await page.keyboard.press('Escape');
  await page.getByRole('button',{name:'聊聊这天'}).click();
  assert.deepEqual(requests,[start,target],'the same reply should fetch its date once, not re-request the old day');
  assert.match(await detail.innerText(),/1月17日/);
  assert.match(await input.inputValue(),/1月17日.*新年计划/);
  assert.doesNotMatch(await input.inputValue(),/旧日午餐/);
  await input.fill('');
  await input.press('Escape');
  // 已发出导航请求后才收到订阅和收支变化。既不抢回旧月，也不能把变动吞掉。
  const next=page.getByRole('button',{name:'下个月',exact:true});
  const selectMonth=async day=>{
   const started=page.waitForRequest(r=>new URL(r.url()).searchParams.get('selected')===day);
   await next.click();
   await started;
   await page.evaluate(()=>{
    for(const collection of ['manual_subscriptions','transactions']){
     window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed',{detail:{collection}}));
    }
   });
  };
  try{await selectMonth(feb);}finally{latestTitle='调整后计划';february.resolve();}
  await page.locator('.sp-cal-detail').getByText('调整后计划',{exact:true}).waitFor();
  assert.deepEqual(requests,[start,target,feb,feb]);
  // 新目标失败后只刷新最后成功选中的日期，不能回到聊天前的旧日。
  try{await selectMonth(march);}finally{latestTitle='再核过的计划';late.resolve();}
  await page.locator('.sp-cal-detail').getByText('再核过的计划',{exact:true}).waitFor();
  assert.deepEqual(requests,[start,target,feb,feb,march,feb]);
  assert.match(await detail.innerText(),/2月1日/);
  assert.equal(await next.evaluate(e=>document.activeElement===e),true);
  assert.equal(sends.length,1);
  assert.deepEqual(errors,[]);
  console.log('CALENDAR_CHAT_DATE',width);
  await page.close();
 }
}finally{await browser.close();}
