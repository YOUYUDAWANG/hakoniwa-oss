#!/usr/bin/env node
/**
 * 主对话回归验收（桌面 1280×800 与窄屏 390×844，全空间壳 space-shell + ask.js）：
 * 0. 听歌入口：12-02 01:04 原闲聊回复不挂「去「听歌」看看 ›」；明确打开听歌与结构化入口、hakoniwa:// 深链均保留并可点；
 * 1. 文字发送、流式回包、中文 IME/Safari 229 防误发、连按防重、断网失败保留草稿（跨 sync 与刷新）及重试、切换会话回包不串线；
 * 2. 不透明 RGBA / 真透明 PNG 上传预览、发送、失败反馈、重载可见与虹夏回图原图展示；
 * 3. 通知深链 #/space/talk?thread=202（含冷启动与页内跳转）直达目标会话、未读变动不打断打字、SSE 断流重连不重复消息；
 * 4. 主对话与历史切换草稿隔离、切页返回保留 .ask-viewport 滚动位置与草稿。
 */
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createRequire } from 'node:module';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import zlib from 'node:zlib';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const PY = fs.existsSync(path.join(ROOT, '.venv/bin/python')) ? path.join(ROOT, '.venv/bin/python') : 'python3';

function evalAgentUiCases() {
  const code = `
import json
from hakoniwa import agent_ui
shot_reply = (
    "17:51 发这条消息时，额度查询修复 308b780 还没上线。211 项测试通过、代码推到了 GitHub，"
    "但消息里明确写着还在等审批。到 18:00 有没有上，光凭截图看不出来。\\n\\n"
    "我刚让后台对部署记录，分开查两件事：308b780 当时有没有上线，以及「普通审批转给我」的改动当时有没有生效。"
    "你先不用回「批准」，别拿截图里的旧提示当现在的状态。"
)
real_fleet_reply = "各台主机的心跳和额度条都在机器页里，你可以过去看一眼。"
print(json.dumps({
    "shot_parts": agent_ui.normalize_assistant_mentions(
        [{"type": "text", "text": shot_reply}, {"type": "mention", "page": "fleet", "label": "机器"}],
        had_structured_meta=True,
        user_text="17:51 截图里的额度查询修复上线了吗",
    ),
    "real_fleet_parts": [{"type": "text", "text": real_fleet_reply}] + agent_ui.page_mentions(real_fleet_reply),
}, ensure_ascii=False))
`;
  return JSON.parse(execFileSync(PY, ['-c', code], { cwd: ROOT, encoding: 'utf-8' }));
}
const AGENT_UI_CASES = evalAgentUiCases();

function makePng(w, h, rgba) {
  const crcTable = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
    crcTable[n] = c >>> 0;
  }
  const crc32 = (buf) => {
    let c = 0xffffffff;
    for (let i = 0; i < buf.length; i++) c = crcTable[(c ^ buf[i]) & 0xff] ^ (c >>> 8);
    return (c ^ 0xffffffff) >>> 0;
  };
  const chunk = (type, data) => {
    const t = Buffer.from(type);
    const len = Buffer.alloc(4); len.writeUInt32BE(data.length, 0);
    const body = Buffer.concat([t, data]);
    const crc = Buffer.alloc(4); crc.writeUInt32BE(crc32(body), 0);
    return Buffer.concat([len, body, crc]);
  };
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(w, 0); ihdr.writeUInt32BE(h, 4);
  ihdr[8] = 8; ihdr[9] = 6;
  const raw = Buffer.alloc((w * 4 + 1) * h);
  for (let y = 0; y < h; y++) {
    raw[y * (w * 4 + 1)] = 0;
    for (let x = 0; x < w; x++) {
      const off = y * (w * 4 + 1) + 1 + x * 4;
      raw[off] = rgba[0]; raw[off + 1] = rgba[1]; raw[off + 2] = rgba[2]; raw[off + 3] = rgba[3];
    }
  }
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    chunk('IHDR', ihdr),
    chunk('IDAT', zlib.deflateSync(raw)),
    chunk('IEND', Buffer.alloc(0)),
  ]);
}

const OPAQUE_PNG = makePng(24, 24, [40, 130, 220, 255]);
const ALPHA_PNG = makePng(24, 24, [220, 80, 120, 0]);
const ORIGINAL_REPLY =
  '对，拿掉鼓棒、呆毛和下北泽，也该听得出是我。排练要散架了，我会直接把大家拢回来；可波奇缩起来的时候，我不会非要她当场解释自己怎么了。还有 STARRY，我平时不把姐姐挂在嘴边，但真到了要选往哪儿走的时候，那家店对我有多重要，是藏不住的。\n\n' +
  '我刚才拿听歌来证明自己，恰好就做反了。你在说我哪里不像，我该留在这句话上跟你聊，而不是赶紧掏个道具出来。';

