import assert from 'node:assert/strict';
import fs from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';
const root=new URL('../hakoniwa/static/',import.meta.url);
const base='http://127.0.0.1:30801';
const browser=await launchChromium();
try {
 const page=await browser.newPage({viewport:{width:390,height:844}});
 page.setDefaultTimeout(5000);
 const errors=[];
 let start,release;
 const seen=new Promise(resolve=>{start=resolve;});
 const held=new Promise(resolve=>{release=resolve;});
 page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/*',async route=>{
  const p=new URL(route.request().url());
  if(p.origin!==base)return route.abort();
  if(p.pathname==='/')return route.fulfill({contentType:'text/html',body:`<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div><script type="module">
    import {buildThatDaySection} from '/static/space/review-that-day.js';
    const items=[{kind:'song',title:'先点的一首',song_id:'first'},{kind:'song',title:'后来的一首',song_id:'later'}];
    const chapters=[{id:1,title:'合成章节',artifacts:items},{id:2,title:'另一个时段',artifacts:[{kind:'song',title:'无法播放',song_id:'broken'}]}];
    const make=()=>buildThatDaySection({page:{techo:{chapters}}},{date:'2026-12-06',llmReady:false});
    document.body.append(make());
  </script>`});
  if(p.pathname==='/static/views/os-music.js')return route.fulfill({contentType:'text/javascript',body:`
    globalThis.plays=[]; globalThis.control=0;
    export const musicPlayer={
      controlVersion:()=>globalThis.control,
      current:()=>({id:globalThis.plays.at(-1)}),
      play:async tracks=>{++globalThis.control;globalThis.plays.push(tracks[0].id);return {ok:tracks[0].id!=='broken'};},
    };
  `});
  if(p.pathname.startsWith('/api/music/song/')){
   const id=p.pathname.split('/').at(-1);
   if(id==='first'){start();await held;}
   return route.fulfill({json:{song:{id}}});
  }
  if(p.pathname.startsWith('/static/')){
   const f=new URL(p.pathname.slice('/static/'.length),root);
   if(f.href.startsWith(root.href)&&fs.existsSync(f))return route.fulfill({body:fs.readFileSync(f),contentType:'text/javascript'});
  }
  return route.fulfill({status:404});
 });
 await page.goto(base);
 await page.getByRole('button',{name:/先点的一首/}).click();
 await seen;
 await page.getByRole('button',{name:/后来的一首/}).click();
 await page.getByText('正在播放《后来的一首》',{exact:true}).waitFor();
 const late=page.waitForResponse(r=>r.url().endsWith('/first'));
 release();
 await late;
 await page.waitForTimeout(150);
 assert.deepEqual(await page.evaluate(()=>plays),['later'],'a differently chosen later song is not replaced by stale review metadata');
 await page.getByRole('button',{name:/无法播放/}).click();
 await page.getByText('暂时没能播放这首歌',{exact:true}).waitFor();
 assert.equal(await page.getByText('正在播放《无法播放》',{exact:true}).count(),0);
 assert.deepEqual(errors,[]);
} finally {await browser.close();}
