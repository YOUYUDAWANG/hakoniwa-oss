import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const base=live?'https://hakoniwa.example.com':'http://127.0.0.1:30796';
const locationFixture='/__dot_calendar_receipt';
const calendar=live&&process.env.CALENDAR_CHUNK?process.env.CALENDAR_CHUNK:'/static/space/calendar-view.js';
const html=`<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><meta charset="utf-8">
<link rel="stylesheet" href="${process.env.CALENDAR_CSS||'/static/space/space-calendar.css'}">
<button id="compose">合成日程</button><div id="toast-host" popover="manual"></div>
<script type="module">
import {createCalendarView} from '${calendar}';
const view=createCalendarView({snapshot:{month:'2026-12',selected_date:'2026-12-06',today:'2026-12-06',days:[]}});
document.body.append(view.root);
document.querySelector('#compose').onclick=()=>view.openNewEvent('2026-12-06');
</script>`;
const browser=await launchChromium();
try {
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:850}});
  page.setDefaultTimeout(3500);
  const postStarted=Promise.withResolvers(), postDone=Promise.withResolvers();
  const monthStarted=Promise.withResolvers(), monthDone=Promise.withResolvers();
  const calls=[],errors=[], selections=[];
  const stayingStarted=Promise.withResolvers(), stayingDone=Promise.withResolvers();
  page.on('pageerror',error=>errors.push(error.message));
  await page.route('**/*',async route=>{
   const request=route.request(), u=new URL(request.url());
   if(u.origin!==base)return route.abort();
   if(u.pathname===locationFixture)return route.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/api/space/calendar/events'){
    calls.push([request.method(),request.postDataJSON().date]);
    if (request.postDataJSON().date==='2026-12-22'){stayingStarted.resolve();await stayingDone.promise;}
    else {postStarted.resolve();await postDone.promise;}
    return route.fulfill({json:{event:{id:'fixture-calendar'}}});
   }
   if(u.pathname==='/api/space/calendar'){
    const month=u.searchParams.get('month');
    calls.push([request.method(),month]);
    selections.push(u.searchParams.get('selected'));
    if(month==='2027-01'){monthStarted.resolve();await monthDone.promise;}
    return route.fulfill({json:{month,selected_date:u.searchParams.get('selected'),today:'2026-12-06',days:[]}});
   }
   if(u.pathname.startsWith('/api/'))return route.fulfill({json:{}});
   if(u.pathname.startsWith('/static/')&&/\.(js|css)$/.test(u.pathname)&&request.method()==='GET'){
    if(live)return route.continue();
    return route.fulfill({contentType:u.pathname.endsWith('.js')?'text/javascript':'text/css',body:await readFile('hakoniwa'+u.pathname)});
   }
   return route.fulfill({status:404});
  });
  const dialog=page.locator('dialog.sp-cal-dialog');
  await page.goto(base+locationFixture);
  await page.getByRole('button',{name:'合成日程'}).press('Enter');
  await dialog.getByLabel('标题').fill('合成慢保存，不真实落盘');
  await dialog.getByRole('button',{name:'记入日历'}).press('Enter');
  await postStarted.promise;
  await page.keyboard.press('Escape');
  await dialog.waitFor({state:'hidden'});
  await page.getByRole('button',{name:'下个月',exact:true}).press('Enter');
  await monthStarted.promise;
  postDone.resolve();
  await page.getByText('已记入日历',{exact:true}).waitFor();
  monthDone.resolve();
  const heading=page.locator('.sp-cal-month-title');
  await page.waitForFunction(()=>!document.querySelector('.sp-cal-nav-group[aria-busy="true"]'));
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  assert.deepEqual(calls,[['POST','2026-12-06'],['GET','2027-01']],'a dismissed editor cannot start a request for its old month');
  assert.match(await heading.innerText(),/1月/);
  await page.getByRole('button',{name:'合成日程'}).press('Enter');
  await dialog.getByLabel('标题').fill('正常保存仍跟随日期');
  await dialog.getByRole('button',{name:'记入日历'}).press('Enter');
  await heading.filter({hasText:/12月/}).waitFor();
  assert.deepEqual(calls.slice(2),[['POST','2026-12-06'],['GET','2026-12']],'a live editor still reveals the saved date');
  await page.getByRole('button',{name:'合成日程'}).press('Enter');
  await dialog.getByLabel('标题').fill('同月编辑器关闭也不抢走选中日');
  await dialog.locator('input[type=date]').first().fill('2026-12-22');
  await dialog.getByRole('button',{name:'记入日历'}).press('Enter');
  await stayingStarted.promise;
  await page.keyboard.press('Escape');
  await dialog.waitFor({state:'hidden'});
  const refreshed=page.waitForResponse(r=>new URL(r.url()).searchParams.get('month')==='2026-12');
  stayingDone.resolve();
  await refreshed;
  assert.deepEqual(calls.slice(4),[['POST','2026-12-22'],['GET','2026-12']],'an idle same month still refreshes');
  assert.equal(selections.at(-1),'2026-12-06','the refresh preserves the selected day');
  assert.deepEqual(errors,[]);
  console.log('CALENDAR_SAVE_INTENT',width);
  await page.close();
 }
}finally{await browser.close();}