const state = {
  nextMsgId: 500,
  sendCount: 0,
  offlineSend: false,
  slowStreamMs: 0,
  advanceWait: null,
  dropOnceOnMid: new Set(),
  uploadFail: false,
  unreadThreads: 0,
  files: new Map([['nijika-orig-1', { bytes: ALPHA_PNG, mime: 'image/png', name: 'nijika-orig.png' }]]),
  threads: {
    101: {
      thread: { id: 101, title: '虹夏', model: 'slot/default', archived: false, updated_at: '2026-12-02T01:04:00+09:00', preview: '我刚才拿听歌来证明自己', unread: false, pin: 'main' },
      messages: [],
    },
    202: {
      thread: { id: 202, title: '历史话题 · 排练', model: 'slot/default', archived: false, updated_at: '2026-12-01T20:00:00+09:00', preview: '历史消息测试', unread: true, pin: null },
      messages: [
        { id: 201, parent_id: null, role: 'user', speaker: 'user', status: 'done', created_at: '2026-12-01T19:59:00+09:00', parts: [{ type: 'text', text: '历史对话第一句' }] },
        { id: 202, parent_id: 201, role: 'assistant', speaker: 'nijika', status: 'done', created_at: '2026-12-01T20:00:00+09:00', parts: [{ type: 'text', text: '这是 202 号历史会话里的回复。' }] },
      ],
    },
  },
};

function resetThread101() {
  const msgs = [];
  let prev = null;
  for (let i = 0; i < 14; i++) {
    const uid = 10 + i * 2;
    const aid = 11 + i * 2;
    msgs.push({ id: uid, parent_id: prev, role: 'user', speaker: 'user', status: 'done', created_at: '2026-12-01T22:00:00+09:00', parts: [{ type: 'text', text: `第 ${i + 1} 轮历史消息，用于验证切页返回时的滚动位置保持。` }] });
    msgs.push({ id: aid, parent_id: uid, role: 'assistant', speaker: 'nijika', status: 'done', created_at: '2026-12-01T22:01:00+09:00', parts: [{ type: 'text', text: `第 ${i + 1} 轮回复内容，附带足够高度以便滚动。` }] });
    prev = aid;
  }
  msgs.push({ id: 100, parent_id: prev, role: 'user', speaker: 'user', status: 'done', created_at: '2026-12-02T01:03:00+09:00', parts: [{ type: 'text', text: '你刚才拿听歌证明自己反而不像你' }] });
  msgs.push({ id: 101, parent_id: 100, role: 'assistant', speaker: 'nijika', status: 'done', created_at: '2026-12-02T01:04:00+09:00', parts: [{ type: 'text', text: ORIGINAL_REPLY }] });
  msgs.push({ id: 102, parent_id: 101, role: 'user', speaker: 'user', status: 'done', created_at: '2026-12-02T01:05:00+09:00', parts: [{ type: 'text', text: '帮我打开听歌页' }] });
  msgs.push({
    id: 103, parent_id: 102, role: 'assistant', speaker: 'nijika', status: 'done', created_at: '2026-12-02T01:06:00+09:00',
    parts: [
      { type: 'text', text: '好，点下面去听歌；也可以直接看 [日历深链](hakoniwa://space/calendar)。\n\n[查看附件](/api/chat/files/nijika-orig-1) · [站外示例](https://example.com/api/chat/files/sample) · [画桌原图](/api/atelier/images/42/image "原图") · [画桌缩略](/api/atelier/images/42/image?thumb=1) · [其他参数](/api/atelier/images/42/image?x=2)\n\n![虹夏原图](/api/chat/files/nijika-orig-1)' },
      { type: 'mention', page: 'music', label: '听歌' },
      { type: 'mention', page: 'mail', label: '邮箱' },
    ],
  });
  msgs.push({ id: 104, parent_id: 103, role: 'user', speaker: 'user', status: 'done', created_at: '2026-12-02T23:25:00+09:00', parts: [{ type: 'text', text: '17:51 截图里的额度查询修复上线了吗' }] });
  msgs.push({ id: 105, parent_id: 104, role: 'assistant', speaker: 'nijika', status: 'done', created_at: '2026-12-02T23:26:00+09:00', parts: AGENT_UI_CASES.shot_parts });
  msgs.push({ id: 106, parent_id: 105, role: 'user', speaker: 'user', status: 'done', created_at: '2026-12-02T23:27:00+09:00', parts: [{ type: 'text', text: '去哪看各台主机状态' }] });
  msgs.push({ id: 107, parent_id: 106, role: 'assistant', speaker: 'nijika', status: 'done', created_at: '2026-12-02T23:28:00+09:00', parts: AGENT_UI_CASES.real_fleet_parts });
  state.threads[101].messages = msgs;
}
resetThread101();

