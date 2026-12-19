// 手机听歌歌词/队列浮层与底页双曝光叠字回归（2026-11-24）：
// - 390x844 曲库模式与清爽模式触发 [data-right-open] 时，底层被覆盖区域隐藏且 pointer-events: none，
//   浮层干净浮在壁纸暗纱上、无毛玻璃，底部 .sp-vinyl-pod 可见、互不遮挡、可点击关闭并恢复底层；
// - 840x800（721-980px 半屏侧浮）提高 .spm-right 暗底遮蔽度（无毛玻璃），底层导航与主区仍并存可见；
// - 1280x800 桌面宽屏曲绘与曲库与清爽模式无退化。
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
  <text x="150" y="162" text-anchor="middle" font-size="42" font-weight="800" fill="#fff">KESSOKU</text>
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
  { id: 's1', title: '青春コンプレックス', artist: '結束バンド', album: '結束バンド', albumId: 'a1', artistId: 'ar1', duration: 204, starred: true, by: 'user', coverArt: 'c1' },
  { id: 's2', title: 'ギターと孤独と蒼い惑星', artist: '結束バンド', album: '結束バンド', albumId: 'a1', artistId: 'ar1', duration: 228, starred: false, by: 'nijika', why: '吉他进来的那一下很提神', coverArt: 'c2' },
  { id: 's3', title: 'あのバンド', artist: '結束バンド', album: '結束バンド', albumId: 'a1', artistId: 'ar1', duration: 213, starred: true, by: 'user', coverArt: 'c3' },
  { id: 's4', title: '星座になれたら', artist: '結束バンド', album: '結束バンド', albumId: 'a1', artistId: 'ar1', duration: 258, starred: false, by: 'user', coverArt: 'c4' },
  { id: 's5', title: '幻愛流', artist: '結束バンド', album: '結束バンド', albumId: 'a1', artistId: 'ar1', duration: 194, starred: true, by: 'user', coverArt: 'c1' },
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
  { id: 'a1', name: '結束バンド', artist: '結束バンド', songCount: 14, coverArt: 'c1' },
  { id: 'a2', name: 'Re:結束バンド', artist: '結束バンド', songCount: 6, coverArt: 'c2' },
  { id: 'a3', name: '光の中へ', artist: '結束バンド', songCount: 2, coverArt: 'c3' },
  { id: 'a4', name: 'We will', artist: '結束バンド', songCount: 4, coverArt: 'c4' },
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
        { id: 'm1', name: '🟠 下北泽排练室', songCount: 12 },
      ],
    },
    recent: songs,
    liked: [songs[0], songs[2]],
    albums,
    playlists: [{ id: 'p1', name: '深夜循环', song_count: 4 }],
    artists: [{ id: 'ar1', name: '結束バンド', song_count: 4 }],
    brought: [],
    status: { ok: true },
  },
  '/api/music/autocontinue': { on: true },
  '/api/music/brought': { songs: [], items: [] },
  '/api/music/search': { songs, albums: [], artists: [], playlists: [] },
  '/api/music/lyrics/s1': lyricsPayload,
  '/api/music/foryou': {
    headline: '今晚节奏偏快，先接几首乐队摇滚',
    daily: { songs: songs.slice(0, 4) },
    fresh: { songs: songs.slice(1) },
    picks: songs.slice(1),
    mixes: [{ id: 'm1', title: '下北泽排练室', count: 12 }],
    albums: [{ id: 'a1', name: '結束バンド', artist: '結束バンド', song_count: 4, coverArt: 'c1' }],
  },
  '/api/music/radio/stations': {
    style: 'explore',
    styles: [
      { id: 'familiar', label: '熟悉' },
      { id: 'balanced', label: '平衡' },
      { id: 'explore', label: '探索' },
    ],
    stations: [
      { id: 'personal', kind: 'personal', title: '私人电台', tag: '无限漫游', covers: ['c1', 'c2', 'c3', 'c4'] },
      { id: 'theme-1', kind: 'theme', title: '常听顺耳', tag: '高完播 · 久违红心', covers: ['c1', 'c2', 'c3', 'c4'] },
      { id: 'theme-2', kind: 'theme', title: '新歌雷达', tag: '同圈层新声', covers: ['c2', 'c3', 'c4', 'c1'] },
    ],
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

  // 曲库初始状态：底层可见（含「现在听」私人电台双主舞台与三段探索度胶囊单行不折字），右栏关闭
  assert.equal(await phone.evaluate(() => document.querySelector('.spm-root')?.hasAttribute('data-right-open')), false, '手机曲库初始不应自动展开右栏');
  assert.equal(isVisibleInteractive(await inspectStyle(phone, '.spm-side')), true, '手机曲库初始 .spm-side 应可见');
  assert.equal(isVisibleInteractive(await inspectStyle(phone, '.spm-main')), true, '手机曲库初始 .spm-main 应可见');
  assert.equal(isVisibleInteractive(await inspectStyle(phone, '.sp-vinyl-pod')), true, '手机曲库初始 .sp-vinyl-pod 应可见');
  const phoneRadioSeg = await phone.evaluate(() => [...document.querySelectorAll('.spm-radio-seg .sp-seg-btn')].map((b) => {
    const r = b.getBoundingClientRect();
    return { text: b.textContent.trim(), width: Math.round(r.width), height: Math.round(r.height), top: Math.round(r.top) };
  }));
  // 私人电台改由 YouTube Music 挑歌（2026-12-06），首页不再摆熟悉 / 平衡 / 探索那几档
  assert.equal(phoneRadioSeg.length, 0, `手机「现在听」不应再有探索度胶囊，实际: ${JSON.stringify(phoneRadioSeg)}`);

  // 曲库点击底栏「播放列表」打开队列浮层，验证底层隐藏且无叠字
  await phone.evaluate(() => [...document.querySelectorAll('.sp-vinyl-pod button')].find((b) => /^播放列表/.test(b.getAttribute('aria-label') || ''))?.click());
  await wait(350);
  assert.equal(await phone.evaluate(() => document.querySelector('.spm-root')?.hasAttribute('data-right-open')), true, '点「看接下来」后应设置 [data-right-open]');
  assert.equal(isHiddenUnderlying(await inspectStyle(phone, '.spm-side')), true, '点「看接下来」后 .spm-side 必须隐藏且 pointer-events:none');
  assert.equal(isHiddenUnderlying(await inspectStyle(phone, '.spm-main')), true, '点「看接下来」后 .spm-main 必须隐藏且 pointer-events:none');
  const libQueueRight = await inspectStyle(phone, '.spm-right');
  const libQueueBar = await inspectStyle(phone, '.sp-vinyl-pod');
  assert.equal(isVisibleInteractive(libQueueRight), true, '点「看接下来」后 .spm-right 应可见');
  assert.equal(libQueueRight.backdropFilter, 'none', `手机 .spm-right 不应引入毛玻璃，实际: ${libQueueRight.backdropFilter}`);
  assert.ok(libQueueRight.rect.width >= 390 * 0.8, `手机 .spm-right 应铺满主宽，实际: ${libQueueRight.rect.width}px`);
  assert.equal(isVisibleInteractive(libQueueBar), true, '点「看接下来」后 .sp-vinyl-pod 应保持可见');
  assert.ok(libQueueRight.rect.bottom <= libQueueBar.rect.top + 1, `手机曲库开接下来 .spm-right 不得遮挡 .sp-vinyl-pod（right.bottom=${libQueueRight.rect.bottom}, bar.top=${libQueueBar.rect.top}）`);
  await snap(phone, '02-mobile-library-queue.png');

  // 曲库切「歌词」页签
  await phone.evaluate(() => [...document.querySelectorAll('.spm-tabs button[role="tab"]')].find((b) => b.textContent.trim() === '歌词')?.click());
  await wait(350);
  const libLyricsSide = await inspectStyle(phone, '.spm-side');
  const libLyricsMain = await inspectStyle(phone, '.spm-main');
  const libLyricsRight = await inspectStyle(phone, '.spm-right');
  const libLyricsBar = await inspectStyle(phone, '.sp-vinyl-pod');
  assert.equal(isHiddenUnderlying(libLyricsSide), true, `手机曲库开歌词时 .spm-side 必须隐藏且 pointer-events:none，实际: ${JSON.stringify(libLyricsSide)}`);
  assert.equal(isHiddenUnderlying(libLyricsMain), true, `手机曲库开歌词时 .spm-main 必须隐藏且 pointer-events:none，实际: ${JSON.stringify(libLyricsMain)}`);
  assert.equal(isVisibleInteractive(libLyricsRight), true, `手机曲库开歌词时 .spm-right 应可见，实际: ${JSON.stringify(libLyricsRight)}`);
  assert.equal(libLyricsRight.backdropFilter, 'none', `手机 .spm-right 不应引入毛玻璃，实际: ${libLyricsRight.backdropFilter}`);
  assert.equal(isVisibleInteractive(libLyricsBar), true, `手机曲库开歌词时 .sp-vinyl-pod 应保持可见，实际: ${JSON.stringify(libLyricsBar)}`);
  assert.ok(libLyricsRight.rect.bottom <= libLyricsBar.rect.top + 1, `手机曲库 .spm-right 不得遮挡 .sp-vinyl-pod（right.bottom=${libLyricsRight.rect.bottom}, bar.top=${libLyricsBar.rect.top}）`);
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
    const heart = pod?.querySelector('.sp-vinyl-top > .spm-heart');
    const dislike = pod?.querySelector('.sp-vinyl-top > .spm-dislike');
    const more = pod?.querySelector('.sp-vinyl-top > .spm-pod-more');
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
    const artTargets = [...pod.querySelectorAll('.spm-art-capsule > :is(.spm-song-art, .spm-song-art-more)')].map((b) => {
      const r = b.getBoundingClientRect();
      const x = r.left + r.width / 2, y = r.top + r.height / 2;
      return { text: b.textContent.trim(), hits: [-15, 15].every(dy => b.contains(document.elementFromPoint(x, y + dy))) };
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
      heart: rect(heart),
      dislike: rect(dislike),
      more: rect(more),
      seekRow: rect(seekRow),
      seek: rect(seek),
      volDisplay: vol ? getComputedStyle(vol).display : null,
      volRect: rect(vol),
      actions: rect(actions),
      artTargets,
      chips,
    };
  });
  assert.ok(phonePodMetrics.heart && phonePodMetrics.dislike && phonePodMetrics.more, `390x844 顶行应包含喜欢/不喜欢/更多三颗图标键: ${JSON.stringify(phonePodMetrics)}`);
  assert.ok(Math.abs(phonePodMetrics.dislike.top - phonePodMetrics.heart.top) <= 4 && phonePodMetrics.dislike.bottom <= phonePodMetrics.seekRow.top + 2, `390x844 不喜欢图标不得掉出顶行压到进度条下方: heart=${JSON.stringify(phonePodMetrics.heart)}, dislike=${JSON.stringify(phonePodMetrics.dislike)}, seekRow=${JSON.stringify(phonePodMetrics.seekRow)}`);
  assert.ok(phonePodMetrics.seek && phonePodMetrics.seek.width >= 220, `390x844 清爽模式 input.sp-seek-range 宽度应 >= 220px，实际: ${JSON.stringify(phonePodMetrics.seek)}`);
  assert.ok(phonePodMetrics.seekRow && phonePodMetrics.cover && phonePodMetrics.seekRow.top >= phonePodMetrics.cover.bottom - 2, `390x844 进度条应独立位于封面下方整行，实际: cover=${JSON.stringify(phonePodMetrics.cover)}, seekRow=${JSON.stringify(phonePodMetrics.seekRow)}`);
  assert.equal(phonePodMetrics.volDisplay, 'none', `390x844 清爽模式音量滑块 .spm-vol 应隐藏，实际 display=${phonePodMetrics.volDisplay}`);
  assert.equal(phonePodMetrics.volRect?.width, 0, `390x844 清爽模式音量滑块宽度应为 0，实际: ${JSON.stringify(phonePodMetrics.volRect)}`);
  assert.ok(phonePodMetrics.chips.length >= 4, `390x844 功能胶囊应至少可见 4 颗，实际: ${JSON.stringify(phonePodMetrics.chips)}`);
  const center = chip => (chip.top + chip.bottom) / 2;
  const firstChipCenter = center(phonePodMetrics.chips[0]);
  for (const c of phonePodMetrics.chips) {
    assert.ok(Math.abs(center(c) - firstChipCenter) <= 4, `390x844 功能胶囊不得折成两行：${JSON.stringify(phonePodMetrics.chips)}`);
  }
  assert.equal(phonePodMetrics.artTargets.length, 2, '曲绘开关与更多操作都要独立可触控');
  assert.ok(phonePodMetrics.artTargets.every(x => x.hits), `曲绘控件上下边缘的实际目标过小: ${JSON.stringify(phonePodMetrics.artTargets)}`);
  assert.ok(phonePodMetrics.chips[phonePodMetrics.chips.length - 1].right <= phonePodMetrics.actions.right + 1, `390x844 默认 4 颗胶囊应完整落在一行不裁切：chips=${JSON.stringify(phonePodMetrics.chips)}, actions=${JSON.stringify(phonePodMetrics.actions)}`);
  assert.ok(phonePodMetrics.pod && phonePodMetrics.pod.height <= 195, `390x844 .sp-vinyl-pod 总高度应 <= 195px，实际: ${JSON.stringify(phonePodMetrics.pod)}`);
  assert.ok(phonePodMetrics.scrollWidth <= phonePodMetrics.innerWidth, `390x844 全页不得横向溢出：scrollWidth=${phonePodMetrics.scrollWidth}, innerWidth=${phonePodMetrics.innerWidth}`);

  // 即使 MV 胶囊同时显示（全部 5 颗胶囊：MV/说说这首/播放列表/曲绘/曲库），仍严格保持单行、曲库不被裁切可点且全页无横向溢出
  const withMvMetrics = await phone.evaluate(() => {
    const mvChip = document.querySelector('.sp-vinyl-pod .spm-mv-chip');
    if (mvChip) mvChip.hidden = false;
    const pod = document.querySelector('.sp-vinyl-pod');
    const actions = pod?.querySelector('.sp-music-actions');
    const ar = actions.getBoundingClientRect();
    const chips = [...document.querySelectorAll('.sp-vinyl-pod .sp-music-actions .sp-chip-btn')]
      .filter((b) => !b.hidden && getComputedStyle(b).display !== 'none' && b.getClientRects().length > 0)
      .map((b) => {
        const r = b.getBoundingClientRect();
        return { text: b.textContent.trim(), left: Math.round(r.left), right: Math.round(r.right), top: Math.round(r.top), bottom: Math.round(r.bottom), width: Math.round(r.width) };
      });
    const libBtn = [...document.querySelectorAll('.sp-vinyl-pod .sp-music-actions .sp-chip-btn')].find((b) => b.textContent.trim() === '曲库');
    const lr = libBtn?.getBoundingClientRect();
    const hit = lr ? document.elementFromPoint(lr.left + lr.width / 2, lr.top + lr.height / 2) : null;
    const res = {
      podHeight: Math.round(pod.getBoundingClientRect().height),
      actionsRight: Math.round(ar.right),
      libClickable: Boolean(hit && libBtn && (hit === libBtn || libBtn.contains(hit))),
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
      chips,
    };
    if (mvChip) mvChip.hidden = true;
    return res;
  });
  assert.ok(withMvMetrics.chips.length >= 5, `显示 MV 时应有 5 颗胶囊，实际: ${JSON.stringify(withMvMetrics.chips)}`);
  for (const c of withMvMetrics.chips) {
    assert.ok(Math.abs(center(c) - center(withMvMetrics.chips[0])) <= 4, `含 MV 全部 5 颗胶囊不得折成两行：${JSON.stringify(withMvMetrics.chips)}`);
  }
  assert.ok(withMvMetrics.chips[withMvMetrics.chips.length - 1].right <= withMvMetrics.actionsRight + 1, `含 MV 时末颗「曲库」胶囊不得被裁出右边界：${JSON.stringify(withMvMetrics)}`);
  assert.equal(withMvMetrics.libClickable, true, `含 MV 时「曲库」胶囊中心点必须直接可点：${JSON.stringify(withMvMetrics)}`);
  assert.ok(withMvMetrics.podHeight <= 195, `含 MV 时 .sp-vinyl-pod 高度仍应 <= 195px，实际: ${withMvMetrics.podHeight}`);
  assert.ok(withMvMetrics.scrollWidth <= withMvMetrics.innerWidth, `含 MV 时全页不得横向溢出：${JSON.stringify(withMvMetrics)}`);

  // 390x844 清爽模式叫出说话栏：不遮挡唱机舱、唱机舱不被 .is-under-bubble 误隐藏、上方歌词区空间充裕
  await phone.evaluate(() => document.querySelector('[aria-label="打开对话"]')?.click());
  await wait(350);
  const phoneOmniCheck = await phone.evaluate(() => {
    const top = document.querySelector('.sp-topbar')?.getBoundingClientRect();
    const omni = document.querySelector('.sp-omni-bar')?.getBoundingClientRect();
    const podEl = document.querySelector('.sp-vinyl-pod');
    const pod = podEl?.getBoundingClientRect();
    return {
      topBottom: top ? Math.round(top.bottom) : 0,
      omniTop: omni ? Math.round(omni.top) : 0,
      omniBottom: omni ? Math.round(omni.bottom) : 0,
      podTop: pod ? Math.round(pod.top) : 0,
      podUnderBubble: Boolean(podEl?.classList.contains('is-under-bubble')),
      podOpacity: podEl ? getComputedStyle(podEl).opacity : '0',
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    };
  });
  assert.ok(phoneOmniCheck.omniBottom <= phoneOmniCheck.podTop + 1, `390x844 清爽模式说话栏不得压在唱机舱上：${JSON.stringify(phoneOmniCheck)}`);
  assert.equal(phoneOmniCheck.podUnderBubble, false, `390x844 清爽模式叫出说话栏时唱机舱不得被标成 is-under-bubble 隐藏：${JSON.stringify(phoneOmniCheck)}`);
  assert.ok(Number(phoneOmniCheck.podOpacity) > 0.9, `390x844 清爽模式叫出说话栏时唱机舱应保持可见：${JSON.stringify(phoneOmniCheck)}`);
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

  // 触控下收纳的入口仍可用，退出编辑后焦点回到可见入口。
  const lyricTools = phone.locator('.sp-lyrics-stage .spm-lyric-tools');
  const opt = lyricTools.getByRole('button', { name: '歌词选项' });
  await opt.click({ timeout: 3000 });
  await phone.getByRole('menuitem', { name: '校准歌词' }).click({ timeout: 2000 });
  await lyricTools.getByRole('button', { name: '完成校准' }).click({ timeout: 2000 });
  assert.ok(await opt.evaluate(n => document.activeElement === n), '校准结束焦点回到歌词选项');
  const checkCenter = async () => {
    const box = await phone.locator('.sp-vinyl-pod .sp-play-fab').boundingBox();
    assert.ok(Math.abs(box.x + box.width / 2 - phone.viewportSize().width / 2) < 2, '播放键保持居中');
  };
  await checkCenter();
  const more = phone.locator('.sp-vinyl-pod .spm-pod-more');
  await more.click();
  await phone.getByRole('menuitem', { name: '静音', exact: true }).click({ timeout: 2500 });
  await checkCenter();
  await phone.locator('.sp-vinyl-pod .spm-vol-btn[aria-label="取消静音"]').click({ timeout: 2500 });
  await more.click();
  await phone.getByRole('menuitem', { name: '睡眠定时', exact: true }).click({ timeout: 2500 });
  await phone.getByRole('menuitem', { name: '放完这首就停' }).click({ timeout: 2500 });
  await checkCenter();
  await phone.locator('.sp-vinyl-pod .spm-sleep.is-active').click({ timeout: 2500 });
  await phone.getByRole('menuitem', { name: '取消定时' }).click({ timeout: 2500 });

  // 清爽模式点「播放列表」
  await phone.evaluate(() => [...document.querySelectorAll('.sp-vinyl-pod button')].find((b) => b.textContent.trim() === '播放列表')?.click());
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
  await half.evaluate(() => [...document.querySelectorAll('.sp-vinyl-pod button')].find((b) => /^播放列表/.test(b.getAttribute('aria-label') || ''))?.click());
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
      const mv = document.querySelector('.sp-vinyl-pod .spm-mv-chip');
      return Boolean(mv && !mv.hidden && mv.getBoundingClientRect().width > 0);
    }, null, { timeout: 8000 });
    await wait(150);

    await snap(p, 'library-' + vp.width + '.png');
    const m = await p.evaluate(() => {
      const round = (r) => ({ left: Math.round(r.left * 10) / 10, right: Math.round(r.right * 10) / 10, top: Math.round(r.top * 10) / 10, bottom: Math.round(r.bottom * 10) / 10, width: Math.round(r.width * 10) / 10, height: Math.round(r.height * 10) / 10 });
      const bar = document.querySelector('.sp-vinyl-pod');
      const np = bar?.querySelector('.sp-vinyl-title-row');
      const mid = bar?.querySelector('.sp-transport-group');
      const prog = bar?.querySelector('.sp-seek-row');
      const nums = [...(prog?.querySelectorAll('.num') || [])].map((n) => ({ text: n.textContent.trim(), rect: round(n.getBoundingClientRect()) }));
      const tools = bar?.querySelector('.sp-music-actions');
      const vol = bar?.querySelector('input.spm-vol');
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
    assert.ok(!rectOverlap(m.mid, m.prog) && !rectOverlap(m.tools, m.prog), tag + ' 播控与工具不得遮挡进度');
    assert.ok(m.np.top >= m.bar.top && m.np.bottom <= m.bar.bottom, tag + ' 歌曲信息应留在播放器内');
    assert.ok(m.prog.width >= m.bar.width * .9, `${tag} .sp-seek-row 应横跨播放条，实际 ${m.prog.width}px`);
    if (vp.width > 1180) assert.ok(m.volDisplay !== 'none' && m.vol && m.vol.width >= 48, `${tag} 可见时 input.spm-vol 宽度应 >= 48px，实际 display=${m.volDisplay}, rect=${JSON.stringify(m.vol)}`);
    assert.ok(m.tools.right <= m.bar.right + 0.5, `${tag} .sp-vinyl-pod 不得越出 .sp-vinyl-pod 右边界: tools.right=${m.tools.right}, bar.right=${m.bar.right}`);
    for (const c of m.visibleToolChildren) {
      assert.ok(c.rect.left >= m.tools.left - 0.5 && c.rect.right <= m.tools.right + 0.5, `${tag} .sp-vinyl-pod 子控件「${c.label}」越界: child=${JSON.stringify(c.rect)}, tools=${JSON.stringify(m.tools)}`);
      assert.equal(rectOverlap(c.rect, m.prog), false, `${tag} .sp-vinyl-pod 子控件「${c.label}」与 .sp-seek-row 重叠: child=${JSON.stringify(c.rect)}, prog=${JSON.stringify(m.prog)}`);
      for (const num of m.nums) {
        assert.equal(rectOverlap(c.rect, num.rect), false, `${tag} .sp-vinyl-pod 子控件「${c.label}」压住时长「${num.text}」: child=${JSON.stringify(c.rect)}, num=${JSON.stringify(num.rect)}`);
      }
    }

    // 验证音量滑块真实可拖拽调音量
    const volAfter = await p.evaluate(async () => {
      const vol = document.querySelector('.sp-vinyl-pod input.spm-vol');
      vol.value = '42';
      vol.dispatchEvent(new Event('input', { bubbles: true }));
      const mod = await import('/static/views/os-music.js');
      return { inputVal: Number(vol.value), playerVol: Math.round((mod.musicPlayer.meta().volume ?? 0) * 100) };
    });
    assert.equal(volAfter.playerVol, 42, `${tag} 拖动音量滑块应同步更新播放器音量，实际: ${JSON.stringify(volAfter)}`);
    const player = await p.locator('.sp-vinyl-pod').elementHandle();
    const anchors = () => player.evaluate(node => {
      if (!node.isConnected) throw Error('切换时重建了播放条');
      return ['.sp-play-fab', '.sp-seek-range', '.spm-vol', '.spm-act-queue'].flatMap(sel => {
        const r = node.querySelector(sel).getBoundingClientRect();
        return [r.x,r.y,r.width,r.height].map(Math.round);
      });
    });
    const positions = await anchors();
    await p.click('.spm-to-clean');
    assert.deepEqual(await anchors(), positions, tag + ' 切回歌词时播放控件位移');
    await p.click('.sp-vinyl-pod .spm-act-library');
    assert.deepEqual(await anchors(), positions, tag + ' 切回曲库时播放控件位移');
    desktopBarSummary.push(`${tag}(np=${m.np.width},prog=${m.prog.width},tools=${m.tools.width},vol=${m.vol.width})`);
    await snap(p, `desktop-bar-${vp.width}x${vp.height}.png`);
    await p.close();
  }

  // ===== 4. 1280x800 桌面端：曲绘与曲库与清爽模式无退化 =====
  const desk = await browser.newPage({ viewport: { width: 1280, height: 800 }, reducedMotion: 'reduce' });
  await bootMusic(desk, 'library');
  const deskSide = await inspectStyle(desk, '.spm-side');
  const deskMain = await inspectStyle(desk, '.spm-main');
  assert.equal(await desk.locator('.spm-right').isVisible(),false,'默认保留画面');
  await desk.locator('.sp-vinyl-pod button[aria-label^="播放列表"]').click();
  await desk.locator('.spm-right').waitFor();
  const deskRight = await inspectStyle(desk, '.spm-right');
  assert.equal(isVisibleInteractive(deskSide), true, '桌面端 .spm-side 应可见');
  assert.equal(isVisibleInteractive(deskMain), true, '桌面端 .spm-main 应可见');
  assert.equal(isVisibleInteractive(deskRight), true, '队列应可展开');
  assert.ok(deskSide.rect.bottom <= deskMain.rect.top + 1 && deskRight.rect.right <= deskMain.rect.left + 1, '队列和上方分类不遮挡曲库');
  await desk.locator('.sp-vinyl-pod button[aria-label^="播放列表"]').click();
  await desk.locator('.spm-right').waitFor({state:'hidden'});
  const deskRadioSeg = await desk.evaluate(() => [...document.querySelectorAll('.spm-radio-seg .sp-seg-btn')].map((b) => {
    const r = b.getBoundingClientRect();
    return { text: b.textContent.trim(), width: Math.round(r.width), height: Math.round(r.height), top: Math.round(r.top) };
  }));
  // 私人电台改由 YouTube Music 挑歌（2026-12-06），首页不再摆熟悉 / 平衡 / 探索那几档
  assert.equal(deskRadioSeg.length, 0, `1280x800「现在听」不应再有探索度胶囊，实际: ${JSON.stringify(deskRadioSeg)}`);
  await snap(desk, '07-desktop-library.png');

  await desk.evaluate(() => document.querySelector('.spm-to-clean')?.click());
  await wait(450);

  // 1280x800 桌面清爽模式保持原有布局：进度条独占底部一行、音量滑块可见、点击切歌与进度拖拽无回归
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
  assert.equal(deskPodMetrics.infoDisplay, 'contents', `1280x800 桌面 .sp-vinyl-info 应共用播放器网格，实际: ${deskPodMetrics.infoDisplay}`);
  assert.ok(deskPodMetrics.seekWidth >= 1000, `1280x800 桌面进度条应铺满底栏：${JSON.stringify(deskPodMetrics)}`);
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

  await desk.evaluate(() => [...document.querySelectorAll('.sp-vinyl-pod button')].find((b) => b.textContent.trim() === '播放列表')?.click());
  await wait(350);
  const deskCleanLyrics = await inspectStyle(desk, '.sp-lyrics-stage');
  const deskCleanRight = await inspectStyle(desk, '.spm-right');
  assert.equal(isVisibleInteractive(deskCleanLyrics), true, '桌面端清爽模式打开接下来时歌词舞台应保持可见');
  assert.equal(isVisibleInteractive(deskCleanRight), true, '桌面端清爽模式右栏应可见');
  assert.ok(deskCleanLyrics.rect.right <= deskCleanRight.rect.left + 2, '桌面端清爽模式歌词与右栏应左右并排互不重叠');
  await desk.evaluate(() => document.querySelector('[aria-label="打开对话"]')?.click());
  await wait(350);
  const deskOmniCheck = await desk.evaluate(() => {
    const omni = document.querySelector('.sp-omni-bar')?.getBoundingClientRect();
    const podEl = document.querySelector('.sp-vinyl-pod');
    const pod = podEl?.getBoundingClientRect();
    return {
      omniBottom: omni ? Math.round(omni.bottom) : 0,
      podTop: pod ? Math.round(pod.top) : 0,
      podUnderBubble: Boolean(podEl?.classList.contains('is-under-bubble')),
      podOpacity: podEl ? getComputedStyle(podEl).opacity : '0',
    };
  });
  assert.ok(deskOmniCheck.omniBottom <= deskOmniCheck.podTop + 1, `1280x800 清爽模式说话栏不得压在唱机舱上：${JSON.stringify(deskOmniCheck)}`);
  assert.equal(deskOmniCheck.podUnderBubble, false, `1280x800 清爽模式叫出说话栏时唱机舱不得被标成 is-under-bubble 隐藏：${JSON.stringify(deskOmniCheck)}`);
  assert.ok(Number(deskOmniCheck.podOpacity) > 0.9, `1280x800 清爽模式叫出说话栏时唱机舱应保持可见：${JSON.stringify(deskOmniCheck)}`);
  await snap(desk, '08b-desktop-clean-omni.png');
  await desk.keyboard.press('Escape');
  await wait(200);
  await snap(desk, '08-desktop-clean.png');
  console.log(`METRICS 390x844: seekW=${phonePodMetrics.seek.width}px podH=${phonePodMetrics.pod.height}px omniTop=${phoneOmniCheck.omniTop} omniBottom=${phoneOmniCheck.omniBottom} podTop=${phoneOmniCheck.podTop} lyricH=${phoneOmniCheck.omniTop - phoneOmniCheck.topBottom}px scrollW=${phonePodMetrics.scrollWidth}/${phonePodMetrics.innerWidth} | 1280x800: seekW=${deskPodMetrics.seekWidth}px volW=${deskPodMetrics.volWidth}px | DESKTOP_BAR: ${desktopBarSummary.join(' ')}`);
  await desk.close();
} finally {
  await browser.close();
  server.close();
}

console.log('OK space_music_mobile_overlay_behavior: 390x844 清爽唱机舱全宽进度条与曲库/清爽浮层零叠字、840x800 半屏高遮蔽暗底、1280x800 桌面曲库与清爽模式无退化');
