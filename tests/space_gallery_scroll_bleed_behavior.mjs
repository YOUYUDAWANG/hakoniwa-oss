// 看图页切入切出不连累根容器横向偷滚，顶栏长提示也不撑爆视口宽度（桌面 1280×800 + 手机 390×844）。
// 用法：node tests/space_gallery_scroll_bleed_behavior.mjs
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
<title>看图防偷滚与顶栏不溢出</title>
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

const CINEMA = {
  connected: true,
  continue: [{
    id: 'ep5', type: 'Episode', name: '第5话', series: '孤独摇滚',
    season: 1, episode: 5,
    progress: { position: 120, duration: 1440, percent: 8 },
  }],
  shelves: [],
};

const GROWTH = {
  sampled_at: '2026-11-24T10:00:00+00:00',
  outcomes: [
    { key: 'reach', name: '接住', window: '近 7 天', n: 14, d: 50, ratio: 0.28, goals: [0.5, 0.75], note: '' },
  ],
  marks: { recent: [], answer_hours: 48 },
  held: { days: 7, count: 0 },
  rules: [],
};

const DECIDE_LONG_TIP = '有 1 件等你定：这是一条很长的待定提案标题用于验证顶栏悬停提示绝不把顶栏或根容器撑超视口宽度 · 刚刚';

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

const ONE_PX_PNG = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=',
  'base64',
);

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/scroll-bleed-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (url.pathname === '/favicon.ico') {
    res.writeHead(200, { 'content-type': 'image/png' });
    res.end(ONE_PX_PNG);
    return;
  }
  if (url.pathname === '/api/cinema') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(CINEMA));
    return;
  }
  if (url.pathname === '/api/growth') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(GROWTH));
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end('{}');
    return;
  }
  let file = null;
  if (url.pathname.startsWith('/static/')) file = safeFile(STATIC, url.pathname.slice('/static/'.length));
  if (!file || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
    if (/\.(webp|png|jpe?g|gif|avif)$/i.test(url.pathname)) {
      res.writeHead(200, { 'content-type': 'image/png' });
      res.end(ONE_PX_PNG);
      return;
    }
    res.writeHead(404);
    res.end();
    return;
  }
  res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
  res.end(fs.readFileSync(file));
});

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
const browser = await launchChromium();
const errors = [];

const settle = (page) => page.evaluate(() => new Promise((resolve) => {
  requestAnimationFrame(() => requestAnimationFrame(resolve));
}));

async function measureLayout(page, stageLabel) {
  await settle(page);
  const m = await page.evaluate(() => {
    const root = document.querySelector('.hk-space-root');
    const bar = document.querySelector('.sp-topbar');
    const pill = document.querySelector('.sp-decide-pill');
    const cs = root ? getComputedStyle(root) : null;
    return {
      vw: window.innerWidth,
      docScrollWidth: document.documentElement.scrollWidth,
      rootScrollLeft: root ? root.scrollLeft : -1,
      rootScrollTop: root ? root.scrollTop : -1,
      rootScrollWidth: root ? root.scrollWidth : -1,
      rootOverflow: cs ? cs.overflow : '',
      barLeft: bar ? Math.round(bar.getBoundingClientRect().left) : -999,
      barScrollWidth: bar ? bar.scrollWidth : -1,
      pillScrollWidth: pill ? pill.scrollWidth : -1,
      pillClientWidth: pill ? pill.clientWidth : -1,
      posture: root?.dataset.posture || '',
      board: root?.dataset.board || '',
      hash: location.hash,
    };
  });
  assert.equal(m.rootOverflow, 'clip', `${stageLabel}: .hk-space-root overflow 应为 clip ${JSON.stringify(m)}`);
  assert.equal(m.rootScrollLeft, 0, `${stageLabel}: .hk-space-root.scrollLeft 应为 0 ${JSON.stringify(m)}`);
  assert.ok(m.docScrollWidth <= m.vw, `${stageLabel}: documentElement.scrollWidth (${m.docScrollWidth}) 超出视口 (${m.vw}) ${JSON.stringify(m)}`);
  assert.ok(m.rootScrollWidth <= m.vw, `${stageLabel}: .hk-space-root.scrollWidth (${m.rootScrollWidth}) 超出视口 (${m.vw}) ${JSON.stringify(m)}`);
  assert.ok(m.barScrollWidth <= m.vw, `${stageLabel}: .sp-topbar.scrollWidth (${m.barScrollWidth}) 超出视口 (${m.vw}) ${JSON.stringify(m)}`);
  assert.equal(m.barLeft, 0, `${stageLabel}: .sp-topbar 左缘应为 0 ${JSON.stringify(m)}`);
  return m;
}

