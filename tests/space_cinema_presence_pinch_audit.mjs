#!/usr/bin/env node
/**
 * 夹具（ref）：①放映厅操纵文案「她在放映厅…」；②看图 pinch/Ctrl+滚轮改列数。
 * 不占线上 Hermes、不碰通行密钥。用法：node tests/space_cinema_presence_pinch_audit.mjs
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOTS = path.join(ROOT, 'docs/screenshots/ux-polish-1116/space-control');

function loadChromium() {
  const tries = ['playwright-core', 'playwright', path.join(process.env.HOME || '', '.agent-autoloop/hands/node_modules/playwright-core')];
  const cache = path.join(process.env.HOME || '', '.bun/install/cache');
  if (fs.existsSync(cache)) {
    for (const d of fs.readdirSync(cache).filter((x) => /^playwright(-core)?@/.test(x)).sort().reverse()) {
      tries.push(path.join(cache, d));
    }
  }
  for (const t of tries) {
    try { return require(t).chromium; } catch { /* next */ }
  }
  throw new Error('找不到 playwright-core');
}

const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAIAAAAlC+aJAAAAT0lEQVR42u3PQQkAAAgEsItz/fMYxgi+hcEKLNO+FgEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQGBywLzk8EPlgGqjQAAAABJRU5ErkJggg==', 'base64');
const TYPES = { '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png', '.woff2': 'font/woff2' };
function safeFile(root, rel) {
  const p = path.normalize(path.join(root, rel));
  return p.startsWith(root) && fs.existsSync(p) ? p : null;
}

