// 复盘模块浏览器行为与多分辨率视觉验证（2026-11-14）
// 覆盖：
// 1. 按快捷键 R 打开「复盘」姿态，验证无障碍 Tablist（aria-selected / hidden="until-found"）；
// 2. 一日复盘：24h 时间光谱、4 项体征 KPI、清醒导师对账、30 秒可撤销收口（点击核准入库 → 已入库·撤销 → 撤销还原）；
// 3. 点击光谱琥珀录音锚点直达「录音复盘」对应场次；
// 4. 录音复盘：日语订正 <details> 默认收起只露短提示（#974），点击展开地道表达并一键收藏；
// 5. 点击左侧跨期矛盾点评，右侧音栖歌词流对应原话行（turn_idx=1）平滑定位、高亮并标出 quote_anchor；
// 6. 从日历页点击「随身录音归档 2 段」直接联动跳进当日录音复盘；
// 7. 截取桌面 1440x900 与移动 390x844 截图，断言窄屏零横向溢出。

import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOTS = process.env.SPACE_REVIEW_SHOTS || '/tmp/hakoniwa-review-shots';

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>箱庭 · 复盘测试</title>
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
  '.woff2': 'font/woff2',
};

const mockBindCalls = [];
const mockPeople = [{ id: 11, name: '及川先生', relation: '早稻田指导教授' }];
const mockSession201 = {
  id: 201,
  session_key: '2026-11-14:rec-unbind-mock',
  on_date: '2026-11-14',
  started_at: '2026-11-14T16:00:00+09:00',
  ended_at: '2026-11-14T16:20:00+09:00',
  start_time: '16:00',
  end_time: '16:20',
  duration_minutes: 20,
  session_kind: 'substantive',
  chunk_count: 1,
  char_count: 240,
  place: '西早稻田 63 号馆',
  title: '声纹候选与本人推断解绑验证场次',
  review_state: 'ready',
  analysis_source: 'llm_verified',
  lead_conclusion: '用于验证本人推断「不是我」与熟人候选「不是他」解绑闭环。',
  speaker_map: {},
  applied_items: {},
  speakers: [
    { raw_speaker: '说话人1', speaker_label: '说话人1', person_id: null, is_self: false },
    { raw_speaker: '说话人2', speaker_label: '说话人2', person_id: null, is_self: false, hint_person_id: 11, hint_name: '及川先生' },
  ],
  speaker_stats: [
    { raw_speaker: '说话人1', speaker_label: '说话人1', person_id: null, is_self: false, turn_count: 1, char_count: 42, share_pct: 50 },
    { raw_speaker: '说话人2', speaker_label: '说话人2', person_id: null, is_self: false, turn_count: 1, char_count: 42, share_pct: 50 },
  ],
  chapters: [],
  turns: [
    { idx: 0, raw_speaker: '说话人1', speaker_label: '说话人1', person_id: null, is_self: false, time_label: '16:01', text: '这部分参数我们今天先核对一遍。' },
    { idx: 1, raw_speaker: '说话人2', speaker_label: '说话人2', person_id: null, is_self: false, time_label: '16:03', text: '好，我把记录发到共享目录。' },
  ],
  clean: { ready: true, source: 'llm_clean', kept_count: 2, dropped_count: 0 },
  analysis: { source: 'llm_verified', self_speaker: '说话人1', conclusions: [], four_dimensions: {}, promises: [], people_increments: [] },
  llm_ready: true,
};

function readJsonBody(req) {
  return new Promise((resolve) => {
    let raw = '';
    req.on('data', (c) => { raw += c; });
    req.on('end', () => { try { resolve(JSON.parse(raw || '{}')); } catch { resolve({}); } });
  });
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/hk-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (url.pathname === '/api/auth/me') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ authenticated: true, owner: true }));
    return;
  }
  if (url.pathname === '/api/space/review/daily') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ ok: true, date: '2026-11-14', sessions: [mockSession201], day_strip: [], kpi: {}, timeline: [], ledger: [] }));
    return;
  }
  if (url.pathname === '/api/space/review/sessions') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ ok: true, date: '2026-11-14', sessions: [mockSession201], noise_sessions: [], voices_pending: 0, people: mockPeople }));
    return;
  }
  if (url.pathname === '/api/space/review/sessions/201') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ ok: true, session: mockSession201, people: mockPeople }));
    return;
  }
  if (url.pathname === '/api/space/review/bind-speaker' && req.method === 'POST') {
    const body = await readJsonBody(req);
    mockBindCalls.push(body);
    const raw = String(body.raw_speaker || '');
    if (body.unbind) {
      mockSession201.speaker_map[raw] = { name: raw, person_id: null, is_self: false, unbound: true };
      mockSession201.speakers = mockSession201.speakers.map((sp) => (sp.raw_speaker === raw
        ? { ...sp, speaker_label: raw, person_id: null, is_self: false, trust: 'anon', hint_person_id: null, hint_name: '', unbound: true }
        : sp));
      mockSession201.turns = mockSession201.turns.map((t) => (t.raw_speaker === raw ? { ...t, speaker_label: raw, person_id: null, is_self: false } : t));
    }
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ ok: true, session: mockSession201, people: mockPeople }));
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ ok: true }));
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

