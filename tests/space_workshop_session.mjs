// 工坊长对话与实时插话（workshop-session.js / workshop-session.css）真实浏览器回归测试
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = fileURLToPath(new URL('..', import.meta.url));
const STATIC = path.join(ROOT, 'hakoniwa', 'static');

const SESSION_FILES = ['workshop-session.js', 'workshop-session-render.js', 'workshop-session-timeline.js'];
const CSS_SRC = fs.readFileSync(path.join(STATIC, 'space', 'workshop-session.css'), 'utf8');

// 1) 静态护栏：无 innerHTML / storage 污染，单文件 <= 3000 行，CSS 无全局裸选择器
for (const fname of SESSION_FILES) {
  const src = fs.readFileSync(path.join(STATIC, 'space', fname), 'utf8');
  assert.doesNotMatch(src, /\binnerHTML\b|\bouterHTML\b|\binsertAdjacentHTML\b|\blocalStorage\b|\bsessionStorage\b|\bindexedDB\b/, `${fname} 不允许危险 DOM/存储 API`);
  const lineCount = src.split('\n').length - 1;
  assert.ok(lineCount <= 3000, `${fname} 行数 ${lineCount} 超过 3000 行规范上限`);
}
const cssLines = CSS_SRC.split('\n').length - 1;
assert.ok(cssLines <= 3000, `workshop-session.css 行数 ${cssLines} 超过 3000 行规范上限`);
const bareRuleLines = CSS_SRC
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .split('\n')
  .map((l) => l.trim())
  .filter((l) => l.endsWith('{') && !l.startsWith('@') && !l.startsWith('.wk-s-') && !l.startsWith('.wk-desk.is-dark .wk-s-') && !/^(?:0%|75%|100%|from|to)\b/.test(l));
assert.deepEqual(bareRuleLines, [], `CSS 不允许全局选择器污染: ${bareRuleLines.join(' | ')}`);

const TYPES = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
};

const HARNESS_HTML = `<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/space/space.css">
<link rel="stylesheet" href="/static/space/workshop-session.css">
<style>
  html, body { margin: 0; height: 100%; font-family: system-ui, sans-serif; }
  .wk-desk {
    display: flex;
    height: 100dvh;
    width: 100%;
    --wk-bg: #ffffff;
    --wk-fg: #202124;
    --wk-muted: #65656c;
    --wk-line: #e9e9eb;
    --wk-hover: rgba(102, 102, 120, 0.075);
    --wk-accent: #2366b6;
    background: var(--wk-bg);
    color: var(--wk-fg);
  }
  .wk-desk.is-dark {
    --wk-bg: #19191b;
    --wk-fg: #e5e5e7;
    --wk-muted: #afafb4;
    --wk-line: #2b2b2f;
    --wk-hover: rgba(136, 136, 155, 0.11);
    --wk-accent: #92c2ff;
  }
  .wk-center, .wk-right {
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
    flex: 1 1 0;
  }
  .wk-right {
    max-width: 430px;
    border-left: 1px solid var(--wk-line);
  }
  .wk-right[hidden] { display: none; }
</style>
<div class="wk-desk" id="desk">
  <section class="wk-center" id="center"></section>
  <aside class="wk-right" id="right" hidden></aside>
</div>
<script type="module">
  import { createWorkshopSession } from '/static/space/workshop-session.js';
  window.__events = { quotes: [], changes: [], natives: [], refreshes: 0 };
  const mk = (readOnly) => createWorkshopSession({
    readOnly,
    onQuote: (p) => window.__events.quotes.push({ readOnly, ...p }),
    onChanges: (p) => window.__events.changes.push({ readOnly, ...p }),
    onNative: (p) => window.__events.natives.push({ readOnly, ...p }),
    onRefresh: () => { window.__events.refreshes += 1; },
  });
  window.__sess = mk(false);
  window.__roSess = mk(true);
  document.getElementById('center').append(window.__sess.root);
  document.getElementById('right').append(window.__roSess.root);
  document.documentElement.dataset.ready = '1';
</script>
</html>`;

// 可编程 mock 服务器状态
const state = {
  detailCalls: [],
  streamCalls: [],
  turnsCalls: [],
  posts: [],
  activeSseRes: null,
  cursorErrorNext: false,
  detailGate: null,
  beforeGate: null,
  sendGate: null,
  sendFailNext: null, // { status, error, code, accepted }
  uploadGate: null,
  uploadSeq: 0,
  truncateStreamMsg: false,
  threads: new Map(),
};

function makeLongMsgs(prefix, count, startIdx = 1) {
  return Array.from({ length: count }, (_, i) => {
    const n = startIdx + i;
    return {
      id: `${prefix}-m${n}`,
      role: n % 2 === 1 ? 'user' : 'assistant',
      text: n % 2 === 1 ? `用户问题 ${n}` : `助手回复 **${n}**\n\n\`\`\`js\nconst step = ${n};\n\`\`\``,
      created_at: `2026-12-14T10:${String(n % 60).padStart(2, '0')}:00Z`,
      run_id: `run-${Math.ceil(n / 2)}`,
      ordinal: n,
    };
  });
}

function seedDefaultThreads() {
  const th1Msgs = makeLongMsgs('t1', 12, 1);
  // 注入 XSS 与附件到 t1-m12
  th1Msgs[11] = {
    id: 't1-m12',
    role: 'assistant',
    text: '排查完成。\n\n<img src=x onerror="window.__xss=1">\n<script>window.__xss=2</script>\n[恶意链接](javascript:alert(1))\n\n```js\nconst ok = true;\n```',
    created_at: '2026-12-14T10:12:00Z',
    run_id: 'run-6',
    ordinal: 12,
    attachments: [
      { id: 'att-img-1', type: 'image', name: 'shot.png', mime_type: 'image/png', size_bytes: 1200 },
      { id: 'att-doc-1', type: 'file', name: 'trace.log', mime_type: 'text/plain', size_bytes: 2048 },
    ],
  };
  state.threads.set('env-mac\0th-1', {
    meta: {
      environment_id: 'env-mac',
      environment_label: 'MacBook',
      thread_id: 'th-1',
      project: '箱庭',
      title: '长对话主会话',
      status: 'running',
      branch: 'feat/kettu-session-1214',
      provider: 'agy',
      provider_label: 'AGY',
      model: 'gemini-4-hydrogen',
      model_options: { effort: 'high' },
      run_count: 6,
      active_run_id: 'run-6',
      active_run_started_at: new Date(Date.now() - 12000).toISOString(),
      latest_run_id: 'run-6',
    },
    messages: th1Msgs,
    activities: [
      { id: 'act-1', run_id: 'run-6', ordinal: 1, type: 'command_execution', status: 'completed', title: '执行 node', detail: '$ node --test\nok', exit_code: 0 },
      { id: 'act-2', run_id: 'run-6', ordinal: 2, type: 'file_change', status: 'running', title: '修改 workshop-session.js', detail: '' },
    ],
    runs: Array.from({ length: 6 }, (_, i) => ({
      id: `run-${i + 1}`,
      ordinal: i + 1,
      status: i === 5 ? 'running' : 'completed',
      created_at: '2026-12-14T10:00:00Z',
      completed_at: i === 5 ? '' : '2026-12-14T10:01:15Z',
    })),
    turns: [{ run_id: 'run-5', turn: 5, file_count: 3, additions: 120, deletions: 14, files_complete: true, files: [] }],
    pending_requests: [],
    queued_messages: [{ run_id: 'q-1', text: '排队中的下一条检查' }],
  });

  // 同 threadId 不同设备 env-wsl
  state.threads.set('env-wsl\0th-1', {
    meta: {
      environment_id: 'env-wsl',
      environment_label: 'WSL',
      thread_id: 'th-1',
      project: '年轮',
      title: 'WSL 同号会话',
      status: 'waiting',
      branch: 'main',
      provider: 'grok',
      provider_label: 'Grok',
      model: 'grok-4',
      run_count: 1,
      active_run_id: '',
      latest_run_id: 'wrun-1',
    },
    messages: [
      { id: 'w-m1', role: 'user', text: 'WSL 提问', created_at: '2026-12-14T10:00:00Z', run_id: 'wrun-1', ordinal: 1 },
      { id: 'w-m2', role: 'assistant', text: '请选择处理方式', created_at: '2026-12-14T10:00:05Z', run_id: 'wrun-1', ordinal: 2 },
    ],
    activities: [],
    runs: [{ id: 'wrun-1', ordinal: 1, status: 'waiting', created_at: '2026-12-14T10:00:00Z', completed_at: '' }],
    turns: [],
    pending_requests: [{
      request_id: 'req-w1',
      request_version: 'ver-1',
      is_approval: false,
      kind: 'user_input',
      prompt: '发送失败后，草稿留在哪里？',
      questions: [{
        id: 'q1',
        question: '发送失败后，草稿留在哪里？',
        option_items: [
          { label: '留在原会话', value: 'keep_here', description: '切回去时恢复原文。' },
          { label: '只提醒我', value: 'remind_only', description: '保留待恢复草稿。' },
        ],
        allow_custom_answer: true,
      }],
    }],
    queued_messages: [],
  });
}
seedDefaultThreads();

