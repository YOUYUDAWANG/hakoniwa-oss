import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const bundle=process.argv.find(a=>/^books-view-[A-Z0-9]+\.js$/.test(a));
const live=process.argv.includes('--live');
const base=live?'https://hakoniwa.example.com':'http://127.0.0.1:42465';
const books=[
 {id:1,title:'当下手选书',readable:true,extension:'epub'},
 {id:2,title:'较慢合成下载',readable:true,extension:'epub'},
 {id:3,title:'立即接着阅读',readable:true,extension:'epub'},
 {id:4,title:'合成本地导入',readable:true,extension:'epub'},
];
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/space/space-books.css"><style>.sp-bk-posture{height:100vh}</style>
<div id="toast-host" popover="manual"></div><main class="hk-space-root"></main><script type="module">
import {createBooksView} from '${bundle?'/static/dist/c/'+bundle:'/static/space/books-view.js'}';
const view=createBooksView();document.querySelector('main').append(view.root);view.reveal();window.bookShelf=view;
</script>`;
const browser=await launchChromium();
try{
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:820}});page.setDefaultTimeout(5000);
  const downloads=[],reads=[],errors=[],unexpected=[],fileReleases=[];
  const finished=new Set([1]),releases=new Map();
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url());
   if(u.origin!==base)return route.abort();
   if(u.pathname==='/book-fixture')return route.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/api/books/manga/shelf')return route.fulfill({json:{items:[]}});
   if(u.pathname==='/api/books/library')return route.fulfill({json:{books:books.filter(b=>finished.has(b.id))}});
   if(u.pathname==='/api/books/status')return route.fulfill({json:{zlibrary:{connected:true}}});
   if(u.pathname==='/api/books/search'){
     const book=u.searchParams.get('q')==='第一条合成搜索'?books[1]:books[2];
     return route.fulfill({json:{books:[{...book,ref:'synthetic-'+book.id}]}});
   }
   if(u.pathname==='/api/books/download'&&req.method()==='POST'){
     const id=Number(req.postDataJSON().ref.split('-').at(-1));
     downloads.push(id);
     await new Promise(r=>releases.set(id,r));
     finished.add(id);
     return route.fulfill({json:{book:books[id-1]}});
   }
   if(u.pathname==='/api/books/upload'&&req.method()==='POST'){
     assert.match(req.headers()['content-type'],/^multipart\/form-data; /);
     await new Promise(r=>releases.set(4,r));
     finished.add(4);
     return route.fulfill({json:{book:books[3]}});
   }
   const reading=u.pathname.match(/^\/api\/books\/(\d+)\/reading$/);
   if(reading&&req.method()==='GET'){
     const id=Number(reading[1]);reads.push(id);
     return route.fulfill({json:{book:books[id-1],state:{},highlights:[]}});
   }
   if(/^\/api\/books\/\d+\/file$/.test(u.pathname)){
     await new Promise(r=>fileReleases.push(r));
     try{return await route.fulfill({status:404,json:{}});}catch{return;}
   }
   if(u.pathname.startsWith('/api/')&&req.method()==='GET')return route.fulfill({json:{}});
   if(u.pathname.startsWith('/api/')){unexpected.push(u.pathname);return route.abort();}
   if(!u.pathname.startsWith('/static/')||req.method()!=='GET')return route.abort();
   if(live)return route.continue();
   const mime=u.pathname.endsWith('.css')?'text/css':u.pathname.endsWith('.js')?'text/javascript':'application/octet-stream';
   try{return route.fulfill({contentType:mime,body:await readFile('hakoniwa'+u.pathname)});}catch{return route.abort();}
  });
  const search=page.getByRole('searchbox',{name:'搜索书城'});
  const begin=async (q)=>{
   await page.getByRole('button',{name:'书城',exact:true}).click();
   await search.fill(q);await search.press('Enter');
   const request=page.waitForRequest(r=>r.url().endsWith('/books/download'));
   await page.getByRole('button',{name:'加入书架',exact:true}).click();await request;
  };
  const release=async id=>{
   for(let i=0;i<40&&!releases.has(id);i++)await new Promise(r=>setTimeout(r,12));
   assert.ok(releases.has(id)); releases.get(id)();
  };
  await page.goto(base+'/book-fixture#/space/books');
  await begin('第一条合成搜索');
  await page.getByRole('button',{name:'书架',exact:true}).click();
  const startedReading=page.waitForRequest(r=>r.url().endsWith('/books/1/file'));
  await page.locator('.sp-bk-grid').getByRole('button',{name:'打开《当下手选书》'}).click();
  await page.waitForURL(url=>url.hash.endsWith('id=1'));
  await startedReading;
  await release(2);
  await page.locator('.sp-bk-grid').getByRole('button',{name:'打开《较慢合成下载》',exact:true}).waitFor({state:'attached'});
  await page.waitForTimeout(150);
  assert.equal(new URL(page.url()).hash,'#/space/books?id=1','a completed download must not replace the newer manually opened book');
  assert.deepEqual(reads,[1]);
  await page.evaluate(()=>bookShelf.dismissBackLayer());
  await page.waitForURL(url=>url.hash==='#/space/books');
  await begin('第二条合成搜索');await release(3);
  const ready=page.getByRole('button',{name:'打开',exact:true});
  await ready.waitFor();
  assert.equal(new URL(page.url()).hash,'#/space/books','adding to the shelf must not start a reader');
  await ready.click();
  await page.waitForURL(url=>url.hash.endsWith('id=3'));
  assert.deepEqual(downloads,[2,3],'opening the finished result does not request another download');
  await page.evaluate(()=>bookShelf.dismissBackLayer());
  await page.waitForURL(url=>url.hash==='#/space/books');
  await page.getByRole('button',{name:'书架',exact:true}).click();
  const upload=page.waitForRequest(r=>r.url().endsWith('/books/upload'));
  await page.locator('input[type=file]').setInputFiles({
   name:'synthetic.epub',mimeType:'application/epub+zip',buffer:Buffer.from('synthetic local attachment; never uploaded externally'),
  });
  await upload;
  await page.locator('.sp-bk-grid').getByRole('button',{name:'打开《当下手选书》'}).click();
  await page.waitForURL(url=>url.hash.endsWith('id=1'));
  await release(4);
  await page.locator('.sp-bk-grid').getByRole('button',{name:'打开《合成本地导入》'}).waitFor({state:'attached'});
  await page.waitForTimeout(120);
  assert.equal(new URL(page.url()).hash,'#/space/books?id=1','a local import receipt also cannot replace the latest book');
  assert.deepEqual(downloads,[2,3]);
  assert.deepEqual(unexpected,[]);
  assert.deepEqual(errors,[]);
  for(const r of fileReleases)r();
  console.log('BOOK_DOWNLOAD_FOLLOWS_LATEST_READING_INTENT',width);
  await page.close();
 }
}finally{await browser.close();}
