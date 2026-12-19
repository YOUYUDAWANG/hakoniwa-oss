import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { launchChromium } from './_playwright_helper.mjs';

const live = process.argv.includes('--live');
const origin = live ? 'https://hakoniwa.example.com' : 'http://127.0.0.1:30834';
const modulePath = process.env.ATELIER_CHUNK || '/static/space/atelier-view.js';
const fixture = '/__atelier_new_fixture';
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<div id="toast-host" popover="manual"></div><script type="module">
import {createAtelierView} from '${modulePath}';
const view = createAtelierView();
document.body.append(view.root);
view.reveal();
</script>`;
const work = (id, title) => ({work:{id,title},today:0,
  versions:[{id:id*10,change:title,images:[],refs:[],segments:{subject:title}}]});
const browser = await launchChromium();
try {
  for (const width of [390, 1280]) {
    const page = await browser.newPage({viewport:{width,height:850}});
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.setDefaultTimeout(2800);
    let writes = 0;
    const requested = Promise.withResolvers(), release = Promise.withResolvers();
    await page.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url());
      if (url.origin !== origin) return route.abort();
      if (url.pathname === fixture) return route.fulfill({contentType:'text/html',body:html});
      if (url.pathname === '/api/atelier/works') {
        if (req.method() === 'GET') return route.fulfill({json:{works:[{id:2,title:'先前作品'}]}});
        assert.equal(req.method(), 'POST');
        const sequence = ++writes;
        assert.deepEqual(req.postDataJSON().segments,{});
        if (sequence === 1) { requested.resolve(); await release.promise; }
        return route.fulfill({json:work(10+sequence,'新画桌 '+sequence)});
      }
      if (url.pathname === '/api/atelier/works/2') return route.fulfill({json:work(2,'先前作品')});
      if (url.pathname.startsWith('/api/') || req.method() !== 'GET') return route.abort();
      if (!url.pathname.startsWith('/static/')) return route.fulfill({status:404});
      if (live) return route.continue();
      const type = url.pathname.endsWith('.css') ? 'text/css' : 'text/javascript';
      try { return await route.fulfill({contentType:type,body:await readFile('hakoniwa'+url.pathname)}); }
      catch { return route.fulfill({status:404}); }
    });
    await page.goto(origin+fixture+'#/space/atelier');
    const start = page.getByRole('button',{name:'新画一张'});
    const input = page.getByRole('textbox',{name:'主体',exact:true});
    await start.click();
    await requested.promise;
    await start.press('Enter');
    await page.locator('.atl-tile').filter({hasText:'先前作品'}).click();
    await input.fill('后来写下的草稿');
    const response = page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/atelier/works');
    release.resolve();
    await response;
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.equal(await input.inputValue(),'后来写下的草稿','a delayed new canvas must not overwrite the work selected afterward');
    await page.getByRole('button',{name:'打开新作品'}).waitFor();
    assert.equal(writes,1);
    assert.match(page.url(),/work=2/);
    await page.getByRole('button',{name:'返回作品列表',exact:true}).click();
    await start.click();
    await page.waitForURL(/work=12/);
    assert.equal(await input.inputValue(),'新画桌 2');
    assert.equal(await input.evaluate(el=>el===document.activeElement),true);
    assert.equal(writes,2);
    assert.deepEqual(errors,[]);
    console.log('ATELIER_NEW_WORK_INTENT',width);
    await page.close();
  }
} finally { await browser.close(); }