function sendSseDetail(res, sessObj, mutateMsgs) {
  if (!res || res.writableEnded) return;
  const msgs = mutateMsgs ? mutateMsgs(sessObj.messages) : sessObj.messages.slice(-60);
  const payload = {
    ok: true,
    meta: sessObj.meta,
    runs: sessObj.runs,
    activities: sessObj.activities,
    pending_requests: sessObj.pending_requests,
    queued_messages: sessObj.queued_messages,
    messages: msgs,
  };
  res.write(`event: detail\ndata: ${JSON.stringify(payload)}\n\n`);
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  const readBody = () => new Promise((resolve) => {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf-8')));
  });

  if (url.pathname === '/') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HARNESS_HTML);
    return;
  }

  if (url.pathname.startsWith('/static/')) {
    const rel = url.pathname.slice('/static/'.length);
    const fp = path.resolve(STATIC, rel);
    if (!fp.startsWith(STATIC) || !fs.existsSync(fp)) {
      res.writeHead(404); res.end(); return;
    }
    res.writeHead(200, { 'content-type': TYPES[path.extname(fp)] || 'application/octet-stream' });
    fs.createReadStream(fp).pipe(res);
    return;
  }

  if (url.pathname === '/api/t3/capabilities') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({
      ok: true,
      environment_id: url.searchParams.get('env') || 'env-mac',
      providers: [{
        id: 'agy',
        label: 'AGY',
        models: [
          {
            id: 'gemini-4-hydrogen',
            label: 'Hydrogen',
            options: [{ id: 'effort', label: '思考档位', values: ['medium', 'high'], default: 'high' }],
          },
          { id: 'gemini-4-argon', label: 'Argon', options: [] },
        ],
      }],
    }));
    return;
  }

  if (url.pathname === '/api/t3/attachments' && req.method === 'POST') {
    await readBody();
    if (state.uploadGate) await state.uploadGate();
    const name = url.searchParams.get('name') || 'file.txt';
    const attId = `att-up-${++state.uploadSeq}`;
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({
      ok: true,
      attachment: { type: 'file', id: attId, name, mimeType: 'text/plain', sizeBytes: 12 },
    }));
    return;
  }

  if (url.pathname.startsWith('/api/t3/attachments/')) {
    // 1x1 PNG bytes
    const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X2ZkAAAAASUVORK5CYII=', 'base64');
    res.writeHead(200, { 'content-type': 'image/png' });
    res.end(png);
    return;
  }

  const mStream = url.pathname.match(/^\/api\/t3\/threads\/([^/]+)\/stream$/);
  if (mStream) {
    const tid = decodeURIComponent(mStream[1]);
    const env = url.searchParams.get('env') || '';
    const key = `${env}\0${tid}`;
    state.streamCalls.push({ env, tid });
    const obj = state.threads.get(key);
    if (!obj) {
      res.writeHead(404, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ error: 't3_stream', detail: '找不到会话' }));
      return;
    }
    res.writeHead(200, {
      'content-type': 'text/event-stream; charset=utf-8',
      'cache-control': 'no-cache',
    });
    state.activeSseRes = res;
    sendSseDetail(res, obj, (msgs) => {
      const slice = msgs.slice(-60);
      if (state.truncateStreamMsg && slice.length) {
        return slice.map((m, i) => (i === slice.length - 1 ? { ...m, text: m.text.slice(0, 8), text_truncated: true } : m));
      }
      return slice;
    });
    req.on('close', () => {
      if (state.activeSseRes === res) state.activeSseRes = null;
    });
    return;
  }

  const mTurns = url.pathname.match(/^\/api\/t3\/threads\/([^/]+)\/turns$/);
  if (mTurns) {
    const tid = decodeURIComponent(mTurns[1]);
    const env = url.searchParams.get('env') || '';
    state.turnsCalls.push({ env, tid });
    const obj = state.threads.get(`${env}\0${tid}`);
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ ok: true, turns: obj?.turns || [] }));
    return;
  }

  const mPost = url.pathname.match(/^\/api\/t3\/threads\/([^/]+)\/(send|respond|interrupt|queue|configure)$/);
  if (mPost && req.method === 'POST') {
    const tid = decodeURIComponent(mPost[1]);
    const action = mPost[2];
    const raw = await readBody();
    const body = raw ? JSON.parse(raw) : {};
    state.posts.push({ tid, action, body });
    if (action === 'send' && state.sendGate) await state.sendGate();
    if (action === 'send' && state.sendFailNext) {
      const fail = state.sendFailNext;
      state.sendFailNext = null;
      res.writeHead(fail.status || 409, { 'content-type': 'application/json' });
      res.end(JSON.stringify({
        error: fail.code || 'run_changed',
        detail: fail.error,
        ...(fail.accepted !== undefined ? { accepted: fail.accepted } : {}),
      }));
      return;
    }
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ ok: true, status: 'accepted' }));
    return;
  }

  const mDetail = url.pathname.match(/^\/api\/t3\/threads\/([^/]+)$/);
  if (mDetail) {
    const tid = decodeURIComponent(mDetail[1]);
    const env = url.searchParams.get('env') || '';
    const before = url.searchParams.get('before') || '';
    const maxMsgs = Number(url.searchParams.get('max_messages') || '60');
    const fullText = url.searchParams.get('full_text') || '';
    const includeDiff = url.searchParams.get('include_diff') || '';
    state.detailCalls.push({ env, tid, before, maxMsgs, fullText, includeDiff });
    if (!before && state.detailGate) await state.detailGate();
    if (before && state.beforeGate) await state.beforeGate(before);

    if (before && state.cursorErrorNext) {
      state.cursorErrorNext = false;
      res.writeHead(400, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ error: 'invalid_cursor', detail: '翻页游标已失效，请重新载入' }));
      return;
    }

    const obj = state.threads.get(`${env}\0${tid}`);
    if (!obj) {
      res.writeHead(404, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ error: 't3_thread', detail: '找不到该会话' }));
      return;
    }

    const all = obj.messages;
    let endIdx = all.length;
    if (before) {
      const idx = all.findIndex((m) => m.id === before);
      if (idx < 0) {
        res.writeHead(400, { 'content-type': 'application/json' });
        res.end(JSON.stringify({ error: 'invalid_cursor', detail: '游标消息不存在' }));
        return;
      }
      endIdx = idx; // exclusive
    }
    const startIdx = Math.max(0, endIdx - maxMsgs);
    const pageMsgs = all.slice(startIdx, endIdx);
    const hasMore = startIdx > 0;
    const nextBefore = hasMore && pageMsgs.length ? pageMsgs[0].id : '';
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({
      ok: true,
      meta: obj.meta,
      runs: obj.runs,
      activities: obj.activities,
      pending_requests: obj.pending_requests,
      queued_messages: obj.queued_messages,
      messages: pageMsgs,
      has_more: hasMore,
      next_before: nextBefore,
    }));
    return;
  }

  res.writeHead(404);
  res.end();
});

await new Promise((r) => server.listen(0, '127.0.0.1', r));
const port = server.address().port;
const baseUrl = `http://127.0.0.1:${port}`;
const browser = await launchChromium();

