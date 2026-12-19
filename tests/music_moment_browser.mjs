// 打开音栖的歌曲菜单和电台驾驶舱，看「暂时听腻了 / 还想继续听」。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const OUT = process.env.W7_SHOTS || '/path/to/user/.t3/scratch/2026-12-04-swarm-antigravity-agy-grok-codex-0afc6c23/reports/screenshots-w7-music';

const HTML = `<!doctype html>
<meta charset="utf-8">
<title>音栖轻反馈</title>
<link rel="stylesheet" href="/static/space/space.css">
<link rel="stylesheet" href="/static/space/space-music.css">
<style>
  html, body { margin: 0; background: #1c1917; color: #fffdf8; }
  #host { min-height: 100vh; padding: 28px 20px 80px; }
  #open { margin: 12px 0 20px; }
</style>
<div id="host"></div>
<button id="open" type="button">更多操作</button>
<script>
  window.__posts = [];
  const ok = (body) => new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } });
  window.fetch = async (url, opts = {}) => {
    const u = String(url);
    if (opts && opts.method && String(opts.method).toUpperCase() === 'POST') window.__posts.push({ url: u, body: opts.body || '' });
    if (u.includes('/api/music/moment')) return ok({ ok: true, moments: [] });
    if (u.includes('/api/music/radio/stations')) return ok({ configured: true, style: 'balanced', styles: [{ id: 'balanced', label: '平衡' }], stations: [{ id: 'personal', title: '私人电台', kind: 'primary', tag: '无限漫游', covers: [] }] });
    if (u.includes('/api/music/avoid')) return ok({ songs: [] });
    return ok({});
  };
</script>
<script type="module">
  import { musicPlayer } from '/static/views/os-music.js';
  import { openSongMenu } from '/static/space/music-parts.js';
  import { buildRadioCockpitPage } from '/static/space/music-radio-view.js';
  const song = { id: 'mf-demo', title: '试样', artist: '试样歌手', duration: 200, starred: true };
  try {
    await musicPlayer.play([song]);
    const host = document.getElementById('host');
    const page = await buildRadioCockpitPage({ navigate: () => {}, rerender: () => {}, openQueue: () => {}, setAvoid: () => {} });
    host.replaceChildren(...page);
    document.getElementById('open').addEventListener('click', (e) => openSongMenu(e.currentTarget, song, {}));
    document.documentElement.dataset.ready = '1';
  } catch (err) {
    document.documentElement.dataset.bootError = String(err && (err.stack || err));
  }
</script>`;

function safeFile(root, rel) {
  const file = path.resolve(root, rel);
  if (file !== root && !file.startsWith(root + path.sep)) return null;
  return file;
}

const TYPES = { '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.webp': 'image/webp', '.png': 'image/png', '.woff2': 'font/woff2' };

const TINY_PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==', 'base64');
function silentWav() {
  const header = Buffer.alloc(44);
  header.write('RIFF', 0);
  header.writeUInt32LE(36, 4);
  header.write('WAVE', 8);
  header.write('fmt ', 12);
  header.writeUInt32LE(16, 16);
  header.writeUInt16LE(1, 20);
  header.writeUInt16LE(1, 22);
  header.writeUInt32LE(8000, 24);
  header.writeUInt32LE(8000, 28);
  header.writeUInt16LE(1, 32);
  header.writeUInt16LE(8, 34);
  header.write('data', 36);
  header.writeUInt32LE(0, 40);
  return header;
}

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname.startsWith('/api/music/stream/')) {
    res.writeHead(200, { 'content-type': 'audio/wav' });
    res.end(silentWav());
    return;
  }
  if (url.pathname.startsWith('/api/music/cover/')) {
    res.writeHead(200, { 'content-type': 'image/png' });
    res.end(TINY_PNG);
    return;
  }
  if (url.pathname === '/music.html') {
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

fs.mkdirSync(OUT, { recursive: true });
await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
const browser = await launchChromium();
const errors = [];
try {
  for (const [name, viewport] of [['desktop', { width: 1440, height: 900 }], ['phone', { width: 390, height: 844 }]]) {
    const page = await browser.newPage({ viewport, reducedMotion: 'reduce' });
    page.on('pageerror', (e) => errors.push(`${name}: ${String(e).slice(0, 500)}`));
    page.on('response', (res) => { if (res.status() >= 400) errors.push(`${name}: ${res.status()} ${res.url()}`); });
    page.on('console', (msg) => {
      if (msg.type() !== 'error') return;
      const text = msg.text();
      if (text.startsWith('Failed to load resource')) return;
      errors.push(`${name}: ${text.slice(0, 500)}`);
    });
    await page.goto(`http://127.0.0.1:${port}/music.html`, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => document.documentElement.dataset.ready || document.documentElement.dataset.bootError, null, { timeout: 20000 });
    const boot = await page.evaluate(() => document.documentElement.dataset.bootError || '');
    assert.equal(boot, '', boot);
    await page.screenshot({ path: path.join(OUT, `${name}-radio.png`) });
    await page.click('#open');
    await page.waitForSelector('.spm-menu [role="menuitem"]');
    const labels = await page.locator('.spm-menu [role="menuitem"]').allTextContents();
    assert.ok(labels.some((t) => t.includes('暂时听腻了')), labels.join('|'));
    assert.ok(labels.some((t) => t.includes('还想继续听')), labels.join('|'));
    if (name === 'phone') {
      const height = await page.locator('.spm-menu button.spm-moment').first().evaluate((el) => el.getBoundingClientRect().height);
      assert.ok(height >= 44, `手机菜单触控高度 ${height}`);
    }
    await page.screenshot({ path: path.join(OUT, `${name}-menu.png`) });
    await page.locator('.spm-menu button.spm-moment', { hasText: '暂时听腻了' }).click();
    await page.waitForFunction(() => (window.__posts || []).some((p) => String(p.url).includes('/api/music/moment') && String(p.body).includes('cool')));
    await page.close();
  }
} finally {
  await browser.close();
  server.close();
}
if (errors.length) {
  console.error(errors.join('\n'));
  process.exit(1);
}
console.log(OUT);
