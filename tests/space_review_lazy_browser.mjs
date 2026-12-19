import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const assets = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30741';
const html = `<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<div id="toast-host" popover="manual"></div><div id="host"></div>
<script type="module">
import spaceView from '/static/space/space-shell.js';
await spaceView(document.getElementById('host'));
document.documentElement.dataset.spaceReady = '1';
</script>`;
const types = { '.js':'text/javascript', '.css':'text/css', '.svg':'image/svg+xml',
  '.woff2':'font/woff2', '.webp':'image/webp', '.png':'image/png' };
const browser = await launchChromium();
try {
  async function install(page, beforeReview) {
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin !== base) return route.abort();
      if (url.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
      if (url.pathname.startsWith('/api/')) return route.fulfill({json:{}});
      if (!url.pathname.startsWith('/static/')) return route.fulfill({status:404});
      if (url.pathname === '/static/space/review-view.js' && await beforeReview(url)) return route.abort();
      const file = path.resolve(assets, url.pathname.slice('/static/'.length));
      if (!file.startsWith(assets) || !fs.existsSync(file) || !fs.statSync(file).isFile()) return route.fulfill({status:404});
      return route.fulfill({contentType:types[path.extname(file)] || 'application/octet-stream',path:file});
    });
  }
  const ready = page => page.waitForSelector('html[data-space-ready="1"]', {state:'attached',timeout:8000});
  const selected = page => page.evaluate(() => document.querySelector('.hk-space-root')?.dataset.posture);
  const first = await browser.newPage({viewport:{width:1280,height:800},reducedMotion:'reduce'});
  let requests = 0, resume, booted = false;
  let reached;
  const delaying = new Promise(resolve => { reached = resolve; });
  await install(first, () => {
    requests++;
    if (!booted) return false;
    return new Promise(resolve => { resume = () => resolve(false); reached(); });
  });
  await first.goto(base + '/?fixture=1#/space', {waitUntil:'domcontentloaded'});
  await ready(first);
  booted = true;
  assert.equal(requests, 0, 'first load on desk skips review JavaScript');
  await first.locator('[data-posture-tab="review"]').click();
  await first.getByText('正在打开复盘…',{exact:true}).waitFor();
  await delaying;
  await first.locator('[data-posture-tab="desk"]').click();
  const loaded = first.waitForResponse(response => response.url().includes('/space/review-view.js'));
  resume();
  await (await loaded).finished();
  await first.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  assert.equal(await selected(first), 'desk', 'a finished import must not reopen the old selection');
  assert.equal(await first.locator('.sp-rev-header').count(), 0);
  await first.locator('[data-posture-tab="review"]').click();
  await first.locator('.sp-rev-header').waitFor();
  assert.equal(requests, 1, 're-entry uses the fetched module');
  await first.close();

  const second = await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true,reducedMotion:'reduce'});
  const attempts = [];
  await install(second, url => {
    attempts.push(url.searchParams.get('retry') || '');
    return attempts.length === 1;
  });
  await second.goto(base + '/?fixture=1#/space/review?date=2026-11-14&tab=daily', {waitUntil:'domcontentloaded'});
  await ready(second);
  assert.equal(await selected(second), 'review', 'a direct link still selects review');
  const retry = second.getByRole('button',{name:'重试打开复盘'});
  await retry.waitFor();
  await second.evaluate(() => { location.hash = '#/space/review?date=2026-11-13&tab=rhythm'; });
  await second.waitForFunction(() => location.hash.includes('2026-11-13'));
  await retry.focus();
  await second.keyboard.press('Enter');
  await second.locator('.sp-rev-header').waitFor();
  assert.equal(await second.evaluate(() => document.activeElement.matches('.sp-rev-posture:not([data-review-loading])')), true);
  assert.equal(await second.getByRole('tab',{name:'身心节律'}).getAttribute('aria-selected'), 'true');
  assert.equal(await second.locator('.sp-rev-header input[type="date"]').inputValue(), '2026-11-13');
  assert.deepEqual(attempts, ['', '1'], 'only explicit retry starts a new module request');
  console.log('space_review_lazy_browser OK');
} finally {
  await browser.close();
}
