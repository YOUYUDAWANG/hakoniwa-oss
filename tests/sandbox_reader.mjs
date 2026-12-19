import assert from 'node:assert/strict';
import {launchChromium} from './_playwright_helper.mjs';
const [url,tid]=process.argv.slice(2), browser=await launchChromium();
try {
 const page=await browser.newPage();
 await page.route(url+'/_lab',r=>r.fulfill({contentType:'text/html',body:`<div id="app"></div><script type="module">
 import {createOmniConverse} from '/static/space/omni-converse.js';
 import {createSanctuaryView} from '/static/space/sanctuary-view.js';
 const omni=createOmniConverse();app.append(omni.root);await omni.openThread(${tid});
 for(const slug of ['price-a','price-b']){ const v=createSanctuaryView({initialSlug:slug,embedded:true,companionPulse:{}});v.root.dataset.test=slug;omni.root.append(v.root);}
 </script>`}));
 const visit=()=>page.goto(url+'/_lab');
 await visit();
 let writes=0;page.on('request',r=>{if(r.method()==='PUT')writes++});
 const frame=s=>page.locator('[data-test="'+s+'"] iframe').contentFrame();
 if(process.argv[4]==='restore-ios') {
   const shelf=await page.evaluate(async()=> (await import('/static/space/space-api.js')).fetchSavedCreations());
   assert.equal(shelf.find(c=>c.slug==='price-a')?.shelf_area, 'economy');
   assert.equal(shelf.some(c=>c.slug==='price-b'), false);
   const el=frame('price-a').locator('#people');
   await el.evaluate(e=>new Promise((ok,no)=>{if(e.value==='10')return ok();const t=setTimeout(()=>no(Error('iOS change not visible')),5000);e.addEventListener('input',()=>{clearTimeout(t);ok()},{once:true})}));
   assert.equal(await el.inputValue(),'10'); console.log('Fresh Chrome restored the native WKWebView selection of ten.'); await browser.close();process.exit(0);
 }
 const move=async(s,num)=>{
   const saved=page.waitForResponse(r=>r.request().method()==='PUT'&&r.url().endsWith('/kv/chat_controls'));
   const el=frame(s).locator('#people');
   await el.focus();await el.press(num>7?'ArrowRight':'ArrowLeft');
   assert.equal((await saved).status(),200);assert.equal(await el.inputValue(),String(num));
 };
 await frame('price-a').locator('#local').press('ArrowRight');assert.equal(writes,0);
 await move('price-a',8);await move('price-b',6);
 await visit();
 await page.waitForFunction(()=>document.querySelectorAll('iframe').length===2);
 await frame('price-a').locator('#people').evaluate(e=>new Promise((ok,no)=>{if(e.value==='8')return ok();let tm=setTimeout(()=>no(Error('未恢复')),4000);e.addEventListener('input',()=>{clearTimeout(tm);ok()},{once:true})}));
 assert.equal(await frame('price-a').locator('#people').inputValue(),'8');
 assert.equal(await frame('price-b').locator('#people').inputValue(),'6');
 const saved=page.waitForResponse(r=>r.request().method()==='PUT'&&r.url().endsWith('/kv/chat_controls'));
 await frame('price-a').locator('#people').press('ArrowRight');assert.equal((await saved).status(),200);
 const sent=page.waitForRequest(r=>r.method()==='POST'&&(r.url().includes('/messages')||r.url().endsWith('/bubble')));
 await page.route(/\/api\/chat\/(?:bubble|threads\/\d+\/messages)$/,route=>route.request().method()==='POST'?route.fulfill({status:409,body:'end of client request probe'}):route.continue());
 const input=page.locator('textarea').first();await input.fill('现在我选了几个人？');await input.press('Enter');
 const body=(await sent).postDataJSON();assert.deepEqual(body.kit_snapshot.state,{people:9});assert.equal(body.kit_snapshot.slug,'price-a');assert.equal(body.kit_snapshot.version,1);console.log('Two separate opaque frames persisted 8/6. Fresh browser page restored both. Typed send bound price-a v1 with 9; unmarked local control produced zero writes.');
} finally {await browser.close()}
