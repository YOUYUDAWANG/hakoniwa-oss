// 箱庭 · 工坊浮层弹窗 / 响应式抽屉 + 真实 workshop-session.js + Kettu 链接直达 & 边界回归测试
// 用法：WS_OVERLAY_SHOT_DIR=/tmp/shots node tests/space_workshop_overlay_behavior.mjs

import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = fileURLToPath(new URL('..', import.meta.url));
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOT_DIR = process.env.WS_OVERLAY_SHOT_DIR || '';
if (SHOT_DIR) fs.mkdirSync(SHOT_DIR, { recursive: true });

const MOCK_ASK_VIEW_JS = `
window.__askAppliedContexts = [];
export function createAskView({ openPage = null } = {}) {
  const root = document.createElement('section');
  root.className = 'sp-ask-mock';
  root.style.cssText = 'display:flex;flex-direction:column;height:100%;padding:56px 24px 16px;box-sizing:border-box;gap:12px;';

  const viewport = document.createElement('div');
  viewport.className = 'ask-viewport';
  viewport.style.cssText = 'flex:1;min-height:0;overflow:auto;display:flex;flex-direction:column;gap:14px;padding:12px 4px;';
  for (let i = 1; i <= 24; i++) {
    const bubble = document.createElement('article');
    bubble.className = 'ask-answer';
    bubble.style.cssText = 'padding:12px 14px;border-radius:12px;background:rgba(128,128,128,0.12);line-height:1.5;';
    bubble.textContent = '历史对话第 ' + i + ' 条：确认箱庭工坊跳转体验优化与 Kettu 回执直达会话，不丢现场滚动和输入草稿。';
    viewport.append(bubble);
    if (i === 12) {
      const receipt = document.createElement('article');
      receipt.className = 'ask-answer';
      receipt.style.cssText = 'padding:14px;border-radius:12px;background:rgba(217,119,6,0.14);display:flex;flex-wrap:wrap;gap:8px;align-items:center;';
      const receiptText = document.createElement('div');
      receiptText.style.width = '100%';
      receiptText.textContent = '【箱庭 · 跳转工坊优化】Kettu 会话已跑完并通过验证，点下方直达对应会话。';
      const mkBtn = (text, attr, payload) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'ask-link';
        b.dataset[attr] = '1';
        b.style.cssText = 'padding:6px 12px;border-radius:999px;border:1px solid currentColor;background:transparent;color:inherit;font:inherit;';
        b.textContent = text;
        b.onclick = () => openPage?.(payload);
        return b;
      };
      receipt.append(
        receiptText,
        mkBtn('去「工坊」看看 ›', 'testKettuGoto', { page: 'workshop', thread_id: 'sess-kettu-88', env_id: 'kettu-studio', label: '工坊' }),
        mkBtn('去「工坊（已归档）」看看 ›', 'testKettuMissing', { page: 'workshop', thread_id: 'sess-missing-404', env_id: 'kettu-studio', label: '工坊' }),
        mkBtn('去「工坊（缓存404）」看看 ›', 'testKettuCachedMissing', { page: 'workshop', thread_id: 'sess-cached-404', env_id: 'kettu-studio', label: '工坊' }),
        mkBtn('去「工坊（502异常）」看看 ›', 'testKettuErr', { page: 'workshop', thread_id: 'sess-502-err', env_id: 'kettu-studio', label: '工坊' }),
        mkBtn('去「工坊（启动前失败）」看看 ›', 'testKettuOverview', { page: 'workshop', env_id: 'kettu-studio', overview: true, label: '工坊' }),
      );
      viewport.append(receipt);
    }
  }

  const topicChip = document.createElement('div');
  topicChip.className = 'ask-topic-chip';
  topicChip.hidden = true;
  topicChip.style.cssText = 'font-size:12px;opacity:0.85;padding:4px 10px;border-radius:999px;background:rgba(217,119,6,0.18);align-self:flex-start;';

  const composer = document.createElement('div');
  composer.style.cssText = 'flex:none;display:flex;flex-direction:column;gap:6px;padding-top:8px;';
  const input = document.createElement('textarea');
  input.className = 'ask-input';
  input.rows = 2;
  input.placeholder = '和小夏继续聊…';
  input.style.cssText = 'width:100%;box-sizing:border-box;padding:10px 12px;border-radius:12px;border:1px solid rgba(128,128,128,0.3);background:rgba(128,128,128,0.08);color:inherit;font:inherit;';
  composer.append(topicChip, input);
  root.append(viewport, composer);

  return {
    root,
    reveal() {},
    hide() {},
    refresh() {},
    focus(prefill = '') {
      if (prefill && !input.value) input.value = prefill;
      input.focus({ preventScroll: true });
    },
    applyContext(ctx = {}) {
      window.__askAppliedContexts.push(ctx);
      const lbl = ctx?.title || ctx?.focus?.title || '';
      if (lbl) {
        topicChip.textContent = '在看：' + lbl;
        topicChip.hidden = false;
      }
      const p = String(ctx?.prompt || '').trim();
      if (p) input.value = input.value ? (input.value + '\\n' + p) : p;
      input.focus({ preventScroll: true });
    },
    isBusy: () => false,
    openRoot() {},
    openThread() {},
    dispose() {},
  };
}
`;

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
  window.__hkForceSpaceStream = false;
  import spaceView from '/static/space/space-shell.js';
  await spaceView(document.getElementById('host'));
  document.documentElement.dataset.spaceReady = '1';
