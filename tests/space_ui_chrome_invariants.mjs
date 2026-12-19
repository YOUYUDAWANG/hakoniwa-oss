// 回归守卫：新空间首屏打包态顶栏音乐控件、CSS 级联边界、全局错误 Toast、浅色对比度与自留地顶栏（2026-12-06）。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const PY = fs.existsSync(path.join(ROOT, '.venv/bin/python')) ? path.join(ROOT, '.venv/bin/python') : 'python3';

const INDEX_HTML = execFileSync(PY, [
  '-c',
  `from pathlib import Path; from hakoniwa import http_core; print(http_core.render_index_html(Path('hakoniwa/static')))`,
], { cwd: ROOT, encoding: 'utf8' });

const TYPES = {
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.woff2': 'font/woff2',
  '.html': 'text/html; charset=utf-8',
};

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  const p = url.pathname;
  if (p === '/' || p === '/index.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(INDEX_HTML);
    return;
  }
  if (p.startsWith('/static/')) {
    const rel = decodeURIComponent(p.slice('/static/'.length));
    const file = path.resolve(STATIC, rel);
    if (!file.startsWith(STATIC + path.sep) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) {
      res.writeHead(404); res.end(); return;
    }
    res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
    fs.createReadStream(file).pipe(res);
    return;
  }
  const sendJson = (obj) => {
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify(obj));
  };
  if (p === '/api/auth/state') return sendJson({ logged_in: true, device: 'mac', is_viewer: false, mode: 'owner' });
  if (p === '/api/space/bootstrap') return sendJson({ auth: { logged_in: true, device: 'mac', is_viewer: false, mode: 'owner' } });
  if (p.startsWith('/api/music/cover/')) {
    res.writeHead(200, { 'content-type': 'image/svg+xml' });
    res.end('<svg xmlns="http://www.w3.org/2000/svg" width="160" height="160"><rect width="160" height="160" fill="#5b4a78"/></svg>');
    return;
  }
  if (p.startsWith('/api/music/lyrics/')) {
    return sendJson({ synced: true, lines: [{ t: 5000, text: 'line 1' }, { t: 10000, text: 'line 2' }] });
  }
  return sendJson({ ok: true, items: [], threads: [], songs: [], events: [], messages: [] });
});

await new Promise((r) => server.listen(0, '127.0.0.1', r));
const BASE = `http://127.0.0.1:${server.address().port}`;
const browser = await launchChromium();

const SEED = (appearance = 'dark') => {
  try {
    localStorage.setItem('hakoniwa.music.v1', JSON.stringify({
      queue: [{ id: 'demo-1', title: 'モニタリング (Cover)', artist: '鹿乃さあ', coverArt: 'demo-1', duration: 210 }],
      index: 0,
      position: 12,
      savedAt: Date.now(),
    }));
    localStorage.setItem('hk.space.appearance', appearance);
  } catch {}
};

