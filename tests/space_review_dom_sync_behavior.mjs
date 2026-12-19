// 复盘模块原生局部更新与 8 项交互不变量真实浏览器回归测试（Wave 4）
import assert from 'node:assert/strict';
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const TYPES = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
  '.png': 'image/png',
  '.woff2': 'font/woff2',
};

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>箱庭 · 复盘局部更新回归</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<style>html,body{margin:0;background:#1c1916}</style>
<div id="toast-host" popover="manual"></div>
<div id="host"></div>
<script type="module">
  import spaceView from '/static/space/space-shell.js';
  await spaceView(document.getElementById('host'));
  document.documentElement.dataset.spaceReady = '1';
</script>`;

function makeWav() {
  const rate = 8000, samples = rate * 4;
  const buf = Buffer.alloc(44 + samples * 2);
  buf.write('RIFF', 0); buf.writeUInt32LE(36 + samples * 2, 4); buf.write('WAVEfmt ', 8);
  buf.writeUInt32LE(16, 16); buf.writeUInt16LE(1, 20); buf.writeUInt16LE(1, 22);
  buf.writeUInt32LE(rate, 24); buf.writeUInt32LE(rate * 2, 28); buf.writeUInt16LE(2, 32);
  buf.writeUInt16LE(16, 34); buf.write('data', 36); buf.writeUInt32LE(samples * 2, 40);
  return buf;
}
const WAV = makeWav();

let revVer = 0;
let markApplied = false;
let delayOldMs = 0;
const apiCalls = [];
const sseClients = new Set();

function buildSession() {
  return {
    id: 301,
    session_key: '2026-11-14:zemi',
    on_date: '2026-11-14',
    start_time: '15:00',
    end_time: '15:45',
    duration_minutes: 45,
    session_kind: 'substantive',
    chunk_count: 1,
    char_count: 1800,
    place: '63 号馆',
    title: `研究室采样讨论 v${revVer}`,
    review_state: markApplied ? 'reviewed' : 'ready',
    analysis_source: 'llm_verified',
    speaker_map: {},
    applied_items: markApplied ? { 'prom:1': { active: true, butler_item_id: 88, can_undo: true } } : {},
    speakers: [{ raw_speaker: '说话人A', speaker_label: '说话人A' }, { raw_speaker: '我', speaker_label: '我', is_self: true }],
    speaker_stats: [],
    chapters: [],
    turns: Array.from({ length: 45 }, (_, i) => ({
      idx: i,
      raw_speaker: i % 2 === 0 ? '说话人A' : '我',
      speaker_label: i % 2 === 0 ? '说话人A' : '我',
      is_self: i % 2 === 1,
      time_label: `15:${String(i % 60).padStart(2, '0')}`,
      text: `第 ${i + 1} 轮讨论内容：核对 48kHz 双声道采样窗口与延迟消除边界参数（样本 #${100 + i}）。`,
    })),
    clean: { ready: true, source: 'llm_clean', kept_count: 45, dropped_count: 0 },
    analysis: {
      source: 'llm_verified',
      self_speaker: '我',
      conclusions: [{ text: '统一采用 48kHz 采样', turn_idx: 1 }],
      four_dimensions: {},
      promises: [{ item_key: 'prom:1', direction: '我答应的', what: '周三发复测表', due: '2026-11-18', turn_idx: 2, quote_anchor: '样本 #102' }],
      people_increments: [],
    },
    llm_ready: true,
  };
}

