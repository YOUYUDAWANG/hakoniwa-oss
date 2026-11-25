// 手机听歌歌词/队列浮层与底页双曝光叠字回归（2026-11-24）：
// - 390x844 曲库模式与清爽模式触发 [data-right-open] 时，底层被覆盖区域隐藏且 pointer-events: none，
//   浮层干净浮在壁纸暗纱上、无毛玻璃，底部 .spm-bar / .sp-vinyl-pod 可见、互不遮挡、可点击关闭并恢复底层；
// - 840x800（721-980px 半屏侧浮）提高 .spm-right 暗底遮蔽度（无毛玻璃），底层导航与主区仍并存可见；
// - 1280x800 桌面宽屏三栏并排曲库与清爽模式无退化。
// 用法：node tests/space_music_mobile_overlay_behavior.mjs [shotsDir]
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOTS_DIR = process.argv[2] ? path.resolve(process.argv[2]) : '';

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>听歌页移动端浮层双曝光回归</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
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

const TYPES = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
  '.png': 'image/png',
  '.mp4': 'video/mp4',
  '.woff2': 'font/woff2',
};

const COVER_SVG = `<svg xmlns="http://www.w3.org/2000/svg" width="300" height="300" viewBox="0 0 300 300">
  <defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#f59e0b"/><stop offset="100%" stop-color="#dc2626"/></linearGradient></defs>
  <rect width="300" height="300" fill="url(#g)"/>
  <circle cx="150" cy="150" r="88" fill="#fff7ed" fill-opacity="0.28"/>
  <text x="150" y="162" text-anchor="middle" font-size="42" font-weight="800" fill="#fff">example_band</text>
</svg>`;

const WALLPAPER_SVG = `<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="800" viewBox="0 0 1280 800">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#3b2f4a"/>
      <stop offset="50%" stop-color="#7c5a43"/>
      <stop offset="100%" stop-color="#d8a25e"/>
    </linearGradient>
  </defs>
  <rect width="1280" height="800" fill="url(#bg)"/>
  <circle cx="960" cy="240" r="210" fill="#ffe7ba" fill-opacity="0.38"/>
</svg>`;

const songs = [
  { id: 's1', title: '青春コンプレックス', artist: '示例乐队', album: '示例乐队', albumId: 'a1', artistId: 'ar1', duration: 204, starred: true, by: 'user', coverArt: 'c1' },
  { id: 's2', title: 'ギターと孤独と蒼い惑星', artist: '示例乐队', album: '示例乐队', albumId: 'a1', artistId: 'ar1', duration: 228, starred: false, by: 'nijika', why: '吉他进来的那一下很提神', coverArt: 'c2' },
  { id: 's3', title: 'あのバンド', artist: '示例乐队', album: '示例乐队', albumId: 'a1', artistId: 'ar1', duration: 213, starred: true, by: 'user', coverArt: 'c3' },
  { id: 's4', title: '星座になれたら', artist: '示例乐队', album: '示例乐队', albumId: 'a1', artistId: 'ar1', duration: 258, starred: false, by: 'user', coverArt: 'c4' },
  { id: 's5', title: '幻愛流', artist: '示例乐队', album: '示例乐队', albumId: 'a1', artistId: 'ar1', duration: 194, starred: true, by: 'user', coverArt: 'c1' },
];

const lyricsPayload = {
  synced: true,
  lines: [
    { t: 0, text: 'かき鳴らせ 青春コンプレックス', zh: '用力拨响吧 青春情结' },
    { t: 6, text: 'あー もう止まらない ギターの音', zh: '啊 已经停不下来的吉他声' },
    { t: 12, text: '暗い部屋から飛び出して', zh: '从昏暗的房间里飞奔而出' },
    { t: 18, text: 'まだ見ぬステージへ走っていく', zh: '奔向尚未见过的舞台' },
    { t: 24, text: '僕らの声が届くまで', zh: '直到我们的声音传达到那里' },
  ],
};

const albums = [
  { id: 'a1', name: '示例乐队', artist: '示例乐队', songCount: 14, coverArt: 'c1' },
  { id: 'a2', name: 'Re:示例乐队', artist: '示例乐队', songCount: 6, coverArt: 'c2' },
  { id: 'a3', name: '光の中へ', artist: '示例乐队', songCount: 2, coverArt: 'c3' },
  { id: 'a4', name: 'We will', artist: '示例乐队', songCount: 4, coverArt: 'c4' },
];

