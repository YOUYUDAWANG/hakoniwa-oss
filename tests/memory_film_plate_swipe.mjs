import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const origin=live?'https://hakoniwa.example.com':'http://127.0.0.1:41031';
const dir='/static/lab/memory-film/';
const browser=await launchChromium();
try{
  for(const width of [320,390,768]){
    const context=await browser.newContext({viewport:{width,height:810},hasTouch:true,isMobile:true,reducedMotion:'reduce'});
    const page=await context.newPage();
    page.setDefaultTimeout(4500);
    const writes=[], errors=[], media=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const req=route.request(),u=new URL(req.url());
      if(u.origin!==origin)return route.abort();
      if(req.method()!=='GET'){writes.push(u.pathname);return route.abort();}
      if(req.resourceType()==='media'){media.push(u.pathname);return route.abort();}
      if(u.pathname==='/api/space/memory-film')return route.fulfill({status:401,json:{}});
      if(!u.pathname.startsWith(dir)&&!['/static/space/space-appearance.js','/static/space/focus-modality.js'].includes(u.pathname))return route.abort();
      if(live)return route.continue();
      const mime=u.pathname.endsWith('.js')?'text/javascript':u.pathname.endsWith('.css')?'text/css':'text/html';
      return route.fulfill({contentType:mime,body:await readFile(new URL('../hakoniwa'+u.pathname,import.meta.url))});
    });
    await page.goto(origin+dir+'index.html');
    const counter=page.locator('#strip-counter'), plate=page.locator('.mf-visual-pair');
    await plate.waitFor();
    await page.getByText('左右滑动，换一晚',{exact:true}).waitFor();
    const brand=await page.locator('.mf-back-link span').evaluate(el=>{
      const range=new Range();range.selectNodeContents(el);return range.getClientRects().length;
    });
    assert.equal(brand,1,'the navigation label must never fold into two lines');
    if (process.env.FILM_SWIPE_SHOTS) await page.screenshot({path:process.env.FILM_SWIPE_SHOTS+'/film-'+width+'.png'});
    const cdp=await context.newCDPSession(page);
    const touch=(type,points)=>cdp.send('Input.dispatchTouchEvent',{type,touchPoints:points.map(([x,y,id=1])=>({x:Math.round(x),y:Math.round(y),id}))});
    const first=await counter.innerText();
    const platePoint=async()=>{ const b=await plate.boundingBox();return [b.x+b.width*.70,b.y+Math.min(90,b.height/2)]; };
    const swipe=async (x,y,dx,dy)=>{
      await touch('touchStart',[[x,y]]);
      for(let i=1;i<=5;i++)await touch('touchMove',[[x+dx*i/5,y+dy*i/5]]);
      await touch('touchEnd',[]);
      await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    };
    let [x,y]=await platePoint();
    await swipe(x,y,-115,9);
    const second=await counter.innerText();
    assert.notEqual(second,first,'swiping the visual plate moves exactly one night');
    assert.match(second,/^02\s*\//);
    [x,y]=await platePoint();
    await swipe(x-115,y,115,0);
    assert.equal(await counter.innerText(),first);
    [x,y]=await platePoint();
    await swipe(x,y,-28,1);
    assert.equal(await counter.innerText(),first,'short touch cannot flip');
    await touch('touchStart',[[x,y]]);
    await touch('touchStart',[[x,y],[x-40,y+20,2]]);
    await touch('touchMove',[[x-85,y],[x-60,y+20,2]]);
    await touch('touchEnd',[]);
    assert.equal(await counter.innerText(),first,'multi-touch cannot flip');
    [x,y]=await platePoint();
    await swipe(x,y,-5,-95);
    assert.equal(await counter.innerText(),first,'vertical scrolling cannot flip');
    assert.equal(await plate.evaluate(e=>getComputedStyle(e).touchAction),'pan-y pinch-zoom');
    await page.locator('#btn-next').tap();
    assert.equal(await counter.innerText(),second,'existing navigation remains available');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true);
    assert.deepEqual(writes,[]);assert.deepEqual(media,[]);assert.deepEqual(errors,[]);
    await context.close();
    console.log('MEMORY_FILM_TOUCH',width);
  }
} finally { await browser.close(); }