try {
  // 1. Cold Talk with music playing in dist mode: top-left widget, hover tooltip, popover & error toast
  {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
    await ctx.addInitScript(SEED, 'dark');
    const page = await ctx.newPage();
    await page.goto(`${BASE}/?fixture=1#/space/talk`, { waitUntil: 'networkidle' });
    await page.waitForSelector('.hk-space-root', { timeout: 15000 });
    await page.waitForTimeout(300);

    const topState = await page.evaluate(() => {
      const tb = document.querySelector('.sp-topbar').getBoundingClientRect();
      const tl = document.querySelector('.sp-top-left');
      const btn = document.querySelector('.spm-topline');
      const img = btn.querySelector('img').getBoundingClientRect();
      const cap = document.querySelector('.sp-topbar .spm-capsule');
      return {
        tbH: Math.round(tb.height),
        tlH: Math.round(tl.getBoundingClientRect().height),
        btnBorder: getComputedStyle(btn).borderTopStyle,
        imgW: Math.round(img.width),
        imgH: Math.round(img.height),
        rightCapDisplay: getComputedStyle(cap).display,
      };
    });
    assert.ok(topState.tbH <= 68, `topbar exploded: ${topState.tbH}px`);
    assert.equal(topState.tlH, 36, `sp-top-left must lock at 36px, got ${topState.tlH}px`);
    assert.equal(topState.btnBorder, 'none', 'spm-topline must not fall back to native outset button');
    assert.ok(topState.imgW <= 34 && topState.imgH <= 34, `cover img oversized: ${topState.imgW}x${topState.imgH}`);
    assert.equal(topState.rightCapDisplay, 'none', 'desktop hover device must hide duplicate top-right music capsule');

    // Hovering .spm-topline must NOT show redundant shared tooltip over sidebar
    await page.locator('.spm-topline').hover();
    await page.waitForTimeout(150);
    const tipOn = await page.evaluate(() => document.querySelector('.sp-top-tip')?.classList.contains('is-on'));
    assert.equal(tipOn, false, 'hovering .spm-topline must not trigger redundant .sp-top-tip');

    // Clicking .spm-topline opens styled music popover immediately
    await page.locator('.spm-topline').click();
    await page.waitForTimeout(200);
    const popRect = await page.evaluate(() => document.querySelector('.os-music-popover').getBoundingClientRect().toJSON());
    assert.ok(popRect.width >= 300 && popRect.height >= 260 && popRect.top >= 48, `music popover broken: ${JSON.stringify(popRect)}`);

    // Error toast must remain centered pill below topbar (not hijacked by app.css .error)
    const toastCheck = await page.evaluate(() => {
      const host = document.getElementById('toast-host');
      host.className = 'toast-pop error';
      host.textContent = '测试错误提示';
      host.setAttribute('data-open', 'true');
      const st = getComputedStyle(host);
      const r = host.getBoundingClientRect();
      return {
        top: Math.round(r.top),
        centerDelta: Math.round(Math.abs((r.left + r.right) / 2 - window.innerWidth / 2)),
        radius: parseFloat(st.borderTopLeftRadius),
      };
    });
    assert.ok(toastCheck.top >= 52, `toast covers topbar: top=${toastCheck.top}px`);
    assert.ok(toastCheck.centerDelta <= 4, `error toast not centered (hijacked by .error margin): delta=${toastCheck.centerDelta}px`);
    assert.ok(toastCheck.radius >= 20, `error toast lost pill radius: ${toastCheck.radius}px`);
    await ctx.close();
  }

  // 2. Music posture CSS cascade order in dist mode (boot < space-music < boot-clear) + no duplicate os-music.css
  {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
    await ctx.addInitScript(SEED, 'dark');
    const page = await ctx.newPage();
    await page.goto(`${BASE}/?fixture=1#/space/music`, { waitUntil: 'networkidle' });
    await page.waitForSelector('.spm-root', { timeout: 15000 });
    await page.waitForTimeout(400);

    const cascade = await page.evaluate(() => {
      const links = [...document.querySelectorAll('link[rel="stylesheet"]')].map((l) => l.getAttribute('href') || '');
      const stage = document.querySelector('.sp-lyrics-stage');
      const scroller = document.querySelector('.sp-lyrics-scroller');
      return {
        bootIdx: links.findIndex((h) => /\/boot-[^/]+\.css$/.test(h)),
        musicIdx: links.findIndex((h) => h.includes('space-music')),
        clearIdx: links.findIndex((h) => /\/boot-clear-[^/]+\.css$/.test(h)),
        osMusicLinks: links.filter((h) => h.includes('os-music')),
        mask: stage ? (getComputedStyle(stage).maskImage || getComputedStyle(stage).webkitMaskImage) : '',
        gap: scroller ? getComputedStyle(scroller).gap : '',
      };
    });
    assert.ok(cascade.bootIdx >= 0 && cascade.musicIdx > cascade.bootIdx && cascade.clearIdx > cascade.musicIdx,
      `broken CSS cascade order: ${JSON.stringify(cascade)}`);
    assert.equal(cascade.osMusicLinks.length, 0, `unexpected extra os-music links in dist mode: ${cascade.osMusicLinks}`);
    assert.equal(cascade.mask, 'none', `space.css overrode .sp-lyrics-stage maskImage: ${cascade.mask}`);
    assert.equal(cascade.gap, '32px', `space.css overrode .sp-lyrics-scroller gap: ${cascade.gap}`);
    await ctx.close();
  }

  // 3. Light mode contrast (Projects Prism tabs + primary btn, top-left uniform hover, Sanctuary tabs)
  {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
    await ctx.addInitScript(SEED, 'light');
    const page = await ctx.newPage();
    await page.goto(`${BASE}/?fixture=1#/space/projects`, { waitUntil: 'networkidle' });
    await page.waitForSelector('.sp-prism-tab', { timeout: 15000 });
    await page.waitForTimeout(300);

    const prismCheck = await page.evaluate(() => {
      const inactiveTab = [...document.querySelectorAll('.sp-prism-tab')].find((b) => !b.classList.contains('is-active'));
      const primary = document.querySelector('.sp-prism-primary');
      const parseLum = (rgb) => {
        const m = rgb.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
        return m ? (+m[1] + +m[2] + +m[3]) / 3 : 255;
      };
      return {
        tabColor: getComputedStyle(inactiveTab).color,
        tabLum: parseLum(getComputedStyle(inactiveTab).color),
        btnColor: getComputedStyle(primary).color,
        btnLum: parseLum(getComputedStyle(primary).color),
      };
    });
    assert.ok(prismCheck.tabLum < 150, `light mode prism tab text too pale: ${prismCheck.tabColor}`);
    assert.ok(prismCheck.btnLum > 220, `light mode prism primary button text should be white on dark amber: ${prismCheck.btnColor}`);

    await page.locator('.spm-topline').hover();
    await page.waitForTimeout(150);
    const tlBg = await page.evaluate(() => getComputedStyle(document.querySelector('.sp-top-left .spm-topline')).backgroundColor);
    assert.equal(tlBg, 'rgba(0, 0, 0, 0)', `light mode .spm-topline hover double-stacked background: ${tlBg}`);

    // Direct entry to growth loads space-growth.css and removes dark text-shadow in light mode
    await page.goto(`${BASE}/?fixture=1#/space/growth`, { waitUntil: 'networkidle' });
    await page.waitForSelector('.sp-growth .sp-growth-title', { timeout: 15000 });
    await page.waitForTimeout(250);
    const growthCheck = await page.evaluate(() => {
      const title = document.querySelector('.sp-growth .sp-growth-title');
      const cssLoaded = Boolean(document.querySelector('link[href*="space-growth"]')?.sheet);
      return { cssLoaded, shadow: getComputedStyle(title).textShadow };
    });
    assert.equal(growthCheck.cssLoaded, true, 'growth posture must load space-growth.css');
    assert.equal(growthCheck.shadow, 'none', `light mode growth title kept dark text-shadow: ${growthCheck.shadow}`);
    await ctx.close();
  }

  // 4. Mobile 390px cold load with music in queue: top-left hidden, topbar compact
  {
    const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce', hasTouch: true });
    await ctx.addInitScript(SEED, 'dark');
    const page = await ctx.newPage();
    await page.goto(`${BASE}/?fixture=1#/space/talk`, { waitUntil: 'networkidle' });
    await page.waitForSelector('.hk-space-root', { timeout: 15000 });
    await page.waitForTimeout(300);

    const mob = await page.evaluate(() => ({
      tbH: Math.round(document.querySelector('.sp-topbar').getBoundingClientRect().height),
      tlDisplay: getComputedStyle(document.querySelector('.sp-top-left')).display,
      overflow: document.documentElement.scrollWidth - window.innerWidth,
    }));
    assert.ok(mob.tbH <= 64, `mobile topbar exploded: ${mob.tbH}px`);
    assert.equal(mob.tlDisplay, 'none', 'mobile must hide .sp-top-left');
    assert.ok(mob.overflow <= 2, `mobile horizontal overflow: ${mob.overflow}px`);
    await ctx.close();
  }

  console.log('space_ui_chrome_invariants PASS');
} finally {
  await browser.close();
  server.close();
}
