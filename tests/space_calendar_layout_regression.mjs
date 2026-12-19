// 箱庭日历 2026-12-11 布局与去重回归验收（全脱敏合成夹具，不含真实账务）
// 验证：
// 1. 6 周月历在常规桌面（1440×900）与矮高桌面（1280×720）一屏完整看到全部 6 行周次，
//    即使右侧当天有 35 笔支出也不撑爆左栏周行高；
// 2. 拥挤日期格按视口高度收敛摘要 + 「+N 项」，不半行裁切；
// 3. 右侧面板可滚到底并点击最末一条支出打开详情核对弹层；
// 4. 订阅金额同一行仅显示一次；来源邮箱不逐笔重复，退到区尾来源聚合；
// 5. 半屏（820×760）、窄窗口（600×800）、手机（390×844）不裁切、无横向溢出。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOTS = process.env.SPACE_CAL_REG_SHOTS || '/tmp/hk-cal-layout-regression-shots';

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>箱庭日历布局回归验证</title>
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

function buildSanitizedCalendarPayload() {
  // 2026-11 月历横跨 6 周（10/26 – 12/06，42 格）
  const year = 2026;
  const monthNum = 11;
  const start = new Date(Date.UTC(2026, 9, 26));
  const selectedIso = '2026-11-10';
  const todayIso = '2026-11-11';
  const crowdedIso = '2026-11-05';

  const crowdedEvents = [
    { id: 'ev-1', uid: 'ev-1', title: '实验室例会', date: crowdedIso, end_date: crowdedIso, start_time: '09:30', end_time: '10:30', all_day: false, source_kind: 'local', source_label: '箱庭日程', editable: true, organizer_self: true, sync_state: 'synced' },
    { id: 'ev-2', uid: 'ev-2', title: '导师论文讨论', date: crowdedIso, end_date: crowdedIso, start_time: '13:00', end_time: '14:00', all_day: false, source_kind: 'gcal', source_label: 'Google 日历', editable: false, organizer_self: false, sync_state: 'synced' },
    { id: 'ev-3', uid: 'ev-3', title: '牙科定期复查', date: crowdedIso, end_date: crowdedIso, start_time: '16:00', end_time: '16:45', all_day: false, source_kind: 'local', source_label: '箱庭日程', editable: true, organizer_self: true, sync_state: 'synced' },
    { id: 'ev-4', uid: 'ev-4', title: '社团排练', date: crowdedIso, end_date: crowdedIso, start_time: '19:00', end_time: '21:00', all_day: false, source_kind: 'local', source_label: '箱庭日程', editable: true, organizer_self: true, sync_state: 'synced' },
  ];

  const crowdedMarkers = [
    { id: 'sub:demo-1', kind: 'subscription', badge: '订阅续费', title: '云存储 续费', subtitle: '月度方案', amount_text: '¥1,200' },
  ];

  const selectedMarkers = [
    // 既有新版干净 subtitle，也混入一条带旧尾缀金额的夹具，验证前端与后端双保险只显示一次金额
    { id: 'charge:901', kind: 'subscription_paid', badge: '已扣订阅', title: '示例AI 已扣费', subtitle: '月度订阅', amount_text: '¥2,500', tx_id: 9001 },
    { id: 'charge:902', kind: 'subscription_paid', badge: '已扣订阅', title: '示例宽带 已扣费', subtitle: '光纤套餐 ¥4,800', amount_text: '¥4,800', tx_id: 9002 },
    { id: 'sub:903', kind: 'subscription', badge: '订阅续费', title: '示例话费 续费', subtitle: '基础套餐', amount_text: '¥980', manual_id: 12 },
  ];

  const txItems = Array.from({ length: 35 }, (_, idx) => {
    const n = idx + 1;
    const amt = 320 + n * 47;
    const acct = n % 7 === 0 ? 'alt.demo@example.com' : 'demo.ledger@example.com';
    return {
      id: 9100 + n,
      direction: '支出',
      amount: amt,
      currency: 'JPY',
      amount_text: `-¥${amt.toLocaleString('ja-JP')}`,
      category: n % 3 === 0 ? '餐饮' : (n % 3 === 1 ? '日用' : '交通'),
      merchant: n === 35 ? '末条测试便利店（可滚到底点击）' : `合成测试商户 #${String(n).padStart(2, '0')}`,
      owner: '个人',
      note: `合成消费摘要 #${n} · 示例支付 · 来自邮箱 ${acct}`,
    };
  });
  const totalExp = txItems.reduce((s, t) => s + t.amount, 0);

  const cells = [];
  for (let i = 0; i < 42; i++) {
    const d = new Date(start.getTime() + i * 86400000);
    const iso = d.toISOString().slice(0, 10);
    const inMonth = (d.getUTCFullYear() === year && (d.getUTCMonth() + 1) === monthNum);
    const wd = (d.getUTCDay() + 6) % 7;
    cells.push({
      date: iso,
      day: d.getUTCDate(),
      in_month: inMonth,
      is_today: iso === todayIso,
      is_past: iso < todayIso,
      is_weekend: wd >= 5,
      weekday: wd,
      events: iso === crowdedIso ? crowdedEvents : [],
      markers: iso === crowdedIso ? crowdedMarkers : (iso === selectedIso ? selectedMarkers : []),
      expense_jpy: iso === selectedIso ? totalExp : (iso === crowdedIso ? 3420 : 0),
      expense_text: iso === selectedIso ? `-¥${totalExp.toLocaleString('ja-JP')}` : (iso === crowdedIso ? '-¥3,420' : ''),
      expense_by_currency: {},
      tx_count: iso === selectedIso ? txItems.length : 0,
      has_traces: iso === selectedIso,
      trace_counts: iso === selectedIso ? { recordings: 2 } : {},
    });
  }

  return {
    ok: true,
    today: todayIso,
    month: '2026-11',
    year,
    month_num: monthNum,
    selected_date: selectedIso,
    cells,
    selected_detail: {
      date: selectedIso,
      weekday_label: '周二',
      rel_label: '昨天',
      is_today: false,
      is_past: true,
      events: [],
      markers: selectedMarkers,
      finance: {
        expense_jpy: totalExp,
        income_jpy: 0,
        expense_by_currency: { JPY: totalExp },
        income_by_currency: {},
        expense_text: `¥${totalExp.toLocaleString('ja-JP')}`,
        income_text: '',
        fx: { needed: false, ok: true },
        items: txItems,
      },
      traces: { life_events: [], journal: [], recordings_count: 2, recordings_flagged: 0 },
    },
    agenda_7d: [
      { date: todayIso, weekday_label: '周三', rel_label: '今天', is_today: true, events: [], markers: selectedMarkers },
    ],
    undated_subscriptions: [
      { service: '示例云盘', plan: '月付', amount: 130, currency: 'JPY', period: 'month', amount_text: '¥130' },
    ],
    degraded: [],
    fx: { needed: false, ok: true },
    sync: { google: { connected: false, writable: false, last_sync: null, stale: false, pending_count: 0, accounts: [] }, caldav: { token_ready: false } },
  };
}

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

