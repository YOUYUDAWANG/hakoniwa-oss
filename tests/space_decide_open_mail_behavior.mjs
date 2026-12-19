// 等你定 → 去邮箱看原信端到端浏览器回归测试：
// 覆盖：1) 冷启动首次点击（含列表晚于详情返回防竞态、多封历史往来自动展开目标原信）；
//      2) URL 深链冷启动直达（含 QQ IMAP 冒号 ID）；
//      3) 已在邮箱页 + 跨账号切换 + 自动清除搜索与筛选条件；
//      4) 原信确实找不到 / 缺编号（桌面 1440px 与手机 390px 均明确提示且不残留上一封、不误开首封）；
//      5) 零外发保护。
// 用法：node tests/space_decide_open_mail_behavior.mjs
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');

const ACCT_MAIN = 'main@example.com';
const ACCT_WASEDA = 'student@waseda.example.jp';
const ACCT_QQ = '123456@qq.example.com';
const IMAP_MID = 'imap:123456@qq.example.com:1366984381:16207';

const nowIso = new Date().toISOString();
const ACCOUNTS = [
  { email: ACCT_MAIN, label: '主邮箱', display_label: '主', badge_label: '主', color_tag: 'amber', kind: 'gmail', can_send: true, can_modify: true, primary: true, unread_count: 1 },
  { email: ACCT_WASEDA, label: '学校邮箱', display_label: '早大', badge_label: '早大', color_tag: 'sky', kind: 'gmail', can_send: true, can_modify: true, primary: false, unread_count: 1 },
  { email: ACCT_QQ, label: 'QQ 邮箱', display_label: 'QQ', badge_label: 'QQ', color_tag: 'emerald', kind: 'imap', can_send: true, can_modify: true, primary: false, unread_count: 1 },
];

const THREADS = [
  {
    thread_key: 'th-main-1',
    id: 'main-msg-1',
    latest_msg_id: 'main-msg-1',
    account: ACCT_MAIN,
    account_label: '主',
    account_color: 'amber',
    from: 'Cloudflare <em@example.com>',
    from_name: 'Cloudflare',
    from_addr: 'em@example.com',
    sender_domain: 'em1.cloudflare.com',
    subject: 'Your recent traffic increase',
    snippet: '流量上升提醒',
    date: nowIso,
    box: 'inbox',
    lane: 'focus',
    unread: true,
    unread_count: 1,
    message_count: 1,
    can_reply: false,
    can_modify: true,
    timeline: [
      { id: 'main-msg-1', direction: 'inbound', account: ACCT_MAIN, from: 'Cloudflare <em@example.com>', from_name: 'Cloudflare', from_addr: 'em@example.com', to: ACCT_MAIN, subject: 'Your recent traffic increase', date: nowIso, body: '主账号正文：Cloudflare 流量统计通知。', attachments: [], links: [], finance_links: { transactions: [], subscriptions: [] } },
    ],
  },
  {
    thread_key: 'th-waseda-5',
    id: 'waseda-msg-5',
    latest_msg_id: 'waseda-msg-5',
    account: ACCT_WASEDA,
    account_label: '早大',
    account_color: 'sky',
    from: '及川研 教务 <office@example.com>',
    from_name: '及川研 教务',
    from_addr: 'office@example.com',
    sender_domain: 'example.com',
    subject: '【及川研】研究伦理与中期汇报通知',
    snippet: '共 5 封往来',
    date: nowIso,
    box: 'inbox',
    lane: 'focus',
    unread: true,
    unread_count: 1,
    message_count: 5,
    can_reply: true,
    can_modify: true,
    timeline: [1, 2, 3, 4, 5].map((i) => ({
      id: `waseda-msg-${i}`,
      direction: 'inbound',
      account: ACCT_WASEDA,
      from: '及川研 教务 <office@example.com>',
      from_name: '及川研 教务',
      from_addr: 'office@example.com',
      to: ACCT_WASEDA,
      subject: '【及川研】研究伦理与中期汇报通知',
      date: new Date(Date.now() - (6 - i) * 3600_000).toISOString(),
      body: i === 2
        ? '早大目标历史原信正文（第2封）：请提交研究伦理签字页原件。'
        : `第 ${i} 封常规往来内容。`,
      attachments: [],
      links: [],
      finance_links: { transactions: [], subscriptions: [] },
    })),
  },
  {
    thread_key: 'pia-thread-key',
    id: IMAP_MID,
    latest_msg_id: IMAP_MID,
    account: ACCT_QQ,
    account_label: 'QQ',
    account_color: 'emerald',
    from: 'Ticket PIA <user@example.com>',
    from_name: 'Ticket PIA',
    from_addr: 'user@example.com',
    sender_domain: 'pia.co.jp',
    subject: '【重要】ぴあ会員の退会に関するご連絡',
    snippet: '会员保留通知',
    date: nowIso,
    box: 'inbox',
    lane: 'focus',
    unread: false,
    unread_count: 0,
    message_count: 1,
    can_reply: false,
    can_modify: true,
    timeline: [
      { id: IMAP_MID, direction: 'inbound', account: ACCT_QQ, from: 'Ticket PIA <user@example.com>', from_name: 'Ticket PIA', from_addr: 'user@example.com', to: ACCT_QQ, subject: '【重要】ぴあ会員の退会に関するご連絡', date: nowIso, body: 'QQ 邮箱原信正文：请在 2027 年 1 月 17 日前登录 Ticket PIA 保留账号。', attachments: [], links: [], finance_links: { transactions: [], subscriptions: [] } },
    ],
  },
];

