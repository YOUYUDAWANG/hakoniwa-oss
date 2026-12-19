import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const origin=live?'https://hakoniwa.example.com':'http://127.0.0.1:36249';
const entry=process.env.MUSIC_STAGE_ENTRY||'/static/space/music-stage-view.js';
const css=process.env.MUSIC_STAGE_CSS||'/static/space/space-music.css';
const fixture='/music-search-navigation-fixture';
const html=`<!doctype html><meta charset=utf-8><meta name="viewport" content="width=device-width">
<link rel=stylesheet href="${css}"><main class="hk-space-root" data-posture="music"></main><div id=toast-host popover=manual></div>
<script type=module>
import {createMusicStageView} from '${entry}';
localStorage.setItem('hk.space.music.mode','library');
const view=createMusicStageView({});
window.fixtureView=view;
document.querySelector('main').append(view.root);
view.reveal();
</script>`;
const browser=await launchChromium();
try{
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:840},reducedMotion:'reduce'});
  page.setDefaultTimeout(4500);
  const errors=[],writes=[],queries=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async r=>{
   const req=r.request(), u=new URL(req.url());
   if(u.origin!==origin)return r.abort();
   if(u.pathname===fixture)return r.fulfill({contentType:'text/html',body:html});
   if(req.method()!=='GET'){if(u.pathname!=='/api/music/foryou/daily'&&!u.pathname.startsWith('/api/music/sessions/'))writes.push(u.pathname);return r.fulfill({json:{}});}
   if(u.pathname==='/api/music/online/search'){
    queries.push(u.searchParams.get('q'));
    return r.fulfill({json:{local:{songs:[],albums:[],artists:[]},online:{songs:[],albums:[],artists:[],playlists:[],provider_counts:{}}}});
   }
   if(u.pathname==='/api/music')return r.fulfill({json:{home:{playlists:[]}}});
   if(u.pathname.startsWith('/api/'))return r.fulfill({json:{}});
   if(u.pathname.startsWith('/static/')){
    if(live)return r.continue();
    try{return r.fulfill({contentType:u.pathname.endsWith('.css')?'text/css':'text/javascript',body:await readFile('hakoniwa'+u.pathname)});}
    catch{return r.abort();}
   }
   return r.abort();
  });
  await page.goto(origin+fixture);
  const search=page.getByRole('searchbox',{name:'搜索曲库与全网音乐'});
  const album=page.locator('[data-music-nav-key="albums:"]');
  await album.waitFor();
  const activateAfterTyping=(text,nav)=>page.evaluate(({text,nav})=>{
    const field=document.querySelector('[aria-label="搜索曲库与全网音乐"]');
    field.focus();field.value=text;
    field.dispatchEvent(new InputEvent('input',{bubbles:true,data:text}));
    document.querySelector('[data-music-nav-key="'+nav+'"]').click();
  },{text,nav});
  await activateAfterTyping('放弃的合成查询','albums:');
  await page.waitForTimeout(520);
  assert.deepEqual(queries,[],'typing then opening a different page must not send the discarded search');
  assert.equal(await album.evaluate(el=>el.classList.contains('is-active')),true);
  await search.fill('明确提交的合成查询');
  await search.press('Enter');
  await page.getByRole('heading',{name:'搜「明确提交的合成查询」'}).waitFor();
  await page.waitForFunction(()=>Boolean(document.querySelector('.spm-search-page')));
  await search.evaluate(input=>{
   input.value='返回前放弃的合成查询';
   input.dispatchEvent(new InputEvent('input',{bubbles:true,data:input.value}));
   history.back();
  });
  await page.waitForTimeout(520);
  assert.ok(queries.length>=1);
  assert.ok(queries.every(q=>q==='明确提交的合成查询'));
  assert.equal(await album.evaluate(el=>el.classList.contains('is-active')),true,'browser Back returns to the selected page without bouncing back to search');
  await search.fill('停留自动搜的合成查询');
  await page.getByRole('heading',{name:'搜「停留自动搜的合成查询」'}).waitFor();
  assert.ok(queries.includes('停留自动搜的合成查询'));
  assert.equal(await page.evaluate(()=>Object.values(localStorage).some(v=>v.includes('放弃的合成查询'))),false);
  const stage=page.locator('.spm-root');
  const typeThenLeave=(text,clearMode)=>page.evaluate(({text,clearMode})=>{
    const field=document.querySelector('[aria-label="搜索曲库与全网音乐"]');
    field.focus();field.value=text;
    field.dispatchEvent(new InputEvent('input',{bubbles:true,data:text}));
    if(clearMode)document.querySelector('.spm-to-clean').click();
    else {fixtureView.conceal();fixtureView.root.hidden=true;}
  },{text,clearMode});
  await typeThenLeave('清爽模式前的合成草稿',true);
  assert.equal(await stage.getAttribute('data-mode'),'clean');
  await page.waitForTimeout(520);
  assert.equal(queries.includes('清爽模式前的合成草稿'),false,'a hidden search box cannot initiate a search when switching to the clean player');
  await page.locator('.spm-act-library').evaluate(el=>el.click());
  assert.equal(await search.inputValue(),'清爽模式前的合成草稿','returning keeps an unsubmitted draft');
  await search.press('Enter');
  await page.getByRole('heading',{name:'搜「清爽模式前的合成草稿」'}).waitFor();
  assert.equal(queries.includes('清爽模式前的合成草稿'),true);
  await typeThenLeave('离开音栖前的合成草稿',false);
  await page.waitForTimeout(520);
  assert.equal(queries.includes('离开音栖前的合成草稿'),false,'leaving the music posture cannot initiate a hidden search');
  await page.evaluate(()=>{fixtureView.root.hidden=false;fixtureView.reveal();});
  assert.equal(await search.inputValue(),'离开音栖前的合成草稿');
  await search.press('Enter');
  await page.getByRole('heading',{name:'搜「离开音栖前的合成草稿」'}).waitFor();
  assert.equal(queries.includes('离开音栖前的合成草稿'),true);
  assert.deepEqual(writes,[]);
  assert.deepEqual(errors,[]);
  await page.close();
  console.log('MUSIC_SEARCH_NAVIGATION_SCOPE',live?'live':'local',width);
 }
}finally{await browser.close();}
