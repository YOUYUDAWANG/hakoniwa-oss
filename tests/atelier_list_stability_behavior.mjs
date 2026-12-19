import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';
const root=path.resolve(fileURLToPath(new URL('../hakoniwa/static/', import.meta.url)));
const base='http://127.0.0.1:30748';
let works=[{id:1,title:'合成画作一',cover_url:'/image-1.svg'},{id:2,title:'合成画作二'}];
const browser = await launchChromium();
try {
  const page = await browser.newPage({reducedMotion:'reduce'});
  page.setDefaultTimeout(5000);
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    if (url.pathname === '/') return route.fulfill({contentType:'text/html',body:`<!doctype html><script type="module">
      import {createAtelierView} from '/static/space/atelier-view.js';
      const v=createAtelierView();
      document.body.append(v.root);
      v.reveal();
    </script>`});
    if(url.pathname==='/api/atelier/works') return route.fulfill({json:{works}});
    if(url.pathname==='/api/atelier/works/3') return route.fulfill({json:{work:{id:3,title:'新画作'},today:0,
      versions:[{id:3,change:'最新一版',created_at:new Date().toISOString(),images:[{id:1,url:'/image-1.svg',thumb_url:'/image-1.svg',width:180,height:100}],refs:[],segments:{subject:'合成测试'}}]}});
    if(url.pathname==='/image-1.svg') return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="180" height="100"><rect width="180" height="100" fill="navy"/></svg>'});
    if(url.pathname.startsWith('/api/')) return route.fulfill({json:{}});
    if(url.pathname.startsWith('/static/')) {
      const file=path.resolve(root,url.pathname.slice('/static/'.length));
      if(file.startsWith(root + path.sep)&&fs.existsSync(file)) return route.fulfill({contentType:file.endsWith('.css')?'text/css':'text/javascript',body:fs.readFileSync(file)});
    }
    return route.fulfill({status:404});
  });
  await page.goto(base);
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  const tile=page.getByRole('button',{name:'合成画作二',exact:true});
  await tile.waitFor();
  assert.equal(await page.getByRole('listitem').count(),2);
  await tile.focus();
  await page.evaluate(()=>{window.originalTile=document.activeElement; window.originalImage=document.querySelector('.atl-tile img');});
  const refresh=async ()=>{
    const response=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/atelier/works');
    await page.evaluate(()=>window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed',{detail:{collection:'atelier',work_id:999}})));
    await (await response).finished();
    await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  };
  await refresh();
  assert.ok(await page.evaluate(()=>window.originalTile===document.activeElement && window.originalTile.isConnected));
  works=[{...works[1],title:'合成重命名'}, {...works[0],starred_count:1}, {id:3,title:'新画作'}];
  await refresh();
  assert.ok(await page.evaluate(()=>window.originalTile===document.activeElement && window.originalImage===document.querySelector('.atl-tile img')));
  assert.deepEqual(await page.locator('.atl-tile').evaluateAll(nodes=>nodes.map(n=>n.getAttribute('aria-label'))),['合成重命名','合成画作一','新画作']);
  const shots=process.env.ATELIER_HCI_SHOTS;
  if (shots) await page.screenshot({path:path.join(shots,'list-1280.png')});
  await page.setViewportSize({width:390,height:820});
  assert.ok(await page.locator('.atl-grid').evaluate(el=>el.scrollWidth<=el.clientWidth+1),'手机作品列表不能横向溢出');
  works=works.slice(1);
  await refresh();
  assert.ok(await page.getByRole('searchbox',{name:'找作品'}).evaluate(el=>el===document.activeElement),'真正被移除的作品把焦点归到可用入口');
  // 统一新版浮层的进入焦点、Tab 环和关闭后的归位。
  await page.getByRole('button',{name:'新画作',exact:true}).click();
  const overviewButton = page.getByRole('button',{name:'分支总览',exact:true});
  await overviewButton.click();
  const overview = page.getByRole('dialog',{name:'分支总览'});
  await overview.waitFor();
  const focusIn = sel => page.evaluate(sel => Boolean(document.activeElement.closest(sel)), sel);
  assert.ok(await focusIn('.atl-overview'));
  await page.keyboard.press('Tab');
  assert.ok(await focusIn('.atl-overview'),'Tab 不应从分支总览跳到底层画桌');
  await page.keyboard.press('Escape');
  assert.ok(await overview.isHidden());
  assert.ok(await overviewButton.evaluate(el=>el===document.activeElement),'关闭分支总览回到触发按钮');
  const preview = page.getByRole('button',{name:'全屏看',exact:true});
  await preview.click();
  const lightbox = page.getByRole('dialog',{name:'全屏看'});
  await lightbox.waitFor();
  if (shots) await page.screenshot({path:path.join(shots,'lightbox-390.png')});
  assert.ok(await focusIn('.atl-lightbox'),'全屏查看必须可用键盘操作');
  await page.keyboard.press('Tab');
  assert.ok(await focusIn('.atl-lightbox'));
  await page.keyboard.press('Shift+Tab');
  assert.ok(await focusIn('.atl-lightbox'));
  const close = page.getByRole('button',{name:'退出全屏查看'});
  assert.ok((await close.boundingBox()).height>=43.5);
  await close.click();
  assert.ok(await lightbox.isHidden());
  await preview.click();
  await lightbox.waitFor();
  await page.keyboard.press('Escape');
  assert.ok(await lightbox.isHidden());
  assert.ok(await preview.evaluate(el=>el===document.activeElement),'全屏退出后回到原图');
  assert.deepEqual(errors,[]);
  console.log('atelier_list_stability_behavior OK');
} finally { await browser.close(); }