function shellHtml() {
  return `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>主对话四段回归</title>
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
}

const STATIC = path.join(ROOT, 'hakoniwa/static');
const MIME = { '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png', '.jpg': 'image/jpeg', '.json': 'application/json', '.woff2': 'font/woff2' };
const sse = (res, seq, name, data) => res.write(`id: ${seq}\nevent: ${name}\ndata: ${JSON.stringify(data)}\n\n`);

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  const p = url.pathname;
  if (p === '/shell') { res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' }); res.end(shellHtml()); return; }
  if (p.startsWith('/static/')) {
    const file = path.join(STATIC, p.slice('/static/'.length));
    if (fs.existsSync(file) && fs.statSync(file).isFile()) {
      res.writeHead(200, { 'content-type': MIME[path.extname(file)] || 'application/octet-stream' });
      fs.createReadStream(file).pipe(res); return;
    }
    res.writeHead(404); res.end('not found'); return;
  }
  const sendJson = (obj, status = 200) => { res.writeHead(status, { 'content-type': 'application/json; charset=utf-8' }); res.end(JSON.stringify(obj)); };

  if (p === '/api/chat/models') return sendJson({ models: ['slot/default'], default: 'slot/default', default_meta: { managed: true, resolved_model: 'hermes-nijika', display_name: '默认模型' } });
  if (p === '/api/chat/her') return sendJson({ online: true, ever: true, line: '' });
  if (p === '/api/chat/current') return sendJson({ thread: state.threads[101].thread, spoken_at: '2026-12-01T10:00:00+09:00', fresh: false });
  if (p === '/api/chat/unread') return sendJson({ threads: state.unreadThreads });
  if (p === '/api/chat/threads' && req.method === 'GET') return sendJson({ pinned: [state.threads[101].thread], threads: [state.threads[202].thread], more: false });
  const mThread = p.match(/^\/api\/chat\/threads\/(\d+)$/);
  if (mThread && req.method === 'GET') {
    const entry = state.threads[Number(mThread[1])];
    if (!entry) return sendJson({ error: 'not_found' }, 404);
    if (entry.thread.unread) { entry.thread.unread = false; state.unreadThreads = Math.max(0, state.unreadThreads - 1); }
    return sendJson({ thread: entry.thread, messages: entry.messages, has_more: false, earliest_id: entry.messages[0]?.id ?? null });
  }
  const mSend = p.match(/^\/api\/chat\/threads\/(\d+)\/messages$/);
  if (mSend && req.method === 'POST') {
    const tid = Number(mSend[1]);
    let raw = '';
    req.on('data', (c) => { raw += c; });
    req.on('end', () => {
      state.sendCount += 1;
      if (state.offlineSend) { res.destroy(); return; }
      const body = JSON.parse(raw || '{}');
      const entry = state.threads[tid];
      const uid = state.nextMsgId++;
      const aid = state.nextMsgId++;
      const uParts = [
        ...(body.text ? [{ type: 'text', text: body.text }] : []),
        ...(body.file_ids || []).map((fid) => ({ type: 'image', file_id: fid, name: state.files.get(fid)?.name || 'img.png' })),
      ];
      const uMsg = { id: uid, parent_id: body.parent_id ?? null, role: 'user', speaker: 'user', status: 'done', created_at: new Date().toISOString(), parts: uParts };
      const aMsg = { id: aid, parent_id: uid, role: 'assistant', speaker: 'nijika', model: 'slot/default', status: 'streaming', created_at: new Date().toISOString(), parts: [] };
      const waitTrial = body.text === '合成等待与首条线索' || body.text === '合成首帧确认';
      if (body.text === '合成等待与首条线索') aMsg.created_at = new Date(Date.now() - 31_000).toISOString();
      entry.messages.push(uMsg, aMsg);
      res.writeHead(200, { 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-cache' });
      sse(res, 1, 'start', { thread: entry.thread, user: uMsg, assistant: aMsg });
      const replyText = `收到(${tid})：${body.text || '图片'}`;
      if (waitTrial) {
        sse(res, 2, 'nijika', { message_id: aid, text: '', status: '正在查记录…', steers: [], ops: [],
          ...(body.text === '合成首帧确认' ? {thinking: '合成思考', steps: [{label: '读取编号', ok: true}]} : {steps: []}) });
        state.advanceWait = () => {
          sse(res, 3, 'nijika', { message_id: aid, text: '目录分区待核对。\n\n'.repeat(40) + '第一条线索：两个编号不同。', status: '', steps: [], steers: [], ops: [] });
          state.advanceWait = () => {
            aMsg.status = 'done';
            aMsg.parts = [{ type: 'text', text: '最终结果：两个编号不能合并。' }];
            sse(res, 4, 'done', { message: aMsg });
            res.end();
            state.advanceWait = null;
          };
        };
        return;
      }
      setTimeout(() => {
        if (res.writableEnded) return;
        sse(res, 2, 'nijika', { message_id: aid, text: replyText.slice(0, 6), status: '', steps: [], steers: [], ops: [] });
        if (state.dropOnceOnMid.has('next')) {
          state.dropOnceOnMid.delete('next');
          aMsg.status = 'done';
          aMsg.parts = [{ type: 'text', text: replyText }];
          res.destroy();
          return;
        }
        setTimeout(() => {
          if (res.writableEnded) return;
          aMsg.status = 'done';
          aMsg.parts = [{ type: 'text', text: replyText }];
          sse(res, 3, 'done', { message: aMsg });
          res.end();
        }, Math.max(40, state.slowStreamMs));
      }, 40);
    });
    return;
  }
  const mEvents = p.match(/^\/api\/chat\/messages\/(\d+)\/events$/);
  if (mEvents && req.method === 'GET') {
    const mid = Number(mEvents[1]);
    let found = null;
    for (const t of Object.values(state.threads)) { const m = t.messages.find((x) => x.id === mid); if (m) found = m; }
    res.writeHead(200, { 'content-type': 'text/event-stream; charset=utf-8' });
    if (found) sse(res, 3, 'done', { message: found });
    res.end();
    return;
  }
  if (p === '/api/chat/files' && req.method === 'POST') {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => {
      if (state.uploadFail) return sendJson({ error: 'upload_failed', detail: '上传服务暂时不可用' }, 500);
      const buf = Buffer.concat(chunks);
      const fid = `f-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
      const isAlpha = buf.includes(Buffer.from('alpha.png'));
      const png = isAlpha ? ALPHA_PNG : OPAQUE_PNG;
      const name = isAlpha ? 'alpha.png' : 'shot.png';
      state.files.set(fid, { bytes: png, mime: isAlpha ? 'image/png' : 'image/jpeg', name });
      sendJson({ file: { id: fid, name, mime: isAlpha ? 'image/png' : 'image/jpeg', size: png.length, kind: 'image' } });
    });
    return;
  }
  const mFile = p.match(/^\/api\/chat\/files\/([^/]+)$/);
  if (mFile && req.method === 'GET') {
    const f = state.files.get(decodeURIComponent(mFile[1]));
    if (!f) { res.writeHead(404); res.end('no file'); return; }
    res.writeHead(200, { 'content-type': 'image/png' });
    res.end(f.bytes);
    return;
  }
  if (p === '/api/chat/side') return sendJson({ topics: [], outline: [], memories: [], remembers: [], remembers_total: 0, her: { online: true, ever: true, busy: false, line: '' }, made: [], tasks: [] });
  if (p === '/api/chat/screen') return sendJson({ configured: false, reachable: false, sampled_at: new Date().toISOString() });
  if (p === '/api/space/stream') { res.writeHead(200, { 'content-type': 'text/event-stream; charset=utf-8' }); res.write(': ok\n\n'); return; }
  if (p === '/api/space/desk') return sendJson({ greeting: '早', cards: [], lead: null, handoffs: [], brief: null });
  if (p === '/api/butler/items') return sendJson({ items: [] });
  if (p.startsWith('/api/')) return sendJson({ ok: true, items: [], threads: [], days: [], accounts: [], mailboxes: [], status: {} });
  res.writeHead(404); res.end('not found');
});