async function assertGalleryChromeLayout(page, width, stageLabel) {
  await settle(page);
  const g = await page.evaluate(() => {
    const r = (el) => {
      if (!el || !el.getClientRects().length) return null;
      const b = el.getBoundingClientRect();
      return {
        left: Math.round(b.left),
        right: Math.round(b.right),
        top: Math.round(b.top),
        bottom: Math.round(b.bottom),
        width: Math.round(b.width),
        height: Math.round(b.height),
      };
    };
    const topbar = document.querySelector('.sp-topbar');
    const chrome = document.querySelector('.sp-gal-posture .sp-gal-chrome');
    const srcWrap = chrome?.querySelector(':scope > .gx-group:first-child');
    const catsWrap = chrome?.querySelector(':scope > .gx-cats');
    const cats = document.querySelector('.sp-gal-posture .sp-wall-cats');
    const search = chrome?.querySelector(':scope > .gx-search');
    const settings = chrome?.querySelector(':scope > .gx-round');
    const grid = document.querySelector('.sp-gal-posture .sp-wall-grid');
    const firstCard = document.querySelector('.sp-gal-posture .sp-wall-card');
    const children = [...(chrome?.children || [])]
      .filter((el) => el.getClientRects().length)
      .map((el) => ({ cls: el.className, rect: r(el) }));
    return {
      vw: window.innerWidth,
      topbar: r(topbar),
      chrome: r(chrome),
      srcWrap: r(srcWrap),
      catsWrap: r(catsWrap),
      cats: r(cats),
      search: r(search),
      settings: r(settings),
      grid: r(grid),
      firstCard: r(firstCard),
      children,
    };
  });

  assert.ok(g.topbar && g.chrome && g.srcWrap && g.catsWrap && g.cats && g.search && g.settings,
    `${stageLabel}: 看图顶栏控件缺失 ${JSON.stringify(g)}`);
  if (g.topbar.height > g.topbar.width) {
    // 桌面左侧 76px 竖排 Spine：看图控件条位于左脊柱右侧且不与其水平重叠
    assert.ok(g.chrome.left >= g.topbar.right && g.chrome.top >= 0,
      `${stageLabel}: .sp-gal-chrome (${JSON.stringify(g.chrome)}) 与左侧 Spine 右缘 (${g.topbar.right}) 重叠 ${JSON.stringify(g)}`);
  } else {
    assert.ok(g.chrome.top >= g.topbar.bottom,
      `${stageLabel}: .sp-gal-chrome 顶端 (${g.chrome.top}) 与顶栏底边 (${g.topbar.bottom}) 重叠 ${JSON.stringify(g)}`);
  }
  for (const child of g.children) {
    assert.ok(child.rect.left >= 0 && child.rect.right <= width,
      `${stageLabel}: .sp-gal-chrome 控件水平越界 ${JSON.stringify(child)} (vw=${width})`);
  }
  assert.ok(g.grid, `${stageLabel}: 缺少 .sp-wall-grid ${JSON.stringify(g)}`);
  assert.ok(g.grid.top >= g.chrome.bottom,
    `${stageLabel}: .sp-wall-grid 顶端 (${g.grid.top}) 被 .sp-gal-chrome 底边 (${g.chrome.bottom}) 遮挡 ${JSON.stringify(g)}`);
  if (g.firstCard) {
    assert.ok(g.firstCard.top >= g.chrome.bottom,
      `${stageLabel}: 首个 .sp-wall-card 顶端 (${g.firstCard.top}) 被 .sp-gal-chrome 底边 (${g.chrome.bottom}) 遮挡 ${JSON.stringify(g)}`);
  }

  if (width <= 720) {
    assert.ok(g.cats.width >= 200,
      `${stageLabel}: 窄屏 .sp-wall-cats 宽度 (${g.cats.width}px) 过窄 ${JSON.stringify(g)}`);
    assert.ok(g.catsWrap.width >= 210,
      `${stageLabel}: 窄屏 .gx-cats 宽度 (${g.catsWrap.width}px) 过窄 ${JSON.stringify(g)}`);
    // 第一行：左侧来源胶囊，右侧搜索与显示选项按钮
    assert.ok(Math.abs(g.srcWrap.top - g.search.top) <= 2 && Math.abs(g.srcWrap.top - g.settings.top) <= 2,
      `${stageLabel}: 窄屏第一行来源/搜索/显示选项未对齐同行 ${JSON.stringify(g)}`);
    assert.ok(g.srcWrap.right < g.search.left && g.search.right < g.settings.left,
      `${stageLabel}: 窄屏第一行应为左来源、右搜索与显示选项 ${JSON.stringify(g)}`);
    // 第二行：分类胶囊（及上下文工具钮）折到第一行之下，不挤到第三行
    assert.ok(g.catsWrap.top >= g.srcWrap.bottom + 4 && g.catsWrap.top >= g.settings.bottom + 4,
      `${stageLabel}: 窄屏 .gx-cats 未折到第二行 ${JSON.stringify(g)}`);
    const tool = g.children.find((c) => c.cls.includes('gx-tool'));
    if (tool) {
      assert.ok(Math.abs(tool.rect.top - g.catsWrap.top) <= 2 && tool.rect.left >= g.catsWrap.right,
        `${stageLabel}: 窄屏上下文工具钮应与分类胶囊在第二行并排 ${JSON.stringify(g)}`);
    }
  } else {
    // 桌面宽屏：维持原有单行居中悬浮排布
    assert.ok(
      Math.abs(g.srcWrap.top - g.catsWrap.top) <= 2
      && Math.abs(g.srcWrap.top - g.search.top) <= 2
      && Math.abs(g.srcWrap.top - g.settings.top) <= 2,
      `${stageLabel}: 桌面端 .sp-gal-chrome 应保持单行排布 ${JSON.stringify(g)}`,
    );
    assert.ok(g.srcWrap.right < g.catsWrap.left && g.catsWrap.right < g.search.left && g.search.right < g.settings.left,
      `${stageLabel}: 桌面端 .sp-gal-chrome 从左到右顺序回归 ${JSON.stringify(g)}`);
  }
  return g;
}

