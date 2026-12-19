import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { readFile } from 'node:fs/promises';
import { launchChromium } from './_playwright_helper.mjs';
import { synthetic } from './_books_vertical_fixture.mjs';

const origin = 'http://127.0.0.1:42472';
const epub = synthetic();
const book = {id:7,title:'縦書き',readable:true,extension:'epub',file_name:'book.epub'};
const html = `<!doctype html><link rel="stylesheet" href="/static/app.css"><link rel="stylesheet" href="/static/space/space-books.css">
<div id="toast-host" popover="manual"></div><div id="host" class="hk-space-root"></div>
<script type="module">
import { createBooksView } from '/static/space/books-view.js';
document.querySelector('#host').append(createBooksView().root);
</script>`;
const browser = process.env.WEBKIT_NATIVE
  ? await createRequire(import.meta.url)('playwright').webkit.launch() : await launchChromium();
try {
  for (const width of [390,1280]) {
    const page = await browser.newPage({viewport:{width,height:850},reducedMotion:'reduce'});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', async route => {
      const u = new URL(route.request().url());
      if (u.origin !== origin) return route.abort();
      const p = u.pathname;
      if (p === '/fixture') return route.fulfill({contentType:'text/html',body:html});
      if (p.endsWith('/file')) return route.fulfill({contentType:'application/epub+zip',body:epub});
      if (p.startsWith('/api/')) return route.fulfill({json:{book,books:[book],state:{},cognition_enabled:true}});
      if (!p.startsWith('/static/')) return route.abort();
      try {
        return await route.fulfill({contentType:p.endsWith('.css')?'text/css':'text/javascript',
                                    body:await readFile('hakoniwa'+p)});
      } catch { return route.fulfill({status:404}); }
    });
    await page.goto(origin+'/fixture#/space/books');
    await page.getByText('开始读',{exact:true}).click();
    await page.waitForFunction(() => document.querySelector('foliate-view')?.lastLocation?.cfi);
    await page.locator('foliate-view').evaluate(view => {
      window.bookSearches = [];
      const search = view.search.bind(view);
      view.search = options => { bookSearches.push(options.query); return search(options); };
    });
    await page.getByRole('button',{name:'书内搜索'}).click();
    const input = page.getByRole('searchbox',{name:'在这本书里搜'});
    await input.focus();
    const seen = () => page.evaluate(() => bookSearches.slice());
    const during = await input.evaluate(e => {
      e.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}));
      const key = new KeyboardEvent('keydown',{key:'Enter',bubbles:true,cancelable:true,isComposing:true});
      e.dispatchEvent(key);
      e.form.requestSubmit();
      return key.defaultPrevented;
    });
    assert.equal(during,false,'leave the actual composition key to the input method');
    await input.evaluate(e => {
      e.value='金閣';
      e.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true,data:'金閣'}));
      for (const key of ['Enter','Escape']) e.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true,cancelable:true}));
      e.form.requestSubmit();
    });
    assert.deepEqual(await seen(),[]);
    assert.equal(await input.isVisible(),true);
    await page.waitForTimeout(75);
    await input.press('Enter');
    await page.locator('.bk-search-hit').first().waitFor();
    assert.deepEqual(await seen(),['金閣']);
    await input.evaluate(e => e.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',repeat:true,bubbles:true,cancelable:true})));
    assert.deepEqual(await seen(),['金閣']);
    await input.press('Escape');
    assert.equal(await input.isVisible(),false);
    assert.deepEqual(errors,[]);
    console.log(`book search IME passed at ${width}px`);
    await page.close();
  }
} finally { await browser.close(); }
