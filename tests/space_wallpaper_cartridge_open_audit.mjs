#!/usr/bin/env node
/**
 * 夹具（ref）：①wallpaper_patch 粘住「她换了背景」；②cartridge_patch 固定时提示 / 未固定时粘住；
 * ③nijika-open-music 切到听歌并粘住。不碰通行密钥。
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
  '/api/space/wallpaper': { present: true, url: '/static/fixture/red.png', revision: 'r1' },
  '/api/space/desk': { cards: [], cartridge: 'sunlit' },
  '/api/cinema': { connected: false, detail: '夹具' },
  '/api/gallery/media': { items: [] },
  '/api/gallery/trash': { items: [] },
  '/api/gallery/sources': { pixiv: { connected: false }, pinterest: { connected: false } },
  '/api/gallery/prefs': { prefs: { columns: 4 } },
  '/api/nijika/drawings': { items: [] },
  '/api/connect/gphotos': { connected: false },
};

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>壁纸布景开听歌夹具</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<style>html,body{margin:0;height:100%;background:#1c1916}</style>
<div id="toast-host" popover="manual"></div>
<div id="host" style="height:100%"></div>
<script type="module">
  class FakeES {
    constructor() { FakeES.inst = this; this._l = {}; setTimeout(() => (this._l.open || []).forEach((f) => f()), 0); }
    addEventListener(t, fn) { (this._l[t] ||= []).push(fn); }
    close() {}
    emit(type, data) {
      const ev = { data: typeof data === 'string' ? data : JSON.stringify(data) };
      for (const fn of this._l[type] || []) fn(ev);
    }
  }
  window.EventSource = FakeES;
  window.__hkForceSpaceStream = true;
  // 钉住状态由各页 addInitScript / 测试前写入，这里不硬改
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
  if (url.pathname.startsWith('/api/') && req.method === 'POST') {
    for await (const _ of req) { /* drain */ }
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end('{}');
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(API[url.pathname] ?? {}));
    return;
  }
  if (url.pathname.startsWith('/static/')) {
    const fp = safeFile(STATIC, url.pathname.slice('/static/'.length));
    if (!fp) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { 'content-type': TYPES[path.extname(fp)] || 'application/octet-stream' });
    res.end(fs.readFileSync(fp));
    return;
  }
  res.writeHead(404); res.end();
});

await new Promise((r) => server.listen(0, '127.0.0.1', r));
const { port } = server.address();
fs.mkdirSync(SHOTS, { recursive: true });

const chromium = loadChromium();
const chrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const browser = await chromium.launch({
  executablePath: fs.existsSync(chrome) ? chrome : undefined,
  headless: true,
});

