import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';
import {createDemoReel} from '../hakoniwa/static/lab/memory-film/demo-reel.js';

const live=process.argv.includes('--live');
const origin=live?'https://hakoniwa.example.com':'http://127.0.0.1:41031';
const dir='/static/lab/memory-film/';
const browser=await launchChromium();
try{
 for(const [width,scheme] of [[320,'dark'],[390,'light'],[1280,'dark']]){
  const context=await browser.newContext({viewport:{width,height:810},hasTouch:width<600,isMobile:width<600,colorScheme:scheme,reducedMotion:'reduce'});
  const page=await context.newPage();
  page.setDefaultTimeout(4500);
  const writes=[],errors=[],media=[],reel=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url());
   if(u.origin!==origin)return route.abort();
   if(req.method()!=='GET'){writes.push(u.pathname);return route.abort();}
   if(req.resourceType()==='media'){media.push(u.pathname);return route.abort();}
   if(u.pathname==='/api/space/memory-film'){reel.push(u.pathname);return route.fulfill({status:401,json:{}});}
   if(!u.pathname.startsWith(dir)&&!['/static/space/space-appearance.js','/static/space/focus-modality.js','/static/lab/ramble-return.js'].includes(u.pathname))return route.abort();
   if(live)return route.continue();
   const mime=u.pathname.endsWith('.js')?'text/javascript':u.pathname.endsWith('.css')?'text/css':'text/html';
   return route.fulfill({contentType:mime,body:await readFile(new URL('../hakoniwa'+u.pathname,import.meta.url))});
  });
  await page.goto(origin+dir+'index.html?from=ramble');
  const activate=button=>width<600?button.tap():button.press('Enter');
  const draw=page.getByRole('button',{name:'抽一晚',exact:true});
  await draw.waitFor();
  const current=()=>page.locator('#sprockets [aria-selected="true"]').getAttribute('data-index');
  const total=await page.locator('#sprockets button').count();
  assert.ok(total>=3);
  const first=await current();
  const stageTop=()=>page.locator('#stage').evaluate(e=>e.offsetTop);
  const atRest=await stageTop();
  const snapshot=new Set([first]);
  for(let i=1;i<total;i++){
   await activate(draw);
   const next=await current();
   assert.equal(await stageTop(),atRest,'drawing a new night must not shift the stage below the source controls');
   assert.equal(snapshot.has(next),false,'draw without repeats until the reel has been visited');
   snapshot.add(next);
   assert.match(await page.locator('#draw-night-status').textContent(),/抽到了 .* 的底片/);
   assert.equal(new URL(page.url()).searchParams.get('from'),'ramble');
   assert.equal(await draw.evaluate(e=>document.activeElement===e),true);
  }
  const last=await current();
  await activate(draw);
  assert.notEqual(await current(),last,'a new cycle still cannot stay on the current night');
  assert.equal(await page.locator('#draw-night-status').getAttribute('role'),'status');
  const pos=await draw.boundingBox(), prev=await page.locator('#btn-prev').boundingBox(), next=await page.locator('#btn-next').boundingBox();
  assert.ok(pos.x+pos.width<=width&&prev.x>=0&&next.x+next.width<pos.x);
  if(width<600)assert.ok(pos.height>=44);
  await activate(page.locator('#btn-posture'));
  assert.equal(await draw.isVisible(),false);
  await activate(page.locator('#btn-posture'));
  assert.equal(await draw.isVisible(),true);
  await activate(page.locator('#mode-song'));
  assert.equal(await draw.isVisible(),false);
  await activate(page.locator('#mode-night'));
  assert.equal(await draw.isVisible(),true);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true);
  assert.equal(reel.length,1,'drawing never requests additional history');
  assert.deepEqual(writes,[]);
  assert.deepEqual(media,[]);
  assert.deepEqual(errors,[]);
  await context.close();
  console.log('MEMORY_FILM_DRAW',live?'live':'local',width,scheme);
 }
 // A permitted one-night reel has no destination to draw. Never fall back to a made-up frame.
 const context=await browser.newContext({viewport:{width:390,height:810}});
 const page=await context.newPage();
 page.setDefaultTimeout(4500);
 const fixture=createDemoReel();
 fixture.has_real_memories=true;
 fixture.is_demo=false;
 fixture.nights=fixture.nights.slice(0,1);
 await page.route('**/*',async route=>{
  const req=route.request(),u=new URL(req.url());
  if(u.origin!==origin||req.method()!=='GET'||req.resourceType()==='media')return route.abort();
  if(u.pathname==='/api/space/memory-film')return route.fulfill({json:fixture});
  if(!u.pathname.startsWith(dir)&&!['/static/space/space-appearance.js','/static/space/focus-modality.js','/static/lab/ramble-return.js'].includes(u.pathname))return route.abort();
  if(live)return route.continue();
  const mime=u.pathname.endsWith('.js')?'text/javascript':u.pathname.endsWith('.css')?'text/css':'text/html';
  return route.fulfill({contentType:mime,body:await readFile(new URL('../hakoniwa'+u.pathname,import.meta.url))});
 });
 try {
  await page.goto(origin+dir+'index.html');
  await page.locator('#strip-counter').filter({hasText:'01 / 01'}).waitFor();
  assert.equal(await page.locator('#btn-draw-night').isVisible(),false);
 } finally {
  await context.close();
 }
}finally{await browser.close();}
