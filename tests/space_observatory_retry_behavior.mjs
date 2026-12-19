import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';
const live=process.argv.includes('--live');
const base=live?'https://hakoniwa.example.com':'http://127.0.0.1:30748';
const fixture='/__dot_observatory_retry';
const obsModule=process.env.OBS_CHUNK||'/static/space/observatory-view.js';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<button id="outside">外部按钮</button><div id="toast-host" popover="manual"></div>
<script type="module">
import {fetchObservatorySnapshot} from '/static/space/space-api.js';
import {createObservatoryView} from '${obsModule}';
const initial = await fetchObservatorySnapshot();
const view=createObservatoryView({snapshot:initial,initialBoard:'economy',companionPulse:{}});
document.body.append(view.root);
window.fixtureUpdate = ()=>view.update({generatedAt:'2026-12-07T05:10:00+09:00',personalFinance:{monthSpent:987,monthSpentByCurrency:{JPY:987},monthSpentInJpy:true,budgetTotal:2000}}, {});
</script>`;
const browser=await launchChromium();
try {
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:840}});
  page.on('pageerror',e=>errors.push(e.message));
  page.setDefaultTimeout(3200);
  const errors=[], stop=Promise.withResolvers(), requested=Promise.withResolvers();
  let hits=0;
  await page.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url());
   if(u.origin!==base || req.method()!=='GET')return route.abort();
   if(u.pathname===fixture)return route.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/api/observatory/snapshot'){
    if(++hits===1)return route.fulfill({status:500,json:{error:'synthetic offline'}});
    requested.resolve();
    await stop.promise;
    return route.fulfill({json:{generated_at:'2026-12-07T05:00:00+09:00',personal_finance:{month_spent:456,month_spent_by_currency:{JPY:456},month_spent_in_jpy:true}}});
   }
   if(u.pathname.startsWith('/api/'))return route.fulfill({json:{}});
   if(u.pathname.startsWith('/static/')&&u.pathname.endsWith('.js')){
    if(live)return route.continue();
    return route.fulfill({contentType:'text/javascript',body:await readFile('hakoniwa'+u.pathname)});
   }
   return route.fulfill({status:404});
  });
  await page.goto(base+fixture);
  const retry=page.getByRole('button',{name:'重试',exact:true});
  await retry.press('Enter');
  await Promise.race([requested.promise,new Promise((_,reject)=>setTimeout(()=>reject(new Error('manual retry reused the cached failure instead of making a request')),1000))]);
  assert.ok(await retry.evaluate(el=>el===document.activeElement),'focus stays on retry while reading');
  await page.keyboard.press('Space');
  assert.equal(hits,2,'one explicit retry, no repeat while pending');
  if(width===1280){
   await page.locator('#outside').focus();
   await page.evaluate(()=>window.fixtureUpdate());
  }
  const delivered=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/observatory/snapshot');
  stop.resolve();
  await delivered;
  const obs=page.locator('.sp-obs-posture');
  if(width===1280){
   await obs.getByText(/987/).first().waitFor();
   await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
   assert.doesNotMatch(await obs.innerText(),/456/,'late retry cannot overwrite the newer model');
   assert.ok(await page.locator('#outside').evaluate(el=>el===document.activeElement),'background result cannot steal focus');
  }else{
   await obs.getByText(/456/).first().waitFor();
   assert.ok(await obs.evaluate(el=>el===document.activeElement),'focus moves into the recovered board');
  }
  assert.deepEqual(errors,[]);
  console.log('OBSERVATORY_FRESH_RETRY',width);
  await page.close();
 }
}finally{await browser.close();}
