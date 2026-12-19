// 新空间「看数」的页面：显示的要和实际的一样（2026-11-15 后端审查，docs/backend-standard.md 规范 1）。
// 不用演示数据，真的把外壳画出来，接口由这里的假服务给：
//   1. 机器药丸：读数过期的带时间、淡显示、不亮绿灯；一个读数都没有写「读不到」；虹夏不在线但电脑开着照实写。
//   2. 这份数是什么时候的写在标题行；页面开着每 60 秒重取，页面不可见时不取、回来补取，切回看板时旧了就重取。
//   3. 接口读不到：看板写「读不到」，不画 ¥0；之前读到过的那份照旧显示并写明没读到新的。
//   4. 台面读不到写「台面读不到」，不是「台面是空的」；底册读不到不写「完好保存」；卡带没存上返回失败。
// 用法：node tests/space_observatory_honest_behavior.mjs
//   SPACE_OBS_SHOTS=<目录> 时把「样本过期」「读不到」两种情况各存一张 1440 宽的图。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOTS = process.env.SPACE_OBS_SHOTS || '';

const HTML = `<!doctype html>
<meta charset="utf-8">
<title>看数的页面</title>
<style>html,body{margin:0;background:#1c1916}</style>
<div id="host"></div>
<div id="toast-host" popover="manual" class="toast-pop" aria-live="polite"></div>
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

const TYPES = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
  '.png': 'image/png',
  '.woff2': 'font/woff2',
};

// 假服务这一刻的状态：测试直接改这几个值
const T0 = Date.parse('2026-11-15T03:00:00Z');   // 东京 12:00
const state = { now: T0, snapshot: 'ok', desk: 'ok', sheet: 'ok', stage: 'ok', snapshotCalls: 0 };
const iso = (ms) => new Date(ms).toISOString();

function curve(endMs, n, cpu, mem, extra = {}) {
  return Array.from({ length: n }, (_, i) => {
    const at = endMs - (n - 1 - i) * 5 * 60000;
    const d = new Date(at + 9 * 3600000);
    return { at: iso(at), hm: `${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}`,
      cpu_pct: cpu + (i % 3), mem_pct: mem, ...extra };
  });
}

// 和后端 _build_fleet_telemetry 给的形状一样：MacBook 两小时前合盖，macbook 的样本停在那时；
// Mac mini 一个读数都没有；OCI 有 Beszel 的新鲜读数；Windows 主机开着，但 WSL 里的桥没有心跳。
function snapshotPayload() {
  const fresh = state.now - 2 * 60000;
  const old = state.now - 125 * 60000;
  const home = curve(fresh, 6, 12, 55, { vram_pct: 71 });
  const oci = curve(state.now - 40000, 6, 6, 40);
  const mac = curve(old, 6, 3, 59);
  mac[mac.length - 1].cpu_pct = 4;
  return {
    ok: true,
    generated_at: iso(state.now),
    today: '2026-11-15',
    personal_finance: { month_spent: 84600, month_spent_by_currency: { JPY: 84600 }, budget_total: 160000, budget_by_currency: { JPY: 160000 },
      budget_remaining: 75400, daily_series: [], categories: [] },
    mercari_studio: {},
    books: {},
    rhythm_telemetry: {},
    projects_momentum: [{ id: 'project:箱庭', slug: '箱庭', name: '箱庭', milestone: '看数的页面带上采样时间', series: [0, 0, 1, 0, 2, 1, 3], status_label: '近7日有推进', activity_label: '7日 7 次改动' }],
    fleet_telemetry: {
      nodes: [
        { id: 'wsl-nijika', sample_key: 'home', name: '虹夏书房（WSL）', role: '唯一对话与策展主脑', spec_summary: 'Ryzen 7 7700X · RTX 5070 Ti · 31 GB',
          online: false, status_label: '电脑开着 · 她不在线', reading_note: '电脑开着 · 她不在线', stale: false, age_label: '',
          sampled_at: home.at(-1).at, latest: home.at(-1), samples: home },
        { id: 'oci', sample_key: 'oci', name: '云端中枢（OCI）', role: '数据库与静音护盾网关', spec_summary: 'aarch64 4核 · 22 GB',
          online: true, status_label: '在线', reading_note: '', stale: false, age_label: '',
          sampled_at: oci.at(-1).at, latest: oci.at(-1), samples: oci },
        { id: 'macbook', sample_key: 'macbook', name: '随身工坊（MacBook）', role: '多编码手与实时预览台', spec_summary: 'Apple M4 · 16 GB',
          online: false, status_label: '2 小时前的读数', reading_note: '2 小时前', stale: true, age_label: '2 小时前',
          sampled_at: mac.at(-1).at, latest: mac.at(-1), samples: mac },
        { id: 'macmini', sample_key: 'macmini', name: '家庭网关（Mac mini）', role: '模型配额巡检与音乐库', spec_summary: 'Apple M4 · 16 GB',
          online: false, status_label: '读不到', reading_note: '', stale: true, age_label: '', sampled_at: null, latest: null, samples: [] },
      ],
      hands: [
        { id: 'quota:1', name: 'Claude · ni…@example.com · 5 小时', quota_label: '剩余 78%', has_ratio: true, remaining_pct: 78, usage_pct: 22, tone: 'ok', healthy: true, outdated: false },
        { id: 'quota:2', name: 'Codex (GPT) · ni…@example.com · 每周', quota_label: '剩余 34%', has_ratio: true, remaining_pct: 34, usage_pct: 66, tone: 'ok', healthy: true, outdated: false },
      ],
      quota_sync: { ok: true, label: '和 HG 同步 · 3 分钟前' },
      shield_today: { muted: 6, archived: 2 },
    },
  };
}

function json(res, code, body) {
  res.writeHead(code, { 'content-type': 'application/json; charset=utf-8' });
  res.end(JSON.stringify(body));
}

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (url.pathname === '/api/observatory/snapshot') {
    state.snapshotCalls += 1;
    // 500 带明确的错误：前端不按「网关重启」重试，当场算读不到
    return state.snapshot === 'ok' ? json(res, 200, snapshotPayload()) : json(res, 500, { error: 'boom' });
  }
  if (url.pathname === '/api/space/desk') {
    return state.desk === 'ok' ? json(res, 200, { version: 1, manifest: {} }) : json(res, 500, { error: 'boom' });
  }
  if (url.pathname === '/api/cellar/sheet') return json(res, 500, { error: 'boom' });
  if (url.pathname === '/api/space/stage' && req.method === 'POST') {
    return state.stage === 'ok' ? json(res, 200, { ok: true }) : json(res, 500, { error: 'boom' });
  }
  // 台面读不到时，原来的回落会去问这几个接口，拿到东西就拼成一份看起来正常的台面：这里故意给它们真数据
  if (url.pathname === '/api/today') return json(res, 200, { waiting: [{ id: 9, title: '回落不该把这条摆出来' }], waiting_today: [{ id: 9, title: '回落不该把这条摆出来' }] });
  if (url.pathname === '/api/resources') return json(res, 200, { machines: [{ id: 'x', name: '回落机器' }], devices: [{ id: 'x', name: '回落机器' }] });
  if (url.pathname === '/api/quotas') return json(res, 200, { items: [], quotas: [{ name: '回落额度', used_pct: 10 }] });
  if (url.pathname.startsWith('/api/')) return json(res, 404, { error: 'not_found' });
  let file = null;
  if (url.pathname.startsWith('/static/')) {
    const f = path.resolve(STATIC, url.pathname.slice('/static/'.length));
    if (f.startsWith(STATIC + path.sep)) file = f;
  }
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

async function open(hash, setup) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  if (setup) await setup(page);
  await page.clock.install({ time: new Date(state.now) });   // 页面里的时钟和假服务的 state.now 对齐，之后一起往前拨
  await page.goto(`http://127.0.0.1:${port}/harness.html${hash}`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  const bootError = await page.evaluate(() => document.documentElement.dataset.spaceError || '');
  assert.equal(bootError, '', bootError);
  await page.waitForFunction(() => Boolean(document.querySelector('link[data-hk-space-css]')?.sheet), null, { timeout: 10000 });
  // 页面起来以后把时钟停住，之后只由下面的 advance 往前拨：真实时间不再推着定时器走，取了几次是确定的
  state.now += 30000;
  await page.clock.pauseAt(new Date(state.now));
  return page;
}
// 时间往前拨：页面的定时器跟着走，假服务的「现在」也跟着走
// 拨之前先让页面用真实时间把上一次重取的回包处理完：服务端数到第 N 次请求时，页面可能还没处理完那次回包（还占着「正在取」），
// 这时拨过下一次，那次重取会被跳过，少取一次（2026-11-16 负载高时「应取 6 次实际 5 次」）
async function advance(page, ms) {
  await new Promise((r) => setTimeout(r, 200));
  state.now += ms;
  await page.clock.fastForward(ms);
}
const pills = (page) => page.evaluate(() => Object.fromEntries([...document.querySelectorAll('.sp-node-pill')].map((p) => [p.dataset.nodeId, {
  text: p.querySelector('small')?.textContent || '',
  stale: p.classList.contains('is-stale'),
  dotOn: p.querySelector('.sp-node-dot')?.classList.contains('is-on') || false,
  title: p.getAttribute('title') || '',
}])));
const asOf = (page) => page.evaluate(() => document.querySelector('.sp-obs-asof')?.textContent || '');
const stageText = (page) => page.evaluate(() => document.querySelector('.sp-stage-main')?.textContent || '');
const waitCalls = async (page, n) => {
  for (let i = 0; i < 100 && state.snapshotCalls < n; i++) await new Promise((r) => setTimeout(r, 30));
  assert.equal(state.snapshotCalls, n, `快照接口应被取了 ${n} 次，实际 ${state.snapshotCalls} 次`);
};
// 第一次重取：60 秒的定时器是页面启动时装上的，启动花的是真实时间（负载高时超过 1 秒），
// 所以它不一定正好在开页后 60 秒响。先拨到开页后 61 秒，还没取就一秒一秒往前拨，最多拨到 90 秒。
// 停在刚响过的那一秒，后面每拨 60 秒正好跨过下一次。（2026-11-16：原来固定拨 31 秒，三次挂一次）
const advanceToFirstRefresh = async (page, n) => {
  const got = async () => {
    for (let i = 0; i < 10 && state.snapshotCalls < n; i++) await new Promise((r) => setTimeout(r, 30));
    return state.snapshotCalls >= n;
  };
  await advance(page, 31000);
  for (let s = 0; s < 30 && !(await got()); s++) await advance(page, 1000);
  await waitCalls(page, n);
};
const waitAsOf = (page, text) => page.waitForFunction((t) => document.querySelector('.sp-obs-asof')?.textContent === t, text, { timeout: 8000 });
if (SHOTS) fs.mkdirSync(SHOTS, { recursive: true });

