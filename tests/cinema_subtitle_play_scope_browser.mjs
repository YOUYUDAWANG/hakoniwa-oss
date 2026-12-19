import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const base=live?'https://hakoniwa.example.com':'http://127.0.0.1:42766';
const entry=process.env.CINEMA_DIST_MODULE||'/static/space/cinema-view.js';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/space/space-cinema.css">
<div id="toast-host" popover="manual"></div>
<script type="module">
import {createCinemaView} from '${entry}';
Object.defineProperty(HTMLMediaElement.prototype,'src',{set(value){this.setAttribute('src',value);}});
HTMLMediaElement.prototype.load=function(){};
HTMLMediaElement.prototype.play=function(){return Promise.resolve();};
window.cinema=createCinemaView();
document.body.append(cinema.root);
cinema.reveal();
</script>`;
const browser=await launchChromium();
try{
  for(const width of [390,1280]){
    const page=await browser.newPage({viewport:{width,height:850},reducedMotion:'reduce'});
    const pending=new Map(), wrong=[], errors=[];
    page.setDefaultTimeout(4500);
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const req=route.request(), u=new URL(req.url());
      if(u.origin!==base)return route.abort();
      if(u.pathname==='/sub-fixture')return route.fulfill({contentType:'text/html',body:html});
      if(u.pathname==='/api/cinema')return route.fulfill({json:{connected:true,continue:[],shelves:[]}});
      const match=u.pathname.match(/^\/api\/cinema\/(?:play\/(episode-[abc])|sub\/(search|download)\/(episode-[abc]))$/);
      if(match){
        if(match[1]){
          const id=match[1];
          return route.fulfill({json:{id,label:'合成影片 '+id,source:id+'-source',container:'mp4',playable:true,duration:180,start:0,subtitles:[]}});
        }
        const [, ,type,id]=match;
        if(type==='search')return route.fulfill({json:{items:[{id:'sub-for-'+id,name:'日语候选 '+id}]}});
        assert.equal(req.postDataJSON().subtitle_id,'sub-for-'+id);
        const receipt=await new Promise(resolve=>pending.set(id,resolve));
        return route.fulfill({json:receipt});
      }
      if(u.pathname.startsWith('/api/cinema/sub/')&&u.pathname.endsWith('.vtt')){
        const [,,, ,id,source]=u.pathname.split('/');
        if(source!==id+'-source')wrong.push(u.pathname);
        return route.fulfill({contentType:'text/vtt',body:'WEBVTT\n\n00:00.000 --> 00:02.000\n合成测试字幕'});
      }
      if(u.pathname.startsWith('/api/cinema/stream/'))return route.abort();
      if(u.pathname.startsWith('/api/'))return route.fulfill({json:{}});
      if(req.method()!=='GET'||!u.pathname.startsWith('/static/')||! /\.(js|css)$/.test(u.pathname))return route.abort();
      if(live)return route.continue();
      const mime=u.pathname.endsWith('.css')?'text/css':'text/javascript';
      try{return await route.fulfill({contentType:mime,body:await readFile(new URL('../hakoniwa'+u.pathname,import.meta.url))});}
      catch{return route.abort();}
    });
    await page.goto(base+'/sub-fixture');
    await page.waitForFunction(()=>window.cinema);
    const player=page.getByRole('dialog',{name:'播放器'});
    const open=async id=>{
      await page.evaluate(id=>window.cinema.openTarget({play:id}),id);
      await player.getByText('合成影片 '+id,{exact:true}).first().waitFor();
    };
    const search=async id=>{
      await player.getByRole('button',{name:'播放设置',exact:true}).click();
      await player.getByRole('tab',{name:'字幕',exact:true}).click();
      await player.getByRole('button',{name:'日语',exact:true}).click();
      await player.getByText('日语候选 '+id,{exact:true}).waitFor();
      const started=page.waitForRequest(r=>r.url().endsWith('/download/'+id));
      await player.getByRole('button',{name:'主字幕',exact:true}).click();
      await started;
    };
    const ret=async id=>{
      for(let i=0;i<60&&!pending.has(id);i++)await new Promise(r=>setTimeout(r,20));
      assert.ok(pending.has(id));
      const got=page.waitForResponse(r=>r.url().endsWith('/download/'+id));
      pending.get(id)({subtitles:[{index:1,label:'日语字幕 '+id,lang:'ja',external:true}],source:id+'-source'});
      pending.delete(id);
      await (await got).finished();
      await page.waitForTimeout(170);
    };
    const tracks=()=>player.locator('video track').evaluateAll(els=>els.map(e=>[e.label,e.getAttribute('src')]));
    await open('episode-a');await search('episode-a');
    await open('episode-b');await ret('episode-a');
    assert.equal(await player.getByText('正在下载并挂载字幕…',{exact:true}).isVisible(),false);
    assert.deepEqual(await tracks(),[],'late A must not mount a subtitle on B');
    await search('episode-b');
    await open('episode-c');await search('episode-c');
    await ret('episode-b');
    assert.deepEqual(await tracks(),[],'late B must not mount while C is already downloading');
    await ret('episode-c');
    assert.deepEqual(await tracks(),[['日语字幕 episode-c','/api/cinema/sub/episode-c/episode-c-source/1.vtt']]);
    assert.equal(await player.locator('video track').evaluate(el=>el.track.mode),'showing','the current episode can still select its downloaded track');
    assert.deepEqual(wrong,[]);assert.deepEqual(errors,[]);
    await page.close();
    console.log('CINEMA_SUBTITLE_PLAY_SCOPE',width);
  }
}finally{await browser.close();}
