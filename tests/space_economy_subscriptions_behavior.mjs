// 经济页固定订阅统一真源与双视口抽屉交互实测（1280x800 + 390x844）
// 覆盖：经济页 KPI 含邮箱识别已排期与未写下次扣款 -> 抽屉展示手记/邮箱识别来源标识 ->
// 邮箱识别项一键转手记（带 replaces_key）与二段确认静音（/api/subscriptions/mute）->
// 日历页顶部「没写下次扣款」笔数与经济页完全一致，双视口无横向溢出与报错。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>箱庭经济订阅验收</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<style>html,body{margin:0;background:#1c1916}</style>
<div id="toast-host" popover="manual"></div>
<div id="host"></div>
<script type="module">
  import spaceView from '/static/space/space-shell.js';
  const host = document.getElementById('host');
  try {
    await spaceView(host);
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

const TYPES = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
  '.png': 'image/png',
  '.woff2': 'font/woff2',
};

const state = {
  manualOverrides: [],
  mutedKeys: new Set(),
  posts: [],
};

function currentSubs() {
  const replaced = new Set(state.manualOverrides.map((m) => m.replaces_key).filter(Boolean));
  const baseManual = [
    { id: 1, sub_key: 'manual:1', source: 'manual', source_label: '手记', service: '房租', plan: '', amount: 73440, currency: 'JPY', period: 'month', monthly: 73440, monthly_jpy: 73440, next_renewal: '2026-11-27', active: true },
    { id: 2, sub_key: 'manual:2', source: 'manual', source_label: '手记', service: 'So-net', plan: '网费', amount: 8470, currency: 'JPY', period: 'month', monthly: 8470, monthly_jpy: null, next_renewal: null, active: true },
  ];
  const baseMail = [
    { id: null, sub_key: 'auto:povo:JPY:264:month', source: 'mail', source_label: '邮箱识别', service: 'povo', plan: '月付流量', amount: 264, currency: 'JPY', period: 'month', monthly: 264, monthly_jpy: 264, next_renewal: '2026-12-05', active: true, estimated: true },
    { id: null, sub_key: 'auto:apple:TRY:2949.99:month', source: 'mail', source_label: '邮箱识别', service: 'Apple/Google 30TB', plan: '30TB', amount: 2949.99, currency: 'TRY', period: 'month', monthly: 2949.99, monthly_jpy: 13274.96, next_renewal: '2026-12-10', active: true, estimated: false },
    { id: null, sub_key: 'auto:openai:JPY:21490:none', source: 'mail', source_label: '邮箱识别', service: 'OPENAI', plan: 'API', amount: 21490, currency: 'JPY', period: 'none', monthly: null, monthly_jpy: null, next_renewal: null, active: true, estimated: false },
  ].filter((s) => !replaced.has(s.sub_key) && !state.mutedKeys.has(s.sub_key));
  return [...baseManual, ...state.manualOverrides, ...baseMail];
}

function buildSnapshot() {
  const subs = currentSubs();
  const scheduledJpy = Math.round(subs.filter((s) => s.next_renewal && s.monthly_jpy).reduce((acc, s) => acc + s.monthly_jpy, 0) * 100) / 100;
  const undated = subs.filter((s) => !s.next_renewal).map((s) => ({
    service: s.service, plan: s.plan, amount: s.amount, currency: s.currency, period: s.period, monthly: s.monthly, source: s.source, sub_key: s.sub_key,
  }));
  return {
    ok: true,
    generated_at: '2026-11-25T02:00:00+00:00',
    today: '2026-11-25',
    cached: false,
    personal_finance: {
      owner: '个人',
      currency: 'JPY',
      month_spent: 12000,
      month_spent_folded: false,
      month_spent_in_jpy: true,
      expense_note: '',
      month_spent_by_currency: { JPY: 12000 },
      budget_total: 100000,
      budget_by_currency: { JPY: 100000 },
      budget_remaining: 88000,
      budget_remaining_by_currency: { JPY: 88000 },
      upcoming_subscriptions_total: scheduledJpy,
      subscriptions_jpy: scheduledJpy,
      upcoming_subscriptions_by_currency: { JPY: scheduledJpy },
      undated_subscriptions: undated,
      subscriptions: subs,
      daily_series: [],
      categories: [],
      recent_items: [],
      fx: { ok: true, needed: ['TRY'], note: '里拉按今天的公开中间价折成日元' },
      books: ['个人收支'],
      note: '只算个人收支这本账',
    },
    company_finance: {
      owner: '公司', currency: 'JPY', month_spent: 0, month_spent_by_currency: {}, budget_total: 0, budget_by_currency: {},
      upcoming_subscriptions_total: 0, subscriptions_jpy: 0, upcoming_subscriptions_by_currency: {}, undated_subscriptions: [], subscriptions: [],
      daily_series: [], categories: [], recent_items: [], fx: { ok: true, needed: [] }, books: ['合伙卡牌', '自营生意'], note: '',
    },
    mercari_studio: { currency: 'JPY', in_transit_total: 0, received_30d: 0, funnel: [], daily_series: [], shop: { orders: 0 } },
    books: { daigou: { count: 0 }, partner: { book: '合伙卡牌' }, own: { book: '自营生意' } },
    rhythm_telemetry: { hourly_spectrum: [], rings: {} },
    projects_momentum: { goals: [], repos: [], series: [] },
    fleet_telemetry: { nodes: [], hands: [], quota_sync: { ok: true }, shield_today: { muted: 0, archived: 0 } },
  };
}

