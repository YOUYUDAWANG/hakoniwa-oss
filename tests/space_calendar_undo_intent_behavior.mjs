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
const view=createCalendarView({snapshot:{month:'2026-12',selected_date:'2026-12-06',today:'2026-12-06',days:[],selected_detail:{date:'2026-12-06',events:[{id:'fixture-undo',title:'合成已记事项',date:'2026-12-06',source_kind:'local',all_day:true}]}}});
document.body.append(view.root);
document.querySelector('#compose').onclick=()=>view.openNewEvent('2026-12-06');
</script>`;
const browser=await launchChromium();
try {
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:850}});
  page.setDefaultTimeout(3500);
  const postStarted=Promise.withResolvers(), postDone=Promise.withResolvers();
  const monthStarted=Promise.withResolvers(), monthDone=Promise.withResolvers(), reread=Promise.withResolvers();
  const calls=[],errors=[], selections=[];
  let calendarReads=0;
  page.on('pageerror',error=>errors.push(error.message));
  await page.route('**/*',async route=>{
   const request=route.request(), u=new URL(request.url());
   if(u.origin!==base)return route.abort();
   if(u.pathname===locationFixture)return route.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/api/space/calendar/events'){
    calls.push([request.method(),u.searchParams.get('id')]);
    postStarted.resolve();await postDone.promise;
    return route.fulfill({json:{event:{id:'fixture-calendar'}}});
   }
   if(u.pathname==='/api/space/calendar'){
    const month=u.searchParams.get('month');
    calls.push([request.method(),month]);
    selections.push(u.searchParams.get('selected'));
    if(++calendarReads===1){monthStarted.resolve();await monthDone.promise;}
    else reread.resolve();
    return route.fulfill({json:{month,selected_date:u.searchParams.get('selected'),today:'2026-12-06',days:[]}});
   }
   if(u.pathname.startsWith('/api/'))return route.fulfill({json:{}});
   if(u.pathname.startsWith('/static/')&&/\.(js|css)$/.test(u.pathname)&&request.method()==='GET'){
    if(live)return route.continue();
    return route.fulfill({contentType:u.pathname.endsWith('.js')?'text/javascript':'text/css',body:await readFile('hakoniwa'+u.pathname)});
   }
   return route.fulfill({status:404});
  });
  await page.goto(base+locationFixture);
  await page.getByRole('button',{name:'撤销',exact:true}).press('Enter');
  await postStarted.promise;
  await page.getByRole('button',{name:'下个月',exact:true}).press('Enter');
  await monthStarted.promise;
  postDone.resolve();
  await page.getByText('已删除日程',{exact:true}).waitFor();
  monthDone.resolve();
  await reread.promise;
  await page.waitForFunction(()=>!document.querySelector('.sp-cal-nav-group[aria-busy="true"]'));
  assert.deepEqual(calls,[['DELETE','fixture-undo'],['GET','2027-01'],['GET','2027-01']],'a late undo readback cannot invalidate the pending month');
  assert.equal(selections[0],selections[1]);
  assert.match(await page.locator('.sp-cal-month-title').innerText(),/1月/);
  assert.deepEqual(errors,[]);
  console.log('CALENDAR_UNDO_INTENT',width);
  await page.close();
 }
}finally{await browser.close();}
