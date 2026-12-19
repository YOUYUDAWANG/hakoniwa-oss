import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const origin=live?'https://hakoniwa.example.com':'http://127.0.0.1:36981';
const entry=process.env.CALENDAR_ENTRY||'/static/space/calendar-view.js';
const css=process.env.CALENDAR_CSS||'/static/space/space-calendar.css';
const root='/calendar-reading-fixture';
const day=n=>'2026-12-'+String(n).padStart(2,'0');
const data=selected=>({year:2026,month:'2026-12',selected_date:selected,today:day(6),
 cells:Array.from({length:31},(_,i)=>({date:day(i+1),day:i+1,in_month:true})),
 selected_detail:{date:selected,events:[{id:1,title:'合成日程 '+selected,source:'local'}]}});
const html=`<!doctype html><meta charset=utf-8><meta name="viewport" content="width=device-width">
<link rel=stylesheet href="${css}"><style>body{margin:0;padding:12px;min-height:110vh}
@media(max-width:600px){.sp-cal-main{min-height:680px}}
</style><button id="outside">外部导航</button><div id="toast-host" popover="manual"></div>
<script type=module>
import {createCalendarView} from '${entry}';
window.detailsShown=[];
const scroll=Element.prototype.scrollIntoView;
Element.prototype.scrollIntoView=function(...args){
 if(this.classList.contains('sp-cal-detail'))window.detailsShown.push(this.querySelector('.sp-cal-detail-date')?.textContent);
 return scroll.apply(this,args);
};
const v=createCalendarView({snapshot:${JSON.stringify(data(day(6)))}});
document.body.append(v.root);
</script>`;
function gate(){let seen,open;return {seen:new Promise(r=>seen=r),held:new Promise(r=>open=r),mark:seen,release:open};}
const browser=await launchChromium();
try {
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:720},reducedMotion:'reduce',hasTouch:width<600});
  page.setDefaultTimeout(5000);
  const errors=[],writes=[],requests=[];
  page.on('pageerror',e=>errors.push(e.message));
  let pending=gate(),reject=false;
  await page.route('**/*',async r=>{
   const req=r.request(),u=new URL(req.url());
   if(u.origin!==origin)return r.abort();
   if(req.method()!=='GET'){writes.push(u.pathname);return r.abort();}
   if(u.pathname===root)return r.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/api/space/calendar'){
    const selected=u.searchParams.get('selected');requests.push(selected);
    if(pending){pending.mark();await pending.held;}
    return r.fulfill(reject?{status:422,json:{detail:'合成读取失败'}}:{json:data(selected)});
   }
   if(u.pathname.startsWith('/api/'))return r.fulfill({json:{}});
   if(u.pathname.startsWith('/static/')){
    if(live)return r.continue();
    try{return r.fulfill({contentType:u.pathname.endsWith('css')?'text/css':'text/javascript',body:await readFile('hakoniwa'+u.pathname)});}
    catch{return r.abort();}
   }
   return r.abort();
  });
  await page.goto(origin+root);
  const cell=n=>page.locator('[data-cal-date="'+day(n)+'"]');
  const detail=page.locator('.sp-cal-detail-date');
  await cell(6).focus();
  await page.keyboard.press('ArrowRight');
  await pending.seen;
  const revealed=()=>page.evaluate(()=>window.detailsShown);
  assert.deepEqual(await revealed(),[],'arrow navigation must not reveal the previously loaded day while waiting');
  const outside=page.getByRole('button',{name:'外部导航'});
  await outside.focus();
  pending.release();pending=null;
  await detail.filter({hasText:/7日/}).waitFor();
  assert.equal(await outside.evaluate(el=>el===document.activeElement),true,'slow keyboard navigation must not take back focus once the user leaves the grid');
  assert.deepEqual(await revealed(),[]);

  await cell(7).focus();
  await page.keyboard.press('ArrowRight');
  await detail.filter({hasText:/8日/}).waitFor();
  assert.deepEqual(await revealed(),[]);
  assert.equal(await cell(8).evaluate(el=>el===document.activeElement),true,'normal arrows still follow the selected cell');

  pending=gate();
  await (width<600?cell(9).tap():cell(9).click());
  await pending.seen;
  assert.match(await detail.innerText(),/8日/);
  assert.deepEqual(await revealed(),[],'explicit click waits for the chosen day before revealing anything');
  pending.release();pending=null;
  await detail.filter({hasText:/9日/}).waitFor();
  if(width<600)assert.match((await revealed()).at(-1),/9日/,'successful mobile tap reveals the day that actually loaded');
  const beforeFailure=await revealed();
  reject=true;
  await (width<600?cell(10).tap():cell(10).click());
  await page.getByText('合成读取失败',{exact:true}).waitFor();
  assert.deepEqual(await revealed(),beforeFailure,'a failing tap does not scroll to prior details');
  assert.match(await detail.innerText(),/9日/);
  if(width===1280){
   // An unselected calendar cell may already have keyboard focus when resizing.
   const focused=cell(11);
   await focused.focus();
   await focused.evaluate(e=>{window.calFocusedBeforeResize=e;});
   await page.setViewportSize({width:1280,height:820});
   await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
   assert.equal(await focused.evaluate(e=>e===document.activeElement&&e===window.calFocusedBeforeResize),true);
   assert.equal(await cell(9).getAttribute('aria-pressed'),'true');
  }
  assert.deepEqual(requests,[day(7),day(8),day(9),day(10)]);
  assert.deepEqual(writes,[]);
  assert.deepEqual(errors,[]);
  await page.close();
  console.log('CALENDAR_REVEAL_INTENT',live?'live':'local',width);
 }
}finally{await browser.close();}
