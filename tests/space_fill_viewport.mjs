// 新空间各页占满顶栏以下的整页（2026-11-13）。
// 设计说明：「这些页面都没有占整页 还是让它们都能够占整页 然后舒展开来就好了」。
// 用夹具数据把外壳画出来，在两档桌面尺寸下量容器的盒子：宽度贴着舞台内边距，高度贴着顶栏下沿到舞台底。
// 用法：node tests/space_fill_viewport.mjs
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOTS = process.env.SPACE_FILL_SHOTS || '/tmp/space-fill-shots';

function loadChromium() {
  const tries = ['playwright-core', 'playwright'];
  const cache = path.join(process.env.HOME || '', '.bun/install/cache');
  if (fs.existsSync(cache)) {
    for (const d of fs.readdirSync(cache).filter((x) => /^playwright(-core)?@/.test(x)).sort().reverse()) {
      tries.push(path.join(cache, d));
    }
  }
  for (const t of tries) {
    try { return require(t).chromium; } catch { /* 下一个 */ }
  }
  throw new Error('找不到 playwright-core，没法在浏览器里量各页是否占满');
}

const HTML = `<!doctype html>
<meta charset="utf-8">
<title>占满整页</title>
<style>html,body{margin:0;background:#1c1916}</style>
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

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/fill-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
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

function assertFills(name, el, inner) {
  assert.ok(el && el.w > 0 && el.h > 0, `${name} 没有占住一块可见区域 ${JSON.stringify(el)}`);
  const problems = [];
  if (Math.abs(el.left - inner.left) > 20) problems.push(`左边 ${el.left}，舞台内容 ${inner.left}`);
  if (Math.abs(el.right - inner.right) > 28) problems.push(`右边 ${el.right}，舞台内容 ${inner.right}`);
  if (el.top - inner.top > 28) problems.push(`顶上还空着 ${el.top - inner.top}px`);
  if (el.h < inner.h * 0.88) problems.push(`高度 ${el.h}，舞台内容 ${inner.h}`);
  if (el.maxW !== 'none') problems.push(`max-width 仍是 ${el.maxW}`);
  assert.deepEqual(problems, [], `${name} 没有铺满顶栏以下的整页：${problems.join('；')}`);
}

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
const chrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
fs.mkdirSync(SHOTS, { recursive: true });
const browser = await loadChromium().launch({
  executablePath: fs.existsSync(chrome) ? chrome : undefined,
  headless: true,
});
const errors = [];
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 500)));
  await page.goto(`http://127.0.0.1:${port}/fill-harness.html?fixture=1#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  const bootError = await page.evaluate(() => document.documentElement.dataset.spaceError || '');
  assert.equal(bootError, '', bootError);
  await page.waitForFunction(() => {
    const link = document.querySelector('link[data-hk-space-clear-css]');
    return Boolean(link && link.sheet);
  }, null, { timeout: 10000 });

  const measure = () => page.evaluate(() => {
    const pick = (sel) => {
      const el = document.querySelector(sel);
      if (!el) return null;
      const r = el.getBoundingClientRect();
      const s = getComputedStyle(el);
      return {
        w: Math.round(r.width), h: Math.round(r.height),
        top: Math.round(r.top), left: Math.round(r.left),
        right: Math.round(r.right), bottom: Math.round(r.bottom),
        maxW: s.maxWidth, maxH: s.maxHeight,
      };
    };
    const stage = document.querySelector('.sp-stage-main');
    const sr = stage.getBoundingClientRect();
    const cs = getComputedStyle(stage);
    const pad = {
      t: parseFloat(cs.paddingTop), b: parseFloat(cs.paddingBottom),
      l: parseFloat(cs.paddingLeft), r: parseFloat(cs.paddingRight),
    };
    const v = document.querySelector('.sp-bg-vignette');
    const vs = v ? getComputedStyle(v) : null;
    return {
      inner: {
        top: Math.round(sr.top + pad.t),
        left: Math.round(sr.left + pad.l),
        right: Math.round(sr.right - pad.r),
        bottom: Math.round(sr.bottom - pad.b),
        w: Math.round(sr.width - pad.l - pad.r),
        h: Math.round(sr.height - pad.t - pad.b),
        padL: Math.round(pad.l),
        stageH: Math.round(sr.height),
      },
      desk: pick('.sp-desk-column'),
      artifact: pick('.sp-desk-artifacts'),
      talk: pick('.sp-ask'),
      foot: pick('.ask-foot'),
      talkMain: pick('.ask-main'),
      threads: pick('.ask-side'),
      her: pick('.ask-her'),
      cap: 42 * parseFloat(getComputedStyle(document.documentElement).fontSize),
      obs: pick('.sp-obs-column'),
      curve: pick('.sp-curve-wrap'),
      spectrum: pick('.sp-spectrum-stage'),
      nodes: pick('.sp-node-grid'),
      chart: pick('.sp-mchart-stage'),
      review: pick('.sp-rev-posture'),
      revRhythmChart: pick('.sp-rev-rhythm-chart'),
      sanc: pick('.sp-sanc-layout'),
      frame: pick('.sp-sanc-frame-wrap'),
      calendar: pick('.sp-cal-posture'),
      music: pick('.spm-root'),
      lyrics: pick('.sp-music-left-col'),
      main: pick('.spm-main'),
      side: pick('.spm-side'),
      right: pick('.spm-right:not([hidden])'),
      bar: pick('.spm-bar'),
      vignette: vs ? { opacity: vs.opacity, visibility: vs.visibility } : null,
    };
  });

  const settle = () => page.evaluate(() => new Promise((resolve) => {
    requestAnimationFrame(() => requestAnimationFrame(resolve));
  }));

  async function go(key, ready) {
    await page.evaluate(() => { if (document.activeElement instanceof HTMLElement) document.activeElement.blur(); });
    await page.keyboard.press(key);
    await page.waitForFunction(ready, null, { timeout: 8000 });
    await settle();
  }

  const report = [];
  for (const vp of [{ w: 1440, h: 900 }, { w: 1280, h: 800 }]) {
    await page.setViewportSize({ width: vp.w, height: vp.h });
    await go('1', () => document.querySelector('.sp-desk-column .sp-compass-card'));
    let m = await measure();
    assert.ok(m.inner.padL >= 24 && m.inner.padL <= 56, `呼吸内边距 ${m.inner.padL}`);
    assert.ok(m.inner.stageH >= vp.h - 2, `舞台应盖住整屏高度，现在 ${m.inner.stageH}`);
    assertFills(`${vp.w} 台面`, m.desk, m.inner);
    // 2026-11-22 用户选「A」：字只待在左边一栏，副卡一行一件排在主卡下面，右边留给画
    assert.ok(m.artifact && m.artifact.right <= m.desk.left + m.desk.w * 0.6, `台面副卡应排在左边一栏、不往右边铺 ${JSON.stringify(m.artifact)}`);
    assert.ok(m.vignette && m.vignette.opacity !== '0', '有卡片时暗纱不该卸掉');
    // 副卡一行一件：有主卡时都收着；点一行摆开，再点另一行时前一行收回去（同时只开一件）
    const rowState = () => page.evaluate(() => [...document.querySelectorAll('.sp-desk-row')].map((r) => ({
      folded: r.classList.contains('is-folded'),
      h: Math.round(r.getBoundingClientRect().height),
      expanded: r.querySelector('.sp-row-toggle')?.getAttribute('aria-expanded'),
    })));
    let rows = await rowState();
    assert.ok(rows.length >= 2, `夹具台面应有两件以上副卡 ${JSON.stringify(rows)}`);
    assert.ok(rows.every((r) => r.folded && r.expanded === 'false' && r.h <= 56), `有主卡时副卡应各收成一行 ${JSON.stringify(rows)}`);
    await page.locator('.sp-row-toggle').nth(0).click();
    rows = await rowState();
    assert.ok(!rows[0].folded && rows[0].expanded === 'true' && rows[0].h > 80, `点一行应原地摆开 ${JSON.stringify(rows)}`);
    await page.locator('.sp-row-toggle').nth(1).click();
    rows = await rowState();
    assert.ok(rows[0].folded && !rows[1].folded, `同时只开一件 ${JSON.stringify(rows)}`);
    await page.locator('.sp-row-toggle').nth(1).click();
    rows = await rowState();
    assert.ok(rows.every((r) => r.folded), `摆开的那行点标题应收回去 ${JSON.stringify(rows)}`);
    await page.screenshot({ path: path.join(SHOTS, `${vp.w}-desk.png`) });

    await page.evaluate(() => {
      document.querySelector('.sp-desk-posture')?.classList.add('is-empty', 'is-pure-wallpaper');
    });
    await settle();
    const pure = await measure();
    assert.equal(pure.vignette.opacity, '0', '没有卡片时壁纸不该再压一层暗纱');
    assert.equal(pure.vignette.visibility, 'hidden');
    await page.screenshot({ path: path.join(SHOTS, `${vp.w}-desk-empty.png`) });
    await page.evaluate(() => {
      document.querySelector('.sp-desk-posture')?.classList.remove('is-empty', 'is-pure-wallpaper');
    });

    await go('2', () => document.querySelector('.spm-root'));
    if (await page.evaluate(() => document.querySelector('.spm-root')?.getAttribute('data-mode') !== 'clean')) {
      await page.evaluate(() => document.querySelector('.spm-to-clean')?.click());
      await page.waitForFunction(() => document.querySelector('.spm-root')?.getAttribute('data-mode') === 'clean');
    }
    await page.waitForFunction(() => document.querySelector('.spm-root[data-mode="clean"] .sp-music-left-col'));
    m = await measure();
    assertFills(`${vp.w} 听歌`, m.music, m.inner);
    assert.ok(m.lyrics && m.lyrics.h >= m.music.h * 0.9, `歌词区偏矮 ${m.lyrics?.h} / ${m.music.h}`);
    assert.ok(m.lyrics.w >= m.music.w * 0.85, `歌词区仍被收窄 ${m.lyrics.w} / ${m.music.w}`);
    assert.equal(m.lyrics.maxW, 'none');
    await page.screenshot({ path: path.join(SHOTS, `${vp.w}-music.png`) });

    await page.getByRole('button', { name: '曲库', exact: true }).click();
    await page.waitForFunction(() => document.querySelector('.spm-root')?.getAttribute('data-mode') === 'library');
    // 宽屏进曲库时右栏会自己打开；窄屏才要点「歌词」。再点一次会把它关掉。
    const opened = await page.evaluate(() => document.querySelector('.spm-root')?.hasAttribute('data-right-open'));
    if (!opened) {
      await page.evaluate(() => document.querySelector('.spm-bar button[aria-label="歌词（L）"]').click());
    }
    await page.waitForFunction(() => document.querySelector('.spm-root')?.hasAttribute('data-right-open'), null, { timeout: 4000 });
    await settle();
    m = await measure();
    assertFills(`${vp.w} 曲库`, m.music, m.inner);
    assert.ok(m.side && m.main && m.right && m.bar, `曲库三栏没齐 ${JSON.stringify({ side: m.side, main: m.main, right: m.right, bar: m.bar })}`);
    for (const [label, col] of [['左栏', m.side], ['中间', m.main], ['右栏', m.right]]) {
      assert.ok(col.h >= m.music.h - m.bar.h - 36, `${label} 没有拉到播放条 ${col.h} / ${m.music.h}`);
      assert.ok(Math.abs(col.top - m.music.top) < 20, `${label} 没有从曲库顶上开始`);
    }
    assert.ok(m.main.w > m.music.w * 0.35, `曲库中间栏太窄 ${m.main.w}`);
    assert.ok(Math.abs(m.bar.bottom - m.music.bottom) < 16, '播放条没有贴住曲库底边');
    await page.screenshot({ path: path.join(SHOTS, `${vp.w}-library.png`) });

    // 2026-11-15：顶栏的整页对话换成了新对话页（ask-view.js / ask.tsx）。左边是对话列表，右边对话区铺到页面右缘，
    // 输入栏是对话区里居中的一列（最宽 46rem 加两边留白）。没有对话时输入栏在偏上的视觉中心，不贴底，所以这里不量贴底。
    await go('3', () => document.querySelector('.sp-ask .ask-foot'));
    m = await measure();
    assertFills(`${vp.w} 整页对话`, m.talk, m.inner);
    const askCap = 46 * parseFloat(await page.evaluate(() => getComputedStyle(document.documentElement).fontSize)) + 24;
    assert.ok(m.foot && m.foot.w <= askCap + 2, `输入栏应是居中一列，宽不超过 46rem 加留白（${askCap}px），现在 ${m.foot?.w}`);
    assert.ok(m.threads && m.talkMain, `会话列表或对话区没渲染 ${JSON.stringify({ threads: m.threads, main: m.talkMain })}`);
    assert.ok(m.threads.left >= m.talk.left - 2 && m.threads.right <= m.talkMain.left + 1, `会话列表应在对话区左边：侧栏 ${m.threads.left}–${m.threads.right}，对话区 ${m.talkMain.left}–${m.talkMain.right}`);
    // 2026-11-16 起右边有「她这边」那一栏（计划阶段 2.6，宽屏才出）：对话区接着它，它铺到页面右缘
    const rightmost = m.her && m.her.w > 0 ? m.her : m.talkMain;
    if (rightmost === m.her) assert.ok(Math.abs(m.her.left - m.talkMain.right) < 40, `「她这边」应紧挨对话区右边：对话区到 ${m.talkMain.right}，她这边从 ${m.her.left}`);
    assert.ok(Math.abs(rightmost.right - m.talk.right) < 24, `对话区（连「她这边」）没铺到页面右缘：${rightmost.right} / ${m.talk.right}`);
    assert.ok(m.talkMain.left - m.talk.left < m.talk.w * 0.3, `会话列表占得太宽：对话区从 ${m.talkMain.left} 才开始`);
    assert.ok(Math.abs((m.foot.left + m.foot.right) / 2 - (m.talkMain.left + m.talkMain.right) / 2) < 8, `输入栏应在对话区里居中：输入栏 ${m.foot.left}–${m.foot.right}，对话区 ${m.talkMain.left}–${m.talkMain.right}`);
    await page.screenshot({ path: path.join(SHOTS, `${vp.w}-talk.png`) });

    const boards = [
      ['4', 'economy', '经济', '.sp-econ-tracks, .sp-curve-wrap'],
      ['6', 'projects', '项目', '.sp-proj-list, .sp-projects-card'],
      ['7', 'fleet', '算力', '.sp-node-grid'],
    ];
    for (const [key, id, label, selector] of boards) {
      await page.evaluate(() => { if (document.activeElement instanceof HTMLElement) document.activeElement.blur(); });
      await page.keyboard.press(key);
      await page.waitForFunction(({ board, selector: sel }) => {
        const root = document.querySelector('.hk-space-root');
        return root?.dataset.board === board && document.querySelector(sel);
      }, { board: id, selector }, { timeout: 8000 });
      await settle();
      m = await measure();
      assertFills(`${vp.w} ${label}`, m.obs, m.inner);
      if (id === 'economy') {
        const tracks = await page.locator('.sp-econ-track').count();
        assert.equal(tracks, 4, '经济页应有个人收支 / 代购 / 合伙卡牌 / 自营生意四本账');
        assert.ok(m.curve && m.curve.h >= 200, `${label} 曲线仍偏矮 ${m.curve?.h}`);
        assert.ok(m.curve.w >= m.obs.w * 0.4, `${label} 曲线没有拉开 ${m.curve.w}`);
      }
      if (id === 'fleet') {
        assert.ok(m.nodes && m.nodes.w >= m.obs.w * 0.85, `机器格没有铺开 ${m.nodes?.w}`);
        assert.ok(m.chart && m.chart.h >= 160, `算力曲线偏矮 ${m.chart?.h}`);
      }
      await page.screenshot({ path: path.join(SHOTS, `${vp.w}-${id}.png`) });
    }

    await go('5', () => document.querySelector('.sp-rev-posture .sp-rev-kpi-strip'));
    m = await measure();
    assertFills(`${vp.w} 复盘`, m.review, m.inner);
    await page.locator('#sp-rev-tab-rhythm').click();
    await page.waitForFunction(() => document.querySelector('.sp-rev-rhythm-chart'), null, { timeout: 8000 });
    await settle();
    m = await measure();
    assert.ok(m.revRhythmChart && m.revRhythmChart.h >= 160, `复盘内身心节律趋势图偏矮 ${m.revRhythmChart?.h}`);
    await page.screenshot({ path: path.join(SHOTS, `${vp.w}-review-rhythm.png`) });

    await go('8', () => document.querySelector('.sp-sanc-layout'));
    m = await measure();
    assertFills(`${vp.w} 自留地`, m.sanc, m.inner);
    assert.equal(m.sanc.maxH, 'none');
    assert.ok(m.frame && m.frame.h >= 280, `自留地展示区偏矮 ${m.frame?.h}`);
    const sancBox = { w: m.sanc.w, h: m.sanc.h };
    await page.screenshot({ path: path.join(SHOTS, `${vp.w}-sanctuary.png`) });

    await go('9', () => document.querySelector('.sp-cal-posture .sp-cal-grid'));
    m = await measure();
    assertFills(`${vp.w} 日历`, m.calendar, m.inner);
    await page.screenshot({ path: path.join(SHOTS, `${vp.w}-calendar.png`) });

    report.push({ vp, pad: m.inner.padL, inner: { w: m.inner.w, h: m.inner.h }, sanc: sancBox, cal: { w: m.calendar.w, h: m.calendar.h } });
  }

  assert.deepEqual(errors, []);
  console.log('ok ' + JSON.stringify(report));
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
