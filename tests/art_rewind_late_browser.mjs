import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import {createRequire} from 'node:module';
const {chromium,webkit}=createRequire(import.meta.url)('playwright-core');
const old=process.env.REPRO_OLD==='1', origin='https://art-rewind.fixture.test', base=(process.env.FIXTURE_ROOT || (old?'base':'candidate'))+'/hakoniwa/static';
const browser=await (process.env.WEBKIT_PATH?webkit.launch({headless:true,executablePath:process.env.WEBKIT_PATH}):chromium.launch({executablePath:process.env.CHROME_PATH,args:['--no-sandbox','--disable-dev-shm-usage']}));
const fixture= {items:[{song_id:'a',title:'合成甲',artist:'作者',image_id:10,work_id:9,version_id:12,width:960,height:540,created_at:'2026-12-08T16:00:00Z'},{song_id:'a',title:'合成甲',artist:'作者',image_id:11,width:960,height:540},{song_id:'b',title:'合成乙',artist:'作者',image_id:12,width:960,height:540}]};
try{
 for(const width of (process.env.ONLY_WIDTH ? [Number(process.env.ONLY_WIDTH)] : [390,1280])){
  const page=await browser.newPage({viewport:{width,height:850},hasTouch:width<700,reducedMotion:'reduce'});
  page.setDefaultTimeout(14000);
  const waits=Array.from({length:5},()=>Promise.withResolvers()), errors=[], reads=[], images=[], blocked=[];
  let unexpected=0;
  page.on('pageerror',e=>errors.push(e.message));
  await page.route(/^https?:/,async r=>{
   const q=r.request(),u=new URL(q.url());
   if(u.origin!==origin){blocked.push(u.host);return r.abort();}
   if(u.pathname==='/api/music/song-art/gallery'){
    const i=reads.push([q.method(),u.searchParams.get('limit')])-1;
    assert.ok(i<waits.length);
    const status=await waits[i].promise;
    if(status===0)return;
    return r.fulfill({status,json:status===200?fixture:{error:'synthetic'}}).catch(()=>{});
   }
   if(/^\/api\/atelier\/images\/\d+\/image$/.test(u.pathname)){
    images.push(u.pathname);
    return r.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="96" height="54"><rect width="96" height="54" fill="teal"/></svg>'});
   }
   if(!u.pathname.startsWith('/static/')){++unexpected;return r.abort();}
   const p=u.pathname.replace('/static/','');
   const type=p.endsWith('.js')?'text/javascript':p.endsWith('.css')?'text/css':'text/html';
   try{return await r.fulfill({contentType:type,body:await fs.readFile(path.join(base,p.endsWith('/')?p+'index.html':p))});}
   catch{return r.abort();}
  });
  await page.goto(origin+'/static/lab/art-rewind/');
  const library=page.locator('#library'), prompt=page.locator('#prompt'), art=page.locator('#art'), mode=page.locator('#mode'), status=page.locator('#status');
  const waitReads=()=>page.waitForRequest(req=>req.url().includes('/api/music/song-art/gallery'));
  const start=async()=>{const wait=waitReads(); await library.click();await wait;};
  const reveal=()=>page.getByRole('button',{name:'直接翻面',exact:true}).click();
  const next=()=>page.getByRole('button',{name:/换一张|再玩一轮/}).click();
  await start();
  await next();
  await reveal();
  const name=await prompt.innerText(), src=await art.getAttribute('src');
  assert.match(await mode.innerText(),/演示/);
  const reply=page.waitForResponse(resp=>resp.url().includes('/api/music/song-art/gallery'));
  waits[0].resolve(200);
  await reply;
  if(old){
   await page.getByText(/仅这次浏览/).waitFor();
   assert.notEqual(await prompt.innerText(),name);
   console.log('REWIND_OLD_DEMO_OVERRIDDEN',width);
   await page.close();continue;
  }
  await page.getByRole('button',{name:'切到我的曲绘',exact:true}).waitFor();
  assert.equal(await prompt.innerText(),name);
  assert.equal(await art.getAttribute('src'),src);
  assert.equal(images.length,0);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
  if(process.env.SCREENSHOT==='1')await page.screenshot({path:'ready-'+width+'.png',fullPage:true});
  assert.deepEqual(reads,[['GET','32']]);
  await library.click();
  await page.getByText(/仅这次浏览/).waitFor();
  assert.equal(reads.length,1);
  await reveal();
  assert.match(await prompt.innerText(),/合成[甲乙]/);
  await library.click(); // explicit return to a new demo deck
  await page.getByText(/画与歌名均为虚构/).waitFor();
  await start();
  const began=Date.now();
  await next();
  const selected=await art.getAttribute('src');
  await page.getByText(/暂时读不到曲绘/).waitFor();
  assert.ok(Date.now()-began>=7300);
  assert.equal(await art.getAttribute('src'),selected);
  assert.equal(await library.isEnabled(),true);
  waits[1].resolve(0);
  await start();
  waits[2].resolve(401);
  await page.getByRole('link',{name:'登录箱庭',exact:true}).waitFor();
  assert.match(await status.innerText(),/演示仍可继续/);
  assert.equal(await art.getAttribute('src'),selected);
  await start();
  waits[3].resolve(403);
  await page.getByText(/当前账号不能读取/).waitFor();
  assert.equal(await page.getByRole('link',{name:'登录箱庭',exact:true}).count(),0);
  assert.equal(await art.getAttribute('src'),selected);
  await start();
  waits[4].resolve(200);
  await page.getByText(/仅这次浏览/).waitFor(); // no intervening action keeps automatic entry
  assert.deepEqual(reads,Array(5).fill(['GET','32']));
  assert.equal(await page.locator('audio,video').count(),0);
  assert.equal(unexpected,0);
  assert.deepEqual(blocked,[]);
  assert.deepEqual(errors,[]);
  console.log('REWIND_LATE_READY_TIMEOUT_AND_SESSION_PASS',width);
  await page.close();
 }
}finally{await browser.close();}
