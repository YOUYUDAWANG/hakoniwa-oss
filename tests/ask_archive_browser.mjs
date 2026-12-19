// Invoked by ask_archive_browser.py. Only mount the native Chat view; every API and asset comes from local uvicorn.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';

const {chromium, webkit} = createRequire(import.meta.url)('playwright');
const {base, tokens, tid} = JSON.parse(readFileSync(0, 'utf8'));
assert.equal(new URL(base).hostname, '127.0.0.1');
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<body style="margin:0;background:#161716;color:white"><main style="height:100vh;display:flex"></main>
<script type="module">
import {createAskView} from '/static/space/ask-view.js';
const a = window.nativeAsk = createAskView();
document.querySelector('main').append(a.root);
a.reveal();
</script>`;
const browser = process.env.WEBKIT_NATIVE ? await webkit.launch() : await chromium.launch({executablePath: process.env.CHROME_PATH});
try {
  for (const [i, width] of [1440, 390].entries()) {
    const ctx = await browser.newContext({viewport: {width, height: 900}, serviceWorkers: 'block'});
    await ctx.addCookies([{name: 'hk_session', value: tokens[i], url: base}]);
    await ctx.route('**/*', route => {
      const u = new URL(route.request().url());
      if (u.origin !== base) return route.abort();
      if (u.pathname === '/') return route.fulfill({contentType: 'text/html', body: html});
      return route.continue();
    });
    const page = await ctx.newPage(), errors = [];
    page.setDefaultTimeout(10000);
    page.on('pageerror', e => errors.push(e.message));
    const button = name => page.getByRole('button', {name, exact: true});
    const row = title => page.locator(`.ask-row-main[title="${title}"]`);
    const intent = page.getByText('雨桥展签原始委托', {exact: true}).first();
    const link = page.locator('a[href="/api/chat/files/archive-test?protected=09"]').first();
    await page.goto(base);
    await page.locator('.ask-input').first().waitFor();
    if (!i) {
      await row('白昼草稿').click();
      await intent.waitFor();
      await row('白昼草稿').hover();
      await button('改名：白昼草稿').click();
      const edit = page.getByLabel('这段对话的名字');
      await edit.fill('废弃的名字');
      await edit.press('Escape');
      await row('白昼草稿').hover();
      await button('改名：白昼草稿').click();
      await edit.fill('夜景展签');
      await edit.blur();
      await row('夜景展签').hover();
      await button('归档：夜景展签').click();
      await row('夜景展签').waitFor({state: 'detached'});
    } else {
      await button('对话列表').click();
    }
    await row('别的话题').click();
    await page.getByText('另一件无关的事', {exact: true}).first().waitFor();
    assert.equal(await link.count(), 0);
    if (i) {
      await button('对话列表').click();
      await button('已归档').click();
      await row('其他存档').first().waitFor();
      assert.equal(await row('其他存档').count(), 100);
      assert.equal(await row('夜景展签').count(), 0);
      await button('更早的归档').click();
      await button('找回：夜景展签').click();
      await button('归档：夜景展签').waitFor({state: 'attached'});
      await row('夜景展签').click();
      await intent.waitFor();
      await page.waitForFunction(id => window.nativeAsk.currentThread() === id, tid);
      await link.waitFor();
      const [file] = await Promise.all([page.waitForEvent('download'), link.click()]);
      assert.equal(readFileSync(await file.path(), 'utf8'), 'synthetic archive result');
      console.log('restored original, downloaded', file.suggestedFilename());
    }
    assert.deepEqual(errors, []);
    await ctx.close();
  }
} finally {
  await browser.close();
}