const API = {
  '/api/music': {
    configured: true,
    now: songs[0],
    queue: songs,
    home: {
      recent: albums,
      newest: albums,
      frequent: albums,
      playlists: [
        { id: 'p1', name: '深夜循环', songCount: 4 },
        { id: 'm1', name: '🟠 示例街区排练室', songCount: 12 },
      ],
    },
    recent: songs,
    liked: [songs[0], songs[2]],
    albums,
    playlists: [{ id: 'p1', name: '深夜循环', song_count: 4 }],
    artists: [{ id: 'ar1', name: '示例乐队', song_count: 4 }],
    brought: [],
    status: { ok: true },
  },
  '/api/music/autocontinue': { on: true },
  '/api/music/brought': { songs: [], items: [] },
  '/api/music/search': { songs, albums: [], artists: [], playlists: [] },
  '/api/music/lyrics/s1': lyricsPayload,
  '/api/music/foryou': {
    headline: '今晚节奏偏快，先接几首乐队摇滚',
    picks: songs.slice(1),
    mixes: [{ id: 'm1', title: '示例街区排练室', count: 12 }],
    albums: [{ id: 'a1', name: '示例乐队', artist: '示例乐队', song_count: 4, coverArt: 'c1' }],
  },
  '/api/music/mv/lookup': { ok: true, found: false, items: [] },
  '/api/music/song-art/settings': {
    album_reuse: false, subject: 'scene', style: 'rotate', style_pool: ['anime'],
    moment: false, auto_favorites: false, auto_all: false, everywhere: false, keep: false,
    style_fixed: 'anime', auto_after: 20,
  },
  '/api/space/wallpaper': { url: '/mock/wallpaper.svg', revision: 'w1' },
  '/api/space/snapshot': { desk: { empty: true }, unread: 0, music: { now: songs[0] } },
  '/api/auth/passkeys': { you: 'passkey:test', passkeys: [] },
  '/api/butler': { config: {}, prefs: {}, loop: false, runs: [], usage: null, chat_turns: [], chat_titles: [] },
};

function safeFile(root, rel) {
  const file = path.resolve(root, rel);
  if (file !== root && !file.startsWith(root + path.sep)) return null;
  return file;
}

