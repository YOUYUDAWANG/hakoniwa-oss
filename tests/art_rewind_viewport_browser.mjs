import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {readFile} from 'node:fs/promises';
const {chromium,webkit}=createRequire(import.meta.url)('playwright-core');
const browser=await (process.env.WEBKIT_PATH?webkit.launch({headless:true,executablePath:process.env.WEBKIT_PATH}):chromium.launch({executablePath:process.env.CHROME_PATH,args:['--no-sandbox','--disable-dev-shm-usage']}));
const origin='https://art-rewind-viewport.fixture.test', old=process.env.REPRO_OLD==='1';
const root=(process.env.FIXTURE_ROOT || (old?'base':'candidate'))+'/hakoniwa/static/';
const items=Array.from({length:4},(_,i)=>({
 song_id:'song'+i,title:['透明な海でコーヒーを飲みながら','街灯を数えて帰った夜のこと','明け方の雨に降られた日曜日','知らない駅から始まる長い旅'][i]+' (2026年冬・ライブ録音 リマスター アコースティック版)',artist:'合成アーティスト名 インディーズ音楽会',image_id:10+i,width:420,height:850
})).flatMap(i=>[i,{...i,image_id:i.image_id+10}]);
try {
 for(const [width,height] of [[320,480],[390,540],[1280,800]]){
  const page=await browser.newPage({viewport:{width,height},hasTouch:width<800,reducedMotion:'reduce'});
  const errors=[], outbound=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route(/^https?:/,async route=>{
   const u=new URL(route.request().url());
   if(u.origin!==origin){outbound.push(route.request().url());return route.abort();}
   if(u.pathname==='/api/music/song-art/gallery')return route.fulfill({json:{items}});
   if(/^\/api\/atelier\/images\/\d+\/image$/.test(u.pathname))return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="420" height="850"><rect width="420" height="850" fill="#417673"/></svg>'});
   if(!u.pathname.startsWith('/static/'))return route.abort();
   let local=u.pathname.slice('/static/'.length);
   if(local.endsWith('/'))local+='index.html';
   try{return route.fulfill({contentType:local.endsWith('.js')?'text/javascript':local.endsWith('.css')?'text/css':'text/html',body:await readFile(root+local)});}
   catch{return route.abort();}
  });
  await page.goto(origin+'/static/lab/art-rewind/');
  await page.locator('#library').click();
  await page.getByText(/仅这次浏览/).waitFor();
  const snap=()=>page.evaluate(()=>({y:scrollY, top:document.querySelector('#frame').getBoundingClientRect().top,prompt:document.querySelector('#prompt').getBoundingClientRect().top,focus:document.activeElement.id}));
  const next=page.locator('#next');
  const before=await snap();
  assert.ok(before.top>=0);
  await next.evaluate(el=>el.scrollIntoView({block:'end'}));
  const scrolled=await snap();
  if(width<800)assert.ok(scrolled.top<0,JSON.stringify(scrolled));
  const initial=await page.locator('#number').innerText();
  const initialImg=await page.locator('#art').getAttribute('src');
  await next.click();
  assert.notEqual(await page.locator('#number').innerText(),initial);
  assert.notEqual(await page.locator('#art').getAttribute('src'),initialImg);
  const newRound=await snap();
  assert.equal(newRound.focus,'prompt');
  if(width<800){
   if(old)assert.ok(newRound.top<-10,JSON.stringify(newRound));
   else assert.ok(newRound.top>=-1&&newRound.top<30&&newRound.prompt<height,JSON.stringify(newRound));
  }else assert.equal(newRound.y,scrolled.y,'desktop keeps document position');
  await page.locator('#flip').evaluate(el=>el.scrollIntoView({block:'end'}));
  const answerScroll=await snap();
  await page.locator('#flip').click();
  const answer=await snap();
  if(old&&width<800)assert.ok(answer.y<answerScroll.y-15,JSON.stringify([answer,answerScroll]));
  else assert.ok(Math.abs(answer.y-answerScroll.y)<=2,'revealing does not shift the viewport beyond rounding');
  await page.locator('#another').click();
  const afterSwap=await snap();
  assert.equal(await page.locator('#another').innerText(),'同曲换图 · 2/2');
  assert.ok(Math.abs(afterSwap.y-answer.y)<=2,'switching art does not shift viewport beyond rounding');
  if(!old&&width===390&&!process.env.WEBKIT_PATH){
   const cdp=await page.context().newCDPSession(page);
   await cdp.send('Emulation.setPageScaleFactor',{pageScaleFactor:1.4});
   assert.ok((await page.evaluate(()=>visualViewport.scale))>1.2);
   await next.evaluate(el=>el.scrollIntoView({block:'end'}));
   assert.ok((await snap()).top<-10);
   await next.evaluate(el=>el.click());
   assert.ok((await snap()).top<-10,'pinch zoom keeps the area the user was looking at');
   await cdp.send('Emulation.setPageScaleFactor',{pageScaleFactor:1});
   await page.setViewportSize({width:1280,height:800});
   assert.equal(await page.locator('.play').evaluate(el=>getComputedStyle(el).minHeight),'auto');
  }
  assert.deepEqual(errors,[]);
  assert.deepEqual(outbound,[]);
  console.log(old?'OLD_SCROLLED_PAST_NEXT_IMAGE':'NEXT_IMAGE_SCROLLS_BACK_INTO_VIEW',width,scrolled.top,newRound.top,answerScroll.y,afterSwap.y);
  await page.close();
 }
} finally {await browser.close();}