</script>
</html>`;

const kettuThreads = [
  {
    thread_id: 'sess-kettu-88',
    environment_id: 'kettu-studio',
    environment_label: 'Mac Studio · Kettu',
    engine: 'kettu',
    project: '箱庭',
    title: '箱庭跳转工坊浮层改造（方案 B）',
    branch: 'fix/workshop-overlay-plan-b',
    status: 'completed',
    updated_at: '2026-12-19T02:40:00Z',
  },
  {
    thread_id: 'sess-kettu-99',
    environment_id: 'kettu-studio',
    environment_label: 'Mac Studio · Kettu',
    engine: 'kettu',
    project: '年轮',
    title: '年轮检索索引增量同步',
    branch: 'feat/nenrin-delta',
    status: 'running',
    updated_at: '2026-12-19T02:35:00Z',
  },
  {
    thread_id: 'sess-cached-404',
    environment_id: 'kettu-studio',
    environment_label: 'Mac Studio · Kettu',
    engine: 'kettu',
    project: '箱庭',
    title: '刚归档尚未移出快照的会话',
    branch: 'feat/archived-soon',
    status: 'completed',
    updated_at: '2026-12-19T02:30:00Z',
  },
];

const TYPES = { '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.png': 'image/png' };

let delayWorkshopCss = false;
let failWorkshopCss = false;
let failDelayedWorkshopCss = false;
let releaseWorkshopCss = null;
let cssDelayEntered = null;
let delayDetailOnceFor = '';
let releaseDelayedDetail = null;
let detailDelayEntered = null;
let archiveKettu88 = false;
const detailHits = [];
let activeStreams = 0;
let closedStreams = 0;

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  const json = (code, data) => {
    res.writeHead(code, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify(data));
  };

  if (url.pathname === '/favicon.ico') {
    res.writeHead(204);
    res.end();
    return;
  }
  if (url.pathname === '/shell-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(SHELL_HARNESS_HTML);
    return;
  }
  if (url.pathname === '/static/space/ask-view.js') {
    res.writeHead(200, { 'content-type': 'text/javascript; charset=utf-8' });
    res.end(MOCK_ASK_VIEW_JS);
    return;
  }
  if (url.pathname === '/static/space/space-t3.css' && failWorkshopCss) {
    res.writeHead(500, { 'content-type': 'text/plain; charset=utf-8' });
    res.end('css failed');
    return;
  }
  if (url.pathname === '/static/space/space-t3.css' && delayWorkshopCss) {
    const file = path.join(STATIC, 'space/space-t3.css');
    fs.readFile(file, (err, data) => {
      releaseWorkshopCss = () => {
        if (failDelayedWorkshopCss) {
          res.writeHead(500, { 'content-type': 'text/plain; charset=utf-8' });
          res.end('delayed css failed');
          return;
        }
        if (err) { res.writeHead(404); res.end(); return; }
        res.writeHead(200, { 'content-type': 'text/css; charset=utf-8' });
        res.end(data);
      };
      cssDelayEntered?.();
    });
    return;
  }
  if (url.pathname === '/api/t3/overview') {
    return json(200, {
      ok: true,
      configured: true,
      reachable: true,
      engine: 'kettu',
      kettu_online: true,
      kettu_agents: [{ id: 'antigravity', name: 'Antigravity', ready: true, models: [{ id: 'gemini-4-neon', label: 'Gemini Neon' }] }],
      sampled_at: '2026-12-19T02:45:00Z',
      environment: { id: 'kettu-studio', label: 'Mac Studio · Kettu', engine: 'kettu', online: true },
      peers: [{ environment_id: 'kettu-studio', label: 'Mac Studio · Kettu', connected: true, engine: 'kettu' }],
      projects: [{ project: '箱庭' }, { project: '年轮' }],
      threads: kettuThreads,
      deliveries: [],
    });
  }
  if (url.pathname === '/api/t3/capabilities') {
    return json(200, { ok: true, environment_id: 'kettu-studio', providers: [] });
  }
  if (url.pathname === '/api/workshop/artifacts') {
    return json(200, { ok: true, kinds: [], items: [], groups: [] });
  }
  const streamMatch = url.pathname.match(/^\/api\/t3\/threads\/([^/]+)\/stream$/);
  if (streamMatch) {
    activeStreams += 1;
    res.writeHead(200, { 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-cache' });
    res.write(': live\n\n');
    req.on('close', () => {
      activeStreams = Math.max(0, activeStreams - 1);
      closedStreams += 1;
    });
    return;
  }
  const detailMatch = url.pathname.match(/^\/api\/t3\/threads\/([^/]+)$/);
  if (detailMatch) {
    const tid = decodeURIComponent(detailMatch[1]);
    detailHits.push(tid);
    if (delayDetailOnceFor && tid === delayDetailOnceFor) {
      delayDetailOnceFor = '';
      releaseDelayedDetail = () => {
        const found = kettuThreads.find((t) => t.thread_id === tid);
        json(200, {
          meta: { ...found, run_count: 1, latest_run_id: 'r1' },
          messages: [{ id: 'm-delayed', run_id: 'r1', role: 'assistant', text: `延迟返回 ${tid}`, created_at: '2026-12-19T02:40:00Z' }],
          activities: [],
          pending_requests: [],
          queued_messages: [],
        });
      };
      detailDelayEntered?.();
      return;
    }
    if (tid === 'sess-missing-404' || tid === 'sess-cached-404' || (archiveKettu88 && tid === 'sess-kettu-88')) {
      return json(404, { error: 'thread_not_found', detail: '找不到对应的 Mac Studio Kettu 会话' });
    }
    if (tid === 'sess-502-err') {
      return json(502, { error: 't3_thread', detail: 'Method not found: detail' });
    }
    const found = kettuThreads.find((t) => t.thread_id === tid);
    if (!found) return json(404, { error: 'thread_not_found', detail: 'Session not found' });
    return json(200, {
      meta: { ...found, run_count: 1, latest_run_id: 'r1', ...(found.status === 'running' ? { active_run_id: 'r1' } : {}) },
      messages: [
        { id: 'm1', run_id: 'r1', role: 'user', text: '把跳转工坊改成浮层弹窗并补齐 Kettu 直达链接。', created_at: '2026-12-19T02:38:00Z' },
        { id: 'm2', run_id: 'r1', role: 'assistant', text: `已完成「${found.title}」，点击回执可直达 ${found.thread_id} 且按 Esc 秒回原聊天。`, created_at: '2026-12-19T02:40:00Z' },
      ],
      activities: [],
      pending_requests: [],
      queued_messages: [],
    });
  }
  if (url.pathname === '/api/space/stream') {
    res.writeHead(200, { 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-cache' });
    res.write(': ok\n\n');
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    return json(200, { ok: true, items: [], threads: 0, sessions: [], manifest: { lead_compass: null, curated_cards: [], workshop_strip: { active_count: 0, items: [] }, shield_whisper: { text: '' } } });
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
  // 0) P1-01 冷启动延迟 CSS 加载期间按 ESC 取消：确认延迟请求确实进入，按 ESC 后释放，绝不弹出、绝无副作用
  const cancelPage = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  cancelPage.setDefaultTimeout(8000);
  await cancelPage.goto(`${baseUrl}/shell-harness.html#/space/talk`, { waitUntil: 'domcontentloaded' });
  await cancelPage.waitForSelector('html[data-space-ready="1"]');
  const hitsBeforeCancel = detailHits.length;
  delayWorkshopCss = true;
  const cssEnteredPromise = new Promise((r) => { cssDelayEntered = r; });
  await cancelPage.locator('[data-test-kettu-goto="1"]').click();
  await cssEnteredPromise;
  assert.equal(typeof releaseWorkshopCss, 'function', '延迟 CSS 请求必须真实进入拦截器');
  await cancelPage.keyboard.press('Escape');
  await cancelPage.waitForTimeout(40);
  releaseWorkshopCss();
  releaseWorkshopCss = null;
  delayWorkshopCss = false;
  await cancelPage.waitForTimeout(250);
  assert.equal(await cancelPage.locator('.sp-ws-overlay[data-open="true"]').count(), 0, 'CSS 加载期间按 ESC 取消后不得在加载结束时弹出');
  assert.equal(detailHits.length, hitsBeforeCancel, '加载期间取消后不得触发 t3Instance.reveal 详情请求');
  await cancelPage.close();

  // 0b) P1-04 必需工坊 CSS 加载失败：绝不挂载无样式浮层、绝不锁定背景 inert、并弹出明确错误提示
  const cssFailPage = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  cssFailPage.setDefaultTimeout(8000);
  await cssFailPage.goto(`${baseUrl}/shell-harness.html#/space/talk`, { waitUntil: 'domcontentloaded' });
  await cssFailPage.waitForSelector('html[data-space-ready="1"]');
  failWorkshopCss = true;
  await cssFailPage.locator('[data-test-kettu-goto="1"]').click();
  await cssFailPage.waitForFunction(() => document.querySelector('#toast-host')?.textContent?.includes('工坊加载失败'));
  const failState = await cssFailPage.evaluate(() => ({
    overlayOpen: Boolean(document.querySelector('.sp-ws-overlay[data-open="true"]')),
    stageInert: Boolean(document.querySelector('.sp-stage-main')?.inert),
  }));
  assert.equal(failState.overlayOpen, false, 'CSS 加载失败不得挂载浮层');
  assert.equal(failState.stageInert, false, 'CSS 加载失败不得锁定底层背景 inert');
  failWorkshopCss = false;
  await cssFailPage.close();

  // 0c) P1-01 预加载（required:false）与浮层打开（required:true）共享同一在途 CSS 请求并失败：仍须拒绝并提示，绝不放行无样式浮层
  const prefetchFailPage = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  prefetchFailPage.setDefaultTimeout(8000);
  await prefetchFailPage.goto(`${baseUrl}/shell-harness.html#/space/talk`, { waitUntil: 'domcontentloaded' });
  await prefetchFailPage.waitForSelector('html[data-space-ready="1"]');
  delayWorkshopCss = true;
  failDelayedWorkshopCss = true;
  const prefetchEntered = new Promise((r) => { cssDelayEntered = r; });
  await prefetchFailPage.locator('.sp-posture-tab[data-posture-tab="workshop"]').hover();
  await prefetchEntered;
  await prefetchFailPage.locator('[data-test-kettu-goto="1"]').click();
  await prefetchFailPage.waitForTimeout(40);
  releaseWorkshopCss?.();
  releaseWorkshopCss = null;
  delayWorkshopCss = false;
  failDelayedWorkshopCss = false;
  await prefetchFailPage.waitForFunction(() => document.querySelector('#toast-host')?.textContent?.includes('工坊加载失败'));
  const pfState = await prefetchFailPage.evaluate(() => ({
    overlayOpen: Boolean(document.querySelector('.sp-ws-overlay[data-open="true"]')),
    stageInert: Boolean(document.querySelector('.sp-stage-main')?.inert),
  }));
  assert.equal(pfState.overlayOpen, false, '预加载共享在途 CSS 失败时绝不可放行浮层');
  assert.equal(pfState.stageInert, false, '预加载共享在途 CSS 失败时绝不可锁定背景 inert');
  await prefetchFailPage.close();

  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(8000);
  const pageErrors = [];
  const consoleErrors = [];
  const unexpectedErrors = [];
  page.on('pageerror', (e) => pageErrors.push(e.message));
  page.on('response', (resp) => {
    const st = resp.status();
    const u = resp.url();
    if (st >= 400 && !u.includes('sess-missing-404') && !u.includes('sess-cached-404') && !u.includes('sess-502-err') && !(archiveKettu88 && u.includes('sess-kettu-88'))) {
      unexpectedErrors.push(`${st} ${u}`);
    }
  });
  page.on('console', (msg) => {
    if (msg.type() !== 'error') return;
    const loc = msg.location()?.url || '';
    if (loc.includes('sess-missing-404') || loc.includes('sess-cached-404') || loc.includes('sess-502-err') || (archiveKettu88 && loc.includes('sess-kettu-88'))) return;
    consoleErrors.push(`${msg.text()} (${loc})`);
  });

  // 1) 桌面 1440px 深色：在整页对话中滚到中途（非底端）并保留输入草稿，点 Kettu 回执用真实 workshop-session.js 打开浮层
  await page.goto(`${baseUrl}/shell-harness.html#/space/talk`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('html[data-space-ready="1"]');
  await page.waitForSelector('.ask-viewport');

  await page.locator('.ask-input').fill('还没发完的聊天草稿 123');
  const scrollBefore = await page.evaluate(() => {
    const vp = document.querySelector('.ask-viewport');
    const mid = Math.round((vp.scrollHeight - vp.clientHeight) * 0.48);
    vp.scrollTop = mid;
    return vp.scrollTop;
  });
  assert.ok(scrollBefore > 120, `中途滚动位置应 >120，实际 ${scrollBefore}`);

  await page.locator('[data-test-kettu-goto="1"]').click();
  await page.waitForSelector('.sp-ws-overlay[data-open="true"] .wk-desk:not([hidden]) .wk-s-root');
  await page.waitForFunction(() => document.querySelector('.wk-s-root')?.textContent?.includes('sess-kettu-88'));

  const darkState = await page.evaluate(() => {
    const root = document.querySelector('.hk-space-root');
    const panel = document.querySelector('.sp-ws-overlay-panel');
    const paper = document.querySelector('.wk-desk .wk-paper');
    const rect = panel.getBoundingClientRect();
    return {
      posture: root.dataset.posture,
      hash: location.hash,
      theme: panel.dataset.theme,
      paperBg: getComputedStyle(paper).backgroundColor,
      panelWidth: rect.width,
      panelHeight: rect.height,
      stageInert: Boolean(document.querySelector('.sp-stage-main')?.inert),
      hasReturnBtnInMast: Boolean(document.querySelector('.wk-mast .wk-side-toggle[aria-label^="返回"]')),
    };
  });
  assert.equal(darkState.posture, 'talk', '打开工坊浮层不得切走主空间 posture');
  assert.equal(darkState.hash, '#/space/talk', '打开工坊浮层不得改写聊天 URL');
  assert.equal(darkState.theme, 'dark');
  assert.equal(darkState.paperBg, 'rgb(18, 17, 16)', '深色浮层工作台底色须为实心暖黑');
  assert.ok(darkState.panelWidth >= 1200 && darkState.panelHeight >= 700);
  assert.equal(darkState.stageInert, true, '浮层打开时底层舞台须 inert 隔离焦点');
  assert.equal(darkState.hasReturnBtnInMast, false);

  if (SHOT_DIR) {
    await page.waitForTimeout(200);
    await page.screenshot({ path: path.join(SHOT_DIR, '01-desktop-1440-dark-overlay.png') });
  }

  // 2) P1-06：在浮层内打开「产物」弹层（.sp-wa），按 1 次 ESC 只关产物，按 2 次 ESC 才关工坊浮层
  await page.locator('.wk-navmenu button', { hasText: '产物' }).click();
  await page.waitForSelector('.sp-wa[role="dialog"]');
  await page.keyboard.press('Escape');
  await page.waitForSelector('.sp-wa[role="dialog"]', { state: 'detached' });
  assert.equal(await page.locator('.sp-ws-overlay[data-open="true"]').count(), 1, '第一次 ESC 只应关闭产物弹层，保留工坊浮层');

  // 第 2 次 ESC 秒回原聊天，真实 SSE 流断开，中途滚动位置与输入草稿零丢失
  await page.keyboard.press('Escape');
  await page.waitForSelector('.sp-ws-overlay', { state: 'hidden' });
  await page.waitForTimeout(80);
  assert.equal(activeStreams, 0, '关闭工坊浮层必须断开真实 workshop-session SSE 流');
  const afterEsc = await page.evaluate(() => ({
    posture: document.querySelector('.hk-space-root').dataset.posture,
    scrollTop: document.querySelector('.ask-viewport').scrollTop,
    draft: document.querySelector('.ask-input').value,
    stageInert: Boolean(document.querySelector('.sp-stage-main')?.inert),
  }));
  assert.equal(afterEsc.posture, 'talk');
  assert.equal(afterEsc.scrollTop, scrollBefore, 'ESC 返回后聊天中途滚动位置必须零丢失');
  assert.equal(afterEsc.draft, '还没发完的聊天草稿 123', 'ESC 返回后聊天输入草稿必须零丢失');
  assert.equal(afterEsc.stageInert, false, '关闭浮层后底层舞台必须恢复可交互');

  if (SHOT_DIR) {
    await page.screenshot({ path: path.join(SHOT_DIR, '02-desktop-1440-after-esc-chat.png') });
  }

  // 3) 复用同一 t3Instance DOM 节点 + 防框选误关 + 点遮罩关闭
  const t3NodeMarker = await page.evaluate(() => {
    const n = document.querySelector('.sp-ws-overlay-body > .sp-t3-posture');
    n.__reuseMark = 'same-t3-instance';
    return Boolean(n);
  });
  assert.equal(t3NodeMarker, true);
  // 3b) P1-02：打开同一会话在详情完成前立即 ESC 中止，再次重开同一会话必须重新拉取详情并恢复可发送状态
  delayDetailOnceFor = 'sess-kettu-99';
  const detailEntered = new Promise((r) => { detailDelayEntered = r; });
  await page.evaluate(() => {
    window.dispatchEvent(new CustomEvent('hakoniwa:open-t3', {
      detail: { threadId: 'sess-kettu-99', envId: 'kettu-studio' },
    }));
  });
  await detailEntered;
  await page.keyboard.press('Escape');
  await page.waitForSelector('.sp-ws-overlay', { state: 'hidden' });
  releaseDelayedDetail?.();
  releaseDelayedDetail = null;
  await page.evaluate(() => {
    window.dispatchEvent(new CustomEvent('hakoniwa:open-t3', {
      detail: { threadId: 'sess-kettu-99', envId: 'kettu-studio' },
    }));
  });
  await page.waitForSelector('.sp-ws-overlay[data-open="true"] .wk-s-root');
  await page.waitForFunction(() => document.querySelector('.wk-s-root')?.textContent?.includes('sess-kettu-99'));
  await page.locator('.wk-s-root textarea').fill('测试发送按钮解锁');
  await page.waitForFunction(() => document.querySelector('.wk-s-send')?.disabled === false);
  await page.locator('.wk-s-root textarea').fill('');
  assert.equal(
    await page.evaluate(() => document.querySelector('.sp-ws-overlay-body > .sp-t3-posture')?.__reuseMark),
    'same-t3-instance',
    '二次打开必须复用同一个 t3Instance DOM 节点',
  );

  // 拖选出界不关，点遮罩关闭
  await page.mouse.move(720, 450);
  await page.mouse.down();
  await page.mouse.move(8, 450);
  await page.mouse.up();
  assert.equal(await page.locator('.sp-ws-overlay[data-open="true"]').count(), 1);
  await page.mouse.click(8, 450);
  await page.waitForSelector('.sp-ws-overlay', { state: 'hidden' });

  // 4) P1-03：启动前失败回执（overview: true, 仅有 env_id）在打开过会话后点击，必须落回总览而非旧会话
  await page.locator('[data-test-kettu-overview="1"]').click();
  await page.waitForSelector('.sp-ws-overlay[data-open="true"] .wk-empty-card');
  await page.locator('.sp-ws-overlay-btn.is-close').click();
  await page.waitForSelector('.sp-ws-overlay', { state: 'hidden' });

  // 5) P1-04A & P1-04B：真实 workshop-session.js 下的未缓存 404 + 已缓存 404 自动回退总览，而 502 Method not found 如实报错不吞掉
  await page.locator('[data-test-kettu-missing="1"]').click();
  await page.waitForSelector('.sp-ws-overlay[data-open="true"] .wk-empty-card');
  assert.equal(await page.locator('.wk-s-error-box').count(), 0, '未缓存 Kettu 404 回退总览不得出现错误红框');
  await page.keyboard.press('Escape');
  await page.waitForSelector('.sp-ws-overlay', { state: 'hidden' });

  await page.locator('[data-test-kettu-cached-missing="1"]').click();
  await page.waitForSelector('.sp-ws-overlay[data-open="true"] .wk-empty-card');
  assert.equal(await page.locator('.wk-s-error-box').count(), 0, '已缓存 Kettu 会话真实详情 404 也必须自动回退总览');
  await page.keyboard.press('Escape');
  await page.waitForSelector('.sp-ws-overlay', { state: 'hidden' });

  // 5c) P1-02：曾成功加载过的会话在关闭浮层后于服务端归档（404），再次打开须静默校验并自动回退总览
  await page.locator('[data-test-kettu-goto="1"]').click();
  await page.waitForSelector('.sp-ws-overlay[data-open="true"] .wk-s-root');
  await page.waitForFunction(() => document.querySelector('.wk-s-root')?.textContent?.includes('sess-kettu-88'));
  await page.keyboard.press('Escape');
  await page.waitForSelector('.sp-ws-overlay', { state: 'hidden' });
  archiveKettu88 = true;
  await page.locator('[data-test-kettu-goto="1"]').click();
  await page.waitForSelector('.sp-ws-overlay[data-open="true"] .wk-empty-card');
  assert.equal(await page.locator('.wk-s-error-box').count(), 0, '曾成功加载后失效的会话重开须自动回退总览且无错误红框');
  archiveKettu88 = false;
  await page.keyboard.press('Escape');
  await page.waitForSelector('.sp-ws-overlay', { state: 'hidden' });

  await page.locator('[data-test-kettu-err="1"]').click();
  await page.waitForSelector('.sp-ws-overlay[data-open="true"] .wk-s-error-box');
  assert.match(await page.locator('.wk-s-error-box').textContent(), /Method not found/);
  await page.locator('.wk-s-error-box button', { hasText: '回到总览' }).click();
  await page.waitForSelector('.sp-ws-overlay[data-open="true"] .wk-empty-card');
  await page.keyboard.press('Escape');
  await page.waitForSelector('.sp-ws-overlay', { state: 'hidden' });

  // 6) P1-05：整页聊天打开工坊浮层后，引用当前会话交回给聊天，保留原草稿且传递完整上下文
  await page.locator('[data-test-kettu-goto="1"]').click();
  await page.waitForSelector('.sp-ws-overlay[data-open="true"] .wk-s-root');
  await page.waitForFunction(() => document.querySelector('.wk-s-root')?.textContent?.includes('sess-kettu-88'));
  await page.keyboard.press('c');
  await page.waitForSelector('.sp-ws-overlay', { state: 'hidden' });
  const quoteHandoff = await page.evaluate(() => ({
    draft: document.querySelector('.ask-input')?.value || '',
    topicText: document.querySelector('.ask-topic-chip')?.textContent || '',
    ctx: window.__askAppliedContexts.at(-1) || null,
  }));
  assert.equal(quoteHandoff.draft, '还没发完的聊天草稿 123', '工坊引用回到聊天不得覆写已有草稿');
  assert.match(quoteHandoff.topicText, /箱庭跳转工坊浮层改造/, '聊天输入区须展示工坊引用主题');
  assert.equal(quoteHandoff.ctx?.scope?.object, 'kettu-studio:sess-kettu-88');

  // 7) 桌面 1440px 浅色模式验证 + 截图
  await page.locator('.sp-appearance-btn').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.hasAttribute('data-light-stage'));
  await page.locator('[data-test-kettu-goto="1"]').click();
  await page.waitForSelector('.sp-ws-overlay[data-open="true"] .wk-desk:not(.is-dark)');
  await page.waitForFunction(() => document.querySelector('.wk-s-root')?.textContent?.includes('sess-kettu-88'));
  if (SHOT_DIR) {
    await page.waitForTimeout(200);
    await page.screenshot({ path: path.join(SHOT_DIR, '03-desktop-1440-light-overlay.png') });
  }

  // 8) P2-01：浮层内切到 sess-kettu-99 后点「全页」展开，须直接进入 sess-kettu-99 而非旧的 sess-kettu-88，且切回聊天再开浮层仍复用同一实例
  await page.locator('.wk-projectthreads [data-wk-thread="kettu-studio:sess-kettu-99"]').click();
  await page.waitForFunction(() => document.querySelector('.wk-s-root')?.textContent?.includes('sess-kettu-99'));
  await page.locator('.sp-ws-overlay-btn[aria-label="在整页打开工坊"]').click();
  await page.waitForSelector('.sp-stage-main .wk-desk:not([hidden])');
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root').dataset.posture), 'workshop');
  assert.match(await page.locator('.wk-mast h1').textContent(), /年轮检索索引增量同步/, '全页展开须保持浮层内切换后的当前会话');
  assert.equal(
    await page.evaluate(() => document.querySelector('.sp-stage-main > .sp-t3-posture')?.__reuseMark),
    'same-t3-instance',
    '全页展开须复用同一 t3Instance',
  );

  // 切回聊天并再次用浮层打开
  await page.locator('.sp-posture-tab[data-posture-tab="talk"]').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root').dataset.posture === 'talk');
  await page.locator('[data-test-kettu-goto="1"]').click();
  await page.waitForSelector('.sp-ws-overlay[data-open="true"] .wk-s-root');
  assert.equal(
    await page.evaluate(() => document.querySelector('.sp-ws-overlay-body > .sp-t3-posture')?.__reuseMark),
    'same-t3-instance',
    '整页切回聊天后再次浮层打开仍须复用同一 t3Instance',
  );
  await page.keyboard.press('Escape');
  await page.waitForSelector('.sp-ws-overlay', { state: 'hidden' });

  // 9) P1-01：非聊天页（日历，1440px 支持 408px 侧边停靠）在深色与浅色两种外观下打开工坊浮层并呼出气泡小夏，均须压过浮层遮罩且可真实输入
  await page.locator('.sp-posture-tab[data-posture-tab="calendar"]').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root').dataset.posture === 'calendar');
  for (const modeName of ['light', 'dark']) {
    if (modeName === 'dark') {
      await page.locator('.sp-appearance-btn').click();
      await page.waitForFunction(() => !document.querySelector('.hk-space-root')?.hasAttribute('data-light-stage'));
    }
    await page.evaluate(() => {
      window.dispatchEvent(new CustomEvent('hakoniwa:open-t3', {
        detail: { threadId: 'sess-kettu-88', envId: 'kettu-studio' },
      }));
    });
    await page.waitForSelector('.sp-ws-overlay[data-open="true"] .wk-s-root');
    await page.keyboard.press('Meta+k');
    await page.waitForSelector('.hk-space-root.is-chat-summoned .sp-omni-dock .sp-omni-input');
    const zCheck = await page.evaluate(() => {
      const dock = document.querySelector('.sp-omni-dock');
      const cs = getComputedStyle(dock);
      return {
        omniZ: Number(cs.zIndex || 0),
        overlayZ: Number(getComputedStyle(document.querySelector('.sp-ws-overlay')).zIndex || 0),
        dockRectW: Math.round(dock.getBoundingClientRect().width),
      };
    });
    assert.ok(zCheck.omniZ > zCheck.overlayZ, `${modeName} 模式气泡 z-index(${zCheck.omniZ}) 必须高于工坊浮层(${zCheck.overlayZ})`);
    assert.ok(zCheck.dockRectW > 450, `${modeName} 模式浮层打开时气泡须退出 408px 侧边停靠，实际宽 ${zCheck.dockRectW}`);
    await page.locator('.sp-omni-input').click();
    await page.locator('.sp-omni-input').fill(`测试${modeName}气泡输入`);
    assert.equal(await page.locator('.sp-omni-input').inputValue(), `测试${modeName}气泡输入`);
    await page.locator('.sp-omni-input').fill('');
    await page.keyboard.press('Escape'); // 关气泡
    await page.waitForFunction(() => !document.querySelector('.hk-space-root').classList.contains('is-chat-summoned'));
    assert.equal(await page.locator('.sp-ws-overlay[data-open="true"]').count(), 1, '关气泡后工坊浮层保持打开');
    await page.keyboard.press('Escape'); // 关工坊浮层
    await page.waitForSelector('.sp-ws-overlay', { state: 'hidden' });
  }

  // 10) 移动端 390×844 布局验证（含高度、关闭按钮可视区及模拟软键盘 --hk-vv-top/height 偏移验证）
  await page.locator('.sp-posture-tab[data-posture-tab="talk"]').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root').dataset.posture === 'talk');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.evaluate(() => {
    window.dispatchEvent(new CustomEvent('hakoniwa:open-t3', {
      detail: { threadId: 'sess-kettu-88', envId: 'kettu-studio' },
    }));
  });
  await page.waitForSelector('.sp-ws-overlay[data-open="true"] .wk-s-root');
  await page.waitForTimeout(220);
  const mobileState = await page.evaluate(() => {
    const panel = document.querySelector('.sp-ws-overlay-panel');
    const close = document.querySelector('.sp-ws-overlay-btn.is-close');
    const pr = panel.getBoundingClientRect();
    const cr = close.getBoundingClientRect();
    return {
      panelWidth: Math.round(pr.width),
      panelHeight: Math.round(pr.height),
      scrollWidth: document.documentElement.scrollWidth,
      closeTop: Math.round(cr.top),
      closeBottom: Math.round(cr.bottom),
      closeW: Math.round(cr.width),
      closeH: Math.round(cr.height),
    };
  });
  assert.equal(mobileState.panelWidth, 390);
  assert.ok(mobileState.panelHeight >= 760 && mobileState.panelHeight <= 844, `390px 浮层高度异常: ${mobileState.panelHeight}`);
  assert.ok(mobileState.scrollWidth <= 390);
  assert.ok(mobileState.closeTop >= 0 && mobileState.closeBottom <= 100 && mobileState.closeW >= 44 && mobileState.closeH >= 44,
    `移动端关闭按钮须位于顶部可视区且 >=44px: ${JSON.stringify(mobileState)}`);

  // P2-03：模拟移动端软键盘弹出（visualViewport 高度收缩且 offsetTop > 0），验证关闭栏仍完整留在可视区内
  const vvCheck = await page.evaluate(() => {
    document.documentElement.style.setProperty('--hk-vv-top', '48px');
    document.documentElement.style.setProperty('--hk-vv-height', '460px');
    const cr = document.querySelector('.sp-ws-overlay-btn.is-close').getBoundingClientRect();
    const pr = document.querySelector('.sp-ws-overlay-panel').getBoundingClientRect();
    document.documentElement.style.removeProperty('--hk-vv-top');
    document.documentElement.style.removeProperty('--hk-vv-height');
    return { closeTop: Math.round(cr.top), closeBottom: Math.round(cr.bottom), panelBottom: Math.round(pr.bottom) };
  });
  assert.ok(vvCheck.closeTop >= 48 && vvCheck.closeBottom <= 508 && vvCheck.panelBottom <= 510,
    `软键盘偏移后关闭按钮须仍在可视视口 [48, 508] 内: ${JSON.stringify(vvCheck)}`);

  if (SHOT_DIR) {
    await page.waitForTimeout(200);
    await page.screenshot({ path: path.join(SHOT_DIR, '04-mobile-390-dark-overlay.png') });
  }
  await page.keyboard.press('Escape');
  await page.waitForSelector('.sp-ws-overlay', { state: 'hidden' });

  // 11) 独立新页冷启动直访 #/space/workshop?thread=sess-kettu-88&env=kettu-studio
  const directPage = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  directPage.setDefaultTimeout(8000);
  await directPage.goto(`${baseUrl}/shell-harness.html#/space/workshop?thread=sess-kettu-88&env=kettu-studio`, { waitUntil: 'domcontentloaded' });
  await directPage.waitForSelector('html[data-space-ready="1"]');
  await directPage.waitForSelector('.sp-stage-main .wk-desk:not([hidden]) .wk-s-root');
  await directPage.waitForFunction(() => document.querySelector('.wk-s-root')?.textContent?.includes('sess-kettu-88'));
  assert.equal(await directPage.evaluate(() => document.querySelector('.hk-space-root').dataset.posture), 'workshop');
  assert.equal(await directPage.locator('.sp-ws-overlay[data-open="true"]').count(), 0);
  await directPage.close();

  assert.deepEqual(unexpectedErrors, [], `不应有意外 4xx/5xx 请求: ${unexpectedErrors.join('; ')}`);
  assert.deepEqual(pageErrors, [], `不应有页面脚本错误: ${pageErrors.join('; ')}`);
  assert.deepEqual(consoleErrors, [], `不应有 Console error: ${consoleErrors.join('; ')}`);
  console.log(`space_workshop_overlay_behavior PASS (closedStreams=${closedStreams})`);
} finally {
  await browser.close();
  server.close();
}
