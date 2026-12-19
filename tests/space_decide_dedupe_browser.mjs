#!/usr/bin/env node
// 回归测试：等你定全屏弹层止重（同一事项重复投递、启动失败恢复、SSE 重连/刷新、关窗后再取不复弹；关闭只收层不标处理；手动打开与真实新事项正常提示）
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const TYPES = { '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.png': 'image/png', '.woff2': 'font/woff2' };
const safeFile = (rel) => {
  const f = path.resolve(STATIC, rel);
  return f.startsWith(STATIC + path.sep) && fs.existsSync(f) ? f : null;
};

const NOW = Date.now();
const DIANA_MAIL = {
  id: '1a2444c8deb9b2f6',
  ids: ['1a2444c8deb9b2f6'],
  thread_key: '1a2444c8deb9b2f6',
  account: 'user@example.com',
  domain: 'ebay.com',
  kind: 'order',
  subject: 'You made the sale for LOL Riftbound Diana Scorn of the Moon UNL-234 Alt Art',
  order_ref: '11-15520-14960',
  summary: 'eBay售出Riftbound Diana卡1张，须12月12日前寄出。',
  action: '12月12日前用可追踪服务打包寄出并上传追踪号。',
  due: '2026-12-12',
  in_days: 7,
  important: true,
  count: 1,
  received_at: new Date(NOW - 3600_000).toISOString(),
};
const PROPOSAL = (id, title) => ({
  id, key: `prop:${id}`, kind: '整理', title, due: null,
  did: '已核对', evidence: [], options: [{ label: '好', does: 'accept', recommended: true }],
  action: { type: 'none' }, created_at: new Date().toISOString(),
});

