import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';
const live=process.argv.includes('--live'), raceOnly=process.argv.includes('--race-only');
const base=live?'https://hakoniwa.example.com':'http://127.0.0.1:40251';
const source=process.env.STAGE_BUNDLE?'/static/dist/c/'+process.env.STAGE_BUNDLE:'/static/space/music-stage-view.js';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/space/space-music.css">
<div id="harness" class="hk-space-root"></div><div id="toast-host" popover="manual"></div><script type="module">
import {createMusicStageView} from '${source}';
localStorage.setItem('hk.space.music.mode','library');
const music=createMusicStageView({});document.querySelector('#harness').append(music.root);music.reveal();
</script>`;
const browser=await launchChromium();
try{
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:840}});
  page.setDefaultTimeout(5000);
  const requests=[],errors=[],unexpected=[];
  let hold,response;const oldRequested=new Promise(r=>hold=r), oldResponse=new Promise(r=>response=r);
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url());
   if(u.origin!==base)return route.abort();
   if(u.pathname==='/fixture')return route.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/fixture.svg')return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="300" height="200"/>'});
   if(u.pathname==='/api/music/song-art/gallery'){
    const q=u.searchParams.get('q')||'',orientation=u.searchParams.get('orientation')||'';
    const album=u.searchParams.get('album_id')||'';
    requests.push(album?[q,orientation,album]:[q,orientation]);
    if(q==='合成旧词'){hold();await oldResponse;}
    return route.fulfill({json:{items:[{image_id:1,title:q||'全部样品',url:'/fixture.svg'}],facets:{counts:{all:1,portrait:1,landscape:1},albums:[{album_id:'fixture-album',album:'合成画集',cover_thumb:'/fixture.svg',count:1}]},total:1}});
   }
   if(u.pathname.startsWith('/api/music/sessions/'))return route.fulfill({status:204});
   if(u.pathname.startsWith('/api/')&&req.method()==='GET')return route.fulfill({json:{}});
   if(u.pathname.startsWith('/api/')){unexpected.push(u.pathname);return route.abort();}
   if(!u.pathname.startsWith('/static/')||req.method()!=='GET')return route.abort();
   if(live)return route.continue();
   const mime=u.pathname.endsWith('.css')?'text/css':u.pathname.endsWith('.js')?'text/javascript':'image/svg+xml';
   try{return route.fulfill({contentType:mime,body:await readFile(new URL('../hakoniwa'+u.pathname,import.meta.url))});}catch{return route.abort();}
  });
  await page.goto(base+'/fixture');
  await page.getByRole('button',{name:'曲绘画册',exact:true}).click();
  const input=page.getByRole('searchbox',{name:'筛选曲绘画册'});
  await input.focus();
  await page.getByRole('img',{name:'全部样品',exact:true}).waitFor();
  if(!raceOnly){
    const cdp=await page.context().newCDPSession(page);
    await cdp.send('Input.imeSetComposition',{text:'hecheng',selectionStart:7,selectionEnd:7});
    await page.waitForTimeout(350);
    assert.deepEqual(requests,[['','']],'IME readings must not issue a query during composition');
    await cdp.send('Input.insertText',{text:'已确认合成输入'});
    await page.getByRole('img',{name:'已确认合成输入',exact:true}).waitFor();
    assert.deepEqual(requests,[['',''],['已确认合成输入','']]);
  }
  await input.fill('合成旧词');
  await oldRequested;
  await page.evaluate(()=>{
    window.sawOld=false;
    new MutationObserver(()=>{if(document.querySelector('.spm-gal-content img[alt="合成旧词"]')) window.sawOld=true;})
      .observe(document.querySelector('.spm-gal-content'),{childList:true,subtree:true});
  });
  await input.fill('合成新词');
  response();
  await page.getByRole('img',{name:'合成新词',exact:true}).waitFor();
  assert.equal(await page.evaluate(()=>window.sawOld),false,'the previous response must not paint during debounce');
  await input.fill('合成方向');
  await page.getByRole('tab',{name:/竖屏/}).press('Enter');
  await page.getByRole('img',{name:'合成方向',exact:true}).waitFor();
  await page.waitForTimeout(330);
  assert.deepEqual(requests.filter(([q])=>q==='合成方向'),[['合成方向','portrait']],'changing a top tab consumes the pending search, without a second request');
  await page.getByRole('tab',{name:'按专辑',exact:true}).press('Enter');
  await page.locator('.spm-gal-book').filter({hasText:'合成画集'}).press('Enter');
  await page.getByRole('button',{name:/全部画集/}).press('Enter');
  await page.locator('.spm-gal-book').filter({hasText:'合成画集'}).waitFor();
  assert.deepEqual(requests.slice(-2),[['合成方向','','fixture-album'],['合成方向','']],'album back returns to the same query, without the child scope');
  assert.deepEqual(errors,[]);
  assert.deepEqual(unexpected,[]);
  console.log('ARTBOOK_SEARCH_INTENT',width);
  await page.close();
 }
}finally{await browser.close();}