try {
  for (const [width, height] of [[1280, 800], [390, 844]]) {
    const page = await browser.newPage({ viewport: { width, height }, reducedMotion: 'reduce' });
    page.on('pageerror', (e) => errors.push(`${width}x${height} pageerror: ${String(e).slice(0, 400)}`));
    page.on('console', (msg) => {
      if (msg.type() === 'error') errors.push(`${width}x${height} console.error: ${msg.text().slice(0, 400)}`);
    });

    await page.goto(`http://127.0.0.1:${port}/scroll-bleed-harness.html?fixture=1#/space/desk`, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
    assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
    await page.waitForFunction(() => Boolean(document.querySelector('link[data-hk-space-clear-css]')?.sheet), null, { timeout: 10000 });
    await page.waitForTimeout(250);

    // 复现线上长标题「等你定」提示：即使 aria-label 极长也不得把 .sp-topbar / .hk-space-root 撑超视口
    await page.evaluate((tip) => {
      const pill = document.querySelector('.sp-decide-pill');
      if (pill) {
        pill.style.display = '';
        pill.setAttribute('aria-label', tip);
        pill.dataset.tip = tip;
      }
    }, DECIDE_LONG_TIP);

    await measureLayout(page, `${width}x${height} desk`);
    if (width >= 1280) {
      await page.locator('.sp-decide-pill').hover();
      await page.waitForSelector('.sp-top-tip.is-on');
      await measureLayout(page, `${width}x${height} desk hover decide-pill`);
      await page.mouse.move(10, 10);
    }

    // 通过设置壁纸入口打开壁纸选择器，触发 reveal() 60ms 后的分类条自动居中
    await page.evaluate(() => window.__hkSpaceShell.switchPosture('gallery', { wallpaperPicker: true }));
    await page.waitForSelector('.sp-gal-posture .sp-wall-cats .sp-chip-btn.is-active', { timeout: 10000 });
    await page.waitForTimeout(220);
    await measureLayout(page, `${width}x${height} gallery reveal`);
    await assertGalleryChromeLayout(page, width, `${width}x${height} gallery reveal`);

    // 主动选中靠中与靠右的分类，确认分类条自身居中可见、双行/单行顶栏布局无回退且首行图片不被遮挡
    const catCount = await page.locator('.sp-gal-posture .sp-wall-cats .sp-chip-btn').count();
    assert.ok(catCount >= 4, `${width}x${height}: 看图分类数量不足 (${catCount})`);
    for (const targetIdx of [Math.floor(catCount / 2), catCount - 1]) {
      await page.evaluate((idx) => {
        const btns = document.querySelectorAll('.sp-gal-posture .sp-wall-cats .sp-chip-btn');
        btns[idx]?.click();
      }, targetIdx);
      await page.waitForTimeout(160);
      await measureLayout(page, `${width}x${height} gallery cat#${targetIdx}`);
      await assertGalleryChromeLayout(page, width, `${width}x${height} gallery cat#${targetIdx}`);
      const galState = await page.evaluate(() => {
        const bar = document.querySelector('.sp-gal-posture .sp-wall-cats');
        const active = bar?.querySelector('.is-active');
        const firstCard = document.querySelector('.sp-gal-posture .sp-wall-col .sp-wall-card');
        const br = bar?.getBoundingClientRect();
        const ar = active?.getBoundingClientRect();
        const cr = firstCard?.getBoundingClientRect();
        return {
          barOverflows: Boolean(bar && bar.scrollWidth > bar.clientWidth + 1),
          barScrollLeft: bar ? Math.round(bar.scrollLeft) : 0,
          barMaxScroll: bar ? Math.max(0, Math.round(bar.scrollWidth - bar.clientWidth)) : 0,
          barLeft: br ? Math.round(br.left) : 0,
          barRight: br ? Math.round(br.right) : 0,
          barWidth: br ? Math.round(br.width) : 0,
          activeLeft: ar ? Math.round(ar.left) : 0,
          activeRight: ar ? Math.round(ar.right) : 0,
          activeWidth: ar ? Math.round(ar.width) : 0,
          firstCardLeft: cr ? Math.round(cr.left) : null,
        };
      });
      if (galState.activeWidth <= galState.barWidth) {
        assert.ok(
          galState.activeLeft >= galState.barLeft - 2 && galState.activeRight <= galState.barRight + 2,
          `${width}x${height} gallery cat#${targetIdx}: 选中分类未落在分类条可见区内 ${JSON.stringify(galState)}`,
        );
      } else {
        const barCenter = (galState.barLeft + galState.barRight) / 2;
        const activeCenter = (galState.activeLeft + galState.activeRight) / 2;
        const atEdge = galState.barScrollLeft <= 1 || galState.barScrollLeft >= galState.barMaxScroll - 1;
        assert.ok(
          galState.activeLeft <= galState.barRight && galState.activeRight >= galState.barLeft && (atEdge || Math.abs(activeCenter - barCenter) <= 3),
          `${width}x${height} gallery cat#${targetIdx}: 选中分类未居中可见 ${JSON.stringify(galState)}`,
        );
      }
      if (galState.barOverflows && targetIdx === catCount - 1) {
        assert.ok(galState.barScrollLeft > 0, `${width}x${height}: 选中最右分类时分类条自身应发生横向滚动 ${JSON.stringify(galState)}`);
      }
      if (galState.firstCardLeft !== null) {
        assert.ok(galState.firstCardLeft >= 0, `${width}x${height} gallery cat#${targetIdx}: 首列图片左缘被裁切 ${JSON.stringify(galState)}`);
      }
    }

    // 依次切去画桌、成长、机器与设置弹窗：全站顶栏与根容器均无左偏与横向溢出
    await page.evaluate(() => { location.hash = '#/space/atelier'; });
    await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'atelier', null, { timeout: 10000 });
    await measureLayout(page, `${width}x${height} atelier`);

    await page.evaluate(() => { location.hash = '#/space/growth'; });
    await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'growth', null, { timeout: 10000 });
    await measureLayout(page, `${width}x${height} growth`);

    await page.evaluate(() => { location.hash = '#/space/fleet'; });
    await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.board === 'fleet', null, { timeout: 10000 });
    await measureLayout(page, `${width}x${height} fleet`);

    await page.locator('.sp-topbar .sp-settings-link').click();
    await page.waitForSelector('dialog.sp-settings[open]', { timeout: 10000 });
    await measureLayout(page, `${width}x${height} settings dialog`);
    await page.keyboard.press('Escape');
    await page.waitForFunction(() => !document.querySelector('dialog.sp-settings[open]'), null, { timeout: 5000 });
    await measureLayout(page, `${width}x${height} after settings close`);

    await page.close();
  }

  assert.deepEqual(errors, [], `运行期间出现报错：\n${errors.join('\n')}`);
  console.log('space gallery scroll bleed & topbar overflow ok (1280x800, 390x844)');
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
