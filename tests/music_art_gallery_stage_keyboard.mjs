import assert from 'node:assert/strict';
import fs from 'node:fs';
import {launchChromium} from './_playwright_helper.mjs';
const browser=await launchChromium();
const staticDir=new URL('../hakoniwa/static/',import.meta.url);
const page=await browser.newPage({viewport:{width:1280,height:900}});
const base='http://127.0.0.1:40238';
const requests=[],errors=[];
page.on('pageerror',e=>errors.push(e.message));
const source=process.env.STAGE_BUNDLE ? '/static/dist/c/'+process.env.STAGE_BUNDLE : '/static/space/music-stage-view.js';
const html=`<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/space/space-music.css">
<div id="harness" class="hk-space-root"></div><div id="toast-host" popover="manual"></div>
<script type="module">
import {createMusicStageView} from '${source}';
localStorage.setItem('hk.space.music.mode','library');
const music=createMusicStageView({});
document.querySelector('#harness').append(music.root);
music.reveal();
</script>`;
try{
 await page.route('**/*',route=>{
  const req=route.request(),u=new URL(req.url());
  if(u.origin!==base)return route.abort();
  if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
  if(u.pathname==='/fixture.svg')return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="30" height="20"/>'});
  if(u.pathname==='/api/music/song-art/gallery'){
   const offset=Number(u.searchParams.get('offset'));requests.push(offset);
   const id=offset?2:1;
   return route.fulfill({json:{items:[{image_id:id,title:'合成图片 '+id,url:'/fixture.svg'}],total:2,next_offset:offset?null:1}});
  }
  if(u.pathname.startsWith('/static/')){
   const p=new URL(u.pathname.slice(8),staticDir);
   if(p.href.startsWith(staticDir.href)&&fs.existsSync(p)&&fs.statSync(p).isFile())return route.fulfill({contentType:u.pathname.endsWith('.js')?'text/javascript':u.pathname.endsWith('.css')?'text/css':'image/svg+xml',body:fs.readFileSync(p)});
  }
  if(u.pathname.startsWith('/api/'))return route.fulfill({json:{}});
  return route.fulfill({status:404});
 });
 await page.goto(base);
 await page.getByRole('button',{name:'曲绘画册',exact:true}).click({timeout:4000});
 const more=page.getByRole('button',{name:/展开更多/});
 await more.waitFor({timeout:4000});
 await more.press('Space');
 await page.getByRole('img',{name:'合成图片 2',exact:true}).waitFor({timeout:3000});
 assert.deepEqual(requests,[0,1],'Space on gallery More activates the focused button rather than playing the current song');
 assert.equal(await more.count(),0);
 assert.deepEqual(errors,[]);
 console.log('FULL_MUSIC_STAGE_GALLERY_SPACE_OK');
}finally{await browser.close();}
