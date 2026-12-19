import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const origin=live?'https://hakoniwa.example.com':'http://127.0.0.1:42462';
const entry=process.env.BOOKS_DIST_MODULE||'/static/space/books-view.js';
const mime={html:'text/html',js:'text/javascript',css:'text/css',svg:'image/svg+xml'};
const textOf=id=>'独立合成电子书内容 '+id;
const items=[1,2,3].map(id=>({id,title:'合成电子书 '+id,readable:true,extension:'epub',file_name:'fixture.epub'}));
function epub(id){
  return execFileSync('python3',['-c',`import io,sys,zipfile
n=sys.argv[1]
b=io.BytesIO()
with zipfile.ZipFile(b,'w') as z:
 z.writestr('mimetype','application/epub+zip')
 z.writestr('META-INF/container.xml','<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="index.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
 z.writestr('index.opf','<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Synthetic Book '+n+'</dc:title><dc:identifier id="id">urn:fixture:'+n+'</dc:identifier><dc:language>zh</dc:language></metadata><manifest><item id="chapter" href="chapter.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="chapter"/></spine></package>')
 z.writestr('chapter.xhtml','<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Synthetic chapter</title></head><body><h1>独立合成电子书内容 '+n+'</h1><p>这段文字仅用于真实浏览器验收。</p></body></html>')
sys.stdout.buffer.write(b.getvalue())`,String(id)]);
}
const buffers=new Map(items.map(b=>[b.id,epub(b.id)]));
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/space/space-books.css">
<style>body{margin:0}#host{position:relative;height:100vh;display:flex}</style>
<div id="toast-host" popover="manual"></div><div id="host" class="hk-space-root"></div>
<script type="module">
import {createBooksView} from '${entry}';
window.shelf=createBooksView();document.querySelector('#host').append(shelf.root);
</script>`;
const browser=await launchChromium();
try{
 for(const width of [320,390,1280]){
  const page=await browser.newPage({viewport:{width,height:850},reducedMotion:'reduce',hasTouch:width<640,isMobile:width<640});
  page.setDefaultTimeout(5500);
  const pending=new Map(), errors=[], writes=[], progress=[];
  let holdProgress=false;
  page.on('pageerror',e=>errors.push(e.message));
  await page.clock.install();
  await page.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url());
   if(u.origin!==origin)return route.abort();
   if(u.pathname==='/fixture')return route.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/api/books/library')return route.fulfill({json:{books:items}});
   const match=u.pathname.match(/^\/api\/books\/([1-3])\/(reading|file)$/);
   if(match){
    const id=Number(match[1]);
    if(match[2]==='reading'){
     if(req.method()==='PUT'){
      const body={id,...req.postDataJSON()};
      writes.push(body);
      if(holdProgress)await new Promise(release=>progress.push({body,release}));
      return route.fulfill({json:{ok:true}});
     }
     return route.fulfill({json:{book:items[id-1],state:{},highlights:[]}});
    }
    if(id!==2)await new Promise(resolve=>{pending.set(id,resolve);});
    try{return await route.fulfill({contentType:'application/epub+zip',body:buffers.get(id)});}
    catch {return;}
   }
   if(!u.pathname.startsWith('/static/')||req.method()!=='GET')return route.abort();
   if(live)return route.continue();
   const ext=u.pathname.split('.').at(-1);
   try{return await route.fulfill({contentType:mime[ext]||'application/octet-stream',body:await readFile(new URL('../hakoniwa'+u.pathname,import.meta.url))});}
   catch{return route.abort();}
  });
  const waitForFile=async id=>{
    for(let i=0;i<100&&!pending.has(id);i++)await new Promise(r=>setTimeout(r,20));
    assert.ok(pending.has(id));
  };
  await page.goto(origin+'/fixture#/space/books');
  await page.getByRole('button',{name:'开始读',exact:true}).waitFor();
  await page.evaluate(()=>{void shelf.openBook(1);});
  await waitForFile(1);
  await page.evaluate(()=>{void shelf.openBook(2);});
  await page.locator('.bk-top-title').getByText('合成电子书 2',{exact:true}).waitFor({state:width < 375 ? 'attached' : 'visible'});
  await page.waitForFunction(expected=>Array.from(document.querySelectorAll('foliate-view')).some(v=>v.book?.metadata?.title===expected),'Synthetic Book 2');
  await page.locator('.bk-loading').waitFor({state:'detached'});
  assert.ok((await Promise.all(page.frames().map(f=>f.getByText(textOf(2),{exact:true}).count().catch(()=>0)))).includes(1),
    'the synthetic EPUB text has really rendered');
  assert.equal(await page.locator('.bk-reader').count(),1,'only the latest reader can occupy the viewport');
  pending.get(1)();
  await page.waitForTimeout(180);
  assert.equal(await page.locator('.bk-reader').count(),1);
  assert.equal(new URL(page.url()).hash,'#/space/books?id=2');
  await page.getByRole('button',{name:'回到书架'}).press('Enter');
  await page.locator('.bk-reader').waitFor({state:'detached'});
  await page.evaluate(()=>{void shelf.openBook(3);});
  await waitForFile(3);
  assert.ok(await page.evaluate(()=>shelf.hasBackLayer()),'the loading reader is a dismissible layer');
  await page.getByRole('button',{name:'回到书架'}).press('Enter');
  pending.get(3)();
  await page.waitForTimeout(180);
  assert.equal(await page.locator('.bk-reader').count(),0);
  assert.equal(new URL(page.url()).hash,'#/space/books');
  assert.ok(writes.every(w=>w.id===2),'books cancelled during loading never write a reading position');
  holdProgress=true;
  await page.evaluate(()=>{void shelf.openBook(2);});
  await page.locator('.bk-top-title').getByText('合成电子书 2',{exact:true}).waitFor({state:width < 375 ? 'attached' : 'visible'});
  await page.locator('.bk-loading').waitFor({state:'detached'});
  await page.waitForFunction(()=>document.querySelector('foliate-view')?.lastLocation?.cfi);
  // First render and native navigation are real above. Control only the two checkpoint events.
  await page.locator('foliate-view').evaluate(view=>view.addEventListener('relocate',event=>{
    if(!event.detail?.fixtureCheckpoint)event.stopImmediatePropagation();
  },true));
  const relocate=chapter=>page.evaluate(chapter=>{
    const view=document.querySelector('foliate-view');
    view.dispatchEvent(new CustomEvent('relocate',{detail:{
      fixtureCheckpoint:true,cfi:view.lastLocation.cfi,fraction:chapter==='合成进度甲'?.2:.7,tocItem:{label:chapter},
    }}));
  },chapter);
  const waitProgress=async n=>{
    for(let i=0;i<90&&progress.length<n;i++)await new Promise(r=>setTimeout(r,20));
    assert.equal(progress.length,n);
  };
  await relocate('合成进度甲');
  await page.clock.fastForward(6500);
  await waitProgress(1);
  await relocate('合成进度乙');
  await page.clock.fastForward(4500);
  await page.evaluate(()=>new Promise(r=>setTimeout(r,60)));
  assert.equal(progress.length,1,'an earlier write must finish before the newer checkpoint is sent');
  assert.equal(progress[0].body.chapter_title,'合成进度甲');
  progress[0].release();
  await waitProgress(2);
  assert.equal(progress[1].body.chapter_title,'合成进度乙');
  assert.ok(progress[0].body.session_seconds>=5);
  assert.ok(progress[1].body.session_seconds<=5,'the second write cannot include the seconds already reserved by the first');
  progress[1].release();
  await page.getByRole('button',{name:'排版与主题'}).press('Enter');
  await page.getByRole('button',{name:'暖黑',exact:true}).press('Enter');
  await page.getByRole('button',{name:'回到书架'}).press('Enter');
  await waitProgress(3);
  assert.equal(progress[2].body.prefs.theme,'night');
  await page.evaluate(()=>{void shelf.openBook(2);});
  await page.locator('.bk-top-title').getByText('合成电子书 2',{exact:true}).waitFor({state:width < 375 ? 'attached' : 'visible'});
  await page.locator('.bk-loading').waitFor({state:'detached'});
  await page.locator('.bk-reader').waitFor().catch(async e=>{
    throw new Error('reader disappeared on reopen: '+await page.locator('#toast-host').innerText(),{cause:e});
  });
  assert.equal(await page.locator('.bk-reader').getAttribute('data-theme'),'night','reopening while a checkpoint is pending uses its latest preferences');
  progress[2].release();
  const toolbar = page.locator('.bk-top');
  await page.evaluate(()=>document.activeElement?.blur());
  await page.clock.fastForward(3200);
  assert.equal(await page.locator('.bk-reader').getAttribute('data-chrome'),'on','chrome no longer hides itself on a timer (2026-12-07: it made people tap into thin air)');
  await page.evaluate(()=>shelf.key(new KeyboardEvent('keydown',{key:'ArrowRight'})));
  assert.equal(await page.locator('.bk-reader').getAttribute('data-chrome'),'off','turning a page tucks the chrome away');
  assert.equal(await toolbar.evaluate(el=>getComputedStyle(el).opacity),'0');
  await page.getByRole('button',{name:'回到书架'}).focus();
  assert.equal(await toolbar.evaluate(el=>getComputedStyle(el).opacity),'1','a toolbar must be visible when its keyboard focus lands');
  await page.keyboard.press('Tab');
  assert.ok(await page.getByRole('button',{name:'多角色听书',exact:true}).evaluate(el=>el===document.activeElement));
  await page.keyboard.press('Tab');
  assert.ok(await page.getByRole('button',{name:'目录',exact:true}).evaluate(el=>el===document.activeElement));
  if(width<640){
    assert.ok((await page.getByRole('slider',{name:'阅读进度'}).boundingBox()).height>=44,
      'touch users can grab the entire progress track height');
    for(const button of await toolbar.getByRole('button').all()){
      const box=await button.boundingBox();
      if(!(box.x>=0 && box.x+box.width<=width && box.height>=44 && box.width>=44))console.log("BOX",width,await button.getAttribute("aria-label"),JSON.stringify(box));
      assert.ok(box.x>=0 && box.x+box.width<=width && box.height>=44 && box.width>=44,
        'narrow touch toolbar keeps every action in view with a usable hit area');
    }
  }
  await page.evaluate(()=>document.activeElement?.blur());
  assert.equal(await toolbar.evaluate(el=>getComputedStyle(el).opacity),'0','leaving focus restores the quiet view');
  await page.getByRole('slider',{name:'阅读进度'}).focus();
  assert.equal(await page.locator('.bk-bottom').evaluate(el=>getComputedStyle(el).opacity),'1');
  await page.getByRole('button',{name:'回到书架'}).press('Enter');
  if(progress[3])progress[3].release();
  assert.deepEqual(errors,[]);
  await page.close();
  console.log('BOOKS_READER_OPEN_SCOPE',width,textOf(2));
 }
}finally{await browser.close();}
