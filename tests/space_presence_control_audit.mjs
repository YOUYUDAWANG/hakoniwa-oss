#!/usr/bin/env node
/**
 * 夹具：助手操纵看图 → 回执 applied → presence「她在…」粘住不被页面 focus 盖掉。
 * 不占线上 Hermes / 真账号。用法：node tests/space_presence_control_audit.mjs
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

const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAIAAAAlC+aJAAAAT0lEQVR42u3PQQkAAAgEsItz/fMYxgi+hcEKLNO+FgEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQGBywLzk8EPlvGqjQAAAABJRU5ErkJggg==', 'base64');
const TYPES = { '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png', '.html': 'text/html', '.woff2': 'font/woff2' };
function safeFile(root, rel) {
  const p = path.normalize(path.join(root, rel));
  return p.startsWith(root) && fs.existsSync(p) ? p : null;
}

const sessions = new Map();
let lastAck = null;
const presencePosts = [];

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
  '/api/cinema': { connected: false, detail: '夹具不测放映厅' },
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
<title>操纵回执夹具</title>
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
  const sess = url.pathname.match(/^\/api\/space\/sessions\/([a-f0-9-]+)$/);
  const ack = url.pathname.match(/^\/api\/space\/sessions\/([a-f0-9-]+)\/commands\/(\d+)$/);
  if (req.method === 'POST' && sess) {
    const chunks = [];
    for await (const c of req) chunks.push(c);
    let b = {};
    try { b = JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}'); } catch { /* */ }
    const sid = sess[1];
    let s = sessions.get(sid);
    if (!s) {
      s = { surface: b.surface, revision: 0, enabled: true, pending: [], seq: 1 };
      sessions.set(sid, s);
    }
    s.revision = b.state?.revision ?? s.revision;
    s.enabled = b.enabled === true;
    s.surface = b.surface || s.surface;
    const commands = s.enabled ? s.pending.splice(0, 1) : [];
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ commands }));
    return;
  }
  if (req.method === 'POST' && ack) {
    const chunks = [];
    for await (const c of req) chunks.push(c);
    let b = {};
    try { b = JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}'); } catch { /* */ }
    lastAck = { sid: ack[1], cid: Number(ack[2]), ...b };
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ ok: true }));
    return;
  }
  if (req.method === 'POST' && url.pathname === '/api/space/presence') {
    const chunks = [];
    for await (const c of req) chunks.push(c);
    try { presencePosts.push(JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}')); } catch { /* */ }
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ ok: true }));
    return;
  }
  if (req.method === 'POST' && url.pathname === '/api/gallery/prefs') {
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

function push(sid, action, args = {}) {
  const s = sessions.get(sid);
  if (!s) throw new Error('no session ' + sid);
  const cmd = { id: s.seq++, action, args, expected_revision: s.revision };
  s.pending.push(cmd);
  return cmd;
}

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
  const bootErr = await page.evaluate(() => document.documentElement.dataset.spaceError || '');
  assert.equal(bootErr, '', bootErr);

  // 等看图会话心跳登记
  await page.waitForFunction(() => sessionStorage.getItem('hk.space.session') && sessionStorage.getItem('hk.space.surface') === 'gallery', null, { timeout: 10000 });
  const sid = await page.evaluate(() => sessionStorage.getItem('hk.space.session'));
  await page.waitForTimeout(400);
  assert.ok(sessions.has(sid), 'session heartbeat registered');

  // 人先开第一张
  await page.locator('.sp-wall-card').first().click();
  await page.waitForFunction(() => {
    const v = document.querySelector('.gx-vtop')?.parentElement;
    return v && !v.hidden;
  }, null, { timeout: 8000 });

  // 等心跳把开图后的 revision 报到夹具会话（助手也会读最新 revision 再下单）
  await page.evaluate(() => {
    window.dispatchEvent(new CustomEvent('hk-agent-run', { detail: { running: true } }));
  });
  const t0 = Date.now();
  while (Date.now() - t0 < 12000) {
    const s = sessions.get(sid);
    if (s && Number(s.revision) >= 1) break;
    await new Promise((r) => setTimeout(r, 120));
  }
  const synced = sessions.get(sid);
  if (!synced || Number(synced.revision) < 1) {
    fails.push(`heartbeat revision not synced after open: ${JSON.stringify(synced)}`);
  }

  const before = await page.evaluate(() => document.querySelector('.sp-omni-presence')?.textContent || '');
  lastAck = null;
  push(sid, 'next', {});
  await page.waitForFunction(() => {
    const t = document.querySelector('.sp-omni-presence')?.textContent || '';
    return t.includes('她在') && t.includes('下一张');
  }, null, { timeout: 12000 }).catch(() => null);

  // 等 ack 落库
  const tAck = Date.now();
  while (Date.now() - tAck < 8000 && (!lastAck || lastAck.status !== 'applied')) {
    await new Promise((r) => setTimeout(r, 100));
  }

  const mid = await page.evaluate(() => document.querySelector('.sp-omni-presence')?.textContent || '');
  if (!(mid.includes('她在') && mid.includes('下一张'))) {
    fails.push(`presence after next: expect 她在…下一张, got "${mid}" (before="${before}") ack=${JSON.stringify(lastAck)} sess=${JSON.stringify(sessions.get(sid))}`);
  }
  if (!lastAck || lastAck.status !== 'applied') {
    fails.push(`ack expect applied, got ${JSON.stringify(lastAck)}`);
  }

  // 页面 focus 改写不应盖掉「她在」（粘住 10s）
  const hooked = await page.evaluate(() => typeof window.__hkOmniSetPresence === 'function');
  if (!hooked) fails.push('missing __hkOmniSetPresence hook');
  else {
    await page.evaluate(() => window.__hkOmniSetPresence('同看 · 看图'));
    await page.waitForTimeout(200);
    const sticky = await page.evaluate(() => document.querySelector('.sp-omni-presence')?.textContent || '');
    if (!sticky.includes('她在')) {
      fails.push(`sticky presence lost after page focus: "${sticky}"`);
    }
  }

  // presence POST 应带「她在」（syncPresence 有 260ms 防抖）
  await page.waitForTimeout(500);
  const herPost = presencePosts.some((p) => String(p.focus || '').includes('她在'));
  if (!herPost) fails.push(`presence API 未报到她在；posts=${JSON.stringify(presencePosts.slice(-5))}`);

  await page.screenshot({ path: path.join(SHOTS, 'gallery-nijika-next-presence.png') });
} finally {
  await browser.close();
  server.close();
}

if (fails.length) {
  console.error('FAIL\n' + fails.map((f) => ' - ' + f).join('\n'));
  process.exit(1);
}
console.log('OK space_presence_control_audit: next → ack applied → presence 她在粘住');
