// 新空间浅色 UI 模式与外观切换真浏览器回归测试（2026-11-26）
// 覆盖：默认画境深色、顶栏太阳/月亮直切、暖纸纯底无黑影与对比度、影音沉浸页保留画境底、设置三选一与跟随系统联动、手机 390px 零横滑。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');

const HTML = `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark light">
<meta name="theme-color" content="#141210">
<title>箱庭浅色模式验证</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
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
</script>
</head>
</html>`;

const TYPES = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
  '.png': 'image/png',
  '.woff2': 'font/woff2',
};

function safeFile(root, rel) {
  const file = path.resolve(root, rel);
  return file === root || file.startsWith(root + path.sep) ? file : null;
}

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/appearance-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (url.pathname === '/api/auth/me') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ authenticated: true, owner: true }));
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ ok: true, items: [], sessions: [], threads: [] }));
    return;
  }
  const file = url.pathname.startsWith('/static/') ? safeFile(STATIC, url.pathname.slice('/static/'.length)) : null;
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
const errors = [];

try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 400)));

  await page.goto(`http://127.0.0.1:${port}/appearance-harness.html?fixture=1#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
  await page.waitForFunction(() => Boolean(document.querySelector('link[data-hk-space-css]')?.sheet), null, { timeout: 10000 });

  // 1. 默认是画境深色
  const initState = await page.evaluate(() => {
    const root = document.querySelector('.hk-space-root');
    const btn = document.querySelector('.sp-appearance-btn');
    return {
      htmlAttr: document.documentElement.dataset.spaceAppearance,
      rootAttr: root?.dataset.appearance,
      lightStage: root?.hasAttribute('data-light-stage'),
      btnLabel: btn?.getAttribute('aria-label'),
      btnPressed: btn?.getAttribute('aria-pressed'),
    };
  });
  assert.equal(initState.htmlAttr, 'dark');
  assert.equal(initState.rootAttr, 'dark');
  assert.equal(initState.lightStage, false);
  assert.equal(initState.btnLabel, '切换到浅色');
  assert.equal(initState.btnPressed, 'false');

  const darkIcon = await page.locator('.sp-appearance-btn .sp-ico').elementHandle();

  // 2. 点击顶栏太阳图标切到现代浅色：暖纸 #F6F4F0 纯底、壁纸收起、文字无黑影且高对比
  await page.locator('.sp-appearance-btn').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.hasAttribute('data-light-stage'));
  const lightDesk = await page.evaluate(() => {
    const root = document.querySelector('.hk-space-root');
    const bgImg = document.querySelector('.sp-bg-img');
    const backdrop = document.querySelector('.sp-backdrop');
    const btn = document.querySelector('.sp-appearance-btn');
    const cs = getComputedStyle(root);
    function lum(rgb) {
      const m = rgb.match(/\d+(\.\d+)?/g).slice(0, 3).map((v) => {
        const c = Number(v) / 255;
        return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
      });
      return 0.2126 * m[0] + 0.7152 * m[1] + 0.0722 * m[2];
    }
    const lBg = lum(cs.backgroundColor);
    const lInk = lum(cs.color);
    const ratio = (Math.max(lBg, lInk) + 0.05) / (Math.min(lBg, lInk) + 0.05);
    return {
      stored: localStorage.getItem('hk.space.appearance'),
      bgColor: cs.backgroundColor,
      backdropColor: getComputedStyle(backdrop).backgroundColor,
      textShadow: cs.textShadow,
      bgOpacity: bgImg ? getComputedStyle(bgImg).opacity : '0',
      btnLabel: btn?.getAttribute('aria-label'),
      btnPressed: btn?.getAttribute('aria-pressed'),
      btnHasActiveBg: btn?.classList.contains('is-active'),
      themeColor: document.querySelector('meta[name="theme-color"]')?.content,
      contrast: ratio,
    };
  });
  assert.equal(await darkIcon.evaluate((node) => node.isConnected), false, '实际切换浅色时应换成月亮图标');
  assert.equal(await page.locator('.sp-appearance-btn .sp-ico svg').count(), 1);
  assert.equal(lightDesk.stored, 'light');
  assert.equal(lightDesk.bgColor, 'rgb(246, 244, 240)');
  assert.equal(lightDesk.backdropColor, 'rgb(246, 244, 240)');
  assert.equal(lightDesk.textShadow, 'none');
  assert.equal(lightDesk.bgOpacity, '0');
  assert.equal(lightDesk.btnLabel, '切换到画境');
  assert.equal(lightDesk.btnPressed, 'true');
  assert.equal(lightDesk.btnHasActiveBg, false, '顶栏月亮按钮不应常驻灰圆底与当前页签撞衫');
  assert.equal(lightDesk.themeColor, '#F6F4F0', '浅色下应同步更新浏览器状态栏颜色');
  assert.ok(lightDesk.contrast >= 12, `暖纸底墨字对比度不足: ${lightDesk.contrast}`);

  // 2b. 作品弹层小工具无刷新换肤：通过旧深链 #/space/sanctuary?slug=currency-calc 弹层打开，填入内容后切换外观不重载 iframe、不丢输入值
  await page.evaluate(() => { window.location.hash = '#/space/sanctuary?slug=currency-calc'; });
  await page.waitForSelector('dialog.hk-artifact-dialog[open] iframe.sp-sanc-iframe', { timeout: 10000 });
  const sancFrame = page.frameLocator('dialog.hk-artifact-dialog[open] iframe.sp-sanc-iframe');
  await sancFrame.locator('#jpy').waitFor({ state: 'visible', timeout: 10000 });
  await sancFrame.locator('#jpy').fill('12345');
  await sancFrame.locator('#jpy').focus();
  await page.evaluate(() => document.querySelector('.sp-appearance-btn')?.click());
  await page.waitForFunction(() => document.documentElement.dataset.spaceAppearance === 'dark');
  const jpyValAfterToggle = await sancFrame.locator('#jpy').inputValue();
  const sancThemeCss = await sancFrame.locator('style[data-hakoniwa-creation-theme]').evaluate((el) => el.textContent || '');
  const metaColorDark = await page.evaluate(() => document.querySelector('meta[name="theme-color"]')?.content);
  assert.equal(jpyValAfterToggle, '12345', '切外观不应刷新作品小工具导致输入丢失');
  assert.ok(sancThemeCss.includes('color-scheme:dark'), '焦点在小工具内时切回画境也应实时同步暗色主题');
  assert.equal(metaColorDark, '#141210');
  await page.locator('dialog.hk-artifact-dialog[open] button[aria-label="关闭弹层"]').click();
  await page.waitForFunction(() => !document.querySelector('dialog.hk-artifact-dialog[open]'), null, { timeout: 5000 });

  // 切回浅色并验证多窗口 storage 事件同步与复盘足迹地图街景/暗底切换
  await page.evaluate(() => {
    localStorage.setItem('hk.space.appearance', 'light');
    window.dispatchEvent(new StorageEvent('storage', { key: 'hk.space.appearance', newValue: 'light' }));
  });
  await page.waitForFunction(() => document.documentElement.dataset.spaceAppearance === 'light');
  const fpCheck = await page.evaluate(async () => {
    const { ensurePostureCss } = await import('/static/space/space-loader.js');
    await ensurePostureCss('review');
    const { createFootprintMap } = await import('/static/space/footprint-map.js');
    const host = document.querySelector('.hk-space-root');
    const map = createFootprintMap({
      dayData: { distance_display: '3.2 km', stops: [{ index: 1, name: '早大', lat: 35.709, lon: 139.719 }] },
      compact: false,
    });
    host.appendChild(map.root);
    const initLight = map.root.classList.contains('is-light-tiles');
    const initFilter = getComputedStyle(map.root.querySelector('.sp-fp-tile-canvas')).filter;
    map.root.querySelector('[data-fp-style-toggle]').click();
    const afterDarkToggle = map.root.classList.contains('is-light-tiles');
    const darkFilter = getComputedStyle(map.root.querySelector('.sp-fp-tile-canvas')).filter;
    map.destroy();
    map.root.remove();
    return { initLight, initFilter, afterDarkToggle, darkFilter };
  });
  assert.equal(fpCheck.initLight, true, '浅色空间下足迹地图应默认启用街景浅色态');
  assert.equal(fpCheck.initFilter, 'none');
  assert.equal(fpCheck.afterDarkToggle, false, '点击暗底按钮应切到暗色底图');
  assert.notEqual(fpCheck.darkFilter, 'none', '暗底模式下瓦片反色滤镜应正常生效，不被浅色舞台锁死');

  // 3. Wave 41 后核心页浅色舞台切换与顶栏外观按钮原地保活（零不必要 DOM 变更）
  await page.locator('[data-posture-tab="talk"]').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'talk');
  await page.evaluate(() => {
    const btn = document.querySelector('.sp-appearance-btn');
    window.appearanceButtonBeforeNavigation = btn;
    window.appearanceIconBeforeNavigation = btn.querySelector('.sp-ico');
    window.appearanceMutations = [];
    const observer = new MutationObserver((records) => {
      window.appearanceMutations.push(...records.map((record) => record.type));
    });
    observer.observe(btn, { attributes: true, childList: true, subtree: true });
  });

  await page.evaluate(() => { window.location.hash = '#/space/calendar'; });
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'calendar');
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.hasAttribute('data-light-stage')), true, '日历应启用浅色舞台');

  const navigationChrome = await page.evaluate(() => {
    const btn = document.querySelector('.sp-appearance-btn');
    return { sameButton: btn === window.appearanceButtonBeforeNavigation,
      sameIcon: btn.querySelector('.sp-ico') === window.appearanceIconBeforeNavigation,
      mutations: window.appearanceMutations,
    };
  });
  assert.deepEqual(navigationChrome, { sameButton: true, sameIcon: true, mutations: [] },
    '切页时没有变化的顶栏外观控件应原地保持');

  // 桌面跨过 1180px 紧凑断点时，即使导航选中底正在滑动，也应停在新坐标。
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await page.locator('[data-posture-tab="review"]').evaluate((button) => button.click());
  await page.waitForFunction(() => {
    const glider = document.querySelector('.sp-tab-glider');
    const animation = glider?.getAnimations().find((item) => item.id === 'hk-slide');
    if (!animation) return false;
    animation.pause();
    return true;
  }, null, { polling: 'raf' });
  const geometry = (button) => [button.offsetLeft, button.offsetTop, button.offsetWidth, button.offsetHeight].join(':');
  const expanded = await page.locator('[data-posture-tab="review"]').evaluate(geometry);
  await page.setViewportSize({ width: 1050, height: 900 });
  const compact = await page.locator('[data-posture-tab="review"]').evaluate(geometry);
  assert.notEqual(compact, expanded, '缩窗必须实际改变按钮几何，才能验证动画目的地');
  const settled = await page.evaluate(async () => {
    await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
    const glider = document.querySelector('.sp-tab-glider');
    for (const anim of glider.getAnimations().filter((item) => item.id === 'hk-slide')) anim.finish();
    await Promise.resolve();
    const tab = document.querySelector('[data-posture-tab="review"][aria-selected="true"]');
    const actual = glider.getBoundingClientRect();
    const expected = tab.getBoundingClientRect();
    return { left: Math.round(actual.left - expected.left), width: Math.round(actual.width - expected.width) };
  });
  assert.deepEqual(settled, { left: 0, width: 0 }, '滑动期间缩窗后，顶栏选中底应准确覆盖当前页签');
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.locator('[data-posture-tab="calendar"]').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'calendar');

  // 切到移动布局时，复盘从独立页签变成启动台内页；不能沿桌面的坐标挤出横向滚动。
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await page.locator('[data-posture-tab="review"]').evaluate((button) => button.click());
  await page.waitForFunction(() => {
    const animation = document.querySelector('.sp-tab-glider')?.getAnimations().find((item) => item.id === 'hk-slide');
    if (!animation) return false;
    animation.pause();
    animation.currentTime = 0;
    return true;
  }, null, { polling: 'raf' });
  await page.setViewportSize({ width: 390, height: 844 });
  const mobileNav = await page.evaluate(async () => {
    await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
    const nav = document.querySelector('.sp-posture-tabs');
    const tab = nav.querySelector('.sp-more-nav-btn.is-active');
    const ink = nav.querySelector('.sp-tab-glider');
    return { excess: nav.scrollWidth - nav.clientWidth,
      left: Math.round(ink.getBoundingClientRect().left - tab.getBoundingClientRect().left) };
  });
  assert.deepEqual(mobileNav, { excess: 0, left: 0 }, '切换导航版式不应挤出横向滚动');
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.locator('[data-posture-tab="calendar"]').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'calendar');

  // 4. 设置 → 通用：画境 / 浅色 / 跟随系统 三选一胶囊与系统配色实时联动
  await page.locator('.sp-settings-link').click();
  await page.waitForSelector('dialog.sp-settings[open] [role="radiogroup"][aria-label="外观"]');
  const setCheck = await page.evaluate(() => {
    const dlg = document.querySelector('dialog.sp-settings');
    const activeBtn = dlg.querySelector('.sp-set-seg-btn.is-active');
    const subs = Array.from(dlg.querySelectorAll('.sp-set-row-sub')).map((n) => n.textContent || '');
    return {
      bg: getComputedStyle(dlg).backgroundColor,
      activeSegBg: activeBtn ? getComputedStyle(activeBtn).backgroundColor : '',
      hasWallHint: subs.some((t) => t.includes('切回画境即可看到')),
    };
  });
  assert.equal(setCheck.bg, 'rgb(250, 248, 245)');
  assert.equal(setCheck.activeSegBg, 'rgb(255, 255, 255)', '浅色下三选一选中滑块应为纯白高反差底色');
  assert.equal(setCheck.hasWallHint, true, '浅色下空间背景行应诚实提示切回画境可见');

  await page.emulateMedia({ colorScheme: 'dark' });
  await page.locator('[data-appearance-opt="auto"]').click();
  await page.waitForFunction(() => document.documentElement.dataset.spaceAppearance === 'dark');
  assert.equal(await page.evaluate(() => localStorage.getItem('hk.space.appearance')), 'auto');

  await page.emulateMedia({ colorScheme: 'light' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceAppearance === 'light');
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.hasAttribute('data-light-stage')), true);

  await page.locator('[data-appearance-opt="dark"]').click();
  await page.waitForFunction(() => document.documentElement.dataset.spaceAppearance === 'dark');
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.hasAttribute('data-light-stage')), false);
  await page.keyboard.press('Escape');

  // 5. 手机 390x844 窄屏：顶栏隐藏额外太阳图标防拥挤，设置首行可切浅色且零横向溢出
  await page.setViewportSize({ width: 390, height: 844 });
  assert.equal(await page.evaluate(() => getComputedStyle(document.querySelector('.sp-appearance-btn')).display), 'none');
  await page.locator('.sp-settings-link').click();
  await page.waitForSelector('dialog.sp-settings[open] [data-appearance-opt="light"]');
  await page.locator('[data-appearance-opt="light"]').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.hasAttribute('data-light-stage'));
  const mobileOverflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  assert.ok(mobileOverflow <= 0, `手机窄屏出现横向溢出: ${mobileOverflow}px`);

  assert.deepEqual(errors, []);
} finally {
  await browser.close();
  server.close();
}
