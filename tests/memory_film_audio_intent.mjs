import assert from 'node:assert/strict';
import fs from 'node:fs';
import {launchChromium} from './_playwright_helper.mjs';
import {createDemoReel} from '../hakoniwa/static/lab/memory-film/demo-reel.js';

const staticRoot=new URL('../hakoniwa/static/',import.meta.url);
const url='http://127.0.0.1:40241';
const asset='/static/lab/memory-film/index.html';
const reel=createDemoReel();
const first=reel.song_threads[0];
reel.has_real_memories=true;
reel.song_threads=[
 {...first,song_key:'fixture-version-a',song_id:'fixture-a',title:'合成甲曲',artist:'合成甲',stream_url:'/api/music/stream/fixture-a'},
 {...first,song_key:'fixture-version-b',song_id:'fixture-b',title:'合成乙曲',artist:'合成乙',stream_url:'/api/music/stream/fixture-b'},
];
async function prepare(browser,width,respond){
 const context=await browser.newContext({viewport:{width,height:840}});
 context.setDefaultTimeout(3500);
 const requests=[],errors=[];
 await context.route('**/*',route=>{
  const request=route.request(),u=new URL(request.url());
  assert.equal(request.method(),'GET','preview never writes');
  if(u.origin!==url)return route.abort();
  if(u.pathname==='/api/space/memory-film'){ requests.push(u);return respond(route,requests.length); }
  if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset=utf-8><h1>合成登录入口</h1>'});
  if(u.pathname.startsWith('/static/')){
   const f=new URL(u.pathname.slice(8),staticRoot);
   if(f.href.startsWith(staticRoot.href)&&fs.existsSync(f)&&fs.statSync(f).isFile()){
    const kind=f.pathname.endsWith('.js')?'text/javascript':f.pathname.endsWith('.css')?'text/css':'text/html';
    return route.fulfill({contentType:kind,body:fs.readFileSync(f)});
   }
  }
  return route.fulfill({status:404});
 });
 const page=await context.newPage();
 page.setDefaultTimeout(3500);
 page.on('pageerror',e=>errors.push(e.message));
 return {context,page,requests,errors};
}


const browser=await launchChromium();
try {
 for(const width of [390,1280]){
  const {page,context,requests,errors}=await prepare(browser,width,route=>route.fulfill({json:reel}));
  await page.addInitScript(()=>{
    const controls=[];
    let playing=false;
    window.syntheticMedia=controls;
    Object.defineProperty(HTMLMediaElement.prototype,'paused',{get:()=>!playing});
    HTMLMediaElement.prototype.play=function(){
      return new Promise((resolve,reject)=>{
        controls.push({
          src:this.getAttribute('src'),
          start:()=>{playing=true;resolve();},
          reject:()=>reject(new DOMException('older source changed','AbortError')),
        });
      });
    };
    HTMLMediaElement.prototype.pause=function(){playing=false;};
    HTMLMediaElement.prototype.load=function(){};
  });
  await page.goto(url+asset+'?song=fixture-version-a');
  await page.getByRole('button',{name:'轻放 合成甲曲',exact:true}).click();
  await page.getByRole('tab',{name:/合成乙曲/}).click();
  await page.getByRole('button',{name:'轻放 合成乙曲',exact:true}).click();
  assert.deepEqual(await page.evaluate(()=>syntheticMedia.map(x=>x.src)),['/api/music/stream/fixture-a','/api/music/stream/fixture-b']);
  await page.evaluate(()=>syntheticMedia[1].start());
  await page.waitForFunction(()=>!document.querySelector('#audio-pill').hidden);
  await page.evaluate(()=>syntheticMedia[0].reject());
  assert.equal(await page.locator('#audio').getAttribute('src'),'/api/music/stream/fixture-b','late failure does not stop current audio');
  assert.equal(await page.locator('#audio-pill-title').textContent(),'合成乙曲');
  assert.equal(await page.locator('#live-msg').textContent(),'');
  const floatingPause=page.locator('#audio-pill-toggle');
  await floatingPause.focus();
  await page.keyboard.press('Space');
  const resume=page.locator('#view-song').getByRole('button',{name:'轻放 合成乙曲',exact:true});
  assert.ok(await resume.evaluate(button=>button===document.activeElement),'when the floating pause hides itself, resume retains keyboard focus');
  await resume.press('Enter');
  await page.evaluate(()=>syntheticMedia[2].start());
  await floatingPause.waitFor();
  const placeLens=page.locator('.mf-mode-tab[data-mode=place]');
  await placeLens.click();
  await floatingPause.focus();
  await page.keyboard.press('Enter');
  assert.ok(await placeLens.evaluate(tab=>tab===document.activeElement),'pause in another lens must not jump to a hidden control');
  await page.locator('.mf-mode-tab[data-mode=song]').click();
  await page.getByRole('button',{name:'轻放 合成乙曲',exact:true}).click();
  await page.evaluate(()=>syntheticMedia[3].reject());
  await page.getByText('这首暂时未能开始播放，请稍后重试',{exact:true}).waitFor();
  assert.equal(await page.locator('#audio').getAttribute('src'),null,'current failures still clear and report');
  assert.equal(requests.length,1);
  assert.deepEqual(errors,[]);
  await context.close();
  console.log('MEMORY_FILM_AUDIO_INTENT',width);
 }
}finally{await browser.close();}
