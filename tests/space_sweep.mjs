// 新空间 9 个姿态 + 设置页真浏览器点穿巡检（2026-11-19）。
// 由 tests/test_ui_sweep.py 拉起带测试库的真服务后调用，收集 pageerror、console error 与程序值泄漏。
import { createRequire } from 'node:module';
import fs from 'node:fs';
import path from 'node:path';

const require = createRequire(import.meta.url);
function loadChromium() {
  const tries = ['playwright-core', 'playwright'];
  const cache = path.join(process.env.HOME || '', '.bun/install/cache');
  if (fs.existsSync(cache)) {
    for (const d of fs.readdirSync(cache).filter((x) => /^playwright(-core)?@/.test(x)).sort().reverse()) {
      tries.push(path.join(cache, d));
    }
  }
  for (const t of tries) { try { return require(t).chromium; } catch { /* next */ } }
  throw new Error('找不到 playwright-core');
}

const BASE = process.argv[2];
const CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const POSTURES = [
  ['1', 'desk', '.sp-desk-column, .sp-desk-posture'],
  ['2', 'music', '.spm-root'],
  ['3', 'talk', '.sp-ask'],
  ['4', 'calendar', '.sp-cal-posture'],
  ['6', 'economy', '.sp-obs-column'],
  ['7', 'projects', '.sp-obs-column'],
  ['8', 'review', '.sp-rev-posture'],
  ['', 'fleet', '.sp-obs-column'],
  ['', 'growth', '.sp-growth'],
];
const LEAK_RE = /\bundefined\b|\bNaN\b|\[object Object\]/;

const chromium = loadChromium();
const browser = await chromium.launch({
  executablePath: fs.existsSync(CHROME) ? CHROME : undefined,
  headless: true,
});
const errors = [];
const visited = [];
let cur = 'boot';
const settle = (page) => page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(r, 150)))));

try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(`${cur}: ${String(e).slice(0, 200)}`));
  page.on('console', (m) => {
    if (m.type() === 'error' && !/Failed to load resource|net::|404|401|503/.test(m.text())) {
      errors.push(`${cur}: ${m.text().slice(0, 200)}`);
    }
  });

  await page.goto(`${BASE}/#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.hk-space-root', { timeout: 20000 });

  for (const [key, id, selector] of POSTURES) {
    cur = id;
    await page.evaluate(() => { if (document.activeElement instanceof HTMLElement) document.activeElement.blur(); });
    if (key) await page.keyboard.press(key);
    else {
      await page.locator('.sp-more-nav-btn').click();
      await page.locator(`[data-launch="${id}"]`).click();
    }
    await page.waitForSelector(selector, { timeout: 8000 });
    await settle(page);
    const check = await page.evaluate(() => {
      const root = document.querySelector('.hk-space-root');
      const txt = root?.innerText || '';
      return { posture: root?.dataset.board || root?.dataset.posture || '', len: txt.trim().length, txt };
    });
    if (check.posture !== id) errors.push(`${id}: 实际进入了 ${check.posture || '空页面'}`);
    if (!check.len) errors.push(`${id}: 页面文本为空`);
    const leak = check.txt.match(LEAK_RE);
    if (leak) errors.push(`${id}: 漏出程序值「${leak[0]}」`);
    visited.push(id);
  }

  cur = 'settings';
  await page.click('.sp-settings-link');
  await page.waitForSelector('dialog.sp-settings[open] #sp-settings-theme, dialog.sp-settings[open] [role="tablist"]', { timeout: 10000 });
  await settle(page);
  const settingsText = await page.evaluate(() => document.querySelector('dialog.sp-settings[open]')?.innerText || '');
  if (!settingsText.trim().length) errors.push('settings: 页面文本为空');
  const sleak = settingsText.match(LEAK_RE);
  if (sleak) errors.push(`settings: 漏出程序值「${sleak[0]}」`);

  console.log(JSON.stringify({ errors, coverage: { postures: visited.length, settings: true }, visited }));
} finally {
  await browser.close();
}
