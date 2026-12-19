// 经济页双视口响应式布局回归实测（390x844 手机 + 1280x800 桌面）
// 覆盖：四轨胶囊按钮单行展示无折字、三条账本曲线头部（个人收支/合伙卡牌/自营生意）无横向溢出且读数（含点选历史节点）不裁切、
// 近期明细卡头部「+ 记一笔 / 全部流水」按钮严格落在卡片内容边界与视口内，桌面端 1280x800 维持原横向单行布局。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOT_DIR = process.env.SHOT_DIR || '';

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>箱庭经济页响应式验收</title>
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

const TYPES = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.woff2': 'font/woff2',
};

function buildSnapshot() {
  const nowIso = new Date().toISOString();
  return {
    ok: true,
    generated_at: nowIso,
    today: '2026-11-25',
    cached: false,
    personal_finance: {
      owner: '个人',
      currency: 'JPY',
      month_spent: 42178,
      month_spent_folded: true,
      month_spent_in_jpy: true,
      month_spent_by_currency: { JPY: 42178 },
      budget_total: 120000,
      budget_by_currency: { JPY: 120000 },
      budget_remaining: 77822,
      budget_remaining_by_currency: { JPY: 77822 },
      upcoming_subscriptions_total: 18500,
      subscriptions_jpy: 18500,
      upcoming_subscriptions_by_currency: { JPY: 18500 },
      undated_subscriptions: [],
      subscriptions: [],
      daily_series: [
        { date: '11/19', full_date: '2026-11-19', amount: 3200, label: '11/19 个人消费' },
        { date: '11/20', full_date: '2026-11-20', amount: 0, label: '11/20 个人消费' },
        { date: '11/21', full_date: '2026-11-21', amount: 5480, label: '11/21 个人消费' },
        { date: '11/22', full_date: '2026-11-22', amount: 1890, label: '11/22 个人消费' },
        { date: '11/23', full_date: '2026-11-23', amount: 4200, label: '11/23 个人消费' },
        { date: '11/24', full_date: '2026-11-24', amount: 980, label: '11/24 个人消费' },
        { date: '11/25', full_date: '2026-11-25', amount: 178, label: '11/25 个人消费' },
      ],
      categories: [
        { name: '餐饮', amount: 18600, currency: 'JPY', ratio: 54 },
        { name: '交通', amount: 9200, currency: 'JPY', ratio: 27 },
        { name: '日用', amount: 6400, currency: 'JPY', ratio: 19 },
      ],
      recent_items: [
        { id: 1, on_date: '2026-11-25', merchant: '7-Eleven 便利店', category: '餐饮', direction: '支出', amount: 178, currency: 'JPY', book: '个人收支' },
        { id: 2, on_date: '2026-11-24', merchant: 'Suica 充值', category: '交通', direction: '支出', amount: 980, currency: 'JPY', book: '个人收支' },
      ],
      fx: { ok: true, needed: [] },
      books: ['个人收支'],
      note: '仅计个人开销与订阅 · 代购周转金独立分轨',
    },
    company_finance: {
      owner: '公司',
      currency: 'JPY',
      month_spent: 0,
      month_spent_by_currency: {},
      budget_total: 0,
      budget_by_currency: {},
      upcoming_subscriptions_total: 0,
      subscriptions_jpy: 0,
      upcoming_subscriptions_by_currency: {},
      undated_subscriptions: [],
      subscriptions: [],
      daily_series: [],
      categories: [],
      recent_items: [],
      fx: { ok: true, needed: [] },
      books: ['合伙卡牌', '自营生意'],
      note: '',
    },
    mercari_studio: {
      currency: 'JPY',
      in_transit_total: 12800,
      received_30d: 89400,
      funnel: [],
      daily_series: [],
      shop: { orders: 12 },
    },
    books: {
      daigou: {
        count: 2,
        note: '替别人垫的钱 · 不算你的收支 · 对方还钱记一笔代购收入就会扣掉',
        outstanding_by_currency: { JPY: 6400 },
        paid_by_currency: { JPY: 12800 },
        paid_month_by_currency: { JPY: 6400 },
        back_by_currency: { JPY: 6400 },
        items: [
          { id: 21, date: '11/24', full_date: '2026-11-24', merchant: 'Animate 限定立牌', person: '小王', direction: '支出', amount: 6400, currency: 'JPY' },
          { id: 22, date: '11/22', full_date: '2026-11-22', merchant: '回款转账', person: '小王', direction: '收入', amount: 6400, currency: 'JPY' },
        ],
      },
      partner: {
        book: '合伙卡牌',
        note: '和合伙人一起做的卡牌 · 按结算日统计每日实收',
        profit_jpy: 24300,
        received_30d: 68400,
        orders_30d: 9,
        spent_30d: 19800,
        cost_missing: 0,
        gaps: [],
        series: [
          { date: '2026-11-20', revenue: 12400, label: '11/20 合伙实收' },
          { date: '2026-11-21', revenue: 0, label: '11/21 合伙实收' },
          { date: '2026-11-22', revenue: 18600, label: '11/22 合伙实收' },
          { date: '2026-11-23', revenue: 9200, label: '11/23 合伙实收' },
          { date: '2026-11-24', revenue: 15800, label: '11/24 合伙实收' },
          { date: '2026-11-25', revenue: 12400, label: '11/25 合伙实收' },
        ],
        categories: [
          { name: '卡牌进货', amount: 16200, currency: 'JPY', ratio: 82 },
          { name: '运费耗材', amount: 3600, currency: 'JPY', ratio: 18 },
        ],
        recent_items: [
          { id: 31, on_date: '2026-11-25', merchant: 'Mercari 卡牌结算', category: '实收', direction: '收入', amount: 12400, currency: 'JPY', book: '合伙卡牌' },
          { id: 32, on_date: '2026-11-23', merchant: '秋叶原卡店补货', category: '卡牌进货', direction: '支出', amount: 8200, currency: 'JPY', book: '合伙卡牌' },
        ],
      },
      own: {
        book: '自营生意',
        note: '自己进货卖的周边和其他东西 · 独立核算每日实收',
        profit_jpy: 14900,
        received_30d: 21000,
        orders_30d: 5,
        spent_30d: 6100,
        cost_missing: 0,
        gaps: [],
        series: [
          { date: '2026-11-20', revenue: 3200, label: '11/20 自营实收' },
          { date: '2026-11-21', revenue: 4500, label: '11/21 自营实收' },
          { date: '2026-11-22', revenue: 0, label: '11/22 自营实收' },
          { date: '2026-11-23', revenue: 6800, label: '11/23 自营实收' },
          { date: '2026-11-24', revenue: 2100, label: '11/24 自营实收' },
          { date: '2026-11-25', revenue: 4400, label: '11/25 自营实收' },
        ],
        categories: [
          { name: '周边进货', amount: 4900, currency: 'JPY', ratio: 80 },
          { name: '包装邮寄', amount: 1200, currency: 'JPY', ratio: 20 },
        ],
        recent_items: [
          { id: 41, on_date: '2026-11-25', merchant: 'Mercari 周边结算', category: '实收', direction: '收入', amount: 4400, currency: 'JPY', book: '自营生意' },
        ],
      },
    },
    rhythm_telemetry: { hourly_spectrum: [], rings: {} },
    projects_momentum: { goals: [], repos: [], series: [] },
    fleet_telemetry: { nodes: [], hands: [], quota_sync: { ok: true }, shield_today: { muted: 0, archived: 0 } },
  };
}

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/econ-responsive-harness.html') {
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
  if (!file || !fs.existsSync(file) || !fs.statSync(file).isFile()) { res.writeHead(404); res.end(); return; }
  res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
  res.end(fs.readFileSync(file));
});

