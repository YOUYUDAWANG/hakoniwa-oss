// 工坊未审单禁止合并 + 未审队列与排审入口真实浏览器回归测试
// 覆盖：
// 1. 工坊左侧「待审交付」队列与「总览」可见未审单及「排审 / 请求复查」入口；
// 2. 点开未审单（普通未审 / UI 缺真页验收）：「采纳上线」按钮可见但置灰禁用，明确显示原因，点击不发 /merge；
// 3. 点「排审 / 请求复查」发出 POST /api/dev/deliverables/{id}/request-review，按钮同步更新；
// 4. 点开已审通过单（state=ready, can_merge=true）：「采纳上线」恢复可用、隐藏阻断原因与排审按钮，确认后正常发 /merge。
// 用法：node tests/workshop_unreviewed_merge_gate_browser.mjs [可选截图目录]

import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOT_DIR = process.argv[2] || '';

const REASON_NORMAL = '普通功能改动尚未在当前提交完成一次独立审查，禁止跳过放行';
const REASON_PAGE = '界面改动缺少对应当前提交的实际打开页面或客户端验收证据，禁止放行';

const deliverables = [
  {
    id: 301,
    project: '箱庭',
    title: '工坊未审合并闸门加固',
    summary: '已跑通单测，等待独立审查。',
    branch: 'nijika/gate-301',
    head_sha: 'a'.repeat(40),
    files_changed: ['hakoniwa/t3_dispatch.py', 'hakoniwa/static/space/workshop-drawer.js'],
    files_count: 2,
    diff_stat: '2 files changed, 48 insertions(+), 6 deletions(-)',
    test_passed: 18,
    test_skipped: 0,
    test_failed: 0,
    coder_hand: 'agy',
    coder_label: 'Antigravity',
    reviewer_hand: '',
    review_verdict: '',
    review_words: '没有人复查过',
    state: 'ready_unreviewed',
    status_label: '改好了，还没有人复查，等你点头才上线',
    status_short: '等你点头',
    status_reason: REASON_NORMAL,
    merge_block_reason: REASON_NORMAL,
    can_merge: false,
    can_revise: true,
    can_discard: true,
    can_request_review: true,
    review_requested_at: '',
    awaiting: true,
    review_policy: {
      version: 1,
      tier: 'normal',
      independent_review_required: true,
      min_review_rounds: 1,
      completed_rounds: 0,
      requires_page_verify: true,
      page_verified: false,
    },
    updated_at: '2026-12-14T14:20:00+00:00',
  },
  {
    id: 302,
    project: '箱庭',
    title: '工坊抽屉按钮样式与真页核验',
    summary: '已完成 1 轮代码复查，尚缺当前提交的真页验收证据。',
    branch: 'nijika/gate-302',
    head_sha: 'b'.repeat(40),
    files_changed: ['hakoniwa/static/space/space.css'],
    files_count: 1,
    diff_stat: '1 file changed, 20 insertions(+)',
    test_passed: 9,
    test_skipped: 0,
    test_failed: 0,
    coder_hand: 'agy',
    coder_label: 'Antigravity',
    reviewer_hand: 'codex',
    review_verdict: 'pass',
    review_words: 'Codex 复查通过',
    state: 'ready_unreviewed',
    status_label: '改好了，还没有人复查，等你点头才上线',
    status_short: '等你点头',
    status_reason: REASON_PAGE,
    merge_block_reason: REASON_PAGE,
    can_merge: false,
    can_revise: true,
    can_discard: true,
    can_request_review: true,
    review_requested_at: '',
    awaiting: true,
    review_policy: {
      version: 1,
      tier: 'normal',
      independent_review_required: true,
      min_review_rounds: 1,
      completed_rounds: 1,
      requires_page_verify: true,
      page_verified: false,
    },
    updated_at: '2026-12-14T14:18:00+00:00',
  },
  {
    id: 303,
    project: '箱庭',
    title: '已审通过并完成真页验收的可合并单',
    summary: '独立审查与真页截图均已通过。',
    branch: 'nijika/gate-303',
    head_sha: 'c'.repeat(40),
    files_changed: ['hakoniwa/workshop_review.py'],
    files_count: 1,
    diff_stat: '1 file changed, 12 insertions(+), 2 deletions(-)',
    test_passed: 24,
    test_skipped: 0,
    test_failed: 0,
    coder_hand: 'agy',
    coder_label: 'Antigravity',
    reviewer_hand: 'codex',
    review_verdict: 'pass',
    review_words: 'Codex 复查通过',
    state: 'ready',
    status_label: '改好了，等你点头才上线',
    status_short: '等你点头',
    status_reason: '',
    merge_block_reason: '',
    can_merge: true,
    can_revise: true,
    can_discard: true,
    can_request_review: false,
    review_requested_at: '',
    awaiting: true,
    review_policy: {
      version: 1,
      tier: 'normal',
      independent_review_required: true,
      min_review_rounds: 1,
      completed_rounds: 1,
      requires_page_verify: false,
      page_verified: true,
    },
    updated_at: '2026-12-14T14:25:00+00:00',
  },
];

