#!/usr/bin/env node
/**
 * 没叫她做的改动不抢页面（docs/ux-ledger.md 第 1 条）：
 * - 后台改动（服务端事件不带 run，比如自动画好一张曲绘）不换页，只浮「去看看」，提示里不出现「null」；
 * - 他没开口时她一轮里做的改动也不换页；
 * - 他刚在气泡或整页对话里开过口，她这一轮做的改动才带过去；后台改动照样不换。
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');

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
<title>没叫她做的改动不抢页面</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<style>html,body{margin:0;height:100%;background:#1c1916}</style>
<div id="toast-host" popover="manual"></div>
<div id="host" style="height:100%"></div>
<script type="module">
  window.__hkForceSpaceStream = true;
  window.__hkAskGate = true;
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
const browser = await launchChromium();


const fails = [];
const posture = (page) => page.evaluate(() => document.querySelector('.hk-space-root')?.dataset?.posture || '');
const chip = (page) => page.evaluate(() => {
  const el = document.querySelector('.sp-recent-change');
  return { hidden: el?.hidden ?? null, text: el?.textContent || '', go: [...(el?.querySelectorAll('button') || [])].some((b) => b.textContent === '去看看') };
});
try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
  await page.goto(`http://127.0.0.1:${port}/hk-harness.html#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(
    () => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError,
    null,
    { timeout: 25000 },
  );
  const bootErr = await page.evaluate(() => document.documentElement.dataset.spaceError || '');
  assert.equal(bootErr, '', bootErr);
  const t0 = Date.now();
  while (sseClients.size < 1 && Date.now() - t0 < 8000) await new Promise((r) => setTimeout(r, 50));
  if (sseClients.size < 1) fails.push('EventSource 未连上 /api/space/stream');
  const start = await posture(page);

  // 1. 后台画好一张曲绘：不换页，浮「去看看」，没有 null
  sseWrite('resource_changed', { collection: 'atelier', work_id: 5 });
  await page.waitForTimeout(500);
  let p = await posture(page);
  let c = await chip(page);
  if (p !== start) fails.push(`后台改了画桌却换了页：${start} → ${p}`);
  if (c.hidden !== false || !c.go) fails.push(`后台改动没浮出「去看看」：${JSON.stringify(c)}`);
  if (/null/.test(c.text)) fails.push(`浮条里出现了 null：${c.text}`);

  // 2. 没开口，她一轮里改了日历：也不换页
  sseWrite('resource_changed', { run: 7, ui: { kind: 'page', page: 'calendar', date: '2026-11-18' } });
  await page.waitForTimeout(500);
  p = await posture(page);
  if (p !== start) fails.push(`没开口她改了日历就换了页：${start} → ${p}`);

  // 3. 他在气泡里开了口，她这一轮改了日历：带过去
  await page.evaluate(() => fetch('/api/chat/bubble', { method: 'POST', body: '{}' }).catch(() => null));
  sseWrite('resource_changed', { run: 8, ui: { kind: 'page', page: 'calendar', date: '2026-11-18' } });
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset?.posture === 'calendar', null, { timeout: 4000 }).catch(() => null);
  p = await posture(page);
  if (p !== 'calendar') fails.push(`开口后她这一轮改了日历，没带过去（现在 ${p}）`);

  // 4. 开口以后又来一张后台曲绘：照样不换页；点「去看看」才去画桌
  sseWrite('resource_changed', { collection: 'atelier', work_id: 6 });
  await page.waitForTimeout(500);
  p = await posture(page);
  c = await chip(page);
  if (p !== 'calendar') fails.push(`开口后的后台改动又把页面换走了：${p}`);
  if (!c.go) fails.push(`后台改动没给「去看看」：${JSON.stringify(c)}`);
  await page.evaluate(() => [...document.querySelectorAll('.sp-recent-change button')].find((b) => b.textContent === '去看看')?.click());
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset?.posture === 'atelier', null, { timeout: 4000 }).catch(() => null);
  p = await posture(page);
  if (p !== 'atelier') fails.push(`点「去看看」没去画桌（现在 ${p}）`);

  // 5. 他自己刚在这一页存了一笔账，紧跟着来的「记录变了」：不浮「助手改了…」
  await page.evaluate(() => document.querySelector('.sp-recent-x')?.click());
  await page.evaluate(() => fetch('/api/c/transactions', { method: 'POST', body: '{}' }).catch(() => null));
  sseWrite('resource_changed', { collection: 'transactions' });
  await page.waitForTimeout(500);
  c = await chip(page);
  if (c.hidden === false && /助手/.test(c.text)) fails.push(`自己记的账被说成是她改的：${c.text}`);
  // 日历存在 /api/space/calendar/events：自己加的日程同样不说成是她
  await page.evaluate(() => document.querySelector('.sp-recent-x')?.click());
  await page.evaluate(() => fetch('/api/space/calendar/events', { method: 'POST', body: '{}' }).catch(() => null));
  sseWrite('resource_changed', { collection: 'calendar_events' });
  await page.waitForTimeout(500);
  c = await chip(page);
  if (c.hidden === false && /助手/.test(c.text)) fails.push(`自己加的日程被说成是她改的：${c.text}`);
  // 存完台面跟着重排（desk_patch）：也不说成「助手改了台面」
  sseWrite('desk_patch', { cards: [{ id: 'c9', kind: 'note', title: '跟着重排', body: '' }], cartridge: 'sunlit', curated_by: 'system' });
  await page.waitForTimeout(500);
  c = await chip(page);
  if (c.hidden === false && /助手/.test(c.text)) fails.push(`存完以后台面重排被说成是她改的：${c.text}`);
  // 过了很久，系统自己重排台面（actor=system）：照样不说成是她
  await page.evaluate(() => { window.__hkSelfWriteAt = 0; document.querySelector('.sp-recent-x')?.click(); });
  sseWrite('desk_patch', { cards: [{ id: 'c10', kind: 'note', title: '系统重排', body: '' }], cartridge: 'sunlit', actor: 'system', curated_by: 'system' });
  await page.waitForTimeout(500);
  c = await chip(page);
  if (c.hidden === false && /助手/.test(c.text)) fails.push(`系统自己重排台面被说成是她改的：${c.text}`);

  // 6. 断线重连：服务端连上先发一份当前台面用来同步，即使是她摆的旧版本也不说「助手改了台面」
  await page.evaluate(() => document.querySelector('.sp-recent-x')?.click());
  const before = await posture(page);
  for (const res of [...sseClients]) { try { res.end(); } catch { /* */ } sseClients.delete(res); }
  const t1 = Date.now();
  while (sseClients.size < 1 && Date.now() - t1 < 9000) await new Promise((r) => setTimeout(r, 100));
  if (sseClients.size < 1) fails.push('断线后 EventSource 没重连上（夹具问题）');
  await page.waitForTimeout(200);
  sseWrite('desk_patch', { version: 1, cards: [{ id: 'c11', kind: 'note', title: '中午摆的', body: '' }], cartridge: 'sunlit', actor: 'nijika', curated_by: 'nijika' });   // 和页面已知的那份同一版
  await page.waitForTimeout(500);
  c = await chip(page);
  if (c.hidden === false && /台面/.test(c.text)) fails.push(`重连后服务端重发的旧台面被说成「助手改了台面」：${c.text}`);
  if (await posture(page) !== before) fails.push('重连后服务端重发的旧台面把页面带走了');
  // 7. 她真的又摆了一次（版本号往上走）：照样让他知道（刚开过口就带过去，没开口就浮条）
  sseWrite('desk_patch', { version: 9, cards: [{ id: 'c12', kind: 'note', title: '新摆的', body: '' }], cartridge: 'sunlit', actor: 'nijika', curated_by: 'nijika' });
  await page.waitForTimeout(600);
  c = await chip(page);
  const p7 = await posture(page);
  if (!(p7 === 'desk' || (c.hidden === false && /台面/.test(c.text)))) fails.push(`她新摆了台面却什么提示都没有：posture ${p7}，浮条 ${JSON.stringify(c)}`);
} finally {
  await browser.close();
  server.close();
}

if (fails.length) {
  console.error('FAIL\n' + fails.map((f) => ' - ' + f).join('\n'));
  process.exit(1);
}
console.log('OK space_ask_gate: 后台改动不抢页面，开口后她做的才带过去');
