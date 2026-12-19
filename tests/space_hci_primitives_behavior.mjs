// Wave 5 HCI 原语真实 Chrome 端到端行为回归测试（含 Grok 4.7 异构审查全部反例覆盖）：
// 1) 浮层碰撞定位与视口裁剪（music-art-popover + placeMenu + offsetTop=120 坐标系 + overflow:hidden 裁剪 + ResizeObserver 卸载）；
// 2) confirmDialog / sheet / 菜单 安全焦点归还（含卸载/disabled/hidden/aria-hidden 触发器 + 连续弹窗 + onClose 开新层）、
//    防 relatedTarget===null 死循环、LIFO 叠层与独立曲绘/歌单分层 Escape、真实 CDP IME + 40ms 保护窗防误关；
// 3) 全局搜索 ⌘K（search-jump + cellar-dialog）：gjz/ryy/kbz 词首跳字 + 9 组负例清零 + 严格 WAI-ARIA 1.2 combobox/listbox；
// 4) 移动端 390x844 visualViewport 软键盘（Android 模式 A + iOS 同步收缩模式 B + 地址栏防误判 + 听歌页 --sp-dock-lift + .sp-omni-idle-hint 隐藏）。
// 用法：node tests/space_hci_primitives_behavior.mjs [shotsDir]
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';
import { computeFixedPopoverPosition } from '../hakoniwa/static/space/overlay-primitives.js';
import { commandScore, createSearchCatalog, matchJumpTargets } from '../hakoniwa/static/space/search-jump.js';
import { POSTURES } from '../hakoniwa/static/space/space-postures.js';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOTS_DIR = process.argv[2] ? path.resolve(process.argv[2]) : '';
if (SHOTS_DIR) fs.mkdirSync(SHOTS_DIR, { recursive: true });

// ===== 0. 纯函数算法与碰撞几何不变量（Node 同步确定性校验） =====
{
  const noop = () => {};
  const { jumpTargets } = createSearchCatalog({
    postures: POSTURES,
    switchPosture: noop,
    openFinance: noop,
    openNewEvent: noop,
    openCompose: noop,
    openSettings: noop,
  });
  const targets = jumpTargets();
  for (const [abbr, expectLabel] of [
    ['gjz', '经济'],
    ['ryy', '复盘'],
    ['hz', '画桌'],
    ['ml', '经济'],
    ['jyb', '记一笔'],
    ['jrc', '记日程'],
    ['gzt', '工坊'],
    ['hbz', '换壁纸'],
  ]) {
    const hits = matchJumpTargets(abbr, targets);
    assert.ok(hits.length > 0, `缩写「${abbr}」应命中直达项`);
    assert.equal(hits[0].label, expectLabel, `缩写「${abbr}」首位应为「${expectLabel}」，实测 ${JSON.stringify(hits.map((h) => h.label))}`);
  }
  // Grok 4.7 全部 9 组负例：绝不允许普通短词/叠字/音节碎片误命中直达
  for (const neg of ['今天晚饭吃什么呀', 'zzzzz', '看看', 'st', 'cd', 'piao', 'suan', 'hi', 'zh']) {
    const got = matchJumpTargets(neg, targets);
    assert.deepEqual(got, [], `负例「${neg}」不应误命中本地直达，实测 ${JSON.stringify(got.map((x) => x.label))}`);
  }
  assert.ok(commandScore('kan bi zhi', 'kbz') >= 0.78, '严格词首跳字应达高置信分');
  assert.equal(commandScore('code', 'cd'), 0, '禁止任意字内跳字得分');
  assert.equal(commandScore('看图', '看看'), 0, '禁止叠字转置跳步得分');

  const flipped = computeFixedPopoverPosition({
    anchorRect: { left: 340, right: 380, top: 790, bottom: 825, width: 40, height: 35 },
    popWidth: 220,
    popHeight: 240,
    preferredSide: 'bottom',
    align: 'end',
    edgePad: 8,
    viewport: { left: 0, top: 0, width: 390, height: 844 },
  });
  assert.equal(flipped.side, 'top', '底部空间不足时应自动上翻');
  assert.ok(flipped.left >= 8 && flipped.left + flipped.width <= 382, `右边界贴边不应溢出: ${JSON.stringify(flipped)}`);

  // P1-4 反例：非零 visualViewport.offsetTop=120 时，锚点先叠加 offsetTop 再做安全区碰撞，留在 top 侧不误翻
  const offsetPos = computeFixedPopoverPosition({
    anchorRect: { left: 20, right: 120, top: 300, bottom: 340, width: 100, height: 40 },
    popWidth: 220,
    popHeight: 180,
    preferredSide: 'top',
    align: 'start',
    offset: 8,
    edgePad: 8,
    viewport: { left: 0, top: 120, width: 390, height: 460 },
  });
  assert.equal(offsetPos.side, 'top', `offsetTop=120 锚点视觉 top=300 上方充足时应留在 top 侧: ${JSON.stringify(offsetPos)}`);
  assert.equal(offsetPos.top, 232, `offsetTop=120 平移坐标系 top 应为 420-8-180=232: ${JSON.stringify(offsetPos)}`);

  const kbFit = computeFixedPopoverPosition({
    anchorRect: { left: 280, right: 360, top: 700, bottom: 732, width: 80, height: 32 },
    hostRect: { left: 8, right: 382, top: 650, bottom: 830, width: 374, height: 180 },
    popWidth: 374,
    popHeight: 640,
    preferredSide: 'top',
    centerX: true,
    edgePad: 8,
    minTop: 52,
    maxHeight: 640,
    viewport: { left: 0, top: 0, width: 390, height: 460 },
  });
  assert.ok(kbFit.top >= 52 && kbFit.top + kbFit.maxHeight <= 452, `软键盘收缩至 460px 时浮层应完整落在可视区内: ${JSON.stringify(kbFit)}`);
}

