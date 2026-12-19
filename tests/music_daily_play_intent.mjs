import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const base='http://127.0.0.1:40391';
const fixture=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/space/space-music.css">
<main></main><div id="toast-host" popover="manual"></div><script type="module">
import {buildHomeRecStage} from '/static/space/music-radio-view.js';
import {musicPlayer} from '/static/views/os-music.js';
HTMLMediaElement.prototype.play = () => Promise.resolve();
const played=[];
const play = musicPlayer.play;
musicPlayer.play=(songs,...args)=>{played.push(songs[0].id);return play(songs,...args);};
window.played=played;
const common = {stationsData:{stations:[]},forYou:{daily:null},
 askDaily:()=>fetch('/synthetic/daily').then(r=>r.json()),
 loadForYou:async()=>{},navigate:()=>{},rerender:()=>{window.settled=(window.settled||0)+1;}};
document.querySelector('main').append(...buildHomeRecStage(common));
document.querySelector('#explicit').onclick=()=>musicPlayer.play([{id:'explicit',title:'手选合成曲'}],0);
</script><button id="explicit">手选合成曲</button>`;
const browser=await launchChromium();
try{
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:820}});
  page.setDefaultTimeout(5000);
  const errors=[],unexpected=[];
  const held=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
    const req=route.request(),u=new URL(req.url());
    if(u.origin!==base)return route.abort();
    if(u.pathname==='/fixture')return route.fulfill({contentType:'text/html',body:fixture});
    if(u.pathname==='/synthetic/daily'){
      await new Promise(resolve=>held.push(resolve));
      return route.fulfill({json:{daily:{songs:[{id:'daily',title:'今日合成曲'}]}}});
    }
    if(u.pathname.startsWith('/api/')){
      if(req.method()!=='GET'&&!u.pathname.startsWith('/api/music/sessions/'))unexpected.push(u.pathname);
      return route.fulfill({json:{enabled:false,items:[],songs:[],lines:[],commands:[]}});
    }
    if(req.method()!=='GET'||!u.pathname.startsWith('/static/'))return route.abort();
    const mime=u.pathname.endsWith('.js')?'text/javascript':u.pathname.endsWith('.css')?'text/css':'image/svg+xml';
    try{return route.fulfill({contentType:mime,body:await readFile(new URL('../hakoniwa'+u.pathname,import.meta.url))});}
    catch{return route.abort();}
  });
  await page.goto(base+'/fixture');
  const daily=page.getByRole('button',{name:'播放今日精选',exact:true});
  const request=async()=>{
    const started=page.waitForRequest(r=>r.url().endsWith('/synthetic/daily'));
    await daily.click(); await started;
    for(let i=0;i<40&&!held.length;i++) await new Promise(r=>setTimeout(r,10));
    assert.ok(held.length);
  };
  await request();
  await page.getByRole('button',{name:'手选合成曲'}).click();
  held.shift()();
  await page.waitForFunction(()=>window.settled===1);
  assert.deepEqual(await page.evaluate(()=>played),['explicit'],'the delayed daily list cannot replace an already controlled queue');
  await request();
  held.shift()();
  await page.waitForFunction(()=>window.settled===2);
  assert.deepEqual(await page.evaluate(()=>played),['explicit','daily'],'without newer controls the explicit daily pick still plays');
  assert.deepEqual(errors,[]);
  assert.deepEqual(unexpected,[]);
  console.log('MUSIC_DAILY_PLAY_INTENT',width);
  await page.close();
 }
}finally{await browser.close();}