const calls = { merge: [], requestReview: [] };

const OVERVIEW_PAYLOAD = {
  ok: true,
  reachable: true,
  kettu_online: true,
  sampled_at: '2026-12-14T14:25:00+00:00',
  environment: { id: 'kettu-studio', label: 'Mac Studio · Kettu' },
  peers: [{ environment_id: 'kettu-studio', label: 'Mac Studio · Kettu', connected: true }],
  projects: [{ project: '箱庭' }],
  threads: [
    {
      thread_id: 'thr-demo-1',
      environment_id: 'kettu-studio',
      project: '箱庭',
      title: '工坊未审合并闸门开发会话',
      status: 'completed',
      provider: 'codex',
      updated_at: '2026-12-14T14:20:00+00:00',
    },
  ],
  deliveries: [],
  pool: { providers: [] },
};

const MOCK_SESSION_JS = `
export function createWorkshopSession() {
  const root = document.createElement('div');
  root.className = 'wk-s-wrap';
  root.style.padding = '20px';
  root.textContent = '工坊会话正文区';
  return {
    root,
    open({ thread }) { root.textContent = '会话：' + (thread?.title || '空'); },
    hide() {},
    dispose() {},
    quoteSelection() { return false; },
    focus() {},
  };
}
`;

const HTML = `<!doctype html>
<html lang="zh-CN" data-space-appearance="dark">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>工坊未审闸门验收</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<link rel="stylesheet" href="/static/space/space.css">
<link rel="stylesheet" href="/static/space/space-clear.css">
<link rel="stylesheet" href="/static/space/workshop-desk.css">
<style>
  html, body { margin: 0; height: 100%; background: #141312; }
  .hk-space-root { height: 100vh; width: 100vw; display: flex; }
  #host { flex: 1; min-width: 0; height: 100%; display: flex; }
  #host > .wk-desk { flex: 1; min-width: 0; height: 100%; }
</style>
<div id="toast-host" popover="manual"></div>
<div class="hk-space-root" data-appearance="dark">
  <div id="host"></div>
</div>
<script type="module">
  import { createWorkshopDesk } from '/static/space/workshop-desk.js';
  const host = document.getElementById('host');
  const desk = createWorkshopDesk({
    onAskNijika: (ctx) => { window.__askedNijika = ctx; },
  });
  host.append(desk.root);
  const ov = await fetch('/api/t3/overview').then((r) => r.json());
  desk.reveal({ snap: ov });
  window.__desk = desk;
  document.documentElement.dataset.ready = '1';
</script>`;

const TYPES = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
};

function safeFile(root, rel) {
  const file = path.resolve(root, rel);
  if (file !== root && !file.startsWith(root + path.sep)) return null;
  return file;
}

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (url.pathname === '/static/space/workshop-session.js') {
    res.writeHead(200, { 'content-type': 'text/javascript; charset=utf-8' });
    res.end(MOCK_SESSION_JS);
    return;
  }
  if (url.pathname === '/api/t3/overview') {
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify(OVERVIEW_PAYLOAD));
    return;
  }
  if (url.pathname === '/api/dev/deliverables') {
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify({
      items: deliverables,
      auto_merge: true,
      awaiting_count: deliverables.filter((d) => d.awaiting).length,
    }));
    return;
  }
  const mDetail = url.pathname.match(/^\/api\/dev\/deliverables\/(\d+)\/detail$/);
  if (mDetail) {
    const d = deliverables.find((x) => x.id === Number(mDetail[1]));
    if (!d) { res.writeHead(404); res.end('{}'); return; }
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify({ ok: true, deliverable: d, diff: '+def example(): return 1\n' }));
    return;
  }
  const mReq = url.pathname.match(/^\/api\/dev\/deliverables\/(\d+)\/request-review$/);
  if (mReq && req.method === 'POST') {
    const id = Number(mReq[1]);
    calls.requestReview.push(id);
    const d = deliverables.find((x) => x.id === id);
    if (d) d.review_requested_at = '2026-12-14T14:26:00+00:00';
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify({ ok: true, item: d, enqueued: true }));
    return;
  }
  const mMerge = url.pathname.match(/^\/api\/dev\/deliverables\/(\d+)\/merge$/);
  if (mMerge && req.method === 'POST') {
    const id = Number(mMerge[1]);
    let rawBody = '';
    req.on('data', (chunk) => { rawBody += chunk; });
    req.on('end', () => {
      let body = {};
      try { body = JSON.parse(rawBody || '{}'); } catch { body = {}; }
      calls.merge.push({ id, expected_head_sha: body.expected_head_sha || '' });
      const d = deliverables.find((x) => x.id === id);
      if (!d || !d.can_merge) {
        res.writeHead(409, { 'content-type': 'application/json; charset=utf-8' });
        res.end(JSON.stringify({ error: 'conflict', detail: d?.merge_block_reason || REASON_NORMAL }));
        return;
      }
      d.state = 'merging';
      d.can_merge = false;
      res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
      res.end(JSON.stringify({ ok: true, item: d }));
    });
    return;
  }
  if (url.pathname.startsWith('/static/')) {
    const file = safeFile(STATIC, url.pathname.slice('/static/'.length));
    if (file && fs.existsSync(file) && fs.statSync(file).isFile()) {
      res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
      fs.createReadStream(file).pipe(res);
      return;
    }
  }
  res.writeHead(404);
  res.end('not found');
});

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
const baseUrl = `http://127.0.0.1:${port}`;

