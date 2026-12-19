// Step 6.2：React 19 渐进式组件（Core Profile 分层画像 + 主动性度量）真实浏览器端到端行为验证。
// 覆盖：按需动态 import、private_editable/subjective_readonly 分区与只读隔离、新增/行内编辑/删除携带 expected_revision、
// HTTP 409 乐观锁冲突友好提示与一键刷新、主动性度量 7/14/30 天切换与低接话温和提示、conceal/dispose 严格 unmount。
// 用法：node tests/space_profile_insights_react_behavior.mjs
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
<title>Step 6.2 React Profile & Proactivity Harness</title>
<link rel="stylesheet" href="/static/space/space-growth.css">
<style>html,body{margin:0;background:#1c1916;color:#fffdf8}</style>
<div id="toast-host" popover="manual"></div>
<div id="host" class="hk-space-root" data-posture="growth"></div>
<script type="module">
  import { createGrowthView } from '/static/space/growth-view.js';
  const view = createGrowthView();
  document.getElementById('host').append(view.root);
  window.__growthView = view;
  await view.refresh();
  document.documentElement.dataset.ready = '1';
</script>`;

const TYPES = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
};

let profileItems = [
  {
    key: 'pref:reply_style',
    value: '先给结论再展开细节',
    category: 'preferences',
    source_layer: 'private_editable',
    source_table: 'butler_notes',
    editable: true,
    project: '沟通',
    by_user: true,
    revision: 1,
    write_token: '00000000-0000-4000-8000-000000000001',
    effective_at: '2026-10-01',
    observed_at: '2026-12-16T03:00:00+00:00',
    shareable_to_nenrin: true,
    share_project: '用户画像与偏好',
    synced_to_nenrin: false,
    nenrin_fact: null,
    nenrin_version: null,
  },
  {
    key: 'person:alice',
    value: '好友，喜欢手冲咖啡',
    category: 'other',
    source_layer: 'private_editable',
    source_table: 'butler_notes',
    editable: true,
    project: null,
    by_user: false,
    revision: 1,
    write_token: '00000000-0000-4000-8000-000000000002',
    effective_at: '2026-12-15T08:00:00+00:00',
    observed_at: '2026-12-15T08:00:00+00:00',
    shareable_to_nenrin: false,
    share_project: null,
    synced_to_nenrin: false,
    nenrin_fact: null,
    nenrin_version: null,
  },
];

let simulateConflictOnNextPut = false;
const recordedPutBodies = [];
const recordedDeleteRevs = [];
const recordedMetricsDays = [];

function buildProfileResponse() {
  const categories = { preferences: [], habits: [], style: [], rules: [], other: [] };
  for (const it of profileItems) categories[it.category].push(it);
  return {
    ok: true,
    schema_version: 1,
    categories,
    items: profileItems,
    subjective_layer: {
      source_layer: 'subjective_readonly',
      source_table: 'nijika_inner',
      editable: false,
      included: true,
      feel: [
        {
          id: 11,
          kind: 'feel',
          about: '',
          text: '今天状态挺轻松，午后阳光很好',
          source_layer: 'subjective_readonly',
          source_table: 'nijika_inner',
          editable: false,
          effective_at: '2026-12-16T04:00:00+00:00',
          observed_at: '2026-12-16T04:00:00+00:00',
        },
      ],
      views: [
        {
          id: 22,
          kind: 'view',
          about: '界面克制',
          text: '少框、留白、高信噪比最耐看',
          source_layer: 'subjective_readonly',
          source_table: 'nijika_inner',
          editable: false,
          effective_at: '2026-12-14T12:00:00+00:00',
          observed_at: '2026-12-14T12:00:00+00:00',
        },
      ],
      total: 2,
    },
    stats: {
      total_items: profileItems.length,
      user_authored: profileItems.filter((i) => i.by_user).length,
      shareable_count: profileItems.filter((i) => i.shareable_to_nenrin).length,
      subjective_count: 2,
      by_category: {
        preferences: categories.preferences.length,
        habits: categories.habits.length,
        style: categories.style.length,
        rules: categories.rules.length,
        other: categories.other.length,
      },
      generated_at: '2026-12-16T04:05:00+00:00',
    },
    total_items: profileItems.length,
    user_authored: profileItems.filter((i) => i.by_user).length,
    shareable_count: profileItems.filter((i) => i.shareable_to_nenrin).length,
    generated_at: '2026-12-16T04:05:00+00:00',
  };
}

function classify(key) {
  if (key.startsWith('pref:')) return 'preferences';
  if (key.startsWith('habit:')) return 'habits';
  if (key.startsWith('style:')) return 'style';
  if (key.startsWith('rule:') || key.startsWith('lesson:')) return 'rules';
  return 'other';
}

function readBody(req) {
  return new Promise((resolve) => {
    let raw = '';
    req.on('data', (c) => { raw += c; });
    req.on('end', () => {
      try { resolve(raw ? JSON.parse(raw) : {}); } catch { resolve({}); }
    });
  });
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (url.pathname === '/api/growth') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({
      sampled_at: '2026-12-16T04:00:00+00:00',
      outcomes: [{ key: 'reach', name: '接住', window: '近 7 天', n: 5, d: 8, ratio: 0.625, goals: null, note: '' }],
      marks: { recent: [], answer_hours: 48 },
      friction_open: [],
      evolutions: [],
    }));
    return;
  }
  if (url.pathname === '/api/profile/core' && req.method === 'GET') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(buildProfileResponse()));
    return;
  }
  if (url.pathname.startsWith('/api/profile/core/items/') && req.method === 'PUT') {
    const key = decodeURIComponent(url.pathname.slice('/api/profile/core/items/'.length));
    const body = await readBody(req);
    recordedPutBodies.push({ key, ...body });
    const existing = profileItems.find((i) => i.key === key);
    if (simulateConflictOnNextPut && existing) {
      simulateConflictOnNextPut = false;
      existing.revision = 5;
      existing.value = '其他设备已更新的最新偏好';
      res.writeHead(409, { 'content-type': 'application/json' });
      res.end(JSON.stringify({
        error: 'revision_conflict',
        key,
        expected_revision: body.expected_revision,
        actual_revision: 5,
        detail: `画像条目 ${key} 版本冲突（期望版本 ${body.expected_revision}，当前版本 5），请刷新后重试`,
      }));
      return;
    }
    if (existing) {
      existing.value = body.value;
      existing.revision += 1;
      existing.by_user = true;
      if (body.effective_at) existing.effective_at = body.effective_at;
      if (body.project !== undefined) existing.project = body.project;
      res.writeHead(200, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ ok: true, created: false, item: existing }));
      return;
    }
    const created = {
      key,
      value: body.value,
      category: classify(key),
      source_layer: 'private_editable',
      source_table: 'butler_notes',
      editable: true,
      project: body.project || null,
      by_user: true,
      revision: 1,
      write_token: '00000000-0000-4000-8000-000000000099',
      effective_at: body.effective_at || '2026-12-16T04:10:00+00:00',
      observed_at: '2026-12-16T04:10:00+00:00',
      shareable_to_nenrin: key.startsWith('pref:') || key.startsWith('habit:') || key.startsWith('style:'),
      share_project: (key.startsWith('pref:') || key.startsWith('habit:') || key.startsWith('style:')) ? '用户画像与偏好' : null,
      synced_to_nenrin: false,
      nenrin_fact: null,
      nenrin_version: null,
    };
    profileItems.unshift(created);
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ ok: true, created: true, item: created }));
    return;
  }
  if (url.pathname.startsWith('/api/profile/core/items/') && req.method === 'DELETE') {
    const key = decodeURIComponent(url.pathname.slice('/api/profile/core/items/'.length));
    const rev = Number(url.searchParams.get('expected_revision'));
    recordedDeleteRevs.push({ key, expected_revision: rev });
    const idx = profileItems.findIndex((i) => i.key === key);
    if (idx === -1) {
      res.writeHead(404, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ ok: false, deleted: false, error: 'not_found' }));
      return;
    }
    const prev = profileItems[idx];
    profileItems.splice(idx, 1);
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ ok: true, deleted: true, key, previous_revision: prev.revision }));
    return;
  }
  if (url.pathname === '/api/proactivity/metrics' && req.method === 'GET') {
    const days = Number(url.searchParams.get('days') || '14');
    recordedMetricsDays.push(days);
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({
      ok: true,
      days,
      window_start: '2026-12-02T00:00:00+00:00',
      window_end: '2026-12-16T04:00:00+00:00',
      totals: {
        candidates: 15,
        sent: 9,
        suppressed: 6,
        sent_tracked: 9,
        replied_2h: 3,
        replied_12h: 5,
        reply_rate_2h: 0.3333,
        reply_rate_12h: 0.5556,
        median_reply_seconds: 1500,
        median_reply_minutes: 25.0,
        suppressed_by_reason: { ops_split: 4, dedupe: 2 },
      },
      sources: [
        {
          source: 'calendar',
          candidates: 5,
          sent: 3,
          suppressed: 2,
          sent_tracked: 3,
          replied_2h: 2,
          replied_12h: 3,
          reply_rate_2h: 0.6667,
          reply_rate_12h: 1.0,
          median_reply_seconds: 900,
          median_reply_minutes: 15.0,
          suppressed_by_reason: { dedupe: 2 },
          flags: [],
        },
        {
          source: 'promo_feed',
          candidates: 10,
          sent: 6,
          suppressed: 4,
          sent_tracked: 6,
          replied_2h: 0,
          replied_12h: 0,
          reply_rate_2h: 0.0,
          reply_rate_12h: 0.0,
          median_reply_seconds: null,
          median_reply_minutes: null,
          suppressed_by_reason: { ops_split: 4 },
          flags: ['low_engagement_candidate'],
        },
      ],
      alerts: [
        {
          code: 'low_engagement_candidate',
          source: 'promo_feed',
          detail: '近 14 天发出 6 条但 12h 接话率 0.0%，可考虑降频或静音',
        },
      ],
    }));
    return;
  }
  if (url.pathname.startsWith('/static/')) {
    const rel = url.pathname.slice('/static/'.length);
    const file = path.resolve(STATIC, rel);
    if (file.startsWith(STATIC + path.sep) && fs.existsSync(file) && fs.statSync(file).isFile()) {
      res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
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
const errors = [];

try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e)));

  await page.goto(`http://127.0.0.1:${port}/harness.html`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.ready === '1', null, { timeout: 10000 });

  // 1) 初始状态：React 面板尚未挂载，成长页主内容正常显示
  assert.equal(await page.locator('.sp-pi-root').count(), 0);
  assert.match(await page.locator('.sp-growth-body').innerText(), /5 \/ 8/);

  // 2) 点击「分层画像」按需动态加载 React 19 组件
  await page.locator('[data-pi-toggle="profile"]').click();
  await page.locator('[data-pi-panel="profile"] [data-profile-key="pref:reply_style"]').waitFor({ timeout: 10000 });

  // 验证可编辑层展示可共享标签与双时态时间
  const prefRow = page.locator('[data-profile-key="pref:reply_style"]');
  assert.match(await prefRow.innerText(), /可共享年轮/);
  assert.match(await prefRow.innerText(), /生效 2026-10-01/);
  assert.match(await prefRow.innerText(), /v1/);

  // 验证私密条目仅本地
  const aliceRow = page.locator('[data-profile-key="person:alice"]');
  assert.match(await aliceRow.innerText(), /仅本地/);

  // 验证虹夏主观印象层只读隔离：展示 feel/view，但零编辑/删除按钮
  const subjSection = page.locator('[data-source-layer="subjective_readonly"]');
  assert.match(await subjSection.innerText(), /今天状态挺轻松/);
  assert.match(await subjSection.innerText(), /界面克制/);
  assert.equal(await subjSection.locator('button').count(), 0, '主观态只读层不得出现任何可操作按钮');

  // 3) 行内编辑并提交（携带 expected_revision=1）
  await prefRow.getByRole('button', { name: '编辑' }).click();
  await prefRow.locator('textarea').fill('直率简短、先给结论');
  await prefRow.getByRole('button', { name: /保存（校验 v1）/ }).click();
  await page.waitForFunction(() => (document.querySelector('[data-profile-key="pref:reply_style"]')?.textContent || '').includes('v2'));
  assert.equal(recordedPutBodies[0].key, 'pref:reply_style');
  assert.equal(recordedPutBodies[0].expected_revision, 1);

  // 4) 模拟 HTTP 409 版本冲突：友好提示 + 一键刷新最新状态
  simulateConflictOnNextPut = true;
  await prefRow.getByRole('button', { name: '编辑' }).click();
  await prefRow.locator('textarea').fill('过期终端的覆盖尝试');
  await prefRow.getByRole('button', { name: /保存（校验 v2）/ }).click();
  const conflictBox = page.locator('.sp-pi-notice.is-conflict');
  await conflictBox.waitFor({ timeout: 5000 });
  assert.match(await conflictBox.innerText(), /版本冲突（HTTP 409）/);
  assert.match(await conflictBox.innerText(), /v2.*v5/);

  await conflictBox.getByRole('button', { name: '刷新最新状态' }).click();
  await page.waitForFunction(() => (document.querySelector('[data-profile-key="pref:reply_style"]')?.textContent || '').includes('其他设备已更新的最新偏好'));
  assert.equal(await conflictBox.count(), 0);

  // 5) 新增并删除一条习惯项（验证 DELETE 携带 expected_revision）
  await page.getByRole('button', { name: '新增一条' }).click();
  await page.locator('.sp-pi-form input').first().fill('habit:morning_walk');
  await page.locator('.sp-pi-form textarea').fill('早上散步十五分钟');
  await page.getByRole('button', { name: '保存新条目' }).click();
  const walkRow = page.locator('[data-profile-key="habit:morning_walk"]');
  await walkRow.waitFor({ timeout: 5000 });
  await walkRow.getByRole('button', { name: '删除' }).click();
  await walkRow.getByRole('button', { name: '确认删除' }).click();
  await page.waitForFunction(() => !document.querySelector('[data-profile-key="habit:morning_walk"]'));
  assert.deepEqual(recordedDeleteRevs, [{ key: 'habit:morning_walk', expected_revision: 1 }]);

  // 6) 切换至「主动性度量」tab 并测试 7 / 14 / 30 天切换
  await page.getByRole('tab', { name: '主动性度量' }).click();
  const metricsPanel = page.locator('[data-pi-panel="proactivity"]');
  await metricsPanel.locator('[data-proactivity-source="promo_feed"]').waitFor({ timeout: 5000 });
  assert.match(await metricsPanel.innerText(), /55\.6%/);
  assert.match(await metricsPanel.innerText(), /运维分流 4/);
  assert.match(await metricsPanel.innerText(), /低接话候选/);
  await metricsPanel.getByRole('button', { name: '近 7 天' }).click();
  await page.waitForFunction(() => (document.querySelector('[data-pi-panel="proactivity"]')?.textContent || '').includes('近 7 天'));
  await metricsPanel.getByRole('button', { name: '近 30 天' }).click();
  await page.waitForFunction(() => (document.querySelector('[data-pi-panel="proactivity"]')?.textContent || '').includes('发出 / 拦截 · 近 30 天'));
  assert.ok(recordedMetricsDays.includes(14) && recordedMetricsDays.includes(7) && recordedMetricsDays.includes(30));

  // 7) conceal() 严格 unmount React root，零内存/DOM 残留
  await page.evaluate(() => window.__growthView.conceal());
  assert.equal(await page.locator('.sp-pi-root').count(), 0);
  assert.equal(await page.locator('.sp-pi-host').isHidden(), true);

  assert.deepEqual(errors, []);
  console.log('PROFILE_INSIGHTS_REACT_OK', {
    puts: recordedPutBodies.length,
    deletes: recordedDeleteRevs.length,
    daysChecked: recordedMetricsDays,
  });
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
