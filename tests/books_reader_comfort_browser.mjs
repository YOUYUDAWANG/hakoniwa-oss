// Same vertical EPUB on both engines. All traffic stays inside Playwright's route.
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {readFile} from 'node:fs/promises';
import {launchChromium} from './_playwright_helper.mjs';
import {synthetic} from './_books_vertical_fixture.mjs';

const origin = 'http://127.0.0.1:42471';
const epub = synthetic();
const book = {id: 7, title: '縦書き', readable: true, extension: 'epub', file_name: 'book.epub'};
const html = `<!doctype html><link rel="stylesheet" href="/static/app.css"><link rel="stylesheet" href="/static/space/space-books.css">
<div id="toast-host" popover="manual"></div><div id="host" class="hk-space-root"></div>
<script type="module">
import {createBooksView} from '/static/space/books-view.js';
const shelf = createBooksView();
document.querySelector('#host').append(shelf.root);
</script>`;
const browser = process.env.WEBKIT_NATIVE
  ? await createRequire(import.meta.url)('playwright').webkit.launch() : await launchChromium();
try {
  for (const ios of [false, true]) {
    const page = await browser.newPage({viewport:{width:ios ? 402 : 1280, height:820}, hasTouch:ios, isMobile:ios});
    page.setDefaultTimeout(6000);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.addInitScript(() => {
      window.events = [];
      window.webkit = {messageHandlers:{readerBridge:{postMessage:m => window.events.push(m.type)}}};
    });
    let release, lookups = 0;
    const fileRequested = new Promise(resolve => { release = resolve; });
    await page.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url());
      if (url.origin !== origin) return route.abort();
      // Foliate's on-device EPUB iframe is represented by a same-origin blob in WebKit.
      if (url.protocol === 'blob:') return route.continue();
      let path = url.pathname;
      if (path === '/fixture') return route.fulfill({contentType:'text/html', body:ios
        ? await readFile('clients/ios/iOS/Views/Books/reader-bridge.html') : html});
      if (path.endsWith('/reading')) {
        if (req.method() === 'PUT') return route.fulfill({status:503, json:{}});
        await fileRequested; // sequential loading would never reach the first page
      }
      if (path.endsWith('/file') || path.endsWith('.epub')) {
        release();
        return route.fulfill({contentType:'application/epub+zip', body:epub});
      }
      if (path.endsWith('/lookup')) lookups++;
      if (path.startsWith('/api/')) return route.fulfill({json:{book, books:[book], state:{}, cognition_enabled:true}});
      if (path.startsWith('/foliate-js/')) path = '/static/vendor' + path;
      if (path === '/books-core.js') path = '/static/space' + path;
      if (!path.startsWith('/static/')) return route.abort();
      return route.fulfill({contentType:path.endsWith('.css') ? 'text/css' : 'text/javascript', body:await readFile('hakoniwa'+path)});
    });
    const ready = () => page.waitForFunction(() => document.querySelector('foliate-view')?.lastLocation?.cfi);
    const position = () => page.evaluate(() => document.querySelector('foliate-view').lastLocation.cfi);
    await page.goto(origin+'/fixture#/space/books');
    if (ios) await page.evaluate(async () => { await reader.open({url:location.origin+'/t.epub', language:'ja'}); });
    else await page.getByText('开始读',{exact:true}).click();
    await ready();
    if (!ios) await page.locator('.bk-loading').waitFor({state:'detached',timeout:12000});
    await page.waitForFunction(() => {
      const doc = document.querySelector('foliate-view')?.renderer?.getContents?.()[0]?.doc;
      return doc?.querySelector('p') && doc.defaultView.frameElement.getBoundingClientRect().width > 0;
    }, null, {timeout:12000});
    if (!ios) assert.equal(await page.locator('.bk-drawer').isVisible(), false);
    const initial = await position();
    const xy = await page.evaluate(() => {
      const doc = document.querySelector('foliate-view').renderer.getContents()[0].doc;
      const f = doc.defaultView.frameElement.getBoundingClientRect();
      for (const p of doc.querySelectorAll('p')) {
        const range = doc.createRange();
        range.selectNodeContents(p);
        for (const b of range.getClientRects()) {
          const x = b.x + f.x + b.width/2, y = b.y + f.y + 65;
          if (x > 30 && x < innerWidth-30 && (x < innerWidth*.265 || x > innerWidth*.735) && y > 70 && y < innerHeight-70) return [x,y];
        }
      }
    });
    assert.ok(xy);
    if (ios) {
      await page.touchscreen.tap(...xy);
    } else await page.mouse.click(...xy);
    await page.waitForTimeout(550);
    assert.equal(await position(), initial, '查词时不能翻页');
    if (ios) {
      assert.deepEqual(await page.evaluate(() => events.filter(e=>['tap','edgeTap','wordTap'].includes(e))), ['wordTap']);
      const progression = await page.evaluate(async () => {
        const sentence = reader.getChapterSentences().find(s=>s.visible);
        await reader.highlightTtsSentence(sentence.id, false);
        const layer = document.querySelector('foliate-view').renderer.getContents()[0].overlayer.element;
        const at = fraction => {
          reader.advanceSpeech(sentence.id, fraction);
          return Number(layer.querySelector('[data-spoken]')?.dataset.spoken);
        };
        const first = at(0.1), last = at(0.92);
        reader.clearTtsHighlight();
        return first > 0 && last > first && !layer.querySelector('[data-spoken]');
      });
      assert.ok(progression, '竖排跟读应前进，停止后清除');
    } else {
      assert.equal(lookups, 1);
      await page.reload();
      await page.getByText('开始读',{exact:true}).click();
      await ready();
      await page.mouse.move(600,400);
      await page.mouse.wheel(0,120);
      await page.waitForFunction(start => document.querySelector('foliate-view').lastLocation.cfi !== start, initial);
      const moved = await position();
      await page.getByRole('button',{name:'回到书架'}).press('Enter');
      await page.getByText('进度已保留在本机，暂未同步').first().waitFor({state:'attached'});
      await page.reload();
      await page.getByText('开始读',{exact:true}).click();
      await ready();
      assert.equal(await position(), moved, '保存失败后刷新仍能续读');
    }
    assert.deepEqual(errors, []);
    await page.close();
    console.log(ios ? 'iOS reader bridge OK' : 'Desktop reader OK');
  }
} finally { await browser.close(); }
