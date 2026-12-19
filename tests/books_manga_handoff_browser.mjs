import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const browser=await launchChromium(), origin='http://127.0.0.1:42791';
const chapter={id:29,title:'第45話'}, count=36;
const book={id:193,title:'終將成為你',lang:'copy',progress:{chapter,page:0,count,at:1},marks:{}};
const errors=[], writes=[], dir=process.env.MANGA_FIXTURES;
let disconnected=false, requests=0, interrupt=false;
async function session(width) {
  const page=await browser.newPage({viewport:{width,height:810},hasTouch:width<500});
  page.setDefaultTimeout(4800);
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
    const req=route.request(),url=new URL(req.url()),p=url.pathname;
    if (url.origin!==origin) return route.abort();
    if (p.startsWith('/static/')) return route.fulfill({contentType:p.endsWith('.css')?'text/css':p.endsWith('.html')?'text/html':'text/javascript',body:await readFile('hakoniwa'+p)});
    if (disconnected) {if (/\/29\/\d+$/.test(p)) requests++;return route.abort();}
    if (req.method()==='POST') {
      const pos=req.postDataJSON();
      writes.push(pos);
      if (pos.action==='read' && pos.at>=book.progress.at) book.progress=pos;
      if (pos.action==='mark') book.marks['29-'+pos.page]=pos;
      return route.fulfill({json:{ok:true}});
    }
    if (p.endsWith('/shelf')) return route.fulfill({json:{items:[book]}});
    if (p.endsWith('/chapters')) return route.fulfill({json:{items:[chapter]}});
    if (p.endsWith('/info')) return route.fulfill({json:{author:'仲谷鳰'}});
    if (p.endsWith('/193/29')) return route.fulfill({json:{count}});
    if (interrupt && p.endsWith('/29/4')) {interrupt=false;return route.abort();}
    const idx=Number(p.split('/').pop());
    if (dir) return route.fulfill({contentType:'image/jpeg',body:await readFile(dir+'/'+(p.endsWith('cover')?'cover.jpg':'193.'+(idx%10)))});
    return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="800" height="1150"><rect width="800" height="1150" fill="white"/></svg>'});
  });
  await page.goto(origin+'/static/space/books-manga.html');
  await page.locator('.featured').waitFor();
  return page;
}
const ready=(page,n)=>page.waitForFunction(n=>document.querySelector('.swiper-slide-active img[data-page="'+n+'"]')?.naturalWidth>0,n);
const jump=(page,n)=>page.locator('.dock input').evaluate((e,n)=>{e.value=n;e.dispatchEvent(new Event('change'));},n);
const click=(page,name)=>page.getByRole('button',{name,exact:true}).first().click();
try {
  const mac=await session(1280),phone=await session(390);
  for(const p of [phone,mac]) {await click(p,'继续阅读');await ready(p,0);}
  await jump(mac,9);await ready(mac,9);
  await click(mac,'添加书签');
  await mac.waitForTimeout(500);
  await click(phone,'返回作品');await click(phone,'返回');
  await phone.locator('#library').click();
  await click(phone,'继续阅读');
  await phone.locator('.swiper-slide-active img').first().waitFor();
  assert.equal(await phone.locator('.dock input').inputValue(),'9');
  assert.equal(await phone.locator('.bookmark').getAttribute('aria-pressed'),'true');
  await phone.waitForTimeout(400);
  assert.deepEqual(writes.filter(w=>w.action==='read').map(w=>w.page),[9]);
  assert.deepEqual(errors,[]);
  console.log('warm handoff OK');
  await click(phone,'返回作品');
  await click(phone,'下载');
  interrupt=true;
  await phone.locator('.file .link').click();
  await phone.getByText(/已暂停 4 /).waitFor();
  if(dir) await phone.screenshot({path:dir+'/paused.png'});
  await phone.reload();
  await click(phone,'本机下载');
  await click(phone,'继续');
  await phone.getByText(/已下载 · /).waitFor({timeout:22000});
  if(dir) await phone.screenshot({path:dir+'/saved.png'});
  disconnected=true;
  await phone.reload();
  await click(phone,'本机下载');
  await phone.locator('.file .link').click();
  await ready(phone,9);
  for (let i=0;i<count*5;i++) {
    await jump(phone,i%count);
    await ready(phone,i%count);
    assert.ok(await phone.locator('.stage img').count()<=5);
  }
  await phone.waitForTimeout(400);
  assert.equal(requests,0);
  assert.equal(book.progress.page,9);
  disconnected=false;
  await phone.evaluate(()=>window.dispatchEvent(new Event('online')));
  await phone.waitForFunction(()=>!JSON.parse(localStorage.getItem('hk.manga.pending.v1')).length);
  assert.equal(book.progress.page,35);
  await phone.evaluate(()=>document.querySelector('#reader').close());
  await click(phone,'本机下载');
  await click(phone,'移除下载');await click(phone,'确认移除');
  await phone.getByText('还没有下载的漫画').waitFor();
  assert.equal(await phone.evaluate(()=>new Promise(resolve=>{
    const req=disk.transaction('pages').objectStore('pages').count();
    req.onsuccess=()=>resolve(req.result);
  })),0);
  assert.deepEqual(errors,[]);
  console.log('resumable download, 180 offline page turns, sync and removal OK');
} finally {await browser.close();}
