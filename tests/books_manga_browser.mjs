import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';
const browser=await launchChromium();
const origin='http://127.0.0.1:42791';
const dir=process.env.MANGA_FIXTURES;
const catalog={id:193,title:'終將成為你'};
const chapters=[{id:1,title:'其他系列：宣传图'},{id:2,title:'单行本：第01卷'},{id:3,title:'第24话'},{id:4,title:'第45話'}];
try {
  for(const width of [390,1280]) {
    const mobile=width<500;
    const page=await browser.newPage({viewport:{width,height:810},hasTouch:mobile,isMobile:mobile});
    page.setDefaultTimeout(4500);
    const errors=[],writes=[];
    page.on('pageerror',e=>errors.push(e.message));
    let fail=false;
    await page.route('**/*',async route=>{
      const req=route.request(),url=new URL(req.url()),p=url.pathname;
      if (url.origin!==origin) return route.abort();
      if (p.startsWith('/static/')) return route.fulfill({contentType:p.endsWith('.css')?'text/css':p.endsWith('.html')?'text/html':'text/javascript',body:await readFile('hakoniwa'+p)});
      if (req.method()==='POST') { writes.push(req.postDataJSON());return route.fulfill({json:{ok:true}}); }
      if (p.endsWith('/shelf')) return route.fulfill({json:{items:[]}});
      if (p.includes('/catalog/')) return route.fulfill({json:{items:[catalog]}});
      if (p.endsWith('/info')) return route.fulfill({json:{author:'仲谷鳰',status:'COMPLETED'}});
      if (p.endsWith('/chapters')) return route.fulfill({json:{items:chapters}});
      if (/manga\/193\/\d+$/.test(p)) return route.fulfill({json:{count:36}});
      const idx=Number(p.split('/').pop());
      if (fail && idx===24) {fail=false;return route.fulfill({status:502});}
      if (dir) return route.fulfill({contentType:'image/jpeg',body:await readFile(dir+'/'+(p.endsWith('cover')?'cover.jpg':'193.'+(idx%10)))});
      return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="800" height="1150"><rect width="800" height="1150" fill="white"/></svg>'});
    });
    const click=async text=>page.getByRole('button',{name:text,exact:true}).first().click();
    const shot=async name=>{if(dir)await page.screenshot({path:dir+'/'+width+name+'.png'});};
    await page.goto(origin+'/static/space/books-manga.html');
    await click(catalog.title);
    await page.locator('.chapter').first().waitFor();
    assert.equal(await page.locator('.chapter').first().innerText(),'第01卷');
    await click('收藏');await click('连载');await shot('detail');
    await click('第45話');
    const ready=async n=>page.waitForFunction(n=>document.querySelector('.swiper-slide-active img[data-page="'+n+'"]')?.naturalWidth>0,n);
    await ready(0);
    if (mobile) await page.touchscreen.tap(55,400);
    else await page.mouse.click(90,400);
    await ready(1);
    await page.waitForTimeout(260);
    await page.keyboard.press('Tab');await click('添加书签');
    await click('阅读选项');await shot('settings');
    if (!mobile) {
      await click('双页');await ready(2);
      await page.waitForTimeout(300);
      const images=await page.locator('.swiper-slide-active img').evaluateAll(a=>a.map(i=>i.getBoundingClientRect().x));
      assert.ok(images[0]>images[1]);
      await shot('double');
      await click('阅读选项');await click('单页');
    } else {await click('单页');}
    await ready(1);
    if (mobile) {
      await page.touchscreen.tap(189,400);
      await page.touchscreen.tap(189,400);
    } else await page.mouse.dblclick(640,400,{delay:70});
    await page.waitForFunction(()=>document.querySelector('.swiper').swiper.zoom.scale>1);
    await page.keyboard.press('-');
    await page.waitForTimeout(380);
    if (!mobile) {
      await page.mouse.move(330,400);
      await page.mouse.down();
      await page.mouse.move(1000,400,{steps:12});
      await page.mouse.up();
      await ready(2);
    }
    const seek=async n=>page.locator('input[type=range]').evaluate((e,n)=>{e.value=n;e.dispatchEvent(new Event('input'));e.dispatchEvent(new Event('change'));},n);
    fail=true;
    await seek(24);
    await page.locator('.reload').click();await ready(24);
    await page.keyboard.press('ArrowRight');await ready(23);await page.waitForTimeout(380);
    assert.ok(await page.locator('.swiper img').count()<=5);
    await shot('page');
    await page.keyboard.press('Tab');
    await click('返回作品');await click('书签');
    await page.locator('.marks button').click();await ready(1);
    await click('阅读选项');await click('连续滚动');
    await page.waitForFunction(()=>document.querySelector('.slice img[data-page="0"]')?.naturalWidth>0);
    await page.waitForTimeout(380);
    await page.locator('.continuous').evaluate(e=>e.scrollTop=0);
    await page.waitForTimeout(480);
    assert.equal(writes.filter(w=>w.action==='read').at(-1)?.page,0);
    await page.keyboard.press('Escape');await page.keyboard.press('Escape');
    await click('我的书架');
    await page.getByText('已收藏 · 正在读').waitFor();
    await shot('library');
    await page.reload();await click('继续阅读');
    await page.waitForFunction(()=>document.querySelector('.slice img[data-page="0"]')?.naturalWidth>0);
    assert.deepEqual(errors,[]);
    console.log(width,'OK',writes.length);
    await page.close();
  }
}finally{await browser.close();}
