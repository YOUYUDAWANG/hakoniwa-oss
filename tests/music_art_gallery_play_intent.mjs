import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';
const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30793';
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/static/space/space-music.css"><div id="toast-host" popover="manual"></div><script type="module">
import {songArtGalleryPage} from '/static/space/music-art-gallery.js';
document.body.append(...await songArtGalleryPage({}));
</script>`;

const item=(id)=>({image_id:id,song_id:'song-'+id,url:'/fixture.svg',title:'合成曲绘 '+id});
const browser=await launchChromium();
try{
  const touch=process.env.ART_GALLERY_TOUCH==='1';
  const page=await browser.newPage({viewport:{width:Number(process.env.ART_GALLERY_WIDTH||900),height:620},hasTouch:touch,isMobile:touch});
  page.setDefaultTimeout(6000);
  const delay=()=>{
    let release, started;
    const hold=new Promise(resolve=>{release=resolve;});
    const seen=new Promise(resolve=>{started=resolve;});
    return {release,started,hold,seen};
  };
  let slow=delay();
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
    const u=new URL(route.request().url());
    if(u.origin!==base)return route.abort();
    if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
    if(u.pathname==='/fixture.svg')return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="300" height="200"/>'});
    if(u.pathname==='/static/views/os-music.js')return route.fulfill({contentType:'text/javascript',body:`
      globalThis.playedFixture=[]; globalThis.appliedFixture=[]; globalThis.controlFixture=0;
      export const musicPlayer={
        play:async (items)=>{++globalThis.controlFixture; globalThis.playedFixture.push(items[0].id); if(items[0].id==='song-3')return {ok:false}; return {ok:true};},
        current:()=>({id:globalThis.playedFixture.at(-1)}),
        controlVersion:()=>globalThis.controlFixture,
      };
    `});
    if(u.pathname==='/static/space/music-song-art.js')return route.fulfill({contentType:'text/javascript',body:`
      export const STYLE_CATALOG=[], REPAIR_QUICK_CHIPS=[];
      export const saveSongArtTasteTags=()=>{}, POSITIVE_TASTE_TAGS=[], NEGATIVE_TASTE_TAGS=[], DEFECT_QUICK_TAGS=[];
      export const selectSongArt=async (image)=>globalThis.appliedFixture.push(image);
      export const resolveSongArtOrientation=()=> 'landscape',songArtItemOrientation=()=> 'landscape';
      export const setSongArtCover=()=>{},archiveSongArtImage=()=>{},deleteSongArtImage=()=>{};
      export const repairSongArtImage=()=>{},loadSongArtImages=()=>{},songArtMeta=()=>{},subscribeSongArtState=()=>{};
    `});
    if(u.pathname==='/api/music/song-art/gallery')return route.fulfill({json:{items:[item(1),item(2),item(3)]}});
    if(u.pathname.startsWith('/api/music/song/')){
      const id=u.pathname.split('/').at(-1);
      if(id==='song-1'){slow.started();await slow.hold;}
      return route.fulfill({json:{song:{id}}});
    }
    if(u.pathname.startsWith('/static/')&&/[.](js|css)$/.test(u.pathname)){
      const f=path.resolve(root,u.pathname.slice('/static/'.length));
      if(f.startsWith(root)&&fs.existsSync(f))return route.fulfill({contentType:u.pathname.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const play=id=>page.locator('figure').filter({has:page.getByRole('img',{name:'合成曲绘 '+id,exact:true})}).getByTitle('播放这首歌');
  await play(1).click();
  await slow.seen;
  await play(2).click();
  await page.waitForFunction(()=>globalThis.appliedFixture.length===1);
  const slowReceipt=page.waitForResponse(r=>r.url().endsWith('/song-1'));
  slow.release();
  await slowReceipt;
  await page.waitForTimeout(150);
  assert.deepEqual(await page.evaluate(()=>globalThis.playedFixture),['song-2'],'late song metadata must not hijack the newer play intent');
  assert.deepEqual(await page.evaluate(()=>globalThis.appliedFixture),[2]);
  slow=delay();
  await play(1).click();
  await slow.seen;
  await page.evaluate(()=>{++globalThis.controlFixture;globalThis.playedFixture.push('outside-gallery');});
  const outsideReceipt=page.waitForResponse(r=>r.url().endsWith('/song-1'));
  slow.release();
  await outsideReceipt;
  await page.waitForTimeout(150);
  assert.deepEqual(await page.evaluate(()=>globalThis.playedFixture),['song-2','outside-gallery'],'explicit playback anywhere wins over a gallery lookup');
  await play(3).press('Enter');
  assert.equal(await page.getByRole('dialog').count(),0,'Enter on the inner play button does not open image viewer');
  await page.getByText('暂时没能播放这首歌',{exact:true}).waitFor();
  assert.deepEqual(await page.evaluate(()=>globalThis.appliedFixture),[2],'a failed player receipt must not mount artwork');
  const card=page.locator('.spm-gal-pin').filter({has:page.getByRole('img',{name:'合成曲绘 3',exact:true})});
  const beforeViewer=await page.evaluate(()=>globalThis.playedFixture.slice());
  await card.getByRole('button',{name:'查看曲绘《合成曲绘 3》',exact:true}).press('Enter');
  await page.getByRole('dialog').waitFor();
  assert.deepEqual(await page.evaluate(()=>globalThis.playedFixture),beforeViewer,'opening from the card does not play');
  await page.getByRole('dialog').getByRole('button',{name:'关闭',exact:true}).click();
  await page.getByRole('dialog').waitFor({state:'hidden'});
  if(touch){
    assert.equal(await page.evaluate(()=>matchMedia('(pointer: coarse)').matches),true);
    const target=play(2);
    await target.scrollIntoViewIfNeeded();
    const {x,y,height,width}=await target.boundingBox();
    assert.equal(width,30,'visual glyph stays compact on touch');
    const previous=(await page.evaluate(()=>globalThis.playedFixture)).length;
    assert.ok(await target.evaluate((button,point)=>document.elementFromPoint(...point)===button,[x-5,y+height/2]));
    await page.touchscreen.tap(x-5,y+height/2);
    await page.waitForFunction(n=>globalThis.playedFixture.length===n+1,previous);
    assert.equal(await page.getByRole('dialog').count(),0);
  }
  assert.deepEqual(errors,[]);
}finally{await browser.close();}
