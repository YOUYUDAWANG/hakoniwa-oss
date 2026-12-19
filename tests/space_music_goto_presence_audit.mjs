#!/usr/bin/env node
/**
 * 夹具（ref）：①听歌操纵「她在听歌…」粘住；②切页 space_action「她带你来了…」粘住。
 * 与看图/放映厅同口径。不占线上 Hermes、不碰通行密钥。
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
  '/api/space/desk': { cards: [], cartridge: 'mount' },
  '/api/cinema': { connected: false, detail: '夹具' },
  '/api/gallery/media': { items: [{ id: 'w1', kind: 'wall', name: '图一', src: '/static/fixture/red.png', cats: ['default'] }] },
  '/api/gallery/trash': { items: [] },
  '/api/gallery/sources': { pixiv: { connected: false }, pinterest: { connected: false } },
  '/api/gallery/prefs': { prefs: { columns: 4 } },
  '/api/nijika/drawings': { items: [] },
  '/api/connect/gphotos': { connected: false },
};

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>听歌切页粘住夹具</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<style>html,body{margin:0;height:100%;background:#1c1916}</style>
<div id="toast-host" popover="manual"></div>
<div id="host" style="height:100%"></div>
<script type="module">
  // 假 SSE：壳层可挂 EventSource；我们之后 emit space_action
  class FakeES {
    constructor(url) { this.url = url; FakeES.inst = this; this._l = {}; setTimeout(() => (this._l.open || []).forEach((f) => f()), 0); }
    addEventListener(t, fn) { (this._l[t] ||= []).push(fn); }
    close() {}
    emit(type, data) {
      const ev = { data: typeof data === 'string' ? data : JSON.stringify(data) };
      for (const fn of this._l[type] || []) fn(ev);
    }
  }
  window.EventSource = FakeES;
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
  if (url.pathname === '/static/fixture/red.png') {
    res.writeHead(200, { 'content-type': 'image/png' });
    res.end(PNG);
    return;
  }
  if (url.pathname === '/api/space/stream') {
    // 真 EventSource 不会走到这（已换成 FakeES）；留空流兜底
    res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' });
    res.write(':\n\n');
    return;
  }
  if (url.pathname.startsWith('/api/') && req.method === 'POST') {
    const chunks = [];
    for await (const c of req) chunks.push(c);
    res.writeHead(200, { 'content-type': 'application/json' });
    if (url.pathname.startsWith('/api/music/sessions/')) {
      res.end(JSON.stringify({ commands: [] }));
      return;
    }
    res.end('{}');
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    const body = API[url.pathname] ?? {};
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(body));
    return;
  }
  if (url.pathname.startsWith('/static/')) {
    const rel = url.pathname.slice('/static/'.length);
    const fp = safeFile(STATIC, rel);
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
  await page.goto(`http://127.0.0.1:${port}/hk-harness.html#/space/music`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(
    () => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError,
    null,
    { timeout: 25000 },
  );
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');

  // ① 听歌操纵
  await page.evaluate(() => {
    window.dispatchEvent(new CustomEvent('hk-space-nijika-control', {
      detail: { surface: 'music', action: 'pause', state: { title: '夹具歌' } },
    }));
  });
  await page.waitForFunction(() => {
    const t = document.querySelector('.sp-omni-presence')?.textContent || '';
    return t.includes('她在') && t.includes('听歌') && t.includes('暂停');
  }, null, { timeout: 5000 }).catch(() => null);
  let text = await page.evaluate(() => document.querySelector('.sp-omni-presence')?.textContent || '');
  if (!(text.includes('她在') && text.includes('听歌') && text.includes('暂停'))) {
    fails.push(`music presence: expect 她在听歌…暂停, got "${text}"`);
  }
  await page.evaluate(() => window.__hkOmniSetPresence?.('同看 · 画室听歌'));
  text = await page.evaluate(() => document.querySelector('.sp-omni-presence')?.textContent || '');
  if (!text.includes('她在')) fails.push(`music sticky lost: "${text}"`);

  // next → 下一首（不是下一张）
  await page.evaluate(() => {
    window.dispatchEvent(new CustomEvent('hk-space-nijika-control', {
      detail: { surface: 'music', action: 'next', state: { title: 'B' } },
    }));
  });
  await page.waitForTimeout(200);
  text = await page.evaluate(() => document.querySelector('.sp-omni-presence')?.textContent || '');
  if (text.includes('下一张')) fails.push(`music next said 下一张: "${text}"`);
  if (!text.includes('下一首')) fails.push(`music next missing 下一首: "${text}"`);

  // ② 切页 sticky
  await page.evaluate(() => {
    const es = window.EventSource.inst;
    if (!es) throw new Error('no FakeES');
    es.emit('space_action', { op: 'navigate', posture: 'gallery', action_id: 'fix-1' });
  });
  await page.waitForFunction(() => {
    const t = document.querySelector('.sp-omni-presence')?.textContent || '';
    return t.includes('她带你来了') && t.includes('看图');
  }, null, { timeout: 5000 }).catch(() => null);
  text = await page.evaluate(() => document.querySelector('.sp-omni-presence')?.textContent || '');
  if (!(text.includes('她带你来了') && text.includes('看图'))) {
    fails.push(`goto presence: expect 她带你来了看图, got "${text}"`);
  }
  await page.evaluate(() => window.__hkOmniSetPresence?.('同看 · 看图'));
  text = await page.evaluate(() => document.querySelector('.sp-omni-presence')?.textContent || '');
  if (!text.includes('她带你')) fails.push(`goto sticky lost: "${text}"`);

  await page.screenshot({ path: path.join(SHOTS, 'music-goto-presence.png') });
} finally {
  await browser.close();
  server.close();
}

if (fails.length) {
  console.error('FAIL\n' + fails.map((f) => ' - ' + f).join('\n'));
  process.exit(1);
}
console.log('OK space_music_goto_presence_audit: 听歌操纵 + 切页 sticky');
