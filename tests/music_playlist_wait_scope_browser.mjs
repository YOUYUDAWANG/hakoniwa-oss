import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';

const root=fileURLToPath(new URL('../hakoniwa/static/',import.meta.url));
const base='http://127.0.0.1:31952';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<main class="hk-space-root"></main><div id="toast-host" popover="manual"></div>
<script type="module">
import {createLibrary} from '/static/space/music-library.js';
const l=window.lib=createLibrary();
document.querySelector('main').append(l.side,l.main);
</script>`;
const deferred=()=>{let resolve;const promise=new Promise(r=>{resolve=r;});return {promise,resolve};};
const playlist=(id, waiting, message='正在整理合成曲目')=>({
  playlist:{id,name:'合成歌单 '+id},songs:waiting?[]:[{id:'synthetic-'+id,title:'合成已入库 '+id}],
  waiting:waiting?[{id:'waiting-'+id,title:'合成待入库 '+id,status:'waiting',message}]:[],
});
const browser=await launchChromium();
try {
  for (const width of [390,1280]) {
    const page=await browser.newPage({viewport:{width,height:840}});
    page.setDefaultTimeout(5000);
    await page.addInitScript(()=>{
      const timers=new Map(), set=window.setTimeout, clear=window.clearTimeout;
      let n=-1;
      window.setTimeout=(fn,ms,...args)=>{
        if(ms!==30000) return set(fn,ms,...args);
        timers.set(n,()=>fn(...args));return n--;
      };
      window.clearTimeout=(id)=>{ if (id<0) timers.delete(id); else clear(id); };
      window.pollCount=()=>timers.size;
      window.runPoll=()=>{
        const first=timers.keys().next();
        if(first.done)return false;
        const fn=timers.get(first.value);timers.delete(first.value);fn();
        return true;
      };
    });
    const counts={}, errors=[], outbound=[];
    const hitA=deferred(), freeA=deferred(), hitC=deferred(), freeC=deferred();
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*', async route=>{
      const req=route.request(), u=new URL(req.url());
      if(u.origin!==base){outbound.push(u.href);return route.abort();}
      if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
      if(/^\/api\/music\/sessions\/[a-f0-9-]+$/.test(u.pathname))return route.fulfill({json:{}});
      if(req.method()!=='GET'){outbound.push(req.method()+' '+u.pathname);return route.abort();}
      const id=u.pathname.match(/^\/api\/music\/playlist\/([A-E])$/)?.[1];
      if(id){
        const n=counts[id]=(counts[id]||0)+1;
        if(id==='A' && n===1){hitA.resolve();await freeA.promise;}
        if(id==='C' && n===2){hitC.resolve();await freeC.promise;return route.fulfill({json:playlist(id,false)});}
        const waiting=(id==='B'||id==='E')?n===1:id==='C';
        return route.fulfill({json:playlist(id,waiting,id==='C'&&n>=3?'现在这轮的曲目':'正在整理合成曲目')});
      }
      if(u.pathname.startsWith('/api/'))return route.fulfill({json:{}});
      if(u.pathname.startsWith('/static/')&&u.pathname.endsWith('.js')){
        const f=path.resolve(root,u.pathname.slice('/static/'.length));
        if(f.startsWith(root)&&fs.existsSync(f))return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f)});
      }
      return route.fulfill({status:404});
    });
    const go=(id,push=true)=>page.evaluate(([id,push])=>window.lib.navigate('playlist',id,{user:true,push}),[id,push]);
    const heading=id=>page.getByRole('heading',{name:'合成歌单 '+id,exact:true}).waitFor();
    const pending=id=>page.getByText('合成待入库 '+id,{exact:true}).waitFor();
    const done=id=>page.getByText('合成已入库 '+id,{exact:true}).waitFor();
    const flushed=(id,free)=>Promise.all([
      page.waitForEvent('requestfinished',{predicate: req=>req.url().endsWith('/playlist/'+id)}),
      free.resolve(),
    ]).then(()=>page.evaluate(()=>new Promise(r=>setTimeout(r,20))));
    await page.goto(base);
    await page.waitForFunction(()=>window.lib);
    await go('A');
    await hitA.promise;
    await go('B');
    await pending('B');
    assert.equal(await page.evaluate(()=>pollCount()),1);
    await flushed('A',freeA);
    assert.equal(await page.evaluate(()=>runPoll()),true,'late A must not cancel B status polling');
    await done('B');
    assert.equal(counts.B,3);
    await go('C');
    await pending('C');
    assert.equal(await page.evaluate(()=>runPoll()),true);
    await hitC.promise;
    await go('C',false);
    await page.getByText('现在这轮的曲目',{exact:true}).waitFor();
    await flushed('C',freeC);
    assert.equal(counts.C,3,'poll from a previous visit cannot refresh a newer visit to the same playlist');
    assert.equal(await page.evaluate(()=>pollCount()),1);
    await go('E');
    await pending('E');
    await go('D');
    await heading('D');
    assert.equal(await page.evaluate(()=>pollCount()),0,'leaving the playlist disarms the old timer');
    await page.evaluate(()=>window.lib.back({user:true}));
    await pending('E');
    assert.equal(await page.evaluate(()=>runPoll()),true,'returning to a cached playlist restores live status');
    await done('E');
    assert.deepEqual(errors,[]);
    assert.deepEqual(outbound,[]);
    await page.close();
    console.log(width,'playlist polling belongs to its displayed visit, and resumes on Back');
  }
} finally { await browser.close(); }
