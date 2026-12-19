import assert from 'node:assert/strict';
import fs from 'node:fs';
import {launchChromium} from './_playwright_helper.mjs';
import {findListeningEcho} from '../hakoniwa/static/lab/memory-film/listening-echo.js';

const song=(key)=>({song_key:key,title:'同名曲'});
const night=(date,place,key='version-a')=>({date,places:place.map(name=>({name})),songs:[song(key)]});
const first=night('2026-08-27',['站前']);
const contrast=night('2026-09-12',['海边']);
assert.equal(findListeningEcho(first,[first,night('2026-12-06',[]),night('2026-12-03',['站前','山门']),night('2026-12-01',['书店'],'version-b')]),null,
 'do not treat missing locations, a superset of the same place, or a different recording as evidence');
const found=findListeningEcho(first,[first,night('invalid',['海边']),contrast]);
assert.deepEqual([found.date,found.here,found.there,found.shared],['2026-09-12',['站前'],['海边'],['同名曲']]);

const browser=await launchChromium();
const staticRoot=new URL('../hakoniwa/static/',import.meta.url);
const base=process.env.MEMORY_ECHO_LIVE==='1'?'https://hakoniwa.example.com':'http://127.0.0.1:40245';
const real=base.startsWith('https:');
try {
 for(const width of [320,390,1280]){
  const page=await browser.newPage({viewport:{width,height:840},colorScheme:width===390?'light':'dark'});
  page.setDefaultTimeout(4500);
  const apis=[],errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',route=>{
   const req=route.request(),u=new URL(req.url());
   if(u.origin!==base||req.method()!=='GET')return route.abort();
   if(u.pathname.startsWith('/api/')){
    apis.push(u.pathname);
    assert.equal(u.pathname,'/api/space/memory-film','compare adds no new fetch');
    return real?route.continue():route.fulfill({status:401,json:{error:'synthetic'}});
   }
   if(u.pathname.startsWith('/static/')){
    if(real)return route.continue();
    const file=new URL(u.pathname.slice(8),staticRoot);
    if(file.href.startsWith(staticRoot.href)&&fs.existsSync(file)&&fs.statSync(file).isFile()){
     const type=file.pathname.endsWith('.js')?'text/javascript':file.pathname.endsWith('.css')?'text/css':'text/html';
     return route.fulfill({contentType:type,body:fs.readFileSync(file)});
    }
   }
   return route.fulfill({status:404});
  });
  await page.goto(base+'/static/lab/memory-film/index.html?date=2026-11-18');
  const cmp=page.locator('.mf-listening-echo');
  const disclosure=cmp.getByText('同一首歌，两个地方',{exact:true});
  await disclosure.waitFor();
  assert.equal(await cmp.evaluate(el=>el.open),false);
  await disclosure.press('Space');
  assert.equal(await cmp.evaluate(el=>el.open),true,'Space opens the focused comparison instead of changing the page lens');
  assert.equal(await page.locator('#view-night').isVisible(),true);
  assert.equal(await disclosure.evaluate(el=>el===document.activeElement),true);
  await disclosure.press('Space');
  assert.equal(await cmp.evaluate(el=>el.open),false,'Space closes the same focused comparison');
  await disclosure.press('Enter');
  assert.equal(await cmp.evaluate(el=>el.open),true);
  await cmp.getByText('两晚都听了：《橘色电车终点站》',{exact:true}).waitFor();
  assert.equal(await cmp.locator('dd').allTextContents().then(xs=>xs.join('/')),'下北泽 · 世田谷代田/西早稻田');
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  if(process.env.MEMORY_ECHO_SHOT&&width===390)await page.screenshot({path:process.env.MEMORY_ECHO_SHOT,fullPage:true});
  await cmp.getByRole('button',{name:'翻到 08.27',exact:true}).press('Enter');
  assert.equal(await page.locator('.mf-date-big').textContent(),'08.27');
  assert.ok(await page.locator('#stage').evaluate(el=>el===document.activeElement));
  const missing=page.locator('#sprockets .mf-sprocket').first();
  await missing.click();
  assert.equal(await page.locator('.mf-date-big').textContent(),'11.26');
  assert.equal(await cmp.count(),0,'unobserved places do not produce a misleading suggestion');
  assert.deepEqual(apis,['/api/space/memory-film']);
  assert.deepEqual(errors,[]);
  await page.close();
  console.log(real?'LIVE_MEMORY_ECHO':'MEMORY_ECHO',width);
 }
}finally{await browser.close();}