async function waitSpaceReady(page) {
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
  await page.waitForFunction(() => Boolean(document.querySelector('link[data-hk-space-css]')?.sheet), null, { timeout: 10000 });
  await page.waitForFunction(() => Boolean(document.querySelector('link[data-hk-space-clear-css]')?.sheet), null, { timeout: 10000 });
  await page.locator('.sp-econ-tracks .sp-econ-track').first().waitFor({ state: 'visible', timeout: 10000 });
}

async function measureEconomy(page) {
  return page.evaluate(() => {
    const rectOf = (el) => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height };
    };
    const contentBoxOf = (el) => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      const pl = parseFloat(cs.paddingLeft) || 0;
      const pr = parseFloat(cs.paddingRight) || 0;
      const bl = parseFloat(cs.borderLeftWidth) || 0;
      const br = parseFloat(cs.borderRightWidth) || 0;
      return { left: r.left + bl + pl, right: r.right - br - pr, outerLeft: r.left, outerRight: r.right };
    };
    const textLineCount = (el) => {
      const range = document.createRange();
      range.selectNodeContents(el);
      const rects = [...range.getClientRects()].filter((r) => r.width > 0.5 && r.height > 0.5);
      const tops = [];
      for (const r of rects) {
        if (!tops.some((t) => Math.abs(t - r.top) < 4)) tops.push(r.top);
      }
      return tops.length;
    };

    const econHead = document.querySelector('.sp-econ-head');
    const tracks = document.querySelector('.sp-econ-tracks');
    const asof = document.querySelector('.sp-econ-head .sp-obs-asof');
    const trackBtns = [...document.querySelectorAll('.sp-econ-tracks .sp-econ-track')].map((b) => ({
      text: b.textContent.trim(),
      active: b.classList.contains('is-active'),
      rect: rectOf(b),
      scrollWidth: b.scrollWidth,
      clientWidth: b.clientWidth,
      lines: textLineCount(b),
    }));

    const chartCard = document.querySelector('.sp-obs-chart-card');
    const chartHead = chartCard?.querySelector('.sp-chart-head');
    const chartTitle = chartHead?.querySelector('.sp-card-h2');
    const chartSub = chartHead?.querySelector('.sp-chart-sub');
    const chartReadout = chartHead?.querySelector('.sp-chart-readout');

    const recentCard = document.querySelector('.sp-obs-recent-card');
    const recentHead = recentCard?.querySelector('.sp-card-head-compact');
    const recentTitle = recentHead?.querySelector('.sp-card-h2');
    const recentActions = recentHead?.querySelector('.sp-obs-recent-actions');
    const recentButtons = [...(recentActions?.querySelectorAll('button') || [])].map((b) => ({
      text: b.textContent.trim(),
      rect: rectOf(b),
      scrollWidth: b.scrollWidth,
      clientWidth: b.clientWidth,
    }));

    return {
      vw: window.innerWidth,
      docScrollWidth: document.documentElement.scrollWidth,
      econHead: econHead ? { rect: rectOf(econHead), scrollWidth: econHead.scrollWidth, clientWidth: econHead.clientWidth } : null,
      tracks: tracks ? { rect: rectOf(tracks), scrollWidth: tracks.scrollWidth, clientWidth: tracks.clientWidth } : null,
      asof: asof ? { text: asof.textContent.trim(), rect: rectOf(asof) } : null,
      trackBtns,
      chart: chartCard ? {
        cardBox: contentBoxOf(chartCard),
        head: { rect: rectOf(chartHead), scrollWidth: chartHead.scrollWidth, clientWidth: chartHead.clientWidth },
        titleRect: rectOf(chartTitle),
        subRect: rectOf(chartSub),
        readout: {
          text: chartReadout?.innerText.trim() || '',
          rect: rectOf(chartReadout),
          scrollWidth: chartReadout?.scrollWidth || 0,
          clientWidth: chartReadout?.clientWidth || 0,
        },
      } : null,
      recent: recentCard ? {
        cardBox: contentBoxOf(recentCard),
        head: { rect: rectOf(recentHead), scrollWidth: recentHead.scrollWidth, clientWidth: recentHead.clientWidth },
        titleRect: rectOf(recentTitle),
        actionsRect: rectOf(recentActions),
        buttons: recentButtons,
      } : null,
    };
  });
}

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
const browser = await launchChromium();
const errors = [];

