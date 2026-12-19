import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const dir=process.env.SERIES_FIXTURES;
const entries=dir?JSON.parse(await readFile(dir+'/shelf.json')):[
  ...Array.from({length:10},(_,i)=>({id:15-i,title:'样书 '+(10-i),readable:true,
    series:{key:'sample',title:'样书',volume:10-i},reading:i===5?{last_read_at:'2026-01-01',fraction:.4}:{}})),
  ...Array.from({length:5},(_,i)=>({id:i+1,title:'独立作品 '+i,readable:true})),
];
const browser=await launchChromium(), origin='http://127.0.0.1:42793';
const html='<!DOCTYPE html><meta charset=utf-8><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/static/space/space-books.css"><style>body{margin:0;font-family:system-ui}#host{height:100dvh;display:flex}</style><div id="host" class="hk-space-root"></div><script type=module>import {createBooksView} from "/static/space/books-view.js";window.view=createBooksView();host.append(view.root)</script>';
try {
  for (const width of [1280,390]) {
    const page=await browser.newPage({viewport:{width,height:870}});
    page.setDefaultTimeout(7000);
    const errors=[];
    let unread=false;
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const req=route.request(),url=new URL(req.url()),p=url.pathname;
      if(url.origin!==origin||req.method()!=='GET')return route.abort();
      if(p==='/')return route.fulfill({contentType:'text/html',body:html});
      if(p.startsWith('/static/'))return route.fulfill({contentType:p.endsWith('.css')?'text/css':'text/javascript',body:await readFile('hakoniwa'+p)});
      if(p.endsWith('/library'))return route.fulfill({json:{books:unread?entries.map(b=>({...b,reading:{}})):entries}});
      if(dir&&p.endsWith('/cover'))return route.fulfill({contentType:'image/jpeg',body:await readFile(dir+'/'+p.split('/')[3]+'.jpg')});
      return route.fulfill({json:{items:[]}});
    });
    const shot=async name=>{if(dir){await page.waitForTimeout(550);await page.screenshot({path:dir+'/'+name+width+'.png'});}};
    await page.goto(origin+'/#/space/books');
    const stack=page.locator('.sp-bk-stack'),grid=page.locator('.sp-bk-grid');
    await stack.waitFor();
    assert.equal(await grid.locator('article').count(),6);
    await shot('library');
    await stack.click();
    const labels=await grid.locator('.sp-bk-item-title').allTextContents();
    assert.deepEqual(labels,Array.from({length:10},(_,i)=>'第 '+(i+1)+' 卷'));
    assert.equal(await grid.locator('article').first().getAttribute('data-book-id'),'6');
    assert.equal(await grid.locator('article').last().getAttribute('data-book-id'),'15');
    const latest=entries.filter(b=>b.series?.key===entries[0].series.key&&b.reading?.last_read_at)
      .sort((a,b)=>b.reading.last_read_at.localeCompare(a.reading.last_read_at))[0];
    assert.equal(await page.locator('.sp-bk-kicker').textContent(),'第 '+latest.series.volume+' 卷');
    await shot('volumes');
    assert.equal(await page.evaluate(()=>view.dismissBackLayer()),true);
    await stack.waitFor();
    assert.ok(await stack.evaluate(e=>e===document.activeElement));
    await page.getByRole('searchbox',{name:'搜索书架'}).fill(entries[0].title);
    assert.equal(await grid.locator('article').count(),1);
    assert.equal(await grid.locator('article').first().getAttribute('data-book-id'),'15');
    unread=true;
    await page.reload();
    await stack.waitFor();
    assert.equal(await page.locator('.sp-bk-hero-title').textContent(),entries[9].title);
    assert.deepEqual(errors,[]);
    console.log(width,'series OK');
    await page.close();
  }
} finally {await browser.close();}
