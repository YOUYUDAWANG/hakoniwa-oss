import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';
const browser=await launchChromium(),origin='http://127.0.0.1:42792';
const dir=process.env.MANGA_FIXTURES;
const book={id:193,title:'自然社会',authors:'亚里士多德',readable:true,reading:{last_read_at:'2025-01-01T00:00:00Z',fraction:.42}};
const comic={id:193,title:'終將成為你',lang:'copy'};
const chapter={id:29,title:'第45話'};
const html='<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/static/space/space-books.css"><style>body{margin:0;font-family:system-ui}#host{display:flex;height:100dvh}</style><div id="host" class="hk-space-root"></div><script type="module">import {createBooksView} from "/static/space/books-view.js";host.append(createBooksView().root)</script>';
try {
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:840},isMobile:width<500,hasTouch:width<500});
  page.setDefaultTimeout(6000);
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  let saved=null;
  const slowScript=Promise.withResolvers();
  await page.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),p=u.pathname;
    if(u.origin!==origin)return r.abort();
    if(p==='/')return r.fulfill({contentType:'text/html',body:html});
    if(p.endsWith('/manga/shelf.js')) await slowScript.promise;
    if(p.startsWith('/static/'))return r.fulfill({contentType:p.endsWith('.css')?'text/css':p.endsWith('.html')?'text/html':'text/javascript',body:await readFile('hakoniwa'+p)});
    if(p==='/api/books/library')return r.fulfill({json:{books:[book]}});
    if(req.method()==='POST'){
      assert.equal(p,'/api/books/manga/shelf/193');
      const data=req.postDataJSON();
      if(data.action==='pin')saved={...comic,pinned:data.enabled};
      else if(data.action==='read')saved.progress=data;
      return r.fulfill({json:{ok:true}});
    }
    if(p.endsWith('/shelf'))return r.fulfill({json:{items:saved?[saved]:[]}});
    if(p.includes('catalog'))return r.fulfill({json:{items:[comic]}});
    if(p.endsWith('/chapters'))return r.fulfill({json:{items:[chapter]}});
    if(p.endsWith('/info'))return r.fulfill({json:{author:'仲谷鳰'}});
    if(p.endsWith('/193/29'))return r.fulfill({json:{count:36}});
    if(dir)return r.fulfill({contentType:'image/jpeg',body:await readFile(dir+'/'+(p.endsWith('cover')?'cover.jpg':'193.1'))});
    return r.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="80" height="120"/>'});
  });
  const shot=async name=>{if(dir)await page.screenshot({path:dir+'/'+width+name+'.png'});};
  const click=(scope,name)=>scope.getByRole('button',{name,exact:true}).first().click();
  await page.goto(origin);
  await click(page,'书城');await click(page,'漫画');
  const frame=page.frameLocator('.sp-bk-store iframe');
  const query=frame.locator('input[type=search]');
  await query.waitFor({state:'attached'});
  const premature=await query.isVisible();
  slowScript.resolve();
  assert.equal(premature,false,'a native form submit before handlers bind loses the store route');
  await query.fill('终将成为你');await query.press('Enter');
  await frame.locator('.card').first().waitFor();
  assert.equal(await query.inputValue(),'终将成为你');
  await shot('shop');
  await click(frame,comic.title);await click(frame,'加入书架');
  await frame.getByText('已在书架',{exact:true}).waitFor();
  await click(frame,'第45話');
  await frame.locator('.swiper-slide-active img').first().evaluate(i=>i.decode());
  await click(frame,'返回作品');await click(frame,'返回');
  await click(page,'书架');
  await page.locator('[data-book-id="manga-193"]').waitFor();
  assert.equal(await page.locator('.sp-bk-item').count(),2);
  await page.locator('.sp-bk-hero-title').getByText(comic.title).or(page.getByRole('heading',{name:comic.title})).first().waitFor();
  await shot('mixed');
  await click(page,'图书');
  assert.equal(await page.locator('.sp-bk-item').count(),1);
  await click(page,'全部');
  await page.getByRole('searchbox',{name:'搜索书架'}).fill('終將');
  assert.equal(await page.locator('.sp-bk-item').count(),1);
  await click(page,'继续读');
  const reader=page.frameLocator('.sp-bk-comic iframe');
  await reader.locator('.swiper-slide-active img').first().evaluate(i=>i.decode());
  await click(reader,'返回作品');await click(reader,'返回');
  await page.locator('.sp-bk-comic').waitFor({state:'detached'});
  assert.deepEqual(errors,[]);
  console.log(width,'mixed shelf OK');
  await page.close();
 }
} finally {await browser.close();}
