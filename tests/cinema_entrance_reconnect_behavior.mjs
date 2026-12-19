import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';

const base = 'http://127.0.0.1:30748';
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/space/space-cinema.css"><style>.sp-cin-posture{height:100vh}</style>
<script type="module">
import {createCinemaView} from '/static/space/cinema-view.js';
const view = createCinemaView();
document.body.append(view.root);
view.reveal();
window.view=view;
</script>`;
const browser = await launchChromium();
try {
  for (const width of [390,1280]) {
    const page = await browser.newPage({viewport:{width,height:840}});
    page.setDefaultTimeout(3500);
    const errors=[], unexpected=[];
    page.on('pageerror',e=>errors.push(e.message));
    let hits=0, unblock, started;
    const pending = new Promise(resolve=>{unblock=resolve;});
    const retryStarted = new Promise(resolve=>{started=resolve;});
    await page.route('**/*', async route=>{
      const u=new URL(route.request().url());
      if(u.origin===base&&u.pathname.startsWith('/api/music/sessions/'))return route.fulfill({status:204});
      if(u.origin!==base||route.request().method()!=='GET'){unexpected.push(u.pathname);return route.abort();}
      if(u.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
      if(u.pathname==='/api/cinema') {
        ++hits;
        if (hits===1) return route.fulfill({status:503,json:{error:'fixture_offline'}});
        if (hits===2) return route.fulfill({json:{connected:false}});
        if (hits===3) {started();await pending;}
        return route.fulfill({json:{connected:true,continue:[{id:'fixture',type:'Movie',name:'合成继续观看'}],shelves:[]}});
      }
      if(u.pathname==='/api/cinema/search')return route.fulfill({json:{items:[{id:'found',type:'Movie',name:'合成查找结果'}]}});
      if(/^\/static\/.+\.(?:js|css)$/.test(u.pathname))return route.fulfill({
        contentType:u.pathname.endsWith('.js')?'text/javascript':'text/css',body:await readFile('hakoniwa'+u.pathname),
      });
      return route.fulfill({status:404});
    });
    await page.goto(base);
    await page.getByText('暂时读不到影视库。',{exact:true}).waitFor();
    const retry = page.getByRole('button',{name:'重试影视库'});
    await retry.focus();
    await page.keyboard.press('Enter');
    await page.getByText('还没接上影视库',{exact:true}).waitFor();
    assert.ok(await retry.evaluate(el=>document.activeElement===el),' disconnected keeps focus on reconnect');
    await page.keyboard.press('Space');
    await retryStarted;
    await page.keyboard.press('Space');
    assert.equal(hits,3,'one retry in flight');
    if (width===390) {
      await page.evaluate(()=>window.view.openTarget({q:'合成查找'}));
      await page.getByRole('button',{name:'合成查找结果',exact:true}).waitFor();
      const settled = page.waitForResponse(r=>new URL(r.url()).pathname==='/api/cinema');
      unblock();
      await settled;
      await page.waitForFunction(()=>document.querySelector('.sp-cin-poster[aria-label="合成查找结果"]'));
      assert.equal(await page.getByRole('tab',{name:'继续观看',exact:true}).count(),0,'late reconnect does not reopen the home page');
    } else {
      unblock();
      const tab=page.getByRole('tab',{name:'继续观看',exact:true});
      await tab.waitFor();
      assert.ok(await tab.evaluate(el=>document.activeElement===el),'successful retry takes focus to the active home section');
      await page.getByRole('button',{name:'合成继续观看',exact:true}).waitFor();
    }
    assert.deepEqual(unexpected,[]);
    assert.deepEqual(errors,[]);
    console.log(width,'reconnect in place; manual only; no focus loss or late page replacement');
    await page.close();
  }
} finally {await browser.close();}