const fails = [];
try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
  await page.addInitScript(() => {
    try {
      localStorage.setItem('hk.space.pinned', '1');
      localStorage.removeItem('hk-space-wallpaper');
    } catch {}
  });
  await page.goto(`http://127.0.0.1:${port}/hk-harness.html#/space/desk`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(
    () => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError,
    null,
    { timeout: 25000 },
  );
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');

  // ① wallpaper_patch
  await page.evaluate(() => {
    window.EventSource.inst.emit('wallpaper_patch', { present: true, url: '/static/fixture/red.png', actor: 'nijika' });
  });
  await page.waitForFunction(() => {
    const t = document.querySelector('.sp-omni-presence')?.textContent || '';
    return t.includes('她换了背景');
  }, null, { timeout: 5000 }).catch(() => null);
  let text = await page.evaluate(() => document.querySelector('.sp-omni-presence')?.textContent || '');
  if (!text.includes('她换了背景')) fails.push(`wallpaper sticky: got "${text}"`);

  // ①b 本地壁纸挡住时也要粘住（ref）
  await page.evaluate(() => {
    try { localStorage.setItem('hk.space.wallpaper', '/static/fixture/local.png'); } catch {}
    window.EventSource.inst.emit('wallpaper_patch', { present: true, url: '/static/fixture/red.png', actor: 'nijika' });
  });
  await page.waitForFunction(() => {
    const t = document.querySelector('.sp-omni-presence')?.textContent || '';
    return t.includes('本地图挡着');
  }, null, { timeout: 5000 }).catch(() => null);
  text = await page.evaluate(() => document.querySelector('.sp-omni-presence')?.textContent || '');
  if (!text.includes('本地图挡着')) fails.push(`wallpaper blocked sticky: got "${text}"`);
  await page.evaluate(() => { try { localStorage.removeItem('hk.space.wallpaper'); } catch {} });

  // ② cartridge_patch while pinned → toast + sticky「已固定」（ref 不再静默）
  await page.evaluate(() => {
    window.__hkToasts = [];
    const host = document.getElementById('toast-host');
    if (host) {
      const obs = new MutationObserver(() => {
        window.__hkToasts.push(host.textContent || '');
      });
      obs.observe(host, { childList: true, subtree: true, characterData: true });
      window.__hkToastObs = obs;
    }
    window.EventSource.inst.emit('cartridge_patch', { cartridge_id: 'midnight' });
  });
  await page.waitForFunction(() => {
    const t = document.querySelector('.sp-omni-presence')?.textContent || '';
    return t.includes('已固定');
  }, null, { timeout: 5000 }).catch(() => null);
  const pinnedPresence = await page.evaluate(() => document.querySelector('.sp-omni-presence')?.textContent || '');
  if (!pinnedPresence.includes('已固定') || !pinnedPresence.includes('她换了布景')) {
    fails.push(`cartridge pinned sticky: "${pinnedPresence}"`);
  }
  const toastPinned = await page.evaluate(() => (window.__hkToasts || []).join(' | '));
  if (!/固定|布景/.test(toastPinned)) {
    const body = await page.evaluate(() => document.body.innerText);
    if (!/虹夏想换布景|布景已固定/.test(body) && !toastPinned) {
      fails.push(`cartridge pinned silent toast: "${toastPinned}"`);
    }
  }

  // unpin then apply
  await page.evaluate(() => {
    try { localStorage.setItem('hk.space.pinned', '0'); } catch {}
    // flip pin via top button if present
    const btn = document.querySelector('[aria-pressed="true"].sp-top-ico, .sp-icon-btn.is-active[aria-pressed]');
    if (btn) btn.click();
  });
  await page.waitForTimeout(300);
  // force unpin in case UI path needs server
  await page.evaluate(() => {
    // re-emit after manually clearing pin flag via storage; reload pin by clicking if still pressed
    const btn = [...document.querySelectorAll('.sp-icon-btn')].find((b) => (b.getAttribute('aria-label') || b.title || '').includes('布景') || (b.title || '').includes('固定'));
    if (btn && btn.getAttribute('aria-pressed') === 'true') btn.click();
  });
  // Direct: emit with pin false by hacking — call unlock path via evaluate on shell state is hard;
  // instead reload harness with pinned=0
} finally {
  /* continue below with second page for unpin path */
}

// Second page: start unpinned
{
  const page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
  await page.addInitScript(() => { try { localStorage.setItem('hk.space.pinned', '0'); } catch {} });
  await page.goto(`http://127.0.0.1:${port}/hk-harness.html#/space/desk`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(
    () => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError,
    null,
    { timeout: 25000 },
  );
  await page.evaluate(() => {
    window.EventSource.inst.emit('cartridge_patch', { cartridge_id: 'midnight' });
  });
  await page.waitForFunction(() => {
    const t = document.querySelector('.sp-omni-presence')?.textContent || '';
    return t.includes('她换了布景');
  }, null, { timeout: 5000 }).catch(() => null);
  let text = await page.evaluate(() => document.querySelector('.sp-omni-presence')?.textContent || '');
  if (!text.includes('她换了布景')) fails.push(`cartridge sticky: got "${text}"`);

  // ③ open music
  await page.evaluate(() => {
    window.dispatchEvent(new CustomEvent('nijika-open-music'));
  });
  await page.waitForFunction(() => {
    const root = document.querySelector('.hk-space-root');
    const t = document.querySelector('.sp-omni-presence')?.textContent || '';
    return root?.dataset?.posture === 'music' && t.includes('听歌');
  }, null, { timeout: 5000 }).catch(() => null);
  const posture = await page.evaluate(() => document.querySelector('.hk-space-root')?.dataset?.posture || '');
  text = await page.evaluate(() => document.querySelector('.sp-omni-presence')?.textContent || '');
  if (posture !== 'music') fails.push(`open-music posture: ${posture}`);
  if (!text.includes('听歌')) fails.push(`open-music presence: "${text}"`);

  await page.screenshot({ path: path.join(SHOTS, 'wallpaper-cartridge-open.png') });
  await page.close();
}

await browser.close();
server.close();

if (fails.length) {
  console.error('FAIL\n' + fails.map((f) => ' - ' + f).join('\n'));
  process.exit(1);
}
console.log('OK space_wallpaper_cartridge_open_audit: 壁纸/布景 sticky + 开听歌');
