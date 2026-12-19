import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const base=live?'https://hakoniwa.example.com':'http://127.0.0.1:40681';
const dist='/static/lab/ephemeral/';
const browser=await launchChromium();
const gate=()=>{let release;const wait=new Promise(r=>{release=r});return {wait,release};};
try {
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:840},reducedMotion:'reduce'});
  page.setDefaultTimeout(4500);
  const errors=[],writes=[];
  page.on('pageerror',e=>errors.push(e.message));
  const row=(slug,title)=>({slug,title,kind:'mini_tool',version:1,code_html:'<h1>'+title+'</h1>',lifecycle:{ephemeral:true,status:'active'}});
  const entries=[row('fixture-a','合成甲章'),row('fixture-b','合成乙章'),row('fixture-c','合成丙章')];
  const delay=gate(),almost=gate();
  let failB=true,slowAgain=false,failState=false,guest=false,delayedFirst=null;
  await page.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url());
   if(u.origin!==base)return route.abort();
   if(req.method()!=='GET'){writes.push(u.pathname);return route.abort();}
   if(u.pathname==='/api/sanctuary/ephemeral')return route.fulfill(guest ? {status:401,json:{}} : {json:{active:entries,archived:[]}});
   if(u.pathname.startsWith('/api/sanctuary/creations/')){
    if(u.pathname.endsWith('/kv'))return route.fulfill(failState && u.pathname.endsWith('/fixture-b/kv') ? {status:503,json:{error:'fixture_state_unavailable'}} : {json:{data:{}}});
    const slug=u.pathname.split('/').at(-1);
    if(slug==='fixture-a'&&delayedFirst)await delayedFirst.wait;
    if(slug==='fixture-b'&&failB){await delay.wait;return route.fulfill({status:503,json:{error:'fixture_unavailable'}});}
    if(slug==='fixture-b'&&slowAgain)await almost.wait;
    return route.fulfill({json:entries.find(item=>item.slug===slug)});
   }
   if(u.pathname.startsWith(dist)){
    if(live)return route.continue();
    const name=u.pathname.endsWith('/')?'index.html':u.pathname.split('/').at(-1);
    return route.fulfill({contentType:name.endsWith('.css')?'text/css':name.endsWith('.js')?'text/javascript':'text/html',body:await readFile('hakoniwa'+dist+name)});
   }
   return route.abort();
  });
  await page.goto(base+dist);
  const title=page.locator('#stage-title');
  const selected=()=>page.locator('.ep-item.is-selected').getAttribute('data-slug');
  const choose=async slug=>{
   if(width===390){
    const toggle=page.locator('#rail-toggle');
    if((await toggle.getAttribute('aria-expanded'))!=='true')await toggle.click();
    await page.locator('#rail[aria-modal="true"]').waitFor();
   }
   await page.locator('button[data-slug="'+slug+'"]').click();
  };
  const text=async name=>page.frameLocator('#instrument-frame').getByText(name,{exact:true}).waitFor();
  await text('合成甲章');
  const previous=await page.locator('#instrument-frame').elementHandle();
  const request=page.waitForRequest(r=>r.url().endsWith('/fixture-b'));
  await choose('fixture-b');
  await request;
  assert.equal(await selected(),'fixture-a','waiting for data does not select a chapter not yet opened');
  assert.equal(await title.textContent(),'合成甲章');
  assert.ok(await previous.evaluate(el=>el.isConnected));
  delay.release();
  const retry=page.getByRole('button',{name:'重试打开章节',exact:true});
  await retry.waitFor();
  assert.equal(await selected(),'fixture-a');
  assert.equal(await title.textContent(),'合成甲章');
  assert.ok(await previous.evaluate(el=>el.isConnected),'a transient failure leaves the instrument mounted');
  if(process.env.DOT_EPHEMERAL_SHOTS)await page.screenshot({path:`${process.env.DOT_EPHEMERAL_SHOTS}/switch-${width}.png`});
  failB=false;
  failState=true;
  const stateFailure=page.waitForResponse(r=>r.url().endsWith('/fixture-b/kv')&&r.status()===503);
  await retry.press('Enter');
  await stateFailure;
  await page.getByText('没能打开「合成乙章」。',{exact:true}).waitFor();
  assert.equal(await selected(),'fixture-a','a missing chapter state must not be mistaken for an empty state');
  assert.ok(await previous.evaluate(el=>el.isConnected));
  failState=false;
  await retry.press('Enter');
  await text('合成乙章');
  assert.equal(await selected(),'fixture-b');
  assert.equal(await title.textContent(),'合成乙章');
  assert.ok(await title.evaluate(el=>el===document.activeElement));
  await choose('fixture-a');
  await text('合成甲章');
  slowAgain=true;
  const older=page.waitForRequest(r=>r.url().endsWith('/fixture-b'));
  await choose('fixture-b');
  await older;
  await choose('fixture-c');
  await text('合成丙章');
  const late=page.waitForResponse(r=>r.url().endsWith('/fixture-b'));
  almost.release();
  await (await late).finished();
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  await page.waitForFunction(()=>document.querySelector('#stage-title').textContent==='合成丙章');
  assert.equal(await selected(),'fixture-c');
  // Demo instruments are not kept mounted when switching to the online shelf.
  guest=true;
  await page.reload();
  await page.getByRole('link',{name:'登录箱庭',exact:true}).waitFor();
  await page.locator('#stage-head').waitFor();
  const demoFrame=await page.locator('#instrument-frame').elementHandle();
  delayedFirst=gate();
  guest=false;
  const initialRequest=page.waitForRequest(r=>r.url().endsWith('/fixture-a'));
  await page.locator('#retry-online').click();
  await initialRequest;
  assert.equal(await demoFrame.evaluate(el=>el.isConnected),false);
  delayedFirst.release();
  await text('合成甲章');
  assert.deepEqual(writes,[]);
  assert.deepEqual(errors,[]);
  console.log('EPHEMERAL_SELECTION_RECEIPT',width);
  await page.close();
 }
} finally { await browser.close(); }
