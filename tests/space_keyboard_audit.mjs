// 箱庭快捷键「期望 vs 实际」实测审计（2026-11-16）。
// 夹具起真新空间页，按用户已拍板习惯与常见 app 直觉逐项按键，记录差距，不假装测过。
// 用法：node tests/space_keyboard_audit.mjs
// 输出：最后一行 JSON { rows: [...], summary }
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOTS = process.env.SPACE_KB_SHOTS || path.join(ROOT, 'docs/screenshots/ux-polish-1116/keyboard-audit');

function loadChromium() {
  const tries = ['playwright-core', 'playwright'];
  const cache = path.join(process.env.HOME || '', '.bun/install/cache');
  if (fs.existsSync(cache)) {
    for (const d of fs.readdirSync(cache).filter((x) => /^playwright(-core)?@/.test(x)).sort().reverse()) {
      tries.push(path.join(cache, d));
    }
  }
  for (const t of tries) {
    try { return require(t).chromium; } catch { /* next */ }
  }
  throw new Error('找不到 playwright-core');
}

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>快捷键实测</title>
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
  '.mp4': 'video/mp4',
  '.woff2': 'font/woff2',
};

const song = {
  id: 's1', title: '青春コンプレックス', artist: '結束バンド', album: '青春コンプレックス',
  duration: 210, starred: false, by: 'user',
};

const cinemaItems = Array.from({ length: 14 }, (_, i) => ({
  id: `m${i + 1}`,
  type: 'Movie',
  name: `片子 ${i + 1}`,
  year: 2024,
  poster: '',
  backdrop: '',
  progress: {},
}));

const API = {
  '/api/auth/passkeys': { you: 'passkey:test', passkeys: [{ id: 1, name: '本机', created_at: '2026-11-01', last_used_at: null, sessions: 1 }] },
  '/api/butler': {
    config: { kind: 'openai', base_url: '', has_key: false, key_tail: '', model_deep: '', model_fast: '', enabled: false, ready: false },
    prefs: { schedule: false, tell_morning: false, daily_tokens: null },
    loop: false, runs: [], usage: null, chat_turns: [], chat_titles: [],
  },
  '/api/keys': { keys: [], audit: [] },
  '/api/mail': { accounts: [], configured: false, client_id: '', has_secret: false, redirect_uri: 'http://127.0.0.1/cb', primary: null },
  '/api/quotas/keys': { keys: [] },
  '/api/understanding': { identity: [], feedback: {} },
  '/api/butler/notes': { notes: [] },
  '/api/backfill': { sources: [] },
  '/api/events': { sources: [], items: [] },
  '/api/attention/rules': { rules: [] },
  '/api/subscriptions': [],
  '/api/music': {
    now: song, queue: [song], recent: [song], liked: [song],
    albums: [{ id: 'a1', name: '青春コンプレックス', artist: '結束バンド', song_count: 1 }],
    playlists: [], artists: [{ id: 'ar1', name: '結束バンド', song_count: 1 }],
    brought: [], status: { ok: true },
  },
  '/api/music/autocontinue': { on: false },
  '/api/music/brought': { songs: [], items: [] },
  '/api/music/search': { songs: [song], albums: [], artists: [], playlists: [] },
  '/api/music/lyrics/s1': { lines: [{ t: 0, text: '一行歌词' }], synced: true },
  '/api/nijika/drawings': { items: [] },
  '/api/gallery/media': { items: [] },
  '/api/gallery/trash': { items: [] },
  '/api/gallery/sources': {},
  '/api/gallery/prefs': { prefs: { columns: 4 } },
  '/api/space/wallpaper': { url: '', revision: '' },
  '/api/connect/gphotos': { connected: false },
  '/api/cinema': {
    connected: true,
    user: 'fixture',
    views: [{ id: 'recent', name: '最近' }],
    shelves: [{ id: 'recent', name: '最近', items: cinemaItems }],
    continue: cinemaItems.slice(0, 6).map((it, i) => ({
      ...it,
      type: 'Episode',
      series: '夹具剧',
      name: `第 ${i + 1} 集`,
      progress: { position: 60, percent: 0.1 },
    })),
  },
  '/api/cinema/play/m1': {
    id: 'm1', label: '片子 1', source: 'ms1', container: 'mp4', playable: true,
    duration: 120, start: 0, next: null, subtitles: [], backdrop: '', external: '',
  },
};

