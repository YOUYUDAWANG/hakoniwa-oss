// 工坊三栏工作台（workshop-desk.js）真实浏览器回归测试：
// 用测试服务器临时提供的 workshop-session.js 契约替身（绝不写入源码目录），
// 覆盖桌面浅/深色、手机 390/320、模式切换与记忆、深链、多机分组与搜索、新会话、
// full=1 Diff 轮次/折叠/行号/选区行号问小夏、委托/产物/只读并排复核、滚动回位、草稿隔离与 Esc/IME。

import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = fileURLToPath(new URL('..', import.meta.url));
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const DESK_CSS = fs.readFileSync(path.join(STATIC, 'space/workshop-desk.css'), 'utf8');
assert.doesNotMatch(DESK_CSS.replace(/\/\*[\s\S]*?\*\//g, ''), /cursor\s*:\s*pointer/, '非链接元素禁止设置 cursor: pointer');

const MOCK_SESSION_CSS = `
.wk-s-wrap { display: flex; flex-direction: column; height: 100%; min-height: 0; background: var(--wk-bg); color: var(--wk-fg); }
.wk-s-log { flex: 1; min-height: 0; overflow: auto; padding: 16px; }
.wk-s-foot { padding: 10px 14px; border-top: 1px solid var(--wk-line); display: flex; gap: 8px; align-items: center; }
.wk-s-input { flex: 1; min-width: 0; padding: 6px 8px; border: 1px solid var(--wk-line); border-radius: 8px; background: transparent; color: inherit; }
`;

const MOCK_SESSION_JS = `
window.__wkSessionCalls = { created: [], opens: [], hides: [], disposes: [], focuses: [], quotes: [] };
export function createWorkshopSession({ onQuote, onChanges, onNative, onRefresh, readOnly = false } = {}) {
  const inst = { id: window.__wkSessionCalls.created.length, readOnly, current: null, openCount: 0, drafts: new Map() };
  window.__wkSessionCalls.created.push(inst);
  const root = document.createElement('div');
  root.className = 'wk-s-wrap';
  root.dataset.readonly = String(Boolean(readOnly));
  const logEl = document.createElement('div');
  logEl.className = 'wk-s-log';
  const titleEl = document.createElement('div');
  titleEl.className = 'wk-s-meta';
  const msgEl = document.createElement('p');
  msgEl.className = 'wk-s-msg';
  const changesBtn = document.createElement('button');
  changesBtn.type = 'button';
  changesBtn.className = 'wk-s-changes-btn';
  changesBtn.textContent = '查看第 1 轮改动';
  changesBtn.onclick = () => inst.current && onChanges?.({ envId: inst.current.envId, threadId: inst.current.threadId, turn: 1 });
  const quoteBtn = document.createElement('button');
  quoteBtn.type = 'button';
  quoteBtn.className = 'wk-s-ask-btn';
  quoteBtn.textContent = '问小夏';
  quoteBtn.onclick = () => inst.current && onQuote?.({ envId: inst.current.envId, threadId: inst.current.threadId, text: '会话正文中选中的话' });
  const nativeBtn = document.createElement('button');
  nativeBtn.type = 'button';
  nativeBtn.className = 'wk-s-native-btn';
  nativeBtn.textContent = '原版';
  nativeBtn.onclick = () => inst.current && onNative?.({ envId: inst.current.envId, threadId: inst.current.threadId });
  logEl.append(titleEl, msgEl, changesBtn, quoteBtn, nativeBtn);
  const foot = document.createElement('div');
  foot.className = 'wk-s-foot';
  const input = document.createElement('textarea');
  input.className = 'wk-s-input';
  input.placeholder = '给开发会话发补充…';
  input.addEventListener('input', () => {
    if (inst.current) inst.drafts.set(inst.current.envId + ':' + inst.current.threadId, input.value);
  });
  if (!readOnly) foot.append(input);
  root.append(logEl, ...(readOnly ? [] : [foot]));

  return {
    root,
    open({ envId, threadId, thread, envLabel } = {}) {
      window.__wkSessionCalls.opens.push({ inst: inst.id, readOnly, envId, threadId, envLabel, status: thread?.status });
      const key = envId + ':' + threadId;
      const same = inst.current && (inst.current.envId + ':' + inst.current.threadId) === key;
      inst.current = { envId, threadId, thread, envLabel };
      if (!same) {
        inst.openCount += 1;
        input.value = inst.drafts.get(key) || '';
      }
      titleEl.textContent = (readOnly ? '[只读] ' : '') + (thread?.title || threadId) + ' · ' + envLabel;
      msgEl.textContent = '正文示例：' + (thread?.title || '') + ' (' + envId + '/' + threadId + ')';
    },
    hide() { window.__wkSessionCalls.hides.push({ inst: inst.id, readOnly }); },
    dispose() { window.__wkSessionCalls.disposes.push({ inst: inst.id, readOnly }); },
    quoteSelection() {
      const sel = window.getSelection?.();
      if (!sel || sel.isCollapsed || !sel.rangeCount || !root.contains(sel.getRangeAt(0).commonAncestorContainer)) return false;
      const text = sel.toString().trim();
      if (!text || !inst.current) return false;
      onQuote?.({ envId: inst.current.envId, threadId: inst.current.threadId, text });
      return true;
    },
    focus() {
      window.__wkSessionCalls.focuses.push({ inst: inst.id, readOnly });
      if (!readOnly) input.focus({ preventScroll: true });
    },
  };
}
`;

const TYPES = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
};

const T3_FRAME_HTML = '<!doctype html><html data-hk-t3-boot="1"><meta charset="utf-8"><body><div>T3 Embed</div></body></html>';

const SHELL_HARNESS_HTML = `<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<div id="toast-host" popover="manual"></div>
<div id="host"></div>
<script type="module">
  import spaceView from '/static/space/space-shell.js';
  await spaceView(document.getElementById('host'));
  document.documentElement.dataset.spaceReady = '1';
</script>
</html>`;

const threadsFixture = [
  {
    thread_id: 'th-a', environment_id: 'env-mac', environment_label: 'MacBook',
    project: '箱庭', title: '跨设备草稿恢复', branch: 'feat/workshop-drafts', status: 'waiting',
    updated_at: '2026-12-14T03:00:00Z',
  },
  {
    thread_id: 'th-rev', environment_id: 'env-mac', environment_label: 'MacBook',
    project: '箱庭', title: '虹夏派活 · 独立审查 · 发送失败', branch: 'review/drafts', status: 'running',
    updated_at: '2026-12-14T02:58:00Z',
  },
  {
    thread_id: 'th-b', environment_id: 'env-wsl', environment_label: 'WSL',
    project: '年轮', title: '跨设备草稿恢复', branch: 'feat/nenrin-sync', status: 'completed',
    updated_at: '2026-12-14T02:30:00Z',
  },
  {
    thread_id: 'th-dup', environment_id: 'env-mac', environment_label: 'MacBook',
    project: '箱庭', title: '同名深链 · Mac 分身', branch: 'feat/dup-mac', status: 'waiting',
    updated_at: '2026-12-14T02:10:00Z',
  },
  {
    thread_id: 'th-dup', environment_id: 'env-wsl', environment_label: 'WSL',
    project: '年轮', title: '同名深链 · WSL 分身', branch: 'feat/dup-wsl', status: 'completed',
    updated_at: '2026-12-14T02:05:00Z',
  },
];

let overviewTick = 0;

const diffCalls = [];
const startCalls = [];
const bubbleCalls = [];
let startBehavior = 'ok'; // 'ok' | 'uncertain_missing' | 'uncertain_created' | 'delay_ok'
let releaseStartDelay = null;

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  const readBody = () => new Promise((resolve) => {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf-8')));
  });
  const json = (code, data) => {
    res.writeHead(code, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify(data));
  };

  if (url.pathname === '/shell-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(SHELL_HARNESS_HTML);
    return;
  }
  if (url.pathname === '/static/space/workshop-session.js') {
    res.writeHead(200, { 'content-type': 'text/javascript; charset=utf-8' });
    res.end(MOCK_SESSION_JS);
    return;
  }
  if (url.pathname === '/static/space/workshop-session.css') {
    res.writeHead(200, { 'content-type': 'text/css; charset=utf-8' });
    res.end(MOCK_SESSION_CSS);
    return;
  }
  if (url.pathname === '/api/space/bootstrap') {
    return json(200, { ok: true, auth: { owner: true, is_viewer: false }, settings: { space_cartridge: 'sunlit' } });
  }
  if (url.pathname === '/api/desk/today') {
    return json(200, { ok: true, items: [], sessions: [], threads: [], manifest: { lead_compass: { title: '主线' }, curated_cards: [], workshop_strip: { active_count: 0, items: [] }, shield_whisper: { text: '' } } });
  }
  if (url.pathname === '/api/space/wallpaper') return json(200, { present: false });
  if (url.pathname === '/api/music/state') return json(200, { ok: true, playing: false });
  if (url.pathname === '/api/chat/threads') return json(200, { ok: true, threads: [] });
  if (url.pathname === '/api/chat/history') return json(200, { ok: true, messages: [] });
  if (url.pathname === '/api/chat/bubble' && req.method === 'POST') {
    bubbleCalls.push(JSON.parse(await readBody() || '{}'));
    res.writeHead(200, { 'content-type': 'text/event-stream; charset=utf-8' });
    res.end(
      'event: start\ndata: {"thread":{"id":9,"title":"当前对话"},"user":{"id":10},"assistant":{"id":11}}\n\n'
      + 'event: done\ndata: {"message":{"id":11,"status":"done","parts":[{"type":"text","text":"收到啦"}]}}\n\n',
    );
    return;
  }
  if (url.pathname === '/api/nijika/recent_offers' || url.pathname === '/api/decisions' || url.pathname === '/api/mail/summary') {
    return json(200, { ok: true, items: [] });
  }
  if (url.pathname === '/api/space/presence') return json(200, { ok: true });

  if (url.pathname === '/api/t3/overview') {
    overviewTick += 1;
    return json(200, {
      ok: true,
      configured: true,
      reachable: true,
      sampled_at: `2026-12-14T03:00:${String(overviewTick).padStart(2, '0')}Z`,
      environment: { id: 'env-wsl', label: 'WSL' },
      peers: [{ connected: true, environment_id: 'env-mac', label: 'MacBook' }],
      pool: { providers: [{ provider: 'agy', label: 'AGY', state: 'ready', today_ok: 3 }] },
      projects: [{ project: '箱庭' }, { project: '年轮' }],
      threads: threadsFixture,
      deliveries: [{
        environment_id: 'env-mac',
        thread_id: 'th-a',
        title: '虹夏派活 · 工坊草稿隔离',
        project: '箱庭',
        phase: 'review',
        label: '独立审查',
        current: 'th-rev',
        head: '2a18fe90abcdef1234567890abcdef1234567890',
        reason: '核对发送失败后草稿是否留原会话',
        steps: [
          { role: 'develop', label: '开发', thread: 'th-a', run: 'r1', head: '2a18fe90abcdef1234567890abcdef1234567890', result: 'ready' },
        ],
      }, {
        engine: 'kettu', environment_id: 'kettu-studio', thread_id: 'order-k', current: 'session-k',
        title: '原生会话确认', project: '箱庭', phase: 'review', label: '独立审查 · 等待本人处理',
        session_title: '工坊 · 独立审查 · 9be9f6ff', reason: '请在 Kettu 原会话查看请求并处理',
        steps: [{ role: 'develop', label: '开发', thread: 'session-k-dev', head: '2a18fe90', result: 'ready' }],
      }],
    });
  }

  if (url.pathname === '/api/t3/board') {
    return json(200, { ok: true, counts: { waiting: 1, running: 1, done: 1 }, lanes: [] });
  }

  if (url.pathname === '/api/t3/search') {
    const q = (url.searchParams.get('q') || '').toLowerCase();
    const matches = threadsFixture.filter((t) => `${t.title} ${t.project} ${t.branch}`.toLowerCase().includes(q));
    return json(200, { ok: true, query: q, matches });
  }

  if (url.pathname === '/api/t3/threads/start' && req.method === 'POST') {
    const body = JSON.parse(await readBody() || '{}');
    startCalls.push(body);
    if (startBehavior === 'delay_ok') {
      await new Promise((r) => { releaseStartDelay = r; });
      releaseStartDelay = null;
    }
    if (startBehavior === 'uncertain_missing') {
      return json(502, { error: 'uncertain_delivery', initial_message_id: body.initial_message_id, detail: '开单结果待核对' });
    }
    if (startBehavior === 'uncertain_created') {
      threadsFixture.unshift({
        thread_id: 'th-reconciled-1',
        environment_id: body.environment_id || 'env-wsl',
        environment_label: body.environment_id === 'env-mac' ? 'MacBook' : 'WSL',
        project: body.project || '箱庭',
        title: String(body.prompt || '已开出的新会话').slice(0, 20),
        branch: 'feat/reconciled',
        status: 'running',
        updated_at: new Date().toISOString(),
      });
      return json(502, { error: 'uncertain_delivery', initial_message_id: body.initial_message_id, detail: '开单结果待核对' });
    }
    const created = {
      thread_id: `th-new-${startCalls.length}`,
      environment_id: body.environment_id || 'env-wsl',
      environment_label: body.environment_id === 'env-mac' ? 'MacBook' : 'WSL',
      project: body.project || '箱庭',
      title: String(body.prompt || '新会话').slice(0, 20),
      branch: 'feat/new-session',
      status: 'running',
      updated_at: new Date().toISOString(),
    };
    threadsFixture.unshift(created);
    return json(200, created);
  }

  if (url.pathname === '/api/workshop/artifacts') {
    return json(200, {
      ok: true,
      count: 1,
      truncated_at: 100,
      sampled_at: new Date().toISOString(),
      kinds: [{ kind: 'html', label: '网页' }],
      groups: [{
        key: 'th-a',
        label: '跨设备草稿恢复',
        items: [{
          id: 7,
          slug: 'workshop-draft-check',
          title: '草稿恢复验收清单',
          kind: 'html',
          kind_label: '网页',
          project: '箱庭',
          thread_id: 'th-a',
          environment_id: 'env-mac',
          latest_version: 2,
          updated_ago: '3 分钟前',
        }],
      }],
    });
  }

  const diffMatch = url.pathname.match(/^\/api\/t3\/threads\/([^/]+)\/diff$/);
  if (diffMatch) {
    const tid = decodeURIComponent(diffMatch[1]);
    const env = url.searchParams.get('env') || '';
    const fromTurn = Number(url.searchParams.get('from_turn'));
    const toTurn = Number(url.searchParams.get('to_turn'));
    const full = url.searchParams.get('full');
    diffCalls.push({ tid, env, fromTurn, toTurn, full });
    const files = toTurn === 1 ? [
      {
        path: 'hakoniwa/static/space/workshop-desk.js',
        status: 'modified',
        additions: 3,
        deletions: 1,
        patch: '--- a/hakoniwa/static/space/workshop-desk.js\n+++ b/hakoniwa/static/space/workshop-desk.js\n@@ -10,3 +10,5 @@\n const keep = true;\n-const oldDraft = "a";\n+const scopedDraft = "b";\n+const lineTwo = 42;\n+const extraPad = "\\n".repeat(14);\n',
      },
      {
        path: 'hakoniwa/static/space/workshop-desk.css',
        status: 'added',
        additions: 60,
        deletions: 0,
        patch: '@@ -0,0 +1,60 @@\n' + Array.from({ length: 60 }, (_, idx) => `+ .wk-line-${idx + 1} { padding: ${idx}px; }`).join('\n'),
      },
    ] : [
      {
        path: 'hakoniwa/static/space/t3-workspace-view.js',
        status: 'modified',
        additions: 1,
        deletions: 0,
        patch: '@@ -4,1 +4,2 @@\n const mode = "desk";\n+const persisted = true;\n',
      },
    ];
    return json(200, {
      ok: true,
      environment_id: env,
      thread_id: tid,
      from_turn: fromTurn,
      to_turn: toTurn,
      diff_truncated: toTurn === 2,
      diff_files: files,
    });
  }

  const detailMatch = url.pathname.match(/^\/api\/t3\/threads\/([^/]+)$/);
  if (detailMatch) {
    const tid = decodeURIComponent(detailMatch[1]);
    const env = url.searchParams.get('env') || '';
    if (tid === 'th-err') {
      return json(404, { error: 'not_found', detail: 'MacBook 暂时离线' });
    }
    if (tid === 'th-off' && env === 'env-mac') {
      return json(200, {
        meta: {
          environment_id: 'env-mac',
          environment_label: 'MacBook',
          thread_id: 'th-off',
          project: '箱庭',
          title: '不在前百的深链会话：长标题省略验证 1234567890',
          branch: 'feat/off-overview',
          run_count: 2,
          status: 'running',
          latest_run_id: 'r2',
        },
      });
    }
    return json(200, {
      meta: { environment_id: env, thread_id: tid, run_count: 3, status: 'waiting', latest_run_id: 'r3' },
    });
  }

  const rel = url.pathname.startsWith('/static/') ? url.pathname.slice('/static/'.length) : '';
  const file = rel ? path.resolve(STATIC, rel) : '';
  if (!file || !file.startsWith(STATIC)) { res.writeHead(404); res.end(); return; }
  fs.readFile(file, (err, data) => {
    if (err) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
    res.end(data);
  });
});