await new Promise((r) => server.listen(0, '127.0.0.1', r));
const base = `http://127.0.0.1:${server.address().port}`;
const browser = process.env.WEBKIT_NATIVE
  ? await createRequire(import.meta.url)('playwright').webkit.launch() : await launchChromium();

try {
  for (const vp of [{ name: 'desktop', width: 1280, height: 800 }, { name: 'narrow', width: 390, height: 844 }]) {
    resetThread101();
    state.sendCount = 0; state.offlineSend = false; state.slowStreamMs = 0; state.uploadFail = false; state.unreadThreads = 0; state.advanceWait = null;
    // 独立浏览器环境，只拨客户端时钟。先拦住 POST，再放行同一次发送；不能把本地占位当成已送达。
    const isolated = await browser.newContext({viewport: {width: vp.width, height: vp.height}});
    await isolated.route(url => url.origin !== base, route => route.abort());
    const probe = await isolated.newPage();
    const errors = [];
    probe.on('pageerror', err => errors.push(err.message));
    await probe.clock.install();
    await probe.goto(`${base}/shell#/space/talk?thread=101`, {waitUntil: 'domcontentloaded'});
    await probe.locator('[data-msg-id="101"]').waitFor({timeout: 8000});
    const input = probe.locator('.ask-input');
    const live = probe.locator('.ask-answer[data-status="streaming"]').last();
    const hint = live.locator('.ask-wait-hint');
    const beforePost = state.sendCount;
    let post;
    await probe.route('**/api/chat/threads/101/messages', route => { post = route; }, {times: 1});
    await input.fill('合成首帧确认');
    await input.press('Enter');
    await live.waitFor({timeout: 5000});
    await probe.clock.fastForward(31_000);
    await hint.waitFor({timeout: 3000});
    assert.ok(post);
    assert.equal(state.sendCount, beforePost);
    assert.equal(await live.getAttribute('data-msg-id'), null);
    if (process.env.WAIT_SHOTS) await live.screenshot({path: process.env.WAIT_SHOTS + vp.name + '-unconfirmed.png'});
    const early = await live.innerText();
    assert.doesNotMatch(early, /可以先离开|正在想/);
    assert.match(early, /还没确认送达/);
    await input.fill('合成下一句');
    await post.continue();
    await live.getByText('正在查记录…', {exact: true}).waitFor({timeout: 5000});
    assert.ok(await live.getAttribute('data-msg-id'));
    assert.match(await hint.innerText(), /可以先离开/);
    assert.equal(await input.inputValue(), '合成下一句');
    const connection = offline => probe.evaluate(offline => window.dispatchEvent(
      new CustomEvent('hakoniwa:conn-change', {detail: {offline}})), offline);
    const stale = live.getByText('已确认送达，进度待核对。', {exact: true});
    await connection(true);
    await stale.waitFor({timeout: 3000});
    assert.doesNotMatch(await live.innerText(), /正在思考|正在查记录|还需要一点时间/);
    assert.equal(await live.locator('.is-shimmer').count(), 0);
    await live.getByRole('button', {name: '已收到的步骤'}).click();
    await live.getByText('读取编号', {exact: true}).waitFor({timeout: 3000});
    const checked = probe.waitForResponse(r => r.url().includes('before_id=') && r.url().includes('/threads/101?'));
    await connection(false);
    await checked;
    await probe.clock.runFor(100);
    assert.ok(await stale.isVisible(), '恢复联网、仅确认 streaming 不能复活旧进度');
    assert.equal(await input.inputValue(), '合成下一句');
    state.advanceWait();
    await live.getByText('第一条线索：两个编号不同。', {exact: true}).waitFor({timeout: 5000});
    assert.equal(await stale.count(), 0);
    assert.equal(await hint.count(), 0);
    state.advanceWait();
    await live.waitFor({state: 'hidden', timeout: 5000});
    assert.equal(state.sendCount, beforePost + 1);
    await input.fill('');
    // 一轮 5 秒内答完，另一轮等过 8 秒。检查提示不会跨轮遗留，也不会额外发送。
    for (const delay of [5000, 8500]) {
      await probe.clock.setSystemTime(new Date());
      await input.fill('合成首帧确认');
      await input.press('Enter');
      await live.getByText('正在查记录…', {exact: true}).waitFor({timeout: 5000});
      await probe.clock.fastForward(delay);
      if (delay === 5000) {
        assert.equal(await hint.count(), 0);
      } else {
        await hint.waitFor({timeout: 1500});
        assert.match(await hint.innerText(), /可以先离开/);
        if (process.env.WAIT_SHOTS) await live.screenshot({path: process.env.WAIT_SHOTS + vp.name + '-accepted.png'});
      }
      state.advanceWait();
      state.advanceWait();
      await live.waitFor({state: 'hidden', timeout: 5000});
    }
    assert.equal(state.sendCount, beforePost + 3);
    await isolated.close();
    assert.deepEqual(errors, []);

    resetThread101();
    const ctx = await browser.newContext({ viewport: { width: vp.width, height: vp.height } });
    await ctx.route(url => url.origin !== base, route => route.abort());
    const page = await ctx.newPage();
    const pageErrors = [];
    page.on('pageerror', err => pageErrors.push(err.message));

    const switchThread = async (label) => {
      if (vp.name === 'narrow') {
        await page.locator('button[aria-label="对话列表"], .ask-nav-btn').first().click();
        await page.locator('.ask-drawer .ask-row-main', { hasText: label }).first().click();
      } else {
        await page.locator('.ask-side .ask-row-main', { hasText: label }).first().click();
      }
    };

    // 冷启动通知深链：localStorage 原记 101，从 #/space/talk?thread=202 直接进 202
    await page.addInitScript(() => {
      if (!sessionStorage.getItem('seeded')) {
        localStorage.setItem('hk.ask.thread', '101');
        sessionStorage.setItem('seeded', '1');
      }
    });
    await page.goto(`${base}/shell#/space/talk?thread=202`, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => document.documentElement.dataset.spaceReady === '1' && document.body.innerText.includes('202 号历史会话'), null, { timeout: 10000 });
    assert.ok(!(await page.evaluate(() => location.hash.includes('thread='))), `${vp.name}: cold notify hash should clear ?thread=`);

    // 切回主对话 101
    await switchThread('虹夏');
    await page.waitForFunction(() => document.querySelector('[data-msg-id="101"]'), null, { timeout: 8000 });

    // 0) 原回复无误导听歌/机器入口；mention 绝不自动切页，点合法入口才切页
    assert.deepEqual(await page.locator('[data-msg-id="101"] .ask-op.is-links .ask-link').allTextContents(), [], `${vp.name}: 01:04 原回复不应挂听歌入口`);
    assert.deepEqual(await page.locator('[data-msg-id="105"] .ask-op.is-links .ask-link').allTextContents(), [], `${vp.name}: 23:26 原截图回复不应挂机器入口`);
    const links107 = await page.locator('[data-msg-id="107"] .ask-op.is-links .ask-link').allTextContents();
    assert.deepEqual(links107, ['去「机器」看看 ›'], `${vp.name}: 认真指向机器页应保留去机器入口: ${links107}`);
    assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.dataset.posture), 'talk', `${vp.name}: mention 按钮不得自动切离对话页`);
    await page.locator('[data-msg-id="107"] .ask-op.is-links .ask-link', { hasText: '去「机器」看看 ›' }).click();
    await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.board === 'fleet', null, { timeout: 5000 });
    await page.goBack();
    await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'talk', null, { timeout: 5000 });
    const links103 = await page.locator('[data-msg-id="103"] .ask-op.is-links .ask-link').allTextContents();
    assert.ok(links103.includes('去「听歌」看看 ›'), `${vp.name}: 明确请求应保留听歌入口: ${links103}`);
    await page.locator('[data-msg-id="103"] a, [data-msg-id="103"] button', { hasText: '日历深链' }).first().click();
    await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'calendar', null, { timeout: 5000 });
    await page.goBack();
    await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'talk', null, { timeout: 5000 });

    // 1) 中文 IME 防误发 + 连按防重发
    const ta = page.locator('.ask-input');
    await ta.click();
    await ta.fill('测试输入法');
    const beforeIme = state.sendCount;
    await ta.evaluate((el) => {
      el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', isComposing: true, bubbles: true, cancelable: true }));
      const ev229 = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true });
      Object.defineProperty(ev229, 'keyCode', { value: 229 });
      el.dispatchEvent(ev229);
    });
    await page.waitForTimeout(120);
    assert.equal(state.sendCount, beforeIme, `${vp.name}: IME 回车不得误发`);
    await ta.press('Enter');
    await ta.press('Enter');
    await page.waitForFunction(() => document.body.innerText.includes('收到(101)：测试输入法'), null, { timeout: 5000 });
    assert.equal(state.sendCount, beforeIme + 1, `${vp.name}: 连按回车不得重复发送`);

    // 1.4) 断网失败保留未发消息（跨后台 sync 与切页）+ 持久化兜底草稿 + 重试成功
    state.offlineSend = true;
    await ta.fill('断网必留消息');
    await ta.press('Enter');
    await page.waitForSelector('.ask-answer[data-status="failed"]', { timeout: 5000 });
    state.offlineSend = false;
    // 模拟断网恢复期间服务端来了新旁支消息，并经切页返回触发 sync
    state.threads[101].messages.push({ id: state.nextMsgId++, parent_id: 103, role: 'assistant', speaker: 'nijika', status: 'done', created_at: new Date().toISOString(), parts: [{ type: 'text', text: '后台同步新消息' }] });
    await page.locator('[data-msg-id="103"] .ask-op.is-links .ask-link', { hasText: '去「邮箱」看看 ›' }).click();
    await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'mail', null, { timeout: 5000 });
    await page.goBack();
    await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'talk', null, { timeout: 5000 });
    await page.waitForTimeout(250);
    assert.ok(await page.evaluate(() => document.body.innerText.includes('断网必留消息')), `${vp.name}: 切页 sync 不得抹掉断网失败消息`);

    const prevFailed = await page.locator('.ask-answer[data-status="failed"]').count();
    state.offlineSend = true;
    await ta.fill('断网重试消息');
    await ta.press('Enter');
    await page.waitForFunction((n) => document.querySelectorAll('.ask-answer[data-status="failed"]').length > n, prevFailed, { timeout: 5000 });
    state.offlineSend = false;
    assert.ok((await page.evaluate(() => localStorage.getItem('hk.ask.drafts') || '')).includes('断网重试消息'), `${vp.name}: 断网失败应落盘兜底草稿`);
    await page.locator('.ask-answer[data-status="failed"] .ask-link', { hasText: '重试' }).last().click();
    await page.waitForFunction(() => document.body.innerText.includes('收到(101)：断网重试消息'), null, { timeout: 5000 });

    // 1.5) 切换对话时回包归属不串线
    state.slowStreamMs = 500;
    await ta.fill('跨线程归属测试');
    await ta.press('Enter');
    await page.waitForSelector('.ask-answer[data-status="streaming"]', { timeout: 3000 });
    await switchThread('历史话题');
    await page.waitForFunction(() => document.body.innerText.includes('202 号历史会话'), null, { timeout: 5000 });
    await page.waitForTimeout(700);
    assert.ok(!(await page.evaluate(() => document.body.innerText.includes('收到(101)：跨线程归属测试'))), `${vp.name}: 回包不得串线到 202`);
    await switchThread('虹夏');
    await page.waitForFunction(() => document.body.innerText.includes('收到(101)：跨线程归属测试'), null, { timeout: 5000 });
    state.slowStreamMs = 0;

    // 1.6) 状态不是正文，首条有用内容在本轮结束之前就可见，局部更新不清空输入。
    await ta.fill('合成等待与首条线索');
    await ta.press('Enter');
    const waiting = page.locator('.ask-answer[data-status="streaming"]').last();
    await waiting.getByText('正在查记录…', {exact: true}).waitFor({timeout: 5000});
    await waiting.getByText('这句还需要一点时间。可以先离开，回来在这段对话接着看。', {exact: true}).waitFor({timeout: 5000});
    assert.equal(await waiting.getByText('第一条线索：两个编号不同。').count(), 0);
    const beforeUseful = Date.now();
    assert.equal(typeof state.advanceWait, 'function');
    state.advanceWait();
    // 一大段快照已到时，不能用逐字动画把最后的线索留在屏幕后面。只测本机受控流，不计作模型时延。
    await page.waitForFunction(() => {
      const last = document.querySelector('.ask-answer[data-status="streaming"] .ask-md p:last-child');
      if (last?.textContent !== '第一条线索：两个编号不同。') return false;
      const r = last.getBoundingClientRect();
      return last.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2));
    }, null, {timeout: 5000});
    const usefulMs = Date.now() - beforeUseful;
    assert.ok(usefulMs < 650, vp.name + ': 已到达的快照仍在排队，线索上屏耗时 ' + usefulMs + 'ms');
    assert.equal(await waiting.locator('.ask-wait-hint').count(), 0);
    assert.equal(await page.getByText('最终结果：两个编号不能合并。', {exact: true}).count(), 0);
    await ta.fill('合成草稿：下一句不自动发送');
    state.advanceWait();
    await page.locator('.ask-answer[data-status="done"]').getByText('最终结果：两个编号不能合并。', {exact: true}).waitFor({timeout: 5000});
    assert.equal(await ta.inputValue(), '合成草稿：下一句不自动发送');
    console.log(JSON.stringify({viewport: vp.name, syntheticFirstUsefulAfterReleaseMs: usefulMs}));
    await ta.fill('');
    if (process.env.CHAT_WAIT_ONLY) {
      assert.deepEqual(pageErrors, [], `${vp.name}: 浏览器页面异常`);
      await ctx.close();
      continue;
    }

    // 2) 不透明 RGBA + 透明 PNG 上传预览、发送、失败反馈、虹夏回图展示
    const chooseFiles = async (files) => {
      const [fc] = await Promise.all([
        page.waitForEvent('filechooser', { timeout: 5000 }),
        page.locator('button[aria-label="添加图片或文件"]').click(),
      ]);
      await fc.setFiles(files);
    };
    await chooseFiles([
      { name: 'shot.png', mimeType: 'image/png', buffer: OPAQUE_PNG },
      { name: 'alpha.png', mimeType: 'image/png', buffer: ALPHA_PNG },
    ]);
    await page.waitForFunction(() => document.querySelectorAll('.ask-tray .ask-draft.is-image img').length === 2, null, { timeout: 5000 });
    await ta.fill('附两张图');
    await ta.press('Enter');
    await page.waitForFunction(() => document.body.innerText.includes('收到(101)：附两张图'), null, { timeout: 5000 });
    assert.ok(await page.evaluate(() => {
      const imgs = [...document.querySelectorAll('.ask-said-images img, .ask-answer img')];
      return imgs.length >= 3 && imgs.every((im) => im.complete && im.naturalWidth > 0);
    }), `${vp.name}: 用户上传图与虹夏回图均应正常加载`);

    assert.equal(await page.getByRole('link', {name:'查看附件'}).first().getAttribute('href'), '/api/chat/files/nijika-orig-1?protected=09');
    assert.equal(await page.getByRole('link', {name:'站外示例'}).first().getAttribute('href'), 'https://example.com/api/chat/files/sample');

    assert.equal(await page.getByRole('link', {name:'画桌原图'}).first().getAttribute('href'), '/api/atelier/images/42/image?protected=09');
    assert.equal(await page.getByRole('link', {name:'画桌缩略'}).first().getAttribute('href'), '/api/atelier/images/42/image?thumb=1&protected=09');
    assert.equal(await page.getByRole('link', {name:'其他参数'}).first().getAttribute('href'), '/api/atelier/images/42/image?x=2');

    // 已经画出的缩略图不证明原图仍可访问；重试只读原文件，不重发消息。
    const thumb = page.locator('.ask-said-images .ask-thumb').first();
    const thumbUrl = new URL(await thumb.locator('img').getAttribute('src'), page.url());
    assert.equal(thumbUrl.search, '?protected=09');
    const fid = thumbUrl.pathname.split('/').pop();
    const file = state.files.get(fid);
    const light = page.locator('.ask-lightbox');
    const beforePreview = state.sendCount;
    state.files.delete(fid);
    await thumb.focus(); await page.keyboard.press('Enter');
    await light.getByText(/暂时找不到这张图/).waitFor({timeout: 5000});
    assert.equal(await light.locator('a[download]').count(), 0);
    state.files.set(fid, file);
    await light.getByRole('button', {name: '重试'}).click();
    await light.locator('img').evaluate(img => img.decode());
    assert.equal(await light.locator('a[download]').getAttribute('href'), '/api/chat/files/' + fid);
    await page.keyboard.press('Escape');
    await light.waitFor({state: 'hidden'});
    assert.equal(state.sendCount, beforePreview);

    state.uploadFail = true;
    await chooseFiles([{ name: 'fail.png', mimeType: 'image/png', buffer: OPAQUE_PNG }]);
    await page.waitForSelector('.ask-draft.is-bad', { timeout: 5000 });
    assert.ok(await page.locator('.ask-send').isDisabled(), `${vp.name}: 上传失败应禁发并反馈`);
    await page.locator('.ask-draft.is-bad .ask-draft-x').click();
    state.uploadFail = false;

    // 3) 未读刷新不打断输入；SSE 断流重连不重复消息；页内通知深链直达 202
    await ta.click();
    await ta.fill('正在打字别打断我');
    await page.evaluate(() => window.__hkSimulateUnreadBump?.(1));
    await page.waitForTimeout(200);
    assert.ok(await page.evaluate(() => document.activeElement?.classList.contains('ask-input') && document.querySelector('.ask-input')?.value === '正在打字别打断我'), `${vp.name}: 未读变动不得抢焦点或清草稿`);

    state.dropOnceOnMid.add('next');
    await ta.fill('断流重连测试');
    await ta.press('Enter');
    await page.waitForFunction(() => document.body.innerText.includes('收到(101)：断流重连测试'), null, { timeout: 8000 });
    assert.equal(await page.evaluate(() => [...document.querySelectorAll('.ask-answer')].filter((el) => el.innerText.includes('收到(101)：断流重连测试')).length), 1, `${vp.name}: SSE 重连不得重复渲染消息`);

    // 4) 主对话与历史切换草稿隔离；导航胶囊切页再返回保留滚动位置与草稿
    await ta.fill('主对话专属草稿');
    await switchThread('历史话题');
    await page.waitForFunction(() => document.body.innerText.includes('202 号历史会话'), null, { timeout: 5000 });
    assert.equal(await ta.inputValue(), '', `${vp.name}: 切到历史会话不得带入主对话草稿`);
    await switchThread('虹夏');
    await page.waitForFunction(() => document.querySelector('[data-msg-id="103"]'), null, { timeout: 5000 });
    assert.equal(await ta.inputValue(), '主对话专属草稿', `${vp.name}: 切回主对话应恢复草稿`);

    // 滚动到历史中段，经顶栏切去「听歌」再返回，验证滚动位置与草稿同时保留
    const midScroll = await page.evaluate(() => {
      const vpEl = document.querySelector('.ask-viewport');
      const target = Math.max(120, Math.floor((vpEl.scrollHeight - vpEl.clientHeight) * 0.35));
      vpEl.scrollTop = target;
      return vpEl.scrollTop;
    });
    await page.locator('.sp-posture-tab[data-posture-tab="music"]').click();
    await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'music', null, { timeout: 5000 });
    await page.locator('.sp-posture-tab[data-posture-tab="talk"]').click();
    await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'talk', null, { timeout: 5000 });
    await page.waitForTimeout(200);
    const backState = await page.evaluate(() => ({
      draft: document.querySelector('.ask-input')?.value || '',
      scrollTop: document.querySelector('.ask-viewport')?.scrollTop ?? -1,
    }));
    assert.equal(backState.draft, '主对话专属草稿', `${vp.name}: 切页返回草稿应保留`);
    assert.ok(Math.abs(backState.scrollTop - midScroll) < 60, `${vp.name}: 切页返回应保留滚动位置 (before=${midScroll}, after=${backState.scrollTop})`);

    // 点有效听歌胶囊能切到听歌页
    await page.locator('[data-msg-id="103"] .ask-op.is-links .ask-link', { hasText: '去「听歌」看看 ›' }).click();
    await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'music', null, { timeout: 5000 });
    await page.goBack();
    await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'talk', null, { timeout: 5000 });

    // 2.4) 重载后（即使存在旧旁支消息）最新消息与上传的图片仍正常加载
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => {
      const imgs = [...document.querySelectorAll('.ask-said-images img')];
      return document.documentElement.dataset.spaceReady === '1' && imgs.length >= 2
        && imgs.every(im => im.complete && im.naturalWidth > 0);
    }, null, { timeout: 10000 });

    assert.deepEqual(pageErrors, [], `${vp.name}: 浏览器页面异常`);
    await ctx.close();
  }
  console.log(`ok ask main chat ${process.env.CHAT_WAIT_ONLY ? 'waiting' : 'regressions'} (1280x800 & 390x844)`);
} finally {
  await browser.close();
  server.close();
}
