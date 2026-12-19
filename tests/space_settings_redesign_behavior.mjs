// 设置重写 + 机器页运维搬迁真浏览器回归（桌面 1440×900 & 手机 390×844）
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOTS = process.env.SETTINGS_REDESIGN_SHOTS || '';

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>箱庭设置重写回归</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<style>html,body{margin:0;background:#141210}</style>
<div id="toast-host" popover="manual" class="toast-pop"></div>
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

const TYPES = { '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.webp': 'image/webp', '.png': 'image/png', '.woff2': 'font/woff2' };
const now = Date.now();
const ago = (m) => new Date(now - m * 60000).toISOString();
const hitLog = [];

const notes30 = Array.from({ length: 30 }, (_, i) => ({
  key: i === 25 ? 'user:coffee-target' : `obs:item-${i + 1}`,
  body: i === 25 ? '早上喝浅烘手冲咖啡，晚上不碰咖啡因' : `第 ${i + 1} 条观察记录：保持节奏稳定、重要信息先给结论再展开细节。`,
  by_user: i % 5 === 0,
  updated_at: ago((i + 1) * 90),
}));

const sources28 = [
  { key: 'visits', label: '到访地点（日々 Hibi）', state: 'stale', latest_at: ago(60 * 50), cadence: '日々 Hibi 推过来', how: '日々 Hibi 推过来' },
  ...Array.from({ length: 27 }, (_, i) => ({
    key: `src_${i + 1}`,
    label: ['邮箱', '日历', '电脑在用什么', '手机在用什么', '身体数据', '饭耳足迹', '录音和转写', '日记', '账本'][i] || `数据源 ${i + 1}`,
    state: 'ok',
    latest_at: ago((i + 1) * 5),
    cadence: '后台自动同步',
  })),
];

const accounts8 = [
  { email: 'user@example.com', provider: 'Gmail', kind: 'gmail', primary: true, can_send: true, can_modify: true, calendar: true, needs_reauth: true, last_sync: ago(300), messages: 265, last_error: 'Token expired' },
  { email: 'user@example.com', provider: 'Gmail', kind: 'gmail', primary: false, can_send: true, can_modify: false, calendar: true, needs_reauth: false, last_sync: ago(2), messages: 416 },
  { email: 'user@example.com', provider: 'Gmail', kind: 'gmail', primary: false, can_send: true, can_modify: true, calendar: true, needs_reauth: false, last_sync: ago(2), messages: 116 },
  { email: 'user@example.com', provider: 'Gmail', kind: 'gmail', primary: false, can_send: true, can_modify: true, calendar: true, needs_reauth: false, last_sync: ago(2), messages: 558 },
  { email: 'user@example.com', provider: 'Gmail', kind: 'gmail', primary: false, can_send: true, can_modify: false, calendar: true, needs_reauth: false, last_sync: ago(2), messages: 32 },
  { email: 'user@example.com', provider: 'QQ 邮箱', kind: 'imap', primary: false, can_send: true, can_modify: false, calendar: false, needs_reauth: false, last_sync: ago(2), messages: 413 },
  { email: 'liudemo_user98@example.com', provider: 'iCloud 邮件', kind: 'imap', primary: false, can_send: true, can_modify: false, calendar: false, needs_reauth: false, last_sync: ago(2), messages: 403 },
  { email: 'wo0yun@163.com', provider: '163 邮箱', kind: 'imap', primary: false, can_send: true, can_modify: false, calendar: false, needs_reauth: false, last_sync: ago(2), messages: 49 },
];

const keys15 = Array.from({ length: 15 }, (_, i) => ({
  id: i + 1,
  name: i === 0 ? 'nijika-home-brain' : i === 1 ? 'alice' : `device-sync-${i}`,
  scopes: i === 0 ? ['read', 'sealed', 'mail'] : ['read', 'write', 'sealed'],
  note: i === 0 ? '家里常驻 Hermes 受控主脑钥匙，负责同步对话与查询私密域' : `第 ${i + 1} 把自动化同步钥匙用途说明`,
  created_at: ago(60 * 24 * (i + 1)),
  revoked_at: null,
}));

const mockApi = {
  '/api/butler/config': {
    config: { kind: 'openai', base_url: 'https://service.example.com/v1', has_key: true, key_tail: '8755', model_deep: 'gpt-6.2-sol', model_fast: '', model_chat: 'gpt-6-sol', model_image: 'gpt-image-2.6', enabled: true, ready: true },
    prefs: { schedule: true, tell_morning: true, daily_tokens: null },
    loop: true,
    schedule_plan: [{ label: '早报', when: '08:00' }, { label: '周回顾', when: '周日 20:00' }],
  },
  '/api/butler/models': { models: ['gpt-6-sol', 'gpt-6.2-sol', 'claude-opus-5', 'gpt-image-2.6'] },
  '/api/butler/ops': {
    ready: true,
    sampled_at: ago(1),
    missed: [],
    jobs: {
      ok: false,
      stale: ['voice'],
      failed: ['hg_quota'],
      waiting: [],
      mail_reauth: 0,
      jobs: [
        { name: 'voice', label: '声纹与异步转写', trigger: 'timer', schedule: '每 2 分钟', state: 'stale', age: 7200, age_label: '2 小时前', stale_after: 960, deep: true, error: '' },
        { name: 'hg_quota', label: 'HG 额度同步', trigger: 'push', schedule: '每 5 分钟推一次', state: 'failed', age: 180, age_label: '3 分钟前', stale_after: 1200, deep: false, error: 'HG 登录态已过期' },
        { name: 'backup', label: '每夜备份', trigger: 'timer', schedule: '每天 04:50', state: 'ok', age: 1800, age_label: '30 分钟前', stale_after: 93600, deep: true, error: '' },
        { name: 'review-auto', label: '复盘自动整理与剖析', trigger: 'timer', schedule: '每 5 分钟', state: 'ok', age: 120, age_label: '2 分钟前', stale_after: 2100, deep: true, error: '' },
        { name: 'channel', label: '中台卡片通道', trigger: 'loop', schedule: '常驻', state: 'off', age: null, age_label: '', stale_after: 450, deep: true, error: '' },
      ],
    },
    usage: {
      daily_tokens: null,
      scope_note: '含收信抽取、复盘、起标题等箱庭这边每一次调模型；不含虹夏在家里那台机器上的对话（她那边不经箱庭的模型网关记账）',
      today: { tokens: 6300000, runs: 1016, by_job: { song_art: { tokens: 5300000, runs: 800 } } },
      week: { tokens: 38000000, runs: 4967, by_job: { song_art: { tokens: 19000000, runs: 1798 }, asr_clean: { tokens: 13000000, runs: 1051 }, ask: { tokens: 1400000, runs: 120 }, morning: { tokens: 320000, runs: 7 } } },
    },
    runs: [
      { id: 1, job: 'ask', status: 'done', started_at: ago(8), model: 'hermes-nijika', steps: 6, tokens_in: 130000, tokens_out: 7816, answer: '已整理完今日重点。' },
      { id: 2, job: 'follow_up', status: 'done', started_at: ago(20), model: 'hermes-nijika', steps: 2, tokens_in: 18000, tokens_out: 900, answer: '' },
    ],
  },
  '/api/routines': {
    mine: [{ id: 1, title: '有值得说的就来找他聊一句', times: ['11:00', '16:00', '21:30'], weekdays: [], when: '每天 11:00、16:00、21:30', enabled: true, last_run_at: ago(180) }],
    builtin: [
      { job: 'day_close', label: '收这一天', when: '00:30', enabled: true },
      { job: 'morning', label: '早报', when: '08:00', enabled: true },
      { job: 'desk', label: '摆台面', when: '08:40、14:00、19:30', enabled: true },
    ],
  },
  '/api/understanding': {
    identity: [
      { id: 971, version: 1, text: '回答语言：始终用中文回答。', evidence_date: '2026-10-31', correctable: true },
      { id: 975, version: 2, text: '视觉偏好：干净的日系动画风格，大色块，留白充足。', evidence_date: '2026-10-31', correctable: true },
    ],
    feedback: { 待办: { suggested: 18, accepted: 12, rejected: 4, accept_rate: 0.75, done: 5, undone: 0, low: false } },
  },
  '/api/butler/notes': { notes: notes30 },
  '/api/attention/rules': {
    rules: [
      { id: 1, kind: 'mute', sender_domain: 'github.com', keyword: 'workflow|actions', note: 'CI 自动通知静音', active: true, shadow: false },
      { id: 2, kind: 'allow', sender_domain: 'example.com', note: '学校来信强制放行', active: true, shadow: false },
    ],
  },
  '/api/mail': {
    client_id: 'cid.apps.googleusercontent.com', has_secret: true, redirect_uri: 'https://hakoniwa.example.com/api/connect/gmail/callback',
    accounts: accounts8, imap_providers: [{ id: 'qq', label: 'QQ 邮箱', how: '去 QQ 邮箱拿授权码' }],
    messages: { done: 3500, skip: 33, new: 0, failed: 0 }, charges: 606,
  },
  '/api/connect/gphotos': { connected: true, walls_migrated: 282 },
  '/api/sources': { sources: sources28 },
  '/api/quotas/keys': {
    sources: [
      { source: 'openrouter', label: 'OpenRouter', needs_key: true, has_key: false, where: 'openrouter.ai', run: null },
      { source: 'deepseek', label: 'DeepSeek', needs_key: true, has_key: false, where: 'platform.deepseek.com', run: null },
      { source: 'moonshot', label: 'Moonshot (Kimi)', needs_key: true, has_key: false, where: 'platform.moonshot.cn', run: null },
    ],
  },
  '/api/auth/passkeys': {
    you: 'passkey:Mac',
    passkeys: [
      { id: 1, name: 'Mac · Chrome', this_device: false, stale: true, created_at: ago(60 * 24 * 17), last_used_at: null, sessions: 1 },
      { id: 2, name: 'Mac · Chrome', this_device: true, stale: false, created_at: ago(60 * 24 * 16), last_used_at: ago(60 * 90), sessions: 4 },
      { id: 3, name: 'Android · Chrome', this_device: false, stale: false, created_at: ago(60 * 24 * 13), last_used_at: null, sessions: 1 },
    ],
  },
  '/api/keys': { keys: keys15, audit: [{ at: ago(5), actor: 'key:alice', action: 'mail_search', ok: true }] },
  '/api/backfill': {
    sources: [
      { source: 'butler_run', docs: 0, kinds: {}, rows: {} },
      { source: 'flomo', docs: 165, kinds: { excerpt: 165 }, first: '2022-07-15', last: '2026-08-14', rows: { excerpts: 165 } },
      { source: 'obsidian', docs: 82, kinds: { diary: 28, note: 48 }, first: '2022-05-05', last: '2026-07-17', rows: { journal: 30, people: 10 } },
    ],
  },
};

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/hk-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    hitLog.push(`${req.method} ${url.pathname}`);
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify(mockApi[url.pathname] || {}));
    return;
  }
  if (url.pathname.startsWith('/static/')) {
    const file = path.resolve(STATIC, url.pathname.slice('/static/'.length));
    if (file.startsWith(STATIC + path.sep) && fs.existsSync(file)) {
      res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
      res.end(fs.readFileSync(file));
      return;
    }
  }
  res.writeHead(404); res.end();
});

