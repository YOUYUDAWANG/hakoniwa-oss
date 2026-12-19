import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const base=live?'https://hakoniwa.example.com':'http://127.0.0.1:30809';
const path='/calendar-exclusive-fixture';
const module=process.env.CALENDAR_CHUNK||'/static/space/calendar-view.js';
const css=process.env.CALENDAR_CSS||'/static/space/space-calendar.css';
const event={id:'synthetic-editor',title:'合成日程',date:'2026-12-06',source_kind:'local',all_day:true};
const snapshot={month:'2026-12',selected_date:event.date,today:event.date,days:[],selected_detail:{date:event.date,events:[event]}};
const html=`<!doctype html><meta name="viewport" content="width=device-width"><meta charset="utf-8">
<link rel="stylesheet" href="${css}"><div id="toast-host" popover="manual"></div>
<script type="module">
import {createCalendarView} from '${module}';
const v=createCalendarView({snapshot:${JSON.stringify(snapshot)}});document.body.append(v.root);
</script>`;
const browser=await launchChromium();
try{
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:850}});page.setDefaultTimeout(4500);
  const writes=[], errors=[], releases=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
   const req=route.request(), u=new URL(req.url());
   if(u.origin!==base)return route.abort();
   if(u.pathname===path)return route.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/api/space/calendar/events'){
    writes.push(req.method());
    return new Promise(resolve=>releases.push(async(success=false)=>{
     try{await route.fulfill({status:success?200:503,json:success?{event:{id:event.id}}:{detail:'合成网络失败'}});}
     finally{resolve();}
    }));
   }
   if(u.pathname==='/api/space/calendar')return route.fulfill({json:snapshot});
   if(u.pathname.startsWith('/api/')&&req.method()==='GET')return route.fulfill({json:{}});
   if(u.pathname.startsWith('/static/')&&req.method()==='GET'&&/\.(js|css)$/.test(u.pathname)){
    if(live)return route.continue();
    try{return route.fulfill({contentType:u.pathname.endsWith('.js')?'text/javascript':'text/css',body:await readFile('hakoniwa'+u.pathname)});}
    catch{return route.abort();}
   }
   return route.abort();
  });
  const waitForWrites=async n=>{
   for(let i=0;i<80&&writes.length<n;i++)await new Promise(r=>setTimeout(r,25));
   assert.equal(writes.length,n);
  };
  await page.goto(base+path);
  await page.getByText(event.title,{exact:true}).first().click();
  const dialog=page.getByRole('dialog',{name:'编辑日程'});
  await dialog.waitFor();
  const title=dialog.getByLabel('标题');
  const save=dialog.getByRole('button',{name:'保存修改',exact:true});
  const remove=dialog.getByRole('button',{name:'删除',exact:true});
  await title.fill('要保留的最新标题');
  await save.click();await waitForWrites(1);
  if(await remove.isEnabled()){
   await remove.click();
   await dialog.getByRole('button',{name:'确认删除',exact:true}).click();
   await waitForWrites(2);
  }
  try{assert.deepEqual(writes,['PATCH'],'the same edit must not send a delete while its save is unresolved');}
  catch(err){for(const reply of releases)await reply();throw err;}
  assert.ok(await dialog.getByRole('button',{name:'关闭',exact:true}).isEnabled());
  await releases[0]();
  await save.waitFor();
  await page.waitForFunction(()=>document.querySelector('button[form=sp-cal-event-form]')?.disabled===false);
  assert.equal(await title.inputValue(),'要保留的最新标题','a failed save leaves input ready for retry');
  await remove.click();
  await dialog.getByRole('button',{name:'确认删除',exact:true}).click();
  await waitForWrites(2);
  assert.ok(await save.isDisabled(),'saving is unavailable while the confirmed deletion is unresolved');
  await title.press('Enter');
  assert.deepEqual(writes,['PATCH','DELETE']);
  await releases[1]();
  await page.waitForFunction(()=>document.querySelector('button[form=sp-cal-event-form]')?.disabled===false);
  await save.click();
  await waitForWrites(3);
  await releases[2](true);
  await dialog.waitFor({state:'hidden'});
  assert.deepEqual(writes,['PATCH','DELETE','PATCH']);
  assert.deepEqual(errors,[]);
  console.log('CALENDAR_EDITOR_ONE_WRITE_IN_FLIGHT',live?'live':'source',width);
  await page.close();
 }
}finally{await browser.close();}
