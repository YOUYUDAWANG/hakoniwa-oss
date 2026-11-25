// 桌面形态逐个 app 打开，算每段可见文字和它实际背景的对比度，列出不到 4.5:1（大字 3:1）的。
// 背景沿祖先往上找第一个不透明（或半透明叠加）的底色；渐变、图片底的跳过（算不准）。
// 用法：node tests/contrast_sweep.mjs <base> <day|night>   最后一行输出 JSON {fails, checked}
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
const [, , BASE, THEME = 'night'] = process.argv;
const APPS = ['助手', '今天', '目标', '项目', '人', '邮件', '钱', '健康', '回忆', '音乐', '设备与服务', '设置'];
const CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const b = await loadChromium().launch({ executablePath: fs.existsSync(CHROME) ? CHROME : undefined });
const ctx = await b.newContext({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
await ctx.addInitScript(() => { localStorage.setItem('hk-form', 'os'); });
const p = await ctx.newPage();
await p.goto(`${BASE}/#/os`);
await whenDesktopRoot(p);
await p.evaluate((t) => { document.querySelector('.nijika-os-root').dataset.osTheme = t; }, THEME);

const fails = [];
let checked = 0;
for (const app of APPS) {
  await p.evaluate(() => { const wm = window.__nijikaOS?.wm; if (wm) for (const id of [...wm.openSet]) wm.close(id); });
  await p.evaluate((n) => { const x = [...document.querySelectorAll('.os-dock button, .os-dock-item')].find((y) => (y.getAttribute('aria-label') || y.title || y.textContent).trim().startsWith(n)); x?.click(); }, app);
  await p.waitForTimeout(900);
  const r = await p.evaluate((appName) => {
    const parse = (s) => { if (!/^rgba?\(/.test(s)) return 'skip'; const m = s.match(/[\d.]+/g); return m ? m.map(Number) : null; };   // oklab()/color() 等算不准，跳过
    const lum = ([r, g, b]) => { const f = (c) => { c /= 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
    const blend = (top, under) => { const a = top[3] ?? 1; return [0, 1, 2].map((i) => top[i] * a + under[i] * (1 - a)); };
    const bgOf = (el) => {
      const layers = [];
      for (let n = el; n; n = n.parentElement) {
        const cs = getComputedStyle(n);
        if (cs.backgroundImage && cs.backgroundImage !== 'none' && !/^linear-gradient\(rgba?\([^)]*\) 0%, rgba?\([^)]*\) 100%\)$/.test(cs.backgroundImage)) return null;   // 图片 / 复杂渐变：算不准
        const c = parse(cs.backgroundColor);
        if (c === 'skip') return null;
        if (c && (c[3] === undefined || c[3] > 0)) { layers.push(c); if (c[3] === undefined || c[3] >= 0.95) break; }
        if (n.classList?.contains('os-window')) { if (!layers.length || layers.at(-1)[3] < 0.95) layers.push(document.querySelector('.nijika-os-root')?.dataset.osTheme === 'night' ? [32, 30, 28] : [250, 248, 245]); break; }
      }
      if (!layers.length) return null;
      let acc = layers.at(-1).slice(0, 3);
      for (let i = layers.length - 2; i >= 0; i -= 1) acc = blend(layers[i], acc);
      return acc;
    };
    const w = document.querySelector('.os-window.is-focused');
    if (!w) return { out: [], n: 0 };
    const out = []; let n = 0; const seen = new Set();
    const walker = document.createTreeWalker(w, NodeFilter.SHOW_TEXT);
    for (let t = walker.nextNode(); t; t = walker.nextNode()) {
      const txt = t.textContent.trim(); if (txt.length < 2) continue;
      const el = t.parentElement; if (!el || seen.has(el)) continue; seen.add(el);
      const rect = el.getBoundingClientRect(); const cs = getComputedStyle(el);
      if (!rect.width || !rect.height || cs.visibility === 'hidden' || +cs.opacity === 0 || el.closest('[hidden]') || el.closest('[aria-hidden="true"]')) continue;
      if (el.closest('button:disabled, [disabled], .is-disabled')) continue;   // 禁用态不要求 4.5
      const fg = parse(cs.color); const bg = bgOf(el); if (!fg || fg === 'skip' || !bg) continue;
      let eff = fg; let o = 1; for (let k = el; k && k !== w; k = k.parentElement) o *= +getComputedStyle(k).opacity;
      if (o < 0.1) continue;   // 悬停才出现的操作按钮
      eff = blend([...fg.slice(0, 3), (fg[3] ?? 1) * o], bg);
      const a = lum(eff), c2 = lum(bg); const ratio = (Math.max(a, c2) + 0.05) / (Math.min(a, c2) + 0.05);
      const px = parseFloat(cs.fontSize); const bold = +cs.fontWeight >= 700;
      const need = px >= 24 || (bold && px >= 18.66) ? 3 : 4.5;
      n += 1;
      if (ratio < need) out.push({ app: appName, text: txt.slice(0, 24), cls: (el.className?.toString?.() || el.tagName).slice(0, 50), ratio: Math.round(ratio * 100) / 100, need, color: cs.color, bg: `rgb(${bg.map(Math.round).join(',')})` });
    }
    return { out, n };
  }, app);
  fails.push(...r.out); checked += r.n;
}
await b.close();
console.log(JSON.stringify({ fails, checked }));