try {
  // ---------- 1. 机器药丸：过期带时间、读不到写读不到 ----------
  let page = await open('#/space/fleet');
  await page.waitForSelector('.sp-node-pill');
  let p = await pills(page);
  assert.equal(p.macbook.text, '2 小时前 · CPU 4% · 内存 59%', '过期的读数要带上是多久以前的');
  assert.equal(p.macbook.stale, true, '过期的那行小字要淡显示');
  assert.equal(p.macbook.dotOn, false, '只有旧样本的机器不亮绿灯');
  assert.equal(p.macmini.text, 'Apple M4 · 16 GB · 读不到', '一个读数都没有就写读不到');
  assert.equal(p.macmini.dotOn, false);
  assert.equal(p.oci.dotOn, true);
  assert.equal(p.oci.stale, false);
  assert.ok(/^CPU \d+% · 内存 40%$/.test(p.oci.text), p.oci.text);
  assert.ok(p['wsl-nijika'].text.startsWith('电脑开着 · 她不在线 · CPU '), p['wsl-nijika'].text);
  assert.equal(p['wsl-nijika'].dotOn, false, 'Windows 开着但桥不在线：虹夏书房不亮绿灯');
  assert.equal(p['wsl-nijika'].stale, false);
  assert.equal(await asOf(page), '刚刚更新');
  assert.ok((await stageText(page)).includes('今日静音收起 6 条'), '静音按东京自然日今日统计，与台面同口径');
  assert.ok(!(await stageText(page)).includes('近 24 小时静音'));
  assert.equal(state.snapshotCalls, 1);
  if (SHOTS) {
    await page.locator('[data-node-id="macbook"]').click();   // 选中过期的那台：波动图的读数旁也写明是多久以前的
    assert.ok((await page.locator('.sp-mchart-readout').textContent()).includes('2 小时前的读数'));
    await page.screenshot({ path: path.join(SHOTS, 'fleet-stale-1440.png') });
  }

  // ---------- 2. 页面开着：每 60 秒重取；重取没成功，手里那份照旧显示并写明 ----------
  await advanceToFirstRefresh(page, 2);   // 时钟停在开页后 30 秒：往前拨到第一次重取
  await waitAsOf(page, '刚刚更新');

  state.snapshot = 'fail';
  await advance(page, 60000);
  await waitCalls(page, 3);
  await waitAsOf(page, '1 分钟前更新 · 刚才没读到新的');
  assert.equal((await pills(page)).macbook.text, '2 小时前 · CPU 4% · 内存 59%', '之前读到的那份照旧显示');
  // 一直读不到：那份旧数最多再摆 5 分钟，之后就是读不到（不让很久以前的绿灯一直亮着）
  for (let n = 4; n <= 7; n++) {
    await advance(page, 60000);
    await waitCalls(page, n);
  }
  await page.waitForSelector('.sp-obs-unavailable');
  assert.equal(await page.locator('.sp-node-pill').count(), 0);
  state.snapshot = 'ok';
  await advance(page, 60000);
  await waitCalls(page, 8);
  await page.waitForSelector('.sp-node-pill');
  await waitAsOf(page, '刚刚更新');
  state.snapshotCalls = 3;   // 下面接着按次数核对

  // 页面不可见时不取；回到可见时补取一次
  await page.evaluate(() => { Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true }); });
  await advance(page, 180000);
  assert.equal(state.snapshotCalls, 3, '页面不可见时不重取');
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await waitCalls(page, 4);
  await waitAsOf(page, '刚刚更新');

  // 不在看数的页面时不取；切回来时手里的数超过 60 秒就重取，没超过就不取
  await page.keyboard.press('1');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');
  await advance(page, 150000);
  assert.equal(state.snapshotCalls, 4, '不在看数的页面时不重取');
  await page.keyboard.press('6');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.board === 'projects');
  await waitCalls(page, 5);
  await page.waitForFunction(() => (document.querySelector('.sp-projects-card .sp-card-caption')?.textContent || '').endsWith('刚刚更新'));
  await page.locator('[data-posture-tab="fleet"]').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.board === 'fleet');
  await page.keyboard.press('5');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.board === 'economy');
  assert.equal(await page.locator('.sp-econ-head .sp-obs-asof').textContent(), '刚刚更新');
  assert.equal(state.snapshotCalls, 5, '刚取过的数，切看板不用再取');

  // ---------- 4a. 底册读不到：照实写，不写「完好保存」 ----------
  await page.locator('[data-posture-tab="fleet"]').click();
  await page.waitForSelector('.sp-mchart-sheet-btn');
  await page.locator('.sp-mchart-sheet-btn').click();
  await page.waitForFunction(() => (document.querySelector('dialog[open]')?.textContent || '').includes('读不到'));
  const sheetText = await page.locator('dialog[open]').textContent();
  assert.ok(sheetText.includes('这份原件读不到，稍后再试。'), sheetText);
  assert.ok(!/完好保存|实时调取|索引标识/.test(sheetText), sheetText);
  await page.keyboard.press('Escape');

  // ---------- 4b. 卡带没存上：返回失败，不返回成功 ----------
  // （卡带栏和锁定按钮现在没挂在页面上，点不到；直接调接口那一层。调用处拿到失败会提示「没存上」。）
  state.stage = 'fail';
  const saved = await page.evaluate(async () => {
    const m = await import('/static/space/space-api.js');
    return m.updateStageCartridge('lock', 'dawn');
  });
  assert.equal(saved.ok, false, JSON.stringify(saved));
  assert.equal(saved.local_only, undefined);
  state.stage = 'ok';
  const savedOk = await page.evaluate(async () => (await import('/static/space/space-api.js')).updateStageCartridge('lock', 'dawn'));
  assert.equal(savedOk.ok, true);
  await page.close();

  // ---------- 3. 一开始就读不到：看板写读不到，不画 ¥0 和空列表 ----------
  state.snapshot = 'fail';
  state.snapshotCalls = 0;
  page = await open('#/space/fleet');
  await page.waitForSelector('.sp-obs-unavailable');
  assert.equal(await page.locator('.sp-obs-unavailable').textContent(), '读不到，稍后再试');
  assert.equal(await page.locator('.sp-node-pill').count(), 0, '读不到时不画机器（原来的回落会画出一台「回落机器」）');
  assert.ok(!(await stageText(page)).includes('回落'));
  if (SHOTS) await page.screenshot({ path: path.join(SHOTS, 'fleet-unavailable-1440.png') });
  for (const key of ['5', '6']) {
    await page.keyboard.press(key);
    await page.waitForFunction((k) => document.querySelector('.hk-space-root')?.dataset.board === (k === '5' ? 'economy' : 'projects'), key);
    const text = await stageText(page);
    assert.ok(text.includes('读不到，稍后再试'), text);
    assert.ok(!/¥\s*0|暂无波动|尚未登记项目/.test(text), `读不到时不能画成零或空：${text}`);
  }
  // 手动重试取得的数必须也成为 shell 的最近有效快照。
  state.snapshot = 'ok';
  await page.locator('[data-posture-tab="fleet"]').click();
  await page.locator('.sp-obs-posture').getByRole('button',{name:'重试',exact:true}).press('Enter');
  await page.waitForSelector('.sp-node-pill');
  assert.equal((await pills(page)).macbook.text, '2 小时前 · CPU 4% · 内存 59%');
  const seen = state.snapshotCalls;
  state.snapshot = 'fail';
  await advanceToFirstRefresh(page, seen+1);
  await page.waitForFunction(()=>document.querySelector('.sp-obs-asof')?.textContent?.includes('刚才没读到新的'));
  assert.equal((await pills(page)).macbook.text, '2 小时前 · CPU 4% · 内存 59%','a temporary automatic failure keeps the snapshot fetched by hand');
  await page.close();

  // ---------- 4c. 台面读不到：不是「台面是空的」 ----------
  state.desk = 'fail';
  page = await open('#/space');
  await page.waitForSelector('.sp-desk-unavailable');
  const deskText = await stageText(page);
  assert.ok(deskText.includes('台面读不到，稍后再试'), deskText);
  assert.ok(!/台面是空的|现在没有等你定的事|回落不该把这条摆出来/.test(deskText), deskText);
  if (SHOTS) await page.screenshot({ path: path.join(SHOTS, 'desk-unavailable-1440.png') });
  await page.close();

  // 切换任务、核对零额度，再带着选择开草稿；不发出真实委托。
  state.snapshot = 'ok';
  const models = [{ id: 'grok-4.7', name: 'Grok 4.7' }];
  const grok = { id: 'grok', name: 'Grok', channel: '工坊', ready: true, remaining: 84,
    models, accounts: [], sessions: [], reviews: [], suggested_work: '调研' };
  let launches = 0;
  let loads = 0;
  page = await open('#/space/fleet', p => p.route('**/api/ai-resources', route => {
    loads++;
    return route.fulfill({ json: {
      online: true, sampled_at: iso(state.now), rows: [grok, { ...grok, id: 'codex', name: 'Codex', remaining: 0 }],
      subscriptions: [{ provider: 'codex', name: '个人', windows: [
        { window: 'five_hour', remaining: 100, unit: '%', source: 'hg' },
        { window: 'weekly', remaining: 0, unit: '%', source: 'hg' },
      ] }],
      suggestions: { 调研: { id: 'grok', model: models[0].id }, 排障: null },
    } });
  }));
  await page.route('**/api/t3/overview', route => route.fulfill({ json: {
    ok: true, reachable: true, configured: true, environment: { id: 'kettu-studio' },
    kettu_online: true, kettu_agents: [{ ...grok, status: 'ready' }], threads: [], projects: [], peers: [],
  } }));
  await page.route('**/api/t3/threads/start', route => { launches++; return route.abort(); });
  const btn = name => page.getByRole('button', { name, exact: true });
  const tab = name => page.locator('.sp-fleet-tabs').getByRole('tab', { name, exact: true });
  assert.equal(await tab('机器').getAttribute('aria-selected'), 'true');
  assert.equal(loads, 0, '查看机器时不请求 AI 资源');
  await tab('机器').press('ArrowRight');
  assert.equal(await tab('AI 助手').getAttribute('aria-selected'), 'true');
  assert.equal(await page.locator('.sp-node-grid').isVisible(), false);
  await btn('准备委托').waitFor({ state: 'visible' });
  assert.equal(await page.getByRole('dialog').count(), 0);
  await tab('订阅额度').click();
  assert.equal(await btn('准备委托').count(), 0);
  await page.locator('.sp-fleet-hg summary').click();
  assert.equal(await page.locator('.sp-hand-list').isVisible(), true);
  const personal = page.locator('.air-subs summary').filter({ hasText: 'Codex' });
  assert.match(await personal.innerText(), /HG[\s\S]*100%[\s\S]*本周\s*0%/);
  await personal.click();
  await tab('机器').click();
  await page.locator('[data-node-id="macbook"]').click();
  await tab('订阅额度').click();
  assert.equal(loads, 1, '切换机器不重取订阅、不丢掉展开的明细');
  assert.ok(await page.locator('.air-subs details[open]').count());
  assert.equal(await page.getByText('0%', { exact: true }).last().isVisible(), true);
  await tab('AI 助手').click();
  await btn('排障').click();
  assert.equal(await btn('准备委托').count(), 0);
  await page.getByRole('button', { name: /Codex.*额度已尽/ }).click();
  assert.equal(await btn('准备委托').count(), 0);
  await btn('全部助手').click();
  await btn('调研').click();
  await btn('准备委托').click();
  assert.equal(await page.getByLabel('选择 Agent').inputValue({ timeout: 5000 }), 'grok');
  assert.equal(await page.getByLabel('选择模型').inputValue(), models[0].id);
  assert.equal(launches, 0);
  await page.close();

  console.log('ok');
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
