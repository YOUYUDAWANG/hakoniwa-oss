import assert from 'node:assert/strict';
import fs from 'node:fs';
import {launchChromium} from './_playwright_helper.mjs';
const base='http://127.0.0.1:40432';
const svg='<svg xmlns="http://www.w3.org/2000/svg" width="160" height="100"><rect width="160" height="100" fill="navy"/></svg>';
const body=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<div id="toast-host" popover="manual"></div><div id="host"></div>
<script type="module">import space from '/static/space/space-shell.js';
await space(document.querySelector('#host'));document.documentElement.dataset.ready='1';</script>`;
const browser=await launchChromium();
try{
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:860},reducedMotion:'reduce'});
  const errors=[],works=[],refs=[];
  let uploaded=0;
  page.setDefaultTimeout(6500);
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url());
   if(u.origin!==base)return route.abort();
   if(u.pathname==='/fixture')return route.fulfill({contentType:'text/html',body});
   if(u.pathname==='/static/drawing.svg')return route.fulfill({contentType:'image/svg+xml',body:svg});
   if(u.pathname==='/api/nijika/drawings')return route.fulfill({json:{drawings:[{id:810,url:'/static/drawing.svg',note:'合成送画'}]}});
   if(u.pathname==='/api/atelier/images'&&req.method()==='POST'){
     uploaded++;
     return route.fulfill({json:{id:811}});
   }
   if(u.pathname==='/api/atelier/works'&&req.method()==='POST'){
    refs.push(req.postDataJSON().refs);
    return new Promise(resolve=>works.push(async ()=>{
      await route.fulfill({json:{work:{id:822}}});resolve();
    }));
   }
   if(u.pathname==='/api/atelier/works/822')return route.fulfill({json:{work:{id:822,title:'合成送画',refs:[]},versions:[]}});
   if(u.pathname.startsWith('/api/'))return route.fulfill({json:{items:[],works:[],images:[],files:[],paths:[],songs:[]}});
   if(!u.pathname.startsWith('/static/')||req.method()!=='GET')return route.abort();
   const f='hakoniwa'+u.pathname;
   if(!fs.existsSync(f)||!fs.statSync(f).isFile())return route.fulfill({status:404});
   return route.fulfill({contentType:f.endsWith('.js')?'text/javascript':f.endsWith('.css')?'text/css':'application/octet-stream',body:fs.readFileSync(f)});
  });
  const posture=async value=>page.waitForFunction(value=>document.querySelector('.hk-space-root')?.dataset.posture===value,value);
  const gallery=async ()=>{
   await page.evaluate(()=>{location.hash='#/space/gallery';});
   await posture('gallery');
   await page.getByRole('tab',{name:'画作',exact:true}).click();
   await page.getByRole('listitem',{name:'合成送画',exact:true}).click();
   await page.getByRole('button',{name:'在画桌里接着改',exact:true}).click();
  };
  const pending=async n=>{
   for(let i=0;i<100&&works.length<n;i++)await new Promise(r=>setTimeout(r,30));
   assert.equal(works.length,n);
  };
  await page.goto(base+'/fixture#/space/gallery');
  await page.locator('html[data-ready="1"]').waitFor({state:'attached'});
  await gallery();await pending(1);
  await page.locator('[data-posture-tab="music"]').click();
  await posture('music');
  const response=page.waitForResponse(r=>r.url().endsWith('/api/atelier/works')&&r.request().method()==='POST');
  await works[0]();await response;
  await page.waitForFunction(()=>document.querySelector('.hk-space-root')?.dataset.posture==='atelier'
    || document.querySelector('#toast-host')?.textContent.includes('已存到画桌'));
  assert.equal(await page.locator('.hk-space-root').getAttribute('data-posture'),'music',
    'a late gallery receipt must not override the newer choice to enter music');
  await page.getByRole('button',{name:'打开作品',exact:true}).click();
  await posture('atelier');
  assert.equal(works.length,1,'the explicit action opens the saved work without saving again');
  await gallery();await pending(2);
  await page.locator('[data-posture-tab="music"]').click();await posture('music');
  await page.evaluate(()=>{location.hash='#/space/gallery';});await posture('gallery');
  await works[1]();
  await page.locator('#toast-host:popover-open').getByRole('button',{name:'打开作品',exact:true}).waitFor();
  assert.equal(await page.locator('.hk-space-root').getAttribute('data-posture'),'gallery',
    'returning to gallery is a new visit, not permission for the old receipt to move it');
  await gallery();await pending(3);await works[2]();await posture('atelier');
  assert.deepEqual(refs,Array.from({length:3},()=>[{image_id:811,role:'base'}]));
  assert.equal(uploaded,3);
  assert.deepEqual(errors,[]);
  console.log('GALLERY_CONTINUE_PRESERVES_NEWER_POSTURE',width);
  await page.close();
 }
}finally{await browser.close();}
