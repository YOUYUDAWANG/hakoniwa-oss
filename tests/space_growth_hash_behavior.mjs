// 箱庭已经打开时，把地址改成 #/space/growth 就要进入成长页。
// 用法：node tests/space_growth_hash_behavior.mjs
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');

const HTML = `<!doctype html>
<meta charset="utf-8">
<title>成长页地址</title>
<style>html,body{margin:0;background:#1c1916}</style>
<div id="toast-host" popover="manual"></div>
<div id="host"></div>
<script type="module">
  import spaceView from '/static/space/space-shell.js';
  try {
    await spaceView(document.getElementById('host'));
    document.documentElement.dataset.spaceReady = '1';
  } catch (err) {
    document.documentElement.dataset.spaceError = String(err && (err.stack || err));
  }
</script>`;

const CINEMA = {
  connected: true,
  continue: [{
    id: 'ep5', type: 'Episode', name: '第5话', series: '示例乐队',
    season: 1, episode: 5,
    progress: { position: 120, duration: 1440, percent: 8 },
  }],
  shelves: [],
};

const GROWTH = {
  sampled_at: '2026-11-24T10:00:00+00:00',
  outcomes: [
    { key: 'reach', name: '接住', window: '近 7 天', n: 14, d: 50, ratio: 0.28, goals: [0.5, 0.75], note: '' },
  ],
  marks: { recent: [], answer_hours: 48 },
  held: { days: 7, count: 0 },
  rules: [],
};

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
  if (url.pathname === '/growth-hash-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (url.pathname === '/api/cinema') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(CINEMA));
    return;
  }
  if (url.pathname === '/api/growth') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(GROWTH));
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end('{}');
    return;
  }
  let file = null;
  if (url.pathname.startsWith('/static/')) file = safeFile(STATIC, url.pathname.slice('/static/'.length));
  if (!file || !fs.existsSync(file) || !fs.statSync(file).isFile()) { res.writeHead(404); res.end(); return; }
  res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
  res.end(fs.readFileSync(file));
});

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
const browser = await launchChromium();
const errors = [];

function scene(page) {
  return page.evaluate(() => {
    const stage = document.querySelector('.sp-stage-main');
    const more = document.querySelector('.sp-more-nav-btn');
    return {
      hash: location.hash,
      posture: document.querySelector('.hk-space-root')?.dataset.posture || '',
      top: more?.querySelector('.sp-more-label')?.textContent || '',
      aria: more?.getAttribute('aria-label') || '',
      stage: stage?.innerText || '',
      growth: Boolean(stage?.querySelector('.sp-growth')),
      cinema: Boolean(stage?.querySelector('.sp-cin-posture')),
    };
  });
}

async function boot(page, hash) {
  await page.goto(`http://127.0.0.1:${port}/growth-hash-harness.html?fixture=1${hash}`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
}

async function atCinema(page) {
  await page.waitForFunction(() => (document.querySelector('.sp-stage-main')?.innerText || '').includes('S1·E5'), null, { timeout: 10000 });
  const now = await scene(page);
  assert.equal(now.posture, 'cinema', JSON.stringify(now));
  assert.equal(now.hash, '#/space/cinema');
  assert.equal(now.top, '放映厅');
  assert.equal(now.aria, '启动台，现在在放映厅');
  assert.equal(now.cinema, true);
  assert.equal(now.growth, false);
  assert.match(now.stage, /接着看/);
}

async function atGrowth(page) {
  await page.waitForFunction(() => document.querySelector('.sp-stage-main .sp-growth-title')?.textContent === '助手的成长', null, { timeout: 10000 });
  const now = await scene(page);
  assert.equal(now.posture, 'growth', JSON.stringify(now));
  assert.equal(now.hash, '#/space/growth');
  assert.equal(now.top, '成长', '顶栏应写成成长');
  assert.equal(now.aria, '启动台，现在在成长');
  assert.equal(now.growth, true);
  assert.equal(now.cinema, false);
  assert.match(now.stage, /助手的成长/);
  assert.equal(now.stage.includes('S1·E5'), false, now.stage.slice(0, 200));
  assert.equal(now.stage.includes('接着看'), false, now.stage.slice(0, 200));
  assert.match(now.stage, /14 \/ 50/);
}

try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 400)));

  for (const [width, height] of [[1280, 800], [390, 844]]) {
    await page.setViewportSize({ width, height });
    await boot(page, '#/space/cinema');
    await atCinema(page);
    await page.evaluate(() => { location.hash = '#/space/growth'; });
    await atGrowth(page);
    await page.evaluate(() => { location.hash = '#/space/cinema'; });
    await atCinema(page);
    if (width === 1280) {
      await page.goBack();
      await atGrowth(page);
      await page.goForward();
      await atCinema(page);
      await page.goBack();
      await atGrowth(page);
    } else {
      await page.evaluate(() => { location.hash = '#/space/growth'; });
      await atGrowth(page);
    }
  }
  assert.deepEqual(errors, []);
  console.log('space growth hash ok');
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