const TRACKS = [
  { label: '个人收支', hasChart: true, hasRecent: true, historyIdx: 0, expectHistoryText: '¥3,200', expectHistoryDate: '11/19' },
  { label: '代购', hasChart: false, hasRecent: false },
  { label: '合伙卡牌', hasChart: true, hasRecent: true, historyIdx: 2, expectHistoryText: '¥18,600', expectHistoryDate: '11/22' },
  { label: '自营生意', hasChart: true, hasRecent: true, historyIdx: 3, expectHistoryText: '¥6,800', expectHistoryDate: '11/23' },
];

try {
  if (SHOT_DIR) fs.mkdirSync(SHOT_DIR, { recursive: true });

  // 1. 手机端 390x844：逐轨校验分轨胶囊、曲线读数（含点选历史节点）、近期明细卡按钮零溢出零裁切
  const mobile = await browser.newPage({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce' });
  mobile.on('pageerror', (e) => errors.push(`mobile: ${e}`));
  await mobile.goto(`http://127.0.0.1:${port}/econ-responsive-harness.html#/space/economy`, { waitUntil: 'domcontentloaded' });
  await waitSpaceReady(mobile);

  for (const t of TRACKS) {
    const btn = mobile.locator('.sp-econ-tracks .sp-econ-track', { hasText: t.label });
    await btn.click();
    await mobile.waitForFunction((lbl) => {
      const a = document.querySelector('.sp-econ-tracks .sp-econ-track.is-active');
      return a && a.textContent.trim() === lbl;
    }, t.label, { timeout: 10000 });
    await mobile.waitForTimeout(60);

    const m = await measureEconomy(mobile);
    assert.ok(m.docScrollWidth <= m.vw + 1, `390px [${t.label}] 页面存在横向溢出: scrollWidth=${m.docScrollWidth}, vw=${m.vw}`);
    assert.equal(m.trackBtns.length, 4, '应渲染 4 个经济分轨按钮');
    assert.ok(m.tracks.scrollWidth <= m.tracks.clientWidth + 1, `390px [${t.label}] .sp-econ-tracks 横向溢出: ${m.tracks.scrollWidth} > ${m.tracks.clientWidth}`);
    assert.ok(m.tracks.rect.right <= m.vw + 0.5, `390px [${t.label}] .sp-econ-tracks 超出视口: right=${m.tracks.rect.right}`);

    for (const tb of m.trackBtns) {
      assert.equal(tb.lines, 1, `390px [${t.label}] 分轨按钮「${tb.text}」发生折行: lines=${tb.lines}`);
      assert.ok(tb.rect.height <= 42, `390px [${t.label}] 分轨按钮「${tb.text}」高度超限: ${tb.rect.height}px`);
      assert.ok(tb.scrollWidth <= tb.clientWidth + 1, `390px [${t.label}] 分轨按钮「${tb.text}」内部溢出: ${tb.scrollWidth} > ${tb.clientWidth}`);
      assert.ok(tb.rect.right <= m.vw + 0.5, `390px [${t.label}] 分轨按钮「${tb.text}」超出视口右缘: ${tb.rect.right}`);
    }

    if (m.asof) {
      assert.ok(m.asof.rect.left >= 0 && m.asof.rect.right <= m.vw + 0.5, `390px [${t.label}] 「${m.asof.text}」超出视口: ${JSON.stringify(m.asof.rect)}`);
    }

    if (t.hasChart) {
      assert.ok(m.chart, `390px [${t.label}] 应渲染曲线卡片`);
      assert.ok(m.chart.head.scrollWidth <= m.chart.head.clientWidth + 1,
        `390px [${t.label}] .sp-chart-head 横向溢出: ${m.chart.head.scrollWidth} > ${m.chart.head.clientWidth}`);
      assert.ok(m.chart.readout.rect.left >= m.chart.cardBox.left - 1,
        `390px [${t.label}] .sp-chart-readout 超出卡片左缘: ${m.chart.readout.rect.left} < ${m.chart.cardBox.left}`);
      assert.ok(m.chart.readout.rect.right <= m.chart.cardBox.right + 1,
        `390px [${t.label}] .sp-chart-readout 超出卡片右缘: ${m.chart.readout.rect.right} > ${m.chart.cardBox.right}`);
      assert.ok(m.chart.readout.rect.right <= m.vw + 0.5,
        `390px [${t.label}] .sp-chart-readout 超出 390px 视口: ${m.chart.readout.rect.right}`);
      assert.ok(m.chart.readout.scrollWidth <= m.chart.readout.clientWidth + 1,
        `390px [${t.label}] .sp-chart-readout 内部裁切: ${m.chart.readout.scrollWidth} > ${m.chart.readout.clientWidth}`);

      // 聚焦历史节点验证读数更新后仍完整可见、不裁切
      const dot = mobile.locator('.sp-obs-chart-card .sp-curve-dot').nth(t.historyIdx);
      await dot.focus();
      await mobile.waitForFunction(({ amt, dt }) => {
        const txt = document.querySelector('.sp-obs-chart-card .sp-chart-readout')?.innerText || '';
        return txt.includes(amt) && txt.includes(dt);
      }, { amt: t.expectHistoryText, dt: t.expectHistoryDate }, { timeout: 5000 });
      const mAfter = await measureEconomy(mobile);
      assert.ok(mAfter.chart.readout.rect.right <= mAfter.chart.cardBox.right + 1 && mAfter.chart.readout.rect.right <= mAfter.vw + 0.5,
        `390px [${t.label}] 切换历史节点后读数越界: ${JSON.stringify(mAfter.chart.readout)}`);
    }

    if (t.hasRecent) {
      assert.ok(m.recent, `390px [${t.label}] 应渲染近期明细卡`);
      assert.ok(m.recent.head.scrollWidth <= m.recent.head.clientWidth + 1,
        `390px [${t.label}] 明细卡 .sp-card-head-compact 横向溢出: ${m.recent.head.scrollWidth} > ${m.recent.head.clientWidth}`);
      assert.equal(m.recent.buttons.length, 2, `390px [${t.label}] 明细卡应有「+ 记一笔」「全部流水」两颗按钮`);
      for (const rb of m.recent.buttons) {
        assert.ok(rb.rect.left >= m.recent.cardBox.left - 1,
          `390px [${t.label}] 明细按钮「${rb.text}」超出卡片左缘: ${rb.rect.left} < ${m.recent.cardBox.left}`);
        assert.ok(rb.rect.right <= m.recent.cardBox.right + 1,
          `390px [${t.label}] 明细按钮「${rb.text}」超出卡片右缘: ${rb.rect.right} > ${m.recent.cardBox.right}`);
        assert.ok(rb.rect.right <= m.vw + 0.5,
          `390px [${t.label}] 明细按钮「${rb.text}」超出 390px 视口: ${rb.rect.right}`);
      }
    }

    if (SHOT_DIR) {
      await mobile.screenshot({ path: path.join(SHOT_DIR, `mobile-${t.label}.png`), fullPage: false });
      if (t.hasRecent) {
        await mobile.locator('.sp-obs-recent-card').scrollIntoViewIfNeeded();
        await mobile.waitForTimeout(40);
        await mobile.screenshot({ path: path.join(SHOT_DIR, `mobile-${t.label}-recent.png`), fullPage: false });
        await mobile.evaluate(() => document.querySelector('.sp-obs-posture')?.scrollTo(0, 0));
      }
    }
  }
  await mobile.close();

  // 2. 桌面端 1280x800：验证原横向单行布局无退化
  const desktop = await browser.newPage({ viewport: { width: 1280, height: 800 }, reducedMotion: 'reduce' });
  desktop.on('pageerror', (e) => errors.push(`desktop: ${e}`));
  await desktop.goto(`http://127.0.0.1:${port}/econ-responsive-harness.html#/space/economy`, { waitUntil: 'domcontentloaded' });
  await waitSpaceReady(desktop);

  for (const t of TRACKS) {
    const btn = desktop.locator('.sp-econ-tracks .sp-econ-track', { hasText: t.label });
    await btn.click();
    await desktop.waitForFunction((lbl) => {
      const a = document.querySelector('.sp-econ-tracks .sp-econ-track.is-active');
      return a && a.textContent.trim() === lbl;
    }, t.label, { timeout: 10000 });
    await desktop.waitForTimeout(60);

    const d = await measureEconomy(desktop);
    assert.ok(d.docScrollWidth <= d.vw + 1, `1280px [${t.label}] 页面存在横向溢出`);
    assert.ok(d.tracks.scrollWidth <= d.tracks.clientWidth + 1, `1280px [${t.label}] .sp-econ-tracks 溢出`);
    for (const tb of d.trackBtns) {
      assert.equal(tb.lines, 1, `1280px [${t.label}] 分轨按钮「${tb.text}」发生折行`);
      assert.ok(tb.rect.height <= 42, `1280px [${t.label}] 分轨按钮「${tb.text}」高度超限: ${tb.rect.height}px`);
      assert.ok(tb.scrollWidth <= tb.clientWidth + 1, `1280px [${t.label}] 分轨按钮「${tb.text}」内部溢出`);
    }
    if (d.asof) {
      assert.ok(d.asof.rect.left > d.tracks.rect.right,
        `1280px [${t.label}] 桌面端「刚刚更新」应保持在分轨栏右侧同行`);
      assert.ok(Math.abs((d.asof.rect.top + d.asof.rect.bottom) / 2 - (d.tracks.rect.top + d.tracks.rect.bottom) / 2) < 12,
        `1280px [${t.label}] 桌面端顶栏应垂直居中同行`);
    }
    if (t.hasChart) {
      assert.ok(d.chart.head.scrollWidth <= d.chart.head.clientWidth + 1, `1280px [${t.label}] .sp-chart-head 溢出`);
      assert.ok(d.chart.readout.rect.left > d.chart.titleRect.right,
        `1280px [${t.label}] 桌面端曲线读数应保持在标题右侧同行`);
      assert.ok(Math.abs(d.chart.readout.rect.top - d.chart.titleRect.top) < 16,
        `1280px [${t.label}] 桌面端曲线读数应与标题顶部齐平`);
      assert.ok(d.chart.readout.rect.right <= d.chart.cardBox.right + 1, `1280px [${t.label}] 曲线读数超出卡片右缘`);
    }
    if (t.hasRecent) {
      assert.ok(d.recent.head.scrollWidth <= d.recent.head.clientWidth + 1, `1280px [${t.label}] 明细卡头溢出`);
      assert.ok(d.recent.actionsRect.left > d.recent.titleRect.right,
        `1280px [${t.label}] 桌面端明细操作按钮应保持在标题右侧同行`);
      for (const rb of d.recent.buttons) {
        assert.ok(rb.rect.right <= d.recent.cardBox.right + 1, `1280px [${t.label}] 按钮「${rb.text}」超出卡片右缘`);
      }
    }

    if (SHOT_DIR && t.label === '个人收支') {
      await desktop.screenshot({ path: path.join(SHOT_DIR, 'desktop-个人收支.png'), fullPage: false });
    }
  }
  await desktop.locator('.sp-econ-tracks .sp-econ-track',{hasText:'个人收支'}).click();
  await desktop.locator('.sp-obs-side-card .sp-bar-name').first().waitFor({timeout:1500});

  assert.deepEqual(errors, [], `页面报错: ${errors.join('; ')}`);
  const probe = async (forcedBackground, selector) => {
    const stress=forcedBackground&&await desktop.addStyleTag({content:
      '.sp-backdrop {background: #fff!important} .sp-bg-img{visibility:hidden!important}'
    });
    const data=await desktop.locator(selector).evaluateAll(nodes=>nodes.slice(0,18).map(el=>{
      const range=document.createRange();range.selectNodeContents(el);const b=range.getBoundingClientRect(); const cs=getComputedStyle(el), c=document.createElement('canvas').getContext('2d',{willReadFrequently:true});
      c.canvas.width=1;c.canvas.height=1;c.fillStyle=cs.color;c.fillRect(0,0,1,1);
      return {label:el.textContent,fg:Array.from(c.getImageData(0,0,1,1).data),opacity:Number(cs.opacity),xy:[Math.floor(b.x+b.width/2),Math.floor(b.y+b.height/2)]};
    }));
    const image=(await desktop.screenshot({style:selector+'{visibility:hidden!important}'})).toString('base64');
    const samples=await desktop.evaluate(async ({image,data})=>{
      const img=new Image();img.src='data:image/png;base64,'+image;await img.decode();
      const c=document.createElement('canvas').getContext('2d');c.canvas.width=img.width;c.canvas.height=img.height;c.drawImage(img,0,0);
      const l=color=>color.slice(0,3).map(n=>n/255).map(n=>n<=.04045?n/12.92:((n+.055)/1.055)**2.4).reduce((s,n,i)=>s+n*[.2126,.7152,.0722][i],0);
      return data.map(({fg,opacity,xy,label})=>{
        const bg=Array.from(c.getImageData(...xy,1,1).data), alpha=opacity*fg[3]/255;
        const f=l(fg.slice(0,3).map((n,i)=>n*alpha+bg[i]*(1-alpha))), b=l(bg);
        return {label,ratio:Number(((Math.max(f,b)+.05)/(Math.min(f,b)+.05)).toFixed(2)),bg:bg.slice(0,3),fg};
      });
    },{image,data});
    if(stress)await stress.evaluate(el=>el.remove());
    assert.ok(samples.length > 0, selector);
    return Math.min(...samples.map(({ratio})=>ratio));
  };


  for (const lightMode of [false,true]) {
    await desktop.locator('.hk-space-root').evaluate((el,on)=>el.toggleAttribute('data-light-stage',on),lightMode);
    for (const selector of ['.sp-curve-xticks span','.sp-obs-side-card .sp-card-caption']) {
      const ratio=await probe(true,selector);
      assert.ok(ratio>=4.5,`${selector}: ${lightMode?'light':'dark'} theme, white backdrop contrast ${ratio}`);
    }
  }
  await desktop.close();

  assert.deepEqual(errors, [], `页面报错: ${errors.join('; ')}`);
  console.log('OK space-economy-responsive-behavior (390x844 + 1280x800 all 4 tracks)');
} finally {
  await browser.close();
  server.closeAllConnections?.();
  server.close();
}
