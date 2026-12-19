#!/usr/bin/env node
/**
 * 夹具：/api/space/stream 的 desk_patch / cartridge_patch / resource_changed
 * 要能落到壳层（ref 说了马上看见）。不占线上 Hermes。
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

const TYPES = { '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png', '.woff2': 'font/woff2' };
function safeFile(root, rel) {
  const p = path.normalize(path.join(root, rel));
  return p.startsWith(root) && fs.existsSync(p) ? p : null;
}

const sseClients = new Set();
function sseWrite(event, data) {
  const frame = `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
  for (const res of sseClients) {
    try { res.write(frame); } catch { /* */ }
  }
}

const API = {
  '/api/auth/passkeys': { you: 'passkey:test', passkeys: [] },
  '/api/butler': { config: { enabled: false, ready: false }, prefs: {}, loop: false, runs: [], usage: null, chat_turns: [], chat_titles: [] },
  '/api/keys': { keys: [], audit: [] },
  '/api/mail': { accounts: [], configured: false },
  '/api/music': { now: null, queue: [], recent: [], liked: [], albums: [], playlists: [], artists: [], brought: [], status: { ok: true } },
  '/api/music/autocontinue': { on: false },
  '/api/music/brought': { songs: [], items: [] },
  '/api/space/wallpaper': { present: true, url: '/static/fixture/wall.png', revision: 't1' },
  '/api/space/desk': {
    cards: [{ id: 'c1', kind: 'note', title: '旧卡', body: '还没推' }],
    cartridge: 'sunlit',
    curated_by: 'system',
  },
  '/api/cinema': { connected: false, detail: '夹具' },
  '/api/gallery/media': { items: [] },
  '/api/gallery/trash': { items: [] },
  '/api/gallery/sources': { pixiv: { connected: false }, pinterest: { connected: false } },
  '/api/gallery/prefs': { prefs: { columns: 4 } },
  '/api/nijika/drawings': { items: [] },
  '/api/connect/gphotos': { connected: false },
  '/api/observatory/snapshot': { unavailable: true },
};

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>即时看见夹具</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<style>html,body{margin:0;height:100%;background:#1c1916}</style>
<div id="toast-host" popover="manual"></div>
<div id="host" style="height:100%"></div>
<script type="module">
  window.__hkForceSpaceStream = true;
  import spaceView from '/static/space/space-shell.js';
  try {
    await spaceView(document.getElementById('host'));
    document.documentElement.dataset.spaceReady = '1';
  } catch (err) {
    document.documentElement.dataset.spaceError = String(err && (err.stack || err));
  }
</script>`;

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/hk-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html;charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (url.pathname === '/api/space/stream') {
    res.writeHead(200, {
      'Content-Type': 'text/event-stream',
      'Cache-Control': 'no-cache',
      Connection: 'keep-alive',
    });
    res.write(':\n\n');
    sseClients.add(res);
    req.on('close', () => sseClients.delete(res));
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
const chrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const browser = await loadChromium().launch({
  executablePath: fs.existsSync(chrome) ? chrome : undefined,
  headless: true,
});

const fails = [];
try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
  // EventSource 打开时会自行回读一次；先等它结束，免得把首屏同步误当成 resource_changed 的结果。
  const initialSync = page.waitForResponse(r => sseClients.size > 0 && r.url().endsWith('/api/space/desk'));
  await page.goto(`http://127.0.0.1:${port}/hk-harness.html#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(
    () => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError,
    null,
    { timeout: 25000 },
  );
  const bootErr = await page.evaluate(() => document.documentElement.dataset.spaceError || '');
  assert.equal(bootErr, '', bootErr);

  // 等 EventSource 挂上
  const t0 = Date.now();
  while (sseClients.size < 1 && Date.now() - t0 < 8000) await new Promise((r) => setTimeout(r, 50));
  if (sseClients.size < 1) fails.push('EventSource 未连上 /api/space/stream');

  // desk_patch 不只写测试钩子，也要在打开的台面上换掉旧卡。
  await (await initialSync).finished();
  const titles = page.locator('.sp-artifact-title');
  await titles.filter({ hasText: /^旧卡$/ }).waitFor({ timeout: 5000 });
  sseWrite('desk_patch', {
    cards: [{ id: 'c2', kind: 'note', title: '新卡', body: '推过来了' }],
    cartridge: 'sunlit',
    curated_by: 'nijika',
  });
  await page.waitForFunction(() => {
    const d = window.__hkLastDeskPatch;
    return d?.curatedCards?.[0]?.title === '新卡' || d?.cards?.[0]?.title === '新卡';
  }, null, { timeout: 5000 }).catch(() => null);
  const desk = await page.evaluate(() => window.__hkLastDeskPatch);
  const deskTitle = desk?.curatedCards?.[0]?.title || desk?.cards?.[0]?.title;
  if (deskTitle !== '新卡') fails.push(`desk_patch 未落地: ${JSON.stringify(desk)}`);

  await titles.filter({ hasText: /^新卡$/ }).waitFor({ timeout: 5000 });

  // cartridge_patch（用真实有的卡带名）
  sseWrite('cartridge_patch', { cartridge_id: 'sunlit' });
  await page.waitForFunction(() => window.__hkLastCartridgePatch?.cartridge_id === 'sunlit', null, { timeout: 5000 }).catch(() => null);
  const cart = await page.evaluate(() => window.__hkLastCartridgePatch);
  if (cart?.cartridge_id !== 'sunlit') fails.push(`cartridge_patch 未落地: ${JSON.stringify(cart)}`);

  // wallpaper_patch（专用事件）
  sseWrite('wallpaper_patch', { present: true, url: '/static/fixture/wall2.png', source: 'nijika' });
  await page.waitForFunction(() => window.__hkLastWallpaperPatch?.present === true, null, { timeout: 5000 }).catch(() => null);
  const wp = await page.evaluate(() => window.__hkLastWallpaperPatch);
  if (!wp?.present) fails.push(`wallpaper_patch 未落地: ${JSON.stringify(wp)}`);

  // 2026-11-26 用户决定（ref）：只静默同步，不能因为后台更新弹出「去看看」。
  // resource_changed 不带卡片，必须从 /desk 回读后更新画面。
  await page.evaluate(() => { window.__hkAskGate = true; }); // 这次按正式入口的未开口状态验。
  API['/api/space/desk'].cards = [{ id: 'c3', kind: 'note', title: '回读卡' }];
  sseWrite('resource_changed', { collection: 'desk', ui: { kind: 'page', page: 'desk' }, run: 1 });
  await titles.filter({ hasText: /^回读卡$/ }).waitFor({ timeout: 5000 });
  assert.deepEqual(await titles.allTextContents(), ['回读卡'], '台面应原地换卡，不保留旧卡');
  const bar = await page.evaluate(() => {
    const el = document.querySelector('.sp-recent-change');
    return { hidden: el?.hidden ?? null, text: el?.textContent || '', last: window.__hkLastResourceChanged };
  });
  if (bar.last?.ui?.page !== 'desk' || bar.last?.run !== 1) fails.push(`resource_changed 未落地: ${JSON.stringify(bar.last)}`);
  if (bar.hidden !== true) {
    fails.push(`后台更新不应弹出 recent-change 浮条: ${JSON.stringify(bar)}`);
  }

  await page.evaluate(() => { delete window.__hkAskGate; });

  // space_action navigate
  sseWrite('space_action', { op: 'navigate', posture: 'gallery' });
  await page.waitForFunction(() => window.__hkLastSpaceAction?.posture === 'gallery', null, { timeout: 5000 }).catch(() => null);
  const nav = await page.evaluate(() => ({
    last: window.__hkLastSpaceAction,
    posture: document.querySelector('.hk-space-root')?.dataset?.posture || '',
  }));
  if (nav.last?.posture !== 'gallery') fails.push(`space_action 未落地: ${JSON.stringify(nav)}`);
} finally {
  await browser.close();
  server.close();
}

if (fails.length) {
  console.error('FAIL\n' + fails.map((f) => ' - ' + f).join('\n'));
  process.exit(1);
}
console.log('OK space_stream_instant_audit: desk/cartridge/wallpaper SSE → 壳层');
