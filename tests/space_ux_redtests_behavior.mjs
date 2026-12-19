import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const PNG_1X1 = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=', 'base64');
const TYPES = { '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.png': 'image/png', '.svg': 'image/svg+xml' };

const HTML = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Wave4 UX 回归</title><link rel="stylesheet" href="/static/ui/tokens.css"><link rel="stylesheet" href="/static/ui/components.css"><link rel="stylesheet" href="/static/app.css"></head>
<body><div class="shell"><header class="top" id="top"></header><main class="page" id="page"><div id="toast-host" popover="manual"></div><div id="host"></div></main></div>
<script type="module">
  import spaceView from '/static/space/space-shell.js';
  try { await spaceView(document.getElementById('host')); document.documentElement.dataset.spaceReady = '1'; }
  catch (err) { document.documentElement.dataset.spaceError = String(err && (err.stack || err)); }
</script></body></html>`;

let failKvSet = false;
let drawings = [
  { id: 101, title: '试画 1', kind: 'atelier', url: '/static/art1.png', thumb_url: '/static/art1.png', created_at: '2026-12-04T08:00:00Z' },
  { id: 102, title: '试画 2', kind: 'atelier', url: '/static/art2.png', thumb_url: '/static/art2.png', created_at: '2026-12-04T09:00:00Z' },
];
let briefs = [{ id: 901, kind: '早报', title: '12月5日 早报', on_date: '2026-12-05', body: '- 回归验证', waiting: [], seen_at: null }];
const calEvents = [{ id: 501, title: '研究室组会', date: '2026-12-05', end_date: '2026-12-05', all_day: false, start_time: '14:00', end_time: '15:30', source_kind: 'local', source_label: '箱庭日程' }];
const deletedIds = [];

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/ux-harness.html') { res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' }); res.end(HTML); return; }
  if (url.pathname === '/static/art1.png' || url.pathname === '/static/art2.png' || url.pathname === '/api/gallery/static-thumb') {
    res.writeHead(200, { 'content-type': 'image/png' }); res.end(PNG_1X1); return;
  }
  const json = (obj, status = 200) => { res.writeHead(status, { 'content-type': 'application/json; charset=utf-8' }); res.end(JSON.stringify(obj)); };
  if (url.pathname === '/api/auth/me') return json({ authenticated: true, owner: true });
  if (url.pathname === '/api/briefs') return json({ ok: true, briefs });
  if (/^\/api\/briefs\/\d+\/seen$/.test(url.pathname) && req.method === 'POST') { briefs = []; return json({ ok: true }); }
  if (url.pathname === '/api/space/companion_pulse') return json({ ok: true, desk: {}, nijika_thoughts: [{ id: 1, title: '想法 1', view: '详情 1', to_say: '想说 1', question: '先聊？', created_at: '2026-12-05T07:50:00Z' }] });
  if (url.pathname === '/api/atelier/static-walls') return json({ paths: [] });
  if (url.pathname === '/api/atelier/results') return json({ images: url.searchParams.get('scope') === 'works' ? drawings : [], total: drawings.length, has_more: false });
  const delM = url.pathname.match(/^\/api\/atelier\/images\/(\d+)\/delete$/);
  if (delM && req.method === 'POST') { const id = Number(delM[1]); deletedIds.push(id); drawings = drawings.filter((d) => d.id !== id); return json({ ok: true }); }
  if (url.pathname === '/api/sanctuary/creations/todo-kit') {
    return json({ id: 1, slug: 'todo-kit', title: '今日待办', kind: 'mini_tool', widget_type: 'checklist', placement: 'library',
      widget_spec: { title: '今日待办', allow_add: true, items: [{ id: 't1', label: '核对确认框' }] }, version: 1, seen_at: '2026-12-05T07:00:00Z' });
  }
  if (url.pathname === '/api/sanctuary/creations') return json({ items: [{ id: 1, slug: 'todo-kit', title: '今日待办', kind: 'mini_tool', widget_type: 'checklist', placement: 'library', version: 1, seen_at: '2026-12-05T07:00:00Z' }] });
  if (url.pathname.includes('/kv')) {
    if (req.method === 'POST' || req.method === 'PUT') return failKvSet ? json({ detail: '保存失败' }, 500) : json({ ok: true });
    return json({ ok: true, value: '{}' });
  }
  if (url.pathname === '/api/space/calendar') {
    const today = '2026-12-05';
    return json({ month: '2026-12', year: 2026, today, selected_date: today,
      cells: Array.from({ length: 42 }, (_, i) => ({ date: `2026-12-${String((i % 31) + 1).padStart(2, '0')}`, day: (i % 31) + 1, in_month: i < 31, is_today: i === 4, events: i === 4 ? calEvents : [], markers: [] })),
      selected_detail: { date: today, weekday: '周六', events: calEvents, markers: [], expenses: [], traces: {} }, agenda_7d: [], undated_subscriptions: [], sync: { caldav: {}, google: { accounts: [] } } });
  }
  if (url.pathname.startsWith('/api/')) return json({ ok: true, items: [], drawings: [] });
  const rel = url.pathname.startsWith('/static/') ? path.resolve(STATIC, url.pathname.slice(8)) : null;
  if (!rel || (rel !== STATIC && !rel.startsWith(STATIC + path.sep))) { res.writeHead(404); res.end(); return; }
  fs.readFile(rel, (e, d) => { if (e) { res.writeHead(404); res.end(); return; } res.writeHead(200, { 'content-type': TYPES[path.extname(rel)] || 'application/octet-stream' }); res.end(d); });
});

await new Promise((r) => server.listen(0, '127.0.0.1', r));
const port = server.address().port;
const browser = await launchChromium();
const errors = [];

try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  // The fixtures describe December 5 JST; keep their morning digest fresh without freezing timers.
  await page.clock.setFixedTime(new Date('2026-12-05T09:00:00+09:00'));
  page.on('pageerror', (e) => errors.push(String(e)));
  page.on('dialog', (d) => { errors.push(`NATIVE DIALOG: ${d.message()}`); void d.dismiss(); });

  await page.goto(`http://127.0.0.1:${port}/ux-harness.html#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady, null, { timeout: 15000 });
  await page.waitForSelector('dialog.sp-brief-dialog[open]', { timeout: 8000 });
  await page.locator('.sp-brief-link', { hasText: '稍后再看' }).click();
  await page.waitForSelector('.sp-brief-pill', { timeout: 5000 });
  await page.locator('.sp-brief-pill').click();
  await page.waitForSelector('dialog.sp-brief-dialog[open]', { timeout: 5000 });
  await page.locator('.sp-brief-primary').click();
  await page.waitForFunction(() => !document.querySelector('dialog.sp-brief-dialog'), null, { timeout: 5000 });

  await page.evaluate(() => window.__hkSpaceShell.switchPosture('gallery', { wallpaperPicker: true }));
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'gallery', null, { timeout: 15000 });
  await page.getByRole('tab', { name: '全部', exact: true }).click();
  assert.equal(await page.evaluate(() => getComputedStyle(document.querySelector('#top')).display), 'none');
  assert.equal(await page.evaluate(() => getComputedStyle(document.querySelector('.sp-gal-viewer')).display), 'none');
  await page.waitForSelector('.sp-wall-card', { timeout: 5000 });
  // 校验右键第二张卡弹出确认后按 Escape 焦点精准回到第二张卡（不回退第一张）
  await page.locator('.sp-wall-card').nth(1).click({ button: 'right' });
  await page.locator('.sp-gal-menu button', { hasText: '永久删除' }).click();
  await page.waitForSelector('dialog.ui-alert[open]', { timeout: 5000 });
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.ui-alert'), null, { timeout: 5000 });
  assert.equal(await page.evaluate(() => document.activeElement === document.querySelectorAll('.sp-wall-card')[1]), true);

  await page.locator('.sp-wall-card').first().click();
  await page.waitForSelector('.sp-gal-viewer:not([hidden])', { timeout: 5000 });
  await page.locator('.sp-gal-viewer .gx-del').click();
  await page.waitForSelector('dialog.ui-alert[open]', { timeout: 5000 });
  assert.equal(await page.evaluate(() => document.querySelector('.sp-gal-viewer .gx-del')?.getAttribute('aria-busy')), 'true');
  await page.evaluate(() => document.querySelector('.sp-gal-viewer .gx-del')?.click());
  assert.equal(await page.locator('dialog.ui-alert').count(), 1);
  assert.equal(await page.evaluate(() => document.activeElement?.className), 'btn quiet');
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.ui-alert'), null, { timeout: 5000 });
  assert.equal(await page.evaluate(() => !document.querySelector('.sp-gal-viewer')?.hidden), true);
  assert.equal(await page.evaluate(() => document.activeElement?.className), 'gx-icon gx-del');

  await page.locator('.sp-gal-viewer .gx-del').click();
  await page.waitForSelector('dialog.ui-alert[open]', { timeout: 5000 });
  await page.locator('dialog.ui-alert .btn.danger').click();
  await page.waitForFunction(() => !document.querySelector('dialog.ui-alert'), null, { timeout: 5000 });
  await page.waitForFunction(() => document.querySelectorAll('.sp-wall-card').length === 1, null, { timeout: 5000 });
  assert.deepEqual(deletedIds, [101]);

  // 2026-12-17 自留地展示页退役后，旧深链 #/space/sanctuary?slug=todo-kit 回退台面并以弹层保留交互小组件及其失败回滚能力
  await page.goto(`http://127.0.0.1:${port}/ux-harness.html#/space/sanctuary?slug=todo-kit`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk', null, { timeout: 15000 });
  await page.waitForSelector('dialog.hk-artifact-dialog[open] .sp-kit-add-input', { timeout: 10000 });
  await page.locator('.sp-kit-add-input').fill('新待办');
  await page.locator('.sp-kit-add-input').press('Enter');
  assert.equal(await page.evaluate(() => document.activeElement?.className), 'sp-kit-add-input');
  assert.equal(await page.locator('.sp-kit-row').count(), 2);

  failKvSet = true;
  await page.locator('.sp-kit-row input[type="checkbox"]').first().click();
  await page.waitForFunction(() => document.querySelector('.sp-kit-row input[type="checkbox"]')?.checked === false, null, { timeout: 3000 });
  // 连续快速点击同一复选框且两次都失败，回滚后仍应严格等于已提交权威值 false（不可反向卡在 true）
  const firstCb = page.locator('.sp-kit-row input[type="checkbox"]').first();
  await Promise.all([firstCb.click(), firstCb.click()]);
  await page.waitForFunction(() => document.querySelector('.sp-kit-row input[type="checkbox"]')?.checked === false, null, { timeout: 4000 });
  assert.ok((await page.locator('#toast-host').textContent()).includes('没存上'));
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.hk-artifact-dialog[open]'), null, { timeout: 5000 });

  await page.goto(`http://127.0.0.1:${port}/ux-harness.html#/space/calendar`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'calendar', null, { timeout: 15000 });
  await page.locator('.sp-cal-action-btn.is-primary').click();
  await page.waitForSelector('dialog.sp-cal-dialog[open]', { timeout: 5000 });
  await page.locator('dialog.sp-cal-dialog .sp-cal-input[type="text"]').first().fill('   ');
  await page.locator('dialog.sp-cal-dialog button[type="submit"]').click();
  assert.ok((await page.locator('#toast-host').textContent()).includes('请先写日程标题'));
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-cal-dialog'), null, { timeout: 5000 });

  await page.locator('.sp-cal-ev-btn').first().click();
  await page.waitForSelector('dialog.sp-cal-dialog[open]', { timeout: 5000 });
  await page.locator('dialog.sp-cal-dialog .sp-cal-danger-btn').click();
  assert.equal((await page.locator('dialog.sp-cal-dialog .sp-cal-danger-btn').textContent()).trim(), '确认删除');
  await page.locator('dialog.sp-cal-dialog .sp-cal-input[type="text"]').first().fill('改动标题');
  assert.equal((await page.locator('dialog.sp-cal-dialog .sp-cal-danger-btn').textContent()).trim(), '删除');

  const mpage = await browser.newPage({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  mpage.on('pageerror', (e) => errors.push(`mobile: ${e}`));
  for (const hash of ['#/space/growth', '#/space/calendar']) {
    const want = hash.split('/').pop();
    await mpage.goto(`http://127.0.0.1:${port}/ux-harness.html${hash}`, { waitUntil: 'domcontentloaded' });
    await mpage.waitForFunction((p) => document.querySelector('.hk-space-root')?.dataset.posture === p, want, { timeout: 15000 });
    assert.equal(await mpage.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true, hash);
  }
  const navAfterW = await mpage.evaluate(() => parseFloat(getComputedStyle(document.querySelector('.sp-cal-nav-btn'), '::after').width));
  assert.ok(navAfterW >= 44, `手机端日历翻页触控热区应 >= 44px，实测 ${navAfterW}`);

  assert.deepEqual(errors, []);
  console.log('space_ux_redtests_behavior OK');
} finally {
  await browser.close();
  server.close();
}
