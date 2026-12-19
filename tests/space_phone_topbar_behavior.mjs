// 手机窄屏（390×844）带音乐胶囊进入启动台二级页时，顶栏四颗主入口（台面/听歌/对话/启动台）不溢出、不左裁、不与右侧按钮重叠；
// 桌面端（1280×800）启动台胶囊仍显示当前页名（如「放映厅」「经济」）。
// 用法：node tests/space_phone_topbar_behavior.mjs
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SAVE_SHOTS = process.env.SAVE_SHOTS === '1';

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>手机顶栏二级页回归</title>
<style>html,body{margin:0;background:#1c1916}</style>
<div id="toast-host" popover="manual"></div>
<div id="host"></div>
<script type="module">
  import spaceView from '/static/space/space-shell.js';
  import { musicPlayer } from '/static/views/os-music.js';
  window.__hkMusicPlayer = musicPlayer;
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

const DECIDE = {
  items: [{
    id: 1, kind: 'proposal', title: '确认本周账单分类', summary: '有一笔待确认支出',
    status: 'pending', options: [{ key: 'ok', label: '确认' }],
  }],
  handoffs: [],
};

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/phone-topbar-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (url.pathname === '/api/decide') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(DECIDE));
    return;
  }
  if (url.pathname === '/api/cinema') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ connected: true, continue: [], shelves: [] }));
    return;
  }
  if (url.pathname.startsWith('/api/music/stream')) {
    res.writeHead(204);
    res.end();
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end('{}');
    return;
  }
  let file = null;
  if (url.pathname.startsWith('/static/')) file = safeFile(STATIC, url.pathname.slice('/static/'.length));
  if (!file || !fs.existsSync(file) || !fs.statSync(file).isFile()) { res.writeHead(404); res.end(); return; }
  res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
  res.end(fs.readFileSync(file));
});

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
const browser = await launchChromium();
const errors = [];

const SECONDARY_PAGES = [
  ['economy', '经济', 'observatory'],
  ['calendar', '日历', 'calendar'],
  ['projects', '项目', 'observatory'],
  ['atelier', '画桌', 'atelier'],
  ['review', '复盘', 'review'],
];

async function measureTopbar(page) {
  return page.evaluate(() => {
    const topbar = document.querySelector('.sp-topbar');
    const nav = document.querySelector('.sp-posture-tabs');
    const right = document.querySelector('.sp-top-right');
    const glider = document.querySelector('.sp-tab-glider');
    const more = document.querySelector('.sp-more-nav-btn');
    const moreLabel = more?.querySelector('.sp-more-label');
    const desk = document.querySelector('[data-posture-tab="desk"]');
    const talk = document.querySelector('[data-posture-tab="talk"]');
    const rectOf = (el) => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height };
    };
    const rightVisibleCount = [...(right?.children || [])].filter((el) => {
      if (el.hidden) return false;
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0;
    }).length;
    return {
      vw: window.innerWidth,
      topbar: rectOf(topbar),
      nav: {
        scrollWidth: nav.scrollWidth,
        clientWidth: nav.clientWidth,
        scrollLeft: nav.scrollLeft,
        rect: rectOf(nav),
      },
      right: rectOf(right),
      rightVisibleCount,
      glider: rectOf(glider),
      gliderHidden: glider?.classList.contains('is-hidden') ?? true,
      moreActive: more?.classList.contains('is-active') ?? false,
      moreAria: more?.getAttribute('aria-label') || '',
      moreTitle: more?.getAttribute('data-tip') || more?.getAttribute('title') || '',
      moreLabelText: moreLabel?.textContent || '',
      moreLabelDisplay: moreLabel ? getComputedStyle(moreLabel).display : '',
      moreLabelWidth: moreLabel ? moreLabel.getBoundingClientRect().width : 0,
      buttons: [
        { id: 'desk', rect: rectOf(desk) },
        { id: 'talk', rect: rectOf(talk) },
        { id: 'launchpad', rect: rectOf(more) },
      ],
    };
  });
}