const MAIL_TODOS = [
  { id: 'waseda-msg-2', ids: ['waseda-msg-2'], thread_key: 'th-waseda-5', domain: 'example.com', subject: '【及川研】研究伦理与中期汇报通知', action: '早大：提交研究伦理签字页', summary: '第 2 封邮件要求提交电子签字页', in_days: 0, count: 1, account: ACCT_WASEDA },
  { id: IMAP_MID, ids: [IMAP_MID], thread_key: 'pia-thread-key', domain: 'pia.co.jp', subject: '【重要】ぴあ会員の退会に関するご連絡', action: 'QQ：登录 Ticket PIA 保留会员', summary: '未登录将退会', in_days: 1, count: 1, account: ACCT_QQ },
  { id: 'missing-deleted-99', ids: ['missing-deleted-99'], thread_key: 'th-missing-99', domain: 'deleted.example.jp', subject: '已删除的原信', action: '已删除原信的待办', summary: '测试原信不存在时明确提示', in_days: 1, count: 1, account: ACCT_MAIN },
  { id: '', ids: [], thread_key: '', domain: 'broken.example.jp', subject: '损坏待办', action: '缺编号待办测试', summary: '缺少邮件编号', in_days: 2, count: 1, account: ACCT_MAIN },
];

const DRAFTS = [
  { id: 77, subject: '周四面谈的时间', to: ['sensei@waseda.example.jp'], cc: [], account: ACCT_WASEDA, created_by: 'butler:', why: '确认面谈时间', body: '先生、木曜日の15時はいかがでしょうか。', created_at: nowIso },
];

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>去邮箱看原信回归测试</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<style>html,body{margin:0;background:#1c1916}</style>
<div id="toast-host" popover="manual"></div>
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
const TYPES = { '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.webp': 'image/webp', '.png': 'image/png', '.woff2': 'font/woff2' };
const json = (res, code, body) => { res.writeHead(code, { 'content-type': 'application/json; charset=utf-8' }); res.end(JSON.stringify(body)); };

const detailRequests = [];
const listRequests = [];
const outboxPosts = [];
let slowListMs = 220;

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (req.method === 'POST') {
    if (url.pathname.startsWith('/api/mailbox/outbox')) outboxPosts.push(url.pathname);
    return json(res, 200, { ok: true });
  }
  if (url.pathname === '/api/space/decide') {
    return json(res, 200, { pending: [], cards: [], drafts: DRAFTS, promises: [], portrait: [], mail_todo: MAIL_TODOS, sampled_at: nowIso });
  }
  if (url.pathname === '/api/space/desk') {
    return json(res, 200, { version: 1, mode: 'flow', cleared: true, manifest: { lead_compass: null, curated_cards: [], workshop_strip: { active_count: 0, items: [] }, shield_whisper: { text: '' } }, awaiting_handoffs: [] });
  }
  if (url.pathname === '/api/space/stream') {
    res.writeHead(200, { 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-cache' });
    res.write(': ok\n\n');
    return;
  }
  if (url.pathname === '/api/mailbox/outbox') {
    return json(res, 200, { pending: DRAFTS, recent: [] });
  }
  if (url.pathname === '/api/mailbox/threads') {
    const acct = url.searchParams.get('account') || 'all';
    const tab = url.searchParams.get('tab') || 'todo';
    const q = url.searchParams.get('q') || '';
    listRequests.push({ account: acct, tab, q });
    const scoped = THREADS.filter((t) => acct === 'all' || t.account === acct);
    const filtered = q ? scoped.filter((t) => `${t.subject} ${t.from}`.toLowerCase().includes(q.toLowerCase())) : scoped;
    const respond = () => json(res, 200, {
      account: acct,
      view: acct === 'all' ? 'aggregate' : 'account',
      kind: acct === 'all' ? 'aggregate' : 'gmail',
      tab,
      counts: { todo: scoped.length, unread: scoped.filter((t) => t.unread).length, all: scoped.length },
      accounts: ACCOUNTS,
      primary: ACCT_MAIN,
      can_send: true,
      sync: { total: ACCOUNTS.length, oldest_sync: nowIso, needs_reauth: [], never: [], errors: [] },
      threads: filtered,
      messages: filtered,
    });
    if (slowListMs > 0) setTimeout(respond, slowListMs);
    else respond();
    return;
  }
  if (url.pathname.startsWith('/api/mailbox/threads/')) {
    const key = decodeURIComponent(url.pathname.slice('/api/mailbox/threads/'.length));
    const acct = url.searchParams.get('account') || '';
    const mid = url.searchParams.get('message_id') || '';
    detailRequests.push({ key, account: acct, message_id: mid });
    const hit = THREADS.find((t) => {
      if (acct && t.account !== acct) return false;
      if (t.thread_key === key || t.id === key) return true;
      return t.timeline.some((m) => m.id === key || (mid && m.id === mid));
    });
    if (!hit) {
      return json(res, 409, { error: 'butler', detail: acct ? `在 ${acct} 里找不到这封原信（可能已删除或尚未同步）` : '找不到这封原信（可能已删除或尚未同步）' });
    }
    const targetMsg = hit.timeline.find((m) => (mid && m.id === mid) || m.id === key);
    return json(res, 200, {
      thread: {
        thread_key: hit.thread_key,
        account: hit.account,
        account_label: hit.account_label,
        account_color: hit.account_color,
        subject: hit.subject,
        latest_msg_id: hit.latest_msg_id,
        target_msg_id: targetMsg?.id || hit.latest_msg_id,
        box: hit.box,
        lane: hit.lane,
        sender_domain: hit.sender_domain,
        message_count: hit.timeline.length,
        unread_count: hit.unread_count,
        can_reply: hit.can_reply,
        can_modify: hit.can_modify,
      },
      sender_profile: null,
      messages: hit.timeline,
    });
  }
  if (url.pathname.startsWith('/api/')) return json(res, 200, { ok: true, chat_turns: [] });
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

try {
  // ---- 场景 1：冷启动（从未开过邮箱）→ 等你定 → 点击非主账号历史原信（5 封里的第 2 封），且列表刻意慢 220ms 验证无竞态 ----
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 400)));
  await page.goto(`http://127.0.0.1:${port}/harness.html#/space/desk`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady === '1', null, { timeout: 15000 });
  await page.locator('.sp-decide-pill').waitFor({ state: 'visible' });
  await page.locator('.sp-decide-pill').click();
  await page.locator('dialog.sp-decide-dialog[open]').waitFor({ state: 'visible' });

  const wasedaCard = page.locator('dialog.sp-decide-dialog .sp-decide-card', { hasText: '早大：提交研究伦理签字页' });
  await wasedaCard.locator('button.say-link', { hasText: '去邮箱看原信' }).click();

  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'mail', null, { timeout: 8000 });
  await page.waitForSelector(`.sp-mail-letter[data-account="${ACCT_WASEDA}"]`, { timeout: 8000 });
  // 等慢速列表返回后，确认右侧正文与左轨账号都没有被竞态冲掉
  await page.waitForTimeout(380);
  const s1 = await page.evaluate(() => ({
    hash: location.hash,
    activeAcct: document.querySelector('.sp-mail-acct-row.is-on')?.dataset.accountEmail || '',
    letterAcct: document.querySelector('.sp-mail-letter')?.dataset.account || '',
    targetMsgId: document.querySelector('.sp-mail-letter')?.dataset.targetMsgId || '',
    targetExpanded: Boolean(document.querySelector('.sp-mail-msg-item[data-target-msg="1"].is-expanded')),
    bodyText: document.querySelector('.sp-mail-msg-item[data-target-msg="1"]')?.textContent || '',
    selectedRowKey: document.querySelector('.sp-mail-row.is-selected')?.dataset.threadKey || '',
  }));
  assert.equal(s1.activeAcct, ACCT_WASEDA, `左轨应切到早大账号：${JSON.stringify(s1)}`);
  assert.equal(s1.letterAcct, ACCT_WASEDA);
  assert.equal(s1.targetMsgId, 'waseda-msg-2');
  assert.equal(s1.targetExpanded, true, '目标历史原信（第2封）应直接展开');
  assert.match(s1.bodyText, /早大目标历史原信正文（第2封）/);
  assert.equal(s1.selectedRowKey, 'th-waseda-5', '列表加载完后应高亮对应会话');
  assert.match(s1.hash, /message_id=waseda-msg-2/);
  assert.match(s1.hash, /account=student%40waseda\.example\.jp/);

  // ---- 场景 2：已在邮箱页 + 先切到主账号并加上搜索词和「仅未读」→ 再点「等你定」里 QQ IMAP 原信 ----
  slowListMs = 40;
  await page.locator(`.sp-mail-acct-row[data-account-email="${ACCT_MAIN}"] button.sp-mail-acct-item`).click();
  await page.waitForSelector(`.sp-mail-acct-row.is-on[data-account-email="${ACCT_MAIN}"]`, { timeout: 5000 });
  await page.locator('.sp-mail-search').fill('不存在的搜索词');
  await page.locator('.sp-mail-search').press('Enter');
  await page.waitForTimeout(120);
  await page.locator('.sp-mail-chip', { hasText: '仅未读' }).click();
  await page.waitForTimeout(120);

  await page.locator('.sp-decide-pill').click();
  await page.locator('dialog.sp-decide-dialog[open]').waitFor({ state: 'visible' });
  const qqCard = page.locator('dialog.sp-decide-dialog .sp-decide-card', { hasText: 'QQ：登录 Ticket PIA 保留会员' });
  await qqCard.locator('button.say-link', { hasText: '去邮箱看原信' }).click();
  await page.waitForSelector(`.sp-mail-letter[data-account="${ACCT_QQ}"]`, { timeout: 8000 });
  await page.waitForTimeout(150);
  const s2 = await page.evaluate(() => ({
    activeAcct: document.querySelector('.sp-mail-acct-row.is-on')?.dataset.accountEmail || '',
    searchVal: document.querySelector('.sp-mail-search')?.value || '',
    letterText: document.querySelector('.sp-mail-letter')?.textContent || '',
  }));
  assert.equal(s2.activeAcct, ACCT_QQ, `已在邮箱页时应切到 QQ 账号：${JSON.stringify(s2)}`);
  assert.equal(s2.searchVal, '', '跳转看原信时应清掉挡路的旧搜索词');
  assert.match(s2.letterText, /QQ 邮箱原信正文/);

  // ---- 场景 3：原信确实找不到（桌面端：不残留上一封 QQ 正文、不误开首封、明确提示） ----
  await page.locator('.sp-decide-pill').click();
  await page.locator('dialog.sp-decide-dialog[open]').waitFor({ state: 'visible' });
  const missingCard = page.locator('dialog.sp-decide-dialog .sp-decide-card', { hasText: '已删除原信的待办' });
  await missingCard.locator('button.say-link', { hasText: '去邮箱看原信' }).click();
  await page.waitForSelector('.sp-mail-error-state', { timeout: 6000 });
  await page.waitForTimeout(150);
  const s3 = await page.evaluate(() => ({
    hasLetter: Boolean(document.querySelector('.sp-mail-letter')),
    errTitle: document.querySelector('.sp-mail-error-title')?.textContent || '',
    errText: document.querySelector('.sp-mail-error-state')?.textContent || '',
  }));
  assert.equal(s3.hasLetter, false, '找不到原信时不得残留上一封正文或误开其他信');
  assert.equal(s3.errTitle, '找不到这封原信');
  assert.match(s3.errText, /main@example\.com/);

  // ---- 场景 4：手机 390px 视口下的缺编号待办 & 找不到提示必须可见（不被 CSS 藏掉），且可点返回收件箱 ----
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(120);
  await page.locator('.sp-decide-pill').click();
  await page.locator('dialog.sp-decide-dialog[open]').waitFor({ state: 'visible' });
  const restSummary = page.locator('dialog.sp-decide-dialog .say-rest > summary');
  if (await restSummary.count()) await restSummary.click();
  const brokenCard = page.locator('dialog.sp-decide-dialog .sp-decide-card', { hasText: '缺编号待办测试' });
  await brokenCard.locator('button.say-link', { hasText: '去邮箱看原信' }).click();
  await page.waitForSelector('.sp-mail-error-state', { state: 'visible', timeout: 6000 });
  const s4 = await page.evaluate(() => {
    const err = document.querySelector('.sp-mail-error-state');
    const list = document.querySelector('.sp-mail-list-pane');
    const root = document.querySelector('.sp-mail-posture');
    return {
      errVisible: Boolean(err && getComputedStyle(err).display !== 'none' && err.getBoundingClientRect().height > 40),
      listHidden: Boolean(list && getComputedStyle(list).display === 'none'),
      errText: err?.textContent || '',
      overflow: root ? root.scrollWidth - root.clientWidth : -1,
    };
  });
  assert.equal(s4.errVisible, true, `手机端找不到原信提示必须可见：${JSON.stringify(s4)}`);
  assert.equal(s4.listHidden, true, '手机端显示错误页时列表应让位');
  assert.match(s4.errText, /缺少邮件编号/);
  assert.ok(s4.overflow <= 2, `手机宽不应横向溢出：${s4.overflow}`);
  await page.locator('.sp-mail-error-state .sp-mail-back').click();
  await page.waitForSelector('.sp-mail-list-pane', { state: 'visible', timeout: 5000 });

  // ---- 场景 5：URL 冷启动直达（全新页面直接带 message_id + account 参数） ----
  const coldPage = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  coldPage.on('pageerror', (e) => errors.push(String(e).slice(0, 400)));
  await coldPage.goto(
    `http://127.0.0.1:${port}/harness.html#/space/mail?message_id=${encodeURIComponent(IMAP_MID)}&account=${encodeURIComponent(ACCT_QQ)}`,
    { waitUntil: 'domcontentloaded' },
  );
  await coldPage.waitForFunction(() => document.documentElement.dataset.spaceReady === '1', null, { timeout: 15000 });
  await coldPage.waitForSelector(`.sp-mail-letter[data-account="${ACCT_QQ}"]`, { timeout: 8000 });
  await coldPage.waitForTimeout(150);
  const s5 = await coldPage.evaluate(() => ({
    activeAcct: document.querySelector('.sp-mail-acct-row.is-on')?.dataset.accountEmail || '',
    letterText: document.querySelector('.sp-mail-letter')?.textContent || '',
  }));
  assert.equal(s5.activeAcct, ACCT_QQ);
  assert.match(s5.letterText, /QQ 邮箱原信正文/);
  await coldPage.close();

  // ---- 场景 6：正在写信有未保存文字时，点草稿卡「去邮箱改一下」先弹确认、点取消保留手写内容 ----
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.locator('.sp-mail-compose-cta').click();
  await page.waitForSelector('.sp-mail-compose', { timeout: 5000 });
  await page.locator('.sp-mail-compose textarea').fill('正在手写的未保存正文内容');
  await page.locator('.sp-decide-pill').click();
  await page.locator('dialog.sp-decide-dialog[open]').waitFor({ state: 'visible' });
  const restBtn = page.locator('dialog.sp-decide-dialog .say-rest > summary');
  if (await restBtn.count()) await restBtn.click();
  const draftCard = page.locator('dialog.sp-decide-dialog .sp-decide-card', { hasText: '周四面谈的时间' });
  await draftCard.locator('button.say-link', { hasText: '去邮箱改一下' }).click();
  const alertDlg = page.locator('dialog.ui-alert[open]');
  await alertDlg.waitFor({ state: 'visible', timeout: 5000 });
  await alertDlg.locator('button', { hasText: '取消' }).click();
  await page.waitForFunction(() => !document.querySelector('dialog.ui-alert[open]'));
  assert.equal(await page.locator('.sp-mail-compose textarea').inputValue(), '正在手写的未保存正文内容', '取消切草稿后不得覆盖用户正在写的内容');

  assert.deepEqual(outboxPosts, [], `看原信链路绝不能触发外发邮件：${JSON.stringify(outboxPosts)}`);
  assert.deepEqual(errors, [], `页面不应有未捕获异常：${JSON.stringify(errors)}`);
  console.log('ok decide open mail', JSON.stringify({ detailRequests: detailRequests.length, listRequests: listRequests.length }));
} finally {
  await browser.close();
  server.close();
}