await new Promise((r) => server.listen(0, '127.0.0.1', r));
const { port } = server.address();
fs.mkdirSync(SHOTS, { recursive: true });

const browser = await launchChromium();

const consoleErrors = [];

try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
  const page = await context.newPage();
  page.on('pageerror', (err) => consoleErrors.push(String(err)));

  await page.goto(`http://127.0.0.1:${port}/hk-harness.html?fixture=1#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  const bootErr = await page.evaluate(() => document.documentElement.dataset.spaceError || '');
  assert.equal(bootErr, '', bootErr);

  // 1. 按数字键 7 进入复盘页；Esc 退回台面后按 R 键也能直达复盘页
  await page.keyboard.press('7');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'review');
  await page.waitForSelector('.sp-rev-kpi-strip');
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');
  await page.keyboard.press('r');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'review');
  await page.waitForSelector('.sp-rev-kpi-strip');

  const tabState = await page.evaluate(() => ({
    dailySelected: document.getElementById('sp-rev-tab-daily')?.getAttribute('aria-selected'),
    mapSelected: document.getElementById('sp-rev-tab-map')?.getAttribute('aria-selected'),
    rhythmSelected: document.getElementById('sp-rev-tab-rhythm')?.getAttribute('aria-selected'),
    audioSelected: document.getElementById('sp-rev-tab-audio')?.getAttribute('aria-selected'),
    mapHidden: document.getElementById('sp-rev-panel-map')?.getAttribute('hidden'),
    rhythmHidden: document.getElementById('sp-rev-panel-rhythm')?.getAttribute('hidden'),
    audioHidden: document.getElementById('sp-rev-panel-audio')?.getAttribute('hidden'),
    hasAriaControls: document.getElementById('sp-rev-tab-daily')?.hasAttribute('aria-controls'),
    ribbonCount: document.querySelectorAll('[data-ribbon-date]').length,
    sliceCount: document.querySelectorAll('.sp-rev-spec-seg').length,
    dualPhoneCount: document.querySelectorAll('.sp-rev-spec-dual-phone').length,
    ledgerCount: document.querySelectorAll('.sp-rev-ledger-row').length,
    timelineCount: document.querySelectorAll('.sp-rev-tl-row').length,
    hasMiniMapExpand: Boolean(document.querySelector('[data-fp-expand="1"]')),
  }));
  assert.equal(tabState.dailySelected, 'true');
  assert.equal(tabState.mapSelected, 'false');
  assert.equal(tabState.rhythmSelected, 'false');
  assert.equal(tabState.audioSelected, 'false');
  assert.equal(tabState.mapHidden, 'until-found');
  assert.equal(tabState.rhythmHidden, 'until-found');
  assert.equal(tabState.audioHidden, 'until-found');
  assert.equal(tabState.hasAriaControls, false, 'modern-web-guidance: tab 不挂冗余 aria-controls');
  assert.equal(tabState.ribbonCount, 14, '顶部应渲染近 14 天信号速览条');
  assert.equal(tabState.sliceCount, 96, '顶部全景胶片条应按 15 分钟粒度渲染 96 格');
  assert.ok(tabState.dualPhoneCount >= 2, '同格双屏并行时应叠显手机使用分轨');
  assert.ok(tabState.ledgerCount >= 6 && tabState.ledgerCount <= 14, '一日总览主体应渲染 8～14 段连续时间块账本');
  assert.ok(tabState.timelineCount >= 4, '一日总览应渲染全天实况时间线');
  assert.equal(tabState.hasMiniMapExpand, true, '一日总览在有 GPS 轨迹时应内嵌紧凑轨迹地图预览');

  // 1b. 验证「那一天手账」：分时段还原 + 时段物证胶囊 + 校准清单 + 30天规律 + 就地纠偏闭环 + 零碎原话默认收起
  assert.ok(await page.locator('[data-day-page="techo"] .sp-rev-techo-row').count() >= 2, '那一天手账应展示分时段轨迹还原与猜测章节');
  assert.ok(await page.locator('[data-techo-artifacts="1"] .sp-rev-techo-song-chip').count() >= 1, '时段内应展示现场歌曲播放胶囊');
  await page.waitForSelector('.sp-rev-techo-cal-btn');
  await page.locator('.sp-rev-techo-cal-btn').click();
  await page.waitForFunction(() => document.querySelector('[data-techo-calibration="1"]')?.hidden === false);
  assert.ok(await page.locator('[data-techo-calibration="1"] .sp-rev-techo-cal-item').count() >= 1, '展开校准面板应列出已有误判校准备忘');
  await page.locator('.sp-rev-techo-cal-btn').click();
  assert.ok(await page.locator('[data-techo-patterns="1"] .sp-rev-techo-pattern-item').count() >= 1, '有统计样本时应展示近 30 天跨天规律');
  assert.equal(await page.evaluate(() => Boolean(document.querySelector('[data-day-page="words"]')?.open)), false, '当日零碎原话应默认折叠收起，不刷屏');
  await page.locator('[data-techo-target="ch-2"] .sp-rev-techo-fb-btn').first().click();
  await page.waitForFunction(() => document.querySelector('[data-techo-target="ch-2"] .sp-rev-techo-fb-btn.is-spot-on')?.textContent?.includes('猜中了'));
  await page.locator('[data-techo-target="ch-1"] .sp-rev-techo-fb-btn').nth(1).click();
  await page.waitForFunction(() => document.querySelector('[data-techo-target="ch-1"] .sp-rev-techo-editor')?.hidden === false);
  await page.locator('[data-techo-target="ch-1"] .sp-rev-techo-textarea').fill('其实早上只是顺手跑批处理，没有紧绷');
  await page.locator('[data-techo-target="ch-1"] .sp-rev-techo-save-btn').click();
  await page.waitForFunction(() => document.querySelector('[data-techo-truth="ch-1"]')?.textContent?.includes('其实早上只是顺手跑批处理'));

  // 桌面端「一日总览」首屏与账本下卷截图
  await page.waitForTimeout(220);
  await page.screenshot({ path: path.join(SHOTS, '01-daily-desktop-1440.png') });
  await page.evaluate(() => {
    const scroller = document.querySelector('.sp-rev-posture') || document.scrollingElement;
    if (scroller) scroller.scrollTop = 280;
  });
  await page.waitForTimeout(150);
  await page.screenshot({ path: path.join(SHOTS, '01b-daily-ledger-desktop-1440.png') });
  await page.evaluate(() => {
    const scroller = document.querySelector('.sp-rev-posture') || document.scrollingElement;
    if (scroller) scroller.scrollTop = 0;
  });

  // 2. 验证一日总览 30 秒收口可撤销动作（已移除自动顺延挂账，验证录音约定批量记下与撤销）
  assert.equal(await page.locator('.sp-rev-tag.is-danger').count(), 0, '一日总览不再显示自动顺延红签');
  const batchBtn = page.locator('[data-rev-action="daily_batch_promises:2026-11-14"]');
  assert.equal(await batchBtn.count(), 1);
  assert.equal((await batchBtn.textContent()).trim(), '记下');   // 11-15 起不写「核准入库」
  await batchBtn.click();
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-rev-action="daily_batch_promises:2026-11-14"]');
    return el && el.textContent.includes('已记下 · 撤销');
  });
  await page.locator('[data-rev-action="daily_batch_promises:2026-11-14"]').click();
  await page.waitForFunction(() => {
    const el = document.querySelector('[data-rev-action="daily_batch_promises:2026-11-14"]');
    return el && el.textContent.trim() === '记下';
  });

  // 2.5 点击一日总览内嵌紧凑轨迹地图上的「展开足迹地图 →」，直达「足迹轨迹」全画幅交互地图
  await page.locator('[data-fp-expand="1"]').click();
  await page.waitForFunction(() => document.getElementById('sp-rev-tab-map')?.getAttribute('aria-selected') === 'true');
  // 布局完成后下一帧才设置画布像素尺寸，节点可见时仍可能是默认的 300×150。
  await page.waitForFunction(() => {
    const cv = document.querySelector('.sp-rev-fp-grid .sp-fp-map-canvas');
    return cv?.width > 400 && cv.height > 300;
  }, null, { timeout: 5000 });
  const mapCanvasCheck = await page.evaluate(() => {
    const cv = document.querySelector('.sp-rev-fp-grid .sp-fp-map-canvas');
    if (!cv) return { ok: false };
    return {
      ok: cv.width > 400 && cv.height > 300,
      stopCount: document.querySelectorAll('[data-fp-stop]').length,
      itineraryRole: document.querySelector('.sp-rev-fp-itinerary')?.getAttribute('role'),
    };
  });
  assert.equal(mapCanvasCheck.ok, true, '足迹轨迹全画幅 Canvas 应按 HiDPI 尺寸完成绘制');
  assert.equal(mapCanvasCheck.stopCount, 3, '右侧停留与移动明细应列出 3 个停留点');
  assert.equal(mapCanvasCheck.itineraryRole, 'list', 'Safari list-style:none 需显式带 role="list"');

  // 点击停留点 #2（西早稻田 63 号馆研究室）高亮并飞入聚焦
  await page.locator('[data-fp-stop="2"]').click();
  await page.waitForFunction(() => document.querySelector('[data-fp-stop="2"]')?.getAttribute('aria-current') === 'step');

  // 切换「近 7 日」轨迹叠印，验证多日历史轨迹出现在右侧与画布中
  await page.locator('.sp-rev-fp-grid [data-fp-span="7"]').click();
  await page.waitForFunction(() => document.querySelectorAll('[data-fp-trail-date]').length >= 2);
  await page.waitForTimeout(260);
  await page.screenshot({ path: path.join(SHOTS, '08-footprints-desktop-1440.png') });

  // 点击停留点 #2 下的录音场次胶囊，联动直跳「录音复盘」对应场次
  await page.locator('[data-fp-session-id="101"]').click();
  await page.waitForFunction(() => document.getElementById('sp-rev-tab-audio')?.getAttribute('aria-selected') === 'true');

  // 3. 验证「身心节律」整合页与历史趋势回看（7d/14d/30d + 指标切换 + 点击历史柱联动三环与 24h 柱）
  await page.locator('#sp-rev-tab-rhythm').click();
  await page.waitForFunction(() => document.getElementById('sp-rev-tab-rhythm')?.getAttribute('aria-selected') === 'true');
  await page.waitForSelector('.sp-rev-rhythm-chart');
  await page.waitForSelector('.sp-rev-day-strips');
  await page.waitForSelector('.sp-rev-health-matrix');
  assert.equal(await page.locator('.sp-rev-hourly-stage').count(), 0, '身心节律页已撤除单日拆分的 Mac/手机双柱图');
  assert.equal(await page.locator('[data-strip-date]').count(), 14, '默认展示近 14 天 24h 作息对齐色带');
  await page.waitForTimeout(180);
  await page.screenshot({ path: path.join(SHOTS, '05-rhythm-desktop-1440.png') });

  await page.locator('[data-rhythm-days="30"]').click();
  await page.waitForFunction(() => document.querySelectorAll('[data-trend-date]').length === 30);
  assert.equal(await page.locator('[data-strip-date]').count(), 30, '切至近 30 天时多日作息色带同步为 30 行紧凑模式');
  await page.locator('[data-rhythm-days="14"]').click();
  await page.waitForFunction(() => document.querySelectorAll('[data-trend-date]').length === 14);
  await page.locator('[data-rhythm-metric="steps"]').click();
  await page.waitForFunction(() => document.querySelector('[data-rhythm-metric="steps"]')?.getAttribute('aria-pressed') === 'true');

  // 点击多日作息色带上的 2026-11-12 行，顶部日期立即切换到 11月12日
  await page.locator('[data-strip-date="2026-11-12"]').click();
  await page.waitForFunction(() => document.querySelector('.sp-rev-date-title')?.textContent?.includes('11月12日'));

  // 点击历史趋势图上的 2026-11-10 柱，顶部日期与三环立即切换到 11月10日
  await page.locator('[data-trend-date="2026-11-10"]').click();
  await page.waitForFunction(() => document.querySelector('.sp-rev-date-title')?.textContent?.includes('11月10日'));
  // 身心节律自带多日色带与趋势图，顶部 14 天信号条在节律页隐藏；切回一日总览后再用信号条切回 11月14日
  assert.equal(await page.evaluate(() => Boolean(document.querySelector('.sp-rev-ribbon')?.hidden)), true, '身心节律页应隐藏重复的顶部 14 天信号条');
  await page.locator('#sp-rev-tab-daily').click();
  await page.waitForFunction(() => document.getElementById('sp-rev-tab-daily')?.getAttribute('aria-selected') === 'true');
  await page.locator('[data-ribbon-date="2026-11-14"]').click();
  await page.waitForFunction(() => document.querySelector('.sp-rev-date-title')?.textContent?.includes('11月14日'));

  // 3b. 验证第 5 子页「阶段回顾」（由旧 #/reviews 合并而来）
  await page.locator('#sp-rev-tab-briefs').click();
  await page.waitForFunction(() => document.getElementById('sp-rev-tab-briefs')?.getAttribute('aria-selected') === 'true');
  await page.waitForSelector('.sp-rev-brief-item');
  assert.ok(await page.locator('.sp-rev-brief-item').count() >= 2, '阶段回顾子页应展示周报与自由时间手记');
  await page.waitForTimeout(150);
  await page.screenshot({ path: path.join(SHOTS, '12-briefs-desktop-1440.png') });
  await page.locator('[data-brief-kind="自由时间"]').click();
  await page.waitForFunction(() => document.querySelectorAll('.sp-rev-brief-item').length === 1);
  await page.locator('[data-brief-kind="全部"]').click();
  await page.waitForFunction(() => document.querySelectorAll('.sp-rev-brief-item').length >= 2);

  // 3c. 1024px 窄桌面展开/收起并排小夏：页签不与右上胶囊重叠，且指示下划线经 ResizeObserver 精确对齐末位页签
  await page.setViewportSize({ width: 1024, height: 800 });
  await page.locator('.sp-sidechat-pill').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'));
  await page.waitForTimeout(280);
  const narrowDockCheck = await page.evaluate(() => {
    const tab = document.getElementById('sp-rev-tab-briefs')?.getBoundingClientRect();
    const glider = document.querySelector('.sp-rev-glider')?.getBoundingClientRect();
    const pill = document.querySelector('.sp-sidechat-pill')?.getBoundingClientRect();
    const list = document.querySelector('.sp-rev-tablist')?.getBoundingClientRect();
    return { tab, glider, pill, list };
  });
  assert.ok(narrowDockCheck.list.top >= narrowDockCheck.pill.bottom - 1, `1024px 展开并排小夏后页签栏不得与右上胶囊重叠: ${JSON.stringify(narrowDockCheck)}`);
  assert.ok(
    Math.abs((narrowDockCheck.glider.left + narrowDockCheck.glider.width / 2) - (narrowDockCheck.tab.left + narrowDockCheck.tab.width / 2)) <= 3,
    `1024px 展开并排小夏后复盘下划线应随容器宽度重新对齐激活页签: ${JSON.stringify(narrowDockCheck)}`,
  );
  await page.locator('.sp-sidechat-pill').click();
  await page.waitForFunction(() => !document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'));
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.waitForTimeout(120);

  // 验证旧链接 #/space?posture=rhythm 自动重定向进「复盘 · 身心节律」子页
  await page.goto(`http://127.0.0.1:${port}/hk-harness.html?fixture=1#/space?posture=rhythm`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => (
    document.querySelector('.hk-space-root')?.dataset.posture === 'review'
    && document.getElementById('sp-rev-tab-rhythm')?.getAttribute('aria-selected') === 'true'
  ));
  await page.locator('#sp-rev-tab-daily').click();
  await page.waitForFunction(() => document.getElementById('sp-rev-tab-daily')?.getAttribute('aria-selected') === 'true');
  await page.waitForSelector('[data-spec-session-id="101"]');

  // 4. 点击 24h 时间光谱上的琥珀录音锚点，直达录音复盘对应场次（session 101）
  await page.locator('[data-spec-session-id="101"]').click();
  await page.waitForFunction(() => document.getElementById('sp-rev-tab-audio')?.getAttribute('aria-selected') === 'true');
  await page.waitForSelector('.sp-rev-transcript [data-turn-idx="1"]');
  assert.ok(await page.locator('.sp-rev-chapter-chip').count() >= 2, '多切片会话应展示时段切片跳转条');
  // 回归（2026-11-15）：没有随身总结时，录音页不能把空的那一块写成「null」
  const strayNull = await page.evaluate(() => [...document.querySelector('.sp-rev-audio-inner').childNodes]
    .some((n) => n.nodeType === Node.TEXT_NODE && n.nodeValue.trim() === 'null'));
  assert.equal(strayNull, false, '录音复盘页上多出了一行 null');

  // 5. 验证日语订正先提示后展开（#974）：默认 closed，展开后可见地道表达与收藏按钮
  const jaOpenBefore = await page.evaluate(() => document.querySelector('[data-ja-correction="ja_expr_0_8a91f2"]')?.open);
  assert.equal(jaOpenBefore, false);
  await page.locator('[data-ja-correction="ja_expr_0_8a91f2"] > summary').click();
  const jaOpenAfter = await page.evaluate(() => document.querySelector('[data-ja-correction="ja_expr_0_8a91f2"]')?.open);
  assert.equal(jaOpenAfter, true);

  await page.emulateMedia({reducedMotion: 'reduce'});
  await page.evaluate(() => {
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = function (opts) {
      if (this.matches('.sp-rev-turn')) window.transcriptScrollBehavior = opts?.behavior;
      return original.call(this, opts);
    };
  });
  // 6. 点击左侧「跨期前后矛盾」，右侧剧本第 1 句聚焦高亮且标出原话锚点
  await page.locator('[data-cp-gap="cp_gap_0_7f40d1"]').click();
  await page.waitForFunction(() => {
    const row = document.querySelector('.sp-rev-transcript [data-turn-idx="1"]');
    return row && row.classList.contains('is-focused') && Boolean(row.querySelector('mark.sp-rev-quote-mark'));
  });

  assert.equal(await page.evaluate(() => window.transcriptScrollBehavior), 'auto', '减少动态效果时原话锚点应直接定位');
  await page.emulateMedia({reducedMotion: 'no-preference'});

  // 桌面端「录音复盘（已四维剖析）」截图
  await page.waitForTimeout(180);
  await page.screenshot({ path: path.join(SHOTS, '02-audio-desktop-1440.png') });

  // 6a. R3-1/R3-2/R3-4：单主按钮「重新整理」、撤除顶部常驻校准栏、原话内点击说话人名原地弹层解除/重新绑定、合并/拆分面板
  assert.equal(await page.locator('.sp-rev-spk-bar').count(), 0, '顶部常驻说话人校准条应已撤除');
  assert.equal(await page.locator('[data-rev-organize-btn="1"]').count(), 1, '应仅保留单一主整理按钮');
  assert.equal((await page.locator('[data-rev-organize-btn="1"]').textContent()).trim(), '重新整理');

  // 合并/拆分轻面板
  await page.locator('[data-split-merge-btn="1"]').click();
  await page.waitForSelector('[data-split-merge-panel="1"]');
  assert.ok(await page.locator('[data-split-merge-panel="1"] [data-merge-with]').count() >= 1, '应提供与相邻场次合并选项');
  await page.locator('[data-split-merge-btn="1"]').click();

  // 点击原话里的说话人名原地打开认人弹层
  await page.locator('.sp-rev-transcript [data-spk-btn="说话人A"]').first().click();
  await page.waitForSelector('.sp-rev-spk-popover [data-spk-action="unbind"]');
  await page.waitForTimeout(120);
  await page.screenshot({ path: path.join(SHOTS, '13-speaker-editor-desktop-1440.png') });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('.sp-rev-spk-popover').scrollIntoViewIfNeeded();
  await page.waitForTimeout(120);
  const overflowEditor = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  assert.ok(overflowEditor <= 1, `移动端行内认人弹层存在横向溢出: ${overflowEditor}px`);
  await page.screenshot({ path: path.join(SHOTS, '14-speaker-editor-mobile-390.png') });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.locator('.sp-rev-spk-popover [data-spk-action="unbind"]').click();
  await page.waitForFunction(() => [...document.querySelectorAll('.sp-rev-transcript [data-spk-btn="说话人A"]')].some((n) => n.textContent.trim() === '说话人A'));
  assert.equal(await page.locator('.sp-rev-spk-popover').count(), 0, '解除绑定后行内弹层应收起');
  // 恢复绑定回及川先生，保持后续步骤一致
  await page.locator('.sp-rev-transcript [data-spk-btn="说话人A"]').first().click();
  await page.locator('.sp-rev-spk-popover .sp-rev-select').selectOption('11');
  await page.locator('.sp-rev-spk-popover [data-spk-action="save-bind"]').click();
  await page.waitForFunction(() => [...document.querySelectorAll('.sp-rev-transcript [data-spk-btn="说话人A"]')].some((n) => n.textContent.trim() === '及川先生'));

  // 6b. 原话区默认是整理稿（加了标点、去了口头禅），整行应声的收起；带原话片段定位的那一行换回原话；「全部原话」切回机器听写的原样
  const turnText = (i) => page.evaluate((n) => document.querySelector(`.sp-rev-transcript [data-turn-idx="${n}"] .sp-rev-turn-text`)?.textContent ?? null, i);
  assert.equal(await turnText(4), '承知しました。評価用の実環境ノイズデータセットは、研究室の共有NASにある最新版を使えばよろしいでしょうか。');
  assert.equal(await turnText(6), null, '整行只是应声的一行应收起');
  assert.ok((await turnText(1)).endsWith('最初から 48kHz の2チャネル収録で統一すべきだったね。'), '带原话片段定位时显示原话，片段才对得上');
  await page.locator('.sp-rev-transcript [data-turn-idx="4"]').click();
  assert.ok((await turnText(4)).startsWith('承知しました。評価用'), '点一行不该把它换回原话');
  assert.ok((await turnText(1)).startsWith('結論から言うと'), '定位移走以后那一行回到整理稿');
  await page.locator('.sp-rev-clean-chip', { hasText: '全部原话' }).click();
  assert.ok((await turnText(4)).startsWith('承知しました。ところで'));
  assert.equal(await turnText(6), 'はい、はい。');
  // 同一个人接着说的下一行（中间那行应声收起了）：整理后不重复时间和名字；全部原话里每行照旧带
  const metaOf = (i) => page.evaluate((n) => {
    const row = document.querySelector(`.sp-rev-transcript [data-turn-idx="${n}"]`);
    return row ? { cont: row.classList.contains('is-cont'), meta: Boolean(row.querySelector('.sp-rev-turn-meta')) } : null;
  }, i);
  assert.deepEqual(await metaOf(7), { cont: false, meta: true });
  await page.locator('.sp-rev-clean-chip', { hasText: '整理后' }).click();
  assert.equal(await turnText(6), null);
  assert.deepEqual(await metaOf(7), { cont: true, meta: false });
  assert.deepEqual(await metaOf(5), { cont: false, meta: true });

  // 6b-noise. R3-3：展开环境碎片段折叠列表，点开碎片段预览并验证「捞回并整理」主按钮
  await page.locator('.sp-rev-session-strip .sp-rev-noise-fold > summary').click();
  await page.locator('[data-noise-session-id="103"]').click();
  await page.waitForFunction(() => document.querySelector('[data-rev-organize-btn="1"]')?.textContent?.trim() === '捞回并整理');
  // 切回 session 102 继续后续验证
  await page.locator('[data-session-pill="102"]').click();
  await page.waitForSelector('.sp-rev-spk-stats');
  assert.equal((await page.locator('[data-rev-organize-btn="1"]').textContent()).trim(), '整理这场');
  assert.equal(await page.locator('.sp-rev-overview-cta').count(), 0);
  assert.equal(await page.locator('[data-ja-correction]').count(), 0);
  await page.waitForTimeout(150);
  await page.screenshot({ path: path.join(SHOTS, '07-audio-overview-desktop-1440.png') });

  // 6b. 认声音（2026-11-15 声纹第二期）：入口写着还有几个没认 → 每个声音三段试听 → 点一下是谁，认过的收进「认过的」
  assert.equal((await page.locator('[data-voice-entry]').textContent()).trim(), '2 个声音等你认');
  await page.locator('[data-voice-entry]').click();
  await page.waitForSelector('.sp-rev-voice[data-voice-id="12"]');
  assert.equal(await page.locator('.sp-rev-voice-list:not(.is-known) > .sp-rev-voice').count(), 2);
  assert.equal(await page.locator('.sp-rev-voice[data-voice-id="12"] .sp-rev-voice-clip').count(), 3);
  assert.equal(await page.locator('.sp-rev-transcript').count(), 0, '认声音开着时不该还摆着场次的原话');
  await page.waitForTimeout(150);
  await page.screenshot({ path: path.join(SHOTS, '10-voices-desktop-1440.png') });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(150);
  await page.screenshot({ path: path.join(SHOTS, '11-voices-mobile-390.png') });
  await page.setViewportSize({ width: 1440, height: 900 });
  // 点一段试听：这一段的键亮起来，再点一下停
  const clip = page.locator('.sp-rev-voice[data-voice-id="12"] .sp-rev-voice-clip').first();
  await clip.click();
  assert.equal(await clip.getAttribute('aria-pressed'), 'true');
  await clip.click();
  assert.equal(await clip.getAttribute('aria-pressed'), 'false');
  // 像认过的人：点「是及川先生」，这个声音收进「认过的」，入口上的数字跟着少一个
  await page.locator('.sp-rev-voice[data-voice-id="13"] .sp-rev-voice-pick.is-lead').click();
  await page.waitForFunction(() => document.querySelectorAll('.sp-rev-voice-list:not(.is-known) > .sp-rev-voice').length === 1);
  assert.equal((await page.locator('[data-voice-entry]').textContent()).trim(), '1 个声音等你认');
  // 写个新名字：没有这个人就新建
  await page.locator('.sp-rev-voice[data-voice-id="12"] .sp-rev-voice-name').fill('华总');
  await page.locator('.sp-rev-voice[data-voice-id="12"] .sp-rev-voice-name').press('Enter');
  await page.waitForFunction(() => document.querySelector('.sp-rev-voices-head h3')?.textContent === '声音都认过了');
  assert.equal((await page.locator('[data-voice-entry]').textContent()).trim(), '认过的声音');
  const knownNames = await page.locator('.sp-rev-voice.is-known strong').allTextContents();
  assert.ok(knownNames.includes('华总') && knownNames.includes('及川先生') && knownNames.includes('我'), `认过的名单不对：${knownNames.join('、')}`);
  // 认错了能改：点「改」重新给出选项
  await page.locator('.sp-rev-voice.is-known[data-voice-id="12"] .sp-rev-voices-back').click();
  await page.waitForSelector('.sp-rev-voice[data-voice-id="12"] .sp-rev-voice-ask');
  await page.locator('.sp-rev-voice[data-voice-id="12"] .sp-rev-voice-pick', { hasText: '环境声或广播' }).click();
  await page.waitForFunction(() => [...document.querySelectorAll('.sp-rev-voice.is-known strong')].some((n) => n.textContent.includes('不算人声') && n.textContent.includes('环境声或广播')));
  // 好几个人混着说的声音：记成「多人混着说」，不算哪一个人
  await page.locator('.sp-rev-voice.is-known[data-voice-id="12"] .sp-rev-voices-back').click();
  await page.locator('.sp-rev-voice[data-voice-id="12"] .sp-rev-voice-pick', { hasText: '多人混着说' }).click();
  await page.waitForFunction(() => [...document.querySelectorAll('.sp-rev-voice.is-known strong')].some((n) => n.textContent === '声纹 12 · 多人混着说'));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(150);
  const overflowVoices = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  assert.ok(overflowVoices <= 1, `移动端认声音存在横向溢出: ${overflowVoices}px`);
  await page.setViewportSize({ width: 1440, height: 900 });
  // 回到场次：原话又在了
  await page.locator('.sp-rev-voices-head .sp-rev-voices-back').click();
  await page.waitForSelector('.sp-rev-transcript');

  // 6c. 验证录音复盘「近 30 天趋势」跨场趋势抽屉
  await page.locator('[data-audio-trends-btn="1"]').click();
  await page.waitForSelector('.sp-rev-trends-drawer');
  assert.ok(await page.locator('.sp-rev-trends-drawer .sp-rev-line-item').count() >= 1, '跨场趋势抽屉应列出近 30 天高频短板');
  await page.locator('[data-audio-trends-btn="1"]').click();

  // 7. 从日历页点击「随身录音归档 2 段」跳回复盘页
  await page.keyboard.press('4');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'calendar');
  await page.waitForSelector('[data-cal-review-audio="2026-11-14"]');
  await page.locator('[data-cal-review-audio="2026-11-14"]').click();
  await page.waitForFunction(() => (
    document.querySelector('.hk-space-root')?.dataset.posture === 'review'
    && document.getElementById('sp-rev-tab-audio')?.getAttribute('aria-selected') === 'true'
  ));

  // 8. 移动端 390x844 窄屏验证与三子页截图
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(150);
  const overflowAudio = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  assert.ok(overflowAudio <= 1, `移动端录音复盘存在横向溢出: ${overflowAudio}px`);
  await page.screenshot({ path: path.join(SHOTS, '04-audio-mobile-390.png') });

  await page.locator('#sp-rev-tab-rhythm').click();
  await page.waitForFunction(() => document.getElementById('sp-rev-tab-rhythm')?.getAttribute('aria-selected') === 'true');
  await page.waitForSelector('.sp-rev-rhythm-chart');
  await page.waitForTimeout(150);
  const overflowRhythm = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  assert.ok(overflowRhythm <= 1, `移动端身心节律存在横向溢出: ${overflowRhythm}px`);
  await page.screenshot({ path: path.join(SHOTS, '06-rhythm-mobile-390.png') });

  await page.locator('#sp-rev-tab-map').click();
  await page.waitForFunction(() => document.getElementById('sp-rev-tab-map')?.getAttribute('aria-selected') === 'true');
  await page.waitForSelector('.sp-rev-fp-grid .sp-fp-map-canvas');
  await page.waitForTimeout(220);
  const overflowMap = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  assert.ok(overflowMap <= 1, `移动端足迹轨迹存在横向溢出: ${overflowMap}px`);
  await page.screenshot({ path: path.join(SHOTS, '09-footprints-mobile-390.png') });

  await page.locator('#sp-rev-tab-daily').click();
  await page.waitForFunction(() => document.getElementById('sp-rev-tab-daily')?.getAttribute('aria-selected') === 'true');
  await page.waitForTimeout(150);
  const overflowDaily = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  assert.ok(overflowDaily <= 1, `移动端一日复盘存在横向溢出: ${overflowDaily}px`);
  const mobileTitleMetrics = await page.evaluate(() => {
    const titleEl = document.querySelector('.sp-rev-date-title');
    const wkEl = document.querySelector('.sp-rev-wk');
    const cutoffEl = document.querySelector('.sp-rev-cutoff-note');
    return {
      text: (titleEl?.textContent || '').trim(),
      titleHeight: titleEl ? Math.round(titleEl.getBoundingClientRect().height) : 0,
      wkLines: wkEl ? wkEl.getClientRects().length : 0,
      cutoffHidden: cutoffEl ? cutoffEl.hidden : true,
    };
  });
  assert.equal(mobileTitleMetrics.cutoffHidden, true, '默认全天 00:00 – 24:00 冗余副标应隐藏');
  assert.equal(mobileTitleMetrics.wkLines, 1, `390px 手机宽度下星期词组不得被劈成两行: ${JSON.stringify(mobileTitleMetrics)}`);
  assert.ok(mobileTitleMetrics.titleHeight <= 34, `390px 手机宽度下复盘标题应单行舒展排开: ${JSON.stringify(mobileTitleMetrics)}`);
  await page.screenshot({ path: path.join(SHOTS, '03-daily-mobile-390.png') });
  await page.evaluate(() => {
    const scroller = document.querySelector('.sp-rev-posture') || document.scrollingElement;
    if (scroller) scroller.scrollTop = 460;
  });
  await page.waitForTimeout(150);
  await page.screenshot({ path: path.join(SHOTS, '03b-daily-ledger-mobile-390.png') });

  // 9. 非 fixture 模式验证本人推断「不是我」与熟人候选「不是他」请求契约及多分辨率截图
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`http://127.0.0.1:${port}/hk-harness.html#/space?posture=review&tab=audio&session=201`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  await page.locator('#sp-rev-tab-audio').click();
  await page.waitForSelector('[data-spk-guess="说话人1"] [data-spk-action="reject-self"]');
  await page.waitForSelector('[data-spk-hint="说话人2"] [data-spk-action="reject-hint"]');
  await page.waitForTimeout(150);
  await page.screenshot({ path: path.join(SHOTS, '15-speaker-hints-desktop-1440.png') });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('.sp-rev-inline-hint').scrollIntoViewIfNeeded();
  await page.waitForTimeout(150);
  const overflowHints = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  assert.ok(overflowHints <= 1, `移动端说话人提示条存在横向溢出: ${overflowHints}px`);
  await page.screenshot({ path: path.join(SHOTS, '16-speaker-hints-mobile-390.png') });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.locator('[data-spk-action="reject-self"]').click();
  await page.waitForFunction(() => !document.querySelector('[data-spk-guess="说话人1"]'));
  await page.locator('[data-spk-action="reject-hint"]').click();
  await page.waitForFunction(() => !document.querySelector('[data-spk-hint="说话人2"]'));
  assert.deepEqual(mockBindCalls, [
    { session_id: 201, raw_speaker: '说话人1', unbind: true },
    { session_id: 201, raw_speaker: '说话人2', unbind: true },
  ], '「不是我」与「不是他」应严格提交 { session_id, raw_speaker, unbind: true }');

  assert.deepEqual(consoleErrors, [], `页面存在未捕获异常: ${consoleErrors.join('; ')}`);
  await context.close();
  console.log('ok space review behavior');
} finally {
  await browser.close();
  server.close();
}