try {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 400)));

  await page.goto(`http://127.0.0.1:${port}/phone-topbar-harness.html?fixture=1#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
  await page.waitForFunction(() => Boolean(document.querySelector('link[data-hk-space-clear-css]')?.sheet), null, { timeout: 10000 });

  // 确认顶栏已收掉音栖迷你胶囊
  assert.equal(await page.locator('.sp-topbar .spm-capsule').count(), 0, '顶栏不应再渲染音乐迷你胶囊');
  // 等 decide 入口也刷出来（含待定角标），测试右侧满载情况
  await page.waitForFunction(() => {
    const d = document.querySelector('.sp-decide-pill');
    return Boolean(d && d.getBoundingClientRect().width > 0);
  }, null, { timeout: 10000 });

  const deskMeasure = await measureTopbar(page);
  assert.ok(deskMeasure.rightVisibleCount >= 4, `右侧应含对话/等你定/搜索/外观/设置，实测 ${deskMeasure.rightVisibleCount}`);
  const baselineLefts = deskMeasure.buttons.map((b) => b.rect.left);

  for (const [id, label, expectedPosture] of SECONDARY_PAGES) {
    await page.evaluate((next) => { location.hash = `#/space/${next}`; }, id);
    await page.waitForFunction((p) => document.querySelector('.hk-space-root')?.dataset.posture === p, expectedPosture, { timeout: 10000 });
    await page.waitForTimeout(80);

    const m = await measureTopbar(page);
    assert.ok(m.nav.scrollWidth <= m.nav.clientWidth, `${id}: .sp-posture-tabs 不应横向溢出 (scrollWidth=${m.nav.scrollWidth}, clientWidth=${m.nav.clientWidth})`);
    assert.equal(m.nav.scrollLeft, 0, `${id}: .sp-posture-tabs 不应自动右滚 (scrollLeft=${m.nav.scrollLeft})`);
    assert.equal(m.moreActive, true, `${id}: 启动台按钮应高亮`);
    assert.equal(m.moreLabelDisplay, 'none', `${id}: 窄屏下启动台文字标签应隐藏`);
    assert.equal(m.moreAria, `启动台，现在在${label}`, `${id}: aria-label 应保留当前页名`);
    assert.ok(m.moreTitle.includes(`「${label}」`), `${id}: title 应保留当前页名 (${m.moreTitle})`);

    for (let i = 0; i < m.buttons.length; i++) {
      const b = m.buttons[i];
      assert.ok(b.rect.left >= 0, `${id}/${b.id}: left 应 >= 0，实测 ${b.rect.left}`);
      assert.ok(b.rect.left >= m.topbar.left - 0.5, `${id}/${b.id}: 应落在顶栏左边界内`);
      assert.ok(b.rect.right <= m.nav.rect.right + 0.5, `${id}/${b.id}: 应完全落在 .sp-posture-tabs 可见范围内`);
      assert.ok(b.rect.right <= m.right.left + 0.5, `${id}/${b.id}: 不应与右侧按钮遮挡 (${b.rect.right} > ${m.right.left})`);
      assert.ok(b.rect.width >= 32 && b.rect.width <= 36, `${id}/${b.id}: 应保持紧凑圆形宽度，实测 ${b.rect.width}`);
      if (i > 0) {
        assert.ok(b.rect.left >= m.buttons[i - 1].rect.right - 0.5, `${id}/${b.id}: 不应与左侧按钮重叠`);
      }
      assert.ok(Math.abs(b.rect.left - baselineLefts[i]) < 0.5, `${id}/${b.id}: 主入口位置不应跳动 (${b.rect.left} vs ${baselineLefts[i]})`);
    }

    assert.equal(m.gliderHidden, false, `${id}: 选中滑块应可见`);
    const moreRect = m.buttons[m.buttons.length - 1].rect;
    assert.ok(Math.abs(m.glider.width - moreRect.width) <= 1, `${id}: 滑块宽度应对齐紧凑圆形 (${m.glider.width} vs ${moreRect.width})`);
    assert.ok(Math.abs(m.glider.left - moreRect.left) <= 1, `${id}: 滑块左边界应对齐启动台 (${m.glider.left} vs ${moreRect.left})`);
  }

  // 直接点左上角「台面」房子图标，能顺利回到台面
  await page.locator('[data-posture-tab="desk"]').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk', null, { timeout: 10000 });

  // 切到桌面 1280×800：桌面左脊柱（76px 竖排）展开全部 10 个核心页，隐藏多余的启动台按钮且无横向溢出
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.waitForFunction(() => {
    const r = document.querySelector('.sp-topbar')?.getBoundingClientRect();
    return Boolean(r && r.height > r.width && Math.round(r.width) === 76);
  }, null, { timeout: 5000 });
  for (const [id, expectedPosture] of [['atelier', 'atelier'], ['economy', 'observatory'], ['fleet', 'observatory'], ['growth', 'growth']]) {
    await page.evaluate((next) => { location.hash = `#/space/${next}`; }, id);
    await page.waitForFunction((p) => document.querySelector('.hk-space-root')?.dataset.posture === p, expectedPosture, { timeout: 10000 });
    await page.waitForTimeout(80);
    const dm = await measureTopbar(page);
    assert.ok(dm.nav.scrollWidth <= dm.nav.clientWidth, `桌面 ${id}: 左脊柱不应横向溢出 (${dm.nav.scrollWidth} > ${dm.nav.clientWidth})`);
    assert.equal(await page.locator(`[data-posture-tab="${id}"]`).evaluate((el) => el.classList.contains('is-active')), true, `桌面 ${id}: 左脊柱一级图标应高亮`);
    assert.equal(await page.locator('.sp-more-nav-btn').isVisible(), false, `桌面 ${id}: 展开左脊柱后启动台按钮应隐藏`);
    assert.equal(dm.moreActive, false, `桌面 ${id}: 已常驻左脊柱，启动台按钮不应高亮`);
    assert.equal(dm.moreLabelText, '', `桌面 ${id}: 启动台文字应为空`);
  }

  // 停在二级页（成长）时直接从桌面缩窄到 390×844，验证水平顶栏回归与 resize 同步滑块、零溢出
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForFunction(() => {
    const r = document.querySelector('.sp-topbar')?.getBoundingClientRect();
    return Boolean(r && r.width > r.height);
  }, null, { timeout: 5000 });
  await page.waitForFunction(() => {
    const nav = document.querySelector('.sp-posture-tabs');
    const active = nav.querySelector('.sp-more-nav-btn');
    return nav.scrollWidth <= nav.clientWidth &&
      Math.abs(nav.querySelector('.sp-tab-glider').getBoundingClientRect().width - active.getBoundingClientRect().width) <= 1;
  }, null, { timeout: 2000 });
  const resized = await measureTopbar(page);
  assert.ok(resized.nav.scrollWidth <= resized.nav.clientWidth, '从桌面缩窄到手机后不应溢出');
  assert.equal(resized.moreLabelDisplay, 'none', '缩窄到手机后应隐藏页名文字');
  assert.ok(Math.abs(resized.glider.width - resized.buttons[resized.buttons.length - 1].rect.width) <= 1, '缩窄后滑块应对齐圆形按钮');

  assert.deepEqual(errors, []);
  console.log('phone topbar ok');
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