const calPayload = buildSanitizedCalendarPayload();

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/cal-reg.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (url.pathname === '/api/auth/state') {
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify({ authenticated: true, is_viewer: false, actor: 'owner:test' }));
    return;
  }
  if (url.pathname === '/api/space/calendar') {
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify(calPayload));
    return;
  }
  if (url.pathname === '/api/space/wallpaper') {
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify({ present: false }));
    return;
  }
  if (url.pathname.startsWith('/api/c/transactions/')) {
    const id = Number(url.pathname.split('/').pop());
    const tx = calPayload.selected_detail.finance.items.find((x) => x.id === id) || calPayload.selected_detail.finance.items[0];
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify({
      item: {
        id: tx.id,
        on_date: '2026-11-10',
        direction: tx.direction,
        amount: tx.amount,
        currency: tx.currency,
        category: tx.category,
        merchant: tx.merchant,
        owner: tx.owner,
        book: '个人收支',
        note: tx.note,
        source: 'mail',
        updated_at: '2026-11-10T10:00:00+00:00',
      },
    }));
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify({ ok: true, items: [] }));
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
fs.mkdirSync(SHOTS, { recursive: true });
const browser = await launchChromium();
const errors = [];

try {
  // 1) 标准桌面 1440×900
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 500)));

  await page.goto(`http://127.0.0.1:${port}/cal-reg.html#/space/calendar`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
  await page.waitForSelector('.sp-cal-grid .sp-cal-cell[data-cal-date="2026-11-10"]', { timeout: 10000 });
  await page.waitForSelector('.sp-cal-tx-row[data-cal-tx-id="9135"]', { timeout: 10000 });

  const m1440 = await page.evaluate(() => {
    const cells = [...document.querySelectorAll('.sp-cal-grid .sp-cal-cell')];
    const rowRects = [0, 7, 14, 21, 28, 35].map((i) => {
      const r = cells[i].getBoundingClientRect();
      return { top: r.top, bottom: r.bottom, height: r.height };
    });
    const detail = document.querySelector('.sp-cal-detail');
    const crowdedCell = document.querySelector('.sp-cal-cell[data-cal-date="2026-11-05"]');
    const crowdedMore = crowdedCell?.querySelector('.sp-cal-more');
    const markerRows = [...document.querySelectorAll('.sp-cal-detail .sp-cal-marker-row')].map((el) => el.textContent || '');
    const txRows = [...document.querySelectorAll('.sp-cal-detail .sp-cal-tx-row')].map((el) => el.textContent || '');
    const srcNote = document.querySelector('[data-cal-mail-sources]')?.textContent || '';
    return {
      cellCount: cells.length,
      rowRects,
      vh: window.innerHeight,
      vw: window.innerWidth,
      docOverflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      detailScrollHeight: detail.scrollHeight,
      detailClientHeight: detail.clientHeight,
      detailOverflowX: detail.scrollWidth - detail.clientWidth,
      detailOffenders: [...detail.querySelectorAll('*')]
        .filter((el) => el.getBoundingClientRect().right > detail.getBoundingClientRect().right + 1 || el.scrollWidth > detail.clientWidth + 1)
        .map((el) => ({ tag: el.tagName, cls: String(el.className || ''), r: Math.round(el.getBoundingClientRect().right), dr: Math.round(detail.getBoundingClientRect().right), sw: el.scrollWidth, cw: el.clientWidth }))
        .slice(0, 6),
      crowdedMoreText: crowdedMore?.textContent || '',
      crowdedMoreBottom: crowdedMore?.getBoundingClientRect().bottom || 0,
      crowdedCellBottom: crowdedCell?.getBoundingClientRect().bottom || 0,
      markerRows,
      txRows,
      srcNote,
    };
  });

  assert.equal(m1440.cellCount, 42, '6 周 × 7 列 = 42 格');
  assert.ok(m1440.rowRects[0].height < 160, `第一周不应被右栏 35 笔支出撑爆（实际 ${m1440.rowRects[0].height}px）`);
  assert.ok(m1440.rowRects[5].bottom <= m1440.vh + 1, `第 6 周应完整落在 1440×900 一屏内（bottom=${m1440.rowRects[5].bottom}, vh=${m1440.vh}）`);
  const rowHeights = m1440.rowRects.map((r) => r.height);
  assert.ok(Math.max(...rowHeights) / Math.min(...rowHeights) < 1.15, `6 周行高应均匀（${JSON.stringify(rowHeights)}）`);
  assert.ok(m1440.detailScrollHeight > m1440.detailClientHeight + 100, '右栏 35 笔交易应独立滚动');
  assert.ok(m1440.docOverflowX <= 1 && m1440.detailOverflowX <= 1, `1440×900 不应横溢（doc=${m1440.docOverflowX}, detail=${m1440.detailOverflowX}, offenders=${JSON.stringify(m1440.detailOffenders)}）`);
  assert.match(m1440.crowdedMoreText, /^\+\d+ 项$/, '拥挤日期应显示 +N 项');
  assert.ok(m1440.crowdedMoreBottom <= m1440.crowdedCellBottom + 1, '拥挤日期 +N 项不得超出格子底边');

  // 订阅金额同一行仅显示一次
  for (const [needle, rowText] of [['¥2,500', m1440.markerRows[0]], ['¥4,800', m1440.markerRows[1]], ['¥980', m1440.markerRows[2]]]) {
    const hits = rowText.split(needle).length - 1;
    assert.equal(hits, 1, `订阅行金额 ${needle} 只能显示一次，实际 ${hits} 次：${rowText}`);
  }
  // 来源邮箱不逐笔重复，退到区尾来源聚合
  assert.equal(m1440.txRows.some((t) => t.includes('demo.ledger@example.com') || t.includes('来自邮箱')), false, '交易行内不应重复显示来源邮箱');
  assert.ok(m1440.srcNote.includes('demo.ledger@example.com') && m1440.srcNote.includes('alt.demo@example.com'), `区尾应聚合去重后的来源邮箱：${m1440.srcNote}`);

  await page.screenshot({ path: path.join(SHOTS, '1440x900-cal-crowded.png') });

  // 右栏滚到底并点最末一条支出打开详情弹层
  await page.evaluate(() => {
    const d = document.querySelector('.sp-cal-detail');
    d.scrollTop = d.scrollHeight;
  });
  const lastBtn = page.locator('.sp-cal-tx-row[data-cal-tx-id="9135"]');
  await lastBtn.scrollIntoViewIfNeeded();
  const lastRect = await lastBtn.boundingBox();
  assert.ok(lastRect && lastRect.y + lastRect.height <= 901, `滚到底后第 35 条应完整可见（${JSON.stringify(lastRect)}）`);
  await lastBtn.click();
  await page.waitForSelector('dialog.sp-dialog[open]', { timeout: 5000 });
  const dialogText = await page.locator('dialog.sp-dialog[open]').textContent();
  assert.ok(dialogText && dialogText.includes('末条测试便利店'), '点击最末条支出应正常打开详情核对弹层');
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-dialog[open]'), null, { timeout: 5000 });

  // 2) 矮高桌面 1280×720（一屏仍看到全部 6 周）
  await page.setViewportSize({ width: 1280, height: 720 });
  await page.waitForTimeout(120);
  const m1280 = await page.evaluate(() => {
    const cells = [...document.querySelectorAll('.sp-cal-grid .sp-cal-cell')];
    const rowRects = [0, 7, 14, 21, 28, 35].map((i) => {
      const r = cells[i].getBoundingClientRect();
      return { top: r.top, bottom: r.bottom, height: r.height };
    });
    const crowdedCell = document.querySelector('.sp-cal-cell[data-cal-date="2026-11-05"]');
    const crowdedMore = crowdedCell?.querySelector('.sp-cal-more');
    const detail = document.querySelector('.sp-cal-detail');
    return {
      rowRects,
      vh: window.innerHeight,
      docOverflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      detailScrollHeight: detail.scrollHeight,
      detailClientHeight: detail.clientHeight,
      crowdedMoreBottom: crowdedMore?.getBoundingClientRect().bottom || 0,
      crowdedCellBottom: crowdedCell?.getBoundingClientRect().bottom || 0,
    };
  });
  assert.ok(m1280.rowRects[5].bottom <= m1280.vh + 1, `1280×720 矮高桌面第 6 周也应完整在一屏内（bottom=${m1280.rowRects[5].bottom}, vh=${m1280.vh}）`);
  assert.ok(m1280.crowdedMoreBottom <= m1280.crowdedCellBottom + 1, '1280×720 拥挤格 +N 项不得裁切');
  assert.ok(m1280.detailScrollHeight > m1280.detailClientHeight + 100, '1280×720 右栏应独立滚动');
  assert.ok(m1280.docOverflowX <= 1, '1280×720 不得横向溢出');
  await page.screenshot({ path: path.join(SHOTS, '1280x720-cal-short-desktop.png') });

  // 3) 半屏窄桌面 820×760
  await page.setViewportSize({ width: 820, height: 760 });
  await page.waitForTimeout(120);
  const m820 = await page.evaluate(() => {
    const cells = [...document.querySelectorAll('.sp-cal-grid .sp-cal-cell')];
    const detail = document.querySelector('.sp-cal-detail');
    return {
      lastBottom: cells[41].getBoundingClientRect().bottom,
      vh: window.innerHeight,
      docOverflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      detailOverflowX: detail.scrollWidth - detail.clientWidth,
    };
  });
  assert.ok(m820.lastBottom <= m820.vh + 1, `820×760 半屏 6 周应完整在一屏内（bottom=${m820.lastBottom}）`);
  assert.ok(m820.docOverflowX <= 1 && m820.detailOverflowX <= 1, `820×760 不应横溢（doc=${m820.docOverflowX}, detail=${m820.detailOverflowX}）`);
  await page.screenshot({ path: path.join(SHOTS, '820x760-cal-half.png') });

  // 4) 窄窗口 600×800（上下堆叠自然滚动，不裁切不横溢）
  await page.setViewportSize({ width: 600, height: 800 });
  await page.waitForTimeout(120);
  const m600 = await page.evaluate(() => ({
    docOverflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    stageOverflowX: (document.querySelector('.sp-stage-main')?.scrollWidth || 0) - (document.querySelector('.sp-stage-main')?.clientWidth || 0),
  }));
  assert.ok(m600.docOverflowX <= 1 && m600.stageOverflowX <= 1, `600×800 不应横溢（${JSON.stringify(m600)}）`);
  await page.screenshot({ path: path.join(SHOTS, '600x800-cal-narrow.png') });

  // 5) 手机 390×844
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(120);
  const m390 = await page.evaluate(() => ({
    docOverflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    stageOverflowX: (document.querySelector('.sp-stage-main')?.scrollWidth || 0) - (document.querySelector('.sp-stage-main')?.clientWidth || 0),
  }));
  assert.ok(m390.docOverflowX <= 1 && m390.stageOverflowX <= 1, `390×844 不应横溢（${JSON.stringify(m390)}）`);
  await page.screenshot({ path: path.join(SHOTS, '390x844-cal-mobile.png') });

  assert.deepEqual(errors, [], `不应有页面脚本报错：${errors.join('; ')}`);
  console.log(`ok calendar layout & dedup regression passed across 5 viewports, shots in ${SHOTS}`);
} finally {
  await browser.close();
  server.close();
}