await new Promise((r) => server.listen(0, '127.0.0.1', r));
const baseUrl = `http://127.0.0.1:${server.address().port}`;
const browser = await launchChromium();

try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));

  // 1) 工坊默认直接进入 Kettu 风格三栏工作台（不加载老版 T3 iframe），同时支持与快览（cards）双向切换并记忆
  await page.goto(`${baseUrl}/shell-harness.html#/space/workshop?thread=th-a&env=env-mac`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('html[data-space-ready="1"]');
  await page.waitForSelector('.wk-desk:not([hidden]) .wk-s-wrap');
  // 切换一次到快览（cards）再切回三栏工作台，验证模式切换与 localStorage 记忆
  await page.locator('.wk-navbottom button[aria-label="切到旧快览"]').click();
  await page.waitForSelector('.sp-t3-card-section.is-in-workspace:not([hidden])');
  assert.equal(await page.evaluate(() => localStorage.getItem('hk.t3.view-mode')), 'cards');
  await page.locator('.sp-t3-card-section.is-in-workspace button', { hasText: '进入三栏工坊' }).click();
  await page.waitForSelector('.wk-desk:not([hidden]) .wk-s-wrap');

  const deskContract = await page.evaluate(() => {
    const desk = document.querySelector('.wk-desk');
    const main = desk.querySelector('.wk-main');
    const mast = main.querySelector('.wk-mast');
    const sessionRoot = main.querySelector('.wk-s-wrap');
    const dock = document.querySelector('.sp-t3-float-dock');
    const cs = getComputedStyle(desk);
    return {
      savedMode: localStorage.getItem('hk.t3.view-mode'),
      dockHidden: getComputedStyle(dock).display === 'none',
      directChild: sessionRoot.parentElement === main && mast.nextElementSibling === sessionRoot,
      sessionHeight: sessionRoot.getBoundingClientRect().height,
      vars: ['--wk-bg', '--wk-fg', '--wk-muted', '--wk-line', '--wk-hover', '--wk-accent'].map((v) => cs.getPropertyValue(v).trim()),
      isDark: desk.classList.contains('is-dark'),
      opens: window.__wkSessionCalls.opens.slice(),
    };
  });
  assert.equal(deskContract.savedMode, 'desk');
  assert.equal(deskContract.dockHidden, true, '新工作台主体占满工坊不叠 iframe 工具条');
  assert.equal(deskContract.directChild, true, 'session.root 须为 wk-main 的直接子项且紧接标题栏');
  assert.ok(deskContract.sessionHeight > 400, `session.root 应填满剩余高度，实际 ${deskContract.sessionHeight}`);
  assert.ok(deskContract.vars.every(Boolean), '必须提供全部约定的 --wk-* CSS 变量');
  assert.equal(deskContract.isDark, true);
  assert.equal(deskContract.opens.at(-1).envId, 'env-mac');
  assert.equal(deskContract.opens.at(-1).threadId, 'th-a');
  assert.equal(deskContract.opens.at(-1).envLabel, 'MacBook');

  // Kettu 委托只能查看详情，不能用它的会话 ID 打开 T3 或代为批准。
  await page.locator('.wk-thread.is-tasklink').filter({ hasText: '原生会话确认' }).click();
  const nativeDialog = page.locator('dialog[data-wk-modal="kettu-delivery"][open]');
  await nativeDialog.waitFor({ state: 'visible' });
  const nativeText = await nativeDialog.textContent();
  assert.match(nativeText, /独立审查.*等待本人处理/);
  assert.match(nativeText, /工坊 · 独立审查 · 9be9f6ff/);
  assert.match(nativeText, /2a18fe9/);
  assert.doesNotMatch(nativeText, /null|undefined/);
  assert.equal(await nativeDialog.locator('button').count(), 1);
  assert.match(await nativeDialog.innerText(), /Mac Studio/);
  if (process.env.WK_CAPTURE_DIR) await nativeDialog.screenshot({ path: path.join(process.env.WK_CAPTURE_DIR, 'kettu-modal.png') });
  await page.keyboard.press('Escape');
  assert.deepEqual(await page.evaluate(() => window.__wkSessionCalls.opens), deskContract.opens);

  // 刷新页面：记住 desk 模式且兼容手动深链到 WSL 同名会话
  await page.goto(`${baseUrl}/shell-harness.html#/space/workshop?thread=th-b&env=env-wsl`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.wk-desk:not([hidden]) .wk-s-wrap');
  assert.match(await page.locator('.wk-mast h1').textContent(), /跨设备草稿恢复/);
  assert.equal(await page.evaluate(() => window.__wkSessionCalls.opens.at(-1).envId), 'env-wsl');
  assert.equal(await page.evaluate(() => window.__wkSessionCalls.opens.at(-1).threadId), 'th-b');

  // 切回 MacBook 的 th-a 并测试深/浅色切换、左栏分组切换（项目 <-> 机器）与搜索
  await page.locator('.wk-projectthreads [data-wk-thread="env-mac:th-a"]').click();
  await page.waitForFunction(() => document.querySelector('.wk-s-msg')?.textContent?.includes('env-mac/th-a'));

  await page.locator('.wk-group-switch button', { hasText: '机器' }).click();
  assert.ok(await page.locator('.wk-project', { hasText: 'MacBook' }).count() > 0);
  await page.locator('.wk-group-switch button', { hasText: '项目' }).click();

  await page.locator('.sp-appearance-btn').click();
  await page.waitForFunction(() => !document.querySelector('.wk-desk').classList.contains('is-dark'));
  const lightBg = await page.evaluate(() => getComputedStyle(document.querySelector('.wk-desk')).getPropertyValue('--wk-bg').trim());
  assert.equal(lightBg, '#fcfbf9');
  await page.locator('.sp-appearance-btn').click();
  await page.waitForFunction(() => document.querySelector('.wk-desk').classList.contains('is-dark'));

  // 工坊内深浅切换应只局限在工坊内并记住，绝不能连带切换箱庭全站外观
  const siteAppearanceBefore = await page.evaluate(() => document.querySelector('.hk-space-root')?.getAttribute('data-appearance') || '');
  await page.locator('.wk-navbottom button[aria-label="切换深浅外观"]').click();
  await page.waitForFunction(() => !document.querySelector('.wk-desk').classList.contains('is-dark'));
  const siteAppearanceAfter = await page.evaluate(() => document.querySelector('.hk-space-root')?.getAttribute('data-appearance') || '');
  assert.equal(siteAppearanceAfter, siteAppearanceBefore, '工坊切浅色不得改变全站外观');
  assert.equal(await page.evaluate(() => localStorage.getItem('hk.t3.desk-skin')), 'light');
  const lightMastColor = await page.evaluate(() => getComputedStyle(document.querySelector('.wk-mast h1')).color);
  assert.equal(lightMastColor, 'rgb(22, 21, 19)', `浅色工作台标题须为深色墨迹，实际 ${lightMastColor}`);
  if (process.env.WK_CAPTURE_DIR) {
    await page.screenshot({ path: path.join(process.env.WK_CAPTURE_DIR, 'desk-light.png') });
  }
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.wk-desk:not([hidden]) .wk-s-wrap');
  assert.equal(await page.evaluate(() => document.querySelector('.wk-desk').classList.contains('is-dark')), false, '刷新后工坊须记住局部浅色');
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.getAttribute('data-appearance') || ''), siteAppearanceBefore);
  await page.locator('.wk-navbottom button[aria-label="切换深浅外观"]').click();
  await page.waitForFunction(() => document.querySelector('.wk-desk').classList.contains('is-dark'));
  if (process.env.WK_CAPTURE_DIR) {
    await page.screenshot({ path: path.join(process.env.WK_CAPTURE_DIR, 'desk-dark.png') });
  }

  // 1b) 默认桌面先收起右栏保持二栏阅读态，展开右栏后校验 CSS 对齐、左栏文字对齐、右栏文件名左对齐与不雷同图标
  assert.equal(await page.locator('.wk-desk').evaluate((n) => n.classList.contains('is-hide-right')), true, '默认应先收起右栏以保持二栏宽敞阅读态');
  await page.locator('.wk-mast button[aria-label="打开右栏"]').click();
  await page.waitForSelector('.wk-filehead');
  const alignCheck = await page.evaluate(() => {
    const r = (sel) => document.querySelector(sel)?.getBoundingClientRect();
    const newSessionTxt = [...document.querySelectorAll('.wk-navbtn span')].find((s) => s.textContent === '新会话')?.getBoundingClientRect();
    const overviewTxt = [...document.querySelectorAll('.wk-navbtn span')].find((s) => s.textContent === '总览')?.getBoundingClientRect();
    const artTxt = [...document.querySelectorAll('.wk-navbtn span')].find((s) => s.textContent === '产物')?.getBoundingClientRect();
    const deliveryTxt = document.querySelector('.wk-navbody > .wk-thread.is-tasklink .wk-ell')?.getBoundingClientRect();
    const projectTxt = document.querySelector('.wk-project .wk-ell')?.getBoundingClientRect();
    const fileHead = r('.wk-filehead');
    const fileLabel = r('.wk-filename .wk-filelabel');
    const fileBtn = r('.wk-filename');
    const hereThread = document.querySelector('.wk-projectthreads .wk-thread.is-here');
    const hereCs = hereThread ? getComputedStyle(hereThread) : null;
    const colsSvg = document.querySelector('.wk-mast button[aria-label="并排复核"] svg')?.innerHTML || '';
    const sideCloseSvg = document.querySelector('.wk-mast button[aria-label="收起右栏"] svg')?.innerHTML || '';
    return {
      newX: newSessionTxt?.left,
      overX: overviewTxt?.left,
      artX: artTxt?.left,
      delivX: deliveryTxt?.left,
      projX: projectTxt?.left,
      fileLabelGap: fileLabel && fileHead ? fileLabel.left - fileHead.left : 999,
      fileBtnJustify: document.querySelector('.wk-filename') ? getComputedStyle(document.querySelector('.wk-filename')).justifyContent : '',
      hereBg: hereCs?.backgroundColor || '',
      hereIndent: hereCs?.paddingLeft || '',
      colsSvg,
      sideCloseSvg,
      navRightDiff: fileBtn ? Math.abs(fileBtn.left - fileHead.left) : 999,
    };
  });
  assert.ok(Math.abs(alignCheck.artX - alignCheck.overX) <= 1.5, `产物导航不能居中，实际 left diff=${alignCheck.artX - alignCheck.overX}`);
  assert.ok(Math.abs(alignCheck.newX - alignCheck.artX) <= 1.5, '左侧导航文字必须左边缘对齐');
  assert.ok(Math.abs(alignCheck.projX - alignCheck.artX) <= 1.5, '项目名称应与上方导航文字左对齐');
  assert.ok(Math.abs(alignCheck.delivX - alignCheck.artX) <= 1.5, '顶层小夏委托文字应与导航左对齐');
  assert.ok(['flex-start', 'flow-start', 'start'].includes(alignCheck.fileBtnJustify), `右侧文件名按钮必须左对齐，实际 ${alignCheck.fileBtnJustify}`);
  assert.ok(alignCheck.fileLabelGap < 90, `文件名应靠左而非居中，实际偏移 ${alignCheck.fileLabelGap}`);
  assert.notEqual(alignCheck.hereBg, 'rgba(0, 0, 0, 0)', '选中会话必须保留明确选中底色');
  assert.equal(alignCheck.hereIndent, '16px', '项目下双行会话缩进应保持紧凑 16px');
  assert.notEqual(alignCheck.colsSvg, alignCheck.sideCloseSvg, '并排复核与右栏开关图标不可雷同');
  await page.locator('.wk-projectthreads [data-wk-thread="env-mac:th-a"]').click();
  await page.waitForFunction(() => document.querySelector('.wk-s-msg')?.textContent?.includes('env-mac/th-a'));

  // 2) 右栏 Diff：full=1 请求、轮次切换、文件折叠、行号与加减色、选中代码行号引用问小夏 + 草稿隔离 + Esc 返回
  await page.waitForSelector('.wk-codeLine.is-add');
  assert.ok(diffCalls.some((c) => c.tid === 'th-a' && c.env === 'env-mac' && c.full === '1'), '必须带 full=1 请求原轮完整 diff');
  assert.ok(await page.locator('.wk-diff-note').isVisible(), '截断提示应如实呈现');

  await page.locator('.wk-turn-select').selectOption('1');
  await page.waitForSelector('.wk-file[data-path="hakoniwa/static/space/workshop-desk.css"]');
  assert.ok(diffCalls.some((c) => c.toTurn === 1 && c.full === '1'));

  // 滚动、开关右栏、20s 刷新均不得重置 diff 阅读位置，且右栏关闭/打开切换图标有区分
  await page.evaluate(() => { document.querySelector('.wk-detail').scrollTop = 180; });
  await page.locator('.wk-mast button[aria-label="收起右栏"]').click();
  await page.waitForFunction(() => document.querySelector('.wk-desk').classList.contains('is-hide-right'));
  const sideOpenSvg = await page.evaluate(() => document.querySelector('.wk-mast button[aria-label="打开右栏"] svg')?.innerHTML || '');
  const colsSvgClosed = await page.evaluate(() => document.querySelector('.wk-mast button[aria-label="并排复核"] svg')?.innerHTML || '');
  assert.ok(sideOpenSvg.length > 0 && colsSvgClosed.length > 0);
  assert.notEqual(sideOpenSvg, colsSvgClosed, '收起后打开右栏与并排复核图标不得雷同');
  await page.locator('.wk-mast button[aria-label="打开右栏"]').click();
  await page.waitForFunction(() => document.querySelector('.wk-detail').scrollTop === 180);
  await page.locator('.wk-navbottom button[aria-label="刷新"]').click();
  await page.waitForTimeout(120);
  assert.equal(await page.evaluate(() => document.querySelector('.wk-detail').scrollTop), 180, '刷新 overview 不得重置 diff 阅读滚动位置');

  await page.locator('.wk-tabs .wk-tab', { hasText: '委托' }).click();
  await page.waitForSelector('.wk-step');
  await page.locator('.wk-tabs .wk-tab', { hasText: '产物' }).click();
  await page.waitForSelector('.wk-art-row');
  await page.locator('.wk-tabs .wk-tab', { hasText: '改动' }).click();
  await page.waitForSelector('.wk-codeLine');
  await page.waitForFunction(() => document.querySelector('.wk-detail').scrollTop === 180);

  // 文件折叠后再展开
  const firstFold = page.locator('.wk-file').first().locator('.wk-filename');
  await firstFold.click();
  assert.equal(await page.locator('.wk-file').first().locator('.wk-code').isHidden(), true);
  await firstFold.click();
  assert.equal(await page.locator('.wk-file').first().locator('.wk-code').isHidden(), false);

  // 给开发会话写草稿，然后选中 Diff 第 11 行按 C 问小夏，验证引用带行号且开发草稿保留，Esc 回来焦点回到开发输入区
  const devInput = page.locator('.wk-main .wk-s-input');
  await devInput.fill('开发草稿保留中');
  await page.locator('.wk-main').click({ position: { x: 20, y: 20 } });
  await page.evaluate(() => {
    const line = document.querySelector('.wk-file[data-path="hakoniwa/static/space/workshop-desk.js"] .wk-codeLine.is-add');
    const r = document.createRange();
    r.selectNodeContents(line);
    const sel = getSelection();
    sel.removeAllRanges();
    sel.addRange(r);
  });
  await page.keyboard.press('c');
  await page.waitForSelector('.hk-space-root.is-chat-summoned .sp-omni-input');
  const xiaCtx = await page.locator('.sp-omni-topic-chip').textContent();
  assert.match(xiaCtx, /workshop-desk\.js/, '小夏引用须带入文件名');
  assert.match(xiaCtx, /新 L11/, '小夏引用须带入精确行号');
  await page.locator('.sp-omni-input').fill('给小夏的问题草稿');
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('.hk-space-root').classList.contains('is-chat-summoned'));
  assert.equal(await devInput.inputValue(), '开发草稿保留中', 'Esc 回来后开发草稿不能被小夏草稿污染');
  assert.equal(await devInput.evaluate((n) => document.activeElement === n), true, 'Esc 回来后焦点须回到开发输入区');

  // 3) 并排复核（第二个 readOnly 实例）与手动旁览切换
  await page.locator('.wk-mast button[aria-label="并排复核"]').click();
  await page.waitForSelector('.wk-inspector .wk-s-wrap[data-readonly="true"]');
  assert.equal(await page.locator('.wk-inspector .wk-s-input').count(), 0, '右侧复核 readOnly 实例不得显示输入操作');
  await page.locator('.wk-peer-select').selectOption('env-wsl::th-b');
  await page.waitForFunction(() => document.querySelector('.wk-inspector .wk-s-msg')?.textContent?.includes('env-wsl/th-b'));

  // 4) 拖动与键盘调整右栏宽度并记住（缩屏仍受限、手机不受影响）、收起左栏、搜索与新会话
  const widthBefore = await page.locator('.wk-inspector').evaluate((el) => el.getBoundingClientRect().width);
  await page.locator('.wk-gutter').focus();
  await page.keyboard.press('ArrowLeft');
  const widthAfter = await page.locator('.wk-inspector').evaluate((el) => el.getBoundingClientRect().width);
  assert.ok(widthAfter > widthBefore, '键盘调整分隔条须增大右栏宽度');
  const savedRightPx = await page.evaluate(() => Number(localStorage.getItem('hk.t3.desk-right-width')));
  assert.ok(Math.abs(savedRightPx - Math.round(widthAfter)) <= 2, '调整右栏宽度后须持久记住');
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.wk-desk:not([hidden]) .wk-s-wrap');
  await page.locator('.wk-mast button[aria-label="打开右栏"]').click();
  await page.waitForFunction(() => !document.querySelector('.wk-desk').classList.contains('is-hide-right'));
  const widthReloaded = await page.locator('.wk-inspector').evaluate((el) => el.getBoundingClientRect().width);
  assert.ok(Math.abs(widthReloaded - widthAfter) <= 2, `刷新后须记住桌面右栏宽度，期望 ${widthAfter} 实际 ${widthReloaded}`);
  await page.evaluate(() => { localStorage.removeItem('hk.t3.desk-right-width'); });

  await page.locator('.wk-brand button[aria-label="搜索会话"]').click();
  await page.waitForSelector('.wk-dialog[open] input.wk-control');
  await page.locator('.wk-dialog input.wk-control').fill('nenrin');
  await page.waitForSelector('.wk-dialog .wk-opt');
  await page.keyboard.press('Escape');
  await page.waitForSelector('.wk-dialog', { state: 'hidden' });

  await page.locator('.wk-brand button[aria-label="收起项目栏"]').click();
  assert.equal(await page.locator('.wk-desk').evaluate((n) => n.classList.contains('is-hide-nav')), true);
  await page.locator('.wk-mast button[aria-label="打开项目栏"]').click();
  assert.equal(await page.locator('.wk-desk').evaluate((n) => n.classList.contains('is-hide-nav')), false);

  await page.locator('.wk-navmenu button', { hasText: '新会话' }).click();
  await page.waitForSelector('.wk-dialog[open]');
  await page.locator('.wk-dialog textarea').fill('新增工坊回归校验任务');
  await page.locator('.wk-dialog .wk-primary').click();
  await page.waitForFunction(() => document.querySelector('.wk-mast h1')?.textContent?.includes('新增工坊回归校验任务'));
  assert.equal(startCalls.length, 1);

  // 5) 手机 390px 与 320px：.wk-main 局部层叠上下文防子浮钮穿盖右栏、标题单行省略、可操作热区不缩水、Esc 收起全屏右侧栏、抽屉、IME 组字保护、零横向溢出
  const mainIsolation = await page.evaluate(() => {
    const cs = getComputedStyle(document.querySelector('.wk-main'));
    return { pos: cs.position, z: cs.zIndex, iso: cs.isolation };
  });
  assert.equal(mainIsolation.pos, 'relative');
  assert.equal(mainIsolation.z, '0');
  assert.equal(mainIsolation.iso, 'isolate');
  for (const vp of [{ width: 390, height: 844 }, { width: 320, height: 568 }]) {
    await page.setViewportSize(vp);
    await page.waitForTimeout(80);
    const mob = await page.evaluate(() => {
      const h1 = document.querySelector('.wk-mast h1');
      const h1Rect = h1.getBoundingClientRect();
      const h1Cs = getComputedStyle(h1);
      const btns = [...document.querySelectorAll('.wk-mast button, .wk-tabs button, .wk-toolbar button')].filter((b) => !b.hidden && b.getBoundingClientRect().width > 0);
      const minBtn = Math.min(...btns.map((b) => Math.min(b.getBoundingClientRect().width, b.getBoundingClientRect().height)));
      const tabsOverflow = [...document.querySelectorAll('.wk-tabs .wk-tab')].some((b) => b.getBoundingClientRect().right > window.innerWidth + 1);
      return {
        overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        h1Height: h1Rect.height,
        h1Wrap: h1Cs.whiteSpace,
        minBtn,
        tabsOverflow,
      };
    });
    assert.ok(mob.overflow <= 0, `视口 ${vp.width}px 不得横向溢出，实际 ${mob.overflow}`);
    assert.ok(mob.h1Height < 30, `视口 ${vp.width}px 标题必须单行省略，实际高度 ${mob.h1Height}`);
    assert.equal(mob.h1Wrap, 'nowrap', `视口 ${vp.width}px 标题不可折行`);
    assert.ok(mob.minBtn >= 34, `视口 ${vp.width}px 按钮点击焦点热区不得小于 34px，实际 ${mob.minBtn}`);
    assert.equal(mob.tabsOverflow, false, `视口 ${vp.width}px 右栏标签页不可溢出视口`);
    if (process.env.WK_CAPTURE_DIR) {
      await page.screenshot({ path: path.join(process.env.WK_CAPTURE_DIR, `mobile-${vp.width}.png`) });
    }
  }
  // 桌面切到手机时若右栏还开着，Esc 先关全屏右栏
  assert.equal(await page.locator('.wk-desk').evaluate((n) => n.classList.contains('is-hide-right')), false);
  await page.keyboard.press('Escape');
  assert.equal(await page.locator('.wk-desk').evaluate((n) => n.classList.contains('is-hide-right')), true);

  await page.locator('.wk-mast button[aria-label="打开项目栏"]').click();
  assert.equal(await page.locator('.wk-desk').evaluate((n) => n.classList.contains('is-drawer')), true);
  await page.keyboard.press('Escape');
  assert.equal(await page.locator('.wk-desk').evaluate((n) => n.classList.contains('is-drawer')), false);

  // IME 组字态按键不得误触发 C / Esc
  await devInput.focus();
  await devInput.evaluate((n) => n.dispatchEvent(new KeyboardEvent('keydown', { key: 'c', isComposing: true, bubbles: true, cancelable: true })));
  assert.equal(await page.locator('.hk-space-root.is-chat-summoned').count(), 0, 'IME 组字态不得唤起小夏');

  // 6) 一步切到快览模式，且 session.hide() 被调用；从历史遗留 ?mode=embed 链接自动归一到三栏工作台，且不在 overview 前100的深链也能正常打开
  await page.setViewportSize({ width: 1440, height: 900 });
  const hidesBefore = await page.evaluate(() => window.__wkSessionCalls.hides.length);
  await page.locator('.wk-navbottom button[aria-label="切到旧快览"]').click();
  await page.waitForSelector('.wk-desk', { state: 'hidden' });
  const hidesAfter = await page.evaluate(() => window.__wkSessionCalls.hides.length);
  assert.ok(hidesAfter > hidesBefore, '离开工作台模式须调用 session.hide()');
  assert.equal(await page.evaluate(() => localStorage.getItem('hk.t3.view-mode')), 'cards');

  // 7) 带 env+thread 深链到不在 overview 的真实会话：从旧 ?mode=embed 自动归一进三栏工作台 -> 读取 meta -> 不退回列表首位 -> 手机标题单行省略
  await page.goto(`${baseUrl}/shell-harness.html#/space/workshop?thread=th-off&env=env-mac&mode=embed`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('html[data-space-ready="1"]');
  await page.waitForSelector('.wk-desk:not([hidden]) .wk-s-wrap');
  assert.equal(await page.locator('iframe.sp-t3-frame').count(), 0, '旧 /t3-app/ iframe 已退役，不应再挂载');
  await page.waitForFunction(() => document.querySelector('.wk-mast h1')?.textContent?.includes('不在前百的深链会话'));
  const offOpen = await page.evaluate(() => window.__wkSessionCalls.opens.at(-1));
  assert.equal(offOpen.envId, 'env-mac');
  assert.equal(offOpen.threadId, 'th-off');
  await page.locator('.wk-navbottom button[aria-label="刷新"]').click();
  await page.waitForTimeout(150);
  assert.match(await page.locator('.wk-mast h1').textContent(), /不在前百的深链会话/, '列表刷新不得改投其它会话');
  await page.setViewportSize({ width: 390, height: 844 });
  const offMobH1 = await page.locator('.wk-mast h1').evaluate((n) => n.getBoundingClientRect().height);
  assert.ok(offMobH1 < 30, `不在前百的长标题在 390px 须单行省略，实际高度 ${offMobH1}`);
  if (process.env.WK_CAPTURE_DIR) {
    await page.screenshot({ path: path.join(process.env.WK_CAPTURE_DIR, 'mobile-390-offoverview.png') });
  }
  await page.setViewportSize({ width: 1440, height: 900 });

  // 8) 元信息失败如实显示“状态不明”，不替换选中；缺 env 且有重名 thread 时不猜第一条并可手动点选
  await page.goto(`${baseUrl}/shell-harness.html#/space/workshop?thread=th-err&env=env-mac`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.wk-desk:not([hidden]) .wk-s-wrap');
  await page.waitForFunction(() => document.querySelector('.wk-mast')?.textContent?.includes('状态不明'));
  assert.match(await page.locator('.wk-mast').textContent(), /状态不明/);
  await page.locator('.wk-navbottom button[aria-label="刷新"]').click();
  await page.waitForTimeout(150);
  assert.equal(await page.evaluate(() => window.__wkSessionCalls.opens.at(-1).threadId), 'th-err');

  await page.goto(`${baseUrl}/shell-harness.html#/space/workshop?thread=th-dup`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.wk-empty-card');
  assert.match(await page.locator('.wk-empty-card').textContent(), /缺少设备标识/);
  await page.locator('.wk-empty-card button', { hasText: /WSL/ }).click();
  await page.waitForSelector('.wk-desk:not([hidden]) .wk-s-wrap');
  assert.equal(await page.evaluate(() => window.__wkSessionCalls.opens.at(-1).envId), 'env-wsl');
  assert.equal(await page.evaluate(() => window.__wkSessionCalls.opens.at(-1).threadId), 'th-dup');

  // 9) 已打开会话 A 时，「新会话 → 委托小夏」与侧栏全新「委托」必须按 scope:{area:'workshop',object:''} 显式独立：
  //    不能带 A 的引用标签、不能继承 A 的 focus、不能覆盖 A 已有小夏草稿；而当前「请小夏跟进这件事」保持绑定目标
  await page.goto(`${baseUrl}/shell-harness.html#/space/workshop?thread=th-a&env=env-mac`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.wk-desk:not([hidden]) .wk-s-wrap');
  await page.waitForFunction(() => document.querySelector('.wk-mast h1')?.textContent?.includes('跨设备草稿恢复'));

  // 先在会话 A 打开小夏，留下 A 的独立草稿（scope=env-mac:th-a）
  await page.locator('.wk-main .wk-s-ask-btn').click();
  await page.waitForSelector('.hk-space-root.is-chat-summoned .sp-omni-input');
  await page.locator('.sp-omni-input').fill('A 的既有小夏草稿');
  assert.match(await page.locator('.sp-omni-topic-chip').textContent(), /跨设备草稿恢复/);
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('.hk-space-root').classList.contains('is-chat-summoned'));

  // 从工坊点「新会话」-> 切项目「年轮」-> 写全新目标 -> 点「委托小夏」
  await page.locator('.wk-navmenu button', { hasText: '新会话' }).click();
  await page.waitForSelector('.wk-dialog[open]');
  await page.locator('.wk-dialog select[aria-label="选择项目"]').selectOption('年轮');
  await page.locator('.wk-dialog textarea').fill('独立重构年轮索引');
  await page.locator('.wk-dialog button', { hasText: '委托小夏' }).click();
  await page.waitForSelector('.hk-space-root.is-chat-summoned .sp-omni-input');

  const newDelivUi = await page.evaluate(() => ({
    topicHidden: document.querySelector('.sp-omni-topic-chip')?.hidden,
    inputVal: document.querySelector('.sp-omni-input')?.value || '',
  }));
  assert.equal(newDelivUi.topicHidden, true, '新会话委托小夏绝不能显示旧会话 A 的引用标签');
  assert.equal(newDelivUi.inputVal, '帮我安排推进「年轮」：独立重构年轮索引', '新目标与选择项目须准确预填');

  const dismissAsk = async () => {
    await page.keyboard.press('Escape');
    await page.waitForTimeout(40);
    if (await page.evaluate(() => document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'))) {
      await page.keyboard.press('Escape');
    }
    await page.waitForFunction(() => !document.querySelector('.hk-space-root').classList.contains('is-chat-summoned'));
  };
  await Promise.all([
    page.waitForResponse((r) => r.url().includes('/api/chat/bubble') && r.request().method() === 'POST'),
    page.locator('.sp-omni-input').press('Enter'),
  ]);
  await page.waitForFunction(() => document.querySelector('.sp-omni-dock')?.textContent?.includes('收到啦'));
  const sentNewDelegate = bubbleCalls.at(-1);
  assert.deepEqual(sentNewDelegate.scope, { area: 'workshop', object: '' }, '新会话委托须按 {area:"workshop",object:""} 独立');
  assert.ok(!sentNewDelegate.focus?.id && sentNewDelegate.focus?.kind !== 't3_thread', '不能继承旧会话 A 的 focus');
  assert.equal(sentNewDelegate.focus?.project, '年轮', '新委托须保留所选项目');

  // Esc 关掉小夏并重新用会话 A 触发：验证 A 原有草稿未被覆盖
  await dismissAsk();
  await page.locator('.wk-main .wk-s-ask-btn').click();
  await page.waitForSelector('.hk-space-root.is-chat-summoned .sp-omni-input');
  assert.equal(await page.locator('.sp-omni-input').inputValue(), 'A 的既有小夏草稿', 'A 的已有小夏草稿不能被新委托覆盖');
  assert.match(await page.locator('.sp-omni-topic-chip').textContent(), /跨设备草稿恢复/);
  await dismissAsk();

  // 侧栏「小夏的委托 → 委托」同样独立且清标签
  await page.locator('.wk-navcaption button[title="请小夏跟进新事项"]').click();
  await page.waitForSelector('.hk-space-root.is-chat-summoned .sp-omni-input');
  assert.equal(await page.locator('.sp-omni-topic-chip').evaluate((n) => n.hidden), true, '侧栏全新委托不显示会话 A 标签');
  assert.equal(await page.locator('.sp-omni-input').inputValue(), '', '侧栏全新委托不继承 A 的草稿');
  await page.locator('.sp-omni-input').fill('侧栏发起全新委托');
  await Promise.all([
    page.waitForResponse((r) => r.url().includes('/api/chat/bubble') && r.request().method() === 'POST'),
    page.locator('.sp-omni-input').press('Enter'),
  ]);
  await page.waitForFunction(() => document.querySelector('.sp-omni-dock')?.textContent?.includes('收到啦'));
  const sentSideDelegate = bubbleCalls.at(-1);
  assert.deepEqual(sentSideDelegate.scope, { area: 'workshop', object: '' });
  assert.ok(!sentSideDelegate.focus?.id && sentSideDelegate.focus?.kind !== 't3_thread');
  await dismissAsk();

  // 对没有多步交付单的当前会话 B 点「请小夏跟进这件事」须保持明确绑定
  await page.locator('.wk-projectthreads [data-wk-thread="env-wsl:th-b"]').click();
  await page.waitForFunction(() => document.querySelector('.wk-s-msg')?.textContent?.includes('env-wsl/th-b'));
  if (await page.locator('.wk-desk').evaluate((n) => n.classList.contains('is-hide-right'))) {
    await page.locator('.wk-mast button[aria-label="打开右栏"]').click();
  }
  await page.locator('.wk-tabs .wk-tab', { hasText: '委托' }).click();
  await page.locator('.wk-detail button', { hasText: '请小夏跟进这件事' }).click();
  await page.waitForSelector('.hk-space-root.is-chat-summoned .sp-omni-topic-chip');
  assert.match(await page.locator('.sp-omni-topic-chip').textContent(), /跨设备草稿恢复/);
  await page.locator('.sp-omni-input').fill('跟进 B 事务');
  await Promise.all([
    page.waitForResponse((r) => r.url().includes('/api/chat/bubble') && r.request().method() === 'POST'),
    page.locator('.sp-omni-input').press('Enter'),
  ]);
  await page.waitForFunction(() => document.querySelector('.sp-omni-dock')?.textContent?.includes('收到啦'));
  assert.equal(bubbleCalls.at(-1).scope.object, 'env-wsl:th-b', '请小夏跟进这件事须明确绑定当前会话');
  await dismissAsk();

  // 10) 新会话提交中防并发重复 + 开单结果不明时遵循「先核对再处理」，禁盲重发、禁改派小夏同一单
  const startCountBefore = startCalls.length;
  startBehavior = 'delay_ok';
  await page.locator('.wk-navmenu button', { hasText: '新会话' }).click();
  await page.waitForSelector('.wk-dialog[open]');
  await page.locator('.wk-dialog textarea').fill('防并发测试单');
  const submitBtn = page.locator('.wk-dialog button', { hasText: '启动会话' });
  await submitBtn.click();
  await page.waitForFunction(() => document.querySelector('.wk-dialog button.wk-primary')?.disabled === true);
  assert.equal(await page.locator('.wk-dialog button', { hasText: '委托小夏' }).isDisabled(), true, '提交中委托小夏也须锁定');
  assert.equal(await page.locator('.wk-dialog textarea').isDisabled(), true, '提交中输入框须锁定');
  await page.locator('.wk-dialog button.wk-primary').click({ force: true });
  assert.equal(startCalls.length, startCountBefore + 1, '提交中连点不得并发重复发起 start');
  releaseStartDelay?.();
  await page.waitForSelector('.wk-dialog', { state: 'hidden' });
  await page.waitForFunction(() => document.querySelector('.wk-mast h1')?.textContent?.includes('防并发测试单'));

  // 结果不明 -> 必须先提供「刷新核对列表」，不得出现盲重发或「委托小夏」按钮
  startBehavior = 'uncertain_missing';
  await page.locator('.wk-navmenu button', { hasText: '新会话' }).click();
  await page.waitForSelector('.wk-dialog[open]');
  await page.locator('.wk-dialog textarea').fill('结果不明核对单');
  await page.locator('.wk-dialog button', { hasText: '启动会话' }).click();
  await page.waitForSelector('.wk-dialog button:has-text("刷新核对列表")');
  const reqIdFirst = startCalls.at(-1).initial_message_id;
  assert.match(await page.locator('.wk-dialog [role="status"]').textContent(), new RegExp(reqIdFirst));
  assert.equal(await page.locator('.wk-dialog button', { hasText: '委托小夏' }).count(), 0, '结果不明时禁止改派小夏同一单');
  assert.equal(await page.locator('.wk-dialog button', { hasText: /重试|启动会话|补发/ }).count(), 0, '未核对前不得提供直接重发按钮');
  await page.locator('.wk-dialog button', { hasText: '刷新核对列表' }).click();
  await page.waitForSelector('.wk-dialog button:has-text("确认未建出，原号补发")');
  assert.equal(await page.locator('.wk-dialog button', { hasText: '委托小夏' }).count(), 0, '未重置前仍禁改派小夏');

  // 确认未建出后可原号补发，且复用相同 initial_message_id；若此时服务端其实已建成则下次核对可直接打开
  startBehavior = 'uncertain_created';
  await page.locator('.wk-dialog button', { hasText: '确认未建出，原号补发' }).click();
  await page.waitForSelector('.wk-dialog button:has-text("确认未建出，原号补发")', { state: 'detached' });
  assert.equal(startCalls.at(-1).initial_message_id, reqIdFirst, '原号补发必须复用同一 initial_message_id');
  await page.evaluate(() => {
    const dlg = document.querySelector('.wk-dialog');
    const orig = dlg.close.bind(dlg);
    dlg.close = function (...a) {
      console.log('LIVE_DLG_CLOSE:', new Error().stack);
      return orig(...a);
    };
  });
  await page.locator('.wk-dialog button', { hasText: '刷新核对列表' }).click();
  await page.waitForSelector('.wk-dialog button:has-text("打开核对到的")');
  await page.locator('.wk-dialog button:has-text("打开核对到的")').click();
  await page.waitForSelector('.wk-dialog', { state: 'hidden' });
  await page.waitForFunction(() => window.__wkSessionCalls.opens.at(-1).threadId === 'th-reconciled-1');
  startBehavior = 'ok';

  assert.deepEqual(errors, [], `不应有页面脚本错误: ${errors.join('; ')}`);
  console.log('space_workshop_desk_behavior OK');
} finally {
  await browser.close();
  server.close();
}
