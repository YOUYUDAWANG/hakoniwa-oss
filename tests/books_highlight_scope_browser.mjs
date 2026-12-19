import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const live=process.argv.includes('--live');
const base=live?'https://hakoniwa.example.com':'http://127.0.0.1:42469';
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
 z.writestr('b.opf','<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>合成阅读划线</dc:title><dc:identifier id="id">urn:synthetic</dc:identifier><dc:language>en</dc:language></metadata><manifest><item id="a" href="a.xhtml" media-type="application/xhtml+xml"/><item id="b" href="b.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="a"/><itemref idref="b"/></spine></package>')
 for f in 'ab':
  z.writestr(f+'.xhtml','<html xmlns="http://www.w3.org/1999/xhtml"><head><title>'+f+'</title></head><body>'+''.join('<p>Synthetic paragraph '+str(i)+(' A small marker in an anonymous fixture.'*4)+'</p>' for i in range(1,160))+'</body></html>')
sys.stdout.buffer.write(b.getvalue())`]);
const book={id:7,title:'合成阅读划线',readable:true,extension:'epub',file_name:'book.epub'};
const browser=await launchChromium();
const mark=(id,n)=>({id,cfi:'epubcfi(/6/2[a]!/4/'+n+',/1:0,/1:12)',quote:'合成划线 '+id,note:'旧想法 '+id,color:'amber'});
const a=mark(11,2), b=mark(12,4);
try {
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:820},reducedMotion:'reduce'});
  page.setDefaultTimeout(5000);
  const errors=[],received=[],rows=new Map([[11,{...a}],[12,{...b}]]);
  let pending, failOnce=false;
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url());
   if(u.origin!==base)return route.abort();
   if(u.pathname==='/__books_fixture')return route.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/api/books/library')return route.fulfill({json:{books:[book]}});
   if(u.pathname==='/api/books/7/file')return route.fulfill({contentType:'application/epub+zip',body:epub});
   if(u.pathname==='/api/books/7/reading')return route.fulfill({json:{book,state:{},highlights:[...rows.values()],bookmarks:[],ok:true}});
   if(req.method()==='PATCH' && ['/api/books/7/highlights/11','/api/books/7/highlights/12'].includes(u.pathname)){
    const id=Number(u.pathname.split('/').at(-1)), patch=req.postDataJSON();
    received.push([id,patch]);
    if(pending){const p=pending;pending=null;p.seen.resolve();await p.release.promise;}
    if(failOnce){failOnce=false;return route.fulfill({status:503,json:{error:'fixture_unavailable',detail:'模拟保存失败'}});}
    Object.assign(rows.get(id),patch);
    return route.fulfill({json:{ok:true,highlight:rows.get(id)}});
   }
   if(!u.pathname.startsWith('/static/')||req.method()!=='GET')return route.abort();
   if(live)return route.continue();
   const ext=u.pathname.split('.').at(-1);
   try{return await route.fulfill({contentType:({css:'text/css',js:'text/javascript'})[ext]||'application/octet-stream',body:await readFile('hakoniwa'+u.pathname)});}
   catch{return route.abort();}
  });
  await page.goto(base+'/__books_fixture#/space/books');
  await page.getByRole('button',{name:'开始读',exact:true}).click();
  await page.locator('.bk-loading').waitFor({state:'detached'});
  await page.waitForFunction(()=>document.querySelector('foliate-view')?.lastLocation?.cfi);
  const open=async h=>{
   await page.evaluate(cfi=>document.querySelector('foliate-view').dispatchEvent(new CustomEvent('show-annotation',{detail:{value:cfi}})),h.cfi);
   await page.getByText(h.quote,{exact:true}).waitFor();
  };
  const area=page.getByRole('textbox',{name:'想法'}), save=page.getByRole('button',{name:'保存',exact:true});
  const hold=()=>{pending={seen:Promise.withResolvers(),release:Promise.withResolvers()};return pending;};
  await open(a);
  await area.fill('尚未保存的草稿');
  const paint=hold();
  await page.getByRole('button',{name:/换成/}).nth(1).click();
  await paint.seen.promise;
  await area.fill('改色等待时写的新稿');
  paint.release.resolve();
  await page.waitForFunction(()=>[...document.querySelectorAll('.bk-dot')][1]?.getAttribute('aria-pressed')==='true');
  assert.equal(await area.inputValue(),'改色等待时写的新稿','recoloring must not destroy the current draft');
  assert.equal(await area.evaluate(el=>el===document.activeElement),true);
  const firstSave=hold();
  await save.click();
  await firstSave.seen.promise;
  await area.fill('保存等待时继续写');
  await save.evaluate(el=>el.click());
  firstSave.release.resolve();
  await page.getByText('刚才的版本已保存，新改动还没保存。',{exact:true}).waitFor();
  assert.equal(await area.inputValue(),'保存等待时继续写');
  assert.equal(received.length,2,'double activation emits one save under the current annotation');
  const later=hold();
  await save.click();
  await later.seen.promise;
  await open(b);
  await area.fill('另一条划线的草稿');
  later.release.resolve();
  await page.waitForTimeout(150);
  assert.equal(await area.inputValue(),'另一条划线的草稿','late save cannot close a different annotation editor');
  assert.deepEqual(received.at(-1),[11,{note:'保存等待时继续写'}]);
  failOnce=true;
  await save.click();
  await page.getByText('模拟保存失败',{exact:true}).waitFor();
  assert.equal(await area.inputValue(),'另一条划线的草稿');
  await save.click();
  await page.getByText('想法记下了',{exact:true}).waitFor();
  await area.waitFor({state:'hidden'});
  assert.deepEqual(received.at(-1),[12,{note:'另一条划线的草稿'}]);
  assert.deepEqual(errors,[]);
  console.log('BOOKS_HIGHLIGHT_SCOPE',width);
  await page.close();
 }
}finally{await browser.close();}
