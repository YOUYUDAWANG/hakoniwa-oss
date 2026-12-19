import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const compiled=process.env.COMPILED==='1';
const origin=live?'https://hakoniwa.example.com':'http://127.0.0.1:30846';
const fixture='/__launchpad_reopen';
const assets=JSON.parse(await readFile('hakoniwa/static/dist/manifest.json','utf8'));
const entry=compiled?'<script type="module" src="'+assets.appJs+'"></script>':`<script type="module">
 import spaceView from '/static/space/space-shell.js';
 await spaceView(document.querySelector('#page'));
</script>`;
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/space/space-launchpad.css">
<style>html,body{margin:0}[hidden]{display:none!important}</style><div id="tabs" hidden></div><main id="page"></main>
<button id="outside" style="position:fixed;left:0;bottom:0">外部焦点</button><div id="toast-host" popover="manual"></div>${entry}`;
const browser=await launchChromium();
try{
 for(const width of [390,1280]){
  const height=width===390?460:300;
  const page=await browser.newPage({viewport:{width,height},reducedMotion:'reduce',serviceWorkers:'block'});
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.setDefaultTimeout(6000);
  await page.route('**/*',async route=>{
   const req=route.request(),url=new URL(req.url());
   if(url.origin!==origin||req.method()!=='GET')return route.abort();
   if(url.pathname===fixture)return route.fulfill({contentType:'text/html',body:html});
   if(url.pathname==='/api/space/bootstrap')return route.fulfill({json:{auth:{logged_in:true,device:'合成浏览器'}}});
   if(url.pathname==='/api/auth/state')return route.fulfill({json:{logged_in:true}});
   if(url.pathname.startsWith('/api/'))return route.fulfill({json:{}});
   if(!url.pathname.startsWith('/static/'))return route.abort();
   if(live)return route.continue();
   try{return route.fulfill({contentType:({js:'text/javascript',css:'text/css',svg:'image/svg+xml'})[url.pathname.split('.').at(-1)]||'application/octet-stream',body:await readFile('hakoniwa'+url.pathname)});}
   catch{return route.abort();}
  });
  await page.goto(origin+fixture+'#/space');
  const opener=page.locator('.sp-more-nav-btn');
  const pad=page.getByRole('dialog',{name:'启动台'});
  const search=page.getByRole('textbox',{name:'找一页'});
  const focused=()=>page.waitForFunction(()=>document.activeElement.getAttribute('aria-label')==='找一页');
  await opener.click();
  await focused();
  const old=await pad.evaluate(el=>{el.scrollTop=el.scrollHeight;return el.scrollTop;});
  assert.ok(old>20,'the full real launchpad extends past the test viewport');
  await page.keyboard.press('Escape');
  await pad.waitFor({state:'hidden'});
  assert.equal(await opener.evaluate(el=>el===document.activeElement),true);
  await opener.click();
  await focused();
  assert.equal(await pad.evaluate(el=>el.scrollTop),0,'reopening clears the old scroll along with the old query');
  const location=await search.boundingBox();
  assert.ok(location.y>=0&&location.y+location.height<=height,'the freshly focused field is visible');
  await search.fill('看图');
  assert.equal(await pad.getByRole('button',{name:'看图',exact:true}).isVisible(),true);
  await page.keyboard.press('Escape');
  await page.evaluate(()=>new Promise(resolve=>{
   const trigger=document.querySelector('.sp-more-nav-btn');
   trigger.click();trigger.click();document.getElementById('outside').focus();
   requestAnimationFrame(()=>requestAnimationFrame(resolve));
  }));
  assert.equal(await page.locator('.sp-launchpad').evaluate(el=>el.classList.contains('is-open')),false,'a cancelled show cannot set the open transition class later');
  assert.equal(await page.locator('#outside').evaluate(el=>el===document.activeElement),true);
  assert.deepEqual(errors,[]);
  console.log('LAUNCHPAD_REOPEN_VISIBLE_SEARCH',width,old);
  await page.close();
 }
}finally{await browser.close();}
