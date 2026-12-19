import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {launchChromium} from './_playwright_helper.mjs';
const root=path.resolve(fileURLToPath(new URL('../hakoniwa/static/', import.meta.url)));
const base='http://127.0.0.1:30748';
let offline=false;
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
    if(url.pathname==='/api/atelier/works') return route.fulfill(offline ? {status:503,json:{error:'offline'}} : {json:{works}});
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
  // 同一筛选的后台请求失败时，已显示的作品仍可用，且能明确重试。
  const where=await tile.boundingBox();
  offline=true;
  await refresh();
  assert.equal(await tile.count(),1,'刷新失败不能把已读作品列表换成空白');
  assert.ok(await page.evaluate(()=>window.originalTile===document.activeElement && window.originalTile.isConnected));
  assert.deepEqual(await tile.boundingBox(),where,'后台断网提示不挤动原来的卡片');
  await page.getByText('列表暂未更新，仍显示上次结果',{exact:true}).waitFor();
  offline=false;
  await page.getByRole('button',{name:'重试',exact:true}).click();
  await page.getByText('列表暂未更新，仍显示上次结果',{exact:true}).waitFor({state:'hidden'});
  assert.equal(await tile.count(),1);
  assert.ok(await tile.evaluate(el=>el===document.activeElement),'手动重试后回到原作品');
  offline=true;
  await page.getByRole('tab',{name:'已收藏',exact:true}).click();
  await page.getByText(/作品读不到/).waitFor();
  assert.equal(await tile.count(),0,'新筛选加载失败不把旧筛选的作品冒充新结果');
  assert.ok(await page.getByText('列表暂未更新，仍显示上次结果',{exact:true}).isHidden());
  assert.deepEqual(errors,[]);
  console.log('atelier_background_retry_scope OK');
} finally { await browser.close(); }