if (SHOTS) fs.mkdirSync(SHOTS, { recursive: true });
await new Promise((r) => server.listen(0, '127.0.0.1', r));
const port = server.address().port;
const browser = await launchChromium();

try {
  // 1. 桌面端完整验证
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e)));
  await page.addInitScript(() => {
    localStorage.setItem('hk.space.shortcuts.v1', JSON.stringify({ 'global.chat': 'c', 'posture.desk': 'h' }));
    sessionStorage.removeItem('hk-tab-space-settings');
  });
  await page.goto(`http://127.0.0.1:${port}/hk-harness.html?fixture=1#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');

  hitLog.length = 0;
  await page.locator('.sp-settings-link').click();
  await page.waitForSelector('dialog.sp-settings[open]', { timeout: 10000 });
  await page.waitForTimeout(200);

  // 严格 7 分页（含角色）+ 打开「通用」零重接口请求 + 无假深浅色与空更多
  const tabLabels = await page.locator('dialog.sp-settings .subtabs > button').allTextContents();
  assert.deepEqual(tabLabels, ['通用', '模型与定时', '角色', '理解与规则', '数据与连接', '快捷键', '设备与安全']);
  assert.equal(hitLog.filter((h) => h.includes('/api/butler') || h.includes('/api/mail') || h.includes('/api/sources') || h.includes('/api/understanding') || h.includes('/api/auth/passkeys')).length, 0, `打开通用分页不应提前发重请求: ${JSON.stringify(hitLog)}`);
  const genText = await page.locator('dialog.sp-settings .subtab-panel:not([hidden])').textContent();
  assert.ok(!genText.includes('深浅色'), '深浅色假开关应已删除');
  const activeTag = await page.evaluate(() => document.activeElement?.tagName);
  assert.equal(activeTag, 'DIALOG', '打开弹窗初始焦点不应落在关闭按钮上');
  if (SHOTS) await page.screenshot({ path: path.join(SHOTS, 'desktop-01-general.png') });

  // Tab 2: 模型与定时（只调 GET /api/butler/config，不调 /api/butler；定时开关全是 42px ui-switch；时间框不截断）
  hitLog.length = 0;
  await page.locator('dialog.sp-settings .subtabs > button', { hasText: '模型与定时' }).click();
  await page.waitForSelector('dialog.sp-settings input[name="model_chat"]', { timeout: 5000 });
  await page.waitForSelector('dialog.sp-settings .sp-rt-row', { timeout: 5000 });
  assert.ok(hitLog.includes('GET /api/butler/config'), '应走轻量 /api/butler/config');
  assert.ok(!hitLog.includes('GET /api/butler'), '不应再拉 500KB /api/butler');
  const swWidths = await page.evaluate(() => [...document.querySelectorAll('dialog.sp-settings .sp-rt input[role="switch"]')].map((el) => Math.round(el.getBoundingClientRect().width)));
  assert.ok(swWidths.length === 4 && swWidths.every((w) => w >= 38), `定时任务开关未应用 ui-switch: ${JSON.stringify(swWidths)}`);
  const timeFit = await page.evaluate(() => {
    const inp = document.querySelector('dialog.sp-settings .sp-rt-times');
    return inp ? { scrollW: inp.scrollWidth, clientW: inp.clientWidth, val: inp.value } : null;
  });
  assert.ok(timeFit && timeFit.scrollW <= timeFit.clientW + 2, `时间输入框被裁断: ${JSON.stringify(timeFit)}`);
  if (SHOTS) await page.screenshot({ path: path.join(SHOTS, 'desktop-02-models.png') });

  // Tab 3: 理解与规则（30 条笔记默认只显示 8 条，搜索瞬间筛出目标）
  await page.locator('dialog.sp-settings .subtabs > button', { hasText: '理解与规则' }).click();
  const activePanel = () => page.locator('dialog.sp-settings .subtab-panel:not([hidden])');
  await activePanel().locator('.sp-set-search').waitFor({ timeout: 5000 });
  const notesSec = activePanel().locator('.sp-set-sec', { has: page.locator('.sp-set-search') });
  const initialNotes = await notesSec.locator('.sp-set-item').count();
  assert.equal(initialNotes, 8, '30 条观察笔记默认应折叠成前 8 条');
  if (SHOTS) await page.screenshot({ path: path.join(SHOTS, 'desktop-03-understanding.png') });
  await activePanel().locator('.sp-set-search').fill('手冲咖啡');
  assert.equal(await notesSec.locator('.sp-set-item').count(), 1);

  // Tab 4: 数据与连接（8 邮箱不折行 + 28 数据源折叠 + 不复读 + 额度采集折叠）
  await page.locator('dialog.sp-settings .subtabs > button', { hasText: '数据与连接' }).click();
  await activePanel().locator('.sp-src-row').first().waitFor({ timeout: 5000 });
  const srcRows = await activePanel().locator('.sp-src-row').count();
  assert.equal(srcRows, 7, '28 数据源默认应展示 1 异常 + 6 正常共 7 条');
  const firstSrcText = await activePanel().locator('.sp-src-row').first().textContent();
  assert.ok(!firstSrcText.includes('怎么接：日々 Hibi 推过来'), `数据源不应复读: ${firstSrcText}`);
  const quotaFolded = await activePanel().locator('details.sp-set-fold', { hasText: '模型 API 余额采集 Key' }).evaluate((d) => !d.open);
  assert.equal(quotaFolded, true, '额度采集默认应折叠');
  if (SHOTS) await page.screenshot({ path: path.join(SHOTS, 'desktop-04-connections.png') });

  // Tab 5: 快捷键（已改键位 C/H 与未改键位 0/Esc 右边缘对齐误差 <= 1px）
  await page.locator('dialog.sp-settings .subtabs > button', { hasText: '快捷键' }).click();
  await page.waitForTimeout(120);
  const rights = await page.evaluate(() => [...document.querySelectorAll('dialog.sp-settings .sp-hk-row .sp-hk-chord')].slice(0, 8).map((n) => Math.round(n.getBoundingClientRect().right)));
  const maxDrift = Math.max(...rights) - Math.min(...rights);
  assert.ok(maxDrift <= 1, `已改快捷键键帽未右对齐: ${JSON.stringify(rights)}`);
  if (SHOTS) await page.screenshot({ path: path.join(SHOTS, 'desktop-05-shortcuts.png') });

  // Tab 6: 设备与安全（15 把 Key 完整渲染且精准计数）
  await page.locator('dialog.sp-settings .subtabs > button', { hasText: '设备与安全' }).click();
  const keysSec = activePanel().locator('.sp-set-sec', { hasText: 'API Key' });
  await keysSec.locator('.sp-set-row').first().waitFor({ timeout: 5000 });
  const keyBadge = await keysSec.locator('.sp-set-count').textContent();
  assert.equal(keyBadge.trim(), '15 把有效');
  if (SHOTS) await page.screenshot({ path: path.join(SHOTS, 'desktop-06-security.png') });

  // 关闭设置，从启动台进入「机器」页验证「运行与维护」模块
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-settings[open]'), null, { timeout: 5000 });
  await page.locator('.sp-more-nav-btn').click();
  await page.locator('[data-launch="fleet"]').click();
  await page.getByRole('tab', { name: '维护', exact: true }).click();
  await page.waitForSelector('.sp-fleet-ops-card .sp-fops-kpi-val', { timeout: 10000 });
  const opsText = await page.locator('.sp-fleet-ops-card').textContent();
  assert.ok(opsText.includes('6.3M') && opsText.includes('38M') && opsText.includes('早报') && opsText.includes('自动跟进') && opsText.includes('历史数据回填'));
  assert.ok(opsText.includes('更新于'), `运行与维护卡片应显示采样时间: ${opsText}`);
  assert.ok(opsText.includes('周期任务') && opsText.includes('1 项停了 · 1 项没采到') && opsText.includes('声纹与异步转写') && opsText.includes('上次 2 小时前'), `周期任务异常状态应自动展开可见: ${opsText}`);
  assert.ok(opsText.includes('HG 额度同步') && opsText.includes('没采到') && opsText.includes('3 分钟前那次没采到') && opsText.includes('HG 登录态已过期'), `HG 推来失败应在周期任务中照实展示原因: ${opsText}`);
  assert.ok(opsText.includes('1016 次调用') && opsText.includes('4967 次调用') && opsText.includes('不含虹夏'), `模型用量应按次调用并展示 scope_note: ${opsText}`);
  const jobsFoldOpen = await page.locator('.sp-fleet-ops-card details.sp-fops-fold', { hasText: '周期任务' }).evaluate((d) => d.open);
  assert.equal(jobsFoldOpen, true, '存在停摆任务时周期任务折叠区应默认展开');
  assert.ok(!opsText.includes('butler_run'), '历史回填空壳脏来源应已过滤');
  assert.ok(!/\bnull\b/.test(opsText), `机器页运维区不应渲染字面 null: ${opsText}`);
  if (SHOTS) {
    await page.locator('.sp-fleet-ops-card').scrollIntoViewIfNeeded();
    await page.waitForTimeout(150);
    await page.screenshot({ path: path.join(SHOTS, 'desktop-07-fleet-ops.png') });
  }
  await page.close();

  // 2. 手机窄屏 390×844 验证（6 分页 3×2 网格，零横向溢出）
  const mob = await browser.newPage({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce' });
  mob.on('pageerror', (e) => errors.push(String(e)));
  await mob.addInitScript(() => sessionStorage.removeItem('hk-tab-space-settings'));
  await mob.goto(`http://127.0.0.1:${port}/hk-harness.html?fixture=1#/space`, { waitUntil: 'domcontentloaded' });
  await mob.waitForFunction(() => document.documentElement.dataset.spaceReady, null, { timeout: 20000 });
  await mob.locator('.sp-settings-link').click();
  await mob.waitForSelector('dialog.sp-settings[open]', { timeout: 10000 });
  await mob.waitForTimeout(200);
  const mobTabs = await mob.evaluate(() => {
    const dlg = document.querySelector('dialog.sp-settings');
    const sub = document.querySelector('dialog.sp-settings .subtabs');
    return {
      scrollW: sub.scrollWidth,
      clientW: sub.clientWidth,
      dlgW: Math.round(dlg.getBoundingClientRect().width),
      subW: Math.round(sub.getBoundingClientRect().width),
      count: sub.querySelectorAll('button').length,
    };
  });
  assert.ok(mobTabs.count === 7 && mobTabs.scrollW <= mobTabs.clientW + 1, `手机分页出现横向滚动或溢出: ${JSON.stringify(mobTabs)}`);
  assert.ok(Math.abs(mobTabs.dlgW - mobTabs.subW) <= 2, `手机分页栏应铺满弹层整宽: ${JSON.stringify(mobTabs)}`);
  if (SHOTS) {
    await mob.screenshot({ path: path.join(SHOTS, 'mobile-01-general.png') });
    await mob.locator('dialog.sp-settings .subtabs > button', { hasText: '模型与定时' }).click();
    await mob.waitForSelector('dialog.sp-settings .sp-rt-row', { timeout: 5000 });
    await mob.waitForTimeout(200);
    await mob.screenshot({ path: path.join(SHOTS, 'mobile-02-models.png') });
    await mob.locator('dialog.sp-settings .subtabs > button', { hasText: '数据与连接' }).click();
    await mob.waitForSelector('dialog.sp-settings .sp-src-row', { timeout: 5000 });
    await mob.waitForTimeout(200);
    await mob.screenshot({ path: path.join(SHOTS, 'mobile-04-connections.png') });
  }
  await mob.close();

  // 3. 模型异常感知与网关下线实时对账验证（不破坏前两条健康场景断言）
  mockApi['/api/butler/config'] = {
    ...mockApi['/api/butler/config'],
    config: { ...mockApi['/api/butler/config'].config, model_fast: 'gemini-3.8-flash-high' },
    faults: [{ key: 'insight', label: '思考层', fails: 4, last_error: 'unknown provider for model gemini-3.8-flash-high', open: true }],
    insight: { enabled: true, env_managed: true, in_sync: false, drifted: ['抽取模型'], runtime: { extract: 'gcp-gemini-3.8-flash', reflect: 'gpt-6.2-sol', refresh: 'gpt-6.2-sol' } },
  };
  const warnPage = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  warnPage.on('pageerror', (e) => errors.push(String(e)));
  await warnPage.addInitScript(() => sessionStorage.setItem('hk-tab-space-settings', 'models'));
  await warnPage.goto(`http://127.0.0.1:${port}/hk-harness.html?fixture=1#/space`, { waitUntil: 'domcontentloaded' });
  await warnPage.waitForFunction(() => document.documentElement.dataset.spaceReady, null, { timeout: 20000 });
  await warnPage.locator('.sp-settings-link').click();
  await warnPage.waitForSelector('dialog.sp-settings .sp-set-alerts:not([hidden])', { timeout: 5000 });
  await warnPage.waitForSelector('dialog.sp-settings .sp-set-field-warn:not([hidden])', { timeout: 5000 });
  const badgeText = await warnPage.locator('dialog.sp-settings .sp-set-badge').textContent();
  assert.equal(badgeText.trim(), '存在异常', '有故障/下线模型时不应再亮「已就绪」');
  const alertText = await warnPage.locator('dialog.sp-settings .sp-set-alerts').textContent();
  assert.ok(alertText.includes('思考层') && alertText.includes('思考层未同步') && alertText.includes('模型已下线'), `异常提示缺失: ${alertText}`);
  const fieldWarnText = await warnPage.locator('dialog.sp-settings .sp-set-field-warn:not([hidden])').textContent();
  assert.ok(fieldWarnText.includes('gemini-3.8-flash-high'), `下线字段提示缺失: ${fieldWarnText}`);
  if (SHOTS) await warnPage.screenshot({ path: path.join(SHOTS, 'desktop-08-models-alert.png') });
  // 清空下线模型后字段警告实时消失
  await warnPage.locator('dialog.sp-settings input[name="model_fast"]').fill('');
  await warnPage.waitForFunction(() => document.querySelectorAll('dialog.sp-settings .sp-set-field-warn:not([hidden])').length === 0, null, { timeout: 3000 });
  await warnPage.close();

  // 4. HG 槽位托管只读展示 + 跳转链接验证
  mockApi['/api/butler/config'] = {
    ...mockApi['/api/butler/config'],
    config: {
      ...mockApi['/api/butler/config'].config,
      model_chat: 'slot/hakoniwa-chat',
      model_deep: 'slot/hakoniwa-deep',
      model_fast: 'slot/hakoniwa-fast',
      model_image: 'slot/hakoniwa-image',
      model_review: 'slot/hakoniwa-review',
      model_song_art: 'slot/hakoniwa-song-art',
    },
    faults: [],
    insight: { enabled: true, env_managed: true, in_sync: true, drifted: [] },
    hg_slots: {
      'slot/hakoniwa-chat': { id: 'slot/hakoniwa-chat', model: 'claude-sonnet-5-5', fallbacks: ['grok-4.7'] },
      'slot/hakoniwa-deep': { id: 'slot/hakoniwa-deep', model: 'grok-4.7', fallbacks: ['claude-sonnet-5-5'] },
      'slot/hakoniwa-fast': { id: 'slot/hakoniwa-fast', model: 'grok-4.7', fallbacks: [] },
      'slot/hakoniwa-image': { id: 'slot/hakoniwa-image', model: 'gpt-image-2.6', fallbacks: [] },
      'slot/hakoniwa-review': { id: 'slot/hakoniwa-review', model: 'grok-4.7', fallbacks: ['claude-sonnet-5-5'] },
      'slot/hakoniwa-song-art': { id: 'slot/hakoniwa-song-art', model: 'claude-sonnet-5-5', fallbacks: ['gpt-6.3-astra'] },
    },
    hg_console_url: 'https://gateway.example.com/#slots',
  };
  mockApi['/api/butler/models'] = { models: ['slot/hakoniwa-chat', 'slot/hakoniwa-deep', 'slot/hakoniwa-fast', 'slot/hakoniwa-image', 'slot/hakoniwa-review', 'slot/hakoniwa-song-art'] };
  const hgPage = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  hgPage.on('pageerror', (e) => errors.push(String(e)));
  await hgPage.addInitScript(() => sessionStorage.setItem('hk-tab-space-settings', 'models'));
  await hgPage.goto(`http://127.0.0.1:${port}/hk-harness.html?fixture=1#/space`, { waitUntil: 'domcontentloaded' });
  await hgPage.waitForFunction(() => document.documentElement.dataset.spaceReady, null, { timeout: 20000 });
  await hgPage.locator('.sp-settings-link').click();
  await hgPage.waitForSelector('dialog.sp-settings .sp-set-hg-slots', { timeout: 5000 });
  const hgText = await hgPage.locator('dialog.sp-settings .sp-set-hg-slots').textContent();
  assert.ok(hgText.includes('已由 HG 统一托管') && hgText.includes('claude-sonnet-5-5') && hgText.includes('slot/hakoniwa-chat'), `HG 托管展示缺失: ${hgText}`);
  assert.ok(hgText.includes('录音清洗与整理') && hgText.includes('slot/hakoniwa-review') && hgText.includes('曲绘分镜') && hgText.includes('slot/hakoniwa-song-art'), `HG 托管未统一收编 6 槽位: ${hgText}`);
  assert.equal(await hgPage.locator('dialog.sp-settings .sp-set-form > .sp-set-grid-2').count(), 0, 'HG 托管模式下外部不应再残留孤立模型输入框');
  const hgHref = await hgPage.locator('dialog.sp-settings .sp-set-hg-head a').getAttribute('href');
  assert.equal(hgHref, 'https://gateway.example.com/#slots');
  await hgPage.close();

  // 4b. 三合一槽位（model_chat / model_deep / model_fast 均绑 slot/hakoniwa-chat）应合并为单行展示
  mockApi['/api/butler/config'] = {
    ...mockApi['/api/butler/config'],
    config: {
      ...mockApi['/api/butler/config'].config,
      model_chat: 'slot/hakoniwa-chat',
      model_deep: 'slot/hakoniwa-chat',
      model_fast: 'slot/hakoniwa-chat',
      model_image: 'slot/hakoniwa-image',
      model_review: 'slot/hakoniwa-review',
      model_song_art: 'slot/hakoniwa-song-art',
    },
    hg_slots: {
      'slot/hakoniwa-chat': { id: 'slot/hakoniwa-chat', model: 'gpt-6.2-sol', fallbacks: ['claude-sonnet-5-5', 'grok-4.7'] },
      'slot/hakoniwa-image': { id: 'slot/hakoniwa-image', model: 'gpt-image-2.6', fallbacks: [] },
      'slot/hakoniwa-review': { id: 'slot/hakoniwa-review', model: 'grok-4.7', fallbacks: [] },
      'slot/hakoniwa-song-art': { id: 'slot/hakoniwa-song-art', model: 'claude-sonnet-5-5', fallbacks: [] },
    },
  };
  const mergedPage = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  mergedPage.on('pageerror', (e) => errors.push(String(e)));
  await mergedPage.addInitScript(() => sessionStorage.setItem('hk-tab-space-settings', 'models'));
  await mergedPage.goto(`http://127.0.0.1:${port}/hk-harness.html?fixture=1#/space`, { waitUntil: 'domcontentloaded' });
  await mergedPage.waitForFunction(() => document.documentElement.dataset.spaceReady, null, { timeout: 20000 });
  await mergedPage.locator('.sp-settings-link').click();
  await mergedPage.waitForSelector('dialog.sp-settings .sp-set-hg-slots', { timeout: 5000 });
  const mergedText = await mergedPage.locator('dialog.sp-settings .sp-set-hg-slots').textContent();
  assert.ok(mergedText.includes('主对话 / 深想 / 快任务（三合一）') && mergedText.includes('gpt-6.2-sol'), `三合一展示异常: ${mergedText}`);
  assert.equal(await mergedPage.locator('dialog.sp-settings .sp-set-hg-row').count(), 4, '三合一后应只展示 4 行槽位（三合一 + 生图 + 录音 + 曲绘）');
  await mergedPage.close();

  // 5. 设置深链与 Gmail OAuth 回调：直达指定分页 + 回调提示 + 不掉回空白台面
  const deepPage = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  deepPage.on('pageerror', (e) => errors.push(String(e)));
  await deepPage.addInitScript(() => sessionStorage.removeItem('hk-tab-space-settings'));
  await deepPage.goto(`http://127.0.0.1:${port}/hk-harness.html?fixture=1#/space/settings?mail=ok`, { waitUntil: 'domcontentloaded' });
  await deepPage.waitForSelector('dialog.sp-settings[open]', { timeout: 10000 });
  assert.equal(await deepPage.locator('dialog.sp-settings button[data-tab="connections"]').getAttribute('aria-selected'), 'true', 'Gmail OAuth 回调应自动打开「数据与连接」分页');
  const toastText = await deepPage.locator('#toast-host').textContent();
  assert.ok(toastText.includes('Gmail 已连接'), `Gmail OAuth 回调应弹出连接成功提示: ${toastText}`);
  await deepPage.keyboard.press('Escape');
  await deepPage.waitForFunction(() => !document.querySelector('dialog.sp-settings[open]'), null, { timeout: 5000 });
  await deepPage.evaluate(() => { location.hash = '#/space/fleet'; });
  await deepPage.waitForSelector('.sp-fleet-tabs', { timeout: 10000 });
  await deepPage.evaluate(() => { location.hash = '#/settings?tab=models'; });
  await deepPage.waitForSelector('dialog.sp-settings[open]', { timeout: 5000 });
  assert.equal(await deepPage.locator('dialog.sp-settings button[data-tab="models"]').getAttribute('aria-selected'), 'true', '在机器页跳 #/settings?tab=models 应切到模型分页');
  assert.equal(await deepPage.evaluate(() => location.hash), '#/space/fleet', '打开设置弹层应保留原页面不退回台面');
  await deepPage.close();

  assert.deepEqual(errors, [], `页面报错: ${JSON.stringify(errors)}`);
  console.log('ok settings redesign behavior');
} finally {
  await browser.close();
  server.close();
}
