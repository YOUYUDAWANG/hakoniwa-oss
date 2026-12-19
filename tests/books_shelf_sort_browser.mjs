import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const origin=live?'https://hakoniwa.example.com':'http://127.0.0.1:36857';
const entry=process.env.BOOKS_ENTRY||'/static/space/books-view.js';
const css=process.env.BOOKS_CSS||'/static/space/space-books.css';
const html=`<!doctype html><meta charset=utf-8><meta name="viewport" content="width=device-width">
<link rel=stylesheet href="${css}"><main class="hk-space-root"></main><div id=toast-host popover=manual></div>
<script type=module>
import {createBooksView} from '${entry}';
const view=createBooksView();document.querySelector('main').append(view.root);view.reveal();
</script>`;
const books=[{id:11,title:'合成书甲',readable:true},{id:12,title:'合成书乙',readable:true}];
function gate(){let mark,finish;return {seen:new Promise(r=>mark=r),result:new Promise(r=>finish=r),mark,finish};}
const browser=await launchChromium();
try{
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:840},reducedMotion:'reduce'});
  page.setDefaultTimeout(5500);
  const orders=[],writes=[],errors=[],gates=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async r=>{
   const req=r.request(),u=new URL(req.url());
   if(u.origin!==origin)return r.abort();
   if(req.method()!=='GET'){writes.push(u.pathname);return r.abort();}
   if(u.pathname==='/books-sort-fixture')return r.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/api/books/library'){
    if(u.searchParams.get('offset')==='2')return r.fulfill({json:{books:[books[0],{id:13,title:'第三本',readable:true}]}});
    const order=u.searchParams.get('sort');orders.push(order);
    const g=gates.shift();
    if(g){g.mark();if(!await g.result)return r.fulfill({status:422,json:{detail:'合成读取失败'}});}
    return r.fulfill({json:{books:order==='recent'?books:[...books].reverse(),next_offset:2}});
   }
   if(u.pathname.startsWith('/api/'))return r.fulfill({json:{}});
   if(u.pathname.startsWith('/static/')){
    if(live)return r.continue();
    try{return r.fulfill({contentType:u.pathname.endsWith('.css')?'text/css':'text/javascript',body:await readFile('hakoniwa'+u.pathname)});}
    catch{return r.abort();}
   }
   return r.abort();
  });
  await page.goto(origin+'/books-sort-fixture');
  const recent=page.getByRole('tab',{name:'最近读',exact:true});
  const added=page.getByRole('tab',{name:'最新加入',exact:true});
  await page.getByRole('button',{name:'打开《合成书甲》',exact:true}).last().waitFor();
  const ids=()=>page.locator('.sp-bk-item').evaluateAll(nodes=>nodes.map(n=>n.dataset.bookId));
  const stored=()=>page.evaluate(()=>localStorage.getItem('hk.books.sort'));
  const oldGrid=await ids();
  const failure=gate();gates.push(failure);
  await added.press('Enter');await failure.seen;
  assert.ok(await added.evaluate(el=>el===document.activeElement),'refresh may not remove the sort tab itself');
  assert.equal(await recent.getAttribute('aria-selected'),'true','old list must still be described by its actual sort while waiting');
  assert.equal(await stored(),null,'do not persist unconfirmed sorting');
  failure.finish(false);
  await page.getByText(/没换成.*最近读/).waitFor();
  assert.deepEqual(await ids(),oldGrid);
  assert.equal(await recent.getAttribute('aria-selected'),'true');
  assert.ok(await added.evaluate(el=>el===document.activeElement));
  await added.press('Enter');
  await page.waitForFunction(()=>document.querySelector('.sp-bk-item')?.dataset.bookId==='12');
  assert.equal(await added.getAttribute('aria-selected'),'true');
  assert.equal(await stored(),'added');
  const prior=gate();gates.push(prior);
  await recent.press('Enter');await prior.seen;
  await added.press('Enter');
  const old=page.waitForResponse(r=>r.url().includes('/api/books/library')&&new URL(r.url()).searchParams.get('sort')==='recent');
  prior.finish(true);await old;
  await page.waitForFunction(()=>document.querySelector('[role=tablist]')?.getAttribute('aria-busy')!== 'true');
  assert.equal(await added.getAttribute('aria-selected'),'true');
  assert.equal(await stored(),'added');
  assert.deepEqual(await ids(),['12','11']);
  assert.deepEqual(orders,['recent','added','added','recent','added']);
  await page.getByRole('button',{name:'加载更多'}).click();
  await page.locator('[data-book-id="13"]').first().waitFor();
  assert.deepEqual(await ids(),['12','11','13']);
  assert.equal(await page.getByRole('button',{name:'加载更多'}).count(),0);
  assert.deepEqual(writes,[]);assert.deepEqual(errors,[]);
  await page.close();
  console.log('BOOKS_SHELF_SORT',live?'live':'local',width);
 }
}finally{await browser.close();}
