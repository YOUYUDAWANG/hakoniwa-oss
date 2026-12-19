import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { launchChromium } from './_playwright_helper.mjs';

const live = process.argv.includes('--live');
const origin = live ? 'https://hakoniwa.example.com' : 'http://127.0.0.1:30832';
const modulePath = process.env.GROWTH_CHUNK || '/static/space/growth-view.js';
const fixture = '/__growth_read_fixture';
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/space/space-growth.css"><button id="outside">外部焦点</button>
<script type="module">
import {createGrowthView} from '${modulePath}';
const view = createGrowthView();
document.body.append(view.root);
window.readGrowth = view.refresh;
view.reveal();
</script>`;
const snapshot = text => ({ sampled_at: '2026-12-07T10:00:00Z',
  marks: { recent: [{ label: '合成反馈', i_said: text }] } });
const browser = await launchChromium();
try {
  for (const width of [390, 1280]) {
    const page = await browser.newPage({ viewport: { width, height: 840 } });
    page.setDefaultTimeout(2600);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const first = '合成记录甲', second = '合成记录乙';
    let hits = 0;
    const requested = Promise.withResolvers(), release = Promise.withResolvers();
    let reply = [200, snapshot(first)];
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin || route.request().method() !== 'GET') return route.abort();
      if (url.pathname === fixture) return route.fulfill({ contentType: 'text/html', body: html });
      if (url.pathname === '/api/growth') {
        const [status, json] = reply;
        if (++hits === 3) { requested.resolve(); await release.promise; }
        return route.fulfill({ status, json });
      }
      if (!url.pathname.startsWith('/static/')) return route.fulfill({status:404});
      if (live) return route.continue();
      return route.fulfill({ contentType: url.pathname.endsWith('.css') ? 'text/css' : 'text/javascript',
        body: await readFile('hakoniwa' + url.pathname) });
    });
    await page.goto(origin + fixture);
    const one = page.getByText(first, { exact:true });
    await one.waitFor();
    const original = await one.elementHandle();
    reply = [503, {error:'synthetic unavailable'}];
    await page.evaluate(() => window.readGrowth());
    assert.ok(await one.isVisible(), 'a temporary refresh failure wipes the open feedback instead of retaining it');
    assert.ok(await original.evaluate(el => el.isConnected), 'retaining should not remount the readable history');
    const retry = page.getByRole('button', {name:'重试读取', exact:true});
    await retry.waitFor();
    reply = [200, snapshot(second)];
    await retry.press('Enter');
    await requested.promise;
    assert.equal(await retry.getAttribute('aria-disabled'), 'true');
    await page.keyboard.press('Space');
    assert.equal(hits, 3);
    assert.equal(await retry.evaluate(el => el === document.activeElement), true);
    if (width === 1280) await page.locator('#outside').focus();
    release.resolve();
    await page.getByText(second, {exact:true}).waitFor();
    assert.equal(await page.evaluate(() => document.activeElement.id || document.activeElement.tagName),
      width === 1280 ? 'outside' : 'H1');
    assert.equal(await retry.isVisible(), false);
    reply = [width === 1280 ? 403 : 401, {error:'synthetic denial'}];
    await page.evaluate(() => window.readGrowth());
    assert.equal(await page.getByText(second, {exact:true}).count(),0);
    assert.match(await page.getByRole('status').textContent(), /登录|无权/);
    reply = [503, {error:'synthetic unavailable'}];
    await page.reload();
    await retry.waitFor();
    assert.doesNotMatch(await page.getByRole('status').textContent(), /上次/);
    reply = [200, snapshot(first)];
    await retry.click();
    await one.waitFor();
    assert.deepEqual(errors, []);
    console.log('GROWTH_READ_RECOVERY',width,hits);
    await page.close();
  }
} finally { await browser.close(); }
