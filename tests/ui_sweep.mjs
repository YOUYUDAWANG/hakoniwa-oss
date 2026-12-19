// 桌面形态点一遍：每个 app 打开 → 切遍分段标签 → 点开第一条详情 → 点「只展开不提交」的按钮 → 返回；
// 再在「今天」里把一条约定点「做到了」。收集页面报错，最后一行输出 JSON：{errors, coverage}。
// 由 tests/test_ui_sweep.py 起一个真服务（测试库 + 种子数据）后调用。2026-11-09：「做到了」每次报
// onFlush is not a function 一直没被发现，原有无头测试的假后端只回空数据，走不到这些代码。
import { createRequire } from 'node:module';
import fs from 'node:fs';
import path from 'node:path';

import { whenDesktopRoot } from './desktop_ready.mjs';

const require = createRequire(import.meta.url);
function loadChromium() {
  const tries = ['playwright-core', 'playwright'];
  const cache = path.join(process.env.HOME || '', '.bun/install/cache');
  if (fs.existsSync(cache)) for (const d of fs.readdirSync(cache).filter((x) => /^playwright(-core)?@/.test(x)).sort().reverse()) tries.push(path.join(cache, d));
  for (const t of tries) { try { return require(t).chromium; } catch { /* 下一个 */ } }
  throw new Error('找不到 playwright-core');
}

