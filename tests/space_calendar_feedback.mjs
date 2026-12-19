// 日历「没显示完整」的诚实提示与 Google 同步边界（W7）。
// 用真无头 Chrome 加载真实的 calendar-view.js：日程卡上的原因、页顶提示栏（不顶掉「没写下次扣款」）、
// 同步面板里的边界说明；桌面 1440×900 与手机 390×844 各截一张。深浅两套外观都看。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOTS = process.env.SPACE_CAL_SHOTS || '/tmp/hakoniwa-cal-feedback-shots';

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>箱庭日历 · 没显示完整的日程</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<link rel="stylesheet" href="/static/space/space-clear.css">
<link rel="stylesheet" href="/static/space/space-calendar.css">
<style>html,body{margin:0;min-height:100%;background:#1c1916}html[data-space-appearance="light"],html[data-space-appearance="light"] body{background:#f6f4f0}</style>
<div id="toast-host" popover="manual"></div>
<div class="hk-space-root" id="host" style="min-height:100vh;padding:24px;box-sizing:border-box"></div>
<script>/*__SNAPSHOT__*/</script>
<script type="module">
  const view = await import('/static/space/calendar-view.js');
  const cal = view.createCalendarView({ snapshot: window.__SNAPSHOT__ });
  document.getElementById('host').append(cal.root);
  document.documentElement.dataset.ready = '1';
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

// 夹具：两条没能完整展开的日程 + 一条正常的，另带一条「没写下次扣款」的订阅。
const today = '2026-12-10';
const DAY = (d) => `2026-12-${String(d).padStart(2, '0')}`;
const ev = (id, d, title, extra = {}) => ({
  id, uid: id, title, location: '', description: '', date: DAY(d), end_date: DAY(d),
  start_time: '10:00', end_time: '11:00', all_day: false, source_kind: 'caldav', source_label: 'Apple 日历',
  account: 'caldav', organizer_self: true, link: '', sync_state: 'synced', ...extra,
});
const damaged = { reason_code: 'recurrence_data_damaged', detail: '这条日程的重复数据已损坏，只显示第一场' };
const tooDense = { reason_code: 'recurrence_window_limit', detail: '这段时间里这场重复日程的场次太多，只列出了前 2000 场，缩小查看范围可以看到全部' };
const unsupported = { reason_code: 'recurrence_unsupported', detail: '这条日程的重复规则暂时读不了，先按第一场显示' };

const events = [
  ev('caldav/default/damaged', 9, '齿科定期洗牙', { degraded: damaged }),
  ev('caldav/default/dense', 9, '站立办公提醒', { degraded: tooDense }),
  ev('caldav/default/odd', 9, '实验室巡检', { degraded: unsupported, start_time: '14:00', end_time: '14:30' }),
  ev('caldav/default/fine', 9, '研究室组会', { start_time: '16:00', end_time: '17:00', sync_state: 'local_only' }),
  ev('local/hakoniwa/plain', 9, '买咖啡豆', { source_kind: 'local', source_label: '箱庭日程', account: 'local', start_time: '18:00', end_time: '19:00' }),
];

const snapshot = {
  ok: true, today, month: '2026-12', year: 2026, month_num: 12, selected_date: DAY(9),
  cells: Array.from({ length: 42 }, (_, i) => {
    const d = new Date(Date.UTC(2026, 10, 30 + i)); // 2026-11-30 起的 6×7 格
    const iso = d.toISOString().slice(0, 10);
    return {
      date: iso, day: d.getUTCDate(), in_month: d.getUTCMonth() === 11, is_today: iso === today, is_past: iso < today,
      is_weekend: d.getUTCDay() === 0 || d.getUTCDay() === 6, weekday: (d.getUTCDay() + 6) % 7,
      events: iso === DAY(9) ? events : [], markers: [], expense_jpy: 0, expense_text: '', expense_by_currency: {},
      tx_count: 0, has_traces: false, trace_counts: {},
    };
  }),
  selected_detail: { date: DAY(9), weekday_label: '周三', rel_label: '昨天', is_today: false, is_past: true, events, markers: [], finance: {}, traces: {} },
  agenda_7d: [],
  undated_subscriptions: [{ service: 'So-net', plan: '网费', amount: 8470, currency: 'JPY', period: 'month', amount_text: '¥8,470' }],
  degraded: [
    { id: 'caldav/default/damaged', title: '齿科定期洗牙', ...damaged },
    { id: 'caldav/default/dense', title: '站立办公提醒', ...tooDense },
    { id: 'caldav/default/odd', title: '实验室巡检', ...unsupported },
  ],
  fx: {},
  sync: {
    google: {
      connected: true, writable: true, last_sync: '2026-12-10T01:40:00+09:00', stale: false, pending_count: 0,
      accounts: [{ email: 'me@example.com', calendar: true, calendar_write: true, needs_reauth: false, error: '' }],
      readonly_accounts: [], missing_accounts: [], reauth_path: '/#/settings?tab=mail',
    },
    caldav: {
      enabled: true, token_ready: true, token_masked: 'hkcal_fix…LpQ', server_host: 'alife.example',
      server_url: 'https://alife.example/dav/calendar/', principal_url: '', calendar_url: '', username: 'owner',
    },
  },
};

const notFound = [];
const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/cal-feedback.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    // 快照里的字可能带 </script>，转义后再放进脚本
    const payload = JSON.stringify(snapshot).replace(/</g, '\\u003c');
    res.end(HTML.replace('/*__SNAPSHOT__*/', `window.__SNAPSHOT__ = ${payload};`));
    return;
  }
  if (url.pathname === '/favicon.ico') { res.writeHead(204); res.end(); return; }  // 浏览器自动要的网站图标，与这里测的东西无关
  // 日历视图启动时会问一句「现在是不是访客只读会话」；这里按主人本机回答（不是访客）
  if (url.pathname === '/api/auth/state') {
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify({ read_only: false, device: 'owner:macbook' }));
    return;
  }
  const file = url.pathname.startsWith('/static/') ? safeFile(STATIC, url.pathname.slice('/static/'.length)) : null;
  if (!file) { notFound.push(url.pathname); res.writeHead(404); res.end(); return; }
  fs.readFile(file, (err, data) => {
    if (err) { notFound.push(url.pathname); res.writeHead(404); res.end(); return; }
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
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 500)));
  page.on('console', (m) => { if (m.type() === 'error') errors.push(`console: ${m.text().slice(0, 300)}`); });
  const url = `http://127.0.0.1:${port}/cal-feedback.html`;
  await page.goto(url, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.ready, null, { timeout: 20000 });

  // 1. 日程卡：三条没能完整展开的各有一行原因；正常的那条没有这一行
  const cards = page.locator('.sp-cal-detail .sp-cal-ev-btn');
  assert.equal(await cards.count(), 5, '当天详情里应有 5 条日程');
  const degradedRows = await page.locator('.sp-cal-detail .sp-cal-ev-degraded').allTextContents();
  assert.deepEqual(degradedRows, [damaged.detail, tooDense.detail, unsupported.detail]);
  const damagedCard = page.locator('.sp-cal-detail .sp-cal-ev-btn', { hasText: '齿科定期洗牙' });
  assert.equal(await damagedCard.getAttribute('data-cal-degraded'), null, '标记挂在原因那一行，不挂在整张卡上');
  assert.equal(await damagedCard.locator('[data-cal-degraded]').getAttribute('data-cal-degraded'), 'recurrence_data_damaged');
  assert.equal(await page.locator('.sp-cal-detail .sp-cal-ev-btn', { hasText: '研究室组会' }).locator('.sp-cal-ev-degraded').count(), 0);
  assert.equal(await page.locator('.sp-cal-detail .sp-cal-ev-btn', { hasText: '买咖啡豆' }).locator('.sp-cal-ev-degraded').count(), 0);

  // 2. 只留在箱庭和 Apple 日历的（带重复规则 / 选了不同步）在来源行上说清楚；正常同步的不说
  const srcOf = async (t) => (await page.locator('.sp-cal-detail .sp-cal-ev-btn', { hasText: t }).locator('.sp-cal-ev-src').textContent()).replace(/\s+/g, ' ').trim();
  assert.match(await srcOf('研究室组会'), /不同步到 Google$/, '不同步到 Google 的要在来源行上说明');
  assert.doesNotMatch(await srcOf('买咖啡豆'), /Google/);

  // 3. 页顶提示栏：三条各说一次，并且不顶掉「没写下次扣款」
  const strip = page.locator('.sp-cal-undated');
  assert.equal(await strip.isVisible(), true);
  const stripText = (await strip.textContent()).replace(/\s+/g, ' ');
  assert.match(stripText, /有 3 条日程没显示完整/);
  for (const t of ['齿科定期洗牙', '站立办公提醒', '实验室巡检']) assert.ok(stripText.includes(t), t);
  // 原因写在日程卡上（下面单独验），提示栏里不重复一遍，免得一行里挤满长句
  for (const d of [damaged.detail, tooDense.detail, unsupported.detail]) assert.ok(!stripText.includes(d), `提示栏不该重复原因：${d}`);
  assert.ok(stripText.includes('没写下次扣款') && stripText.includes('So-net'), '订阅提醒不能被顶掉');
  assert.equal(await page.locator('.sp-cal-undated-line').count(), 2, '两种提醒各占一行');
  assert.equal(await page.locator('[data-cal-degraded-strip] button').count(), 0, '提示栏里的日程名是说明文字，不是按钮');
  await page.screenshot({ path: path.join(SHOTS, '1440-cal-feedback-dark.png') });

  // 4. 同步面板：Google 那一块说清楚边界，不再笼统写「双向读写」
  await page.locator('.sp-cal-action-btn', { hasText: '同步' }).click();
  await page.waitForSelector('dialog.sp-cal-dialog[open] .sp-cal-sync-panel');
  const syncText = (await page.locator('dialog.sp-cal-dialog .sp-cal-sync-panel').textContent()).replace(/\s+/g, ' ');
  assert.ok(syncText.includes('单次日程两边的改动互相同步。重复规则不写回 Google：带重复规则的日程只留在箱庭和 Apple 日历。'), syncText);
  // 「重复规则不写回 Google」和「双向读写」挨在一起会读成自相矛盾：账号状态只说授权本身
  for (const claim of ['双向读写', '原生双向同步', '可双向写入']) assert.ok(!syncText.includes(claim), `同步面板不该再写「${claim}」：${syncText}`);
  assert.ok(syncText.includes('已授权读写'), `账号的授权状态要照实说：${syncText}`);
  assert.equal(await page.locator('dialog.sp-cal-dialog button', { hasText: '立即同步' }).count(), 1);
  await page.screenshot({ path: path.join(SHOTS, '1440-cal-sync-boundary-dark.png') });
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-cal-dialog[open]'));

  // 5. 没有需要提示的日程时，提示栏里只有订阅那一条；两条都没有时整条不占位
  const stripTextClean = await page.evaluate(async () => {
    const view = await import('/static/space/calendar-view.js');
    const noDegraded = view.createCalendarView({ snapshot: { ...window.__SNAPSHOT__, degraded: [] } });
    const neither = view.createCalendarView({ snapshot: { ...window.__SNAPSHOT__, degraded: [], undated_subscriptions: [] } });
    const out = [
      noDegraded.root.querySelector('.sp-cal-undated').textContent.replace(/\s+/g, ' '),
      neither.root.querySelector('.sp-cal-undated').hidden,
    ];
    noDegraded.dispose(); neither.dispose();
    return out;
  });
  const [onlySubs, neitherHidden] = stripTextClean;
  assert.ok(onlySubs.includes('没写下次扣款') && onlySubs.includes('So-net') && !onlySubs.includes('没显示完整'), onlySubs);
  assert.equal(neitherHidden, true, '两种提醒都没有时整条提示栏不占位');

  // 同品牌两份账单不是日程；跨夜、失联和旧记录不能在「聊聊这天」时丢掉。
  const handoffs = await page.evaluate(async () => {
    const { createCalendarView } = await import('/static/space/calendar-view.js');
    const src = window.__SNAPSHOT__;
    return [ { connected: false, accounts: [{ calendar: true }] }, { connected: true, stale: true },
      { connected: true, stale: false }, { connected: false, accounts: [] } ].map((google) => {
      let ask;
      const selected_detail = { ...src.selected_detail,
        events: [{ id: 8, title: '排练', date: '2026-12-08', start_time: '23:45', end_date: '2026-12-09', end_time: '01:00' }],
        markers: ['代码', '备份'].map((subtitle) => ({ kind: 'subscription', title: '同牌续费', subtitle, amount_text: '¥89' })) };
      const view = createCalendarView({ snapshot: { ...src, sync: { google }, selected_detail }, onAskNijika: (a) => { ask = a; } });
      view.root.querySelector('[aria-label="聊聊这天"]').click();
      const strip = view.root.querySelector('.sp-cal-undated').textContent;
      view.dispose();
      return { strip, ask };
    });
  });
  for (const [i, { strip, ask }] of handoffs.entries()) {
    const note = ['Google 日历暂未核实', 'Google 日历暂用上次记录'][i];
    for (const text of [strip, ask.prompt]) assert.ok(note ? text.includes(note) : !text.includes('Google 日历暂'), text);
    assert.match(ask.prompt, /日程：12月8日 23:45 – 12月9日 01:00 排练。提醒：同牌续费（代码）；同牌续费（备份）/);
    assert.doesNotMatch(ask.prompt, /¥89/);
    assert.equal(ask.scope.object, 'date:2026-12-09');
  }

  // 行程与其他提醒不能挤掉续费。完整组内计数，不能靠先截断再判断「只有一笔」。
  const previews = await page.evaluate(async () => {
    const { createCalendarView } = await import('/static/space/calendar-view.js');
    const src = window.__SNAPSHOT__;
    const bill = (name, plan) => ({ kind: 'subscription', title: name + '续费',
      subtitle: plan, amount_text: '¥890', manual_id: 927541, sub_key: 'hidden-key' });
    const a = bill('甲牌', '代码 · ¥890'), b = bill('甲牌', '备份'), c = bill('乙牌', '云盘');
    function preview(n, bills) {
      let prompt;
      const selected_detail = { ...src.selected_detail,
        events: Array.from({ length: n }, (_, i) => ({ id: i + 1, title: '排练' + i, all_day: true })),
        markers: [{ kind: 'birthday', title: '生日' }, { kind: 'expiry', title: '保修到期' }, ...bills] };
      const day = createCalendarView({ snapshot: { ...src, selected_detail }, onAskNijika: (ask) => { prompt = ask.prompt; } });
      day.root.querySelector('[aria-label="聊聊这天"]').click();
      day.dispose();
      return prompt;
    }
    const long = (s) => bill('甲牌', '同前缀'.repeat(6) + s + '同后缀'.repeat(4));
    const brand = (s) => bill('长品牌'.repeat(6) + s + '子服务'.repeat(4), '');
    return { counts: [0, 3, 4, 5, 6, 12].map((n) => [n, preview(n, [a, b])]),
      brands: preview(5, [brand('甲'), brand('乙')]),
      collision: preview(4, [long('甲'), long('乙')]),
      split: [[a, c, b], [c, a, b]].map((items) => preview(6, items)), same: preview(5, [a, { ...a }]) };
  });
  assert.match(previews.counts.find(([n]) => n === 5)[1], /甲牌续费（代码）；甲牌续费（备份）/);
  for (const [n, prompt] of previews.counts) {
    assert.match(prompt, /甲牌续费（代码）；甲牌续费（备份）/);
    assert.equal((prompt.match(/排练/g) || []).length, Math.min(n, 3));
    if (n > 3) assert.ok(prompt.includes(`另有 ${n - 3} 项日程未列`), prompt);
    else assert.doesNotMatch(prompt, /项日程未列/);
    assert.match(prompt, /生日；另有 1 项其他提醒未列/);
    assert.doesNotMatch(prompt, /笔续费未列|保修到期|¥890|927541|hidden-key/);
  }
  for (const prompt of previews.split) {
    assert.match(prompt, /甲牌续费（代码）（同名共 2 笔，仅列 1 笔）/);
    assert.match(prompt, /另有 1 笔续费未列/);
  }
  assert.match(previews.same, /甲牌续费（代码） × 2 笔（需核对）/);
  assert.match(previews.collision, /两笔方案名预览相同，需核对/);
  assert.match(previews.brands, /两笔名称预览相同，需核对/);
  assert.doesNotMatch(previews.collision, /× 2 笔/);

  // 6. 手机 390×844：不横向溢出，原因读得全
  await page.setViewportSize({ width: 390, height: 844 });
  await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
  const overflowX = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  assert.ok(overflowX <= 1, `手机宽度横向溢出 ${overflowX}px`);
  // 原因读得全：三行都没被裁（内容不超出自己的盒子），也都在视口宽度以内
  const phoneReasons = await page.locator('.sp-cal-detail .sp-cal-ev-degraded').evaluateAll((ns) => ns.map((n) => {
    const r = n.getBoundingClientRect();
    return { clipped: n.scrollWidth > n.clientWidth + 1 || n.scrollHeight > n.clientHeight + 1, right: r.right, text: n.textContent };
  }));
  assert.equal(phoneReasons.length, 3);
  for (const it of phoneReasons) assert.ok(!it.clipped && it.right <= 390, JSON.stringify(it));
  await page.locator('.sp-cal-detail').scrollIntoViewIfNeeded();
  await page.screenshot({ path: path.join(SHOTS, '390-cal-feedback-dark.png') });

  // 7. 浅色外观：原因那一行用的是主字色，在纸上要看得清（对比度 ≥ 4.5:1）；同步面板同样
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.evaluate(() => {
    document.documentElement.dataset.spaceAppearance = 'light';
    document.querySelector('.hk-space-root').dataset.lightStage = '';
  });
  await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
  // 对比度按 WCAG 公式算：先找元素背后第一层不透明的底色，再和文字色比
  const ratio = await page.evaluate(() => {
    const lum = (rgb) => rgb.match(/[\d.]+/g).slice(0, 3).map(Number).map((v) => {
      const x = v / 255;
      return x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4;
    }).reduce((a, v, i) => a + v * [0.2126, 0.7152, 0.0722][i], 0);
    const behind = (n) => {
      for (let e = n; e; e = e.parentElement) {
        const b = getComputedStyle(e).backgroundColor;
        if (b && !/rgba\(0, 0, 0, 0\)|transparent/.test(b)) return b;
      }
      return 'rgb(246, 244, 240)';
    };
    const out = {};
    for (const [k, sel] of Object.entries({ card: '.sp-cal-detail .sp-cal-ev-degraded', strip: '.sp-cal-undated-line' })) {
      const n = document.querySelector(sel);
      const fg = getComputedStyle(n).color;
      const bg = behind(n);
      const [hi, lo] = [lum(fg), lum(bg)].sort((a, b) => b - a);
      out[k] = { fg, bg, ratio: (hi + 0.05) / (lo + 0.05) };
    }
    return out;
  });
  for (const [k, v] of Object.entries(ratio)) assert.ok(v.ratio >= 4.5, `${k} 在浅色外观下对比度只有 ${v.ratio.toFixed(2)}:1：${JSON.stringify(v)}`);
  assert.ok(Number(await page.locator('.sp-cal-detail .sp-cal-ev-degraded').first().evaluate((n) => getComputedStyle(n).fontWeight)) >= 600);
  await page.screenshot({ path: path.join(SHOTS, '1440-cal-feedback-light.png') });
  await page.locator('.sp-cal-action-btn', { hasText: '同步' }).click();
  await page.waitForSelector('dialog.sp-cal-dialog[open] .sp-cal-sync-panel');
  await page.screenshot({ path: path.join(SHOTS, '1440-cal-sync-boundary-light.png') });
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-cal-dialog[open]'));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('.sp-cal-detail').scrollIntoViewIfNeeded();
  await page.screenshot({ path: path.join(SHOTS, '390-cal-feedback-light.png') });

  // 页面里不许有脚本报错，也不许缺资源（被测的日历视图自己 import 到的文件都要能加载）
  assert.deepEqual(notFound, [], '有静态资源没加载到');
  assert.deepEqual(errors, []);

  console.log('ok calendar degradation feedback & sync boundary, shots saved to ' + SHOTS);
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
