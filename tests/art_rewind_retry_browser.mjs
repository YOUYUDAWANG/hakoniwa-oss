import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {readFile} from 'node:fs/promises';

const {chromium,webkit}=createRequire(import.meta.url)('playwright-core');
const engine=process.env.WEBKIT_PATH?'webkit':'chromium';
const browser=await (engine==='webkit'?webkit.launch({executablePath:process.env.WEBKIT_PATH}):chromium.launch({executablePath:process.env.CHROME_PATH,args:['--no-sandbox','--disable-dev-shm-usage']}));
const origin='https://art-rewind-retry.fixture.test';
const old=process.env.REPRO_OLD==='1';
const root=(process.env.FIXTURE_ROOT||(old?'base':'candidate'))+'/hakoniwa/static/';
const draw='<svg xmlns="http://www.w3.org/2000/svg" width="42" height="85"><rect width="42" height="85" fill="#417673"/></svg>';

try {
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:800},serviceWorkers:'block'});
  const errors=[], blocked=[], seen=new Map();
  const releases=[];
  let opening='';
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
   const req=route.request(), u=new URL(req.url());
   if(u.origin!==origin||req.method()!=='GET'){blocked.push(req.url());return route.abort();}
   if(u.pathname==='/api/music/song-art/gallery')return route.fulfill({json:{items:[
    {song_id:'one',title:'合成曲甲',image_id:101,width:42,height:85},
    {song_id:'two',title:'合成曲乙',image_id:102,width:42,height:85}
   ]}});
   if(/^\/api\/atelier\/images\/\d+\/image$/.test(u.pathname)){
    opening ||= u.pathname;
    const count=(seen.get(u.pathname)||0)+1;
    seen.set(u.pathname,count);
    if(u.pathname!==opening)return route.fulfill({contentType:'image/svg+xml',body:draw});
    if(count===1)return route.fulfill({status:404,body:''});
    const gate=Promise.withResolvers(); releases.push(gate);
    const status=await gate.promise;
    try {return await route.fulfill({status,contentType:status===200?'image/svg+xml':'text/plain',body:status===200?draw:''});}catch {return;}
   }
   if(!u.pathname.startsWith('/static/'))return route.abort();
   let path=u.pathname.slice('/static/'.length);
   if(path.endsWith('/'))path+='index.html';
   try{return route.fulfill({contentType:path.endsWith('.js')?'text/javascript':path.endsWith('.css')?'text/css':'text/html',body:await readFile(root+path)});}
   catch{return route.abort();}
  });
  await page.clock.install();
  await page.goto(origin+'/static/lab/art-rewind/');
  const note=page.locator('#image-note'), retry=page.locator('#retry-image');
  assert.equal(await note.isVisible(),false);
  await page.locator('#library').click();
  await note.waitFor({state:'visible'});
  await page.evaluate(()=>{
   window.fixtureSrcEdits=0;
   new MutationObserver(records=>window.fixtureSrcEdits+=records.length).observe(document.querySelector('#art'),{attributes:true,attributeFilter:['src']});
  });
  const writes=()=>page.evaluate(()=>window.fixtureSrcEdits);
  await retry.click();
  await retry.focus();
  await page.keyboard.press('Enter');
  await page.keyboard.press('Space');
  assert.equal(await retry.evaluate(el=>document.activeElement===el),true);
  if(old){
   assert.equal(await writes(),6);
   assert.equal(await retry.getAttribute('aria-disabled'),null);
   releases.forEach(g=>g.resolve(404));
  }else{
   assert.equal(await writes(),2);
   assert.equal(await retry.getAttribute('aria-disabled'),'true');
   assert.match(await note.innerText(),/正在重试/);
   assert.equal(seen.get(opening),2);
   releases.at(-1).resolve(404);
   await page.waitForFunction(()=>!document.querySelector('#retry-image').hasAttribute('aria-disabled'));
   assert.equal(await retry.evaluate(el=>document.activeElement===el),true);
   const request=page.waitForRequest(req=>req.url().includes(opening));
   await page.keyboard.press('Enter');
   await request;
  }
  if(!old){
   await page.clock.fastForward(8050);
   assert.match(await note.innerText(),/可以再试/);
   assert.equal(await retry.getAttribute('aria-disabled'),null);
   assert.equal(await writes(),4);
   releases.at(-1).resolve(200);
   await note.waitFor({state:'hidden'});
   assert.equal(await page.locator('#prompt').evaluate(el=>document.activeElement===el),true);
   assert.ok(await page.locator('#art').evaluate(el=>el.naturalWidth>0&&!el.hidden));
   await page.locator('#next').click();
   await page.waitForFunction(()=>document.querySelector('#art').complete&&document.querySelector('#art').naturalWidth>0);
   assert.equal(await note.isVisible(),false);
   assert.match(await page.locator('#prompt').innerText(),/哪首歌/);
  }
  assert.deepEqual(blocked,[]);assert.deepEqual(errors,[]);
  console.log(engine,width,old?'REPRODUCED_SIX_SRC_MUTATIONS':'TWO_PER_RETRY; FAILED/8S/LATE_SUCCESS/FOCUS');
  await page.close();
 }
} finally {await browser.close();}
