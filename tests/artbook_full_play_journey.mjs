import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';
const root = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30793';
const html = `<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/space/space-music.css"><div id="toast-host" popover="manual"></div><script type="module">
import {songArtGalleryPage} from '/static/space/music-art-gallery.js';
document.body.append(...await songArtGalleryPage({}));
addEventListener('hashchange', async () => {
  if(!location.hash.startsWith('#/space/atelier?'))return;
  const {createAtelierView}=await import('/static/space/atelier-view.js');
  const atelier=createAtelierView();
  document.body.append(atelier.root);
  atelier.reveal();
});
</script>`;

const item = (iid, song) => ({image_id:iid,work_id:42,version_id:iid===1?null:100+iid,song_id:song,album_id:'fixture-album',album:'合成画集',artist:'风格与很长的合成歌手名字'.repeat(9),title:'合成曲绘 '+iid,url:'/fixture.svg'});
const facet={albums:[{album_id:'fixture-album',album:'合成画集',count:3,cover_thumb:'/fixture.svg'}]};
const browser=await launchChromium();
try{
  const page=await browser.newPage({viewport:{width:1000,height:600}});
  const offsets=[],errors=[],writes=[];
  let legacy=false;
  const playlist={tracks:[{id:'one',title:'第一首'},{id:'two',title:'第二首'}],first_art:{landscape:3,portrait:9}};
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',route=>{
    const u=new URL(route.request().url());
    if(u.origin!==base)return route.abort();
    if(route.request().method()!=='GET')writes.push(u.pathname);
    if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
    if(u.pathname==='/fixture.svg')return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="12" height="8"/>'});
    if(u.pathname==='/static/views/os-music.js')return route.fulfill({contentType:'text/javascript',body:`
      export const musicPlayer={
        play: async items => { globalThis.playedFixture=items.map(item=>item.id); await globalThis.mediaHold; },
        current: () => ({id:globalThis.playedFixture?.[0]})
      };
    `});
    if(u.pathname==='/static/space/music-song-art.js')return route.fulfill({contentType:'text/javascript',body:`
      export const STYLE_CATALOG=[], REPAIR_QUICK_CHIPS=[];
      export const selectSongArt=async (image,song)=>{globalThis.artFixture={image,song};};
      export const resolveSongArtOrientation=()=>innerHeight>innerWidth?'portrait':'landscape';
      export const songArtItemOrientation=im=>im.orientation||'landscape';
      export const setSongArtCover=()=>{}, archiveSongArtImage=()=>{}, deleteSongArtImage=()=>{};
      export const repairSongArtImage=()=>{}, loadSongArtImages=()=>{}, songArtMeta=()=>{}, subscribeSongArtState=()=>{};
      export const bindAtelierSongArt=()=>{};

    `});
    if(u.pathname==='/api/music/song-art/gallery'){
      const album=u.searchParams.get('album_id'), offset=u.searchParams.get('offset');
      if(!album)return route.fulfill({json:{items:[],facets:facet,total:3,next_offset:null}});
      offsets.push(offset);
      return route.fulfill({json:offset==='0'?{items:[item(3,'one'),item(2,'one')],facets:facet,total:3,next_offset:2,...(legacy?{}:{playlist})}:{items:[item(1,'two')],facets:facet,total:3,next_offset:null}});
    }
    if(u.pathname==='/api/atelier/works/42')return route.fulfill({json:{work:{id:42,title:'合成作品'},today:0,versions:[
      {id:102,change:'原版',images:[],refs:[],segments:{subject:'原版阵容'}},
      {id:103,change:'新版',images:[],refs:[],segments:{subject:'新版阵容'}},
    ]}});
    if(u.pathname.startsWith('/api/'))return route.fulfill({json:{ok:true}});
    if(u.pathname.startsWith('/static/')&&u.pathname.endsWith('.css')){
      const f=path.resolve(root,u.pathname.slice('/static/'.length));
      if(f.startsWith(root)&&fs.existsSync(f))return route.fulfill({contentType:'text/css',body:fs.readFileSync(f,'utf8')});
    }
    if(u.pathname.startsWith('/static/')&&u.pathname.endsWith('.js')){
      const f=path.resolve(root,u.pathname.slice('/static/'.length));
      if(f.startsWith(root)&&fs.existsSync(f))return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(f,'utf8')});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  await page.getByRole('tab',{name:'按专辑',exact:true}).click();
  await page.getByRole('button',{name:/合成画集/}).click();
  const play=page.getByRole('button',{name:'播放画集',exact:true});
  await page.evaluate(()=>{globalThis.mediaHold=new Promise(resolve=>{globalThis.finishMedia=resolve;});});
  await play.click();
  await page.waitForFunction(()=>Array.isArray(globalThis.playedFixture),undefined,{timeout:3500});
  console.log('pages',offsets,'queued',await page.evaluate(()=>globalThis.playedFixture));
  assert.deepEqual(await page.evaluate(()=>globalThis.playedFixture),['one','two'],'a whole-book action must not silently queue only the first page');
  assert.deepEqual(offsets,['0'],'play does not require loading further images');
  await page.setViewportSize({width:390,height:844});
  await page.evaluate(()=>globalThis.finishMedia());
  await page.waitForFunction(()=>!!globalThis.artFixture);
  assert.deepEqual(await page.evaluate(()=>globalThis.artFixture),{image:9,song:'one'},'the first song follows the viewport after media starts');

  await page.getByRole('button',{name:/展开更多/}).click();
  await page.getByRole('img',{name:'合成曲绘 1',exact:true}).waitFor();
  await page.evaluate(()=>{globalThis.playedFixture=null;});
  await play.click();
  await page.waitForFunction(()=>globalThis.playedFixture?.length===2);
  assert.deepEqual(offsets,['0','2'],'paging only fetches images and preserves the initial playlist');
  legacy=true;
  await page.getByRole('tab',{name:/全部/}).click();
  await page.getByRole('tab',{name:'按专辑',exact:true}).click();
  await page.getByRole('button',{name:/合成画集/}).click();
  await page.getByRole('button',{name:'播放已展开（1 首）',exact:true}).click();
  await page.waitForFunction(()=>globalThis.playedFixture?.length===1);
  assert.deepEqual(await page.evaluate(()=>globalThis.playedFixture),['one']);
  await page.getByRole('button',{name:/展开更多/}).click();
  await page.locator('figure').filter({has:page.getByRole('img',{name:'合成曲绘 1',exact:true})}).press('Enter');
  const dialog=page.getByRole('dialog',{name:'曲绘速览'});
  await dialog.waitFor();
  const resume=dialog.getByRole('button',{name:'回画桌接着改'});
  assert.equal(await resume.count(),0,'legacy rows without a version cannot silently open the latest version');
  await dialog.getByRole('button',{name:'下一张'}).click();
  await resume.waitFor({timeout:3500});
  await dialog.getByRole('button',{name:'下一张'}).click();
  for(const viewport of [{width:320,height:568},{width:390,height:844},{width:568,height:320},{width:1000,height:600}]){
    await page.setViewportSize(viewport);
    const geometry=await dialog.evaluate(modal=>{
      const dock=modal.querySelector('.spm-lb-prev-bar').getBoundingClientRect();
      const art=modal.querySelector('.spm-lb-prev-stage').getBoundingClientRect();
      const buttons=[...modal.querySelectorAll('.spm-lb-prev-acts button')].map(el=>el.getBoundingClientRect());
      return {fits:buttons.every(r=>r.left>=0&&r.right<=innerWidth&&r.bottom<=innerHeight),dockTop:dock.top,artBottom:art.bottom};
    });
    assert(geometry.fits,JSON.stringify({viewport,geometry}));
    assert(geometry.artBottom<=geometry.dockTop+1,JSON.stringify({viewport,geometry}));
  }
  const beforeArt=await page.evaluate(()=>globalThis.artFixture);
  await resume.focus();
  await page.keyboard.press('Enter');
  await page.waitForURL('**/#/space/atelier?work=42&v=102');
  await dialog.waitFor({state:'hidden'});
  const subject=page.getByRole('textbox',{name:'主体',exact:true});
  await subject.waitFor();
  assert.equal(await subject.inputValue(),'原版阵容','the real workbench must show the artwork’s version, not the latest version');
  assert.deepEqual(writes,[],'opening the existing artwork does not generate or change anything');
  assert.deepEqual(await page.evaluate(()=>globalThis.artFixture),beforeArt,'going to the desk does not swap the playing artwork');
  assert.deepEqual(errors,[]);
} finally {await browser.close();}