const API = {
  '/api/auth/passkeys': { you: 'passkey:test', passkeys: [] },
  '/api/butler': { config: { enabled: false, ready: false }, prefs: {}, loop: false, runs: [], usage: null, chat_turns: [], chat_titles: [] },
  '/api/keys': { keys: [], audit: [] },
  '/api/mail': { accounts: [], configured: false },
  '/api/music': { now: null, queue: [], recent: [], liked: [], albums: [], playlists: [], artists: [], brought: [], status: { ok: true } },
  '/api/music/autocontinue': { on: false },
  '/api/music/brought': { songs: [], items: [] },
  '/api/space/wallpaper': { present: false, url: '', revision: '' },
  '/api/space/desk': { cards: [], cartridge: 'sunlit' },
  '/api/cinema': { connected: false, detail: '夹具不测真 Emby' },
  '/api/gallery/media': {
    items: [
      { id: 'w1', kind: 'wall', name: '图一', src: '/static/fixture/red.png', cats: ['default'] },
      { id: 'w2', kind: 'wall', name: '图二', src: '/static/fixture/red.png', cats: ['default'] },
      { id: 'w3', kind: 'wall', name: '图三', src: '/static/fixture/red.png', cats: ['default'] },
    ],
  },
  '/api/gallery/trash': { items: [] },
  '/api/gallery/sources': { pixiv: { connected: false }, pinterest: { connected: false } },
  '/api/gallery/prefs': { prefs: { columns: 4 } },
  '/api/nijika/drawings': { items: [] },
  '/api/connect/gphotos': { connected: false },
};

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>放映厅文案与 pinch</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<style>html,body{margin:0;height:100%;background:#1c1916}</style>
<div id="toast-host" popover="manual"></div>
<div id="host" style="height:100%"></div>
<script type="module">
  import spaceView from '/static/space/space-shell.js';
  try {
    await spaceView(document.getElementById('host'));
    document.documentElement.dataset.spaceReady = '1';
  } catch (err) {
    document.documentElement.dataset.spaceError = String(err && (err.stack || err));
  }
</script>`;

const prefsPosts = [];
const server = http.createServer(async (req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/hk-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html;charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (url.pathname === '/static/fixture/red.png') {
    res.writeHead(200, { 'content-type': 'image/png' });
    res.end(PNG);
    return;
  }
  if (url.pathname === '/api/space/stream') {
    res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' });
    res.write(':\n\n');
    return;
  }
  if (req.method === 'POST' && url.pathname === '/api/gallery/prefs') {
    const chunks = [];
    for await (const c of req) chunks.push(c);
    try { prefsPosts.push(JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}')); } catch { /* */ }
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(API['/api/gallery/prefs']));
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(API[url.pathname] ?? {}));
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

await new Promise((r) => server.listen(0, '127.0.0.1', r));
const port = server.address().port;
fs.mkdirSync(SHOTS, { recursive: true });
const chrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const browser = await loadChromium().launch({
  executablePath: fs.existsSync(chrome) ? chrome : undefined,
  headless: true,
});

const fails = [];
try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
  await page.goto(`http://127.0.0.1:${port}/hk-harness.html#/space/gallery`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(
    () => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError,
    null,
    { timeout: 25000 },
  );
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');

  // —— ① 放映厅操纵文案（不启真 mpv：直接走壳层 hk-space-nijika-control）——
  await page.evaluate(() => {
    window.dispatchEvent(new CustomEvent('hk-space-nijika-control', {
      detail: { surface: 'cinema', action: 'pause', state: { title: '夹具片' } },
    }));
  });
  await page.waitForFunction(() => {
    const t = document.querySelector('.sp-omni-presence')?.textContent || '';
    return t.includes('她在') && t.includes('放映厅') && t.includes('暂停');
  }, null, { timeout: 5000 }).catch(() => null);
  const cinemaPresence = await page.evaluate(() => document.querySelector('.sp-omni-presence')?.textContent || '');
  if (!(cinemaPresence.includes('她在') && cinemaPresence.includes('放映厅') && cinemaPresence.includes('暂停'))) {
    fails.push(`cinema presence: expect 她在放映厅…暂停, got "${cinemaPresence}"`);
  }
  await page.evaluate(() => window.__hkOmniSetPresence?.('同看 · 放映厅'));
  const sticky = await page.evaluate(() => document.querySelector('.sp-omni-presence')?.textContent || '');
  if (!sticky.includes('她在')) fails.push(`cinema sticky lost: "${sticky}"`);

  // —— ② pinch / Ctrl+滚轮改列数 ——
  const beforeCols = await page.evaluate(() => {
    const g = document.querySelector('.sp-wall-grid, .sp-gal-grid, [style*="grid-template-columns"]');
    const style = g ? getComputedStyle(g).gridTemplateColumns : '';
    return { style, n: style ? style.split(' ').filter(Boolean).length : 0 };
  });
  // 看图网格上 Ctrl+滚轮（与 wallpaper-picker pinchAcc 同路径）
  const grid = page.locator('.sp-wall-grid, .sp-gal-wrap, .sp-wall-wrap').first();
  await grid.waitFor({ state: 'visible', timeout: 8000 }).catch(() => null);
  const box = await grid.boundingBox().catch(() => null);
  if (!box) {
    fails.push('gallery grid not found for pinch');
  } else {
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    for (let i = 0; i < 3; i++) {
      await page.mouse.wheel(0, 80); // need ctrl
    }
    // Playwright：keyboard down Control then wheel
    await page.keyboard.down('Control');
    for (let i = 0; i < 6; i++) await page.mouse.wheel(0, 100);
    await page.keyboard.up('Control');
    await page.waitForTimeout(500);
  }
  const afterCols = await page.evaluate(() => {
    const g = document.querySelector('.sp-wall-grid, .sp-gal-grid, [style*="grid-template-columns"]');
    const style = g ? getComputedStyle(g).gridTemplateColumns : '';
    return { style, n: style ? style.split(' ').filter(Boolean).length : 0 };
  });
  const prefHit = prefsPosts.some((p) => p && (p.columns != null || p.prefs?.columns != null || typeof p === 'object'));
  // 列数变化或 prefs POST 其一即可（实现可能先 bump 再异步存）
  if (beforeCols.n && afterCols.n && beforeCols.n === afterCols.n && !prefHit) {
    // 再试快捷键 ⌘-
    await page.keyboard.down('Meta');
    await page.keyboard.press('-');
    await page.keyboard.press('-');
    await page.keyboard.up('Meta');
    await page.waitForTimeout(400);
  }
  const finalCols = await page.evaluate(() => {
    const g = document.querySelector('.sp-wall-grid, .sp-gal-grid, [style*="grid-template-columns"]');
    const style = g ? getComputedStyle(g).gridTemplateColumns : '';
    return style ? style.split(' ').filter(Boolean).length : 0;
  });
  if (beforeCols.n && finalCols && finalCols === beforeCols.n && prefsPosts.length === 0) {
    fails.push(`pinch/columns unchanged: before=${beforeCols.n} after=${finalCols} prefs=${JSON.stringify(prefsPosts)}`);
  }

  await page.screenshot({ path: path.join(SHOTS, 'cinema-presence-pinch.png') });
} finally {
  await browser.close();
  server.close();
}

if (fails.length) {
  console.error('FAIL\n' + fails.map((f) => ' - ' + f).join('\n'));
  process.exit(1);
}
console.log('OK space_cinema_presence_pinch_audit: 她在放映厅 + columns pinch/chord');