try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));

  await page.goto(baseUrl, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('html[data-ready="1"]');

  // A) 初始 open：验证契约参数（include_diff=0&full_text=1&max_messages=60），XSS 无执行，类名全 wk-s-
  await page.evaluate(() => {
    window.__sess.open({ envId: 'env-mac', threadId: 'th-1', thread: { title: '长对话主会话', project: '箱庭' }, envLabel: 'MacBook' });
  });
  await page.locator('.wk-s-reply').first().waitFor();
  assert.equal(state.detailCalls[0].env, 'env-mac');
  assert.equal(state.detailCalls[0].tid, 'th-1');
  assert.equal(state.detailCalls[0].includeDiff, '0');
  assert.equal(state.detailCalls[0].fullText, '1');
  assert.equal(state.detailCalls[0].maxMsgs, 60);

  const staticCheck = await page.evaluate(() => {
    const allEls = [...document.querySelectorAll('#center .wk-s-root [class]')];
    const badClasses = allEls.flatMap((el) => [...el.classList]).filter((c) => !c.startsWith('wk-s-'));
    const badLinks = [...document.querySelectorAll('#center .wk-s-root a')].map((a) => a.getAttribute('href') || '').filter((h) => /^javascript:/i.test(h));
    return {
      xss: window.__xss ?? null,
      badClasses,
      badLinks,
      hasNullLiteral: /\b(?:null|undefined)\b/.test(document.querySelector('#center .wk-s-root')?.textContent || ''),
      attImgCount: document.querySelectorAll('#center .wk-s-att-thumb').length,
      attFileCount: document.querySelectorAll('#center .wk-s-att-file').length,
    };
  });
  assert.equal(staticCheck.xss, null, 'XSS 脚本绝不可执行');
  assert.deepEqual(staticCheck.badClasses, [], '所有内部类名必须以 wk-s- 开头');
  assert.deepEqual(staticCheck.badLinks, [], 'javascript: 链接必须被清除');
  assert.equal(staticCheck.hasNullLiteral, false, '界面不得渲染出 null/undefined 字样');
  assert.equal(staticCheck.attImgCount, 1);
  assert.equal(staticCheck.attFileCount, 1);

  // 折叠工具步骤：初开与外层尺寸缩小 80px 时必须保持贴底且不误浮出「最新消息」
  await page.locator('#center [data-wk-msg-id="t1-m12"]').waitFor();
  assert.equal(state.turnsCalls.length, 0, '已退役的 /turns 接口不应再被轮询');
  await page.evaluate(() => { document.getElementById('desk').style.height = 'calc(100dvh - 80px)'; });
  await page.waitForTimeout(80);
  const stuckGap = await page.evaluate(() => {
    const h = document.querySelector('#center .wk-s-history');
    const f = document.querySelector('#center .wk-s-floating');
    return {
      distFromBottom: Math.max(0, h.scrollHeight - h.clientHeight - h.scrollTop),
      floatingHidden: Boolean(f?.hidden),
    };
  });
  assert.ok(stuckGap.distFromBottom <= 2, `容器高度变更后应仍贴底，实际差 ${stuckGap.distFromBottom}px`);
  assert.equal(stuckGap.floatingHidden, true, '初开且处于底部时不得误浮「最新消息」');
  await page.evaluate(() => { document.getElementById('desk').style.height = '100dvh'; });
  await page.waitForTimeout(40);

  // 折叠工具步骤与点看本轮改动（turn: 5）——点击顶部步骤滚去看旧内容时才显示「最新消息」，且高度变更不抢回底部
  await page.locator('.wk-s-thought').first().click();
  await page.locator('.wk-s-step-btn').first().click();
  await page.locator('.wk-s-step-detail').first().waitFor();
  await page.locator('#center .wk-s-floating').waitFor();
  const scrollWhenReadingOld = await page.evaluate(() => document.querySelector('#center .wk-s-history').scrollTop);
  await page.evaluate(() => { document.getElementById('desk').style.height = 'calc(100dvh - 60px)'; });
  await page.waitForTimeout(60);
  const scrollAfterResize = await page.evaluate(() => document.querySelector('#center .wk-s-history').scrollTop);
  assert.ok(Math.abs(scrollAfterResize - scrollWhenReadingOld) <= 5, '看旧内容期间容器变化绝不能抢回底部');
  await page.evaluate(() => { document.getElementById('desk').style.height = '100dvh'; });
  await page.locator('#center .wk-s-floating').click();
  await page.waitForFunction(() => {
    const h = document.querySelector('#center .wk-s-history');
    return h.scrollHeight - h.clientHeight - h.scrollTop <= 2;
  });

  const modelBtnCheck = await page.evaluate(() => {
    const b = document.querySelector('#center .wk-s-model-btn');
    const proj = document.querySelector('#center .wk-s-proj-label');
    return {
      text: b?.textContent?.trim() || '',
      title: b?.getAttribute('title') || '',
      projWhiteSpace: proj ? getComputedStyle(proj).whiteSpace : '',
    };
  });
  assert.match(modelBtnCheck.text, /^Hydrogen(?:\s·\s\S+)?$/, '模型名应紧凑显示 Hydrogen');
  assert.doesNotMatch(modelBtnCheck.text, /gemini-4-/i, '紧凑展示不应保留冗长前缀');
  assert.match(modelBtnCheck.title, /gemini-4-hydrogen/, '模型完整原名应保留在 title');
  assert.equal(modelBtnCheck.projWhiteSpace, 'nowrap', '项目名桌面下也不得折行');

  // 相同对象再次 open：不能重置草稿、历史或重建流
  await page.locator('.wk-s-input').fill('未发出的半句');
  const detailCountBeforeReopen = state.detailCalls.length;
  const streamCountBeforeReopen = state.streamCalls.length;
  await page.evaluate(() => {
    window.__sess.open({ envId: 'env-mac', threadId: 'th-1', thread: { title: '长对话主会话', project: '箱庭' }, envLabel: 'MacBook' });
  });
  assert.equal(await page.locator('.wk-s-input').inputValue(), '未发出的半句');
  assert.equal(state.detailCalls.length, detailCountBeforeReopen);
  assert.equal(state.streamCalls.length, streamCountBeforeReopen);

  // B) 选区引用 quoteSelection() + 问小夏 + 原版入口
  assert.equal(await page.evaluate(() => window.__sess.quoteSelection()), false);
  await page.evaluate(() => {
    const el = document.querySelector('[data-wk-msg-id="t1-m12"] .wk-s-md p');
    const r = document.createRange();
    r.selectNodeContents(el);
    const s = window.getSelection();
    s.removeAllRanges();
    s.addRange(r);
  });
  assert.equal(await page.evaluate(() => window.__sess.quoteSelection()), true);
  assert.deepEqual(await page.evaluate(() => window.__events.quotes.at(-1)), {
    readOnly: false, envId: 'env-mac', threadId: 'th-1', text: '排查完成。',
  });
  await page.locator('.wk-s-ask-xia').click();
  assert.equal((await page.evaluate(() => window.__events.quotes.length)), 2);
  await page.locator('.wk-s-native-btn').click();
  assert.deepEqual(await page.evaluate(() => window.__events.natives.at(-1)), {
    readOnly: false, envId: 'env-mac', threadId: 'th-1',
  });
  await page.evaluate(() => window.getSelection().removeAllRanges());

  // C) 草稿隔离（同 threadId 不同设备 env-wsl vs env-mac）+ 切回定位 + 上传不串台
  let releaseUpload;
  state.uploadGate = () => new Promise((r) => { releaseUpload = r; });
  await page.locator('#center input[type="file"]').setInputFiles({
    name: 'mac-slow.txt', mimeType: 'text/plain', buffer: Buffer.from('hello'),
  });
  await page.locator('.wk-s-att-chip', { hasText: 'mac-slow.txt' }).waitFor();

  await page.evaluate(() => {
    window.__sess.open({ envId: 'env-wsl', threadId: 'th-1', thread: { title: 'WSL 同号会话', project: '年轮' }, envLabel: 'WSL' });
  });
  await page.locator('.wk-s-request').waitFor();
  assert.equal(await page.locator('.wk-s-input').inputValue(), '', '切到 WSL 同号会话必须是独立空草稿');
  assert.equal(await page.locator('.wk-s-att-chip', { hasText: 'mac-slow.txt' }).count(), 0);
  // 此时 Mac 的异步上传完成：绝不能混入 WSL
  releaseUpload();
  state.uploadGate = null;
  await page.waitForTimeout(60);
  assert.equal(await page.locator('.wk-s-att-chip', { hasText: 'mac-slow.txt' }).count(), 0);

  // WSL 回答与普通补充草稿分离：点「自己写」写答案，Esc 回到普通草稿，选项提交 /respond
  await page.locator('.wk-s-input').fill('WSL 补充备注');
  await page.getByRole('button', { name: '自己写' }).click();
  await page.locator('.wk-s-info-chip.wk-s-is-answer').waitFor();
  assert.equal(await page.locator('.wk-s-input').inputValue(), '');
  await page.locator('.wk-s-input').fill('自定义答复内容');
  await page.locator('.wk-s-input').press('Escape');
  assert.equal(await page.locator('.wk-s-input').inputValue(), 'WSL 补充备注');
  await page.locator('.wk-s-answer').first().click();
  await page.waitForFunction(() => true);
  assert.deepEqual(state.posts.at(-1), {
    tid: 'th-1',
    action: 'respond',
    body: { environment_id: 'env-wsl', request_id: 'req-w1', request_version: 'ver-1', answers: { q1: 'keep_here' } },
  });

  // 切回 Mac，验证草稿和上传完毕的附件完整恢复
  await page.evaluate(() => {
    window.__sess.open({ envId: 'env-mac', threadId: 'th-1', thread: { title: '长对话主会话', project: '箱庭' }, envLabel: 'MacBook' });
  });
  await page.locator('.wk-s-att-chip', { hasText: 'mac-slow.txt' }).waitFor();
  assert.equal(await page.locator('.wk-s-input').inputValue(), '未发出的半句');
  await page.locator('.wk-s-att-rm').click();

  // D) 发送绑定 run_id + 立即插话/排队分离 + 晚到失败不覆盖新稿且不改投 + 停止确认
  let releaseSend;
  state.sendGate = () => new Promise((r) => { releaseSend = r; });
  state.sendFailNext = { status: 409, code: 'run_changed', error: '当前轮次刚结束，未改投' };
  await page.locator('.wk-s-intent-btn', { hasText: '立即插话' }).click();
  await page.locator('.wk-s-send').click();
  // 发送途中用户改输入了新草稿
  await page.locator('.wk-s-input').fill('这是发送期间新写的稿子');
  releaseSend();
  state.sendGate = null;
  await page.locator('.wk-s-fail-chip').waitFor();
  assert.equal(await page.locator('.wk-s-input').inputValue(), '这是发送期间新写的稿子', '晚到失败不得覆盖用户新输入');
  assert.equal(state.posts.filter((p) => p.action === 'send').length, 1, '失败后绝不自动改投为 queue 或 auto');
  assert.equal(state.posts.at(-1).body.mode, 'steer');
  assert.equal(state.posts.at(-1).body.active_run_id, 'run-6');
  await page.locator('.wk-s-fail-chip .wk-s-link-btn', { hasText: '恢复原稿' }).click();
  assert.equal(await page.locator('.wk-s-input').inputValue(), '未发出的半句');

  // 排队模式发送验证
  await page.locator('.wk-s-intent-btn', { hasText: '排队' }).click();
  await page.locator('.wk-s-send').click();
  await page.waitForTimeout(40);
  assert.equal(state.posts.at(-1).body.mode, 'queue');

  // 排队消息立即插话 & 停止确认
  await page.locator('.wk-s-queued-acts .wk-s-link-btn', { hasText: '立即插话' }).click();
  await page.waitForTimeout(40);
  assert.equal(state.posts.at(-1).action, 'queue');
  assert.equal(state.posts.at(-1).body.action, 'promote_to_steer');

  await page.locator('.wk-s-stop-btn').click();
  await page.locator('.wk-s-confirm-pop').waitFor();
  await page.getByRole('button', { name: '确认停止' }).click();
  await page.waitForTimeout(40);
  assert.equal(state.posts.at(-1).action, 'interrupt');
  assert.equal(state.posts.at(-1).body.active_run_id, 'run-6');

  // IME 组字 Enter 不提交
  const beforeImePosts = state.posts.length;
  await page.locator('.wk-s-input').fill('にほんご');
  await page.evaluate(() => {
    const ta = document.querySelector('.wk-s-input');
    ta.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', isComposing: true, bubbles: true }));
  });
  assert.equal(state.posts.length, beforeImePosts);
  await page.locator('.wk-s-input').fill('');

  // E) 长历史（150 条）自动翻页 + 游标失效恢复 + 实时增量保留节点 + truncated 回补 + 停读防抢 + 断线补缺
  const longMsgs = makeLongMsgs('long', 150, 1);
  state.threads.set('env-mac\0th-long', {
    meta: {
      environment_id: 'env-mac',
      environment_label: 'MacBook',
      thread_id: 'th-long',
      project: '箱庭',
      title: '超长会话',
      status: 'running',
      branch: 'feat/long',
      provider: 'agy',
      model: 'gemini-4-hydrogen',
      run_count: 75,
      active_run_id: 'run-75',
      latest_run_id: 'run-75',
    },
    messages: longMsgs,
    activities: [
      { id: 'la-1', run_id: 'run-46', type: 'command_execution', title: '前页工具卡 1', status: 'completed' },
      { id: 'la-2', run_id: 'run-45', type: 'file_change', title: '前页工具卡 2', status: 'completed' },
    ],
    runs: [],
    turns: [],
    pending_requests: [],
    queued_messages: [],
  });
  state.detailCalls.length = 0;
  await page.evaluate(() => {
    window.__sess.open({ envId: 'env-mac', threadId: 'th-long', thread: { title: '超长会话', project: '箱庭' }, envLabel: 'MacBook' });
  });
  await page.locator('[data-wk-msg-id="long-m150"]').waitFor();
  await page.locator('.wk-s-older-btn').waitFor();
  assert.equal(await page.locator('#center [data-wk-msg-id]').count(), 60);

  // 先测试游标失效：滚到顶部触发自动翻页并报错，但已有 60 条记录不受损
  state.cursorErrorNext = true;
  await page.evaluate(() => {
    const h = document.querySelector('#center .wk-s-history');
    h.scrollTop = 0;
    h.dispatchEvent(new Event('scroll'));
  });
  await page.locator('.wk-s-older-err').waitFor();
  assert.equal(await page.locator('#center [data-wk-msg-id]').count(), 60);

  // 滚到让首个可视节点定位在约 y=5（模拟 auditanchor 现场），再点重试前插第 2 页：验证不会再误落入 scrollHeight 回退偏移
  const anchorTopBeforePrepend = await page.evaluate(() => {
    const h = document.querySelector('#center .wk-s-history');
    h.scrollTop = 48;
    const hr = h.getBoundingClientRect();
    const first = [...document.querySelectorAll('#center [data-wk-msg-id]')].find((n) => n.getBoundingClientRect().bottom > hr.top + 1);
    window.__prependAnchorId = first.dataset.wkMsgId;
    return first.getBoundingClientRect().top;
  });
  await page.evaluate(() => {
    document.querySelector('.wk-s-older-err .wk-s-link-btn')?.click();
  });
  await page.locator('[data-wk-msg-id="long-m31"]').waitFor();
  assert.equal(await page.locator('#center [data-wk-msg-id]').count(), 120);
  const anchorTopAfterPrepend = await page.evaluate(() => {
    const el = document.querySelector(`#center [data-wk-msg-id="${window.__prependAnchorId}"]`);
    return el ? el.getBoundingClientRect().top : -9999;
  });
  assert.ok(Math.abs(anchorTopAfterPrepend - anchorTopBeforePrepend) <= 3,
    `前翻插页后阅读锚点必须原地不动（偏差 ${anchorTopAfterPrepend - anchorTopBeforePrepend}px）`);
  // 继续滚到靠近顶部 (scrollTop=55) 触发自动前翻第 3 页（long-m1..30），验证夹杂工具步骤卡与 overflow-anchor 时不落入 scrollHeight 回退
  const page3Before = await page.evaluate(() => {
    const h = document.querySelector('#center .wk-s-history');
    h.scrollTop = 55;
    const hr = h.getBoundingClientRect();
    const first = [...document.querySelectorAll('#center [data-wk-msg-id]')].find((n) => n.getBoundingClientRect().bottom > hr.top + 1);
    window.__prependP3Id = first.dataset.wkMsgId;
    const top = first.getBoundingClientRect().top;
    h.dispatchEvent(new Event('scroll'));
    return top;
  });
  await page.locator('[data-wk-msg-id="long-m1"]').waitFor();
  const page3After = await page.evaluate(() => {
    const el = document.querySelector(`#center [data-wk-msg-id="${window.__prependP3Id}"]`);
    return el ? el.getBoundingClientRect().top : -9999;
  });
  assert.ok(Math.abs(page3After - page3Before) <= 3,
    `自动前翻加载更早一页后阅读锚点应保持不动（偏差 ${page3After - page3Before}px）`);
  const beforeScroll = await page.evaluate(() => {
    const h = document.querySelector('#center .wk-s-history');
    // 滚到中间位置，记录当前首条可见节点引用以验证增量更新保留节点且不抢滚
    const anchor = document.querySelector('[data-wk-msg-id="long-m80"]');
    anchor.scrollIntoView({ block: 'start' });
    window.__keepNode = document.querySelector('[data-wk-msg-id="long-m80"]');
    return h.scrollTop;
  });
  await page.locator('#center .wk-s-floating').waitFor();

  // 停读期间 SSE 推新消息 + text_truncated:true -> 自动用详情补全，同时保留已翻页的 long-m31 并且 scrollTop 不跳到底部！
  const longSess = state.threads.get('env-mac\0th-long');
  longSess.messages.push({
    id: 'long-m151',
    role: 'assistant',
    text: '这是完整的一百五十一号长回复正文，内容足够长用于验证流截断回补机制正常工作。',
    created_at: '2026-12-14T11:00:00Z',
    run_id: 'run-76',
    ordinal: 151,
  });
  sendSseDetail(state.activeSseRes, longSess, (msgs) => {
    const slice = msgs.slice(-60);
    return slice.map((m, i) => (i === slice.length - 1 ? { ...m, text: '这是完整的', text_truncated: true } : m));
  });
  await page.waitForFunction(() => document.querySelector('[data-wk-msg-id="long-m151"]')?.textContent?.includes('正常工作'));
  const checkAfterLive = await page.evaluate(() => ({
    count: document.querySelectorAll('#center [data-wk-msg-id]').length,
    sameNode: window.__keepNode === document.querySelector('[data-wk-msg-id="long-m80"]'),
    scrollTop: document.querySelector('#center .wk-s-history').scrollTop,
    hasOlder: Boolean(document.querySelector('[data-wk-msg-id="long-m1"]')),
    floatingText: document.querySelector('#center .wk-s-floating')?.textContent || '',
  }));
  assert.equal(checkAfterLive.count, 151, '增量推送不得丢弃已加载的更早历史');
  assert.equal(checkAfterLive.sameNode, true, '未变化的消息必须保留原 DOM 节点');
  assert.ok(Math.abs(checkAfterLive.scrollTop - beforeScroll) < 30, '停读期间不得抢回底部');
  assert.equal(checkAfterLive.hasOlder, true);
  assert.match(checkAfterLive.floatingText, /新进展/);

  // 切到别的会话再切回，定位应保持在阅读位置而非跳到底部
  await page.evaluate(() => {
    window.__sess.open({ envId: 'env-wsl', threadId: 'th-1', thread: { title: 'WSL 同号会话', project: '年轮' }, envLabel: 'WSL' });
  });
  await page.locator('#center .wk-s-request').waitFor();
  await page.evaluate(() => {
    window.__sess.open({ envId: 'env-mac', threadId: 'th-long', thread: { title: '超长会话', project: '箱庭' }, envLabel: 'MacBook' });
  });
  await page.locator('[data-wk-msg-id="long-m80"]').waitFor();
  const restoredScroll = await page.evaluate(() => document.querySelector('#center .wk-s-history').scrollTop);
  assert.ok(Math.abs(restoredScroll - beforeScroll) < 80, '切回同一会话应恢复原来的阅读位置');

  // 断线补缺（hide -> 服务端新增 65 条跨过单页窗口 -> open 恢复并自动用 before 桥接缺口）
  await page.evaluate(() => window.__sess.hide());
  const gapMsgs = makeLongMsgs('long', 65, 152);
  longSess.messages.push(...gapMsgs);
  await page.evaluate(() => {
    window.__sess.open({ envId: 'env-mac', threadId: 'th-long', thread: { title: '超长会话', project: '箱庭' }, envLabel: 'MacBook' });
  });
  await page.locator('[data-wk-msg-id="long-m216"]').waitFor();
  await page.locator('[data-wk-msg-id="long-m152"]').waitFor();
  // 点「新进展」返回最新
  await page.locator('#center .wk-s-floating').click();
  await page.waitForFunction(() => {
    const h = document.querySelector('#center .wk-s-history');
    return h.scrollHeight - h.clientHeight - h.scrollTop < 20;
  });

  // 选区防抢：在最新消息中选中文本时，新流式增量不得抢滚动条也不得摧毁选区节点
  await page.evaluate(() => {
    const el = document.querySelector('[data-wk-msg-id="long-m216"] .wk-s-md p');
    window.__selNode = el;
    const r = document.createRange();
    r.selectNodeContents(el);
    const s = window.getSelection();
    s.removeAllRanges();
    s.addRange(r);
    document.dispatchEvent(new Event('selectionchange'));
  });
  longSess.messages[longSess.messages.length - 1] = {
    ...longSess.messages[longSess.messages.length - 1],
    text: longSess.messages[longSess.messages.length - 1].text + '\n\n追加流式内容。',
  };
  sendSseDetail(state.activeSseRes, longSess);
  await page.waitForTimeout(80);
  const selCheck = await page.evaluate(() => ({
    sameSelNode: window.__selNode.isConnected && document.querySelector('[data-wk-msg-id="long-m216"] .wk-s-md p') === window.__selNode,
    hasSelection: !window.getSelection().isCollapsed,
  }));
  assert.equal(selCheck.sameSelNode, true, '选区中的流式节点必须暂缓替换以保护选区');
  assert.equal(selCheck.hasSelection, true);
  await page.evaluate(() => {
    window.getSelection().removeAllRanges();
    document.dispatchEvent(new Event('selectionchange'));
  });
  await page.waitForFunction(() => document.querySelector('[data-wk-msg-id="long-m216"]')?.textContent?.includes('追加流式内容'));

  // 审批请求（is_approval:true）与 requires_full_form:true 回退原版
  state.threads.set('env-mac\0th-app', {
    meta: {
      environment_id: 'env-mac', environment_label: 'MacBook', thread_id: 'th-app',
      project: '箱庭', title: '审批测试', status: 'waiting', branch: 'main',
      provider: 'agy', model: 'gemini-4-hydrogen', run_count: 1, latest_run_id: 'r-app',
    },
    messages: [{ id: 'app-m1', role: 'user', text: '执行清理', created_at: '2026-12-14T10:00:00Z', run_id: 'r-app', ordinal: 1 }],
    activities: [],
    runs: [],
    turns: [],
    pending_requests: [{
      request_id: 'req-app-1', request_version: 'va1', is_approval: true, kind: 'command_approval',
      title: '批准执行命令', prompt: '运行 rm -rf dist/', detail: '命令: rm -rf dist/',
      decisions: [{ decision: 'accept', label: '批准继续' }, { decision: 'decline', label: '拒绝' }],
    }],
    queued_messages: [],
  });
  await page.evaluate(() => {
    window.__sess.open({ envId: 'env-mac', threadId: 'th-app', thread: { title: '审批测试', project: '箱庭' }, envLabel: 'MacBook' });
  });
  await page.getByRole('button', { name: '批准继续' }).click();
  await page.waitForTimeout(40);
  assert.deepEqual(state.posts.at(-1), {
    tid: 'th-app',
    action: 'respond',
    body: { environment_id: 'env-mac', request_id: 'req-app-1', request_version: 'va1', decision: 'accept' },
  });

  state.threads.set('env-mac\0th-full', {
    meta: {
      environment_id: 'env-mac', environment_label: 'MacBook', thread_id: 'th-full',
      project: '箱庭', title: '完整表单测试', status: 'waiting', branch: 'main',
      provider: 'agy', model: 'gemini-4-hydrogen', run_count: 1, latest_run_id: 'r-full',
    },
    messages: [{ id: 'full-m1', role: 'user', text: '表单', created_at: '2026-12-14T10:00:00Z', run_id: 'r-full', ordinal: 1 }],
    activities: [],
    runs: [],
    turns: [],
    pending_requests: [{
      request_id: 'req-full-1', request_version: 'vf1', is_approval: false, kind: 'user_input',
      prompt: '请选择', questions: [{ id: 'qf', question: '请选择', requires_full_form: true, option_items: [] }],
    }],
    queued_messages: [],
  });
  await page.evaluate(() => {
    window.__sess.open({ envId: 'env-mac', threadId: 'th-full', thread: { title: '完整表单测试', project: '箱庭' }, envLabel: 'MacBook' });
  });
  await page.getByRole('button', { name: '打开原版' }).click();
  assert.deepEqual(await page.evaluate(() => window.__events.natives.at(-1)), {
    readOnly: false, envId: 'env-mac', threadId: 'th-full',
  });

  // 切回 th-1 验证模型切换 popover
  await page.evaluate(() => {
    window.__sess.open({ envId: 'env-mac', threadId: 'th-1', thread: { title: '长对话主会话', project: '箱庭' }, envLabel: 'MacBook' });
  });
  await page.locator('#center .wk-s-model-btn').waitFor();

  // F) 右侧 readOnly 第二个实例：绝不显示输入器/审批/写按钮，且 quoteSelection 正常
  await page.evaluate(() => {
    document.getElementById('right').hidden = false;
    window.__roSess.open({ envId: 'env-wsl', threadId: 'th-1', thread: { title: 'WSL 同号会话', project: '年轮' }, envLabel: 'WSL' });
  });
  await page.locator('#right .wk-s-request.wk-s-is-readonly').waitFor();
  const roInfo = await page.evaluate(() => ({
    inputs: document.querySelectorAll('#right textarea, #right input').length,
    sendBtns: document.querySelectorAll('#right .wk-s-send, #right .wk-s-stop-btn, #right .wk-s-btn-yes').length,
  }));
  assert.equal(roInfo.inputs, 0, 'readOnly 实例不得渲染输入控件');
  assert.equal(roInfo.sendBtns, 0, 'readOnly 实例不得渲染写操作按钮');

  // G) 模型切换 popover
  await page.locator('#center .wk-s-model-btn').click();
  await page.locator('.wk-s-model-pop').waitFor();
  await page.locator('.wk-s-pop-item', { hasText: 'Argon' }).click();
  await page.waitForTimeout(40);
  assert.equal(state.posts.at(-1).action, 'configure');
  assert.equal(state.posts.at(-1).body.model, 'gemini-4-argon');

  // J) 阻断问题完整可复现回归：首次编辑绑定/防自动改投/不确定送达/附件保留/不留已成功稿/不串提示/停止原轮严格绑定
  // J1) r1 运行时写「这句话只给第一轮」，SSE 来 completed，按 Enter 绝不发送且原稿仍在；清空后写新稿可正常发
  state.threads.set('env-mac\0th-drift', {
    meta: {
      environment_id: 'env-mac', environment_label: 'MacBook', thread_id: 'th-drift',
      project: '箱庭', title: '目标漂移验证', status: 'running', branch: 'feat/drift',
      provider: 'agy', model: 'gemini-4-hydrogen', run_count: 1, active_run_id: 'r1', latest_run_id: 'r1',
    },
    messages: [{ id: 'dr-m1', role: 'user', text: '开始第一轮', created_at: '2026-12-14T12:00:00Z', run_id: 'r1', ordinal: 1 }],
    activities: [],
    runs: [{ id: 'r1', turn: 1, started_at: '2026-12-14T12:00:00Z' }],
    turns: [],
    pending_requests: [],
    queued_messages: [],
  });
  await page.evaluate(() => {
    window.__sess.open({ envId: 'env-mac', threadId: 'th-drift', thread: { title: '目标漂移验证', project: '箱庭' }, envLabel: 'MacBook' });
  });
  await page.locator('[data-wk-msg-id="dr-m1"]').waitFor();
  await page.locator('#center .wk-s-input').fill('这句话只给第一轮');
  const driftThread = state.threads.get('env-mac\0th-drift');
  driftThread.meta = { ...driftThread.meta, status: 'completed', active_run_id: '', latest_run_id: 'r1' };
  sendSseDetail(state.activeSseRes, driftThread);
  await page.locator('#center .wk-s-drift-chip').waitFor();
  const postsBeforeEnter = state.posts.length;
  await page.locator('#center .wk-s-input').press('Enter');
  await page.waitForTimeout(50);
  assert.equal(state.posts.length, postsBeforeEnter, 'r1 结束后按 Enter 绝不能自动按 mode:auto 发出去');
  assert.equal(await page.locator('#center .wk-s-input').inputValue(), '这句话只给第一轮', '原稿必须完好保留');
  assert.equal(await page.locator('#center .wk-s-send').isDisabled(), true, '未确认前发送按钮应禁用');

  // 删除清空重新写新稿可正常发出
  await page.locator('#center .wk-s-input').fill('');
  await page.locator('#center .wk-s-drift-chip').waitFor({ state: 'detached' });
  await page.locator('#center .wk-s-input').fill('清空后的新消息');
  await page.locator('#center .wk-s-input').press('Enter');
  await page.waitForTimeout(50);
  assert.equal(state.posts.length, postsBeforeEnter + 1);
  assert.equal(state.posts.at(-1).action, 'send');
  assert.equal(state.posts.at(-1).body.mode, 'auto');
  assert.equal(state.posts.at(-1).body.message, '清空后的新消息');

  // J2) 仅添加附件（空文字）也在首次编辑固定 r1；换到 r2 时绝不自动改投，点确认切换仅重绑不直接发，再次按 Enter 才发给 r2
  driftThread.meta = { ...driftThread.meta, status: 'running', active_run_id: 'r1', latest_run_id: 'r1' };
  sendSseDetail(state.activeSseRes, driftThread);
  await page.locator('#center .wk-s-stop-btn').waitFor();
  await page.locator('#center input[type="file"]').setInputFiles({
    name: 'only-r1.txt', mimeType: 'text/plain', buffer: Buffer.from('r1-att'),
  });
  await page.locator('#center .wk-s-att-chip', { hasText: 'only-r1.txt' }).waitFor();
  driftThread.meta = { ...driftThread.meta, status: 'running', active_run_id: 'r2', latest_run_id: 'r2' };
  sendSseDetail(state.activeSseRes, driftThread);
  await page.locator('#center .wk-s-drift-chip').waitFor();
  const postsBeforeAttEnter = state.posts.length;
  await page.locator('#center .wk-s-input').press('Enter');
  await page.waitForTimeout(40);
  assert.equal(state.posts.length, postsBeforeAttEnter, '纯附件稿切到 r2 后未确认前不得发送');
  await page.locator('#center .wk-s-drift-chip .wk-s-link-btn', { hasText: '确认切到当前轮插话' }).click();
  assert.equal(state.posts.length, postsBeforeAttEnter, '点击确认切换目标仅重绑，不可直接发请求');
  await page.locator('#center .wk-s-input').press('Enter');
  await page.waitForTimeout(40);
  assert.equal(state.posts.length, postsBeforeAttEnter + 1);
  assert.equal(state.posts.at(-1).body.active_run_id, 'r2');

  // J3) 待答同 request_id 不同 request_version：原答复草稿保留且绝不自动改投新版，明确确认改答新版前不发送
  driftThread.meta = { ...driftThread.meta, status: 'waiting', active_run_id: '' };
  driftThread.pending_requests = [{
    request_id: 'req-same-id', request_version: 'v1', is_approval: false, kind: 'user_input',
    prompt: '第一步确认', questions: [{ id: 'q_step', question: '请选择方式 (v1)', option_items: [{ label: '方式 A', value: 'A' }] }],
  }];
  sendSseDetail(state.activeSseRes, driftThread);
  await page.getByRole('button', { name: '自己写' }).click();
  await page.locator('#center .wk-s-input').fill('只给 v1 的答复');
  driftThread.pending_requests = [{
    request_id: 'req-same-id', request_version: 'v2', is_approval: false, kind: 'user_input',
    prompt: '第二步已改题', questions: [{ id: 'q_step', question: '请选择方式 (v2)', option_items: [{ label: '方式 B', value: 'B' }] }],
  }];
  sendSseDetail(state.activeSseRes, driftThread);
  await page.locator('#center .wk-s-fail-chip.wk-s-is-warn').waitFor();
  const postsBeforeV2 = state.posts.length;
  await page.locator('#center .wk-s-input').press('Enter');
  await page.waitForTimeout(40);
  assert.equal(state.posts.length, postsBeforeV2, '同 id 换版本后按 Enter 不得自动提交给 v2');
  assert.equal(await page.locator('#center .wk-s-input').inputValue(), '只给 v1 的答复');
  await page.locator('#center .wk-s-fail-chip .wk-s-link-btn', { hasText: '确认改答新版' }).click();
  assert.equal(state.posts.length, postsBeforeV2, '点击确认改答新版不直接提交');
  await page.locator('#center .wk-s-input').press('Enter');
  await page.waitForTimeout(40);
  assert.deepEqual(state.posts.at(-1), {
    tid: 'th-drift',
    action: 'respond',
    body: { environment_id: 'env-mac', request_id: 'req-same-id', request_version: 'v2', answers: { q_step: '只给 v1 的答复' } },
  });
  driftThread.pending_requests = [];
  driftThread.meta = { ...driftThread.meta, status: 'idle', active_run_id: '', latest_run_id: 'r2' };
  sendSseDetail(state.activeSseRes, driftThread);

  // J4) 初读未完成时开始起草：初读结束前后确认前绝不自动发送
  state.threads.set('env-mac\0th-cold', {
    meta: {
      environment_id: 'env-mac', environment_label: 'MacBook', thread_id: 'th-cold',
      project: '箱庭', title: '冷启动会话', status: 'idle', branch: 'main',
      provider: 'agy', model: 'gemini-4-hydrogen', run_count: 1, latest_run_id: 'r-cold',
    },
    messages: [{ id: 'cold-m1', role: 'assistant', text: '历史首条', created_at: '2026-12-14T12:00:00Z', ordinal: 1 }],
    activities: [],
    runs: [],
    turns: [],
    pending_requests: [],
    queued_messages: [],
  });
  let releaseColdDetail;
  state.detailGate = () => new Promise((r) => { releaseColdDetail = r; });
  await page.evaluate(() => {
    window.__sess.open({ envId: 'env-mac', threadId: 'th-cold', thread: { title: '冷启动会话', project: '箱庭', status: 'idle' }, envLabel: 'MacBook' });
  });
  await page.locator('#center .wk-s-input').fill('初读没完写的话');
  const postsBeforeCold = state.posts.length;
  await page.locator('#center .wk-s-input').press('Enter');
  await page.waitForTimeout(40);
  assert.equal(state.posts.length, postsBeforeCold, '初读未完成时按 Enter 不得发送');
  releaseColdDetail();
  state.detailGate = null;
  await page.locator('[data-wk-msg-id="cold-m1"]').waitFor();
  await page.locator('#center .wk-s-drift-chip').waitFor();
  await page.locator('#center .wk-s-input').press('Enter');
  await page.waitForTimeout(40);
  assert.equal(state.posts.length, postsBeforeCold, '初读刚完成后未确认目标前不得自动发');
  await page.locator('#center .wk-s-drift-chip .wk-s-link-btn', { hasText: '确认改为发送新消息' }).click();
  await page.locator('#center .wk-s-input').press('Enter');
  await page.waitForTimeout(40);
  assert.equal(state.posts.length, postsBeforeCold + 1);
  assert.equal(state.posts.at(-1).body.message, '初读没完写的话');

  // J5) 不确定送达不给盲重发按钮 + 明确失败重试时不误删新附件且不留已成功稿 + 切会话不串提示
  state.sendFailNext = { status: 502, code: 'uncertain_delivery', error: '网关超时未收悉回执' };
  await page.locator('#center .wk-s-input').fill('可能送到了也可能没到');
  await page.locator('#center .wk-s-input').press('Enter');
  await page.locator('#center .wk-s-fail-chip').waitFor();
  assert.equal(await page.locator('#center .wk-s-fail-chip .wk-s-link-btn', { hasText: '重发原意图' }).count(), 0, '不确定送达绝不可给一键盲重发按钮');
  assert.equal(await page.locator('#center .wk-s-fail-chip .wk-s-link-btn', { hasText: '刷新核对' }).count(), 1);
  await page.locator('#center .wk-s-fail-chip .wk-s-ib').click();

  // 明确失败 (400, accepted: false) 带附件 A 发送 -> 失败后用户再添新附件 B -> 点重发原意图成功 -> B 留存、A 消失、成功文稿清空不再留框里
  await page.locator('#center .wk-s-input').fill('待重试带附件消息');
  await page.locator('#center input[type="file"]').setInputFiles({
    name: 'att-retry-A.txt', mimeType: 'text/plain', buffer: Buffer.from('A'),
  });
  await page.locator('#center .wk-s-att-chip', { hasText: 'att-retry-A.txt' }).waitFor();
  state.sendFailNext = { status: 400, code: 'bad_req', error: '临时参数拒绝', accepted: false };
  await page.locator('#center .wk-s-send').click();
  await page.locator('#center .wk-s-fail-chip .wk-s-link-btn', { hasText: '重发原意图' }).waitFor();
  await page.locator('#center input[type="file"]').setInputFiles({
    name: 'att-new-B.txt', mimeType: 'text/plain', buffer: Buffer.from('B'),
  });
  await page.locator('#center .wk-s-att-chip', { hasText: 'att-new-B.txt' }).waitFor();
  await page.locator('#center .wk-s-fail-chip .wk-s-link-btn', { hasText: '重发原意图' }).click();
  await page.locator('#center .wk-s-fail-chip').waitFor({ state: 'detached' });
  assert.equal(await page.locator('#center .wk-s-att-chip', { hasText: 'att-retry-A.txt' }).count(), 0, '已成功发出的旧附件 A 应清理');
  assert.equal(await page.locator('#center .wk-s-att-chip', { hasText: 'att-new-B.txt' }).count(), 1, '失败后新加的附件 B 绝不能被误删');
  assert.equal(await page.locator('#center .wk-s-input').inputValue(), '', '重试成功后不得把已成功稿留在输入框引起重发');
  await page.locator('#center .wk-s-att-rm').click();

  // 切换会话不串成功提示：th-cold 发完未回前切去 th-1，th-cold 回来时 th-1 看不到成功 notice；同时 th-cold 弹出成功提示后切到 th-1 也立即清掉
  let releaseColdSend;
  state.sendGate = () => new Promise((r) => { releaseColdSend = r; });
  await page.locator('#center .wk-s-input').fill('冷启动飞在空中的消息');
  await page.locator('#center .wk-s-send').click();
  await page.evaluate(() => {
    window.__sess.open({ envId: 'env-mac', threadId: 'th-1', thread: { title: '长对话主会话', project: '箱庭' }, envLabel: 'MacBook' });
  });
  await page.locator('#center [data-wk-msg-id="t1-m12"]').waitFor();
  releaseColdSend();
  state.sendGate = null;
  await page.waitForTimeout(60);
  const leakedNotice = await page.evaluate(() => {
    const n = document.querySelector('#center .wk-s-notice');
    return n && !n.hidden ? n.textContent : '';
  });
  assert.equal(leakedNotice, '', '切走后的新会话不得看到上一会话的延迟成功提示');

  // 立即成功提示后立刻切到另一会话，后者同样不得看到旧成功提示
  await page.evaluate(() => {
    window.__sess.open({ envId: 'env-mac', threadId: 'th-cold', thread: { title: '冷启动会话', project: '箱庭' }, envLabel: 'MacBook' });
  });
  await page.locator('[data-wk-msg-id="cold-m1"]').waitFor();
  await page.locator('#center .wk-s-input').fill('刚成功就切走');
  await page.locator('#center .wk-s-send').click();
  await page.locator('#center .wk-s-notice', { hasText: '已发送' }).waitFor();
  await page.evaluate(() => {
    window.__sess.open({ envId: 'env-mac', threadId: 'th-1', thread: { title: '长对话主会话', project: '箱庭' }, envLabel: 'MacBook' });
  });
  assert.equal(await page.evaluate(() => {
    const n = document.querySelector('#center .wk-s-notice');
    return n && !n.hidden ? n.textContent : '';
  }), '', '切换后新会话不得残留上一会话的成功提示');

  // J6) 停止确认绑定原轮、换轮后确认失效不误停、缺 active_run_id 时停止按钮禁用不发无 id 请求
  state.threads.set('env-mac\0th-stop', {
    meta: {
      environment_id: 'env-mac', environment_label: 'MacBook', thread_id: 'th-stop',
      project: '箱庭', title: '停止绑定测试', status: 'running', branch: 'main',
      provider: 'agy', model: 'gemini-4-hydrogen', run_count: 1, active_run_id: '', latest_run_id: '',
    },
    messages: [{ id: 'st-m1', role: 'user', text: '正在跑', created_at: '2026-12-14T12:00:00Z', ordinal: 1 }],
    activities: [],
    runs: [],
    turns: [],
    pending_requests: [],
    queued_messages: [],
  });
  await page.evaluate(() => {
    window.__sess.open({ envId: 'env-mac', threadId: 'th-stop', thread: { title: '停止绑定测试', project: '箱庭' }, envLabel: 'MacBook' });
  });
  await page.locator('[data-wk-msg-id="st-m1"]').waitFor();
  assert.equal(await page.locator('#center .wk-s-stop-btn').isDisabled(), true, '缺少 active_run_id 时不得允许隐式停止');

  const stopSess = state.threads.get('env-mac\0th-stop');
  stopSess.meta = { ...stopSess.meta, status: 'running', active_run_id: 'stop-r1', latest_run_id: 'stop-r1' };
  sendSseDetail(state.activeSseRes, stopSess);
  await page.waitForFunction(() => !document.querySelector('#center .wk-s-stop-btn')?.disabled);
  await page.locator('#center .wk-s-stop-btn').click();
  await page.locator('#center .wk-s-confirm-pop').waitFor();
  stopSess.meta = { ...stopSess.meta, status: 'running', active_run_id: 'stop-r2', latest_run_id: 'stop-r2' };
  sendSseDetail(state.activeSseRes, stopSess);
  await page.locator('#center .wk-s-confirm-pop').filter({ hasText: '停止确认已失效' }).waitFor();
  assert.equal(await page.locator('#center .wk-s-confirm-pop .wk-s-btn-danger').count(), 0, '换轮后不得保留确认停止按钮');
  await page.getByRole('button', { name: '关闭' }).click();

  // J7) 断线重连并发回填压测（复现 reconnect.mjs：r31..90 + 选区 r39 -> SSE r116..175 触发 before=r116 延迟 -> 期间 SSE 又来 r117..176 + 状态完成 -> 最终 146 条全齐、r176 不丢、不重复、选区和锚点不丢）
  const raceMsgs = makeLongMsgs('r', 176, 1).map((m, idx) => ({
    ...m,
    id: `r${idx + 1}`,
    text: `滚动验收消息 ${idx + 1} ，原句在此处。\n\n这是第 ${idx + 1} 条消息的正文。`,
  }));
  state.threads.set('env-mac\0th-race', {
    meta: {
      environment_id: 'env-mac', environment_label: 'MacBook', thread_id: 'th-race',
      project: '箱庭', title: '断线竞态压测', status: 'running', branch: 'feat/race',
      provider: 'agy', model: 'gemini-4-hydrogen', run_count: 1, active_run_id: 'race-r1', latest_run_id: 'race-r1',
    },
    messages: raceMsgs.slice(0, 90), // 初始服务端只有 r1..r90，首屏拿到 r31..r90
    activities: [],
    runs: [{ id: 'race-r1', turn: 1, status: 'running' }],
    turns: [],
    pending_requests: [],
    queued_messages: [],
  });
  await page.evaluate(() => {
    window.__sess.open({ envId: 'env-mac', threadId: 'th-race', thread: { title: '断线竞态压测', project: '箱庭' }, envLabel: 'MacBook' });
  });
  await page.locator('#center [data-wk-msg-id="r90"]').waitFor();
  await page.evaluate(() => {
    const h = document.querySelector('#center .wk-s-history');
    h.scrollTop = 580;
    h.dispatchEvent(new Event('scroll'));
  });
  await page.waitForTimeout(80);
  const raceBefore = await page.evaluate(() => {
    const h = document.querySelector('#center .wk-s-history');
    const histRect = h.getBoundingClientRect();
    const node = [...h.querySelectorAll('[data-wk-msg-id]')].find((n) => n.getBoundingClientRect().top > histRect.top + 65);
    const el = node.querySelector('p') || node;
    const sel = window.getSelection();
    const r = document.createRange();
    r.selectNodeContents(el);
    sel.removeAllRanges();
    sel.addRange(r);
    document.dispatchEvent(new Event('selectionchange'));
    return { id: node.dataset.wkMsgId, y: Math.round(node.getBoundingClientRect().top), selection: sel.toString() };
  });

  // 准备好网关拦截 before=r116 请求（先卡住，待后续 SSE r117..176 推进后才放行）
  const raceSess = state.threads.get('env-mac\0th-race');
  raceSess.messages = [...raceMsgs]; // 现在服务端拥有全部 r1..r176（复制数组避免原数组被就地改写）
  let releaseBridgeGap;
  let bridgeRequestedResolve;
  const bridgeRequested = new Promise((res) => { bridgeRequestedResolve = res; });
  state.beforeGate = async (beforeCursor) => {
    if (beforeCursor === 'r116') {
      bridgeRequestedResolve();
      await new Promise((res) => { releaseBridgeGap = res; });
    }
  };

  // 重连第一包推 r116..r175（触发 before=r116）
  sendSseDetail(state.activeSseRes, raceSess, (msgs) => msgs.slice(115, 175));
  await bridgeRequested;
  // 在 bridgeGap 等待期间：SSE 再推最新窗口 r117..r176，同时状态推进到 completed
  raceSess.meta = { ...raceSess.meta, status: 'completed', active_run_id: '', latest_run_id: 'race-r1' };
  sendSseDetail(state.activeSseRes, raceSess, (msgs) => msgs.slice(116, 176));
  await page.locator('#center [data-wk-msg-id="r176"]').waitFor();
  // 同时模拟一段过时回填尝试用较短截断版本覆盖 r176（通过滞后的 fullTextBackfill / snapshot）：此处释放 before=r116（带旧 meta 运行态已由上面 completed 替代，且 before 只有 r56..115）
  releaseBridgeGap();
  state.beforeGate = null;
  await page.locator('#center [data-wk-msg-id="r115"]').waitFor();
  await page.waitForTimeout(80);

  const raceCheck = await page.evaluate((targetId) => {
    const h = document.querySelector('#center .wk-s-history');
    const ids = [...h.querySelectorAll('[data-wk-msg-id]')].map((n) => n.dataset.wkMsgId);
    const nums = ids.map((id) => Number(id.slice(1)));
    const target = h.querySelector(`[data-wk-msg-id="${targetId}"]`);
    const statusText = document.querySelector('#center .wk-s-statusline')?.textContent || '';
    return {
      ids,
      nums,
      uniqueCount: new Set(ids).size,
      anchorY: target ? Math.round(target.getBoundingClientRect().top) : -9999,
      selection: window.getSelection()?.toString() || '',
      statusText,
      floatingText: document.querySelector('#center .wk-s-floating')?.textContent || '',
    };
  }, raceBefore.id);
  const expectedNums = Array.from({ length: 146 }, (_, i) => i + 31);
  assert.deepEqual(raceCheck.nums, expectedNums, `断线并发回填后应严格保留 r31..r176 共 146 条且末尾为 r176，实际 ${raceCheck.nums.length} 条，末尾 ${raceCheck.nums.at(-1)}`);
  assert.equal(raceCheck.uniqueCount, 146, '断线合并绝不允许重复节点');
  assert.equal(raceCheck.selection, raceBefore.selection, '并发回填期间选区绝不可丢失');
  assert.ok(Math.abs(raceCheck.anchorY - raceBefore.y) <= 3, `停读锚点位置应稳定（误差 ${raceCheck.anchorY - raceBefore.y}px）`);
  assert.match(raceCheck.statusText, /本轮已结束/, 'bridgeGap 回填旧页不能把已更新的 completed 状态覆盖回 running');
  assert.match(raceCheck.floatingText, /新进展/);

  // 清除选区，点击「新进展」一键回到底部验证无丢底
  await page.evaluate(() => {
    window.getSelection()?.removeAllRanges();
    document.dispatchEvent(new Event('selectionchange'));
  });
  await page.locator('#center .wk-s-floating').click();
  await page.waitForFunction(() => {
    const h = document.querySelector('#center .wk-s-history');
    return h.scrollHeight - h.clientHeight - h.scrollTop <= 2;
  });

  // 同时再测一次延迟的 back-fill 窗口（r116..r175, 且 status 较旧为 running）在已有 r117..r176 后到达的场景
  raceSess.messages[175] = { ...raceSess.messages[175], text: '第 176 条最新完整正文，已落盘。' };
  raceSess.messages[174] = { ...raceSess.messages[174], text: '截断', text_truncated: true };
  // 推送带截断 r175 的窗口触发 scheduleFullTextBackfill，但让 GET ?full_text=1 返回旧快照（只有 175 条，停在 r175，且 meta.status=running）
  let releaseStaleBackfill;
  let backfillRequestedResolve;
  const backfillRequested = new Promise((res) => { backfillRequestedResolve = res; });
  state.detailGate = () => new Promise((res) => {
    releaseStaleBackfill = res;
    backfillRequestedResolve();
  });
  sendSseDetail(state.activeSseRes, raceSess, (msgs) => msgs.slice(116, 176));
  await backfillRequested;
  // 截断补全返回旧只有 1..175 的列表
  raceSess.messages = raceMsgs.slice(0, 175);
  raceSess.meta = { ...raceSess.meta, status: 'running', active_run_id: 'race-stale' };
  releaseStaleBackfill();
  state.detailGate = null;
  await page.waitForFunction(() => !document.querySelector('#center [data-wk-msg-id="r175"] .wk-s-trunc-note'));
  const postBackfillCheck = await page.evaluate(() => {
    const ids = [...document.querySelectorAll('#center [data-wk-msg-id]')].map((n) => n.dataset.wkMsgId);
    return {
      count: ids.length,
      last: ids.at(-1),
      r176Text: document.querySelector('#center [data-wk-msg-id="r176"]')?.textContent || '',
      statusText: document.querySelector('#center .wk-s-statusline')?.textContent || '',
    };
  });
  assert.equal(postBackfillCheck.count, 146, '旧快照 backfill 不得删掉已追加的 r176');
  assert.equal(postBackfillCheck.last, 'r176', '末尾仍应保留 r176');
  assert.match(postBackfillCheck.r176Text, /已落盘/, '旧 backfill 不得覆写更新后的 r176 正文');
  assert.match(postBackfillCheck.statusText, /本轮已结束/, 'fromBackfill 旧轮详情不得把已更新的 completed 状态覆盖回 running');

  await page.evaluate(() => {
    window.__sess.open({ envId: 'env-mac', threadId: 'th-1', thread: { title: '长对话主会话', project: '箱庭' }, envLabel: 'MacBook' });
  });
  await page.locator('#center [data-wk-msg-id="t1-m12"]').waitFor();

  // H) 深色模式 + 390px / 320px 手机端无横向溢出 & 触控热区 >= 36px
  await page.evaluate(() => document.getElementById('desk').classList.add('is-dark'));
  await page.evaluate(() => { document.getElementById('right').hidden = true; });
  for (const vp of [{ width: 390, height: 844 }, { width: 320, height: 640 }]) {
    await page.setViewportSize(vp);
    await page.waitForTimeout(40);
    const mobileMetrics = await page.evaluate(() => {
      const root = document.querySelector('#center .wk-s-root');
      const send = document.querySelector('#center .wk-s-send');
      const attach = document.querySelector('#center .wk-s-attach-btn');
      const nat = document.querySelector('#center .wk-s-native-btn');
      const proj = document.querySelector('#center .wk-s-proj-label');
      const natRect = nat.getBoundingClientRect();
      return {
        overflowX: root.scrollWidth > root.clientWidth + 1,
        sendH: send.getBoundingClientRect().height,
        attachH: attach.getBoundingClientRect().height,
        natW: natRect.width,
        natH: natRect.height,
        projDisplay: proj ? getComputedStyle(proj).display : 'none',
        hasNull: /\b(?:null|undefined)\b/.test(root.textContent || ''),
      };
    });
    assert.equal(mobileMetrics.overflowX, false, `${vp.width}px 下不应产生横向溢出`);
    assert.equal(mobileMetrics.hasNull, false, `${vp.width}px 下不得渲染 null/undefined`);
    assert.equal(mobileMetrics.projDisplay, 'none', `${vp.width}px 手机端应隐藏项目标签以保证单行分支`);
    assert.ok(mobileMetrics.sendH >= 36, `${vp.width}px 发送按钮热区应 >= 36px`);
    assert.ok(mobileMetrics.attachH >= 36, `${vp.width}px 附件按钮热区应 >= 36px`);
    assert.ok(mobileMetrics.natW >= 44 && mobileMetrics.natH >= 44, `${vp.width}px 原版按钮触区应 >= 44x44，实际 ${mobileMetrics.natW}x${mobileMetrics.natH}`);
  }

  // I) dispose 清理
  await page.evaluate(() => {
    window.__sess.dispose();
    window.__roSess.dispose();
  });
  assert.deepEqual(errors, []);
  console.log('space_workshop_session ok');
} finally {
  await browser.close();
  server.close();
}