// ===== 1. 本地静态与接口 mock 服务 =====
const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Wave 5 HCI Primitives</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<style>html,body{margin:0;background:#141210}</style>
<div id="toast-host" popover="manual"></div>
<div id="host"></div>
<script>
  window.__roStats = { created: 0, disconnected: 0 };
  const NativeRO = window.ResizeObserver;
  window.ResizeObserver = class TrackedRO extends NativeRO {
    constructor(cb) { super(cb); window.__roStats.created += 1; }
    disconnect() { window.__roStats.disconnected += 1; return super.disconnect(); }
  };
</script>
<script type="module">
  import spaceView from '/static/space/space-shell.js';
  try {
    await spaceView(document.getElementById('host'));
    document.documentElement.dataset.spaceReady = '1';
  } catch (err) {
    document.documentElement.dataset.spaceError = String(err && (err.stack || err));
  }
</script>`;

const TYPES = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.webp': 'image/webp',
  '.woff2': 'font/woff2',
};
const artSvg = (c1, c2, title) => `<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="800" viewBox="0 0 1280 800">
  <defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="${c1}"/><stop offset="100%" stop-color="${c2}"/></linearGradient></defs>
  <rect width="1280" height="800" fill="url(#g)"/>
  <circle cx="860" cy="360" r="180" fill="#fffdf8" fill-opacity="0.18"/>
  <text x="860" y="380" text-anchor="middle" font-size="40" font-weight="700" fill="#fffdf8">${title}</text>
</svg>`;
const songs = [
  { id: 's1', title: '星座になれたら', artist: '結束バンド', album: '結束バンド', albumId: 'a1', artistId: 'ar1', duration: 258, starred: true, by: 'user', coverArt: 'c1' },
  { id: 's2', title: 'ギターと孤独と蒼い惑星', artist: '結束バンド', album: '結束バンド', albumId: 'a1', artistId: 'ar1', duration: 228, starred: false, by: 'user', coverArt: 'c1' },
];
const ART_ITEMS = [{ image_id: 101, work_id: 11, variant: 'character-auto', style_key: 'film', style_label: '胶片水彩', label: '原作角色 · 胶片水彩', width: 1536, height: 1024, starred: true, is_cover: true, url: '/api/atelier/images/101/image', thumb_url: '/api/atelier/images/101/image?thumb=1', archived: false }];

let bubbleCalls = 0;
let forceSearchFail = false;
const server = http.createServer((req, res) => {
  const u = new URL(req.url || '/', 'http://127.0.0.1');
  if (u.pathname === '/') { res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' }); return res.end(HTML); }
  if (u.pathname === '/mock/wallpaper.svg' || u.pathname.startsWith('/api/music/cover/') || u.pathname.startsWith('/api/atelier/images/')) {
    res.writeHead(200, { 'Content-Type': 'image/svg+xml' }); return res.end(artSvg('#1e293b', '#7c4a32', 'HAKONIWA'));
  }
  if (u.pathname === '/api/chat/bubble' && req.method === 'POST') {
    bubbleCalls += 1;
    res.writeHead(200, { 'Content-Type': 'application/json' });
    return res.end(JSON.stringify({ reply: '收到', thread_id: 1 }));
  }
  if (u.pathname === '/api/music') {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    return res.end(JSON.stringify({ configured: true, now: songs[0], queue: songs, home: { recent: [], newest: [], frequent: [], playlists: [{ id: 'p1', name: '深夜循环', songCount: 2 }] }, recent: songs, liked: songs, albums: [], playlists: [{ id: 'p1', name: '深夜循环', song_count: 2 }], artists: [], brought: [], status: { ok: true } }));
  }
  if (u.pathname.startsWith('/api/music/lyrics/')) {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    return res.end(JSON.stringify({ synced: true, lines: [{ t: 0, text: 'もうすぐ時計の針が重なる', sub: '时针与分针马上就要重合' }] }));
  }
  if (u.pathname.match(/^\/api\/music\/song-art\/[^/]+\/images$/)) {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    return res.end(JSON.stringify({ ok: true, images: ART_ITEMS, cover_image_id: 101, archived_count: 0, queue: [], active_jobs: 0 }));
  }
  if (u.pathname === '/api/music/song-art/settings') {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    return res.end(JSON.stringify({ ok: true, subject: 'character', cast: {}, count: 'auto', favorites: [], cast_catalog: [{ label: '孤独摇滚', units: [{ key: 'kessoku', label: '结束乐队', aliases: ['kessoku'], subunits: [], members: [{ name: '伊地知虹夏', aliases: ['nijika'] }] }] }], style: 'auto', style_pool: ['film'], favorite_styles: ['film'], style_fixed: 'film' }));
  }
  if (u.pathname === '/api/space/wallpaper') { res.writeHead(200, { 'Content-Type': 'application/json' }); return res.end(JSON.stringify({ url: '/mock/wallpaper.svg', revision: 'w1' })); }
  if (u.pathname === '/api/space/snapshot') { res.writeHead(200, { 'Content-Type': 'application/json' }); return res.end(JSON.stringify({ desk: { empty: true }, unread: 0, music: { now: songs[0] } })); }
  if (u.pathname === '/api/space/cellar/search') {
    if (forceSearchFail) {
      res.writeHead(503, { 'Content-Type': 'application/json' });
      return res.end(JSON.stringify({ error: 'unavailable' }));
    }
    res.writeHead(200, { 'Content-Type': 'application/json' });
    return res.end(JSON.stringify({ items: [] }));
  }
  if (u.pathname.startsWith('/static/')) {
    const file = path.resolve(STATIC, u.pathname.slice('/static/'.length));
    if (!file.startsWith(STATIC + path.sep) || !fs.existsSync(file)) { res.writeHead(404); return res.end('404'); }
    res.writeHead(200, { 'Content-Type': TYPES[path.extname(file)] || 'application/octet-stream' });
    return fs.createReadStream(file).pipe(res);
  }
  res.writeHead(200, { 'Content-Type': 'application/json' });
  res.end(JSON.stringify({ ok: true }));
});

await new Promise((r) => server.listen(0, '127.0.0.1', r));
const base = `http://127.0.0.1:${server.address().port}`;
const snap = async (page, name) => {
  if (!SHOTS_DIR) return;
  await page.screenshot({ path: path.join(SHOTS_DIR, name) });
};

const browser = await launchChromium();
const errors = [];

try {
  // ================= DESKTOP 1440x900 =================
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(`desktop: ${e.message}`));
  const cdp = await page.context().newCDPSession(page);
  await page.goto(`${base}/?fixture=1#/space/desk`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady === '1');
  await page.waitForFunction(() => Boolean(document.querySelector('link[data-hk-space-clear-css]')?.sheet));

  // --- 痛点 ③：⌘K 搜索缩写跳字、严格 WAI-ARIA 1.2 combobox/listbox、真实 CDP IME + 40ms 保护窗 ---
  const searchBtn = page.locator('.sp-topbar .sp-top-right [aria-label="搜索"]');
  await searchBtn.click();
  await page.waitForSelector('dialog.sp-search-dialog[open] .sp-search-input');

  // 空查询时只显示快捷动作：aria-expanded 应为 true，且快捷按钮不在 role="listbox" 内
  const emptyA11y = await page.evaluate(() => {
    const inp = document.querySelector('dialog.sp-search-dialog .sp-search-input');
    const lb = document.querySelector('dialog.sp-search-dialog [role="listbox"]');
    return {
      expanded: inp?.getAttribute('aria-expanded'),
      quickInsideListbox: Boolean(lb?.querySelector('.sp-search-quick-btn')),
    };
  });
  assert.equal(emptyA11y.expanded, 'true', '空查询弹出快捷动作时 aria-expanded 必须为 true');
  assert.equal(emptyA11y.quickInsideListbox, false, '快捷动作按钮严禁混入 role="listbox"');

  // 验证缩写正例与负例在浏览器实时渲染一致
  for (const [abbr, expectTop] of [['gjz', '经济'], ['ryy', '复盘'], ['hz', '画桌']]) {
    await page.locator('dialog.sp-search-dialog .sp-search-input').fill(abbr);
    const topText = await page.evaluate(() =>
      document.querySelector('dialog.sp-search-dialog .sp-search-section.is-local .sp-search-hit.is-jump strong')?.textContent?.trim() || ''
    );
    assert.equal(topText, expectTop, `1440 搜索输入「${abbr}」首位直达应为「${expectTop}」，实测「${topText}」`);
  }
  for (const neg of ['看看', 'st', 'cd', 'piao', 'hi', 'zh']) {
    await page.locator('dialog.sp-search-dialog .sp-search-input').fill(neg);
    const cnt = await page.locator('dialog.sp-search-dialog .sp-search-section.is-local .sp-search-hit.is-jump').count();
    assert.equal(cnt, 0, `1440 搜索负例「${neg}」不应出现直达项`);
  }

  // 验证失败恢复态不在 role="listbox" 内且清空悬空 aria-activedescendant
  await page.locator('dialog.sp-search-dialog .sp-search-input').fill('hz');
  await page.keyboard.press('ArrowDown');
  const a11y = await page.evaluate(() => {
    const inp = document.querySelector('dialog.sp-search-dialog .sp-search-input');
    const lb = document.querySelector('dialog.sp-search-dialog [role="listbox"]');
    const active = document.querySelector('dialog.sp-search-dialog .sp-search-hit.is-kb-active');
    const badChildren = [...(lb?.children || [])].filter((c) => !['group', 'option'].includes(c.getAttribute('role') || ''));
    return {
      inputRole: inp?.getAttribute('role'),
      autocomplete: inp?.getAttribute('aria-autocomplete'),
      expanded: inp?.getAttribute('aria-expanded'),
      controls: inp?.getAttribute('aria-controls'),
      listId: lb?.id,
      badDirectChildren: badChildren.length,
      activeId: active?.id,
      activeDescendant: inp?.getAttribute('aria-activedescendant'),
      activeRole: active?.getAttribute('role'),
      activeTabIndex: active?.getAttribute('tabindex'),
      activeSelected: active?.getAttribute('aria-selected'),
    };
  });
  assert.equal(a11y.inputRole, 'combobox');
  assert.equal(a11y.autocomplete, 'list');
  assert.equal(a11y.expanded, 'true');
  assert.equal(a11y.controls, a11y.listId);
  assert.equal(a11y.badDirectChildren, 0, 'role="listbox" 直接子节点仅允许 role="group" 或 role="option"');
  assert.equal(a11y.activeRole, 'option');
  assert.equal(a11y.activeTabIndex, '-1', 'option 必须移出 Tab 序（tabindex="-1"）');
  assert.equal(a11y.activeSelected, 'true');
  assert.equal(a11y.activeDescendant, a11y.activeId);
  await snap(page, 'after-01-search-kbz-1440.png');

  forceSearchFail = true;
  await page.locator('dialog.sp-search-dialog .sp-search-input').fill('不存在测试词');
  await page.waitForSelector('dialog.sp-search-dialog .sp-search-status:not([hidden]) .sp-btn', { timeout: 3000 });
  const failA11y = await page.evaluate(() => {
    const inp = document.querySelector('dialog.sp-search-dialog .sp-search-input');
    const lb = document.querySelector('dialog.sp-search-dialog [role="listbox"]');
    return {
      retryInsideListbox: Boolean(lb?.querySelector('.sp-empty-inline, .sp-btn')),
      activeDescendant: inp?.getAttribute('aria-activedescendant'),
    };
  });
  assert.equal(failA11y.retryInsideListbox, false, '失败恢复按钮必须移出 role="listbox"');
  assert.equal(failA11y.activeDescendant, null, '结果替换清空后 aria-activedescendant 必须同步清除');
  forceSearchFail = false;

  // 真实 CDP Input.imeSetComposition + 40ms 保护窗内真实 Escape：字不清空、窗不关闭、不误发问虹夏
  const beforeBubble = bubbleCalls;
  await page.locator('dialog.sp-search-dialog .sp-search-input').fill('');
  await page.locator('dialog.sp-search-dialog .sp-search-input').focus();
  await cdp.send('Input.imeSetComposition', { text: '看图', selectionStart: 2, selectionEnd: 2 });
  await page.keyboard.press('Escape');
  await page.keyboard.press('Enter');
  assert.equal(await page.locator('dialog.sp-search-dialog[open]').count(), 1, 'CDP 组字进行中按 Escape/Enter 不得关搜索窗');
  await cdp.send('Input.insertText', { text: '看图' });
  // 紧接在 40ms Safari 保护窗内立即触发真实受信 Escape（isTrusted: true）
  await page.evaluate(() => {
    const inp = document.querySelector('dialog.sp-search-dialog .sp-search-input');
    inp.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true, data: '看图' }));
  });
  await page.keyboard.press('Escape');
  const inGraceState = await page.evaluate(() => ({
    open: Boolean(document.querySelector('dialog.sp-search-dialog[open]')),
    val: document.querySelector('dialog.sp-search-dialog .sp-search-input')?.value || '',
  }));
  assert.equal(inGraceState.open, true, 'compositionend 后 40ms 保护窗内按真实 Esc 不得关闭搜索窗');
  assert.equal(inGraceState.val, '看图', 'compositionend 后 40ms 保护窗内按真实 Esc 不得清空 search 输入框');
  assert.equal(bubbleCalls, beforeBubble, 'IME 组字态按 Enter 不得误发问虹夏');
  await page.waitForTimeout(60); // 越过 40ms 保护窗
  await page.keyboard.press('Escape'); // 第 1 次清空输入
  assert.equal(await page.locator('dialog.sp-search-dialog .sp-search-input').inputValue(), '');
  await page.keyboard.press('Escape'); // 第 2 次关窗
  await page.waitForFunction(() => !document.querySelector('dialog.sp-search-dialog[open]'));
  const searchReturn = await page.evaluate(() => ({
    tag: document.activeElement?.tagName,
    ariaLabel: document.activeElement?.getAttribute?.('aria-label') || '',
  }));
  assert.equal(searchReturn.tag, 'BUTTON');
  assert.equal(searchReturn.ariaLabel, '搜索', `关搜索框后焦点必须精准回到「搜索」触发按钮，实测 ${JSON.stringify(searchReturn)}`);

  // --- 痛点 ②：confirmDialog / sheet 焦点归还（卸载/disabled/hidden/aria-hidden + 连续弹窗 + onClose 开新层 + 临时 tabindex 回收） ---
  await page.evaluate(async () => {
    const lib = await import('/static/lib.js');
    window.__afterConfirm = lib.confirmDialog('确认清空本地记录？', {
      detail: '确认后将无法撤回，按 Esc 或取消应归还焦点到原触发按钮。',
      destructive: true,
    });
  });
  await page.waitForSelector('dialog.ui-alert[open]');
  await snap(page, 'after-02-confirm-dialog-1440.png');
  // 40ms 保护窗内真实 Escape 不得误关 confirmDialog + relatedTarget===null focusout 不死循环
  await page.evaluate(() => {
    const dlg = document.querySelector('dialog.ui-alert[open]');
    dlg.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true, data: 'a' }));
    dlg.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true, data: 'a' }));
    for (let i = 0; i < 5; i += 1) {
      dlg.dispatchEvent(new FocusEvent('focusout', { bubbles: true, relatedTarget: null }));
    }
  });
  await page.keyboard.press('Escape');
  assert.equal(await page.locator('dialog.ui-alert[open]').count(), 1, 'confirmDialog 在 40ms 保护窗内按真实 Esc 不得关闭');
  await page.waitForTimeout(60);
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.ui-alert[open]'));

  // 4 种失活触发器（removed / disabled / hidden / aria-hidden）+ 连续 confirmDialog + sheet onClose 再开层 + 连续 sheet 不串焦
  const focusEdgeResults = await page.evaluate(async () => {
    const lib = await import('/static/lib.js');
    const results = {};
    for (const mode of ['removed', 'disabled', 'hidden', 'aria-hidden']) {
      const btn = document.createElement('button');
      btn.id = `trig-${mode}`;
      btn.textContent = mode;
      document.body.append(btn);
      btn.focus();
      const p = lib.confirmDialog(`测试 ${mode}`);
      if (mode === 'removed') btn.remove();
      if (mode === 'disabled') btn.disabled = true;
      if (mode === 'hidden') btn.hidden = true;
      if (mode === 'aria-hidden') btn.setAttribute('aria-hidden', 'true');
      await new Promise((r) => setTimeout(r, 10));
      document.querySelector('dialog.ui-alert .btn.quiet').click();
      await p;
      await new Promise((r) => setTimeout(r, 15));
      results[mode] = {
        tag: document.activeElement?.tagName,
        id: document.activeElement?.id || '',
        isDeadTrigger: document.activeElement === btn,
      };
      btn.remove();
    }

    // 连续两次 confirmDialog 还原到原锚点
    const anchor1 = document.querySelector('.sp-topbar .sp-top-right [aria-label="搜索"]');
    anchor1.focus();
    const c1 = lib.confirmDialog('连续1');
    await new Promise((r) => setTimeout(r, 10));
    document.querySelector('dialog.ui-alert .btn.quiet').click();
    await c1;
    const c2 = lib.confirmDialog('连续2');
    await new Promise((r) => setTimeout(r, 10));
    document.querySelector('dialog.ui-alert .btn.quiet').click();
    await c2;
    await new Promise((r) => setTimeout(r, 15));
    results.consecutiveConfirm = document.activeElement === anchor1;

    // 连续两次 sheet() 不串焦 + sheet onClose 内立即再开下一层 confirmDialog 不被旧 sheet 抢焦点
    anchor1.focus();
    lib.sheet('抽屉1', lib.el('p', {}, 's1'));
    await new Promise((r) => setTimeout(r, 10));
    let innerConfirm = null;
    const s2 = lib.sheet('抽屉2', lib.el('p', {}, 's2'), {
      onClose: () => { innerConfirm = lib.confirmDialog('关闭后立刻弹出的确认框'); },
    });
    await new Promise((r) => setTimeout(r, 10));
    s2.close();
    await new Promise((r) => setTimeout(r, 20));
    const activeInsideInner = Boolean(document.querySelector('dialog.ui-alert[open]')?.contains(document.activeElement));
    document.querySelector('dialog.ui-alert .btn.quiet').click();
    await innerConfirm;
    await new Promise((r) => setTimeout(r, 15));
    results.sheetOnCloseChainedFocusInNewDlg = activeInsideInner;
    results.sheetChainedFinalRestored = document.activeElement === anchor1;

    // 验证舞台临时 tabindex 失焦即自动清理
    const stage = document.getElementById('sp-stage-main');
    results.stageTempAttrLeft = Boolean(stage?.dataset?.hkTempTabindex);
    return results;
  });
  for (const mode of ['removed', 'disabled', 'hidden', 'aria-hidden']) {
    const r = focusEdgeResults[mode];
    assert.equal(r.isDeadTrigger, false, `${mode} 触发器关闭后不得留焦在失活触发器: ${JSON.stringify(r)}`);
    assert.ok(r.tag !== 'BODY' && r.tag !== 'HTML', `${mode} 触发器关闭后不得掉回 BODY/HTML: ${JSON.stringify(r)}`);
  }
  assert.equal(focusEdgeResults.consecutiveConfirm, true, '连续两次 confirmDialog 后应归还到原按钮');
  assert.equal(focusEdgeResults.sheetOnCloseChainedFocusInNewDlg, true, 'sheet onClose 内新开弹窗的焦点不得被旧 sheet 还焦拉走');
  assert.equal(focusEdgeResults.sheetChainedFinalRestored, true, '连续 sheet + 链式弹窗全关闭后应归还到原按钮');
  assert.equal(focusEdgeResults.stageTempAttrLeft, false, '舞台临时 tabindex 失焦后应自动清理');

  // LIFO 叠层（dialog + menu）+ 几何检查 + overflow:hidden 裁剪检查
  await page.evaluate(async () => {
    const lib = await import('/static/lib.js');
    const { mountModalDialog } = await import('/static/space/cellar-dialog.js');
    const { openSleepMenu } = await import('/static/space/music-parts.js');
    const triggerInDlg = lib.el('button', { type: 'button', id: 'hci-layered-trigger' }, '打开子菜单');
    mountModalDialog({ title: '底层弹层', bodyNode: triggerInDlg });
    await new Promise((r) => setTimeout(r, 20));
    triggerInDlg.focus();
    openSleepMenu(triggerInDlg);
  });
  await page.waitForSelector('.spm-menu');
  const layeredGeo = await page.evaluate(() => {
    const m = document.querySelector('.spm-menu').getBoundingClientRect();
    return { left: m.left, top: m.top, right: m.right, bottom: m.bottom };
  });
  assert.ok(layeredGeo.left >= 0 && layeredGeo.right <= 1440 && layeredGeo.top >= 0 && layeredGeo.bottom <= 900, `dialog 内弹菜单几何不应越界: ${JSON.stringify(layeredGeo)}`);
  await page.keyboard.press('Escape');
  await page.waitForTimeout(100);
  const afterFirstEsc = await page.evaluate(async () => {
    const { songMenuOpen } = await import('/static/space/music-parts.js');
    return {
      dialogOpen: Boolean(document.querySelector('dialog.sp-dialog[open]')),
      menuOpen: songMenuOpen(),
      activeId: document.activeElement?.id || '',
    };
  });
  assert.equal(afterFirstEsc.menuOpen, false, '第 1 次 Esc 应先关闭栈顶菜单');
  assert.equal(afterFirstEsc.dialogOpen, true, '第 1 次 Esc 严禁误关底层 dialog');
  assert.equal(afterFirstEsc.activeId, 'hci-layered-trigger', '关闭栈顶菜单后焦点应归还底层 dialog 触发按钮');
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-dialog[open]'));

  // 锚点滚出 overflow:hidden 裁剪祖先时自动隐藏菜单
  const clippedHidden = await page.evaluate(async () => {
    const { openSleepMenu, closeSongMenu } = await import('/static/space/music-parts.js');
    const box = document.createElement('div');
    box.style.cssText = 'position:fixed;left:40px;top:40px;width:120px;height:60px;overflow:hidden;';
    const spacer = document.createElement('div');
    spacer.style.height = '200px';
    const btn = document.createElement('button');
    btn.textContent = 'out';
    box.append(spacer, btn);
    document.body.append(box);
    openSleepMenu(btn);
    await new Promise((r) => setTimeout(r, 30));
    const vis = document.querySelector('.spm-menu')?.style.visibility || '';
    closeSongMenu();
    box.remove();
    return vis;
  });
  assert.equal(clippedHidden, 'hidden', '锚点被 overflow:hidden 祖先裁出视野时菜单应自动隐藏');

  // --- 痛点 ① & P1-1：退役 #/space/music 优雅回退至 desk + 歌单菜单新建歌单草稿保护（连续 Escape 顺序） ---
  await page.evaluate(() => { location.hash = '#/space/music'; });
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');
  assert.equal(await page.evaluate(() => location.hash), '#/space/desk', '退役 #/space/music 应回退到 #/space/desk');

  await page.evaluate(async () => {
    const { ensurePostureCss } = await import('/static/space/space-loader.js');
    await ensurePostureCss('music');
    const { openSongMenu } = await import('/static/space/music-parts.js');
    const anchor = document.createElement('button');
    anchor.id = 'hci-song-menu-anchor';
    anchor.style.cssText = 'position:fixed;left:400px;top:400px;width:40px;height:32px;z-index:1;';
    document.body.append(anchor);
    openSongMenu(anchor, { id: 's1', title: '星座になれたら', artist: '結束バンド', starred: true }, {
      lists: { items: () => [{ id: 'p1', name: '深夜循环' }], add: () => {}, create: async () => {} },
    });
  });
  await page.waitForSelector('.spm-menu');
  await page.locator('.spm-menu button', { hasText: '加入歌单…' }).click();
  await page.waitForSelector('.spm-menu input.spm-menu-input');
  await page.locator('.spm-menu input.spm-menu-input').fill('我的新歌单');
  await page.keyboard.press('Escape'); // 第 1 次护稿不关
  assert.equal(await page.locator('.spm-menu input.spm-menu-input').inputValue(), '我的新歌单', '新建歌单输入有草稿时第 1 次 Esc 应保稿不关菜单');
  await page.keyboard.press('Escape'); // 第 2 次关菜单
  await page.waitForFunction(() => !document.querySelector('.spm-menu'));
  await page.evaluate(() => document.getElementById('hci-song-menu-anchor')?.remove());
  await page.close();

  // ================= MOBILE 390x844 + 软键盘（模式 A + iOS 模式 B + 地址栏防误判 + 听歌页抬升保护） =================
  const mobile = await browser.newPage({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce' });
  mobile.on('pageerror', (e) => errors.push(`mobile: ${e.message}`));
  await mobile.goto(`${base}/?fixture=1#/space/desk`, { waitUntil: 'domcontentloaded' });
  await mobile.waitForFunction(() => document.documentElement.dataset.spaceReady === '1');
  await mobile.waitForFunction(() => Boolean(document.querySelector('link[data-hk-space-clear-css]')?.sheet));

  const setMockViewport = async ({ vvHeight, innerHeight = null, offsetTop = 0 }) => {
    await mobile.evaluate(({ h, ih, ot }) => {
      if (ih != null) {
        Object.defineProperty(window, 'innerHeight', { configurable: true, get: () => ih });
      }
      const mockVV = { height: h, width: 390, offsetTop: ot, offsetLeft: 0, scale: 1, pageTop: ot, pageLeft: 0, addEventListener() {}, removeEventListener() {} };
      Object.defineProperty(window, 'visualViewport', { configurable: true, get: () => mockVV });
      window.dispatchEvent(new Event('resize'));
    }, { h: vvHeight, ih: innerHeight, ot: offsetTop });
    await mobile.waitForTimeout(80);
  };

  // 地址栏抖动 90px（无输入框聚焦）严禁误置 data-hk-kb-open
  await setMockViewport({ vvHeight: 754, innerHeight: 844 });
  assert.equal(await mobile.evaluate(() => document.documentElement.dataset.hkKbOpen || ''), '', '地址栏 90px 抖动且无输入框聚焦时严禁误判软键盘打开');
  await setMockViewport({ vvHeight: 844, innerHeight: 844 });

  // 4a) 模式 A（innerHeight=844 不变，vvHeight=460）：搜索框 0px 遮挡
  await mobile.locator('.sp-topbar .sp-top-right [aria-label="搜索"]').click();
  await mobile.waitForSelector('dialog.sp-search-dialog[open] .sp-search-input');
  await setMockViewport({ vvHeight: 460, innerHeight: 844 });
  const mobileSearchA = await mobile.evaluate(() => {
    const r = document.querySelector('dialog.sp-search-dialog[open]').getBoundingClientRect();
    return {
      top: Math.round(r.top), bottom: Math.round(r.bottom),
      kbOpen: document.documentElement.dataset.hkKbOpen,
      vvHeightVar: getComputedStyle(document.documentElement).getPropertyValue('--hk-vv-height').trim(),
      kbInsetVar: getComputedStyle(document.documentElement).getPropertyValue('--hk-kb-inset').trim(),
    };
  });
  assert.equal(mobileSearchA.kbOpen, '1');
  assert.equal(mobileSearchA.vvHeightVar, '460px');
  assert.equal(mobileSearchA.kbInsetVar, '384px');
  assert.ok(mobileSearchA.top >= 0 && mobileSearchA.bottom <= 460, `模式 A 搜索框不得被遮挡: ${JSON.stringify(mobileSearchA)}`);
  await snap(mobile, 'after-05-mobile-search-kb-390.png');

  // 模式 B（iOS Safari innerHeight 随 visualViewport 同步缩至 460px，输入框保持聚焦）
  await setMockViewport({ vvHeight: 460, innerHeight: 460 });
  const mobileSearchB = await mobile.evaluate(() => {
    const r = document.querySelector('dialog.sp-search-dialog[open]').getBoundingClientRect();
    return {
      top: Math.round(r.top), bottom: Math.round(r.bottom),
      kbOpen: document.documentElement.dataset.hkKbOpen,
      kbInsetVar: getComputedStyle(document.documentElement).getPropertyValue('--hk-kb-inset').trim(),
    };
  });
  assert.equal(mobileSearchB.kbOpen, '1', 'iOS 模式 B（innerHeight 同步缩至 460 + 输入框聚焦）必须识别软键盘打开');
  assert.equal(mobileSearchB.kbInsetVar, '0px', 'iOS 模式 B 布局视口已同步收缩，inset 应为 0px 不额外多顶');
  assert.ok(mobileSearchB.top >= 0 && mobileSearchB.bottom <= 460, `iOS 模式 B 搜索框不得越界: ${JSON.stringify(mobileSearchB)}`);
  await mobile.keyboard.press('Escape');
  await mobile.waitForFunction(() => !document.querySelector('dialog.sp-search-dialog[open]'));

  // 4b) 悬浮说话栏 .sp-omni-bar 在软键盘 460px 下抬起至键盘上方且 .sp-omni-idle-hint 隐藏无重叠
  await setMockViewport({ vvHeight: 844, innerHeight: 844 });
  await mobile.locator('.sp-topbar .sp-chat-toggle').click();
  await mobile.waitForFunction(() => document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'));
  await setMockViewport({ vvHeight: 460, innerHeight: 844 });
  const mobileOmni = await mobile.evaluate(() => {
    const r = document.querySelector('.sp-omni-bar').getBoundingClientRect();
    const hint = document.querySelector('.sp-omni-idle-hint');
    return {
      top: Math.round(r.top), bottom: Math.round(r.bottom),
      hintExists: !!hint,
      hintDisplay: hint ? getComputedStyle(hint).display : 'missing',
    };
  });
  assert.ok(mobileOmni.top >= 0 && mobileOmni.bottom <= 460, `390x844 软键盘收缩至 460px 时说话栏必须完整在可视区上方: ${JSON.stringify(mobileOmni)}`);
  assert.equal(mobileOmni.hintExists, true, '必须能定位到真实的 .sp-omni-idle-hint 节点');
  assert.equal(mobileOmni.hintDisplay, 'none', '软键盘打开时 .sp-omni-idle-hint 应隐藏防止与下方台面文字重叠');
  await snap(mobile, 'after-06-mobile-omni-kb-390.png');
  await mobile.keyboard.press('Escape');

  // 4c) confirmDialog & sheet 在软键盘 460px 下 0px 遮挡
  await mobile.evaluate(async () => {
    const lib = await import('/static/lib.js');
    lib.confirmDialog('确认删除这条记录？', { detail: '删除后无法恢复。', destructive: true });
  });
  await mobile.waitForSelector('dialog.ui-alert[open]');
  const mobileConfirm = await mobile.evaluate(() => {
    const r = document.querySelector('dialog.ui-alert[open]').getBoundingClientRect();
    return { top: Math.round(r.top), bottom: Math.round(r.bottom) };
  });
  assert.ok(mobileConfirm.bottom <= 460 && mobileConfirm.top >= 0, `确认框不得被遮挡: ${JSON.stringify(mobileConfirm)}`);
  await mobile.keyboard.press('Escape');
  await mobile.waitForFunction(() => !document.querySelector('dialog.ui-alert[open]'));

  await mobile.evaluate(async () => {
    const lib = await import('/static/lib.js');
    lib.sheet('抽屉测试', lib.el('p', {}, '软键盘开启时底抽屉也应贴紧键盘上方'));
  });
  await mobile.waitForSelector('dialog.ui-sheet[open]');
  const mobileSheet = await mobile.evaluate(() => {
    const r = document.querySelector('dialog.ui-sheet[open]').getBoundingClientRect();
    return { top: Math.round(r.top), bottom: Math.round(r.bottom) };
  });
  assert.ok(mobileSheet.bottom <= 460 && mobileSheet.top >= 0, `底抽屉不得被遮挡: ${JSON.stringify(mobileSheet)}`);
  await mobile.keyboard.press('Escape');

  // 4d) 软键盘收起态清理 + 退役消费入口回退台面
  await setMockViewport({ vvHeight: 844, innerHeight: 844 });
  assert.equal(await mobile.evaluate(() => document.documentElement.dataset.hkKbOpen || ''), '', '软键盘收起后应清除 data-hk-kb-open');
  await mobile.evaluate(() => { location.hash = '#/space/music'; });
  await mobile.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');
  await mobile.close();

  assert.deepEqual(errors, [], `不应产生运行时 pageerror: ${JSON.stringify(errors)}`);
  console.log('ok space hci primitives');
} finally {
  await browser.close();
  await new Promise((r) => server.close(r));
}
