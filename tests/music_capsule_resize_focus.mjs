import assert from 'node:assert/strict';
import {launchChromium} from './_playwright_helper.mjs';
import {readFile} from 'node:fs/promises';
const base='http://127.0.0.1:40432';
const html=`<!doctype html><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/space/space-music-chrome.css">
<div class="hk-space-root" data-posture="home"><button id="outside">另一个导航</button><header class="sp-topbar"><div class="sp-top-left"><button class="spm-topline">合成歌曲</button></div></header></div>
<script type="module">
import * as capsule from '/static/space/music-capsule.js';
import {musicPlayer} from '/static/views/os-music.js';
const wide=capsule.createMusicCapsule({inline:true}), compact=capsule.createMusicCapsule();
document.querySelector('.sp-top-left').append(wide.root);
document.querySelector('.sp-topbar').append(compact.root);
capsule.linkMusicCapsuleFocus?.(wide,compact);
HTMLMediaElement.prototype.play=async()=>{};
musicPlayer.play([{id:'fixture',title:'合成歌曲'}],0);
</script>`;
const browser=await launchChromium();
try{
 const page=await browser.newPage({viewport:{width:1280,height:820}});
 await page.route('**/*',async route=>{
  const request=route.request(),u=new URL(request.url());
  if(u.origin!==base)return route.abort();
  if(u.pathname==='/fixture')return route.fulfill({contentType:'text/html',body:html});
  if(u.pathname.startsWith('/api/'))return route.fulfill({json:{enabled:false,items:[],commands:[]}});
  if(!u.pathname.startsWith('/static/')||request.method()!=='GET')return route.abort();
  try{return route.fulfill({contentType:u.pathname.endsWith('.js')?'text/javascript':'text/css',body:await readFile(new URL('../hakoniwa'+u.pathname,import.meta.url))});}
  catch{return route.abort();}
 });
 await page.goto(base+'/fixture');
 const left=page.locator('.spm-capsule-inline').getByRole('button',{name:'下一首'});
 const right=page.locator('.spm-capsule').getByRole('button',{name:'下一首'});
 await left.focus();
 await page.setViewportSize({width:1080,height:820});
 await page.waitForFunction(()=>document.activeElement.closest('.spm-capsule'));
 assert.equal(await right.evaluate(e=>e===document.activeElement),true);
 await page.setViewportSize({width:1280,height:820});
 await page.waitForFunction(()=>document.activeElement.closest('.spm-capsule-inline'));
 assert.equal(await left.evaluate(e=>e===document.activeElement),true);
 const outside=page.locator('#outside');
 await outside.focus();
 await page.setViewportSize({width:1080,height:820});
 await right.waitFor();
 assert.equal(await outside.evaluate(e=>e===document.activeElement),true);
 await right.focus();
 await right.evaluate(e=>e.blur());
 await page.setViewportSize({width:1280,height:820});
 await left.waitFor();
 assert.equal(await page.evaluate(()=>document.activeElement===document.body),true,'ordinary blur is not a resize hand-off');
 console.log('MUSIC_CAPSULE_RESIZE_FOCUS');
}finally{await browser.close();}
