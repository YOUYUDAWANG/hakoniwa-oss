// 新空间顶栏顺序（2026-11-13 需求说明：「顶部菜单我感觉音乐可以放到2」）。
// 用夹具页把 space-shell 真的画出来：看第 1、第 2 个入口，点图标，再按数字键。
// 用法：node tests/space_nav_order_behavior.mjs
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOT = '/tmp/hakoniwa-nav-order.png';

function loadChromium() {
  const tries = ['playwright-core', 'playwright'];
  const cache = path.join(process.env.HOME || '', '.bun/install/cache');
  if (fs.existsSync(cache)) {
    for (const d of fs.readdirSync(cache).filter((x) => /^playwright(-core)?@/.test(x)).sort().reverse()) {
      tries.push(path.join(cache, d));
    }
  }
  for (const t of tries) {
    try { return require(t).chromium; } catch { /* 下一个 */ }
  }
  throw new Error('找不到 playwright-core，顶栏点击和快捷键没法在浏览器里验');
}

const HTML = `<!doctype html>
<meta charset="utf-8">
<title>顶栏顺序</title>
<style>html,body{margin:0;background:#1c1916}</style>
<div id="host"></div>
<script type="module">
  import spaceView from '/static/space/space-shell.js';
  const host = document.getElementById('host');
  try {
    window.spaceView = spaceView;
    await spaceView(host);
    document.documentElement.dataset.spaceReady = '1';
  } catch (err) {
    document.documentElement.dataset.spaceError = String(err && (err.stack || err));
  }
</script>`;

function safeFile(root, rel) {
  const file = path.resolve(root, rel);
  if (file !== root && !file.startsWith(root + path.sep)) return null;
  return file;
}

const TYPES = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
  '.png': 'image/png',
  '.woff2': 'font/woff2',
};

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/nav-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  let file = null;
  if (url.pathname.startsWith('/static/')) file = safeFile(STATIC, url.pathname.slice('/static/'.length));
  if (!file) { res.writeHead(404); res.end(); return; }
  fs.readFile(file, (err, data) => {
    if (err) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
    res.end(data);
  });
});

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
const chrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const browser = await loadChromium().launch({
  executablePath: fs.existsSync(chrome) ? chrome : undefined,
  headless: true,
});
const errors = [];
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 400)));
  if (process.env.SPACE_CSS_ORIGINAL) await page.route('**/space-shell.js',route=>route.fulfill({contentType:'text/javascript',body:fs.readFileSync(process.env.SPACE_CSS_ORIGINAL,'utf8')}));
  await page.route('**/*.css', async route => { await new Promise(r=>setTimeout(r,1800)); await route.continue(); });
  await page.goto(`http://127.0.0.1:${port}/nav-harness.html?fixture=1#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(500);
  const early = await page.evaluate(()=>({roots:document.querySelectorAll('.hk-space-root').length, loaded:!!document.querySelector('link[data-hk-space-css]')?.sheet}));
  const cdp=await page.context().newCDPSession(page);
  fs.writeFileSync(process.env.SPACE_CSS_SHOT || '/tmp/space-css-delay.png',Buffer.from((await cdp.send('Page.captureScreenshot')).data,'base64'));
  console.log('delayed CSS state',early);
  assert.equal(early.loaded,false);
  assert.equal(early.roots,0,'must not render the space before its styles load');
  await page.waitForFunction(()=>document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError);
  assert.equal(await page.evaluate(()=>document.documentElement.dataset.spaceError || ''),'');
  assert.equal(await page.locator('.hk-space-root').count(),1);
  await page.screenshot({path:'/tmp/space-css-ready.png'});
  console.log('styles loaded');
  const cancelledPage = await browser.newPage();
  await cancelledPage.route('**/*.css', async route => { await new Promise(r=>setTimeout(r,1200)); await route.continue(); });
  await cancelledPage.goto(`http://127.0.0.1:${port}/nav-harness.html?fixture=1#/space`, {waitUntil:'domcontentloaded'});
  await cancelledPage.waitForFunction(()=>typeof document.getElementById('host')._dispose === 'function');
  await cancelledPage.evaluate(()=>{const h=document.getElementById('host'); h._dispose(); h.textContent='next route';});
  await cancelledPage.waitForTimeout(1500);
  assert.equal(await cancelledPage.locator('#host').textContent(),'next route');
  assert.equal(await cancelledPage.locator('.hk-space-root').count(),0);
  assert.equal(await cancelledPage.locator('body').evaluate(x=>x.classList.contains('is-space-mode')),false);
  const failedPage = await browser.newPage();
  await failedPage.route('**/*.css',route=>route.abort());
  await failedPage.goto(`http://127.0.0.1:${port}/nav-harness.html?fixture=1#/space`,{waitUntil:'domcontentloaded'});
  await failedPage.waitForFunction(()=>document.documentElement.dataset.spaceError);
  assert.match(await failedPage.evaluate(()=>document.documentElement.dataset.spaceError),/空间样式未能加载/);
  assert.equal(await failedPage.locator('.hk-space-root').count(),0);
  // A failed link is removed, so a fresh attempt can recover.
  await failedPage.unroute('**/*.css');
  await failedPage.evaluate(()=>window.spaceView(document.getElementById('host')));
  assert.equal(await failedPage.locator('.hk-space-root').count(),1);
  const timeoutPage = await browser.newPage();
  let releaseCss;
  const stalled = new Promise(resolve=>{releaseCss=resolve;});
  await timeoutPage.route('**/*.css',async route=>{await stalled; await route.abort();});
  await timeoutPage.goto(`http://127.0.0.1:${port}/nav-harness.html?fixture=1#/space`,{waitUntil:'domcontentloaded'});
  await timeoutPage.waitForFunction(()=>document.documentElement.dataset.spaceError,null,{timeout:11000});
  assert.match(await timeoutPage.evaluate(()=>document.documentElement.dataset.spaceError),/空间样式未能加载/);
  assert.equal(await timeoutPage.locator('.hk-space-root').count(),0);
  releaseCss();
  const apiPage = await browser.newPage();
  await apiPage.route('**/api/**',async route=>{ await new Promise(r=>setTimeout(r,1200)); await route.fulfill({json:{}}); });
  await apiPage.goto(`http://127.0.0.1:${port}/nav-harness.html#/space`,{waitUntil:'domcontentloaded'});
  await apiPage.locator('.hk-space-root').waitFor();
  await apiPage.evaluate(()=>{const h=document.getElementById('host'); h._dispose(); h.textContent='next after data wait';});
  await apiPage.waitForFunction(()=>document.documentElement.dataset.spaceReady);
  assert.equal(await apiPage.locator('#host').textContent(),'next after data wait');
  assert.equal(await apiPage.locator('body').evaluate(x=>x.classList.contains('is-space-mode')),false);
  console.log('cancel styles and data wait, failure, retry, eight-second timeout passed');
} finally { await browser.close(); await new Promise(r=>server.close(r)); }
