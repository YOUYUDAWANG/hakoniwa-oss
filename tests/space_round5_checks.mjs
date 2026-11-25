// 体验账本第 5 轮的回归（docs/ux-ledger.md U22 U23 U24 U25 U26），手机宽度 390：
// - 看图的工具条在两行顶栏下面，不和顶栏按钮叠在一起；
// - 日历的月历和当天详情不重叠；
// - 邮箱还没选信时，列表占满，不出「选左边一封信阅读」；
// - 放映厅首页的片名、简介不贴屏幕边。
// 桌面：搜索结果单击一首，只排这一首（不把整页结果都排进接下来）。
// 看大图开着「信息」按 Esc 只收信息（第 16 轮补 U44）。
// 半屏宽 944（第 13 轮补 U33 U37）：日历格子里六位数的金额不伸进隔壁格子；画桌一件作品中间的图那栏至少 380 像素。
// 夹具和数据沿用 space_keyboard_audit.mjs。用法：node tests/space_round5_checks.mjs
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');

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
<title>体验账本第 5 轮</title>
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
  id: 's1', title: '青春コンプレックス', artist: '示例乐队', album: '青春コンプレックス',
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
    albums: [{ id: 'a1', name: '青春コンプレックス', artist: '示例乐队', song_count: 1 }],
    playlists: [], artists: [{ id: 'ar1', name: '示例乐队', song_count: 1 }],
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
const browser = await loadChromium().launch({ executablePath: fs.existsSync(chrome) ? chrome : undefined, headless: true });
const fails = [];
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
async function boot(page, hash) {
  await page.goto(`http://127.0.0.1:${port}/hk-harness.html?fixture=1${hash}`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 25000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
}
const goTab = (page, name) => page.evaluate((n) => [...document.querySelectorAll('[role="tab"]')].find((t) => t.textContent.trim().startsWith(n))?.click(), name);
const rect = (page, sel) => page.evaluate((s) => { const e = document.querySelector(s); if (!e) return null; const r = e.getBoundingClientRect(); return { top: r.top, bottom: r.bottom, left: r.left, right: r.right, h: r.height }; }, sel);

try {
  const phone = await browser.newPage({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce' });
  await boot(phone, '#/space');
  await wait(500);
  const topBottom = await phone.evaluate(() => Math.max(...[...document.querySelectorAll('.sp-topbar .sp-top-right > *')].filter((n) => n.getClientRects().length).map((n) => n.getBoundingClientRect().bottom)));

  // 看图：工具条在顶栏下面
  await goTab(phone, '看图');
  await wait(900);
  const chromeR = await rect(phone, '.sp-gal-chrome');
  if (!chromeR) fails.push('看图工具条没找到（夹具问题）');
  else if (chromeR.top < topBottom - 1) fails.push(`手机看图工具条和顶栏叠在一起：工具条 top ${Math.round(chromeR.top)} < 顶栏底 ${Math.round(topBottom)}`);

  // 看大图：顶上那组按钮都在屏幕里（U32，原来「信息」「更多」在屏幕右边外面）
  await phone.waitForSelector('.sp-wall-card', { timeout: 8000 }).catch(() => null);
  await phone.evaluate(() => document.querySelector('.sp-wall-card')?.click());
  await wait(1200);
  const vbar = await phone.evaluate(() => {
    const bar = document.querySelector('.sp-gal-viewer-bar.gx-vtop');
    if (!bar || !bar.getClientRects().length) return null;
    return [...bar.querySelectorAll('button')].filter((b) => b.getClientRects().length).map((b) => ({ t: (b.getAttribute('aria-label') || b.textContent || '').trim().slice(0, 6), r: b.getBoundingClientRect().right, l: b.getBoundingClientRect().left }));
  });
  if (!vbar) fails.push('手机看图点不开大图（夹具问题）');
  else {
    const out = vbar.filter((b) => b.r > 390 + 1 || b.l < -1);
    if (out.length) fails.push(`手机看大图有按钮在屏幕外：${out.map((b) => b.t).join('、')}`);
  }
  // 看大图开着「信息」按 Esc：先收信息，还在看大图；再按才回网格（U44）
  await phone.evaluate(() => document.querySelector('.sp-gal-viewer [aria-label^="信息"]')?.click());
  await wait(300);
  const layer = () => phone.evaluate(() => ({
    viewer: !document.querySelector('.sp-gal-viewer')?.hidden,
    info: !document.querySelector('.sp-gal-viewer .gx-info')?.hidden,
  }));
  const withInfo = await layer();
  if (!withInfo.info) fails.push('看大图点「信息」没打开（夹具问题）');
  await phone.keyboard.press('Escape');
  await wait(400);
  const afterInfoEsc = await layer();
  if (afterInfoEsc.info || !afterInfoEsc.viewer) fails.push(`看大图开着信息按 Esc 没有只收信息：${JSON.stringify(afterInfoEsc)}`);
  await phone.keyboard.press('Escape');
  await wait(400);

  // 日历：月历和当天详情不重叠
  await goTab(phone, '日历');
  await wait(1200);
  const grid = await rect(phone, '.sp-cal-grid');
  const detail = await rect(phone, '.sp-cal-detail');
  if (!grid || !detail) fails.push('日历没画出来（夹具问题）');
  else if (grid.bottom > detail.top + 1) fails.push(`手机日历月历盖住了当天详情：月历底 ${Math.round(grid.bottom)} > 详情顶 ${Math.round(detail.top)}`);
  // 手机上点一个日期：详情滚进来（U30）
  await phone.evaluate(() => [...document.querySelectorAll('.sp-cal-cell[data-cal-date]')].slice(-10)[0]?.click());
  await wait(1200);
  const det2 = await rect(phone, '.sp-cal-detail');
  if (det2 && det2.top > 844 * 0.55 && det2.bottom > 844) fails.push(`手机日历点了日期，当天详情还压在屏幕底下（top ${Math.round(det2.top)}）`);

  // 邮箱：没选信时列表占满
  await goTab(phone, '邮箱');
  await wait(1200);
  const mail = await phone.evaluate(() => {
    const empty = document.querySelector('.sp-mail-read-pane > .sp-mail-empty');
    const pane = document.querySelector('.sp-mail-read-pane');
    const list = document.querySelector('.sp-mail-list-pane');
    return { emptyShown: Boolean(empty && pane && pane.getClientRects().length), listH: list ? list.getBoundingClientRect().height : 0, vh: innerHeight };
  });
  if (mail.emptyShown) fails.push('手机邮箱没选信时还在半屏写「选左边一封信阅读」');
  // 打开一封信：信占满，列表收起；信头「‹ 收件箱」回到列表（U24 后半）
  await phone.evaluate(() => document.querySelector('.sp-mail-row-subj')?.closest('button, [role="button"], li, .sp-mail-row')?.click());
  await wait(900);
  const reading = await phone.evaluate(() => {
    const list = document.querySelector('.sp-mail-list-pane');
    const back = document.querySelector('.sp-mail-back');
    return { letter: Boolean(document.querySelector('.sp-mail-read-pane > .sp-mail-letter')), listShown: Boolean(list && list.getClientRects().length), back: Boolean(back && back.getClientRects().length) };
  });
  if (!reading.letter) fails.push('手机邮箱点一封信没打开（夹具问题）');
  else {
    if (reading.listShown) fails.push('手机上打开一封信，列表还占着半屏');
    if (!reading.back) fails.push('手机上读信没有「‹ 收件箱」回到列表');
    await phone.evaluate(() => document.querySelector('.sp-mail-back')?.click());
    await wait(500);
    const backed = await phone.evaluate(() => Boolean(document.querySelector('.sp-mail-list-pane')?.getClientRects().length));
    if (!backed) fails.push('点「‹ 收件箱」没回到列表');
  }

  // 放映厅：首页是海报墙（2026-11-18 起，之前是大剧照 + 横排），墙离屏幕边有距离、没有横着滑的一排
  await goTab(phone, '放映厅');
  await wait(1200);
  const wall = await rect(phone, '.sp-cin-wall .sp-cin-grid > *');
  if (!wall) fails.push('手机放映厅首页没有铺出海报墙');
  else if (wall.left < 12) fails.push(`手机放映厅首页的墙贴着屏幕边：left ${Math.round(wall.left)}`);
  if (await phone.evaluate(() => Boolean(document.querySelector('.sp-cin-row')))) fails.push('放映厅首页还有横着滑的一排');
  await phone.close();

  // 半屏宽（944）：日历月历和当天详情左右并排（U30）
  const half = await browser.newPage({ viewport: { width: 944, height: 741 }, reducedMotion: 'reduce' });
  await boot(half, '#/space');
  await goTab(half, '日历');
  await wait(1200);
  const hg = await rect(half, '.sp-cal-grid');
  const hd = await rect(half, '.sp-cal-detail');
  if (!hg || !hd) fails.push('半屏日历没画出来（夹具问题）');
  else if (hd.left < hg.right - 1 || hd.top > 741) fails.push(`半屏宽日历的当天详情不在旁边：月历右 ${Math.round(hg.right)}、详情 left ${Math.round(hd.left)} top ${Math.round(hd.top)}`);
  // 半屏宽一个格子约 70 像素：当天花了 -¥22,218 这种六位数时，金额换到日期下面，不伸进隔壁格子（U37）
  const expOver = await half.evaluate(() => {
    const top = [...document.querySelectorAll('.sp-cal-cell .sp-cal-cell-top')].find((t) => t.getClientRects().length);
    if (!top) return null;
    const meta = document.createElement('span');
    meta.className = 'sp-cal-cell-foot-meta';
    meta.innerHTML = '<span class="sp-cal-cell-exp">-¥22,218</span>';
    top.append(meta);
    const cell = top.closest('.sp-cal-cell').getBoundingClientRect();
    const exp = meta.firstChild.getBoundingClientRect();
    const out = { by: Math.round(exp.right - cell.right), cellW: Math.round(cell.width) };
    meta.remove();
    return out;
  });
  if (!expOver) fails.push('半屏日历找不到格子（夹具问题）');
  else if (expOver.by > 0) fails.push(`半屏宽日历的金额伸出格子 ${expOver.by}px：${JSON.stringify(expOver)}`);
  // 半屏宽打开画桌的一件作品：中间的图那一栏至少 380 像素（U33）
  const atlMid = await half.evaluate(() => {
    const desk = document.createElement('div');
    desk.className = 'atl-desk';
    desk.style.cssText = 'position:fixed;left:0;top:0;width:100vw;height:200px;';
    desk.innerHTML = '<div></div><div></div><div></div>';
    document.body.append(desk);
    const w = Math.round(desk.children[1].getBoundingClientRect().width);
    desk.remove();
    return w;
  });
  if (atlMid < 380) fails.push(`半屏宽画桌中间的图只有 ${atlMid}px 宽`);
  await half.close();

  // 搜索结果单击一首：只排这一首
  const page = await browser.newPage({ viewport: { width: 1280, height: 860 }, reducedMotion: 'reduce' });
  await boot(page, '#/space');
  const q = await page.evaluate(async () => {
    const { onlineTracksList } = await import('/static/space/music-online.js');
    const { musicPlayer } = await import('/static/views/os-music.js');
    const songs = ['a', 'b', 'c'].map((x) => ({ id: `online:ne:${x}`, title: `同一首 ${x}`, artist: '某人', duration: 200 }));
    const box = onlineTracksList(songs, { nowId: '', menuContext: null, navigate: () => {}, refreshBadge: () => {} }, { single: true });
    document.body.append(box);
    box.querySelector('[data-song-id="online:ne:b"]').click();
    await new Promise((r) => setTimeout(r, 300));
    const queue = musicPlayer.queue() || [];
    return { n: queue.length, cur: queue[musicPlayer.index()]?.id || '' };
  });
  if (q.n !== 1 || q.cur !== 'online:ne:b') fails.push(`搜索结果单击一首，接下来排了 ${q.n} 首（当前 ${q.cur}）`);
} finally {
  await browser.close();
  server.close();
}

if (fails.length) {
  console.error('FAIL\n' + fails.map((f) => ' - ' + f).join('\n'));
  process.exit(1);
}
console.log('OK space_round5_checks: 手机看图工具条、日历、邮箱、放映厅边距；搜索单击只排一首');