const BASE = process.argv[2];
const APPS = ['虹夏', '今天', '目标', '项目', '人', '邮件', '钱', '健康', '回忆', '音乐', '设备与服务', '设置'];
const SAFE = ['编辑', '记进展', '记一次往来', '导入 CSV', '我来定…', '结案…', '收起', '展开全文', '照片墙', '时间线', '全部', '个人', '公司'];
const CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const chromium = loadChromium();
const b = await chromium.launch({ executablePath: fs.existsSync(CHROME) ? CHROME : undefined });
const ctx = await b.newContext({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
await ctx.addInitScript(() => { localStorage.setItem('hk-form', 'os'); });
const p = await ctx.newPage();
let cur = 'boot';
const errors = [];
const coverage = { apps: 0, tabs: 0, details: 0, safe: 0, done: false };
p.on('pageerror', (e) => errors.push(`${cur}: ${String(e).slice(0, 200)}`));
p.on('console', (m) => { if (m.type() === 'error' && !/Failed to load resource|net::|404|401|503/.test(m.text())) errors.push(`${cur}: ${m.text().slice(0, 200)}`); });
await p.goto(`${BASE}/#/os`);
await whenDesktopRoot(p);

const openApp = (name) => p.evaluate((n) => {
  const x = [...document.querySelectorAll('.os-dock button, .os-dock-item')].find((y) => (y.getAttribute('aria-label') || y.title || y.textContent).trim().startsWith(n));
  x?.click();
  return !!x;
}, name);
const inWin = (fn, arg) => p.evaluate(fn, arg);

const T0 = Date.now(); const lap = {};
for (const app of APPS) {
  cur = app; const t1 = Date.now();
  await p.evaluate(() => { const wm = window.__nijikaOS?.wm; if (wm) for (const id of [...wm.openSet]) wm.close(id); });   // 一次只开一个，别把前面的窗口也点一遍
  await p.waitForTimeout(150);
  if (!(await openApp(app))) continue;
  await p.waitForTimeout(500);
  // 点了 Dock 必须真的有窗口出来（2026-11-09：干净桌面后点「虹夏」什么都不发生，只数「点到了」没发现）
  if (await p.evaluate(() => (window.__nijikaOS?.wm?.openSet?.size || 0) > 0 || !!document.querySelector('.om-root.is-expanded, .os-launchpad:not([hidden]), .os-launchpad.is-open'))) coverage.apps += 1;
  else errors.push(`${app}: 点了 Dock 没有窗口打开`);
  await p.waitForTimeout(450);
  // 默认窗口尺寸下控件不许被裁掉一截（2026-11-09：对话流第一条消息的悬停胶囊浮在上方，被流的顶边裁掉三分之一）
  for (const c of await p.evaluate(() => {
    const w = document.querySelector('.os-window.is-focused'); if (!w) return [];
    const out = [];
    for (const el of w.querySelectorAll('button, a[href], input, select, textarea')) {
      const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
      if (!r.width || !r.height || cs.visibility === 'hidden' || el.closest('[hidden]')) continue;
      for (let n = el.parentElement; n && n !== w.parentElement; n = n.parentElement) {
        const ns = getComputedStyle(n); if (ns.overflowX === 'visible' && ns.overflowY === 'visible') continue;
        const nr = n.getBoundingClientRect();
        const cut = (a0, a1, b0, b1) => a0 < b0 - 1 && a1 > b0 + 1 || a1 > b1 + 1 && a0 < b1 - 1;   // 跨在边上：一部分露、一部分被裁
        const sx = ['auto', 'scroll'].includes(ns.overflowX) && n.scrollWidth > n.clientWidth;
        const sy = ['auto', 'scroll'].includes(ns.overflowY) && n.scrollHeight > n.clientHeight;
        if ((!sx && cut(r.left, r.right, nr.left, nr.right)) || (!sy && cut(r.top, r.bottom, nr.top, nr.bottom))) {
          out.push(`${(el.getAttribute('aria-label') || el.textContent || el.tagName).trim().slice(0, 16)} 被 ${(n.className?.toString?.() || n.tagName).slice(0, 30)} 裁掉一截`);
          break;
        }
      }
    }
    return out;
  })) errors.push(`${app}: ${c}`);
  const nTabs = await inWin(() => document.querySelectorAll('.os-window.is-focused .os-segmented-bar button').length);
  for (let i = -1; i < nTabs; i += 1) {
    cur = `${app} 标签${i + 1}`;
    if (i >= 0) {
      await inWin((k) => document.querySelectorAll('.os-window.is-focused .os-segmented-bar button')[k]?.click(), i);
      coverage.tabs += 1;
      await p.waitForTimeout(250);
    }
    if (await inWin(() => {
      const w = document.querySelector('.os-window.is-focused');
      const x = w && [...w.querySelectorAll('.os-item-card, .os-tx-row, .os-studio-card, .os-timeline-card, button.os-person-row')].find((y) => !y.closest('[hidden]'));
      x?.click();
      return !!x;
    })) coverage.details += 1;
    await p.waitForTimeout(300);
    coverage.safe += await inWin(async (safe) => {
      const w = document.querySelector('.os-window.is-focused');
      if (!w) return 0;
      const btns = [...w.querySelectorAll('button')].filter((y) => !y.closest('[hidden]') && safe.includes(y.textContent.trim())).slice(0, 6);
      for (const btn of btns) { btn.click(); await new Promise((r) => setTimeout(r, 60)); }
      return btns.length;
    }, SAFE);
    // 界面文字里不许漏出程序值（2026-11-09：今天页显示过「原待办 #undefined」）
    const leak = await inWin(() => { const t = document.querySelector('.os-window.is-focused')?.innerText || ''; const m = t.match(/\bundefined\b|\bNaN\b|\[object Object\]/); return m ? t.slice(Math.max(0, m.index - 20), m.index + 20).replace(/\s+/g, ' ') : null; });
    if (leak) errors.push(`${cur}: 界面文字漏出程序值「${leak}」`);
    await inWin(() => [...document.querySelectorAll('.os-drawer-back, .os-drawer-close')].find((x) => !x.closest('[hidden]'))?.click());
    await p.waitForTimeout(100);
  }
  lap[app] = Date.now() - t1;
}

// 业务状态变化：在「今天」把一条约定点「做到了」（庆祝提示在 180ms 后触发，多等一会儿）
cur = '今天 做到了';
await openApp('今天');
await p.waitForTimeout(900);
await inWin(() => document.querySelector('.os-window.is-focused .os-segmented-bar button')?.click());
await p.waitForTimeout(500);
coverage.done = await inWin(() => {
  const btn = [...document.querySelectorAll('.os-window.is-focused button')].find((y) => y.textContent.trim() === '做到了' && !y.closest('[hidden]'));
  btn?.click();
  return !!btn;
});
await p.waitForTimeout(1500);

// 键盘：在 Dock 上回车打开窗口，焦点要进窗口；Esc 收起后回到那个 Dock 图标（2026-11-09：焦点留在 Dock，Tab 进不了窗口；
// 干净桌面绕过 wm.close()，焦点掉到 body）
cur = '键盘开关窗口';
await p.evaluate(() => { const wm = window.__nijikaOS?.wm; if (wm) for (const id of [...wm.openSet]) wm.close(id); });
await p.waitForTimeout(400);
// 前面点过很多东西，Tab 一路走过去不稳定；直接把焦点放到 Dock 的「钱」上（Dock 能被 Tab 到在单独巡检里验过）
const onDock = await p.evaluate(() => {
  const x = [...document.querySelectorAll('.os-dock-item')].find((y) => /钱/.test(y.getAttribute('aria-label') || y.title || y.textContent || ''));
  x?.focus();
  return document.activeElement === x && !!x;
});
if (!onDock) errors.push(`${cur}: 没法把焦点放到 Dock 上的「钱」`);
else {
  await p.keyboard.press('Enter'); await p.waitForTimeout(1200);
  if (!(await p.evaluate(() => !!document.activeElement?.closest('.os-window')))) errors.push(`${cur}: 回车打开窗口后焦点没进窗口`);
  // design-system.md:69（ACT-502）：Esc 只关最上层临时弹层，不退专注窗口；⌘W / Ctrl+W 收起专注窗口并把焦点还给 Dock
  await p.keyboard.press('Escape'); await p.waitForTimeout(300);
  if (!(await p.evaluate(() => (window.__nijikaOS?.wm?.openSet?.size || 0) > 0))) errors.push(`${cur}: Esc 不应直接关闭专注窗口`);
  const mod = process.platform === 'darwin' ? 'Meta' : 'Control';
  await p.keyboard.press(`${mod}+w`); await p.waitForTimeout(800);
  if (!(await p.evaluate(() => !!document.activeElement?.matches?.('.os-dock-item')))) errors.push(`${cur}: ⌘W 收起窗口后焦点没回到 Dock`);
}

await b.close();
console.log(JSON.stringify({ errors, coverage, lap, total: Date.now() - T0 }));
