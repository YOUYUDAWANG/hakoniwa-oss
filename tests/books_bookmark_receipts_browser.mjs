import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const base=live?'https://hakoniwa.example.com':'http://127.0.0.1:42468';
const source=process.env.BOOKS_ENTRY||'/static/space/books-view.js';
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/space/space-books.css">
<style>[hidden]{display:none!important}body{margin:0}#host{position:relative;height:100vh;display:flex}</style>
<div id="toast-host" popover="manual"></div><div id="host"></div><script type="module">
import {createBooksView} from '${source}';
document.querySelector('#host').append(createBooksView().root);
</script>`;
const epub=execFileSync('python3',['-c',`import io,sys,zipfile
b=io.BytesIO()
with zipfile.ZipFile(b,'w') as z:
 z.writestr('mimetype','application/epub+zip')
 z.writestr('META-INF/container.xml','<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0"><rootfiles><rootfile full-path="b.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
 z.writestr('b.opf','<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>合成书签测试</dc:title><dc:identifier id="id">urn:synthetic</dc:identifier><dc:language>en</dc:language></metadata><manifest><item id="a" href="a.xhtml" media-type="application/xhtml+xml"/><item id="b" href="b.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="a"/><itemref idref="b"/></spine></package>')
 for f in 'ab':
  z.writestr(f+'.xhtml','<html xmlns="http://www.w3.org/1999/xhtml"><head><title>'+f+'</title></head><body>'+''.join('<p>Synthetic paragraph '+str(i)+(' A small marker in an anonymous fixture.'*4)+'</p>' for i in range(1,160))+'</body></html>')
sys.stdout.buffer.write(b.getvalue())`]);
const book={id:7,title:'合成书签测试',readable:true,extension:'epub',file_name:'book.epub'};
const browser=await launchChromium();
try {
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:820},reducedMotion:'reduce'});
  const errors=[],adds=[],deletes=[];
  let marks=[];
  const received = (from, label) => Promise.race([from.promise, page.waitForTimeout(4500).then(()=>{throw new Error(label);})]);
  const firstAdd=Promise.withResolvers(),remaining=Promise.withResolvers();
  const openingFile=Promise.withResolvers(),openFile=Promise.withResolvers();
  const firstDelete=Promise.withResolvers(),finishDelete=Promise.withResolvers();
  page.on('pageerror',e=>errors.push(e.message));
  page.setDefaultTimeout(9000);
  await page.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url()),method=req.method();
   if(u.origin!==base)return route.abort();
   if(u.pathname==='/__books_fixture')return route.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/api/books/library')return route.fulfill({json:{books:[book]}});
   if(u.pathname==='/api/books/7/file'){
    openingFile.resolve();
    await openFile.promise;
    return route.fulfill({contentType:'application/epub+zip',body:epub});
   }
   if(u.pathname==='/api/books/7/reading')return route.fulfill({json:{book,state:{},highlights:[],bookmarks:marks,ok:true}});
   if(u.pathname==='/api/books/7/bookmarks'&&method==='POST'){
    const stamp={id:adds.length+1,book_id:7,...req.postDataJSON()};
    adds.push(stamp);
    if(stamp.id===1){firstAdd.resolve();await remaining.promise;}
    marks.push(stamp);return route.fulfill({json:{ok:true,bookmark:stamp}});
   }
   if(u.pathname==='/api/books/7/bookmarks/1'&&method==='DELETE'){
    deletes.push(1);
    if(deletes.length===1){firstDelete.resolve();await finishDelete.promise;return route.fulfill({status:500,json:{error:'合成取消失败'}});}
    marks=marks.filter(m=>m.id!==1);return route.fulfill({json:{ok:true}});
   }
   if(!u.pathname.startsWith('/static/')||method!=='GET')return route.abort();
   if(live)return route.continue();
   const ext=u.pathname.split('.').at(-1);
   try{return await route.fulfill({contentType:({css:'text/css',js:'text/javascript'})[ext]||'application/octet-stream',body:await readFile('hakoniwa'+u.pathname)});}
   catch{return route.abort();}
  });
  await page.goto(base+'/__books_fixture#/space/books');
  await page.getByRole('button',{name:'开始读',exact:true}).click();
  await received(openingFile,'fixture EPUB request not observed');
  const mark=page.locator('.bk-btn.is-mark');
  assert.equal(await mark.getAttribute('aria-disabled'),'true','no bookmark action is available before Foliate locates a real page');
  await mark.evaluate(el=>el.click());
  assert.equal(adds.length,0);
  openFile.resolve();
  await page.locator('.bk-loading').waitFor({state:'detached'});
  await page.waitForFunction(()=>document.querySelector('foliate-view')?.lastLocation?.cfi);
  assert.equal(await mark.getAttribute('aria-disabled'),'false');
  const click=()=>mark.evaluate(el=>el.click());
  await mark.click();
  await received(firstAdd,'fixture bookmark POST not observed');
  await click();
  await page.waitForTimeout(120);
  assert.equal(adds.length,1,'a repeated click on the same CFI must not emit another POST');
  assert.equal(await mark.getAttribute('aria-disabled'),'true');
  assert.equal(await mark.getAttribute('aria-pressed'),'false');
  await page.evaluate(()=>document.querySelector('foliate-view').goTo(1));
  await page.waitForFunction(()=>{ const v=document.querySelector('foliate-view'); return v?.lastLocation?.cfi && v.resolveNavigation(v.lastLocation.cfi)?.index===1; });
  const atB=await page.evaluate(()=>document.querySelector('foliate-view').lastLocation.cfi);
  assert.notEqual(atB,adds[0].cfi);
  assert.equal(await mark.getAttribute('aria-disabled'),'false','bookmarking the next chapter remains available');
  await click();
  await page.waitForFunction(()=>document.querySelector('.bk-btn.is-mark').getAttribute('aria-pressed')==='true');
  assert.equal(adds.length,2);
  remaining.resolve();
  await page.waitForFunction(()=>document.getElementById('toast-host').textContent.includes('已加书签'));
  await page.evaluate(cfi=>document.querySelector('foliate-view').goTo(cfi),adds[0].cfi);
  await page.waitForFunction(()=>{ const v=document.querySelector('foliate-view'); return v?.lastLocation?.cfi && v.resolveNavigation(v.lastLocation.cfi)?.index===0; });
  await page.waitForFunction(()=>document.querySelector('.bk-btn.is-mark').getAttribute('aria-pressed')==='true');
  await click();
  await received(firstDelete,'fixture bookmark DELETE not observed');
  await click();
  await page.waitForTimeout(100);
  assert.equal(deletes.length,1);
  finishDelete.resolve();
  const status=page.locator('#toast-host');
  await page.waitForFunction(()=>document.getElementById('toast-host').textContent.includes('合成取消失败'));
  assert.doesNotMatch(await status.textContent(),/已取消/);
  assert.equal(await mark.getAttribute('aria-pressed'),'true');
  await click();
  await page.waitForFunction(()=>document.querySelector('.bk-btn.is-mark').getAttribute('aria-pressed')==='false');
  assert.match(await status.textContent(),/已取消书签/);
  assert.equal(deletes.length,2);
  await page.getByRole('button',{name:'书内搜索'}).click();
  const search = page.getByRole('searchbox',{name:'在这本书里搜'});
  await search.fill('Synthetic');
  await search.evaluate(el=>{
   const v=document.querySelector('foliate-view');
   window.searchCalls=[];
   const underlying=v.search.bind(v);
   v.search=async function*(options){
    window.searchCalls.push(options.query);
    if(options.query==='模拟读取失败')throw new Error('合成的检索异常');
    yield* underlying(options);
   };
   el.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}));
   for(const key of ['Enter','Escape'])el.dispatchEvent(new KeyboardEvent('keydown',{key,isComposing:true,bubbles:true,cancelable:true}));
  });
  assert.deepEqual(await page.evaluate(()=>window.searchCalls),[], 'IME candidate confirmation does not search');
  assert.ok(await search.isVisible(),'IME Escape does not close book search');
  await search.evaluate(el=>el.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true})));
  await search.press('Enter');
  await page.locator('.bk-search-hit').first().waitFor();
  await search.fill('模拟读取失败');
  await search.press('Enter');
  await page.getByText('搜索暂时没完成，可以按回车重试。',{exact:true}).waitFor();
  assert.doesNotMatch(await page.locator('.bk-drawer').textContent(),/书里没有/);
  assert.equal(await search.evaluate(el=>el===document.activeElement),true);
  assert.deepEqual(errors,[]);
  console.log('BOOKMARK_RECEIPTS',width);
  await page.close();
 }
}finally{await browser.close();}