function buildSubSheet() {
  const subs = currentSubs();
  const manualN = subs.filter((s) => s.source === 'manual').length;
  const mailN = subs.filter((s) => s.source === 'mail').length;
  const undatedN = subs.filter((s) => !s.next_renewal).length;
  return {
    ok: true,
    kind: 'personal_finance',
    id: 'subscriptions',
    kind_label: '个人固定订阅',
    sheet_mode: 'subscriptions',
    default_book: '个人收支',
    owner: '个人',
    title: '个人固定订阅明细',
    subtitle: `个人自动续费项目 · 在订 ${subs.length} 项（手记 ${manualN} · 邮箱识别 ${mailN}）`,
    verified_at: '2026-11-25T02:00:00+00:00',
    summary: '手记与邮箱自动识别的在订项目都在这里。手记项点开可改；邮箱识别项可转成手记修正归属与续费日，或静音不再计入。',
    fields: [
      { label: '归属', value: '个人' },
      { label: '在订项数', value: `${subs.length} 项（手记 ${manualN} · 邮箱识别 ${mailN}）` },
      ...(undatedN ? [{ label: '没写下次扣款', value: `${undatedN} 项` }] : []),
    ],
    body_text: '',
    active_count: subs.length,
    undated_count: undatedN,
    items: subs.map((s) => {
      if (s.source === 'manual') {
        return {
          id: String(s.id),
          kind: 'subscription',
          source: 'manual',
          source_label: '手记',
          sub_key: s.sub_key,
          active: true,
          title: s.service,
          subtitle: `手记 · 每月 · ${s.next_renewal ? `下次 ${s.next_renewal.slice(5).replace('-', '/')}` : '没写下次扣款'}`,
          amount: s.amount,
          currency: s.currency,
          at: s.next_renewal || '',
          record: {
            collection: 'manual_subscriptions',
            id: s.id,
            service: s.service,
            plan: s.plan,
            amount: s.amount,
            currency: s.currency,
            period: s.period,
            next_renewal: s.next_renewal || '',
            owner: '个人',
            replaces_key: s.replaces_key || '',
            note: '',
            active: true,
          },
        };
      }
      return {
        id: s.sub_key,
        kind: 'subscription',
        source: 'mail',
        source_label: '邮箱识别',
        sub_key: s.sub_key,
        active: true,
        title: s.service,
        subtitle: `邮箱识别 · ${s.next_renewal ? `下次 ${s.next_renewal.slice(5).replace('-', '/')}` : '没写下次扣款'}`,
        amount: s.amount,
        currency: s.currency,
        at: s.next_renewal || '',
        record: null,
        override_draft: {
          collection: 'manual_subscriptions',
          service: s.service,
          plan: s.plan,
          amount: s.amount,
          currency: s.currency,
          period: s.period === 'none' ? 'month' : s.period,
          next_renewal: s.next_renewal || '',
          owner: '个人',
          replaces_key: s.sub_key,
          note: '',
          active: true,
        },
      };
    }),
  };
}