let browser;
try {
  browser = await launchChromium();
  const ctx = await browser.newContext({ viewport: { width: 1360, height: 860 } });
  const page = await ctx.newPage();
  const pageErrors = [];
  page.on('pageerror', (e) => pageErrors.push(String(e)));

  await page.goto(`${baseUrl}/harness.html`, { waitUntil: 'networkidle' });
  await page.waitForSelector('[data-workshop-deliverable-queue="1"]');
  await page.waitForSelector('[data-deliverable-id="301"]');

  // 1) 未审队列与计数可见
  const queueHeading = await page.locator('[data-workshop-deliverable-queue="1"]').textContent();
  assert.match(queueHeading, /待审交付/, '左侧队列标题应为「待审交付」');
  assert.match(queueHeading, /2 未审/, '应准确显示未审单数量');

  const item301 = page.locator('.wk-deliv-item[data-deliverable-id="301"]');
  assert.equal(await item301.getAttribute('data-can-merge'), 'false');
  assert.match(await item301.locator('.wk-deliv-badge').textContent(), /未审/);
  const quickReview301 = item301.locator('[data-action="quick-request-review"]');
  assert.equal(await quickReview301.isVisible(), true, '未审队列行内排审按钮应可见');
  assert.equal(await quickReview301.isDisabled(), false, '未审队列行内排审按钮应可用');

  const item303 = page.locator('.wk-deliv-item[data-deliverable-id="303"]');
  assert.equal(await item303.getAttribute('data-can-merge'), 'true');
  assert.match(await item303.locator('.wk-deliv-badge').textContent(), /可采纳/);
  assert.equal(await item303.locator('[data-action="quick-request-review"]').count(), 0, '已审可合并单不应再显示排审按钮');

  if (SHOT_DIR) {
    fs.mkdirSync(SHOT_DIR, { recursive: true });
    await page.screenshot({ path: path.join(SHOT_DIR, '01-workshop-unreviewed-queue.png') });
  }

  // 2) 点击行内「排审」-> 发 request-review，状态变为「已排审」
  await quickReview301.click();
  await page.waitForFunction(() => document.querySelector('.wk-deliv-item[data-deliverable-id="301"] [data-action="quick-request-review"]')?.textContent?.includes('已排审'));
  assert.deepEqual(calls.requestReview, [301], '点击行内排审应调用 request-review');

  // 3) 点开未审单 #301 抽屉：合并按钮可见但置灰，显示明确原因，点不动且不发 /merge；请求复查按钮可用
  await item301.locator('.wk-deliv-open').click();
  const dialog = page.locator('dialog.sp-workshop-dialog[open]');
  await dialog.waitFor({ state: 'visible' });
  await dialog.locator('.sp-ws-status-block').waitFor({ state: 'visible' });

  const mergeBtn = dialog.locator('[data-action="merge"]');
  const reqBtn = dialog.locator('[data-action="request-review"]');
  const blockNote = dialog.locator('[data-merge-block-reason]');

  assert.equal(await mergeBtn.isVisible(), true, '未审单的合并按钮应保持可见（置灰而非隐藏）');
  assert.equal(await mergeBtn.isDisabled(), true, '未审单的合并按钮必须 disabled');
  assert.equal(await mergeBtn.getAttribute('aria-disabled'), 'true');
  assert.equal(await mergeBtn.getAttribute('title'), REASON_NORMAL);
  assert.equal(await blockNote.isVisible(), true, '未审单底部必须显示禁合原因');
  assert.match(await blockNote.textContent(), new RegExp(REASON_NORMAL));
  assert.equal(await reqBtn.isVisible(), true, '抽屉内请求复查入口必须可见');
  assert.equal(await reqBtn.isDisabled(), false, '抽屉内请求复查入口必须可用');

  // 强制点击被禁用的合并按钮不应发任何 /merge 请求
  await mergeBtn.click({ force: true });
  await page.waitForTimeout(120);
  assert.deepEqual(calls.merge, [], '未审单禁用合并按钮绝不能发出 /merge');

  if (SHOT_DIR) {
    await page.screenshot({ path: path.join(SHOT_DIR, '02-drawer-unreviewed-blocked.png') });
  }

  // 在抽屉内点「已排审 · 再次提醒」仍可触发 request-review
  await reqBtn.click();
  await page.waitForTimeout(150);
  assert.deepEqual(calls.requestReview, [301, 301]);
  assert.equal(await mergeBtn.isDisabled(), true, '排审后未出通过结论前合并按钮仍必须保持禁用');

  // 关闭抽屉，检查 #302（已审 1 轮但 UI 缺真页验收）同样被拦截并显示真页验收原因
  await page.keyboard.press('Escape');
  await dialog.waitFor({ state: 'hidden' });

  await page.locator('.wk-deliv-item[data-deliverable-id="302"] .wk-deliv-open').click();
  await dialog.waitFor({ state: 'visible' });
  await dialog.locator('.sp-ws-status-block').waitFor({ state: 'visible' });
  assert.equal(await mergeBtn.isDisabled(), true, '缺真页验收单的合并按钮必须禁用');
  assert.match(await blockNote.textContent(), new RegExp(REASON_PAGE));
  assert.equal(await reqBtn.isVisible(), true);
  await page.keyboard.press('Escape');
  await dialog.waitFor({ state: 'hidden' });

  // 4) 点开「总览」弹窗验证待审队列与请求复查同样可见
  await page.locator('.wk-navbtn', { hasText: '总览' }).click();
  const ovDlg = page.locator('dialog.wk-dialog[open]');
  await ovDlg.waitFor({ state: 'visible' });
  assert.equal(await ovDlg.locator('[data-overview-deliverable-id="301"]').isVisible(), true, '总览中应可见未审单');
  assert.equal(await ovDlg.locator('[data-overview-deliverable-id="302"]').isVisible(), true, '总览中应可见缺真页验收单');
  await page.keyboard.press('Escape');
  await ovDlg.waitFor({ state: 'hidden' });

  // 5) 正向用例：点开已审通过单 #303 -> 合并按钮可用、无阻断提示、无排审按钮，确认后正常发 /merge
  await item303.locator('.wk-deliv-open').click();
  await dialog.waitFor({ state: 'visible' });
  await dialog.locator('.sp-ws-current').waitFor({ state: 'visible' });
  await page.waitForFunction(() => {
    const btn = document.querySelector('dialog.sp-workshop-dialog[open] [data-action="merge"]');
    return btn && !btn.disabled;
  });
  await page.waitForTimeout(180);
  assert.equal(await mergeBtn.isVisible(), true);
  assert.equal(await mergeBtn.isDisabled(), false, '已审通过单的合并按钮必须可用');
  assert.equal(await mergeBtn.getAttribute('aria-disabled'), 'false');
  assert.equal(await blockNote.isVisible(), false, '已审通过单不应显示禁合提示');
  assert.equal(await reqBtn.isVisible(), false, '已审通过单不应显示排审按钮');

  if (SHOT_DIR) {
    await page.screenshot({ path: path.join(SHOT_DIR, '03-drawer-reviewed-mergeable.png') });
  }

  await mergeBtn.click();
  const confirmBtn = page.locator('dialog.ui-alert[open] button', { hasText: '采纳上线' });
  await confirmBtn.waitFor({ state: 'visible' });
  await confirmBtn.click();
  await dialog.waitFor({ state: 'hidden' });
  assert.deepEqual(calls.merge, [{ id: 303, expected_head_sha: 'c'.repeat(40) }], '已审通过单确认后应携带 expected_head_sha 发出 POST /merge');

  assert.deepEqual(pageErrors, [], `页面不应有未捕获异常: ${pageErrors.join('; ')}`);
  console.log('PASS: workshop_unreviewed_merge_gate_browser');
} finally {
  if (browser) await browser.close();
  server.close();
}
