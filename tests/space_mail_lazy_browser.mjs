import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const assets = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const base = 'http://127.0.0.1:30742';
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
  let sendRequests = 0;
  async function install(page, beforeMail) {
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin !== base) return route.abort();
      if (url.pathname === '/') return route.fulfill({contentType:'text/html',body:html});
      if (url.pathname.startsWith('/api/')) {
        if (/\/send$/.test(url.pathname)) sendRequests++;
        return route.fulfill({json:{}});
      }
      if (!url.pathname.startsWith('/static/')) return route.fulfill({status:404});
      if (url.pathname === '/static/space/mail-view.js' && await beforeMail(url)) return route.abort();
      const file = path.resolve(assets, url.pathname.slice('/static/'.length));
      if (!file.startsWith(assets) || !fs.existsSync(file) || !fs.statSync(file).isFile()) return route.fulfill({status:404});
      return route.fulfill({contentType:types[path.extname(file)] || 'application/octet-stream',path:file});
    });
  }
  const ready = page => page.waitForSelector('html[data-space-ready="1"]', {state:'attached',timeout:8000});
  const selected = page => page.evaluate(() => document.querySelector('.hk-space-root')?.dataset.posture);
  const page = await browser.newPage({viewport:{width:1280,height:800},reducedMotion:'reduce'});
  let requests = 0, resume, booted = false;
  let reached;
  const delaying = new Promise(resolve => { reached = resolve; });
  await install(page, () => {
    requests++;
    if (!booted) return false;
    return new Promise(resolve => { resume = () => resolve(false); reached(); });
  });
  const openCompose = async (p = page) => {
    await p.locator('.sp-topbar .sp-top-right [aria-label="搜索"]').click();
    await p.locator('dialog.sp-search-dialog[open] .sp-search-quick-btn', {hasText:'写信'}).click();
  };
  await page.goto(base + '/?fixture=1#/space', {waitUntil:'domcontentloaded'});
  await ready(page);
  booted = true;
  if (process.env.BASELINE === '1') {
    assert.equal(requests, 1, 'the old cold desk opened the mail module');
    await openCompose();
    await page.waitForSelector('.sp-mail-compose');
  } else {
    assert.equal(requests, 0, 'cold desk must not request the mail module');
    await openCompose();
    await delaying;
    await page.locator('[data-posture-tab="desk"]').click();
    const loaded = page.waitForResponse(response => response.url().includes('/space/mail-view.js'));
    resume();
    await (await loaded).finished();
    assert.equal(await selected(page), 'desk');
    assert.equal(await page.locator('.sp-mail-compose').count(), 0, 'an abandoned pending action never opens a composer');
    await page.locator('[data-posture-tab="mail"]').click();
    await page.locator('.sp-mail-list-pane').waitFor();
    assert.equal(await page.locator('.sp-mail-compose').count(), 0, 'entering normally does not replay the abandoned composer');
    await openCompose();
    await page.waitForSelector('.sp-mail-compose');
    assert.equal(await selected(page), 'mail');
    assert.equal(await page.locator('.sp-mail-compose').count(), 1);
    assert.equal(requests, 1, 'reuse the downloaded module after changing pages');
  }
  const body = page.locator('textarea.sp-mail-compose-body');
  assert.equal(await body.inputValue(), '', 'compose only opens a blank draft');
  if (process.env.BASELINE !== '1') {
    const cold = await browser.newPage({viewport:{width:1280,height:800},reducedMotion:'reduce'});
    await install(cold, () => new Promise(resolve => setTimeout(() => resolve(false), 250)));
    await cold.goto(base + '/?fixture=1#/space', {waitUntil:'domcontentloaded'});
    await ready(cold);
    await openCompose(cold);
    await cold.locator('.sp-mail-compose').waitFor();
    assert.equal(await cold.locator('textarea.sp-mail-compose-body').inputValue(), '', 'a first cold compose waits for the module then opens one blank draft');
    await cold.close();

    const phone = await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true,reducedMotion:'reduce'});
    const attempts = [];
    await install(phone, url => {
      attempts.push(url.searchParams.get('retry') || '');
      return attempts.length === 1;
    });
    await phone.goto(base + '/?fixture=1#/space/mail?message_id=long-msg-8', {waitUntil:'domcontentloaded'});
    await ready(phone);
    assert.equal(await selected(phone), 'mail');
    const retry = phone.getByRole('button',{name:'重试打开邮箱'});
    await retry.waitFor();
    await retry.click();
    await phone.locator('.sp-mail-letter').getByText(/音频降噪实验数据与中期汇报定稿/).first().waitFor();
    assert.deepEqual(attempts, ['', '1'], 'explicit retry preserves the requested message');
    assert.equal(await phone.locator('.sp-mail-compose').count(), 0);
  }
  assert.equal(sendRequests, 0, 'no mail send is ever triggered');
  console.log('space_mail_lazy_browser harness OK', { baseline:process.env.BASELINE === '1', requests });
} finally {
  await browser.close();
}