const ribbon = [
  { date: '2026-11-13', day_num: '13', label: '11/13', weekday: '周四', intensity_pct: 40, has_audio: true },
  { date: '2026-11-14', day_num: '14', label: '11/14', weekday: '周五', intensity_pct: 75, has_audio: true, is_today: true },
];

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  const qDate = url.searchParams.get('date') || '2026-11-14';
  if (url.pathname === '/harness.html') { res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' }); res.end(HTML); return; }
  if (url.pathname === '/api/space/stream') {
    res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-cache', connection: 'keep-alive' });
    res.write(': ok\n\n');
    sseClients.add(res);
    req.on('close', () => sseClients.delete(res));
    return;
  }
  if (qDate === '2026-11-13' && delayOldMs > 0 && url.pathname.startsWith('/api/space/review/')) {
    await new Promise((r) => setTimeout(r, delayOldMs));
  }
  const sendJson = (obj) => { res.writeHead(200, { 'content-type': 'application/json' }); res.end(JSON.stringify(obj)); };
  if (url.pathname === '/api/auth/me') return sendJson({ authenticated: true, owner: true });
  if (url.pathname === '/api/space/desk') return sendJson({ version: 1, manifest: { lead_compass: { id: 'l1', title: '今日主线', why_now: '推进实验' } } });
  if (url.pathname === '/api/space/review/daily') {
    return sendJson({ ok: true, date: qDate, today: '2026-11-14', ribbon_14d: ribbon, sessions: { items: [buildSession()] }, kpis: {}, timeline: [], finance: { items: [{ category: '餐饮', title: `定食 v${revVer}`, direction: '支出', amount_text: '¥1,200' }] } });
  }
  if (url.pathname === '/api/day-page') {
    return sendJson({ ok: true, date: qDate, page: { techo: { headline: '核对采样的一天', chapters: [{ id: 'ch1', time_range: '15:00–16:00', title: '实验室讨论', doing: '核对 45 组参数', guess: '怕返工想一次钉死边界。' }] } } });
  }
  if (url.pathname === '/api/space/review/sessions') {
    if (qDate === '2026-11-13') {
      return sendJson({ ok: true, date: '2026-11-13', today: '2026-11-14', ribbon_14d: ribbon, sessions: [{ id: 299, session_key: 'old', start_time: '10:00', end_time: '10:20', duration_minutes: 20, title: '11月13日旧场次哨兵', review_state: 'ready' }], noise_sessions: [], voices_pending: 0, people: [] });
    }
    return sendJson({ ok: true, date: '2026-11-14', today: '2026-11-14', ribbon_14d: ribbon, sessions: [buildSession()], noise_sessions: [{ id: 302, session_key: 'n1', start_time: '12:05', title: '零碎环境声', char_count: 12 }], voices_pending: 1, people: [] });
  }
  if (url.pathname.startsWith('/api/space/review/sessions/')) {
    if (url.pathname.endsWith('/299')) return sendJson({ ok: true, session: { ...buildSession(), id: 299, on_date: '2026-11-13', title: '11月13日旧场次哨兵' }, people: [] });
    return sendJson({ ok: true, session: buildSession(), people: [] });
  }
  if (url.pathname === '/api/space/review/rhythm') return sendJson({ ok: true, date: qDate, today: '2026-11-14', ribbon_14d: ribbon, selected_day: { rings: {} }, history: { series: [], day_strips: [], health_groups: [] } });
  if (url.pathname === '/api/space/review/voices') {
    return sendJson({ ok: true, pending: 1, people: [], voices: [{ id: 1, code: '声音 07', kind: 'unknown', pending: true, seconds: 20, days: ['2026-11-14'], clips: [{ chunk: 'c1', seq: 0, seconds: 4, text: '测试音频', at: '15:01' }] }] });
  }
  if (url.pathname === '/api/space/review/voices/clip') { res.writeHead(200, { 'content-type': 'audio/wav' }); res.end(WAV); return; }
  if (url.pathname === '/api/space/review/apply-item' || url.pathname === '/api/space/review/undo-item') {
    let raw = ''; for await (const c of req) raw += c;
    apiCalls.push({ path: url.pathname, body: JSON.parse(raw || '{}') });
    return sendJson({ ok: true, butler_item_id: 88, status: 'ok', result: 'ok' });
  }
  if (url.pathname.startsWith('/api/')) return sendJson({ ok: true });
  if (url.pathname.startsWith('/static/')) {
    const f = path.resolve(STATIC, url.pathname.slice('/static/'.length));
    if (f.startsWith(STATIC + path.sep) && fs.existsSync(f)) {
      res.writeHead(200, { 'content-type': TYPES[path.extname(f)] || 'application/octet-stream' });
      res.end(fs.readFileSync(f));
      return;
    }
  }
  res.writeHead(404); res.end();
});