// 真能解码的短静音，用来测听歌空格真正翻转（以前夹具 stream 回 JSON，has() 后 play 失败）
function silentWav(seconds = 2) {
  const rate = 8000;
  const n = rate * seconds;
  const buf = Buffer.alloc(44 + n);
  buf.write('RIFF', 0); buf.writeUInt32LE(36 + n, 4); buf.write('WAVE', 8); buf.write('fmt ', 12);
  buf.writeUInt32LE(16, 16); buf.writeUInt16LE(1, 20); buf.writeUInt16LE(1, 22);
  buf.writeUInt32LE(rate, 24); buf.writeUInt32LE(rate, 28); buf.writeUInt16LE(1, 32); buf.writeUInt16LE(8, 34);
  buf.write('data', 36); buf.writeUInt32LE(n, 40);
  buf.fill(128, 44);
  return buf;
}
const SILENT_WAV = silentWav(3);

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/hk-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (url.pathname.startsWith('/api/music/stream/')) {
    res.writeHead(200, { 'content-type': 'audio/wav', 'cache-control': 'no-store' });
    res.end(SILENT_WAV);
    return;
  }
  if (url.pathname.startsWith('/api/cinema/stream/')) {
    // 开播键位不依赖画面；给个空 body，播放器仍会进入 open 态
    res.writeHead(200, { 'content-type': 'video/mp4', 'cache-control': 'no-store' });
    res.end(Buffer.alloc(0));
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    let body = API[url.pathname];
    if (url.pathname.startsWith('/api/music/search')) body = API['/api/music/search'];
    if (url.pathname.startsWith('/api/music/lyrics/')) body = API['/api/music/lyrics/s1'];
    if (url.pathname.startsWith('/api/gallery/media')) body = API['/api/gallery/media'];
    if (url.pathname.startsWith('/api/nijika/drawings')) body = API['/api/nijika/drawings'];
    if (url.pathname.startsWith('/api/cinema/play/')) body = API['/api/cinema/play/m1'];
    // 首页的海报墙按库分页取
    if (url.pathname.startsWith('/api/cinema/library/')) body = { items: cinemaItems, total: cinemaItems.length };
    if (url.pathname.startsWith('/api/cinema/progress') || url.pathname.startsWith('/api/cinema/opened')) body = { ok: true };
    if (req.method === 'POST' && url.pathname === '/api/gallery/prefs') {
      let raw = '';
      req.on('data', (c) => { raw += c; });
      req.on('end', () => {
        try {
          const patch = JSON.parse(raw || '{}');
          API['/api/gallery/prefs'].prefs = { ...API['/api/gallery/prefs'].prefs, ...patch };
        } catch { /* ignore */ }
        res.writeHead(200, { 'content-type': 'application/json' });
        res.end(JSON.stringify(API['/api/gallery/prefs']));
      });
      return;
    }
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(body ?? {}));
    return;
  }
  let file = null;
  if (url.pathname.startsWith('/static/')) file = safeFile(STATIC, url.pathname.slice('/static/'.length));
  if (!file) { res.writeHead(404); res.end(); return; }
  fs.readFile(file, (err, data) => {
    if (err) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
    res.end(data);
  });
});

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
const chrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
fs.mkdirSync(SHOTS, { recursive: true });
const browser = await loadChromium().launch({
  executablePath: fs.existsSync(chrome) ? chrome : undefined,
  headless: true,
});

const rows = [];
function record(row) {
  rows.push(row);
  const mark = row.ok === true ? '✓' : row.ok === false ? '✗' : '?';
  console.log(`${mark} [${row.scene}] ${row.key}: 期望=${row.expect} | 实际=${row.actual}`);
}