function buildCalendar() {
  const subs = currentSubs();
  const undated = subs.filter((s) => !s.next_renewal).map((s) => ({
    service: s.service,
    plan: s.plan,
    amount: s.amount,
    currency: s.currency,
    period: s.period,
    amount_text: s.currency === 'JPY' ? `¥${Number(s.amount).toLocaleString('en-US')}` : `${s.amount} ${s.currency}`,
  }));
  return {
    ok: true,
    today: '2026-11-25',
    month: '2026-11',
    selected_date: '2026-11-25',
    cells: Array.from({ length: 42 }, (_, idx) => ({
      date: `2026-11-${String((idx % 28) + 1).padStart(2, '0')}`,
      day: (idx % 28) + 1,
      in_month: idx < 30,
      is_today: idx === 24,
      events: [],
      markers: [],
    })),
    selected_detail: { date: '2026-11-25', events: [], markers: [], transactions: [], traces: [] },
    agenda_7d: [],
    undated_subscriptions: undated,
    calendars: [],
    sync: { ok: true, accounts: [] },
  };
}

function readJsonBody(req) {
  return new Promise((resolve) => {
    let raw = '';
    req.on('data', (c) => { raw += c; });
    req.on('end', () => {
      try { resolve(JSON.parse(raw || '{}')); } catch { resolve({}); }
    });
  });
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/econ-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (url.pathname === '/api/auth/state') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ authenticated: true, role: 'owner', owner: true }));
    return;
  }
  if (url.pathname === '/api/observatory/snapshot') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(buildSnapshot()));
    return;
  }
  if (url.pathname === '/api/cellar/sheet' && url.searchParams.get('id') === 'subscriptions') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(buildSubSheet()));
    return;
  }
  if (url.pathname === '/api/space/calendar') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(buildCalendar()));
    return;
  }
  if (url.pathname === '/api/c/manual_subscriptions' && req.method === 'POST') {
    const body = await readJsonBody(req);
    state.posts.push({ path: url.pathname, body });
    const id = 100 + state.manualOverrides.length;
    state.manualOverrides.push({
      id,
      sub_key: `manual:${id}`,
      source: 'manual',
      source_label: '手记',
      service: body.service,
      plan: body.plan || '',
      amount: Number(body.amount),
      currency: body.currency || 'JPY',
      period: body.period || 'month',
      monthly: Number(body.amount),
      monthly_jpy: body.currency === 'JPY' ? Number(body.amount) : null,
      next_renewal: body.next_renewal || null,
      replaces_key: body.replaces_key || '',
      active: body.active !== false,
    });
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ ok: true, item: { id, ...body } }));
    return;
  }
  if (url.pathname === '/api/subscriptions/mute' && req.method === 'POST') {
    const body = await readJsonBody(req);
    state.posts.push({ path: url.pathname, body });
    if (body.sub_key) state.mutedKeys.add(body.sub_key);
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ ok: true, sub_key: body.sub_key, muted: true }));
    return;
  }
  if (url.pathname === '/api/space/stream') {
    res.writeHead(404, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ error: 'not_found' }));
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ ok: true, items: [], manifests: [], version: 0, active: null }));
    return;
  }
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
  // 1. 桌面 1280x800：核对经济页含邮箱识别总计与 2 笔未写下次扣款，点开抽屉并完成转手记覆盖与静音
  const desktop = await browser.newPage({ viewport: { width: 1280, height: 800 }, reducedMotion: 'reduce' });
  desktop.on('pageerror', (e) => errors.push(`desktop: ${e}`));
  await desktop.goto(`http://127.0.0.1:${port}/econ-harness.html#/space/economy`, { waitUntil: 'domcontentloaded' });
  await desktop.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await desktop.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
  await desktop.waitForFunction(() => Boolean(document.querySelector('link[data-hk-space-css]')?.sheet), null, { timeout: 10000 });

  const tile = desktop.locator('.sp-kpi-tile', { hasText: '个人固定订阅' });
  await tile.waitFor({ state: 'visible', timeout: 10000 });
  const tileText = await tile.innerText();
  // 73440 + 264 + 13274.96 = 86978.96 -> ¥86,979
  assert.match(tileText, /86,979/, `经济页应包含邮箱识别已排期订阅，实际: ${tileText}`);
  assert.match(tileText, /另有 2 笔没写下次扣款/, `经济页副文应计入邮箱识别无日期项，实际: ${tileText}`);

  await tile.click();
  const dlg = desktop.locator('dialog.sp-dialog[open]');
  await dlg.locator('.sp-sheet-list').waitFor({ state: 'visible', timeout: 10000 });
  const dlgText = await dlg.innerText();
  assert.match(dlgText, /手记 2 · 邮箱识别 3/);
  assert.match(dlgText, /povo/);
  assert.match(dlgText, /Apple\/Google 30TB/);
  assert.match(dlgText, /OPENAI/);

  const desktopOverflow = await dlg.evaluate((node) => {
    const body = node.querySelector('.sp-dialog-body');
    return body ? body.scrollWidth - body.clientWidth : 0;
  });
  assert.ok(desktopOverflow <= 1, `桌面抽屉存在横向溢出: ${desktopOverflow}px`);

  // 点击 povo 的「转手记」并保存覆盖（应携带 replaces_key）
  const povoRow = dlg.locator('.sp-sheet-row.is-mail-sub', { hasText: 'povo' });
  await povoRow.locator('button', { hasText: '转手记' }).click();
  await dlg.locator('button[type="submit"]', { hasText: '保存并覆盖识别项' }).click();
  await dlg.locator('.sp-sheet-row.is-clickable', { hasText: 'povo' }).waitFor({ state: 'visible', timeout: 10000 });
  const overridePost = state.posts.find((p) => p.path === '/api/c/manual_subscriptions');
  assert.ok(overridePost, '转手记应提交 POST /api/c/manual_subscriptions');
  assert.equal(overridePost.body.replaces_key, 'auto:povo:JPY:264:month');
  assert.equal(await dlg.locator('.sp-sheet-row.is-mail-sub', { hasText: 'povo' }).count(), 0, '覆盖后 povo 不应再以邮箱识别项重复出现');

  // 点击 OPENAI 的「静音」二段确认
  const openaiRow = dlg.locator('.sp-sheet-row.is-mail-sub', { hasText: 'OPENAI' });
  const muteBtn = openaiRow.locator('button', { hasText: '静音' });
  await muteBtn.click();
  assert.match(await muteBtn.innerText(), /确认静音/);
  await muteBtn.click();
  await desktop.waitForFunction(() => {
    const d = document.querySelector('dialog.sp-dialog[open]');
    return Boolean(d?.querySelector('.sp-sheet-list')) && !d.innerText.includes('OPENAI');
  }, null, { timeout: 10000 });
  const mutePost = state.posts.find((p) => p.path === '/api/subscriptions/mute');
  assert.ok(mutePost && mutePost.body.sub_key === 'auto:openai:JPY:21490:none', '静音应调用 /api/subscriptions/mute');
  await desktop.close();

  // 2. 手机 390x844：检查经济页卡片、抽屉无横向溢出，并与日历页顶部「没写下次扣款」一致（此时剩 1 笔 So-net）
  const mobile = await browser.newPage({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce' });
  mobile.on('pageerror', (e) => errors.push(`mobile: ${e}`));
  await mobile.goto(`http://127.0.0.1:${port}/econ-harness.html#/space/economy`, { waitUntil: 'domcontentloaded' });
  await mobile.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await mobile.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
  await mobile.waitForFunction(() => Boolean(document.querySelector('link[data-hk-space-css]')?.sheet), null, { timeout: 10000 });

  const mobileTile = mobile.locator('.sp-kpi-tile', { hasText: '个人固定订阅' });
  await mobileTile.waitFor({ state: 'visible', timeout: 10000 });
  assert.match(await mobileTile.innerText(), /另有 1 笔没写下次扣款/);
  await mobileTile.click();
  const mobileDlg = mobile.locator('dialog.sp-dialog[open]');
  await mobileDlg.locator('.sp-sheet-list').waitFor({ state: 'visible', timeout: 10000 });
  const mobileOverflow = await mobileDlg.evaluate((node) => {
    const body = node.querySelector('.sp-dialog-body');
    return body ? body.scrollWidth - body.clientWidth : 0;
  });
  assert.ok(mobileOverflow <= 1, `手机抽屉存在横向溢出: ${mobileOverflow}px`);
  await mobileDlg.locator('button[aria-label="关闭弹层"]').click();
  await mobile.waitForFunction(() => !document.querySelector('dialog.sp-dialog[open]'), null, { timeout: 8000 });

  await mobile.evaluate(() => { location.hash = '#/space/calendar'; });
  await mobile.waitForSelector('.sp-cal-posture', { timeout: 10000 });
  const calUndated = mobile.locator('.sp-cal-undated-item');
  await calUndated.first().waitFor({ state: 'visible', timeout: 10000 });
  assert.equal(await calUndated.count(), 1, '日历页没写下次扣款笔数应与经济页完全一致');
  assert.match(await calUndated.first().innerText(), /So-net/);
  await mobile.close();

  assert.deepEqual(errors, [], `页面报错: ${errors.join('; ')}`);
  console.log('OK economy-subscriptions-behavior (1280x800 + 390x844)');
} finally {
  await browser.close();
  server.closeAllConnections?.();
  server.close();
}
