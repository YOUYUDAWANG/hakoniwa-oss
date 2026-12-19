// 阅读器手势与成熟阅读器能力的真浏览器验收（2026-12-07）。
// 用法：node tests/books_reader_gestures_browser.mjs [path/to/真书.epub]
//   不带参数时用一本合成的日文竖排右开书（vertical-rl + page-progression-direction=rtl）；带参数（如《金閣寺》）就用真书。
// 验：点左 / 右滑 / ← 都是下一页，点右 / 左滑 / → 都是上一页（右开书），横滑抬手不再误触发点击；
//     书内搜索命中跳转 +「回到刚才位置」回退；书签加删与页角书签带；强制横排后方向随之变成左开；行距 / 页边写进偏好；常驻底栏；无页面报错。
import assert from 'node:assert/strict';
import {synthetic} from './_books_vertical_fixture.mjs';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const origin='http://127.0.0.1:42463';
const realPath=process.argv[2]||process.env.BOOKS_REAL_EPUB||'';
const mime={html:'text/html',js:'text/javascript',css:'text/css',svg:'image/svg+xml'};
const epub=realPath?await readFile(realPath):synthetic();
const book={id:7,title:realPath?'金閣寺':'合成縦書き',readable:true,extension:'epub',file_name:'book.epub'};
const html=`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/space/space-books.css">
<style>[hidden]{display:none!important}body{margin:0}#host{position:relative;height:100vh;display:flex}</style>
<div id="toast-host" popover="manual"></div><div id="host" class="hk-space-root"></div>
<script type="module">
import {createBooksView} from '/static/space/books-view.js';
window.shelf=createBooksView();document.querySelector('#host').append(shelf.root);
</script>`;

