import assert from 'node:assert/strict';
import fs from 'node:fs';
import { launchChromium } from './_playwright_helper.mjs';

const root=new URL('../hakoniwa/static/',import.meta.url);
const live=process.argv.includes('--live');
const base=live?'https://hakoniwa.example.com':'http://127.0.0.1:30799';
const asset='/static/lab/art-rewind/index.html';
const shots=process.env.ART_REWIND_SHOTS;
const browser=await launchChromium();
try{
 for(const viewport of [{width:320,height:740},{width:390,height:844},{width:1440,height:900}]){
  const page=await browser.newPage({viewport,reducedMotion:'reduce',colorScheme:viewport.width<500?'light':'dark'});
  page.setDefaultTimeout(5000);
  const errors=[],paths=[],writes=[],external=[];
  let deny=401,failImage=true,single=false;
  const rows=[
    {image_id:2,song_id:'a',title:'另一条街',artist:'合成甲',work_id:42,version_id:103,created_at:'2026-11-30T17:00:00Z'},
    {image_id:3,song_id:'a',title:'不该重复',work_id:42,version_id:102,created_at:'2026-11-29',width:400,height:650},
    {image_id:4,song_id:'b',title:'纸上的海',artist:'合成乙',work_id:43,version_id:105,created_at:'2026-12-02'},
    {image_id:5,song_id:'c',title:'风停了一会',artist:'合成丙',work_id:44,version_id:106},
    {image_id:6,song_id:'hidden',title:'不显示的图',archived:true},
  ];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
    const req=route.request(),u=new URL(req.url());
    if(u.origin!==base){external.push(u.hostname);return route.abort();}
    paths.push(u.pathname);
    if(req.method()!=='GET')writes.push(req.method());
    if(u.pathname==='/api/music/song-art/gallery'){
     assert.equal(u.searchParams.get('limit'),'32');
     return route.fulfill(deny?{status:deny,json:{error:'unauthorized'}}:{json:{items:single?rows.slice(0,1):rows}});
    }
    if(/^\/api\/atelier\/images\/\d+\/image$/.test(u.pathname)){
     assert.equal(u.searchParams.get('thumb'),'1');
     if(failImage)return route.fulfill({status:503});
     return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="550" height="400"><rect width="550" height="400" fill="#467773"/></svg>'});
    }
    if(u.pathname.startsWith('/static/')){
     const f=new URL(u.pathname.slice('/static/'.length),root);
     if(f.href.startsWith(root.href)&&fs.existsSync(f)){
      if(live)return route.continue();
      let body=fs.readFileSync(f);
      if(u.pathname===asset)body=body.toString().replace('</body>','<script type="module" src="https://clip.fixture.test/telemetry.js"></script></body>');
      return route.fulfill({body,contentType:f.pathname.endsWith('.js')?'text/javascript':f.pathname.endsWith('.css')?'text/css':'text/html'});
     }
    }
    return route.fulfill({status:404});
  });
  await page.addInitScript(light=>{
   localStorage.setItem('hk.space.appearance',light?'light':'dark');
   window.cspBlocks=[];
   document.addEventListener('securitypolicyviolation',e=>window.cspBlocks.push(e.blockedURI));
  },viewport.width<500);
  await page.goto(base+asset);
  const q=page.getByRole('heading',{name:'这张图是哪首歌？',exact:true});
  await q.waitFor();
  await page.waitForFunction(()=>document.querySelector('#art').naturalWidth>0);
  assert.deepEqual(external,[],'external scripts must stop before any network route');
  await page.waitForFunction(host=>window.cspBlocks.some(url=>url.includes(host)),live?'static.cloudflareinsights.com':'clip.fixture.test');
  assert.equal(await page.locator('html').getAttribute('data-space-appearance'),viewport.width<500?'light':'dark');
  assert(await page.locator('#frame').evaluate(el=>el.getBoundingClientRect().height/el.getBoundingClientRect().width<.76),'landscape framing avoids letterbox waste');
  await page.getByText('演示 · 画与歌名均为虚构',{exact:true}).waitFor();
  assert.equal(paths.filter(p=>p.startsWith('/api')).length,0,'default preview stays synthetic and requires no access');
  if(shots)await page.screenshot({path:shots+'/'+viewport.width+'-demo.png',fullPage:true});
  const flip=page.getByRole('button',{name:'直接翻面'});
  const next=page.locator('#next');
  const work=page.getByRole('link',{name:'回画桌看原版'});
  assert(await next.evaluate(el=>el.getBoundingClientRect().bottom<=innerHeight),'primary controls fit in the first viewport');
  const boxBefore=await next.boundingBox();
  await page.locator('#options button').first().press('Enter');
  const boxAfter=await next.boundingBox();
  assert(Math.abs(boxAfter.y-boxBefore.y)<2 && Math.abs(boxAfter.x-boxBefore.x)<2,
     `primary control shifted (${viewport.width}px): ${boxAfter.x-boxBefore.x},${boxAfter.y-boxBefore.y}`);
  assert.equal(await q.count(),0);
  assert(await page.locator('#prompt').evaluate(el=>el===document.activeElement));
  const variant=page.getByRole('button',{name:/同曲换图/});
  assert.equal(await variant.count(),1);
  const firstArt=await page.locator('#art').getAttribute('src');
  await variant.press('Enter');
  assert.notEqual(await page.locator('#art').getAttribute('src'),firstArt,'fictional demo can compare two artwork interpretations');
  const variantBox=await next.boundingBox();
  assert(Math.abs(variantBox.y-boxAfter.y)<2);
  assert.equal(paths.filter(p=>p.startsWith('/api')).length,0,'demo variants stay offline');
  assert.equal(await work.count(),0,'demo does not pretend to link to a real work');
  const previousDemo=await page.locator('#prompt').textContent();
  await next.press('Enter');
  await flip.press('Enter');
  assert.notEqual(await page.locator('#prompt').textContent(),previousDemo);
  const real=page.getByRole('button',{name:'用我的近期曲绘'});
  await real.click();
  await page.getByText(/登录箱庭后/).waitFor();
  const login=page.getByRole('link',{name:'登录箱庭',exact:true});
  assert.equal(await login.count(),1,'signed-out readers have an actionable sign-in path');
  assert.equal(await login.getAttribute('href'),'/');
  assert.equal(await login.getAttribute('target'),'_blank','sign-in does not discard the current round');
  assert.equal(await login.getAttribute('rel'),'noopener');
  const beforeDenial=await page.locator('#number').textContent();
  deny=403;
  await real.click();
  await page.getByText('当前账号不能读取曲绘。演示仍可继续。').waitFor();
  assert.equal(await login.count(),0,'re-authentication is not prescribed for 403');
  assert.equal(await page.locator('#number').textContent(),beforeDenial);
  await next.click();
  await q.waitFor();
  deny=false;
  await real.click();
  await page.getByText(/我的近期曲绘 ·/).waitFor();
  const retry=page.getByRole('button',{name:'重试这张'});
  await retry.waitFor();
  assert.match(await page.locator('#frame').ariaSnapshot(), /这幅图暂时读不到.*\n.*button "重试这张"/);
  const currentRound=await page.locator('#number').textContent();
  const thumbs=paths.filter(p=>p.startsWith('/api/atelier/images/'));
  failImage=false;
  await retry.press('Enter');
  await retry.waitFor({state:'hidden'});
  assert.doesNotMatch(await page.locator('#frame').ariaSnapshot(), /这幅图暂时读不到|重试这张/);
  assert.equal(await page.locator('#number').textContent(),currentRound);
  assert.equal(paths.filter(p=>p.startsWith('/api/atelier/images/')).at(-1),thumbs.at(-1));
  assert(await page.locator('#prompt').evaluate(el=>el===document.activeElement),'retry returns keyboard focus to the current round');
  assert.equal(await page.locator('#options button').count(),3);
  assert.equal(await page.getByText('不该重复',{exact:true}).count(),0);
  assert.equal(await page.getByText('不显示的图',{exact:true}).count(),0);
  const names=[];
  for(let i=0;i<4;i++){
   await flip.press('Enter');
   const title=await page.locator('#prompt').textContent();
   names.push(title);
   const [wid,ver]=title.includes('另一条街')?[42,103]:title.includes('纸上的海')?[43,105]:[44,106];
   assert.equal(await work.getAttribute('href'),`/#/space/atelier?work=${wid}&v=${ver}`);
   if(wid===44)assert.equal(await page.locator('#meta').textContent(),'','missing creation evidence does not invent a date');
   if(wid===42){
     assert.equal(await page.locator('#meta').textContent(),'作画日期 2026-12-01','near-midnight timestamps belong to the Tokyo creation day');
     if(!paths.some(p=>p.includes('/images/3/'))) {
       const viewHeight=await page.locator('#frame').evaluate(el=>el.getBoundingClientRect().height);
       await variant.press('Enter');
       assert.equal(await page.locator('#prompt').textContent(),title,'it is the same song, not the next round');
       assert.equal(await work.getAttribute('href'),'/#/space/atelier?work=42&v=102','source follows the exact alternate version');
       assert.equal(await page.locator('#meta').textContent(),'作画日期 2026-11-29');
       assert.equal(await page.locator('#frame').evaluate(el=>el.getBoundingClientRect().height),viewHeight);
       await page.waitForFunction(()=>document.querySelector('#art').complete);
       assert(paths.some(p=>p.includes('/images/3/')));
       assert(await variant.evaluate(el=>el===document.activeElement),'switching artwork does not steal keyboard focus');
       await variant.press('Enter');
       assert.equal(await work.getAttribute('href'),'/#/space/atelier?work=42&v=103');
     }
   } else assert.equal(await variant.count(),0,'only songs with distinct pictures offer a switch');
   await next.press('Enter');
  }
  assert.equal(new Set(names.slice(0,3)).size,3,'one pass never repeats a song');
  assert.notEqual(names[2],names[3],'new decks do not immediately repeat the last song');
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  assert.equal(await page.locator('audio,video').count(),0,'the preview never takes over playback');
  assert.deepEqual(writes,[]);
  assert.deepEqual(errors,[]);
  assert.deepEqual(external,[]);
  await page.getByRole('button',{name:'回演示'}).click();
  await page.getByText('演示 · 画与歌名均为虚构',{exact:true}).waitFor();
  single=true;
  await real.click();
  await page.getByText(/我的近期曲绘 ·/).waitFor();
  assert(await next.isDisabled(),'a one-picture deck cannot skip');
  const singleBefore=await next.boundingBox();
  await flip.press('Enter');
  const singleAfter=await next.boundingBox();
  assert(Math.abs(singleAfter.y-singleBefore.y)<2,'revealing a one-picture deck also keeps controls steady');
  await page.evaluate(()=>{ Math.random=()=>0.9999; });
  await page.getByRole('button',{name:'回演示'}).click();
  const shown=[];
  for(let i=0;i<10;i++){
    await flip.press('Enter');
    shown.push(await page.locator('#prompt').textContent());
    if(i===4){
      assert.match(await next.textContent(),/再玩一轮/,'ending a deck offers an explicit new round');
      await page.evaluate(()=>{ Math.random=()=>0; });
    }
    await next.press('Enter');
  }
  assert.equal(new Set(shown.slice(0,5)).size,5);
  assert.notEqual(shown[4],shown[5]);
  assert.notEqual(shown[4],shown[9],'the just-played entry is not pinned at the tail on every restart');
  await page.close();
 }
}finally{await browser.close();}
