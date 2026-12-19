import assert from 'node:assert/strict';
import fs from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';

const root=new URL('../hakoniwa/static/',import.meta.url);
const base='http://127.0.0.1:30794';
const browser=await launchChromium();
try {
  const page=await browser.newPage();
  page.setDefaultTimeout(4000);
  let persisted='film', releaseFirst, failNext=false;
  const firstPause=new Promise(resolve=>{releaseFirst=resolve;});
  const writes=[], fills=[], errors=[];
  const labels={film:'胶片',cel:'赛璐璐',ink:'水墨'};
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
    const req=route.request(),u=new URL(req.url());
    if(u.origin!==base)return route.abort();
    if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:`<!doctype html><meta charset="utf-8"><div id="toast-host" popover="manual"></div><main></main><script type="module">
      import {buildAlbumArtSeriesBar} from '/static/space/music-art-gallery.js';
      globalThis.mount=()=>document.querySelector('main').replaceChildren(buildAlbumArtSeriesBar({album:{id:'a'},songs:[{id:'one'}]}));
      mount();
    </script>`});
    if(u.pathname==='/static/views/os-music.js')return route.fulfill({contentType:'text/javascript',body:'export const musicPlayer={};'});
    if(u.pathname==='/static/space/music-song-art.js')return route.fulfill({contentType:'text/javascript',body:`
      export const STYLE_CATALOG=[['film','胶片'],['cel','赛璐璐'],['ink','水墨']];
      export const selectSongArt=()=>{},setSongArtCover=()=>{},archiveSongArtImage=()=>{},deleteSongArtImage=()=>{},resolveSongArtOrientation=()=>{},songArtItemOrientation=()=>{};
      export const repairSongArtImage=()=>{},loadSongArtImages=()=>{},songArtMeta=()=>{},subscribeSongArtState=()=>{},REPAIR_QUICK_CHIPS=[];
    `});
    if(u.pathname.endsWith('/prefs')){
      if(req.method()==='POST'){
        const key=req.postDataJSON().style_key;
        writes.push(key);
        if(writes.length===1)await firstPause;
        if(failNext){failNext=false;return route.fulfill({status:422,json:{ok:false,error:'保存失败合成'}});}
        persisted=key;
      }
      return route.fulfill({json:{ok:true,style_key:persisted,style_label:labels[persisted]||''}});
    }
    if(u.pathname.endsWith('/fill')){
      fills.push(req.postDataJSON().style_key);
      return route.fulfill({json:{ok:true,total_tracks:1,queued:0}});
    }
    if(u.pathname.startsWith('/static/')&&u.pathname.endsWith('.js')){
      const f=new URL(u.pathname.slice('/static/'.length),root);
      if(f.href.startsWith(root.href)&&fs.existsSync(f))return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const style=key=>page.getByRole('button',{name:'专辑画风 · '+labels[key],exact:true});
  const fill=page.getByRole('button',{name:'补画未画曲目'});
  await style('film').click();
  await page.getByRole('button',{name:'赛璐璐',exact:true}).click();
  await page.getByRole('button',{name:'水墨',exact:true}).click();
  await page.waitForTimeout(150);
  assert.deepEqual(writes,['cel'],'save of a newer style must not overtake the earlier save on the server');
  assert(await fill.isDisabled(),'do not generate with an unconfirmed style, or implicitly retry a write');
  await page.evaluate(()=>mount());
  releaseFirst();
  await style('ink').waitFor();
  assert.deepEqual(writes,['cel','ink']);
  assert.equal(persisted,'ink','remount observes the newer persisted selection');
  await style('ink').click();
  failNext=true;
  await page.getByRole('button',{name:'胶片',exact:true}).click();
  await page.getByText('保存失败合成',{exact:true}).waitFor();
  assert.equal(persisted,'ink');
  assert.deepEqual(fills,[],'a save failure cannot start a fill');
  const fillReceipt=page.waitForResponse(r=>r.url().endsWith('/fill'));
  await fill.click();
  await fillReceipt;
  assert.deepEqual(fills,['ink'],'explicit fill uses the last confirmed style');
  assert.deepEqual(errors,[]);
} finally{await browser.close();}
