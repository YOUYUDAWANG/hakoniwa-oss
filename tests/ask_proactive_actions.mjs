#!/usr/bin/env node
/**
 * 虹夏主动消息就地挂拍板卡与跳转入口（桌面 1280×800 与手机 390×844）：
 * 1. 纯文本主动消息补出的 page==='decide' 渲染「打开「等你定」›」并调用 host.openDecide()（不走 openPage）；
 *    page==='mail' 渲染「去「邮箱」看看 ›」并调用 host.openPage({page:'mail', ...})；
 * 2. 带未结建议卡的主动消息原地渲染内联 ApprovalStrip，不重复刷「打开「等你定」›」；
 *    点「查看并拍板」打开弹窗并确认后，原地收成「已拍板」芯片且触发 onRunFinished；
 * 3. 桌面 1280×800 与手机 390×844 均无横向溢出、卡片与按钮无裁切/重叠。
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

const MAIN_THREAD = {
  id: 101,
  title: '虹夏',
  model: '虹夏',
  archived: false,
  updated_at: '2026-11-25T09:16:00+09:00',
  preview: '卡片在『等你定』里，点一下我就把这条待办结掉',
  unread: false,
  pin: 'main',
};

const INITIAL_MESSAGES = [
  {
    id: 1,
    parent_id: null,
    role: 'assistant',
    speaker: 'nijika',
    model: '',
    status: 'done',
    error: '',
    created_at: '2026-11-25T08:27:00+09:00',
    parts: [
      { type: 'text', text: '主邮箱又来了一份账单提醒，卡片在『等你定』里，点一下『处理了』就行。' },
      { type: 'mention', page: 'mail', label: '邮箱' },
      { type: 'mention', page: 'decide', label: '等你定' },
    ],
  },
  {
    id: 2,
    parent_id: 1,
    role: 'assistant',
    speaker: 'nijika',
    model: '',
    status: 'done',
    error: '',
    created_at: '2026-11-25T09:16:00+09:00',
    parts: [
      { type: 'text', text: '卡片在『等你定』里，点一下我就把这条待办结掉，主邮箱原信我也留着了。' },
      {
        type: 'items',
        items: [
          { id: 525, title: '把 30TB 网盘续费待办结掉', state: 'ask', can_undo: false },
          { id: 524, title: '主邮箱账单已归档', state: 'done', can_undo: true },
        ],
      },
      { type: 'mention', page: 'decide', label: '等你定' },
      { type: 'mention', page: 'mail', label: '邮箱' },
    ],
  },
];

const ITEM_525_DETAIL = {
  id: 525, revision: '2'.repeat(64),
  kind: '待办',
  title: '把 30TB 网盘续费待办结掉',
  did: '已核对 App Store 账单与主邮箱续费回执',
  why: '你昨天已经补完点卡，可以顺手把这条跟进结掉',
  due: '2026-11-25',
  status: 'open',
  options: [
    { label: '处理了', does: 'accept', recommended: true },
    { label: '先留着', does: 'reject' },
  ],
  evidence: [{ label: '邮件回执', text: '主邮箱 09:15 收到扣款成功通知' }],
};

function pageHtml() {
  return `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>主动消息拍板卡与跳转入口</title>
<link rel="stylesheet" href="/static/agent-ui/ask.css">
<style>html,body,#host{height:100%;margin:0;background:#1c1916}#host{display:flex}#host>.ask{flex:1 1 auto;min-height:0}</style>
<div id="host" class="sp-ask"></div>
<script type="module">
  window.__events = { decide: 0, pages: [], runFinished: 0, toasts: [] };
  try {
    const { mountAsk } = await import('/static/agent-ui/ask.js');
    mountAsk(document.getElementById('host'), {
      herSide: true,
      pins: true,
      toast(msg) { window.__events.toasts.push(msg); },
      openDecide() { window.__events.decide += 1; },
      openPage(ui) { window.__events.pages.push(ui); },
      onRunFinished() { window.__events.runFinished += 1; },
    });
    document.documentElement.dataset.booted = '1';
  } catch (err) {
    document.documentElement.dataset.bootError = String(err && (err.stack || err));
  }
</script>`;
}

function shellHtml() {
  return `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>空间外壳 · 主动消息入口</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<style>html,body{margin:0;height:100%;background:#1c1916}</style>
<div id="toast-host" popover="manual"></div>
<div id="host" style="height:100%"></div>
<script type="module">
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
const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/talk') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(pageHtml());
    return;
  }
  if (url.pathname === '/shell') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(shellHtml());
    return;
  }
  if (url.pathname.startsWith('/static/')) {
    const file = path.normalize(path.join(STATIC, url.pathname.slice('/static/'.length)));
    if (file.startsWith(STATIC) && fs.existsSync(file)) {
      const ext = path.extname(file);
      const type = ext === '.css' ? 'text/css' : ext === '.js' ? 'text/javascript' : 'application/octet-stream';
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

try {
  for (const [width, height] of [[1280, 800], [390, 844]]) {
    const page = await browser.newPage({ viewport: { width, height } });
    const decideCalls = [];
    let item = ITEM_525_DETAIL, outcome = 'accepted', replies = 0;
    const json = (data) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(data) });
    await page.route('**/api/**', async (route) => {
      const req = route.request();
      const reqPath = new URL(req.url()).pathname;
      if (reqPath === '/api/chat/threads') return route.fulfill(json({ threads: [], more: false, pinned: [MAIN_THREAD] }));
      if (reqPath === '/api/chat/threads/101') return route.fulfill(json({ thread: MAIN_THREAD, messages: INITIAL_MESSAGES }));
      if (reqPath === '/api/chat/side') {
        return route.fulfill(json({
          topics: [], outline: [], memories: [], remembers: [], remembers_total: 0,
          her: { online: true, ever: true, last_seen_at: null, busy: false, line: '' },
          made: [], tasks: [], tasks_sampled_at: new Date().toISOString(),
        }));
      }
      if (reqPath === '/api/chat/current') return route.fulfill(json({ thread: MAIN_THREAD, spoken_at: null, fresh: true }));
      if (reqPath === '/api/chat/models') return route.fulfill(json({ models: ['虹夏'], default: '虹夏' }));
      if (reqPath === '/api/chat/her') return route.fulfill(json({ online: true, ever: true, last_seen_at: null, line: '' }));
      if (reqPath === '/api/butler/items/525') return route.fulfill(json({ item }));
      if (reqPath === '/api/butler/items/525/reply') {
        replies++;
        assert.deepEqual(JSON.parse(req.postData() || '{}'), {answer: '纸月', expected_revision: ITEM_525_DETAIL.revision});
        item = {...item, status:'accepted', action:{...item.action, answer:'纸月'}};
        return route.fulfill(json({item, run:null, thread:null, processing:'not_started'}));
      }
      if (reqPath === '/api/butler/items/525/decide' && req.method() === 'POST') {
        decideCalls.push(JSON.parse(req.postData() || '{}'));
        return route.fulfill(json({ item: {...item, status: outcome} }));
      }
      if (reqPath.startsWith('/api/nijika/screen')) return route.fulfill(json({ configured: false, reachable: false, sampled_at: new Date().toISOString() }));
      return route.fulfill(json({}));
    });

    await page.goto(`http://127.0.0.1:${port}/talk`, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => document.documentElement.dataset.booted === '1' && document.querySelector('[data-msg-id="2"]'), { timeout: 10000 });
    await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));

    const bootErr = await page.evaluate(() => document.documentElement.dataset.bootError || '');
    assert.equal(bootErr, '', bootErr);

    // 1. 消息 #1（纯文本补出的 mention）：同时有「去「邮箱」看看 ›」与「打开「等你定」›」
    const msg1Links = await page.locator('[data-msg-id="1"] .ask-op.is-links .ask-link').allTextContents();
    assert.deepEqual(msg1Links, ['去「邮箱」看看 ›', '打开「等你定」›'], `${width}×${height} msg1 links mismatch: ${msg1Links}`);

    // 点击「打开「等你定」›」调 host.openDecide()，不走 openPage
    await page.locator('[data-msg-id="1"] .ask-op.is-links .ask-link', { hasText: '打开「等你定」›' }).click();
    // 点击「去「邮箱」看看 ›」调 host.openPage({page:'mail', label:'邮箱'})
    await page.locator('[data-msg-id="1"] .ask-op.is-links .ask-link', { hasText: '去「邮箱」看看 ›' }).click();

    const evAfterLinks = await page.evaluate(() => window.__events);
    assert.equal(evAfterLinks.decide, 1, `${width}×${height} openDecide 未触发`);
    assert.equal(evAfterLinks.pages.length, 1, `${width}×${height} openPage 次数不对`);
    assert.equal(evAfterLinks.pages[0].page, 'mail');

    // 2. 消息 #2（带未结建议卡）：原地展示内联 ApprovalStrip，不重复刷「打开「等你定」›」
    const msg2LinksBefore = await page.locator('[data-msg-id="2"] .ask-op.is-links .ask-link').allTextContents();
    assert.deepEqual(msg2LinksBefore, ['去「邮箱」看看 ›'], `${width}×${height} 有未结内联拍板卡时不该重复刷「等你定」链接: ${msg2LinksBefore}`);
    const card = page.locator('[data-msg-id="2"] .ask-trigger-card.is-approval');
    assert.equal(await card.count(), 1, `${width}×${height} 未展示内联拍板卡`);
    assert.match(await card.textContent(), /把 30TB 网盘续费待办结掉/);

    // 布局检查：无横向溢出、卡片与按钮不超出视口且不重叠
    const layout = await page.evaluate(() => {
      const vw = window.innerWidth;
      const overflow = document.documentElement.scrollWidth - vw;
      const c = document.querySelector('[data-msg-id="2"] .ask-trigger-card.is-approval');
      const copy = c?.querySelector('.ask-trigger-copy')?.getBoundingClientRect();
      const btn = c?.querySelector('.ask-trigger-acts button')?.getBoundingClientRect();
      const cr = c?.getBoundingClientRect();
      const overlap = Boolean(copy && btn && copy.left < btn.right && copy.right > btn.left && copy.top < btn.bottom && copy.bottom > btn.top);
      return {
        overflow,
        cardRightOver: cr ? cr.right - vw : 999,
        btnRightOver: btn ? btn.right - vw : 999,
        overlap,
      };
    });
    assert.ok(layout.overflow <= 1, `${width}×${height} 页面横向溢出 ${layout.overflow}px`);
    assert.ok(layout.cardRightOver <= 1, `${width}×${height} 拍板卡超出视口右边 ${layout.cardRightOver}px`);
    assert.ok(layout.btnRightOver <= 1, `${width}×${height} 拍板按钮超出视口右边 ${layout.btnRightOver}px`);
    assert.equal(layout.overlap, false, `${width}×${height} 拍板卡文字与按钮重叠`);

    // 3. 点击「查看并拍板」打开弹窗并拍板 → 原地收成「已拍板」芯片
    await card.locator('button', { hasText: '查看并拍板' }).click();
    const modal = page.locator('dialog.ask-modal[open]');
    await modal.waitFor({ state: 'visible', timeout: 5000 });
    await modal.locator('button', { hasText: '处理了' }).click();
    await modal.waitFor({ state: 'hidden', timeout: 5000 });

    assert.equal(decideCalls.length, 1, `${width}×${height} 未调用 decide 接口`);
    assert.equal(decideCalls[0].decision, 'accept');
    const chip = page.locator('[data-msg-id="2"] .ask-settled-chip');
    await chip.waitFor({ state: 'visible', timeout: 5000 });
    assert.match(await chip.textContent(), /已拍板：把 30TB 网盘续费待办结掉（处理了）/);
    assert.equal(await card.count(), 0, `${width}×${height} 拍板后原触发卡未收起`);

    const evFinal = await page.evaluate(() => window.__events);
    assert.ok(evFinal.runFinished >= 1, `${width}×${height} 拍板后未通知外部刷新「等你定」`);
    // 同一条消息的旧窗口：延后不是回答，已在另一端定下的卡不再提供选项。
    item = {...ITEM_525_DETAIL, action:{type:'inquire'}, options:[{label:'纸月', does:'answer'}]};
    outcome = 'later';
    await page.reload();
    await card.getByText('查看并拍板').click();
    await modal.getByText('纸月').waitFor();
    await modal.getByText('以后再说').click();
    await chip.getByText(/^以后再说：/).waitFor();
    assert.deepEqual(decideCalls.at(-1), {decision:'later'});
    assert.equal(replies, 0);
    item = {...item, status:'accepted'};
    await page.reload();
    await card.getByText('查看并拍板').click();
    await modal.getByText(/^已回答：/).waitFor();
    assert.equal(await modal.getByText('纸月').count(), 0);
    await modal.getByRole('button', {name:'关闭'}).first().click();
    await chip.getByText(/^已回答：/).waitFor();
    item = ITEM_525_DETAIL;
    outcome = 'failed';
    await page.reload();
    await card.getByText('查看并拍板').click();
    await modal.getByText('处理了').click();
    await chip.getByText(/^没办成：/).waitFor();
    assert.doesNotMatch(await chip.innerText(), /已拍板|处理了/);
    // 对外操作的回执丢失也可能记为 failed，不等于操作没发生。
    item = {...ITEM_525_DETAIL, exec:{effect_state:'unknown'}};
    await page.reload();
    await card.getByText('查看并拍板').click();
    await modal.getByText('处理了').click();
    await chip.getByText(/^结果待核对：/).waitFor();
    assert.doesNotMatch(await chip.innerText(), /没办成|处理了|重试/);
    // 选择已存但没有启动原聊续答；重开可以读回所选，不应让本人再点一次。
    item = {...ITEM_525_DETAIL, action:{type:'inquire'}, options:[{label:'纸月', does:'answer'}]};
    await page.reload();
    await card.getByText('查看并拍板').click();
    await modal.getByRole('button', {name:'纸月'}).click();
    await chip.getByText(/已回答.*纸月/).waitFor();
    assert.match((await page.evaluate(() => window.__events.toasts)).at(-1), /已回答.*纸月.*未开始/);
    await page.reload();
    await card.getByText('查看并拍板').click();
    await modal.getByText(/^已回答：纸月$/).waitFor();
    assert.equal(await modal.getByRole('button', {name:'纸月'}).count(), 0);
    assert.equal(replies, 1);
    await page.close();

    // 4. 全壳联调（#/space/ask）：点击「打开「等你定」›」真实唤起 .sp-decide-dialog，点击「去「邮箱」看看 ›」真实切到 mail 姿态
    const shellPage = await browser.newPage({ viewport: { width, height } });
    await shellPage.route('**/api/**', async (route) => {
      const reqPath = new URL(route.request().url()).pathname;
      if (reqPath === '/api/space/stream') return route.abort();
      if (reqPath === '/api/chat/threads') return route.fulfill(json({ threads: [], more: false, pinned: [MAIN_THREAD] }));
      if (reqPath === '/api/chat/threads/101') return route.fulfill(json({ thread: MAIN_THREAD, messages: INITIAL_MESSAGES }));
      if (reqPath === '/api/chat/side') {
        return route.fulfill(json({
          topics: [], outline: [], memories: [], remembers: [], remembers_total: 0,
          her: { online: true, ever: true, last_seen_at: null, busy: false, line: '' },
          made: [], tasks: [], tasks_sampled_at: new Date().toISOString(),
        }));
      }
      if (reqPath === '/api/chat/current') return route.fulfill(json({ thread: MAIN_THREAD, spoken_at: null, fresh: true }));
      if (reqPath === '/api/chat/models') return route.fulfill(json({ models: ['虹夏'], default: '虹夏' }));
      if (reqPath === '/api/chat/her') return route.fulfill(json({ online: true, ever: true, last_seen_at: null, line: '' }));
      if (reqPath === '/api/butler/items') return route.fulfill(json({ items: [ITEM_525_DETAIL] }));
      if (reqPath === '/api/butler/items/525') return route.fulfill(json({ item: ITEM_525_DETAIL }));
      if (reqPath === '/api/butler') return route.fulfill(json({ config: { enabled: false, ready: false }, prefs: {}, loop: false, runs: [], usage: null }));
      if (reqPath === '/api/space/desk') return route.fulfill(json({ cards: [], cartridge: 'sunlit', curated_by: 'system' }));
      if (reqPath === '/api/space/wallpaper') return route.fulfill(json({ present: false }));
      if (reqPath === '/api/mail') return route.fulfill(json({ accounts: [], configured: false, items: [] }));
      if (reqPath === '/api/auth/passkeys') return route.fulfill(json({ you: 'owner:test', passkeys: [] }));
      if (reqPath.startsWith('/api/nijika/screen')) return route.fulfill(json({ configured: false, reachable: false, sampled_at: new Date().toISOString() }));
      return route.fulfill(json({}));
    });
    await shellPage.goto(`http://127.0.0.1:${port}/shell#/space/ask`, { waitUntil: 'domcontentloaded' });
    await shellPage.waitForFunction(
      () => (document.documentElement.dataset.spaceReady && document.querySelector('[data-msg-id="1"] .ask-op.is-links'))
        || document.documentElement.dataset.spaceError,
      null,
      { timeout: 20000 },
    );
    const spaceErr = await shellPage.evaluate(() => document.documentElement.dataset.spaceError || '');
    assert.equal(spaceErr, '', spaceErr);

    const shellOverflow = await shellPage.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    assert.ok(shellOverflow <= 1, `${width}×${height} 全壳 #/space/ask 横向溢出 ${shellOverflow}px`);

    await shellPage.locator('[data-msg-id="1"] .ask-op.is-links .ask-link', { hasText: '打开「等你定」›' }).click();
    await shellPage.locator('dialog.sp-decide-dialog[open]').waitFor({ state: 'visible', timeout: 5000 });
    await shellPage.keyboard.press('Escape');
    await shellPage.locator('dialog.sp-decide-dialog[open]').waitFor({ state: 'hidden', timeout: 5000 });

    await shellPage.locator('[data-msg-id="1"] .ask-op.is-links .ask-link', { hasText: '去「邮箱」看看 ›' }).click();
    await shellPage.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset?.posture === 'mail', null, { timeout: 5000 });
    await shellPage.close();
  }
  console.log('ok ask proactive actions (1280x800 & 390x844, standalone + space-shell)');
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
