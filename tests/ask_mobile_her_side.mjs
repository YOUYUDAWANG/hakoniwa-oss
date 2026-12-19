#!/usr/bin/env node
/**
 * 手机端（<=760px）整页对话「上下文」右侧抽屉回归测试：
 * - 390x844（host.herSide 开启）：顶栏 .ask-bar 左侧「对话列表」、中间标题居中不挤爆、右侧「新开话题」+「打开上下文面板」对齐清晰且在视口内；
 * - 点击「打开上下文面板」从右侧滑出不透字抽屉，完整展示 HerSidePanel（这段对话带着 / 后台动态 / 聊到哪了 / 相关记忆 / 挂在心上 / 最近动态），无横向溢出（scrollWidth <= 390）；
 * - 点击「聊到哪了」条目后抽屉自动关闭并触发对应消息定位（.is-anchor-hit）；
 * - 点击「最近动态」作品后抽屉自动关闭并触发对应回调；
 * - 点击关闭按钮、点击遮罩、按 Esc 均可正常关闭；
 * - 抽屉打开时切回 1280x800 宽屏自动关闭抽屉，桌面端原三栏与收起/重开按钮零退化；
 * - host.herSide 关闭时手机端顶栏不出现「打开上下文面板」按钮。
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa/static');
const SHOTS_DIR = process.env.ASK_HER_SHOTS || '';

function pageHtml() {
  return `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>手机上下文抽屉</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/agent-ui/ask.css">
<style>
  html, body { height: 100%; margin: 0; background: radial-gradient(circle at 75% 20%, #3a2d24, #181412 68%); }
  #host { height: 100%; display: flex; padding: 0 8px; box-sizing: border-box; }
  #host > .ask { flex: 1 1 auto; min-height: 0; }
</style>
<div id="host" class="sp-ask"></div>
<script type="module">
  const params = new URLSearchParams(location.search);
  const herSide = params.get('herSide') !== '0';
  window.__hostEvents = { screen: 0, creations: [] };
  try {
    const { mountAsk } = await import('/static/agent-ui/ask.js');
    window.chat = mountAsk(document.getElementById('host'), {
      herSide,
      pins: true,
      toast() {},
      openScreen() { window.__hostEvents.screen += 1; },
      openCreation(slug) { window.__hostEvents.creations.push(slug); },
    });
    document.documentElement.dataset.booted = '1';
  } catch (err) {
    document.documentElement.dataset.bootError = String(err && (err.stack || err));
  }
</script>`;
}

const LONG_TITLE = '这是一个很长很长的对话标题用来验证窄屏顶栏不会把按钮挤出视口外';
const MESSAGES = [];
for (let i = 0; i < 16; i += 1) {
  const uid = 100 + i * 2;
  const aid = 101 + i * 2;
  MESSAGES.push({
    id: uid,
    parent_id: i === 0 ? null : uid - 1,
    role: 'user',
    status: 'done',
    parts: [{ type: 'text', text: i === 0 ? '先帮我梳理一下这周要推进的事情' : `第 ${i + 1} 轮追问：补充细节与进度核对` }],
    created_at: `2026-11-25T0${Math.min(9, 1 + Math.floor(i / 2))}:00:00Z`,
  });
  MESSAGES.push({
    id: aid,
    parent_id: uid,
    role: 'assistant',
    status: 'done',
    model: '虹夏',
    parts: [{ type: 'text', text: `第 ${i + 1} 轮回复：这里整理了具体的推进清单和下一步建议，确保内容足够长以便测试长对话滚动定位。` }],
    created_at: `2026-11-25T0${Math.min(9, 1 + Math.floor(i / 2))}:01:00Z`,
  });
}

const SIDE_PAYLOAD = {
  topics: [{ label: '日历 · 11 月 25 日（含超长上下文标识_evolve_hakoniwa_20261125_043944）' }],
  outline: [
    { message_id: 100, summary: '先帮我梳理一下这周要推进的事情', at: '2026-11-25T01:00:00Z' },
    { message_id: 112, summary: '中期发表排期与演示准备', at: '2026-11-25T04:00:00Z' },
  ],
  memories: [
    { kind: 'fact', text: '用户偏好手机端简洁直达，少切换页面', meta: '近期偏好' },
  ],
  remembers: [
    { id: 1, title: '中期发表的幻灯片', here: true, next_look: '2026-11-26T11:00:00Z', waiting_for: '' },
    { id: 2, title: '确认下月云盘空间', here: false, next_look: null, waiting_for: '回信' },
  ],
  remembers_total: 2,
  her: { online: true, ever: true, last_seen_at: '2026-11-25T04:30:00Z', busy: false, line: '' },
  made: [
    { kind: 'page', slug: 'weekly-plan', name: '本周推进看板', at: '2026-11-25T03:00:00Z' },
  ],
  tasks: [
    {
      id: 't1', kind: 'deliverable', kind_label: '改动交付',
      title: '手机端上下文抽屉',
      phase: 'running', status_text: '正在处理',
      detail: 'branch: evolve/hakoniwa-20261125-043944-hakoniwa-long-token-check',
      progress: 0.65, progress_label: '65%',
      updated_at: '2026-11-25T04:35:00Z', started_at: '2026-11-25T04:30:00Z',
      age_label: '5分钟前', stale: false, here: true,
    },
    {
      id: 't2', kind: 'deliverable', kind_label: '改动交付',
      title: '[自进化] 昨日已上线巡检修复',
      phase: 'done', status_text: '已上线',
      detail: '已完成回归验证',
      progress: null, progress_label: '',
      updated_at: '2026-11-25T02:00:00Z', started_at: null,
      age_label: '2小时前', stale: false, here: false,
    },
  ],
  tasks_sampled_at: new Date().toISOString(),
};

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/talk') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(pageHtml());
    return;
  }
  if (url.pathname.startsWith('/static/')) {
    const file = path.normalize(path.join(STATIC, url.pathname.slice('/static/'.length)));
    if (file.startsWith(STATIC) && fs.existsSync(file)) {
      const ext = path.extname(file);
      const type = ext === '.css' ? 'text/css; charset=utf-8' : ext === '.js' ? 'text/javascript; charset=utf-8' : 'application/octet-stream';
      res.writeHead(200, { 'content-type': type });
      res.end(fs.readFileSync(file));
      return;
    }
  }
  res.writeHead(404);
  res.end();
});

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
const browser = await launchChromium();
const consoleErrors = [];
const pageErrors = [];

try {
  if (SHOTS_DIR) fs.mkdirSync(SHOTS_DIR, { recursive: true });
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  page.on('pageerror', (e) => pageErrors.push(String(e)));
  let lookupFailure = '', pendingFollowup = false;
  page.on('console', (msg) => {
    // 仅排除本节主动在这一句注入的两种 Chrome 网络诊断，仍检查全部页面异常。
    if (lookupFailure && msg.location().url === 'http://127.0.0.1:' + port + '/api/chat/threads/1/messages/54/progress' &&
        /^Failed to load resource: (net::ERR_INTERNET_DISCONNECTED|the server responded with a status of 404\b)/.test(msg.text())) return;
    if (msg.type() === 'error') consoleErrors.push(msg.text());
  });

  const json = (data) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(data) });
  await page.route('**/api/**', (route) => {
    const reqPath = new URL(route.request().url()).pathname;
    if (reqPath === '/api/chat/side') return route.fulfill(json(SIDE_PAYLOAD));
    if (reqPath === '/api/chat/threads') {
      return route.fulfill(json({
        pinned: [{ id: 1, pin: 'main', title: '虹夏', updated_at: '2026-11-25T04:30:00Z' }],
        threads: [{ id: 2, title: LONG_TITLE, updated_at: '2026-11-25T03:00:00Z' }],
        more: false,
      }));
    }
    if (reqPath === '/api/chat/current') return route.fulfill(json({ thread: { id: 1, pin: 'main', title: '虹夏' }, spoken_at: '2026-11-25T04:30:00Z', fresh: false }));
    if (reqPath === '/api/chat/threads/1') {
      return route.fulfill(json({ thread: { id: 1, title: '虹夏', pin: 'main' }, messages: MESSAGES, has_more: false, pending_followup: pendingFollowup }));
    }
    if (reqPath === '/api/chat/threads/3') {
      return route.fulfill(json({ thread: {id: 3, title: '短诗', persona_id: 'card_test', persona_name: '葵'},
        messages: MESSAGES.slice(0, 2), has_more: false }));
    }
    if (reqPath === '/api/chat/threads/2') {
      return route.fulfill(json({ thread: { id: 2, title: LONG_TITLE }, messages: MESSAGES.slice(0, 2), has_more: false }));
    }
    if (reqPath === '/api/chat/models') return route.fulfill(json({ models: ['虹夏'], default: '虹夏' }));
    if (reqPath === '/api/chat/her') return route.fulfill(json({ online: true, ever: true, last_seen_at: null, line: '' }));
    if (reqPath.startsWith('/api/nijika/screen')) {
      return route.fulfill(json({ configured: true, reachable: true, running: true, sampled_at: new Date().toISOString() }));
    }
    return route.fulfill(json({}));
  });

  await Promise.all([
    page.waitForResponse((r) => r.url().includes('/api/chat/side') && r.ok(), { timeout: 8000 }),
    page.goto(`http://127.0.0.1:${port}/talk`, { waitUntil: 'domcontentloaded' }),
  ]);
  await page.waitForFunction(() => document.documentElement.dataset.booted === '1' && document.querySelector('.ask-bar'), { timeout: 8000 });
  await page.waitForSelector('.ask-viewport [data-msg-id="100"]', { timeout: 8000 });
  await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));

  // 1. 390x844 顶栏布局与按钮可见性
  const barInfo = await page.evaluate(() => {
    const bar = document.querySelector('.ask-bar');
    const listBtn = bar?.querySelector('button[aria-label="对话列表"]');
    const title = bar?.querySelector('.ask-bar-title');
    const newBtn = bar?.querySelector('button[aria-label="新开话题"]');
    const ctxBtn = bar?.querySelector('button[aria-label="打开上下文面板"]');
    const rect = (el) => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height };
    };
    return {
      bootError: document.documentElement.dataset.bootError || '',
      scrollWidth: document.documentElement.scrollWidth,
      bar: rect(bar),
      list: rect(listBtn),
      title: rect(title),
      titleText: title?.textContent || '',
      newBtn: rect(newBtn),
      ctxBtn: rect(ctxBtn),
      hasInlineHer: Boolean(document.querySelector('.ask > .ask-her')),
    };
  });
  assert.equal(barInfo.bootError, '', barInfo.bootError);
  assert.equal(barInfo.hasInlineHer, false, '窄屏不应出现桌面内联右栏');
  assert.ok(barInfo.scrollWidth <= 390, `整页横向溢出：${barInfo.scrollWidth}`);
  assert.ok(barInfo.ctxBtn && barInfo.ctxBtn.width >= 30 && barInfo.ctxBtn.height >= 30, `上下文按钮不可见：${JSON.stringify(barInfo.ctxBtn)}`);
  assert.ok(barInfo.ctxBtn.left >= 0 && barInfo.ctxBtn.right <= 390, `上下文按钮超出视口：${JSON.stringify(barInfo.ctxBtn)}`);
  assert.ok(barInfo.newBtn && barInfo.newBtn.right <= barInfo.ctxBtn.left + 1, '新开话题应在上下文按钮左侧且不重叠');
  assert.ok(Math.abs(barInfo.newBtn.top - barInfo.ctxBtn.top) <= 1, '新开话题与上下文按钮应水平对齐');
  assert.equal(barInfo.titleText, '虹夏');
  const barMid = (barInfo.bar.left + barInfo.bar.right) / 2;
  const titleMid = (barInfo.title.left + barInfo.title.right) / 2;
  assert.ok(Math.abs(barMid - titleMid) <= 2, `短标题应居中（barMid=${barMid}, titleMid=${titleMid}）`);
  assert.ok(barInfo.list.right <= barInfo.title.left && barInfo.title.right <= barInfo.newBtn.left, '标题与左右按钮不得重叠');

  if (SHOTS_DIR) await page.screenshot({ path: path.join(SHOTS_DIR, '390-talk-bar.png') });

  // 2. 点击「打开上下文面板」弹出右侧抽屉，检查内容、不透底色、无横向溢出
  await page.locator('.ask-bar button[aria-label="打开上下文面板"]').click();
  await page.waitForSelector('dialog.ask-drawer.is-right[open] .ask-her', { timeout: 5000 });
  await page.waitForFunction(() => {
    const dlg = document.querySelector('dialog.ask-drawer.is-right[open]');
    if (!dlg) return false;
    const r = dlg.getBoundingClientRect();
    return Math.abs(r.right - 390) <= 1;
  }, null, { timeout: 3000 });

  const drawerInfo = await page.evaluate(() => {
    const dlg = document.querySelector('dialog.ask-drawer.is-right[open]');
    const her = dlg?.querySelector('.ask-her');
    const closeBtn = dlg?.querySelector('button[aria-label="关闭上下文面板"]');
    const r = dlg?.getBoundingClientRect();
    const cr = closeBtn?.getBoundingClientRect();
    const bg = dlg ? getComputedStyle(dlg).backgroundColor : '';
    const text = her?.textContent || '';
    return {
      open: Boolean(dlg),
      rect: r ? { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height } : null,
      closeRect: cr ? { left: cr.left, right: cr.right, top: cr.top, bottom: cr.bottom, width: cr.width, height: cr.height } : null,
      dlgScrollW: dlg?.scrollWidth ?? 0,
      dlgClientW: dlg?.clientWidth ?? 0,
      herScrollW: her?.scrollWidth ?? 0,
      herClientW: her?.clientWidth ?? 0,
      docScrollW: document.documentElement.scrollWidth,
      bg,
      title: dlg?.querySelector('.ask-her-title')?.textContent || '',
      hasCloseBtn: Boolean(closeBtn),
      hasTopic: text.includes('这段对话带着') && text.includes('日历'),
      hasTasks: text.includes('后台动态') && text.includes('手机端上下文抽屉') && !text.includes('昨日已上线巡检修复'),
      hasOutline: text.includes('聊到哪了') && text.includes('先帮我梳理一下这周要推进的事情'),
      hasMemories: text.includes('相关记忆') && text.includes('用户偏好手机端简洁直达'),
      hasRemembers: text.includes('挂在心上') && text.includes('中期发表的幻灯片'),
      hasMade: text.includes('最近动态') && text.includes('本周推进看板'),
    };
  });
  assert.equal(drawerInfo.open, true, '右侧上下文抽屉未打开');
  assert.equal(drawerInfo.title, '上下文');
  assert.equal(drawerInfo.hasCloseBtn, true);
  assert.ok(drawerInfo.rect.right >= 389 && drawerInfo.rect.right <= 391 && drawerInfo.rect.left > 0, `抽屉应贴齐右缘：${JSON.stringify(drawerInfo.rect)}`);
  assert.ok(drawerInfo.closeRect && drawerInfo.closeRect.right <= 390 && drawerInfo.closeRect.left >= drawerInfo.rect.left, `关闭按钮应在抽屉视口内：${JSON.stringify(drawerInfo.closeRect)}`);
  assert.ok(drawerInfo.dlgScrollW <= 390 && drawerInfo.dlgScrollW <= drawerInfo.dlgClientW + 1, `抽屉存在横向溢出：scrollW=${drawerInfo.dlgScrollW}, clientW=${drawerInfo.dlgClientW}`);
  assert.ok(drawerInfo.herScrollW <= drawerInfo.herClientW + 1, `面板内部存在横向溢出：scrollW=${drawerInfo.herScrollW}, clientW=${drawerInfo.herClientW}`);
  assert.ok(drawerInfo.docScrollW <= 390, `抽屉打开后整页横向溢出：${drawerInfo.docScrollW}`);
  assert.match(drawerInfo.bg, /^(?:rgb\(\d+,\s*\d+,\s*\d+\)|rgba\(\d+,\s*\d+,\s*\d+,\s*1\))$/, `抽屉底色应完全不透字：${drawerInfo.bg}`);
  assert.ok(drawerInfo.hasTopic && drawerInfo.hasTasks && drawerInfo.hasOutline && drawerInfo.hasMemories && drawerInfo.hasRemembers && drawerInfo.hasMade, `抽屉模块缺失：${JSON.stringify(drawerInfo)}`);

  if (SHOTS_DIR) await page.screenshot({ path: path.join(SHOTS_DIR, '390-talk-drawer.png') });

  // 3. 点击抽屉内部留白（非遮罩）不应误关
  await page.mouse.click(Math.round(drawerInfo.rect.left + 20), Math.round(drawerInfo.rect.bottom - 24));
  await page.waitForTimeout(80);
  assert.equal(await page.locator('dialog.ask-drawer.is-right[open]').count(), 1, '点抽屉内部留白不该误关');

  // 4. 点击「聊到哪了」条目：自动收起抽屉 + 对应消息触发定位高亮
  await page.locator('dialog.ask-drawer.is-right[open] section[aria-label="聊到哪了"] button').first().click();
  await page.waitForFunction(() => !document.querySelector('dialog.ask-drawer.is-right[open]'), null, { timeout: 4000 });
  await page.waitForFunction(() => document.querySelector('.ask-viewport [data-msg-id="100"]')?.classList.contains('is-anchor-hit'), null, { timeout: 4000 });

  // 5. 点击「最近动态」作品：自动收起抽屉 + 触发 openCreation
  await page.locator('.ask-bar button[aria-label="打开上下文面板"]').click();
  await page.waitForSelector('dialog.ask-drawer.is-right[open]', { timeout: 4000 });
  await page.locator('dialog.ask-drawer.is-right[open] section[aria-label="最近动态"] button').first().click();
  await page.waitForFunction(() => !document.querySelector('dialog.ask-drawer.is-right[open]'), null, { timeout: 4000 });
  assert.deepEqual(await page.evaluate(() => window.__hostEvents.creations), ['weekly-plan'], '打开作品未触发回调');

  // 7. 点击关闭按钮可正常关闭
  await page.locator('.ask-bar button[aria-label="打开上下文面板"]').click();
  await page.waitForSelector('dialog.ask-drawer.is-right[open]', { timeout: 4000 });
  await page.locator('dialog.ask-drawer.is-right[open] button[aria-label="关闭上下文面板"]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.ask-drawer.is-right[open]'), null, { timeout: 4000 });

  // 8. 按 Esc 可正常关闭
  await page.locator('.ask-bar button[aria-label="打开上下文面板"]').click();
  await page.waitForSelector('dialog.ask-drawer.is-right[open]', { timeout: 4000 });
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.ask-drawer.is-right[open]'), null, { timeout: 4000 });

  // 9. 点击左侧遮罩可正常关闭
  await page.locator('.ask-bar button[aria-label="打开上下文面板"]').click();
  await page.waitForSelector('dialog.ask-drawer.is-right[open]', { timeout: 4000 });
  await page.mouse.click(10, 200);
  await page.waitForFunction(() => !document.querySelector('dialog.ask-drawer.is-right[open]'), null, { timeout: 4000 });

  // 10. 超长标题在 390px 顶栏不挤爆、按钮不溢出视口
  await page.locator('.ask-bar button[aria-label="对话列表"]').click();
  await page.waitForSelector('dialog.ask-drawer:not(.is-right)[open]', { timeout: 4000 });
  await page.locator('dialog.ask-drawer:not(.is-right)[open] button', { hasText: LONG_TITLE }).click();
  await page.waitForFunction((want) => document.querySelector('.ask-bar-title')?.textContent === want, LONG_TITLE, { timeout: 4000 });
  await page.waitForSelector('.ask-bar button[aria-label="打开上下文面板"]');
  const longBar = await page.evaluate(() => {
    const bar = document.querySelector('.ask-bar');
    const list = bar.querySelector('button[aria-label="对话列表"]').getBoundingClientRect();
    const title = bar.querySelector('.ask-bar-title').getBoundingClientRect();
    const newBtn = bar.querySelector('button[aria-label="新开话题"]').getBoundingClientRect();
    const ctxBtn = bar.querySelector('button[aria-label="打开上下文面板"]').getBoundingClientRect();
    return {
      docScrollW: document.documentElement.scrollWidth,
      listRight: list.right,
      titleLeft: title.left,
      titleRight: title.right,
      newLeft: newBtn.left,
      ctxRight: ctxBtn.right,
    };
  });
  assert.ok(longBar.docScrollW <= 390, `超长标题导致页面横向溢出：${longBar.docScrollW}`);
  assert.ok(longBar.ctxRight <= 390, `超长标题把上下文按钮挤出视口：${longBar.ctxRight}`);
  assert.ok(longBar.listRight <= longBar.titleLeft + 1 && longBar.titleRight <= longBar.newLeft + 1, `超长标题与按钮重叠：${JSON.stringify(longBar)}`);

  // 11. 抽屉开着时切回 1280x800 宽屏：自动关闭抽屉，原三栏与收放按钮正常
  await page.locator('.ask-bar button[aria-label="打开上下文面板"]').click();
  await page.waitForSelector('dialog.ask-drawer.is-right[open]', { timeout: 4000 });
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.waitForFunction(() => !document.querySelector('dialog.ask-drawer[open]') && !document.querySelector('.ask-bar') && document.querySelector('.ask > .ask-her'), null, { timeout: 5000 });
  await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));

  const deskInfo = await page.evaluate(() => {
    const side = document.querySelector('.ask > .ask-side')?.getBoundingClientRect();
    const main = document.querySelector('.ask > .ask-main')?.getBoundingClientRect();
    const her = document.querySelector('.ask > .ask-her')?.getBoundingClientRect();
    return {
      hasThreeCols: Boolean(side && main && her && side.width > 0 && main.width > 0 && her.width > 0),
      orderOk: Boolean(side && main && her && side.right <= main.left + 1 && main.right <= her.left + 40),
      hasCollapseBtn: Boolean(document.querySelector('.ask > .ask-her button[aria-label="收起上下文面板"]')),
    };
  });
  assert.equal(deskInfo.hasThreeCols, true, `桌面三栏缺失：${JSON.stringify(deskInfo)}`);
  assert.equal(deskInfo.orderOk, true, `桌面三栏顺序异常：${JSON.stringify(deskInfo)}`);
  assert.equal(deskInfo.hasCollapseBtn, true);

  if (SHOTS_DIR) await page.screenshot({ path: path.join(SHOTS_DIR, '1280-talk-open.png') });

  // 收起与重开桌面上下文面板
  await page.locator('.ask > .ask-her button[aria-label="收起上下文面板"]').click();
  await page.waitForFunction(() => !document.querySelector('.ask > .ask-her') && document.querySelector('button.ask-her-open[aria-label="打开上下文面板"]'), null, { timeout: 4000 });
  await page.locator('button.ask-her-open[aria-label="打开上下文面板"]').click();
  await page.waitForFunction(() => Boolean(document.querySelector('.ask > .ask-her')), null, { timeout: 4000 });

  await page.evaluate(() => window.chat.openThread(3));
  await page.waitForFunction(() => document.querySelector('.ask-answer .ask-meta')?.textContent === '葵');
  assert.equal(await page.locator('.ask-her,button[aria-label="打开上下文面板"]').count(), 0);
  await page.evaluate(() => window.chat.openThread(1));
  await page.waitForSelector('.ask > .ask-her');

  // 12. host.herSide 关闭时，390x844 不显示上下文入口
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`http://127.0.0.1:${port}/talk?herSide=0`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.booted === '1' && document.querySelector('.ask-bar'), { timeout: 8000 });
  assert.equal(await page.locator('.ask-bar button[aria-label="打开上下文面板"]').count(), 0, 'herSide 关闭时不该显示上下文按钮');

  // 13. 边读历史边输入，迟到的回执不拉走输入或滚动；只有点引用，才按同一话题的消息号查窗口外原话。
  await page.evaluate(() => window.chat.openThread(1));
  await page.locator('[data-msg-id="131"]').waitFor();
  const ta = page.locator('.ask-input');
  await ta.fill('还在输入的草稿');
  await ta.evaluate(el => el.setSelectionRange(2, 5));
  const viewport = page.locator('.ask-viewport');
  await viewport.evaluate(el => { el.scrollTop = 240; });
  await page.locator('.ask-latest:enabled').waitFor();
  const position = await viewport.evaluate(el => el.scrollTop);
  const queries = [], progress = [];
  let heldLookup;
  await page.route('**/api/chat/threads/1/messages/*/progress', route => {
    progress.push([route.request().method(), new URL(route.request().url()).pathname]);
    if (lookupFailure === 'held') { heldLookup = route; return; }
    if (lookupFailure === 'offline') return route.abort('internetdisconnected');
    if (lookupFailure === 'missing') return route.fulfill({status: 404, json: {detail: '内部拒绝信息'}});
    return route.fulfill(json({line: '改口没赶上，这次交回的还是旧版。', files: []}));
  });
  await page.route('**/api/chat/threads/1?*before_id=*', route => {
    queries.push(new URL(route.request().url()).search);
    const origin = { ...MESSAGES[0], id: 54, parts: [{type: 'text', text: '原话全文：只核对编号'}] };
    const neighbor = { ...origin, id: 52, parts: [{type: 'text', text: '不是这句'}] };
    return route.fulfill(json({thread: {id: 1}, messages: queries.length === 1 ? [neighbor, origin] : [neighbor]}));
  });
  MESSAGES.push({ id: 132, parent_id: 131, role: 'assistant', status: 'done', parts: [
    { type: 'text', text: '只缺第四份' }, { type: 'reply_to', message_id: 54, text: '原话…' },
  ] });
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', {detail: {collection: 'chat'}})));
  const quote = page.locator('[data-msg-id="132"] .ask-reply-to');
  await quote.waitFor({state: 'attached'});
  assert.deepEqual(await ta.evaluate(el => [document.activeElement === el, el.selectionStart, el.selectionEnd]), [true, 2, 5]);
  assert.equal(await viewport.evaluate(el => el.scrollTop), position);
  assert.deepEqual(queries, []);
  await page.locator('.ask-latest').click();
  await quote.click();
  const original = page.getByRole('dialog', {name: '当时的原话'});
  await original.getByText('原话全文：只核对编号').waitFor({timeout: 3000});
  assert.deepEqual(queries, ['?limit=20&before_id=55']);
  assert.doesNotMatch(await original.innerText(), /不是这句/);
  assert.deepEqual(progress, []); // 只打开引用不查进展
  await original.getByRole('button', {name: '查这句话的进展'}).click();
  await original.getByText(/改口没赶上/).waitFor({timeout: 3000});
  assert.deepEqual(progress, [['GET', '/api/chat/threads/1/messages/54/progress']]);
  // 回执到时原话窗仍开着；同名但不同原话不能触发核查。只读刷新时保留旧文案。
  const arrival = async (id, origin) => {
    MESSAGES.push({id, parent_id: id-1, role: 'assistant', status: 'done', parts: [
      {type: 'text', text: '回执内容不能冒充核验结果'}, ...(origin ? [{type: 'reply_to', message_id: origin, text: '原话…'}] : []),
    ]});
    await page.evaluate(() => window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', {detail: {collection: 'chat'}})));
    await page.locator('[data-msg-id="' + id + '"]').waitFor({state: 'attached', timeout: 5000});
  };
  await arrival(133, 52);
  assert.equal(progress.length, 1);
  lookupFailure = 'held';
  await arrival(134, 54);
  const awaitHeld = async () => {
    for (let i = 0; i < 70 && !heldLookup; i++) await page.waitForTimeout(35);
    assert.ok(heldLookup);
    const req = heldLookup; heldLookup = null; return req;
  };
  const late = await awaitHeld();
  assert.match(await original.innerText(), /改口没赶上/);
  assert.equal(progress.length, 2);
  await arrival(135, 54);
  await (await awaitHeld()).fulfill(json({line: '已核实的回执', files: [{name: '第三版.txt', url: '/api/chat/files/third'}]}));
  await original.getByRole('link', {name: '第三版.txt'}).waitFor({timeout: 3000});
  await late.fulfill(json({line: '不应再出现的旧回执', files: []})).catch(() => {});
  assert.match(await original.innerText(), /已核实的回执/);
  assert.doesNotMatch(await original.innerText(), /不应再出现|冒充核验结果/);
  lookupFailure = 'missing';
  await arrival(136, 54);
  await original.getByText(/暂时查不到进展/).waitFor({timeout: 3000});
  assert.equal(await original.getByRole('link').count(), 0);
  assert.doesNotMatch(await original.innerText(), /已核实|内部拒绝信息/);
  // 同一句话原地重查：断网不是失权；权限错误也不能直接显示服务端细节。
  const recheck = original.getByRole('button', {name: '重新核对'});
  lookupFailure = 'offline';
  await recheck.click();
  await original.getByText(/网络断了，没连上箱庭/).waitFor({timeout: 6000});
  assert.doesNotMatch(await original.innerText(), /仍然可见|改口没赶上/);
  lookupFailure = 'missing';
  await recheck.click();
  await original.getByText(/暂时查不到进展/).waitFor({timeout: 3000});
  assert.doesNotMatch(await original.innerText(), /网络断了|内部拒绝信息/);
  lookupFailure = '';
  await recheck.click();
  await original.getByText(/改口没赶上/).waitFor({timeout: 3000});
  assert.ok(progress.every(([method, url]) => method === 'GET' && url === '/api/chat/threads/1/messages/54/progress'));
  await page.keyboard.press('Escape');
  await quote.click();
  await original.getByText(/暂时看不到这句原话/).waitFor({timeout: 3000});
  assert.doesNotMatch(await original.innerText(), /不是这句|只核对编号/);
  await original.getByRole('button', {name: '关闭'}).click();
  assert.equal(await ta.inputValue(), '还在输入的草稿');

  // 切走后不因迟来的读取结果弹回原话。
  let pending;
  await page.route('**/api/chat/threads/1?*before_id=*', route => { pending = route; }, {times: 1});
  const loading = page.waitForRequest(req => req.url().includes('before_id=55'), {timeout: 3000});
  await quote.click();
  await loading;
  await original.getByText(/正在找原话/).waitFor();
  await page.evaluate(() => window.chat.setActive(false));
  await original.waitFor({state: 'hidden', timeout: 3000});
  await pending.fulfill(json({thread: {id: 1}, messages: [{...MESSAGES[0], id: 54}]})).catch(() => {});
  await page.evaluate(() => window.chat.setActive(true));
  await quote.waitFor();
  assert.equal(await original.count(), 0);

  // 中间没再说话，实际回执不带 reply_to。只在后台结束时重核当前打开的最后一句。
  pendingFollowup = true;
  MESSAGES.push({...MESSAGES[0], id: 137, parent_id: 136});
  await arrival(138);
  const latest = page.locator('[data-msg-id="137"]');
  const exact = [];
  await page.route('**/api/chat/threads/1/messages/137/progress', route => {
    exact.push(route.request().method());
    return route.fulfill(json({line: pendingFollowup ? '已接手，还没收到结果。' : '已收到原件。', files: []}));
  });
  await latest.hover();
  await latest.getByRole('button', {name: '查这句话的进展'}).click();
  const detail = page.getByRole('dialog', {name: '这件事后来呢'});
  await detail.getByText(/已接手/).waitFor({timeout: 3000});
  pendingFollowup = false;
  await arrival(139);
  await detail.getByText('已收到原件。').waitFor({timeout: 3000});
  assert.deepEqual(exact, ['GET','GET']);
  await page.keyboard.press('Escape');
  assert.equal(await ta.inputValue(), '还在输入的草稿');

  // 同一段的上一件还没完，最新一句已经有了不带引文的回执。
  // 后台标志不会翻转；只能重核最新一句，别用同段消息替代结果。
  pendingFollowup = true;
  MESSAGES.push({...MESSAGES[0], id: 140, parent_id: 139});
  await arrival(141);
  let received = false;
  const checks = [];
  await page.route('**/api/chat/threads/1/messages/140/progress', route => {
    checks.push(route.request().method());
    return route.fulfill(json({line: received ? '原话乙收到了成果。' : '乙正在查办。', files: []}));
  });
  const newest = page.locator('[data-msg-id="140"]');
  await newest.hover();
  await newest.getByRole('button', {name: '查这句话的进展'}).click();
  await detail.getByText('乙正在查办。').waitFor({timeout: 3000});
  await arrival(142, 137);
  assert.deepEqual(checks, ['GET']);
  received = true;
  await arrival(143);
  await detail.getByText('原话乙收到了成果。').waitFor({timeout: 3000});
  assert.doesNotMatch(await detail.innerText(), /冒充核验结果/);
  assert.deepEqual(checks, ['GET', 'GET']);
  await page.keyboard.press('Escape');
  assert.equal(await ta.inputValue(), '还在输入的草稿');

  assert.deepEqual(pageErrors, [], `pageerror: ${pageErrors.join('; ')}`);
  assert.deepEqual(consoleErrors, [], `console.error: ${consoleErrors.join('; ')}`);
  console.log('OK ask_mobile_her_side: 390x844 上下文右侧抽屉与 1280x800 桌面三栏全部通过');
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