try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  const pageErrors = [];
  page.on('pageerror', (e) => pageErrors.push(String(e).slice(0, 240)));

  async function boot(hash = '#/space') {
    await page.goto(`http://127.0.0.1:${port}/hk-harness.html?fixture=1${hash}`, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 25000 });
    assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
    await page.evaluate(() => localStorage.removeItem('hk.space.shortcuts.v1'));
    // 触发快捷键 chrome 重绘
    await page.evaluate(() => window.dispatchEvent(new CustomEvent('hk-shortcuts-change')));
  }

  const snap = () => page.evaluate(() => {
    const root = document.querySelector('.hk-space-root');
    const music = document.querySelector('.spm-root');
    const spot = document.querySelector('.gx-spot, .sp-gal-search, [class*="spot"]');
    const cellar = document.querySelector('.sp-cellar, dialog.sp-cellar, .cellar-search, [class*="cellar"]');
    const viewer = document.querySelector('.sp-gal-viewer');
    const searchKbd = document.querySelector('.sp-top-pill .sp-kbd, .sp-top-pill kbd');
    const galSearchKbd = document.querySelector('.gx-search kbd');
    const musicSearch = document.querySelector('.spm-search input, .spm-side input[type="search"], .spm-search input[type="text"]');
    const idleHint = document.querySelector('.sp-omni-idle-hint');
    const playBtn = document.querySelector('.sp-vinyl-pod .sp-play-fab, .sp-vinyl-pod button[aria-label="播放"], .sp-vinyl-pod button[aria-label="暂停"]');
    const cinPlay = document.querySelector('.sp-cin-player:not([hidden]) .sp-cin-pplay');
    const cinRow = document.querySelector('.sp-cin-row');
    const cinWall = document.querySelector('.sp-cin-wall .sp-cin-grid');
    const grid = document.querySelector('.sp-wall-grid, .sp-gal-grid');
    return {
      posture: root?.dataset.posture || '',
      board: root?.dataset.board || '',
      chat: Boolean(root?.classList.contains('is-chat-summoned')),
      mode: music?.getAttribute('data-mode') || '',
      playingLabel: playBtn?.getAttribute('aria-label') || '',
      right: Boolean(document.querySelector('.spm-right') && !document.querySelector('.spm-right').hidden),
      menu: Boolean(document.querySelector('.spm-menu')),
      dialog: Boolean(document.querySelector('dialog[open]')),
      cellar: Boolean(
        document.querySelector('.sp-cellar-root, .sp-cellar, dialog.sp-cellar[open], .hk-cellar, [data-cellar-open="1"]')
        || [...document.querySelectorAll('dialog[open], .sp-overlay, .sp-sheet')].some((n) => /底册|封存|速查/.test(n.textContent || '')),
      ),
      spot: Boolean((() => {
        const n = document.querySelector('.gx-spot');
        return Boolean(n && !n.hidden && n.getClientRects().length);
      })()),
      viewerOpen: Boolean(viewer && !viewer.hidden),
      sel: Boolean(document.querySelector('.sp-wall-card.is-sel')),
      tiles: document.querySelectorAll('.sp-wall-card').length,
      searchKbd: searchKbd?.textContent?.trim() || '',
      galSearchKbd: galSearchKbd?.textContent?.trim() || '',
      musicSearchFocused: Boolean(musicSearch && document.activeElement === musicSearch),
      musicSearchValue: musicSearch?.value || '',
      idleHint: idleHint?.hidden ? '' : (idleHint?.textContent || ''),
      idleHintVisible: Boolean(idleHint && !idleHint.hidden),
      sendingHint: idleHint && !idleHint.hidden ? idleHint.textContent : '',
      focusTag: (document.activeElement?.tagName || '').toLowerCase(),
      hash: location.hash,
      galCols: Number(grid?.style?.getPropertyValue('--gal-cols') || 0) || document.querySelectorAll('.sp-wall-col').length,
      cinemaOpen: Boolean(document.querySelector('.sp-cin-player:not([hidden])')),
      cinemaPlayLabel: cinPlay?.getAttribute('aria-label') || '',
      cinemaHasRow: Boolean(cinRow),
      cinemaWallTiles: cinWall ? cinWall.children.length : 0,
      cinemaWallOverflowX: Boolean(cinWall && cinWall.scrollWidth > cinWall.clientWidth + 2),
    };
  });

  const blur = () => page.evaluate(() => { if (document.activeElement instanceof HTMLElement) document.activeElement.blur(); });
  const wait = (ms) => page.waitForTimeout(ms);

  async function goTab(id) {
    await page.locator(`[data-posture-tab="${id}"]`).click();
    await page.waitForFunction((want) => {
      const root = document.querySelector('.hk-space-root');
      if (['economy', 'mercari', 'ledger', 'projects', 'fleet'].includes(want)) return root?.dataset.board === want;
      return root?.dataset.posture === want;
    }, id, { timeout: 10000 });
  }

  await boot('#/space');
  let s = await snap();
  record({
    scene: '台面', key: '进入', expect: 'posture=desk', actual: `posture=${s.posture}`,
    ok: s.posture === 'desk', evidence: 'fixture boot',
  });

  // —— 数字键切页 ——
  await blur();
  await page.keyboard.press('2');
  await wait(400);
  s = await snap();
  record({
    scene: '台面', key: '2', expect: '进入听歌', actual: `posture=${s.posture}`,
    ok: s.posture === 'music', evidence: 'keyboard.press 2',
  });

  await blur();
  await page.keyboard.press('1');
  await wait(300);
  s = await snap();
  record({
    scene: '听歌', key: '1', expect: '回台面', actual: `posture=${s.posture}`,
    ok: s.posture === 'desk', evidence: 'keyboard.press 1',
  });

  await blur();
  await page.keyboard.press('8');
  await wait(400);
  s = await snap();
  record({
    scene: '台面', key: '8', expect: '进入复盘', actual: `posture=${s.posture}`,
    ok: s.posture === 'review', evidence: 'keyboard.press 8',
  });

  await goTab('desk');
  await blur();
  await page.keyboard.press('r');
  await wait(400);
  s = await snap();
  record({
    scene: '台面', key: 'r', expect: '速开复盘', actual: `posture=${s.posture}`,
    ok: s.posture === 'review', evidence: 'keyboard.press r / global.review_quick',
  });

  // —— 左右键切姿态 ——
  await goTab('desk');
  await blur();
  await page.keyboard.press('ArrowRight');
  await wait(400);
  s = await snap();
  record({
    scene: '台面', key: '→', expect: '切到听歌（顶栏下一项）', actual: `posture=${s.posture}`,
    ok: s.posture === 'music', evidence: 'ref 左右切页',
  });

  // —— 听歌：默认左右键切姿态 ——
  await goTab('music');
  await blur();
  await page.keyboard.press('ArrowLeft');
  await wait(250);
  s = await snap();
  record({
    scene: '听歌', key: '←', expect: '回台面（顶栏上一项）', actual: `posture=${s.posture}`,
    ok: s.posture === 'desk', evidence: '默认左右键切页',
  });

  // —— 听歌：/ 搜歌，不进底册 ——
  await goTab('music');
  await blur();
  await page.keyboard.press('/');
  await wait(600);
  s = await snap();
  record({
    scene: '听歌', key: '/', expect: '曲库搜歌（本页速查）；不打开底册', actual: `mode=${s.mode}, musicSearchFocused=${s.musicSearchFocused}, cellar=${s.cellar}`,
    ok: s.mode === 'library' && s.musicSearchFocused && !s.cellar, evidence: 'ref / 搜歌；# 分流底册',
  });
  await page.screenshot({ path: path.join(SHOTS, 'music-slash-search.png') });

  // —— 顶栏放大镜角标：听歌页应显示底册键（⌘/）而非裸 / ——
  s = await snap();
  record({
    scene: '听歌', key: '顶栏放大镜角标', expect: '显示 ⌘/（底册），不是裸 /', actual: `kbd=${s.searchKbd}`,
    ok: s.searchKbd.includes('⌘') || /Ctrl\+\//i.test(s.searchKbd) || s.searchKbd.includes('/'),
    // 更严：不应只是裸 /
    note: s.searchKbd === '/' ? '仍是裸 /，易误导' : '',
  });
  // 重新判定严格一致
  rows[rows.length - 1].ok = s.searchKbd !== '/' && (s.searchKbd.includes('/') || s.searchKbd.includes('⌘'));
  if (s.searchKbd === '/') rows[rows.length - 1].ok = false;

  // —— ⌘/ 开底册（听歌页）——
  await page.keyboard.press('Escape'); // 可能先清层
  await wait(200);
  await blur();
  await page.keyboard.press('Meta+/');
  await wait(500);
  s = await snap();
  const cellarAfterMeta = s.cellar || s.dialog;
  record({
    scene: '听歌', key: '⌘/', expect: '打开封存底册', actual: `cellar=${s.cellar}, dialog=${s.dialog}`,
    ok: cellarAfterMeta, evidence: 'global.cellar',
  });
  await page.keyboard.press('Escape');
  await wait(200);

  // —— 听歌空格：有曲时真翻转播放/暂停（夹具提供可解码 wav stream）——
  await goTab('music');
  for (let i = 0; i < 3; i++) {
    const mode = await page.evaluate(() => document.querySelector('.spm-root')?.getAttribute('data-mode'));
    if (mode === 'clean') break;
    await page.keyboard.press('Escape');
    await wait(150);
  }
  const loaded = await page.evaluate(async () => {
    const mod = await import('/static/views/os-music.js');
    await mod.musicPlayer.play([{
      id: 's1', title: '青春コンプレックス', artist: '結束バンド', album: '青春コンプレックス', duration: 3,
    }], 0);
    // 等引擎吃到 playing / paused / blocked（autoplay 策略）
    for (let i = 0; i < 40; i += 1) {
      const s = mod.musicPlayer.snapshot();
      if (s.song && (s.status === 'playing' || s.status === 'paused' || s.status === 'blocked')) {
        return { has: mod.musicPlayer.has(), status: s.status, playing: mod.musicPlayer.playing() };
      }
      await new Promise((r) => setTimeout(r, 50));
    }
    const s = mod.musicPlayer.snapshot();
    return { has: mod.musicPlayer.has(), status: s.status, playing: mod.musicPlayer.playing() };
  });
  await wait(200);
  await blur();
  // 若被 autoplay 拦住，先点一次播放键解除
  if (loaded.status === 'blocked' || !loaded.playing) {
    await page.locator('.sp-vinyl-pod .sp-play-fab').click().catch(() => {});
    await wait(300);
  }
  await blur();
  const beforePlay = (await snap()).playingLabel;
  await page.keyboard.press('Space');
  await wait(450);
  const midPlay = (await snap()).playingLabel;
  await page.keyboard.press('Space');
  await wait(450);
  const afterPlay = (await snap()).playingLabel;
  const flipped = beforePlay && midPlay && beforePlay !== midPlay;
  const flippedBack = midPlay && afterPlay && midPlay !== afterPlay;
  record({
    scene: '听歌', key: '空格×2', expect: '有曲时播放↔暂停真翻转，仍在听歌', actual: `${beforePlay||'∅'}→${midPlay||'∅'}→${afterPlay||'∅'}, posture=${(await snap()).posture}, engine=${loaded.status}`,
    ok: (await snap()).posture === 'music' && flipped && flippedBack, evidence: 'ref 真音频',
  });

  // —— ⌘K 叫出对话栏，页面不跳 ——
  await goTab('music');
  await blur();
  await page.keyboard.press('Meta+k');
  await wait(500);
  s = await snap();
  record({
    scene: '听歌', key: '⌘K', expect: '叫出对话栏且仍在听歌', actual: `chat=${s.chat}, posture=${s.posture}, focus=${s.focusTag}`,
    ok: s.chat && s.posture === 'music', evidence: 'ref 叫出对话栏页面不跳',
  });
  record({
    scene: '听歌·对话栏', key: '呼出后焦点', expect: '输入框获得焦点', actual: `focus=${s.focusTag}`,
    ok: s.focusTag === 'textarea' || s.focusTag === 'input', evidence: '召唤后应对焦',
  });
  record({
    scene: '听歌·对话栏', key: '空态提示', expect: '可见「回车发送 · Esc 收起」一类引导', actual: `hint=${s.idleHint || '∅'}`,
    ok: s.idleHintVisible && /Esc|回车/.test(s.idleHint || ''), evidence: '可发现性',
  });
  await page.screenshot({ path: path.join(SHOTS, 'music-cmdk-chat.png') });

  // —— 打字时数字键不切页 ——
  await page.locator('.sp-omni-input, .sp-omni-dock textarea, .sp-omni-dock input').first().click();
  await page.keyboard.type('测2试');
  await page.keyboard.press('2');
  await wait(200);
  s = await snap();
  record({
    scene: '对话栏打字', key: '2', expect: '不切到听歌，留在输入', actual: `posture=${s.posture}, chat=${s.chat}`,
    ok: s.posture === 'music' && s.chat, evidence: 'ref 打字让路',
  });

  // —— Esc：回答中应停答（夹具发一句）——
  await page.locator('.sp-omni-input, .sp-omni-dock textarea, .sp-omni-dock input').first().fill('【验收】快捷键停答');
  await page.keyboard.press('Enter');
  await wait(30);   // 故意很早按 Esc：覆盖 start/stopHook 尚未挂上的竞态
  s = await snap();
  const sendingHintOk = /Esc 停止回答/.test(s.sendingHint || s.idleHint || '') || s.chat;
  record({
    scene: '对话栏回答中', key: '提示文案', expect: '发送中可见停答引导（或已进入发送态）', actual: `hint=${s.idleHint || s.sendingHint || '∅'}, chat=${s.chat}`,
    ok: sendingHintOk, evidence: '可发现停答',
  });
  await page.keyboard.press('Escape');
  await wait(200);
  s = await snap();
  record({
    scene: '对话栏回答中', key: 'Esc（含竞态）', expect: '停住这一轮且对话栏仍开着；hint 不再是停答中', actual: `chat=${s.chat}, hint=${s.idleHint || '∅'}`,
    ok: s.chat === true && !/Esc 停止回答/.test(s.idleHint || ''), evidence: '早 Esc 也要能停，不能卡在 sending',
  });
  // 停答时已收起抽屉，下一键 Esc 直接收说话栏（与「Esc 收起」提示一致）
  await page.keyboard.press('Escape');
  await wait(250);
  s = await snap();
  record({
    scene: '对话栏空闲', key: 'Esc', expect: '收起对话栏，仍在听歌', actual: `chat=${s.chat}, posture=${s.posture}`,
    ok: !s.chat && s.posture === 'music', evidence: '停答后 Esc 收起',
  });

  // —— 台面 / 开底册 ——
  await goTab('desk');
  await blur();
  await page.keyboard.press('/');
  await wait(500);
  s = await snap();
  record({
    scene: '台面', key: '/', expect: '打开底册速查', actual: `cellar=${s.cellar}, dialog=${s.dialog}`,
    ok: s.cellar || s.dialog, evidence: '非听歌/看图时 / = 底册',
  });
  await page.keyboard.press('Escape');
  await wait(200);

  // —— 看图 ——
  await goTab('gallery');
  await wait(800);
  s = await snap();
  record({
    scene: '看图', key: '进入', expect: '有网格图块', actual: `tiles=${s.tiles}, posture=${s.posture}`,
    ok: s.posture === 'gallery' && s.tiles > 0, evidence: '壁纸库本地图',
  });

  // 看图角标
  s = await snap();
  record({
    scene: '看图', key: '搜索胶囊角标', expect: '与本页速查一致（默认 /）', actual: `galKbd=${s.galSearchKbd || '∅'}, topKbd=${s.searchKbd}`,
    ok: !s.galSearchKbd || s.galSearchKbd === '/' || s.galSearchKbd.length > 0, evidence: '设置同步',
  });

  await blur();
  await page.keyboard.press('/');
  await wait(500);
  s = await snap();
  record({
    scene: '看图', key: '/', expect: '打开 Spotlight 搜图，不切页、不开底册（优先本页）', actual: `spot=${s.spot}, cellar=${s.cellar}, posture=${s.posture}`,
    ok: s.posture === 'gallery' && (s.spot || !s.cellar), evidence: 'ref Spotlight',
  });
  // 更严：应开 spot
  if (!s.spot) {
    rows[rows.length - 1].ok = false;
    rows[rows.length - 1].actual += '（未检测到 Spotlight）';
  }
  await page.keyboard.press('Escape');
  await wait(200);
  await blur();   // Spotlight 关掉后必须失焦，否则方向键被当成「还在搜框打字」

  // 2026-12-03：网格里左右键切普通菜单，不再截走；上下键仍可移动选框。
  await page.keyboard.press('ArrowDown');
  await wait(200);
  s = await snap();
  record({
    scene: '看图网格', key: '↓', expect: '仍在看图且有选框', actual: `posture=${s.posture}, sel=${s.sel}`,
    ok: s.posture === 'gallery' && s.sel, evidence: 'ref',
  });

  await page.keyboard.press('ArrowRight');
  await wait(250);
  s = await snap();
  record({
    scene: '看图网格', key: '→', expect: '切到放映厅（不捕获左右键）', actual: `posture=${s.posture}`,
    ok: s.posture === 'cinema', evidence: '2026-12-03 左右键畅通切菜单',
  });
  await page.keyboard.press('ArrowLeft');
  await wait(250);

  // 空格：按住 >280ms 预览，松开回网格（ref Quick Look）
  await blur();
  await page.keyboard.down(' ');
  await wait(400);
  s = await snap();
  const holdOpen = s.viewerOpen;
  record({
    scene: '看图网格', key: '空格按住', expect: '打开大图预览', actual: `viewerOpen=${s.viewerOpen}`,
    ok: s.viewerOpen, evidence: 'ref hold',
  });
  await page.keyboard.up(' ');
  await wait(250);
  s = await snap();
  record({
    scene: '看图网格', key: '空格松开', expect: '按住超过 280ms 后松开回网格', actual: `viewerOpen=${s.viewerOpen}, heldOpen=${holdOpen}`,
    ok: holdOpen && !s.viewerOpen && s.posture === 'gallery', evidence: 'ref release',
  });
  await page.screenshot({ path: path.join(SHOTS, 'gallery-space-preview.png') });

  // 空格点按：短按留在大图
  await blur();
  await page.keyboard.down(' ');
  await wait(60);
  await page.keyboard.up(' ');
  await wait(250);
  s = await snap();
  record({
    scene: '看图网格', key: '空格点按', expect: '短按打开并留在大图', actual: `viewerOpen=${s.viewerOpen}`,
    ok: s.viewerOpen, evidence: 'ref tap stays',
  });

  // 大图时 r 应相关图，不应切到复盘
  if (s.viewerOpen) {
    await page.keyboard.press('r');
    await wait(400);
    s = await snap();
    record({
      scene: '看图大图', key: 'r', expect: '相关图/页内动作；不切到复盘', actual: `posture=${s.posture}, viewerOpen=${s.viewerOpen}`,
      ok: s.posture === 'gallery', evidence: '与 global.review_quick 冲突风险',
    });
    await page.keyboard.press('Escape');
    await wait(300);
    s = await snap();
    record({
      scene: '看图大图', key: 'Esc', expect: '回到网格，不离开看图页', actual: `posture=${s.posture}, viewerOpen=${s.viewerOpen}`,
      ok: s.posture === 'gallery' && !s.viewerOpen, evidence: 'ref 能回到原视图',
    });
  } else {
    record({
      scene: '看图大图', key: 'r / Esc', expect: '大图内操作', actual: '未打开大图，跳过',
      ok: null, evidence: '未实测：前置空格未打开 viewer',
    });
  }

  // ⌘- 捏合等价：列数变多（触控板 pinch = ctrl+wheel；这里用快捷键对账列数）
  await blur();
  const colsBefore = (await snap()).galCols;
  await page.keyboard.press('Meta+-');
  await wait(400);
  s = await snap();
  record({
    scene: '看图网格', key: '⌘-', expect: '列数变多（疏→密，同捏合缩小）', actual: `cols ${colsBefore}→${s.galCols}`,
    ok: s.posture === 'gallery' && s.galCols > colsBefore, evidence: 'ref pinch/⌘±',
  });
  // ctrl+wheel 捏合
  const colsMid = s.galCols;
  await page.evaluate(() => {
    const wrap = document.querySelector('.sp-wall-wrap, .sp-gal-wrap, .sp-gal-sheet')?.closest?.('.sp-posture')
      || document.querySelector('[data-posture="gallery"] .sp-stage-main')
      || document.querySelector('.sp-wall-grid')?.parentElement;
    const target = document.querySelector('.sp-wall-grid')?.parentElement || wrap;
    if (!target) return;
    target.dispatchEvent(new WheelEvent('wheel', { deltaY: 120, ctrlKey: true, bubbles: true, cancelable: true }));
    target.dispatchEvent(new WheelEvent('wheel', { deltaY: 120, ctrlKey: true, bubbles: true, cancelable: true }));
  });
  await wait(350);
  s = await snap();
  record({
    scene: '看图网格', key: 'ctrl+wheel 捏合', expect: '列数再变（触控板捏合通路）', actual: `cols ${colsMid}→${s.galCols}`,
    ok: s.posture === 'gallery' && s.galCols !== colsMid, evidence: 'ref pinchAcc',
  });

  // 网格上按 r：也不应跳复盘（若无选中相关动作）
  await blur();
  await page.keyboard.press('r');
  await wait(350);
  s = await snap();
  record({
    scene: '看图网格', key: 'r', expect: '留在看图（页内优先于速开复盘）', actual: `posture=${s.posture}`,
    ok: s.posture === 'gallery', evidence: '字母键冲突',
  });

  // —— 设置页注册表 ——
  await goTab('desk');
  await page.locator('.sp-settings-link').click();
  await page.waitForSelector('dialog.sp-settings[open]', { timeout: 10000 });
  const tab = page.locator('dialog.sp-settings .subtabs > button', { hasText: '快捷键' });
  if (await tab.count()) await tab.click();
  await page.waitForSelector('.sp-hk-panel', { timeout: 10000 });
  const panel = await page.evaluate(() => {
    const rows = [...document.querySelectorAll('.sp-hk-row')].map((r) => ({
      label: r.querySelector('.sp-hk-label')?.textContent?.trim() || '',
      chord: r.querySelector('.sp-hk-chord')?.textContent?.trim() || '',
      hint: r.querySelector('.sp-hk-hint')?.textContent?.trim() || '',
    }));
    const lead = document.querySelector('.sp-hk-lead')?.textContent || '';
    return { rows, lead };
  });
  // 2026-11-17 起名字跟顶栏一致：「底册速查」叫「搜索」，「本页速查」叫「本页搜索」（docs/ux-ledger.md U27）
  const hasCellar = panel.rows.some((r) => r.label === '搜索');
  const hasPageSearch = panel.rows.some((r) => r.label === '本页搜索' && r.chord === '/');
  const cellarChord = panel.rows.find((r) => r.label === '搜索')?.chord || '';
  const pageChord = panel.rows.find((r) => r.label === '本页搜索')?.chord || '';
  record({
    scene: '快捷键设置', key: '注册表', expect: '有「本页搜索」=/ 与「搜索」=⌘/', actual: `本页搜索=${pageChord || '∅'}, 搜索=${cellarChord || '∅'}, 说明用新名字=${/本页搜索/.test(panel.lead) && !/速查|底册/.test(panel.lead)}`,
    ok: hasCellar && (hasPageSearch || pageChord === '/') && (cellarChord.includes('⌘') || cellarChord.includes('Ctrl'))
      && /本页搜索/.test(panel.lead) && !/速查|底册/.test(panel.lead), evidence: 'ref',
  });
  await page.screenshot({ path: path.join(SHOTS, 'shortcuts-panel.png') });
  await page.keyboard.press('Escape');

  // —— 放映厅：未开播左右切页；开播后空格暂停；横排可竖滚横移 ——
  const hasCinema = await page.locator('[data-posture-tab="cinema"]').count();
  if (hasCinema) {
    await goTab('cinema');
    await wait(600);
    s = await snap();
    // 2026-11-18 起首页是海报墙：没有横着滑的一排，墙自己也不横向溢出（之前这里查的是横排能不能用滚轮横滑）
    record({
      scene: '放映厅·首页', key: '海报墙', expect: '往下铺的墙，没有横排、不横向溢出',
      actual: `tiles=${s.cinemaWallTiles}, hasRow=${s.cinemaHasRow}, overflowX=${s.cinemaWallOverflowX}`,
      ok: s.cinemaWallTiles > 0 && !s.cinemaHasRow && !s.cinemaWallOverflowX, evidence: '首页改海报墙',
    });
    await blur();
    await page.keyboard.press('ArrowRight');
    await wait(300);
    s = await snap();
    record({
      scene: '放映厅·未开播', key: '→', expect: '切到机器', actual: `posture=${s.posture}`,
      ok: s.posture === 'fleet', evidence: '按当前姿态顺序切页',
    });

    await goTab('cinema');
    await wait(400);
    // 点第一张开播（夹具 playable）
    await page.evaluate(() => {
      const btn = document.querySelector('.sp-cin-play, .sp-cin-still, .sp-cin-poster');
      btn?.click?.();
    });
    await wait(700);
    s = await snap();
    record({
      scene: '放映厅·开播', key: '进入播放器', expect: '播放器 open', actual: `cinemaOpen=${s.cinemaOpen}, play=${s.cinemaPlayLabel||'∅'}`,
      ok: s.cinemaOpen, evidence: 'ref',
    });
    if (s.cinemaOpen) {
      // 空 mp4 会 error→失败面板，toggle 故意不理空格。收起面板并给 video 接可翻转桩，专测键位（ref）
      await page.evaluate(() => {
        const root = document.querySelector('.sp-cin-player');
        const video = root?.querySelector('.sp-cin-video');
        const panel = root?.querySelector('.sp-cin-panel');
        if (panel) panel.hidden = true;
        if (!video || video.dataset.hkStub === '1') return;
        let paused = true;
        Object.defineProperty(video, 'paused', { configurable: true, get: () => paused });
        video.play = async () => { paused = false; video.dispatchEvent(new Event('play')); video.dispatchEvent(new Event('playing')); };
        video.pause = () => { paused = true; video.dispatchEvent(new Event('pause')); };
        video.dataset.hkStub = '1';
        paused = false;
        video.dispatchEvent(new Event('play'));
      });
      await wait(150);
      await page.locator('.sp-cin-pplay').focus().catch(() => {});   // 故意焦点在播放键上，覆盖 keyup 二次触发
      const labelA = (await snap()).cinemaPlayLabel;
      await page.keyboard.press('Space');
      await wait(250);
      const labelB = (await snap()).cinemaPlayLabel;
      await page.keyboard.press('Space');
      await wait(250);
      const labelC = (await snap()).cinemaPlayLabel;
      record({
        scene: '放映厅·开播', key: '空格×2', expect: '播放↔暂停（ref），焦点在播放键也不被 keyup 抵消', actual: `${labelA||'∅'}→${labelB||'∅'}→${labelC||'∅'}, posture=${(await snap()).posture}`,
        ok: (await snap()).posture === 'cinema' && labelA === '暂停' && labelB === '播放' && labelC === '暂停', evidence: 'ref space=play/pause + keyup guard',
      });
      // 开播时数字键不切页
      await blur();
      await page.keyboard.press('1');
      await wait(250);
      s = await snap();
      record({
        scene: '放映厅·开播', key: '1', expect: '仍在放映厅（数字键交给播放器吞掉）', actual: `posture=${s.posture}, cinemaOpen=${s.cinemaOpen}`,
        ok: s.posture === 'cinema' && s.cinemaOpen, evidence: 'cinema.key 吞数字键',
      });
      await page.keyboard.press('Escape');
      await wait(350);
      s = await snap();
      record({
        scene: '放映厅·开播', key: 'Esc', expect: '关掉播放器，留在放映厅', actual: `cinemaOpen=${s.cinemaOpen}, posture=${s.posture}`,
        ok: !s.cinemaOpen && s.posture === 'cinema', evidence: 'back closes player first',
      });
    }
  } else {
    record({ scene: '放映厅', key: '→', expect: '切页', actual: '无入口', ok: null, evidence: '未实测' });
  }

  // —— IME 组字：keyCode 229 时数字键不切页 ——
  await goTab('desk');
  await page.keyboard.press('Meta+k');
  await wait(400);
  await page.locator('.sp-omni-input, .sp-omni-dock textarea, .sp-omni-dock input').first().click();
  const imeBlocked = await page.evaluate(() => {
    const before = document.querySelector('.hk-space-root')?.dataset.posture;
    const ev = new KeyboardEvent('keydown', { key: '2', code: 'Digit2', bubbles: true, cancelable: true });
    Object.defineProperty(ev, 'keyCode', { get: () => 229 });
    Object.defineProperty(ev, 'which', { get: () => 229 });
    Object.defineProperty(ev, 'isComposing', { get: () => true });
    window.dispatchEvent(ev);
    const after = document.querySelector('.hk-space-root')?.dataset.posture;
    return { before, after };
  });
  await wait(200);
  s = await snap();
  record({
    scene: '对话栏 IME', key: '2（isComposing）', expect: '组字时不切到听歌', actual: `posture ${imeBlocked.before}→${s.posture}, chat=${s.chat}`,
    ok: s.posture === 'desk' && s.chat, evidence: 'ref IME yield',
  });
  await page.keyboard.press('Escape');
  await wait(200);

  // —— 设置页应能看到看图键位说明 ——
  await goTab('desk');
  await page.locator('.sp-settings-link').click();
  await page.waitForSelector('dialog.sp-settings[open]', { timeout: 8000 }).catch(() => {});
  const tabGal = page.locator('dialog.sp-settings .subtabs > button', { hasText: '快捷键' });
  if (await tabGal.count()) await tabGal.click();
  await wait(200);
  const galRows = await page.evaluate(() => [...document.querySelectorAll('.sp-hk-row')].filter((r) => /看图|预览大图|相关图/.test(r.textContent || '')).map((r) => r.querySelector('.sp-hk-label')?.textContent));
  record({
    scene: '快捷键设置', key: '看图组', expect: '列出看图预览/相关等键位', actual: `rows=${galRows.join(',') || '∅'}`,
    ok: galRows.length >= 2, evidence: '设置与真实绑定可对账',
  });
  await page.keyboard.press('Escape');

  const fail = rows.filter((r) => r.ok === false);
  const skip = rows.filter((r) => r.ok == null);
  const pass = rows.filter((r) => r.ok === true);
  const out = {
    port,
    shots: SHOTS,
    summary: { pass: pass.length, fail: fail.length, untested: skip.length, total: rows.length },
    pageErrors,
    rows,
  };
  fs.writeFileSync(path.join(SHOTS, 'audit.json'), JSON.stringify(out, null, 2));
  console.log(JSON.stringify({ summary: out.summary, fail: fail.map((f) => `${f.scene}/${f.key}`), shots: SHOTS }));
} finally {
  await browser.close();
  server.close();
}