const server = http.createServer((req, res) => {
  const u = new URL(req.url, 'http://127.0.0.1');
  if (u.pathname === '/') { res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' }); return res.end(HTML); }
  if (u.pathname === '/mock/wallpaper.svg') { res.writeHead(200, { 'Content-Type': 'image/svg+xml' }); return res.end(WALLPAPER_SVG); }
  if (u.pathname.startsWith('/api/music/cover/')) { res.writeHead(200, { 'Content-Type': 'image/svg+xml' }); return res.end(COVER_SVG); }
  if (u.pathname === '/api/music/mv/s5') {
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    return res.end(JSON.stringify({ available: true, video: { id: 'mock_mv_s5', title: '幻愛流 Official MV', channel: 'Official', duration: 194 }, candidates: [] }));
  }
  if (u.pathname.startsWith('/api/music/mv/')) {
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    return res.end(JSON.stringify({ available: false, video: null, candidates: [] }));
  }
  if (u.pathname.startsWith('/api/music/lyrics/')) {
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    return res.end(JSON.stringify(lyricsPayload));
  }
  if (u.pathname.startsWith('/static/')) {
    const file = safeFile(STATIC, u.pathname.slice('/static/'.length));
    if (!file || !fs.existsSync(file) || !fs.statSync(file).isFile()) { res.writeHead(404); return res.end('not found'); }
    res.writeHead(200, { 'Content-Type': TYPES[path.extname(file)] || 'application/octet-stream' });
    return fs.createReadStream(file).pipe(res);
  }
  if (u.pathname.startsWith('/api/')) {
    const hit = API[u.pathname] ?? {};
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    return res.end(JSON.stringify(hit));
  }
  res.writeHead(404);
  res.end('not found');
});

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const base = `http://127.0.0.1:${server.address().port}`;
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

if (SHOTS_DIR) fs.mkdirSync(SHOTS_DIR, { recursive: true });
const snap = async (page, name) => {
  if (!SHOTS_DIR) return;
  await page.screenshot({ path: path.join(SHOTS_DIR, name) });
};

async function bootMusic(page, mode, startIndex = 0) {
  await page.addInitScript((m) => {
    try { localStorage.setItem('hk.space.music.mode', m); } catch { /* */ }
  }, mode);
  await page.goto(`${base}/#/space/music`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady === '1' || document.documentElement.dataset.spaceError, null, { timeout: 15000 });
  const err = await page.evaluate(() => document.documentElement.dataset.spaceError || '');
  assert.equal(err, '', `space 初始化失败: ${err}`);
  await page.waitForSelector('.spm-root', { timeout: 8000 });
  await page.evaluate(async ({ list, idx }) => {
    const mod = await import('/static/views/os-music.js');
    await mod.musicPlayer.play(list, idx);
    for (let i = 0; i < 40 && !mod.musicPlayer.snapshot().song; i += 1) await new Promise((r) => setTimeout(r, 40));
    mod.musicPlayer.pause?.();
  }, { list: songs, idx: startIndex });
  await wait(450);
}

async function inspectStyle(page, selector) {
  return page.evaluate((sel) => {
    const el = document.querySelector(sel);
    if (!el) return null;
    const cs = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    return {
      hidden: el.hidden,
      display: cs.display,
      visibility: cs.visibility,
      opacity: cs.opacity,
      pointerEvents: cs.pointerEvents,
      position: cs.position,
      backgroundImage: cs.backgroundImage,
      backgroundColor: cs.backgroundColor,
      backdropFilter: cs.backdropFilter,
      rect: { left: Math.round(r.left), top: Math.round(r.top), right: Math.round(r.right), bottom: Math.round(r.bottom), width: Math.round(r.width), height: Math.round(r.height) },
    };
  }, selector);
}

const isHiddenUnderlying = (s) => Boolean(s && (s.visibility === 'hidden' || s.opacity === '0') && s.pointerEvents === 'none');
const isVisibleInteractive = (s) => Boolean(s && !s.hidden && s.display !== 'none' && s.visibility === 'visible' && Number(s.opacity) > 0.9 && s.pointerEvents !== 'none' && s.rect.width > 0 && s.rect.height > 0);

const browser = await launchChromium();
try {
  // ===== 1. 手机 390x844：曲库模式（歌词 / 接下来 / 关闭恢复）与清爽模式（接下来 / 关闭恢复） =====
  const phone = await browser.newPage({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce' });
  await bootMusic(phone, 'library');

  // 曲库初始状态：底层可见（含「现在听」、橙色「看接下来」按钮与专辑封面），右栏关闭
  assert.equal(await phone.evaluate(() => document.querySelector('.spm-root')?.hasAttribute('data-right-open')), false, '手机曲库初始不应自动展开右栏');
  assert.equal(isVisibleInteractive(await inspectStyle(phone, '.spm-side')), true, '手机曲库初始 .spm-side 应可见');
  assert.equal(isVisibleInteractive(await inspectStyle(phone, '.spm-main')), true, '手机曲库初始 .spm-main 应可见');
  assert.equal(isVisibleInteractive(await inspectStyle(phone, '.spm-bar')), true, '手机曲库初始 .spm-bar 应可见');
  const hasWatchNextBtn = await phone.evaluate(() => [...document.querySelectorAll('.spm-main button')].some((b) => b.textContent.trim() === '看接下来'));
  assert.equal(hasWatchNextBtn, true, '手机曲库「现在听」应渲染橙色「看接下来」按钮');

  // 曲库点击「看接下来」打开队列浮层，验证底层隐藏且无叠字
  await phone.evaluate(() => [...document.querySelectorAll('.spm-main button')].find((b) => b.textContent.trim() === '看接下来')?.click());
  await wait(350);
  assert.equal(await phone.evaluate(() => document.querySelector('.spm-root')?.hasAttribute('data-right-open')), true, '点「看接下来」后应设置 [data-right-open]');
  assert.equal(isHiddenUnderlying(await inspectStyle(phone, '.spm-side')), true, '点「看接下来」后 .spm-side 必须隐藏且 pointer-events:none');
  assert.equal(isHiddenUnderlying(await inspectStyle(phone, '.spm-main')), true, '点「看接下来」后 .spm-main 必须隐藏且 pointer-events:none');
  const libQueueRight = await inspectStyle(phone, '.spm-right');
  const libQueueBar = await inspectStyle(phone, '.spm-bar');
  assert.equal(isVisibleInteractive(libQueueRight), true, '点「看接下来」后 .spm-right 应可见');
  assert.equal(libQueueRight.backdropFilter, 'none', `手机 .spm-right 不应引入毛玻璃，实际: ${libQueueRight.backdropFilter}`);
  assert.ok(libQueueRight.rect.width >= 390 * 0.8, `手机 .spm-right 应铺满主宽，实际: ${libQueueRight.rect.width}px`);
  assert.equal(isVisibleInteractive(libQueueBar), true, '点「看接下来」后 .spm-bar 应保持可见');
  assert.ok(libQueueRight.rect.bottom <= libQueueBar.rect.top + 1, `手机曲库开接下来 .spm-right 不得遮挡 .spm-bar（right.bottom=${libQueueRight.rect.bottom}, bar.top=${libQueueBar.rect.top}）`);
  await snap(phone, '02-mobile-library-queue.png');

  // 曲库切「歌词」页签
  await phone.evaluate(() => [...document.querySelectorAll('.spm-tabs button[role="tab"]')].find((b) => b.textContent.trim() === '歌词')?.click());
  await wait(350);
  const libLyricsSide = await inspectStyle(phone, '.spm-side');
  const libLyricsMain = await inspectStyle(phone, '.spm-main');
  const libLyricsRight = await inspectStyle(phone, '.spm-right');
  const libLyricsBar = await inspectStyle(phone, '.spm-bar');
  assert.equal(isHiddenUnderlying(libLyricsSide), true, `手机曲库开歌词时 .spm-side 必须隐藏且 pointer-events:none，实际: ${JSON.stringify(libLyricsSide)}`);
  assert.equal(isHiddenUnderlying(libLyricsMain), true, `手机曲库开歌词时 .spm-main 必须隐藏且 pointer-events:none，实际: ${JSON.stringify(libLyricsMain)}`);
  assert.equal(isVisibleInteractive(libLyricsRight), true, `手机曲库开歌词时 .spm-right 应可见，实际: ${JSON.stringify(libLyricsRight)}`);
  assert.equal(libLyricsRight.backdropFilter, 'none', `手机 .spm-right 不应引入毛玻璃，实际: ${libLyricsRight.backdropFilter}`);
  assert.equal(isVisibleInteractive(libLyricsBar), true, `手机曲库开歌词时 .spm-bar 应保持可见，实际: ${JSON.stringify(libLyricsBar)}`);
  assert.ok(libLyricsRight.rect.bottom <= libLyricsBar.rect.top + 1, `手机曲库 .spm-right 不得遮挡 .spm-bar（right.bottom=${libLyricsRight.rect.bottom}, bar.top=${libLyricsBar.rect.top}）`);
  await snap(phone, '01-mobile-library-lyrics.png');

  // 点击右栏关闭按钮，恢复底层可见
  await phone.evaluate(() => document.querySelector('.spm-right button[aria-label="收起"], .spm-right button[aria-label="关闭"]')?.click());
  await wait(300);
  assert.equal(await phone.evaluate(() => document.querySelector('.spm-root')?.hasAttribute('data-right-open')), false, '关闭后应移除 [data-right-open]');
  assert.equal(isVisibleInteractive(await inspectStyle(phone, '.spm-side')), true, '关闭后 .spm-side 应恢复可见');
  assert.equal(isVisibleInteractive(await inspectStyle(phone, '.spm-main')), true, '关闭后 .spm-main 应恢复可见');
  await snap(phone, '03-mobile-library-closed.png');

  // 切至清爽模式
  await phone.evaluate(() => document.querySelector('.spm-to-clean')?.click());
  await wait(450);
  assert.equal(await phone.evaluate(() => document.querySelector('.spm-root')?.dataset.mode), 'clean', '应切到清爽模式');
  assert.equal(isVisibleInteractive(await inspectStyle(phone, '.sp-lyrics-stage')), true, '清爽模式初始 .sp-lyrics-stage 应可见');
  assert.equal(isVisibleInteractive(await inspectStyle(phone, '.sp-vinyl-pod')), true, '清爽模式初始 .sp-vinyl-pod 应可见');

  // 390x844 清爽模式唱机舱布局断言：独立全宽进度条、隐藏音量滑块、单行功能胶囊、紧凑高度、零横向溢出
  const phonePodMetrics = await phone.evaluate(() => {
    const pod = document.querySelector('.sp-vinyl-pod');
    const cover = pod?.querySelector('.sp-vinyl-disc-wrap');
    const seekRow = pod?.querySelector('.sp-seek-row');
    const seek = pod?.querySelector('input.sp-seek-range');
    const vol = pod?.querySelector('.spm-vol');
    const actions = pod?.querySelector('.sp-music-actions');
    const chips = [...(actions?.querySelectorAll('.sp-chip-btn') || [])]
      .filter((b) => !b.hidden && getComputedStyle(b).display !== 'none' && b.getClientRects().length > 0)
      .map((b) => {
        const r = b.getBoundingClientRect();
        return { text: b.textContent.trim(), left: Math.round(r.left), right: Math.round(r.right), top: Math.round(r.top), bottom: Math.round(r.bottom), width: Math.round(r.width), height: Math.round(r.height) };
      });
    const rect = (el) => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { left: Math.round(r.left), top: Math.round(r.top), right: Math.round(r.right), bottom: Math.round(r.bottom), width: Math.round(r.width), height: Math.round(r.height) };
    };
    return {
      innerWidth: window.innerWidth,
      scrollWidth: document.documentElement.scrollWidth,
      pod: rect(pod),
      cover: rect(cover),
      seekRow: rect(seekRow),
      seek: rect(seek),
      volDisplay: vol ? getComputedStyle(vol).display : null,
      volRect: rect(vol),
      actions: rect(actions),
      chips,
    };
  });
  assert.ok(phonePodMetrics.seek && phonePodMetrics.seek.width >= 220, `390x844 清爽模式 input.sp-seek-range 宽度应 >= 220px，实际: ${JSON.stringify(phonePodMetrics.seek)}`);
  assert.ok(phonePodMetrics.seekRow && phonePodMetrics.cover && phonePodMetrics.seekRow.top >= phonePodMetrics.cover.bottom - 2, `390x844 进度条应独立位于封面下方整行，实际: cover=${JSON.stringify(phonePodMetrics.cover)}, seekRow=${JSON.stringify(phonePodMetrics.seekRow)}`);
  assert.equal(phonePodMetrics.volDisplay, 'none', `390x844 清爽模式音量滑块 .spm-vol 应隐藏，实际 display=${phonePodMetrics.volDisplay}`);
  assert.equal(phonePodMetrics.volRect?.width, 0, `390x844 清爽模式音量滑块宽度应为 0，实际: ${JSON.stringify(phonePodMetrics.volRect)}`);
  assert.ok(phonePodMetrics.chips.length >= 4, `390x844 功能胶囊应至少可见 4 颗，实际: ${JSON.stringify(phonePodMetrics.chips)}`);
  const firstChipTop = phonePodMetrics.chips[0].top;
  for (const c of phonePodMetrics.chips) {
    assert.ok(Math.abs(c.top - firstChipTop) <= 4, `390x844 功能胶囊不得折成两行：${JSON.stringify(phonePodMetrics.chips)}`);
  }
  assert.ok(phonePodMetrics.chips[phonePodMetrics.chips.length - 1].right <= phonePodMetrics.actions.right + 1, `390x844 默认 4 颗胶囊应完整落在一行不裁切：chips=${JSON.stringify(phonePodMetrics.chips)}, actions=${JSON.stringify(phonePodMetrics.actions)}`);
  assert.ok(phonePodMetrics.pod && phonePodMetrics.pod.height <= 195, `390x844 .sp-vinyl-pod 总高度应 <= 195px，实际: ${JSON.stringify(phonePodMetrics.pod)}`);
  assert.ok(phonePodMetrics.scrollWidth <= phonePodMetrics.innerWidth, `390x844 全页不得横向溢出：scrollWidth=${phonePodMetrics.scrollWidth}, innerWidth=${phonePodMetrics.innerWidth}`);

  // 即使 MV 胶囊同时显示（全部 5 颗胶囊：MV/说说这首/接下来/曲绘/曲库），仍严格保持单行且全页无横向溢出
  const withMvMetrics = await phone.evaluate(() => {
    const mvChip = document.querySelector('.sp-vinyl-pod .spm-mv-chip');
    if (mvChip) mvChip.hidden = false;
    const pod = document.querySelector('.sp-vinyl-pod');
    const chips = [...document.querySelectorAll('.sp-vinyl-pod .sp-music-actions .sp-chip-btn')]
      .filter((b) => !b.hidden && getComputedStyle(b).display !== 'none' && b.getClientRects().length > 0)
      .map((b) => ({ text: b.textContent.trim(), top: Math.round(b.getBoundingClientRect().top) }));
    const res = {
      podHeight: Math.round(pod.getBoundingClientRect().height),
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
      chips,
    };
    if (mvChip) mvChip.hidden = true;
    return res;
  });
  assert.ok(withMvMetrics.chips.length >= 5, `显示 MV 时应有 5 颗胶囊，实际: ${JSON.stringify(withMvMetrics.chips)}`);
  for (const c of withMvMetrics.chips) {
    assert.ok(Math.abs(c.top - withMvMetrics.chips[0].top) <= 4, `含 MV 全部 5 颗胶囊不得折成两行：${JSON.stringify(withMvMetrics.chips)}`);
  }
  assert.ok(withMvMetrics.podHeight <= 195, `含 MV 时 .sp-vinyl-pod 高度仍应 <= 195px，实际: ${withMvMetrics.podHeight}`);
  assert.ok(withMvMetrics.scrollWidth <= withMvMetrics.innerWidth, `含 MV 时全页不得横向溢出：${JSON.stringify(withMvMetrics)}`);

  // 390x844 清爽模式叫出说话栏：不遮挡唱机舱、上方歌词区空间充裕
  await phone.evaluate(() => document.querySelector('[aria-label="打开对话"]')?.click());
  await wait(350);
  const phoneOmniCheck = await phone.evaluate(() => {
    const top = document.querySelector('.sp-topbar')?.getBoundingClientRect();
    const omni = document.querySelector('.sp-omni-bar')?.getBoundingClientRect();
    const pod = document.querySelector('.sp-vinyl-pod')?.getBoundingClientRect();
    return {
      topBottom: top ? Math.round(top.bottom) : 0,
      omniTop: omni ? Math.round(omni.top) : 0,
      omniBottom: omni ? Math.round(omni.bottom) : 0,
      podTop: pod ? Math.round(pod.top) : 0,
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    };
  });
  assert.ok(phoneOmniCheck.omniBottom <= phoneOmniCheck.podTop + 1, `390x844 清爽模式说话栏不得压在唱机舱上：${JSON.stringify(phoneOmniCheck)}`);
  assert.ok(phoneOmniCheck.omniTop - phoneOmniCheck.topBottom >= 300, `390x844 叫出说话栏后歌词区可见高度应充裕（>=300px），实际: ${JSON.stringify(phoneOmniCheck)}`);
  assert.ok(phoneOmniCheck.scrollWidth <= phoneOmniCheck.innerWidth, `390x844 叫出说话栏后不得横向溢出：${JSON.stringify(phoneOmniCheck)}`);
  await snap(phone, '05b-mobile-clean-omni.png');
  await phone.keyboard.press('Escape');
  await wait(250);

  // 390x844 清爽模式拖拽进度条：当前时间随滑块变化
  const phoneSeekText = await phone.evaluate(() => {
    const seek = document.querySelector('.sp-vinyl-pod input.sp-seek-range');
    const cur = document.querySelector('.sp-vinyl-pod .sp-seek-row .num');
    seek.value = '500';
    seek.dispatchEvent(new Event('input', { bubbles: true }));
    return cur?.textContent?.trim() || '';
  });
  assert.ok(phoneSeekText && phoneSeekText !== '0:00', `390x844 拖拽进度条应实时更新当前时间，实际: ${phoneSeekText}`);

  // 清爽模式点「接下来」
  await phone.evaluate(() => [...document.querySelectorAll('.sp-vinyl-pod button')].find((b) => b.textContent.trim() === '接下来')?.click());
  await wait(350);
  assert.equal(await phone.evaluate(() => document.querySelector('.spm-root')?.hasAttribute('data-right-open')), true, '清爽模式点「接下来」后应设置 [data-right-open]');
  const cleanLyrics = await inspectStyle(phone, '.sp-lyrics-stage');
  const cleanRight = await inspectStyle(phone, '.spm-right');
  const cleanPod = await inspectStyle(phone, '.sp-vinyl-pod');
  assert.equal(isHiddenUnderlying(cleanLyrics), true, `手机清爽模式开接下来时 .sp-lyrics-stage 必须隐藏且 pointer-events:none，实际: ${JSON.stringify(cleanLyrics)}`);
  assert.equal(isVisibleInteractive(cleanRight), true, `手机清爽模式开接下来时 .spm-right 应可见，实际: ${JSON.stringify(cleanRight)}`);
  assert.equal(cleanRight.backdropFilter, 'none', `手机清爽模式 .spm-right 不应引入毛玻璃，实际: ${cleanRight.backdropFilter}`);
  assert.equal(isVisibleInteractive(cleanPod), true, `手机清爽模式开接下来时 .sp-vinyl-pod 应保持可见，实际: ${JSON.stringify(cleanPod)}`);
  assert.ok(cleanRight.rect.bottom <= cleanPod.rect.top + 1, `手机清爽模式 .spm-right 不得遮挡 .sp-vinyl-pod（right.bottom=${cleanRight.rect.bottom}, pod.top=${cleanPod.rect.top}）`);
  const podPlayHit = await phone.evaluate(() => {
    const btn = [...document.querySelectorAll('.sp-vinyl-pod button')].find((b) => /^(播放|暂停)$/.test(b.getAttribute('aria-label') || ''));
    if (!btn) return false;
    const r = btn.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return Boolean(hit && hit.closest('.sp-vinyl-pod') && !hit.closest('.spm-right'));
  });
  assert.equal(podPlayHit, true, '手机清爽模式开接下来时唱机播放键必须可点击');
  await snap(phone, '04-mobile-clean-queue.png');

  // 清爽模式关闭浮层，恢复 .sp-lyrics-stage 可见
  await phone.evaluate(() => document.querySelector('.spm-right button[aria-label="收起"], .spm-right button[aria-label="关闭"]')?.click());
  await wait(300);
  assert.equal(await phone.evaluate(() => document.querySelector('.spm-root')?.hasAttribute('data-right-open')), false, '清爽模式关闭后应移除 [data-right-open]');
  assert.equal(isVisibleInteractive(await inspectStyle(phone, '.sp-lyrics-stage')), true, '清爽模式关闭后 .sp-lyrics-stage 应恢复可见');
  await snap(phone, '05-mobile-clean-closed.png');
  await phone.close();

  // ===== 2. 840x800（721px-980px 半屏侧浮）：提高暗底遮蔽度、无毛玻璃、底层左侧保持可见 =====
  const half = await browser.newPage({ viewport: { width: 840, height: 800 }, reducedMotion: 'reduce' });
  await bootMusic(half, 'library');
  await half.evaluate(() => [...document.querySelectorAll('.spm-bar button')].find((b) => /^接下来/.test(b.getAttribute('aria-label') || ''))?.click());
  await wait(350);
  const halfRight = await inspectStyle(half, '.spm-right');
  const halfMain = await inspectStyle(half, '.spm-main');
  assert.equal(halfRight.position, 'absolute', '721-980px 下 .spm-right 应为半屏侧浮');
  assert.equal(halfRight.backdropFilter, 'none', '721-980px 下 .spm-right 不得引入毛玻璃');
  const alphas = [...halfRight.backgroundImage.matchAll(/rgba\(\s*12\s*,\s*10\s*,\s*9\s*,\s*([0-9.]+)\s*\)/g)].map((m) => Number(m[1]));
  assert.ok(alphas.length >= 2 && Math.min(...alphas) >= 0.92, `721-980px 半屏侧浮暗底遮蔽度偏低: ${halfRight.backgroundImage}`);
  assert.equal(isVisibleInteractive(halfMain), true, '721-980px 半屏侧浮时左侧 .spm-main 应保持可见');
  await snap(half, '06-half-library-queue.png');
  await half.close();

  // ===== 3. 桌面全宽段（1024x768 / 1280x800 / 1440x900 / 1920x1080）：带 MV 按钮的曲库播放条三栏零重叠、音量条可拖拽 =====
  const rectOverlap = (a, b) => a && b && Math.min(a.right, b.right) - Math.max(a.left, b.left) > 0.5 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 0.5;
  const desktopBarSummary = [];
  for (const vp of [
    { width: 1024, height: 768 },
    { width: 1280, height: 800 },
    { width: 1440, height: 900 },
    { width: 1920, height: 1080 },
  ]) {
    const p = await browser.newPage({ viewport: vp, reducedMotion: 'reduce' });
    await bootMusic(p, 'library', 4); // s5: 《幻愛流》（duration=194 -> 3:14，带 MV 按钮）
    await p.waitForFunction(() => {
      const mv = document.querySelector('.spm-bar .spm-mv-chip');
      return Boolean(mv && !mv.hidden && mv.getBoundingClientRect().width > 0);
    }, null, { timeout: 8000 });
    await wait(150);

    const m = await p.evaluate(() => {
      const round = (r) => ({ left: Math.round(r.left * 10) / 10, right: Math.round(r.right * 10) / 10, top: Math.round(r.top * 10) / 10, bottom: Math.round(r.bottom * 10) / 10, width: Math.round(r.width * 10) / 10, height: Math.round(r.height * 10) / 10 });
      const bar = document.querySelector('.spm-bar');
      const np = bar?.querySelector('.spm-np');
      const mid = bar?.querySelector('.spm-mid');
      const prog = bar?.querySelector('.spm-prog');
      const nums = [...(prog?.querySelectorAll('.num') || [])].map((n) => ({ text: n.textContent.trim(), rect: round(n.getBoundingClientRect()) }));
      const tools = bar?.querySelector('.spm-tools');
      const vol = tools?.querySelector('input.spm-vol');
      const mv = tools?.querySelector('.spm-mv-chip');
      const visibleToolChildren = [...(tools?.children || [])]
        .filter((el) => !el.hidden && getComputedStyle(el).display !== 'none' && el.getClientRects().length > 0)
        .map((el) => ({
          label: el.getAttribute('aria-label') || el.textContent.trim() || el.className,
          rect: round(el.getBoundingClientRect()),
        }));
      return {
        innerWidth: window.innerWidth,
        scrollWidth: document.documentElement.scrollWidth,
        bar: bar ? round(bar.getBoundingClientRect()) : null,
        np: np ? round(np.getBoundingClientRect()) : null,
        mid: mid ? round(mid.getBoundingClientRect()) : null,
        prog: prog ? round(prog.getBoundingClientRect()) : null,
        nums,
        tools: tools ? round(tools.getBoundingClientRect()) : null,
        mvVisible: Boolean(mv && !mv.hidden && getComputedStyle(mv).display !== 'none' && mv.getBoundingClientRect().width > 0),
        volDisplay: vol ? getComputedStyle(vol).display : null,
        vol: vol ? round(vol.getBoundingClientRect()) : null,
        visibleToolChildren,
      };
    });

    const tag = `${vp.width}x${vp.height}`;
    assert.ok(m.scrollWidth <= m.innerWidth, `${tag} 整页不得横向溢出: scrollWidth=${m.scrollWidth} > innerWidth=${m.innerWidth}`);
    assert.equal(m.mvVisible, true, `${tag} 当前曲目带 MV 时 .spm-mv-chip 必须可见`);
    assert.ok(m.np && m.mid && m.tools && m.prog, `${tag} 播放条三栏与进度条必须存在`);
    assert.ok(m.np.right <= m.mid.left + 0.5, `${tag} .spm-np.right(${m.np.right}) 必须 <= .spm-mid.left(${m.mid.left})`);
    assert.ok(m.mid.right <= m.tools.left + 0.5, `${tag} .spm-mid.right(${m.mid.right}) 必须 <= .spm-tools.left(${m.tools.left})`);
    assert.ok(m.prog.width >= 180, `${tag} .spm-prog 宽度应 >= 180px，实际 ${m.prog.width}px`);
    assert.ok(m.volDisplay !== 'none' && m.vol && m.vol.width >= 48, `${tag} 可见时 input.spm-vol 宽度应 >= 48px，实际 display=${m.volDisplay}, rect=${JSON.stringify(m.vol)}`);
    assert.ok(m.tools.right <= m.bar.right + 0.5, `${tag} .spm-tools 不得越出 .spm-bar 右边界: tools.right=${m.tools.right}, bar.right=${m.bar.right}`);
    for (const c of m.visibleToolChildren) {
      assert.ok(c.rect.left >= m.tools.left - 0.5 && c.rect.right <= m.tools.right + 0.5, `${tag} .spm-tools 子控件「${c.label}」越界: child=${JSON.stringify(c.rect)}, tools=${JSON.stringify(m.tools)}`);
      assert.equal(rectOverlap(c.rect, m.prog), false, `${tag} .spm-tools 子控件「${c.label}」与 .spm-prog 重叠: child=${JSON.stringify(c.rect)}, prog=${JSON.stringify(m.prog)}`);
      for (const num of m.nums) {
        assert.equal(rectOverlap(c.rect, num.rect), false, `${tag} .spm-tools 子控件「${c.label}」压住时长「${num.text}」: child=${JSON.stringify(c.rect)}, num=${JSON.stringify(num.rect)}`);
      }
    }

    // 验证音量滑块真实可拖拽调音量
    const volAfter = await p.evaluate(async () => {
      const vol = document.querySelector('.spm-bar input.spm-vol');
      vol.value = '42';
      vol.dispatchEvent(new Event('input', { bubbles: true }));
      const mod = await import('/static/views/os-music.js');
      return { inputVal: Number(vol.value), playerVol: Math.round((mod.musicPlayer.meta().volume ?? 0) * 100) };
    });
    assert.equal(volAfter.playerVol, 42, `${tag} 拖动音量滑块应同步更新播放器音量，实际: ${JSON.stringify(volAfter)}`);
    desktopBarSummary.push(`${tag}(np=${m.np.width},prog=${m.prog.width},tools=${m.tools.width},vol=${m.vol.width})`);
    await snap(p, `desktop-bar-${vp.width}x${vp.height}.png`);
    await p.close();
  }

  // ===== 4. 1280x800 桌面端：三栏并排曲库与清爽模式无退化 =====
  const desk = await browser.newPage({ viewport: { width: 1280, height: 800 }, reducedMotion: 'reduce' });
  await bootMusic(desk, 'library');
  const deskSide = await inspectStyle(desk, '.spm-side');
  const deskMain = await inspectStyle(desk, '.spm-main');
  const deskRight = await inspectStyle(desk, '.spm-right');
  assert.equal(isVisibleInteractive(deskSide), true, '桌面端 .spm-side 应可见');
  assert.equal(isVisibleInteractive(deskMain), true, '桌面端 .spm-main 应可见');
  assert.equal(isVisibleInteractive(deskRight), true, '桌面端 .spm-right 应默认展开并可见');
  assert.notEqual(deskRight.position, 'absolute', '桌面端 .spm-right 应为三栏并排而非浮层');
  assert.ok(deskSide.rect.right <= deskMain.rect.left + 2 && deskMain.rect.right <= deskRight.rect.left + 2, `桌面端三栏应左右并排互不重叠: side=${JSON.stringify(deskSide.rect)}, main=${JSON.stringify(deskMain.rect)}, right=${JSON.stringify(deskRight.rect)}`);
  await snap(desk, '07-desktop-library.png');

  await desk.evaluate(() => document.querySelector('.spm-to-clean')?.click());
  await wait(450);

  // 1280x800 桌面清爽模式保持原有布局：进度条仍在封面右侧 .sp-vinyl-info 内、音量滑块可见、点击切歌与进度拖拽无回归
  const deskPodMetrics = await desk.evaluate(() => {
    const pod = document.querySelector('.sp-vinyl-pod');
    const info = pod?.querySelector('.sp-vinyl-info');
    const cover = pod?.querySelector('.sp-vinyl-disc-wrap');
    const seek = pod?.querySelector('input.sp-seek-range');
    const vol = pod?.querySelector('.spm-vol');
    const chips = [...(pod?.querySelectorAll('.sp-music-actions .sp-chip-btn') || [])]
      .filter((b) => !b.hidden && getComputedStyle(b).display !== 'none' && b.getClientRects().length > 0)
      .map((b) => ({ text: b.textContent.trim(), top: Math.round(b.getBoundingClientRect().top) }));
    return {
      infoDisplay: info ? getComputedStyle(info).display : null,
      coverRight: cover ? Math.round(cover.getBoundingClientRect().right) : 0,
      seekLeft: seek ? Math.round(seek.getBoundingClientRect().left) : 0,
      seekWidth: seek ? Math.round(seek.getBoundingClientRect().width) : 0,
      volDisplay: vol ? getComputedStyle(vol).display : null,
      volWidth: vol ? Math.round(vol.getBoundingClientRect().width) : 0,
      chips,
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    };
  });
  assert.equal(deskPodMetrics.infoDisplay, 'flex', `1280x800 桌面 .sp-vinyl-info 应保持 flex 原布局，实际: ${deskPodMetrics.infoDisplay}`);
  assert.ok(deskPodMetrics.seekLeft >= deskPodMetrics.coverRight, `1280x800 桌面进度条应保持在封面右侧：${JSON.stringify(deskPodMetrics)}`);
  assert.ok(deskPodMetrics.volDisplay !== 'none' && deskPodMetrics.volWidth >= 40, `1280x800 桌面音量滑块应保持可见：${JSON.stringify(deskPodMetrics)}`);
  for (const c of deskPodMetrics.chips) {
    assert.ok(Math.abs(c.top - deskPodMetrics.chips[0].top) <= 4, `1280x800 桌面功能胶囊应保持单行：${JSON.stringify(deskPodMetrics.chips)}`);
  }
  assert.ok(deskPodMetrics.scrollWidth <= deskPodMetrics.innerWidth, `1280x800 桌面清爽模式不得横向溢出：${JSON.stringify(deskPodMetrics)}`);

  // 1280x800 桌面切歌与进度拖拽验证
  await desk.evaluate(() => document.querySelector('.sp-vinyl-pod button[aria-label="下一首"]')?.click());
  await wait(350);
  const deskNextTitle = await desk.evaluate(() => document.querySelector('.sp-vinyl-pod .sp-vinyl-title')?.textContent?.trim() || '');
  assert.equal(deskNextTitle, 'ギターと孤独と蒼い惑星', `1280x800 点击下一首应切到第二首，实际: ${deskNextTitle}`);
  const deskSeekText = await desk.evaluate(() => {
    const seek = document.querySelector('.sp-vinyl-pod input.sp-seek-range');
    const cur = document.querySelector('.sp-vinyl-pod .sp-seek-row .num');
    seek.value = '400';
    seek.dispatchEvent(new Event('input', { bubbles: true }));
    return cur?.textContent?.trim() || '';
  });
  assert.ok(deskSeekText && deskSeekText !== '0:00', `1280x800 拖拽进度条应实时更新当前时间，实际: ${deskSeekText}`);

  await desk.evaluate(() => [...document.querySelectorAll('.sp-vinyl-pod button')].find((b) => b.textContent.trim() === '接下来')?.click());
  await wait(350);
  const deskCleanLyrics = await inspectStyle(desk, '.sp-lyrics-stage');
  const deskCleanRight = await inspectStyle(desk, '.spm-right');
  assert.equal(isVisibleInteractive(deskCleanLyrics), true, '桌面端清爽模式打开接下来时歌词舞台应保持可见');
  assert.equal(isVisibleInteractive(deskCleanRight), true, '桌面端清爽模式右栏应可见');
  assert.ok(deskCleanLyrics.rect.right <= deskCleanRight.rect.left + 2, '桌面端清爽模式歌词与右栏应左右并排互不重叠');
  await snap(desk, '08-desktop-clean.png');
  console.log(`METRICS 390x844: seekW=${phonePodMetrics.seek.width}px podH=${phonePodMetrics.pod.height}px omniTop=${phoneOmniCheck.omniTop} omniBottom=${phoneOmniCheck.omniBottom} podTop=${phoneOmniCheck.podTop} lyricH=${phoneOmniCheck.omniTop - phoneOmniCheck.topBottom}px scrollW=${phonePodMetrics.scrollWidth}/${phonePodMetrics.innerWidth} | 1280x800: seekW=${deskPodMetrics.seekWidth}px volW=${deskPodMetrics.volWidth}px | DESKTOP_BAR: ${desktopBarSummary.join(' ')}`);
  await desk.close();
} finally {
  await browser.close();
  server.close();
}

console.log('OK space_music_mobile_overlay_behavior: 390x844 清爽唱机舱全宽进度条与曲库/清爽浮层零叠字、840x800 半屏高遮蔽暗底、1280x800 桌面三栏与清爽模式无退化');
