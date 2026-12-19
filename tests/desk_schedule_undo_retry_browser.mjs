import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const base=live?'https://hakoniwa.example.com':'http://127.0.0.1:30810';
const fixture='/desk-schedule-fixture';
const assets=JSON.parse(await readFile('hakoniwa/static/dist/manifest.json','utf8'));
const entry=process.env.COMPILED?assets.appJs:'';
const pulse={
 upcoming_schedule:[
  {id:'synthetic-9',title:'合成待撤回日程',start_at:'2026-12-07T11:00:00Z',is_local:true,undo_item_id:9},
  {id:'synthetic-10',title:'合成保留日程',start_at:'2026-12-07T12:00:00Z',is_local:true,undo_item_id:10},
 ],
};
const html=`<!doctype html><meta name="viewport" content="width=device-width"><meta charset="utf-8">
<div id="tabs" hidden></div><main id="page"></main><div id="toast-host" popover="manual"></div>
${entry?`<script type="module" src="${entry}"></script>`:`<script type="module">
import {createDeskView} from '/static/space/desk-view.js';
const v=createDeskView({deskState:{},cartridge:{},companionPulse:${JSON.stringify(pulse)},now:new Date('2026-12-07T10:00:00Z')});
document.querySelector('#page').append(v.root);
</script>`}`;
const browser=await launchChromium();
try{
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:840},reducedMotion:'reduce',serviceWorkers:'block'});
  page.setDefaultTimeout(4000);
  const errors=[],writes=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async r=>{
   const req=r.request(),u=new URL(req.url());
   if(u.origin!==base)return r.abort();
   if(u.pathname===fixture)return r.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/api/space/schedule/undo'&&req.method()==='POST'){
    writes.push(req.postDataJSON().undo_item_id);
    return r.fulfill(writes.length===1?{status:503,json:{detail:'合成撤回失败'}}:{json:{ok:true}});
   }
   if(u.pathname==='/api/space/companion_pulse')return r.fulfill({json:pulse});
   if(u.pathname==='/api/space/bootstrap')return r.fulfill({json:{auth:{logged_in:true,device:'合成设备'},companion_pulse:pulse}});
   if(u.pathname==='/api/auth/state')return r.fulfill({json:{logged_in:true}});
   if(u.pathname.startsWith('/api/')&&req.method()==='GET')return r.fulfill({json:{}});
   if(!u.pathname.startsWith('/static/')||req.method()!=='GET')return r.abort();
   if(live)return r.continue();
   try{return r.fulfill({contentType:u.pathname.endsWith('.js')?'text/javascript':u.pathname.endsWith('.css')?'text/css':'application/octet-stream',body:await readFile('hakoniwa'+u.pathname)});}
   catch{return r.abort();}
  });
  await page.clock.setFixedTime(new Date('2026-12-07T10:00:00Z'));
  await page.goto(base+fixture+'#/space');
  const undo=page.getByRole('button',{name:'撤回日程「合成待撤回日程」',exact:true});
  const failure=page.waitForResponse(r=>r.url().endsWith('/api/space/schedule/undo')&&r.status()===503);
  await undo.click();
  await (await failure).finished();
  await page.locator('#toast-host span').waitFor({state:'visible'});
  assert.ok(await undo.isEnabled(),'failed reminder undo should restore the button without a page refresh');
  assert.deepEqual(writes,[9]);
  const reread=page.waitForResponse(r=>r.url().endsWith('/api/space/companion_pulse'));
  await undo.click();
  await (await reread).finished();
  await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  await undo.waitFor({state:'hidden'});
  await page.getByText('合成保留日程',{exact:true}).waitFor();
  assert.deepEqual(writes,[9,9]);
  assert.deepEqual(errors,[]);
  console.log('DESK_UNDO_RECOVERY_WITH_STALE_READ',live?'live':'source',width);
  await page.close();
 }
}finally{await browser.close();}
