// 台面顶栏：建行账单的时间跟来信时刻，不跟刚才的取数。1280×800 与 390×844。
// 正文仍是「18 天后截止」。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const NOW = Date.now();
const RECEIVED = new Date(NOW - 6 * 60 * 60 * 1000).toISOString();
const SAMPLED = new Date(NOW).toISOString();

const DECIDE = {
  sampled_at: SAMPLED,
  pending: [],
  cards: [],
  drafts: [],
  promises: [],
  portrait: [],
  mail_todo: [{
    id: 'ccb-bill',
    ids: ['ccb-bill'],
    domain: 'cc.cmbchina.com',
    action: '中国建设银行信用卡电子账单',
    summary: '本期账单已出，还款日还早。',
    in_days: 18,
    count: 1,
    account: 'me@example.com',
    received_at: RECEIVED,
  }],
};

const DESK = {
  version: 5, can_rollback: false, mode: 'flow', actor: 'nijika', reason_note: '', cleared: true,
  manifest: { lead_compass: null, curated_cards: [], workshop_strip: { active_count: 0, items: [] }, shield_whisper: { text: '' } },
  awaiting_handoffs: [],
};

const HTML = `<!doctype html>
<meta charset="utf-8">
<title>来信时间</title>
<style>html,body{margin:0;background:#1c1916}</style>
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

function safeFile(root, rel) {
  const file = path.resolve(root, rel);
  if (file !== root && !file.startsWith(root + path.sep)) return null;
  return file;
}
const TYPES = { '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.webp': 'image/webp', '.png': 'image/png', '.jpg': 'image/jpeg', '.woff2': 'font/woff2' };
const json = (res, code, body) => {
  res.writeHead(code, { 'content-type': 'application/json; charset=utf-8' });
  res.end(JSON.stringify(body));
};

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/arrival.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (req.method === 'POST') {
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end('{"ok":true}');
    return;
  }
  if (url.pathname === '/api/space/decide') return json(res, 200, DECIDE);
  if (url.pathname === '/api/space/desk') return json(res, 200, DESK);
  if (url.pathname === '/api/observatory/snapshot') return json(res, 200, {});
  if (url.pathname === '/api/space/stream') {
    res.writeHead(200, { 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-cache' });
    res.write(': ok\n\n');
    return;
  }
  if (url.pathname === '/api/space/presence' || url.pathname === '/api/butler') return json(res, 200, { ok: true, chat_turns: [] });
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
const browser = await launchChromium();
const errors = [];

async function check(page, width, height) {
  await page.setViewportSize({ width, height });
  const pill = page.locator('.sp-decide-pill');
  await pill.waitFor({ state: 'visible' });
  await page.waitForFunction(() => {
    const label = document.querySelector('.sp-decide-pill')?.getAttribute('aria-label') || '';
    return label.includes('中国建设银行信用卡电子账单') && !label.includes('刚刚') && /小时前|今早/.test(label);
  }, null, { timeout: 10000 });
  const label = await pill.getAttribute('aria-label');
  assert.equal(label.includes('刚刚'), false, label);
  assert.match(label, /小时前|今早/, label);
  await pill.click();
  const dlg = page.locator('dialog.sp-decide-dialog[open]');
  await dlg.waitFor({ state: 'visible' });
  const kicker = await dlg.locator('.sp-dialog-titles .sp-pill-tag').textContent();
  assert.equal(kicker.includes('刚刚'), false, kicker);
  assert.match(kicker, /小时前|今早/, kicker);
  const body = await dlg.locator('.sp-decide-board').innerText();
  assert.match(body, /18 天后截止/, body);
  assert.equal(body.includes('刚刚'), false, body);
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-decide-dialog[open]'), null, { timeout: 5000 });
  return { label, kicker };
}

try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 400)));
  await page.goto(`http://127.0.0.1:${port}/arrival.html#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
  const desk = await check(page, 1280, 800);
  const phone = await check(page, 390, 844);
  assert.deepEqual(errors, []);
  console.log('decide arrival browser ok', desk.label, '|', desk.kicker, '|', phone.label);
  if (process.env.HOLD) {
    console.log(`holding http://127.0.0.1:${port}/arrival.html#/space`);
    await new Promise(() => {});
  }
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