function emitSseBump({ applied = null } = {}) {
  revVer += 1;
  if (applied !== null) markApplied = applied;
  const payload = JSON.stringify({ collection: 'chat', source: 'chat', rev: revVer });
  for (const c of sseClients) c.write(`event: resource_changed\ndata: ${payload}\n\n`);
}

await new Promise((r) => server.listen(0, '127.0.0.1', r));
const port = server.address().port;
const browser = await launchChromium({ args: ['--autoplay-policy=no-user-gesture-required'] });

try {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  const cdp = await ctx.newCDPSession(page);
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e)));

  // 1) 输入框与光标保持（IME/草稿挂起 + blur 补刷 + 同上下文重建恢复选区 + 跨日隔离不串稿）
  await page.goto(`http://127.0.0.1:${port}/harness.html#/space?posture=review&date=2026-11-14&tab=daily`);
  await page.waitForSelector('.sp-rev-techo-guess .sp-rev-techo-fb-btn:nth-of-type(2)');
  await page.click('.sp-rev-techo-guess .sp-rev-techo-fb-btn:nth-of-type(2)');
  await page.fill('textarea.sp-rev-techo-textarea', '其实当时在查相位漂移');
  await page.evaluate(() => { const t = document.querySelector('textarea.sp-rev-techo-textarea'); t.focus(); t.setSelectionRange(2, 6); });
  emitSseBump();
  await page.waitForTimeout(450);
  const m1 = await page.evaluate(() => {
    const t = document.querySelector('textarea.sp-rev-techo-textarea');
    return { focused: document.activeElement === t, val: t.value, sel: [t.selectionStart, t.selectionEnd] };
  });
  assert.equal(m1.focused, true);
  assert.equal(m1.val, '其实当时在查相位漂移');
  assert.deepEqual(m1.sel, [2, 6]);
  // blur 后应自动补刷出挂起期间到达的最新 vN 账目，并保留未提交手账内容；但切日后不可串写到另一天
  const expectDailyVer = `定食 v${revVer}`;
  await page.evaluate(() => document.querySelector('textarea.sp-rev-techo-textarea').blur());
  await page.waitForFunction((v) => document.body.textContent.includes(v), expectDailyVer);
  assert.equal(await page.inputValue('textarea.sp-rev-techo-textarea'), '其实当时在查相位漂移');
  await page.click('[data-ribbon-date="2026-11-13"]');
  await page.waitForFunction(() => Boolean(document.querySelector('[data-sync-ctx="daily:2026-11-13"]')));
  assert.equal(await page.evaluate(() => document.querySelector('textarea.sp-rev-techo-textarea')?.value || ''), '');
  await page.click('[data-ribbon-date="2026-11-14"]');
  await page.waitForFunction(() => Boolean(document.querySelector('[data-sync-ctx="daily:2026-11-14"]')));

  // 2) CJK IME 组合态防打断 + 退出后自动补刷
  await page.click('#sp-rev-tab-audio');
  await page.waitForSelector('.sp-rev-transcript .sp-rev-turn');
  await page.click('.sp-rev-clean-bar .sp-rev-clean-toggles:last-child .sp-rev-clean-chip:first-child');
  await page.fill('input.sp-rev-note-input', '背景：');
  await page.evaluate(() => { const i = document.querySelector('input.sp-rev-note-input'); i.focus(); i.setSelectionRange(3, 3); window.__inp = i; });
  await cdp.send('Input.imeSetComposition', { text: 'しんごう', selectionStart: 3, selectionEnd: 3 });
  emitSseBump();
  await page.waitForTimeout(450);
  assert.equal(await page.evaluate(() => document.querySelector('input.sp-rev-note-input') === window.__inp), true);
  await cdp.send('Input.insertText', { text: '信号同期' });
  assert.equal(await page.inputValue('input.sp-rev-note-input'), '背景：信号同期');
  const expectVerAfterBlur = `v${revVer}`;
  await page.evaluate(() => document.querySelector('input.sp-rev-note-input').blur());
  await page.waitForFunction((v) => document.querySelector('.sp-rev-session-title')?.textContent?.includes(v), expectVerAfterBlur);

  // 3) 滚动位置与 <details> 展开态保持 + 4) <audio>/<video>/<iframe> 保活
  await page.click('.sp-rev-clean-bar .sp-rev-clean-toggles:last-child .sp-rev-clean-chip:first-child');
  await page.evaluate(async (wavUrl) => {
    const det = document.querySelector('details.sp-rev-noise-fold');
    det.open = true;
    document.querySelector('.sp-rev-transcript').scrollTop = 380;
    const box = document.createElement('div'); box.dataset.hkPreserveMedia = '1';
    const aud = document.createElement('audio'); aud.id = 'hk-probe-aud'; aud.src = wavUrl;
    const vid = document.createElement('video'); vid.id = 'hk-probe-vid'; vid.muted = true;
    const ifr = document.createElement('iframe'); ifr.id = 'hk-probe-ifr'; ifr.srcdoc = '<p>ok</p>';
    box.append(aud, vid, ifr);
    document.querySelector('.sp-rev-critique-pane').append(box);
    await aud.play();
    ifr.contentWindow.__tok = 'alive';
    window.__m = { aud, vid, ifr };
  }, `http://127.0.0.1:${port}/api/space/review/voices/clip`);
  await page.waitForTimeout(200);
  emitSseBump();
  const expectScrollVer = `v${revVer}`;
  await page.waitForFunction((v) => document.querySelector('.sp-rev-session-title')?.textContent?.includes(v), expectScrollVer);
  const m34 = await page.evaluate(() => ({
    scroll: document.querySelector('.sp-rev-transcript').scrollTop,
    detOpen: document.querySelector('details.sp-rev-noise-fold').open,
    audCount: document.querySelectorAll('#hk-probe-aud').length,
    audSame: document.getElementById('hk-probe-aud') === window.__m.aud && !window.__m.aud.paused,
    vidSame: document.getElementById('hk-probe-vid') === window.__m.vid,
    ifrOk: document.getElementById('hk-probe-ifr') === window.__m.ifr && window.__m.ifr.contentWindow.__tok === 'alive',
  }));
  assert.ok(Math.abs(m34.scroll - 380) <= 2);
  assert.equal(m34.detOpen, true);
  assert.equal(m34.audCount, 1);
  assert.equal(m34.audSame && m34.vidSame && m34.ifrOk, true);
  // 主动关闭 details 后刷新应保持 false（不弹回 true）
  await page.evaluate(() => { document.querySelector('details.sp-rev-noise-fold').open = false; });
  emitSseBump();
  const expectClosedVer = `v${revVer}`;
  await page.waitForFunction((v) => document.querySelector('.sp-rev-session-title')?.textContent?.includes(v), expectClosedVer);
  assert.equal(await page.evaluate(() => document.querySelector('details.sp-rev-noise-fold').open), false);

  // 5) 连续 5 次刷新零重复监听且非 Stale Closure
  apiCalls.length = 0;
  for (let k = 1; k <= 5; k++) { emitSseBump({ applied: k === 5 }); await page.waitForTimeout(260); }
  await page.waitForFunction(() => document.querySelector('[data-rev-action="prom:1"]')?.textContent?.includes('撤销'));
  await page.click('[data-rev-action="prom:1"]');
  await page.waitForTimeout(200);
  assert.equal(apiCalls.length, 1);
  assert.equal(apiCalls[0].path, '/api/space/review/undo-item');

  // 6) 跨日慢响应防乱序覆盖 + 切换场次后旧场次媒体必须退出 DOM（不串场残留）
  await page.click('[data-ribbon-date="2026-11-13"]');
  await page.waitForFunction(() => document.querySelector('.sp-rev-session-title')?.textContent?.includes('11月13日'));
  assert.equal(await page.evaluate(() => document.getElementById('hk-probe-aud')), null);
  await page.click('.sp-rev-session-title');
  delayOldMs = 500;
  emitSseBump();
  await page.waitForTimeout(220);
  await page.evaluate(() => document.querySelector('[data-ribbon-date="2026-11-14"]').click());
  await page.waitForTimeout(650);
  delayOldMs = 0;
  const pills = await page.evaluate(() => [...document.querySelectorAll('.sp-rev-session-pill .sp-rev-sp-title')].map((x) => x.textContent));
  assert.ok(pills[0]?.includes('研究室采样讨论'));

  // 7) 移动端 390x844 真实等待版本号刷新后保焦与零横向溢出 + 8) 子面板与跨页回退
  await page.setViewportSize({ width: 390, height: 844 });
  await page.focus('[data-audio-trends-btn="1"]');
  emitSseBump();
  const expectMobVer = `v${revVer}`;
  await page.waitForFunction((v) => document.querySelector('.sp-rev-session-title')?.textContent?.includes(v), expectMobVer);
  const m7 = await page.evaluate(() => ({
    overflow: Math.max(0, document.documentElement.scrollWidth - window.innerWidth),
    focused: document.activeElement?.getAttribute('data-audio-trends-btn') === '1',
  }));
  assert.equal(m7.overflow, 0);
  assert.equal(m7.focused, true);

  await page.click('[data-voice-entry="1"]');
  await page.waitForSelector('.sp-rev-voices');
  await page.click('.sp-rev-voices-back');
  await page.waitForSelector('.sp-rev-audio-split');

  // 9) 同上下文聚焦/选区恢复、主动关闭 details 保持（同时允许程序自动展开）与 data-media-key 复用
  const unitInBrowser = await page.evaluate(async () => {
    const { syncReviewPanel } = await import('/static/space/review-dom-sync.js');
    const host = document.createElement('div');
    document.body.append(host);
    const buildSplit = ({ autoOpen, knownOpen, val }) => {
      const split = document.createElement('div');
      split.className = 'sp-rev-audio-split';
      const left = document.createElement('div');
      left.className = 'sp-rev-critique-pane';
      const aud = document.createElement('audio');
      aud.dataset.mediaKey = 'clip-1';
      left.append(aud);
      const right = document.createElement('div');
      right.className = 'sp-rev-script-pane';
      const tx = document.createElement('div');
      tx.className = 'sp-rev-transcript';
      const detKnown = document.createElement('details');
      detKnown.dataset.detailsKey = 'known';
      detKnown.open = knownOpen;
      const detAuto = document.createElement('details');
      detAuto.dataset.detailsKey = 'auto';
      detAuto.open = autoOpen;
      const guess = document.createElement('div');
      guess.className = 'sp-rev-techo-guess';
      guess.dataset.techoTarget = 'k1';
      const ed = document.createElement('div');
      ed.className = 'sp-rev-techo-editor';
      const ta = document.createElement('textarea');
      ta.className = 'sp-rev-techo-textarea';
      ta.value = val;
      ed.append(ta);
      guess.append(ed);
      tx.append(detKnown, detAuto, guess);
      right.append(tx);
      split.append(left, right);
      return split;
    };
    syncReviewPanel(host, [buildSplit({ autoOpen: false, knownOpen: true, val: '旧文案' })], { contextKey: 'u:1' });
    const firstAud = host.querySelector('[data-media-key="clip-1"]');
    host.querySelector('details[data-details-key="known"]').open = false;
    const firstTa = host.querySelector('textarea.sp-rev-techo-textarea');
    firstTa.focus();
    firstTa.setSelectionRange(1, 3);
    syncReviewPanel(host, [buildSplit({ autoOpen: true, knownOpen: true, val: '旧文案' })], { contextKey: 'u:1' });
    const secondTa = host.querySelector('textarea.sp-rev-techo-textarea');
    const out = {
      audReused: host.querySelectorAll('[data-media-key="clip-1"]').length === 1 && host.querySelector('[data-media-key="clip-1"]') === firstAud,
      knownStaysClosed: host.querySelector('details[data-details-key="known"]').open === false,
      autoExpanded: host.querySelector('details[data-details-key="auto"]').open === true,
      taReplaced: secondTa !== firstTa,
      taFocused: document.activeElement === secondTa,
      sel: [secondTa.selectionStart, secondTa.selectionEnd],
    };
    host.remove();
    return out;
  });
  assert.deepEqual(unitInBrowser, {
    audReused: true,
    knownStaysClosed: true,
    autoExpanded: true,
    taReplaced: true,
    taFocused: true,
    sel: [1, 3],
  });
  assert.equal(errors.length, 0);
} finally {
  await browser.close();
  server.close();
}