const shotDir=process.env.SHOTS||'';
const shot=async(page,name)=>{if(shotDir)await page.screenshot({path:`${shotDir}/${name}.png`});};
const browser=await launchChromium();
let failures=0;
try{
 for(const width of [390,1280]){
  const touch=width<640;
  const motion=!touch;   // 桌面这一轮开着动效：横排走 foliate 原生滑动翻页，竖排走外壳的左右轻推
  const page=await browser.newPage({viewport:{width,height:820},reducedMotion:motion?'no-preference':'reduce',hasTouch:touch,isMobile:touch});
  page.setDefaultTimeout(15000);
  const errors=[],puts=[];
  let marks=[],seq=0,shelf=[book];
  const uploads=[],deleted=[];
  page.on('pageerror',e=>errors.push(e.stack || e.message));
  page.on('console',m=>{if(m.type()==='error')errors.push(m.text());});
  await page.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url());
   if(u.origin!==origin)return route.abort();
   if(u.pathname==='/fixture')return route.fulfill({contentType:'text/html',body:html});
   if(u.pathname==='/api/books/library')return route.fulfill({json:{books:shelf}});
   if(u.pathname==='/api/books/upload'&&req.method()==='POST'){
    uploads.push(req.postDataBuffer()?.length||0);
    const nb={id:8,title:'导入的书',readable:false,extension:'txt',file_name:'a.txt',file_exists:true,download_url:'/api/books/8/file'};
    shelf=[nb,...shelf];return route.fulfill({json:{ok:true,reused:false,book:nb}});
   }
   const delBook=u.pathname.match(/^\/api\/books\/(\d+)$/);
   if(delBook&&req.method()==='DELETE'){deleted.push(Number(delBook[1]));shelf=shelf.filter(b=>b.id!==Number(delBook[1]));return route.fulfill({json:{ok:true}});}
   if(u.pathname==='/api/books/7/reading'){
    if(req.method()==='PUT'){puts.push(req.postDataJSON());return route.fulfill({json:{ok:true}});}
    return route.fulfill({json:{book,state:{},highlights:[],bookmarks:marks}});
   }
   if(u.pathname==='/api/books/7/bookmarks'&&req.method()==='POST'){
    const b=req.postDataJSON(),m={id:++seq,book_id:7,created_at:'2026-12-07T10:00:00',...b};
    marks=[...marks,m];return route.fulfill({json:{ok:true,created:true,bookmark:m}});
   }
   const del=u.pathname.match(/^\/api\/books\/7\/bookmarks\/(\d+)$/);
   if(del&&req.method()==='DELETE'){marks=marks.filter(m=>m.id!==Number(del[1]));return route.fulfill({json:{ok:true}});}
   if(u.pathname==='/api/books/7/file')return route.fulfill({contentType:'application/epub+zip',body:epub});
   if(!u.pathname.startsWith('/static/')||req.method()!=='GET')return route.abort();
   const ext=u.pathname.split('.').at(-1);
   try{return await route.fulfill({contentType:mime[ext]||'application/octet-stream',body:await readFile(new URL('../hakoniwa'+u.pathname,import.meta.url))});}
   catch{return route.abort();}
  });
  await page.goto(origin+'/fixture#/space/books');

  // 1) 方向表：点击、滑动、方向键共用一个纯函数
  const table=await page.evaluate(async()=>{
   const {turnAction}=await import('/static/space/books-reader.js');
   const g=['tap-left','tap-right','swipe-left','swipe-right','key-left','key-right'];
   return Object.fromEntries(['rtl:book','ltr:book','rtl:ltr'].map(k=>{const [d,m]=k.split(':');return [k,g.map(x=>turnAction(x,d,m))];}));
  });
  assert.deepEqual(table['rtl:book'],['next','prev','prev','next','next','prev'],'右开书：点左/右滑/← 是下一页');
  assert.deepEqual(table['ltr:book'],['prev','next','next','prev','prev','next'],'左开书：点右/左滑/→ 是下一页');
  assert.deepEqual(table['rtl:ltr'],table['ltr:book'],'「总是左开」把右开书也当左开翻');

  // 0) 书架：导入本地文件（走 multipart 上传，导完上架）
  await page.getByRole('button',{name:'开始读',exact:true}).waitFor();
  await page.locator('.sp-bk-tools input[type=file]').setInputFiles({name:'a.txt',mimeType:'text/plain',buffer:Buffer.from('第一行\n第二行')});
  await page.locator('.sp-bk-item[data-book-id="8"]').waitFor();
  assert.equal(uploads.length,1);
  await shot(page,`${width}-0-shelf`);
  await page.getByRole('button',{name:'开始读',exact:true}).click();
  await page.locator('.bk-reader').waitFor();
  await page.locator('.bk-loading').waitFor({state:'detached',timeout:30000});
  const reader=page.locator('.bk-reader');
  assert.equal(await reader.getAttribute('data-dir'),'rtl');
  // 往后翻几页，避开开头那几页（封面图页没有前一页）
  for(let i=0;i<3;i++){const e=await page.evaluate(()=>document.querySelector('foliate-view').next().then(()=>'',e=>e.stack));if(e)console.log('NEXTERR',e);}
  await page.waitForTimeout(400);
  const loc=()=>page.evaluate(()=>document.querySelector('foliate-view').lastLocation?.cfi||'');
  const cmp=(a,b)=>page.evaluate(async([a,b])=>(await import('/static/vendor/foliate-js/epubcfi.js')).compare(a,b),[a,b]);
  const settle=async before=>{for(let i=0;i<60;i++){const c=await loc();if(c&&c!==before)return c;await page.waitForTimeout(50);}return await loc();};
  const box=await page.locator('foliate-view').boundingBox();
  const y=box.y+box.height*0.5;
  const tap=async x=>{if(touch)await page.touchscreen.tap(x,y);else await page.mouse.click(x,y);};
  const cdp=touch?await page.context().newCDPSession(page):null;
  const swipe=async dx=>{
   const x0=width/2-dx/2;
   await cdp.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x:x0,y}]});
   for(let i=1;i<=8;i++)await cdp.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x:x0+dx*i/8,y:y+i}]});
   await cdp.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
  };
  const step=async(label,act,want)=>{
   const before=await loc();
   await act();
   const after=await settle(before);
   await page.waitForTimeout(motion?600:200);   // foliate 翻完一页有翻页锁（开动效时等滑动走完）
   const c=await cmp(after,before);
   const ok=want==='next'?c>0:c<0;
   if(!ok){failures++;console.log('FAIL',width,label,want,before,after);}
   assert.ok(ok,`${label} 应该是${want==='next'?'下一页':'上一页'}`);
  };
  if(process.env.DBG){
    await page.evaluate(()=>{for(const f of document.querySelector('foliate-view').renderer.getContents()){f.doc.addEventListener('click',e=>console.log('CLICK',e.clientX,e.clientY),true);f.doc.addEventListener('touchstart',e=>console.log('TS'),true);}});
    page.on('console',m=>console.log('PAGE',m.text()));
    console.log('chrome before',await reader.getAttribute('data-chrome'), 'box',JSON.stringify(box));
    await tap(width*0.12); await page.waitForTimeout(500);
    console.log('chrome after',await reader.getAttribute('data-chrome'));
    await page.screenshot({path:'/private/tmp/claude-501/-Users-demo_userliu-claude-code-hakoniwa/18cd8d68-29f3-494c-89f7-d75b51f64d16/scratchpad/dbg.png'});
  }
  await step('点左边',()=>tap(width*0.12),'next');
  await step('点右边',()=>tap(width*0.88),'prev');
  await step('← 键',()=>page.keyboard.press('ArrowLeft'),'next');
  await step('→ 键',()=>page.keyboard.press('ArrowRight'),'prev');
  if(!touch){
   await page.mouse.move(width / 2, y);
   await step('触控板右滑',()=>page.mouse.wheel(-110,0),'next');
   await step('滚轮向上',()=>page.mouse.wheel(0,-100),'prev');
   const before=await loc();
   await page.mouse.wheel(0,6);
   await page.waitForTimeout(250);
   assert.equal(await loc(),before,'轻微滚动不误翻页');
  }
  if(touch){
   await step('向右滑',()=>swipe(160),'next');
   await page.waitForTimeout(450);
   assert.equal(await reader.getAttribute('data-chrome'),'off','横滑翻页后抬手不该被当成点中间把工具条叫出来');
   await step('向左滑',()=>swipe(-160),'prev');
   const before=await loc();
   await swipe(20);   // 太短：不翻
   await page.waitForTimeout(300);
   assert.equal(await loc(),before,'短于 36px 的横滑不翻页');
  }
  await shot(page,`${width}-1-reading`);
  // 常驻底栏
  assert.match(await page.locator('.bk-foot-pos').innerText(),/\d+%/);
  // 工具条：点中间叫出，不会自己消失
  await tap(width*0.5);
  await page.waitForTimeout(3500);
  assert.equal(await reader.getAttribute('data-chrome'),'on','工具条不再 3 秒自己消失');

  // 2) 书签：加 → 页角书签带 + 按钮实心；抽屉里能删
  const mark=page.locator('.bk-btn.is-mark');
  await mark.click();
  await page.waitForFunction(()=>document.querySelector('.bk-reader').dataset.marked==='1');
  await shot(page,`${width}-2-bookmarked`);
  assert.equal(await mark.getAttribute('aria-pressed'),'true');
  assert.equal(marks.length,1);
  await page.getByRole('button',{name:'目录',exact:true}).click();
  await page.getByRole('tab',{name:/书签/}).click();
  await page.getByRole('button',{name:'删除这枚书签'}).click();
  await page.waitForFunction(()=>document.querySelector('.bk-reader').dataset.marked==='0');
  assert.equal(marks.length,0);
  await page.locator('.bk-scrim').click({position:{x:10,y:10}});

  // 3) 书内搜索「金閣」→ 跳过去 →「回到刚才位置」回来
  if(await reader.getAttribute('data-chrome')!=='on'){
    await tap(width*0.5);
    await page.waitForFunction(()=>document.querySelector('.bk-reader')?.dataset.chrome==='on');
  }
  const home=await loc();
  await page.getByRole('button',{name:'书内搜索'}).click();
  await page.getByRole('searchbox',{name:'在这本书里搜'}).fill('金閣');
  await page.keyboard.press('Enter');
  await page.waitForFunction(()=>/\d+ 处/.test(document.querySelector('.bk-search-status')?.textContent||''),null,{timeout:60000});
  await shot(page,`${width}-3-search`);
  const hits=page.locator('.bk-search-hit');
  const n=await hits.count();
  assert.ok(n>0,'搜得到「金閣」');
  await hits.nth(Math.min(n-1,Math.floor(n/2))).click();
  const jumped=await settle(home);
  assert.notEqual(jumped,home,'点命中会跳过去');
  const pill=page.locator('.bk-backpill');
  await pill.waitFor({state:'visible'});
  assert.equal(await pill.getAttribute('data-side'),'right','右开书的「回到刚才位置」在右边');
  await shot(page,`${width}-4-backpill`);
  await pill.click();
  const back=await settle(jumped);
  assert.equal(await cmp(back,home),0,'回到跳转前那一页');
  assert.equal(await pill.isVisible(),false);

  // 4) 外观：行距、页边、强制横排（方向随之变左开：点右是下一页）
  await page.getByRole('button',{name:'排版与主题'}).click();
  await page.getByRole('button',{name:'松',exact:true}).click();
  await page.getByRole('button',{name:'宽',exact:true}).click();
  assert.match(await page.locator('.bk-panel-hint').innerText(),/点左边、向右滑是下一页/);
  // 章节 iframe 换页时交错改变页边距与窗口尺寸，重排必须等新章节有正文。
  if(realPath&&!touch){
   const beforeResize=await loc();
   for(let i=0;i<18;i++){
    const target=i%2===0?2:6;
    await page.evaluate(index=>{void document.querySelector('foliate-view').goTo(index);},target);
    await page.getByRole('button',{name:i%2===0?'窄':'宽',exact:true}).click();
    await page.setViewportSize({width:i%2===0?1040:width,height:i%2===0?810:820});
    await page.waitForFunction(index=>document.querySelector('foliate-view').renderer
     .getContents().some(section=>section.index===index&&section.doc?.body),target);
   }
   await page.evaluate(cfi=>document.querySelector('foliate-view').goTo(cfi),beforeResize);
   assert.deepEqual(errors,[],'章节载入时切换尺寸不能触发未就绪的排版');
  }
  await page.getByRole('button',{name:'横排',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('.bk-reader').dataset.vertical==='0'&&document.querySelector('.bk-reader').dataset.dir==='ltr',null,{timeout:20000});
  await page.waitForTimeout(500);
  await shot(page,`${width}-5-panel-horizontal`);
  assert.match(await page.locator('.bk-panel-hint').innerText(),/点右边、向左滑是下一页/);
  await page.locator('.bk-scrim, .bk-panel').first().evaluate(()=>document.querySelector('.bk-panel').hidden=true);
  for(let i=0;i<2;i++){await page.evaluate(()=>document.querySelector('foliate-view').next());}
  await page.waitForTimeout(300);
  await step('横排后点右边',()=>tap(width*0.88),'next');
  await step('横排后点左边',()=>tap(width*0.12),'prev');
  await page.getByRole('button',{name:'回到书架'}).click().catch(async()=>{await tap(width*0.5);await page.getByRole('button',{name:'回到书架'}).click();});
  await page.waitForTimeout(300);
  const last=puts.at(-1)?.prefs||{};
  assert.equal(last.lineHeight,2);
  assert.equal(last.margin,'wide');
  assert.equal(last.writingMode,'horizontal');
  // 5) 书架：从书库删除（二次确认）
  await page.locator('.sp-bk-item[data-book-id="8"]').waitFor();
  if(touch){await page.getByRole('button',{name:'《导入的书》的更多操作'}).click();await page.locator('dialog.ui-sheet').getByRole('button',{name:'从书库删除'}).click();}
  else{await page.locator('.sp-bk-item[data-book-id="8"]').hover();await page.getByRole('button',{name:'从书库删除《导入的书》'}).click();}
  await page.locator('dialog.ui-alert').getByRole('button',{name:'删除',exact:true}).click();
  await page.locator('.sp-bk-item[data-book-id="8"]').waitFor({state:'detached'});
  assert.deepEqual(deleted,[8]);
  assert.deepEqual(errors,[],'页面没有报错');
  await page.close();
  console.log('BOOKS_READER_GESTURES',width,realPath?'real':'synthetic','search hits',n);
 }
}finally{await browser.close();}
if(failures)process.exit(1);