const sseClients = new Set();
const sseWrite = (event, data) => {
  const frame = `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
  for (const res of sseClients) { try { res.write(frame); } catch { /* ignore */ } }
};

let decideStatus = 500;
let decidePayload = { sampled_at: new Date().toISOString(), pending: [], cards: [], drafts: [], promises: [], portrait: [], mail_todo: [DIANA_MAIL] };
const mutations = [];

const HTML = `<!doctype html><meta charset="utf-8"><title>decide dedupe</title>
<link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/ui/components.css"><link rel="stylesheet" href="/static/app.css">
<style>html,body{margin:0;height:100%;background:#1c1916}</style><div id="toast-host" popover="manual"></div><div id="host" style="height:100%"></div>
<script type="module">
  window.__hkForceSpaceStream = true;
  window.__hkAskGate = true;
  import spaceView from '/static/space/space-shell.js';
  await spaceView(document.getElementById('host'));
  document.documentElement.dataset.spaceReady = '1';
</script>`;

const json = (res, code, body) => { res.writeHead(code, { 'content-type': 'application/json; charset=utf-8' }); res.end(JSON.stringify(body)); };
const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/dedupe.html') { res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' }); res.end(HTML); return; }
  if (url.pathname === '/api/space/stream') {
    res.writeHead(200, { 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-cache' });
    res.write(': ok\n\n');
    sseClients.add(res);
    req.on('close', () => sseClients.delete(res));
    return;
  }
  if (req.method === 'POST') {
    if (url.pathname.includes('/mail/info/done') || url.pathname.includes('/decide')) mutations.push(url.pathname);
    return json(res, 200, { ok: true });
  }
  if (url.pathname === '/api/space/decide') {
    if (decideStatus !== 200) return json(res, decideStatus, { detail: 'restarting' });
    return json(res, 200, { ...decidePayload, sampled_at: new Date().toISOString() });
  }
  if (url.pathname === '/api/space/desk') {
    return json(res, 200, { version: 115, mode: 'weekend', actor: 'nijika', reason_note: '', cleared: true, manifest: { lead_compass: null, curated_cards: [], workshop_strip: { active_count: 0, items: [] }, shield_whisper: { text: '' } }, awaiting_handoffs: [] });
  }
  if (url.pathname.startsWith('/api/')) return json(res, 200, { ok: true, briefs: [], items: [], chat_turns: [], threads: [] });
  const file = url.pathname.startsWith('/static/') ? safeFile(url.pathname.slice('/static/'.length)) : null;
  if (!file) { res.writeHead(404); res.end(); return; }
  res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
  fs.createReadStream(file).pipe(res);
});

await new Promise((r) => server.listen(0, '127.0.0.1', r));
const port = server.address().port;
const browser = await launchChromium();
const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, reducedMotion: 'reduce' });
const page = await ctx.newPage();
const errors = [];
page.on('pageerror', (e) => errors.push(String(e)));

const dlgOpen = () => page.evaluate(() => Boolean(document.querySelector('dialog.sp-decide-dialog[open]')));
const toastText = () => page.evaluate(() => (document.getElementById('toast-host')?.textContent || '').trim());
const clearToasts = () => page.evaluate(() => { const h = document.getElementById('toast-host'); if (h) h.replaceChildren(); });
const markAsked = () => page.evaluate(() => fetch('/api/chat/bubble', { method: 'POST', body: '{}' }).catch(() => null));
const waitSse = async () => { for (let i = 0; i < 60 && sseClients.size < 1; i++) await page.waitForTimeout(50); };

try {
  // 1. 启动首拉 503 失败后恢复 + 刚聊过天：已有 eBay Diana 邮件待办不得自动弹全屏层
  await page.goto(`http://127.0.0.1:${port}/dedupe.html#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady === '1', null, { timeout: 15000 });
  await waitSse();
  await page.waitForTimeout(250);
  await markAsked();
  decideStatus = 200;
  sseWrite('space_resync', { seq: 1 });
  await page.waitForTimeout(500);
  assert.equal(await dlgOpen(), false, '启动失败恢复后不应把已有 eBay 邮件待办自动弹成全屏层');
  await page.waitForFunction(() => document.querySelector('.sp-decide-pill .sp-top-badge')?.textContent === '1', null, { timeout: 5000 });

  // 2. 手动打开「等你定」可见 Diana 发货事项；点右上角 × 关闭只收层不标处理，关窗后再取/重连/同单重投均不复弹
  await page.locator('.sp-decide-pill').click();
  await page.locator('dialog.sp-decide-dialog[open]').waitFor({ state: 'visible', timeout: 5000 });
  const bodyText = await page.locator('dialog.sp-decide-dialog .sp-decide-board').innerText();
  assert.match(bodyText, /Riftbound Diana|12月12日前/, bodyText);
  await page.locator('dialog.sp-decide-dialog button[aria-label="关闭弹层"]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.sp-decide-dialog[open]'), null, { timeout: 5000 });
  await page.waitForTimeout(300);
  assert.deepEqual(mutations, [], '关闭弹层不得调用处理接口');
  assert.equal(await dlgOpen(), false, '关窗触发 refresh 后不得复弹');

  // 模拟同一事件重复投递（同 order_ref 新 message_id）+ 瞬断重连 + 500 恢复
  clearToasts();
  decideStatus = 500;
  sseWrite('resource_changed', { collection: 'song_art' });
  await page.waitForTimeout(300);
  decideStatus = 200;
  decidePayload = { ...decidePayload, mail_todo: [{ ...DIANA_MAIL, id: '1a2444c8deb9b2f6-dup', ids: ['1a2444c8deb9b2f6-dup', '1a2444c8deb9b2f6'] }] };
  for (const res of [...sseClients]) { try { res.end(); } catch { /* ignore */ } sseClients.delete(res); }
  await waitSse();
  sseWrite('space_resync', { seq: 2 });
  await page.waitForTimeout(500);
  assert.equal(await dlgOpen(), false, '重连与同订单重复投递不得复弹全屏层');
  assert.equal((await toastText()).includes('等你定') || (await toastText()).includes('待确认'), false, '同事项重复投递不得重复弹 toast');

  // 3. 真实新邮件待办（不同 order_ref 与 thread_key）：不抢全屏，但应轻提示一次；同组并入补同步旧单也应轻提示一次
  clearToasts();
  decidePayload = {
    ...decidePayload,
    mail_todo: [{ ...DIANA_MAIL, id: '1a24999999999999', ids: ['1a24999999999999', '1a2444c8deb9b2f6'], thread_key: '1a24999999999999', order_ref: '22-99999-88888', action: '新 eBay 订单需在 12 月 14 日前发货' }],
  };
  sseWrite('resource_changed', { collection: 'mail' });
  await page.waitForTimeout(500);
  assert.equal(await dlgOpen(), false, '后台新邮件待办不强弹全屏层');
  assert.equal((await toastText()).includes('有新的事等你定'), true, `真实新邮件待办应轻提示一次，实际 toast=${await toastText()}`);
  clearToasts();
  decidePayload = {
    ...decidePayload,
    mail_todo: [{ ...decidePayload.mail_todo[0], ids: ['1a24999999999999', '1a2444c8deb9b2f6', '1a24000000000001'] }],
  };
  sseWrite('resource_changed', { collection: 'mail' });
  await page.waitForTimeout(500);
  assert.equal(await dlgOpen(), false, '同组并入补同步旧单仍不抢全屏');
  assert.equal((await toastText()).includes('有新的事等你定'), true, `同组并入新成员应轻提示一次，实际 toast=${await toastText()}`);

  // 4. 刚对话后出现真实新提案 ref：只自动弹一次；关窗后不标处理，刷新/重连/重载均不再弹
  await clearToasts();
  await markAsked();
  decidePayload = { ...decidePayload, pending: [PROPOSAL(9101, '要确认的新提案 A')] };
  sseWrite('resource_changed', { collection: 'butler' });
  await page.locator('dialog.sp-decide-dialog[open]').waitFor({ state: 'visible', timeout: 5000 });
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-decide-dialog[open]'), null, { timeout: 5000 });
  assert.deepEqual(mutations, [], '关闭提案弹层不得标处理');

  await page.waitForTimeout(350);
  assert.equal(await dlgOpen(), false, '关窗后再取不得为同一提案复弹');
  sseWrite('space_resync', { seq: 3 });
  await page.waitForTimeout(450);
  assert.equal(await dlgOpen(), false, 'SSE 重连后不得为已关提案复弹');

  // 页面重载 + 启动瞬断恢复：已关提案持久化止重
  decideStatus = 500;
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady === '1', null, { timeout: 15000 });
  await waitSse();
  await page.waitForTimeout(250);
  await markAsked();
  decideStatus = 200;
  sseWrite('space_resync', { seq: 4 });
  await page.waitForTimeout(500);
  assert.equal(await dlgOpen(), false, '页面重载且首拉失败恢复后，已关提案仍不得复弹');

  // 5. 第二个真实新提案 ref：应正常自动弹出一次
  decidePayload = { ...decidePayload, pending: [PROPOSAL(9101, '要确认的新提案 A'), PROPOSAL(9102, '要确认的新提案 B')] };
  sseWrite('resource_changed', { collection: 'butler' });
  await page.locator('dialog.sp-decide-dialog[open]').waitFor({ state: 'visible', timeout: 5000 });
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-decide-dialog[open]'), null, { timeout: 5000 });

  // 6. 对话中寄存（talk 姿态）：新提案 ref 不打断对话，回台面只弹一次；关窗后再重连/回前台不复弹
  await page.evaluate(() => { location.hash = '#/space/talk'; });
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset?.posture === 'talk', null, { timeout: 5000 });
  await markAsked();
  decidePayload = { ...decidePayload, pending: [...decidePayload.pending, PROPOSAL(9103, '对话中提出的新提案 C')] };
  sseWrite('resource_changed', { collection: 'butler' });
  await page.waitForTimeout(450);
  assert.equal(await dlgOpen(), false, '整页对话中不得直接弹全屏层打断');
  await page.evaluate(() => { location.hash = '#/space/desk'; });
  await page.locator('dialog.sp-decide-dialog[open]').waitFor({ state: 'visible', timeout: 5000 });
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-decide-dialog[open]'), null, { timeout: 5000 });
  // 模拟切回前台 + SSE 重连：均不得复弹
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  sseWrite('space_resync', { seq: 5 });
  await page.waitForTimeout(450);
  assert.equal(await dlgOpen(), false, '回前台与重连不得为已关闭的 ref 复弹');

  // 6b. 对话中寄存提案 ref 后切去听歌（非台面）：寄存清空并记看过，随后刷新不得在听歌页补弹全屏（P1-1 回归）
  await page.evaluate(() => { location.hash = '#/space/talk'; });
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset?.posture === 'talk', null, { timeout: 5000 });
  await markAsked();
  decidePayload = { ...decidePayload, pending: [...decidePayload.pending, PROPOSAL(9104, '对话中提出的新提案 D')] };
  sseWrite('resource_changed', { collection: 'butler' });
  await page.waitForTimeout(450);
  await page.evaluate(() => { location.hash = '#/space/music'; });
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset?.posture === 'music', null, { timeout: 5000 });
  await page.waitForTimeout(300);
  assert.equal(await dlgOpen(), false, '切去听歌页不得兑现寄存弹全屏');
  sseWrite('resource_changed', { collection: 'song_art' });
  await page.waitForTimeout(500);
  assert.equal(await dlgOpen(), false, '切去听歌清寄存后，下一次刷新不得在听歌页补弹全屏');

  // 7. 跨标签页共享 localStorage 已看过记录：新开标签页首拉 500 恢复后也不得复弹同一事项
  const page2 = await ctx.newPage();
  page2.on('pageerror', (e) => errors.push(`tab2: ${e}`));
  decideStatus = 500;
  await page2.goto(`http://127.0.0.1:${port}/dedupe.html#/space`, { waitUntil: 'domcontentloaded' });
  await page2.waitForFunction(() => document.documentElement.dataset.spaceReady === '1', null, { timeout: 15000 });
  await page2.evaluate(() => fetch('/api/chat/bubble', { method: 'POST', body: '{}' }).catch(() => null));
  decideStatus = 200;
  sseWrite('space_resync', { seq: 6 });
  await page2.waitForTimeout(500);
  assert.equal(await page2.evaluate(() => Boolean(document.querySelector('dialog.sp-decide-dialog[open]'))), false, '第二标签页启动恢复不得复弹已关闭事项');
  await page2.close();

  assert.deepEqual(mutations, [], '全流程仅关闭弹层，不得有任何服务端标处理写请求');
  assert.deepEqual(errors, [], `pageerror: ${errors.join('; ')}`);
  console.log('OK space_decide_dedupe_browser');
} finally {
  await browser.close();
  server.close();
}
