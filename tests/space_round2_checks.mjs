// 体验账本第 2 轮的回归（docs/ux-ledger.md U03 U04 U05 U07 U16；第 12 轮补 U34，第 13 轮补 U14 U35 U36，第 14 轮补 U38 U39，第 15 轮补 U40，第 16 轮补 U43，第 18 轮补 U46，第 19 轮补 U47，第 20 轮补 U48；功能缺口 F15 F16 F14 F08 F17）：
// - 手机宽度（390）听歌曲库：播放条歌名看得见、有进度条、工具不挤出屏幕；带话题签叫出说话栏，输入框够宽。
// - 看图开着「显示选项」按 Esc：只关面板，还在看图。
// - 放映厅按 /：落到搜片名的框，不开全局搜索；搜不到时「库里没有 · 去下载」占满一行。
// - 桌面顶栏右上的图标按钮：悬停后很快在共享提示浮层里显示名字，提示不超出视口右缘；944 宽时按钮不盖住入口那排。
// 夹具和数据沿用 space_keyboard_audit.mjs。用法：node tests/space_round2_checks.mjs
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>体验账本第 2 轮</title>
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
  '/api/cinema/item/m1': {
    id: 'm1', type: 'Movie', name: '片子 1', year: 2024, poster: '', backdrop: '', overview: '夹具电影',
    runtime: 7200, progress: { position: 600, duration: 7200, percent: 8, played: false }, playable: true,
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

// 画桌夹具（F16 删作品）：一件空作品，PATCH archived 真的改状态，列表按 archived 分开
const ATL = { works: [{ id: 5, title: '', author: 'owner', cover_id: null, cover_url: null, archived: false, version_count: 1,
  created_at: '2026-11-17T12:00:00+00:00', updated_at: '2026-11-17T12:00:00+00:00' }] };
function atelierFixture(req, res, url) {
  const send = (body) => { res.writeHead(200, { 'content-type': 'application/json' }); res.end(JSON.stringify(body)); };
  const one = (w) => ({ work: w, today: 0, versions: [{ id: 9, work_id: w.id, parent_id: null, segments: {}, params: { size: '1536x1024', quality: 'high', n: 1 },
    refs: [], url: null, thumb_url: null, change: '', created_by: 'owner', created_at: w.created_at, images: [], job: null, prompt: '', pool: false }] });
  const m = url.pathname.match(/^\/api\/atelier\/works\/(\d+)$/);
  if (m) {
    const w = ATL.works.find((x) => x.id === Number(m[1]));
    if (!w) { res.writeHead(404, { 'content-type': 'application/json' }); res.end('{"detail":"没有这个作品"}'); return; }
    if (req.method === 'PATCH') {
      let raw = '';
      req.on('data', (c) => { raw += c; });
      req.on('end', () => { const body = JSON.parse(raw || '{}'); if ('archived' in body) w.archived = Boolean(body.archived); send(one(w)); });
      return;
    }
    send(one(w));
    return;
  }
  if (url.pathname === '/api/atelier/works') {
    const archived = url.searchParams.get('archived') === '1';
    send({ works: ATL.works.filter((w) => w.archived === archived), today: 0 });
    return;
  }
  if (url.pathname === '/api/atelier/materials') { send({ materials: [] }); return; }
  send({ items: [] });
}

const CHAT_THREADS = [
  { id: 51, title: '甲对话', updated_at: '2026-11-17T10:00:00Z' },
  { id: 52, title: '乙对话', updated_at: '2026-11-17T09:00:00Z' },
];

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
  if (url.pathname.startsWith('/api/atelier/')) { atelierFixture(req, res, url); return; }
  // 对话页（F14）：两段旧对话，各两条消息
  if (url.pathname === '/api/chat/threads' && req.method === 'GET') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ threads: CHAT_THREADS, more: false, pinned: [] }));
    return;
  }
  const chatOne = url.pathname.match(/^\/api\/chat\/threads\/(\d+)$/);
  if (chatOne && req.method === 'GET') {
    const id = Number(chatOne[1]);
    const thread = CHAT_THREADS.find((t) => t.id === id) || { id, title: `对话 ${id}` };
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ thread, messages: [
      { id: id * 10, parent_id: null, role: 'user', parts: [{ type: 'text', text: `${thread.title}：问一句` }], status: 'done' },
      { id: id * 10 + 1, parent_id: id * 10, role: 'assistant', status: 'done',
        parts: [{ type: 'text', text: '在呢，煤炉那边今天有三件待发货。' }, { type: 'mention', page: 'mercari', label: '煤炉经营' }] },
    ] }));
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
    if (url.pathname.startsWith('/api/cinema/search')) body = { items: [] };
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
const browser = await launchChromium();
const fails = [];
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

const inspectOmniBar = (page) => page.evaluate(() => {
  const bar = document.querySelector('.sp-omni-bar');
  if (!bar || !bar.getClientRects().length) return null;
  const br = bar.getBoundingClientRect();
  const input = bar.querySelector('.sp-omni-input');
  const buttons = [...bar.querySelectorAll('button')].filter((b) => !b.hidden && b.getClientRects().length);
  const overflowingButtons = buttons
    .map((b) => ({
      label: b.getAttribute('aria-label') || b.textContent.trim() || b.className,
      left: Math.round(b.getBoundingClientRect().left * 10) / 10,
      right: Math.round(b.getBoundingClientRect().right * 10) / 10,
    }))
    .filter((b) => b.right > br.right + 0.5 || b.left < br.left - 0.5);
  const spmBar = document.querySelector('.sp-vinyl-pod');
  const spmRect = spmBar && spmBar.getClientRects().length ? spmBar.getBoundingClientRect() : null;
  return {
    scrollWidth: bar.scrollWidth,
    clientWidth: bar.clientWidth,
    left: Math.round(br.left * 10) / 10,
    right: Math.round(br.right * 10) / 10,
    top: Math.round(br.top * 10) / 10,
    bottom: Math.round(br.bottom * 10) / 10,
    inputW: Math.round((input?.getBoundingClientRect().width || 0) * 10) / 10,
    buttonCount: buttons.length,
    overflowingButtons,
    spmTop: spmRect ? Math.round(spmRect.top * 10) / 10 : null,
  };
});

async function boot(page, hash) {
  await page.goto(`http://127.0.0.1:${port}/hk-harness.html?fixture=1${hash}`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 25000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
  await page.evaluate(() => localStorage.removeItem('hk.space.shortcuts.v1'));
}
const posture = (page) => page.evaluate(() => document.querySelector('.hk-space-root')?.dataset.posture || '');

try {
  // —— 手机宽度：曲库播放条、说话栏 ——
  const phone = await browser.newPage({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce' });
  await phone.addInitScript(() => { try { localStorage.setItem('hk.space.music.mode', 'library'); } catch { /* */ } });
  await boot(phone, '#/space/music');
  await wait(800);
  const bar = await phone.evaluate(() => {
    const b = document.querySelector('.sp-vinyl-pod');
    const title = b?.querySelector('.sp-vinyl-info > div');
    const prog = b?.querySelector('.sp-seek-row');
    const tools = [...(b?.querySelectorAll('.sp-vinyl-pod > *') || [])].filter((n) => getComputedStyle(n).display !== 'none');
    return {
      titleW: Math.round(title?.getBoundingClientRect().width || 0),
      progShown: Boolean(prog && getComputedStyle(prog).display !== 'none' && prog.getBoundingClientRect().width > 200),
      toolsOut: tools.filter((n) => { const r = n.getBoundingClientRect(); return r.left < 0 || r.right > innerWidth; }).length,
    };
  });
  if (bar.titleW < 60) fails.push(`手机播放条歌名一栏只有 ${bar.titleW}px`);
  if (!bar.progShown) fails.push('手机播放条没有进度条');
  if (bar.toolsOut) fails.push(`手机播放条有 ${bar.toolsOut} 个按钮在屏幕外`);
  await phone.evaluate(() => {
    // 带上「同听音乐」话题签：和曲库里「跟她聊这首」一样
    window.dispatchEvent(new CustomEvent('hakoniwa:chat-song', { detail: { target: { area: '音乐', title: '同听音乐 · 《青春コンプレックス》', context: '' } } }));
  });
  await wait(400);
  const talk = await phone.evaluate(() => {
    const i = document.querySelector('.sp-omni-input');
    const chip = document.querySelector('.sp-omni-topic-chip');
    return { w: Math.round(i?.getBoundingClientRect().width || 0), chip: Boolean(chip && !chip.hidden) };
  });
  if (talk.w < 200) fails.push(`手机说话栏输入框只有 ${talk.w}px（话题签：${talk.chip}）`);
  const phoneLibOmni = await inspectOmniBar(phone);
  if (!phoneLibOmni || phoneLibOmni.spmTop == null) fails.push(`手机 390x844 曲库说话栏或播放条缺失：${JSON.stringify(phoneLibOmni)}`);
  else {
    if (phoneLibOmni.scrollWidth > phoneLibOmni.clientWidth) fails.push(`手机 390x844 曲库说话栏横向溢出：${JSON.stringify(phoneLibOmni)}`);
    if (phoneLibOmni.overflowingButtons.length) fails.push(`手机 390x844 曲库说话栏按钮出胶囊：${JSON.stringify(phoneLibOmni)}`);
    if (phoneLibOmni.bottom > phoneLibOmni.spmTop - 6) fails.push(`手机 390x844 曲库说话栏遮挡或紧贴播放条（bar.bottom=${phoneLibOmni.bottom} > spm.top-6=${phoneLibOmni.spmTop - 6}）`);
  }
  // 底部「去看看」浮条、说话栏都不能压住播放器（U34）：曲库模式的播放条、清爽模式的唱机舱
  const overlapY = (a, b) => a && b && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 2;
  const box = (sel) => phone.evaluate((s) => { const e = document.querySelector(s); if (!e || !e.getClientRects().length) return null; const r = e.getBoundingClientRect(); return { top: r.top, bottom: r.bottom }; }, sel);
  await phone.keyboard.press('Escape');
  await phone.keyboard.press('Escape');      // 说话栏开着时浮条会先寄存，收起来再看
  await wait(300);
  await phone.evaluate(() => window.__hkRecentChange?.show({ ui: { kind: 'page', page: 'desk' }, text: '虹夏改了台面' }));
  await wait(300);
  const chipLib = await box('.sp-recent-change');
  if (!chipLib) fails.push('手机曲库模式：浮条没出来（夹具问题）');
  if (overlapY(chipLib, await box('.sp-vinyl-pod'))) fails.push('手机曲库模式：「去看看」浮条压在播放条上');
  await phone.evaluate(() => document.querySelector('.spm-to-clean')?.click());
  await wait(900);
  await phone.evaluate(() => window.__hkRecentChange?.show({ ui: { kind: 'page', page: 'desk' }, text: '虹夏改了台面' }));
  await wait(300);
  const pod = await box('.sp-vinyl-pod');
  const chipClean = await box('.sp-recent-change');
  if (!chipClean) fails.push('手机清爽模式：浮条没出来（夹具问题）');
  if (overlapY(chipClean, pod)) fails.push('手机清爽模式：「去看看」浮条压在唱机舱上');
  await phone.evaluate(() => document.querySelector('.sp-recent-x')?.click());
  await phone.evaluate(() => document.querySelector('[aria-label="打开对话"]')?.click());
  await wait(500);
  if (overlapY(await box('.sp-omni-bar'), pod)) fails.push('手机清爽模式：说话栏压在唱机舱上');
  // 手机上打开「接下来」：右栏浮起来，不能盖住暂停、下一首（U39）——清爽模式的唱机、曲库模式的播放条
  await phone.keyboard.press('Escape');
  await wait(300);
  const playCovered = (where) => phone.evaluate((w) => {
    // 右栏得真的打开、整屏宽（一条线宽的右栏当然盖不住东西）
    const side = document.querySelector('.spm-root > .spm-right');
    const sw = side?.getClientRects().length ? side.getBoundingClientRect().width : 0;
    if (sw < innerWidth * 0.8) return `side-${Math.round(sw)}px`;
    const scope = document.querySelector(w);
    const btn = [...(scope?.querySelectorAll('button') || [])].find((b) => /^(播放|暂停)$/.test(b.getAttribute('aria-label') || '') && b.getClientRects().length);
    if (!btn) return 'no-button';
    const r = btn.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return hit?.closest('.spm-right') ? 'covered' : 'ok';
  }, where);
  await phone.evaluate(() => [...document.querySelectorAll('button')].find((b) => b.textContent.trim() === '播放列表' && b.getClientRects().length)?.click());
  await wait(600);
  const cleanPlay = await playCovered('.sp-vinyl-pod');
  if (cleanPlay !== 'ok') fails.push(`手机清爽模式打开「播放列表」：唱机的播放键 ${cleanPlay}`);
  await phone.evaluate(() => document.querySelector('.spm-right button[aria-label="收起"], .spm-right button[aria-label="关闭"]')?.click());
  await phone.evaluate(() => [...document.querySelectorAll('.sp-vinyl-pod button')].find((b) => b.textContent.trim() === '曲库')?.click());
  await wait(800);
  await phone.evaluate(() => [...document.querySelectorAll('.sp-vinyl-pod button')].find((b) => /^播放列表/.test(b.getAttribute('aria-label') || ''))?.click());
  await wait(600);
  const libPlay = await playCovered('.sp-vinyl-pod');
  if (libPlay !== 'ok') fails.push(`手机曲库模式打开「接下来」：播放条的播放键 ${libPlay}`);
  await phone.close();

  // —— 640x844 窄屏听歌曲库：双行播放条上方呼出说话栏不重叠、不溢出 ——
  {
    const mid = await browser.newPage({ viewport: { width: 640, height: 844 }, reducedMotion: 'reduce' });
    await mid.addInitScript(() => { try { localStorage.setItem('hk.space.music.mode', 'library'); } catch { /* */ } });
    await boot(mid, '#/space/music');
    await wait(700);
    await mid.evaluate(() => {
      window.dispatchEvent(new CustomEvent('hakoniwa:chat-song', { detail: { target: { area: '音乐', title: '同听音乐 · 《宇宙逃避行（Extended Mix）》', context: '' } } }));
    });
    await wait(400);
    const midOmni = await inspectOmniBar(mid);
    if (!midOmni || midOmni.spmTop == null) fails.push(`窄屏 640x844 曲库说话栏或播放条缺失：${JSON.stringify(midOmni)}`);
    else {
      if (midOmni.scrollWidth > midOmni.clientWidth) fails.push(`窄屏 640x844 曲库说话栏横向溢出：${JSON.stringify(midOmni)}`);
      if (midOmni.overflowingButtons.length) fails.push(`窄屏 640x844 曲库说话栏按钮出胶囊：${JSON.stringify(midOmni)}`);
      if (midOmni.bottom > midOmni.spmTop - 6) fails.push(`窄屏 640x844 曲库说话栏遮挡或紧贴播放条（bar.bottom=${midOmni.bottom} > spm.top-6=${midOmni.spmTop - 6}）`);
    }
    await mid.close();
  }

  // —— 桌面 1280x800：听歌与台面呼出说话栏（含长话题签），零横向溢出、按钮全收在胶囊内、输入框宽够用 ——
  {
    const desk1280 = await browser.newPage({ viewport: { width: 1280, height: 800 }, reducedMotion: 'reduce' });
    await desk1280.addInitScript(() => { try { localStorage.setItem('hk.space.music.mode', 'clean'); } catch { /* */ } });
    await boot(desk1280, '#/space/music');
    await wait(700);
    await desk1280.evaluate(() => document.querySelector('.sp-topbar [aria-label="打开对话"]')?.click());
    await wait(400);
    const cleanDefault = await inspectOmniBar(desk1280);
    if (!cleanDefault) fails.push('桌面 1280x800 听歌清爽页呼出说话栏失败');
    else {
      if (cleanDefault.scrollWidth > cleanDefault.clientWidth) fails.push(`桌面 1280x800 听歌默认说话栏横向溢出：${JSON.stringify(cleanDefault)}`);
      if (cleanDefault.overflowingButtons.length) fails.push(`桌面 1280x800 听歌默认说话栏按钮出胶囊：${JSON.stringify(cleanDefault)}`);
      if (cleanDefault.inputW < 120) fails.push(`桌面 1280x800 听歌默认说话栏输入框过窄：${cleanDefault.inputW}px`);
    }
    await desk1280.evaluate(() => {
      window.dispatchEvent(new CustomEvent('hakoniwa:chat-song', {
        detail: { target: { area: '音乐', title: '同听音乐 · 《宇宙逃避行（剧场版特别加长交响重制版）》', context: '' } },
      }));
    });
    await wait(400);
    const cleanLong = await inspectOmniBar(desk1280);
    if (!cleanLong) fails.push('桌面 1280x800 听歌带长话题签说话栏缺失');
    else {
      if (cleanLong.scrollWidth > cleanLong.clientWidth) fails.push(`桌面 1280x800 听歌长话题签说话栏横向溢出：${JSON.stringify(cleanLong)}`);
      if (cleanLong.overflowingButtons.length) fails.push(`桌面 1280x800 听歌长话题签说话栏按钮出胶囊：${JSON.stringify(cleanLong)}`);
      if (cleanLong.inputW < 120) fails.push(`桌面 1280x800 听歌长话题签说话栏输入框过窄：${cleanLong.inputW}px`);
    }
    await desk1280.keyboard.press('Escape');
    await wait(200);
    await boot(desk1280, '#/space/desk');
    await wait(500);
    await desk1280.evaluate(() => document.querySelector('.sp-topbar [aria-label="打开对话"]')?.click());
    await wait(400);
    const deskBar = await inspectOmniBar(desk1280);
    if (!deskBar) fails.push('桌面 1280x800 台面呼出说话栏失败');
    else {
      if (deskBar.scrollWidth > deskBar.clientWidth) fails.push(`桌面 1280x800 台面说话栏横向溢出：${JSON.stringify(deskBar)}`);
      if (deskBar.overflowingButtons.length) fails.push(`桌面 1280x800 台面说话栏按钮出胶囊：${JSON.stringify(deskBar)}`);
      if (deskBar.inputW < 120) fails.push(`桌面 1280x800 台面说话栏输入框过窄：${deskBar.inputW}px`);
    }
    await desk1280.close();
  }

  // —— 桌面：看图的显示选项按 Esc ——
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  // 和真人一样从台面点进看图：退栈里有上一页，Esc 才有地方可退（只开 #/space/gallery 测不出来）
  await boot(page, '#/space');
  await wait(400);
  await page.evaluate(() => [...document.querySelectorAll('[role="tab"]')].find((t) => t.textContent.trim().startsWith('看图'))?.click());
  await wait(800);
  if (await posture(page) !== 'gallery') fails.push('没能从台面点进看图（夹具问题）');
  await page.evaluate(() => document.querySelector('button[aria-label="显示选项"]')?.click());
  await wait(200);
  const opened = await page.evaluate(() => Boolean(document.querySelector('.sp-gal-sheet:not(.sp-gal-filter)') && !document.querySelector('.sp-gal-sheet:not(.sp-gal-filter)').hidden));
  if (!opened) fails.push('看图「显示选项」没打开（夹具问题）');
  await page.keyboard.press('Escape');
  await wait(300);
  const afterEsc = await page.evaluate(() => ({
    posture: document.querySelector('.hk-space-root')?.dataset.posture || '',
    sheet: !document.querySelector('.sp-gal-sheet:not(.sp-gal-filter)')?.hidden,
  }));
  if (afterEsc.sheet) fails.push('看图「显示选项」按 Esc 没关');
  if (afterEsc.posture !== 'gallery') fails.push(`看图「显示选项」按 Esc 连看图一起退了（现在 ${afterEsc.posture}）`);

  // —— 桌面：看图页按顶栏「说话」，说话栏要出来（U48）——
  await page.evaluate(() => document.querySelector('.sp-topbar [aria-label="打开对话"]')?.click());
  await wait(500);
  const galTalk = await page.evaluate(() => ({ posture: document.querySelector('.hk-space-root')?.dataset.posture, bar: Boolean(document.querySelector('.sp-omni-bar')?.getClientRects().length) }));
  if (galTalk.posture === 'gallery' && !galTalk.bar) fails.push('看图页按「说话」，说话栏没出来');
  await page.keyboard.press('Escape');
  await wait(300);
  for (const [id, name] of [['cinema', '放映厅'], ['atelier', '画桌']]) {
    await page.evaluate((x) => { location.hash = `#/space/${x}`; }, id);
    await wait(900);
    await page.evaluate(() => document.querySelector('.sp-topbar [aria-label="打开对话"]')?.click());
    await wait(500);
    const t = await page.evaluate(() => ({ posture: document.querySelector('.hk-space-root')?.dataset.posture, bar: Boolean(document.querySelector('.sp-omni-bar')?.getClientRects().length) }));
    if (t.posture !== id) fails.push(`没能切到${name}（夹具问题）：${JSON.stringify(t)}`);
    else if (!t.bar) fails.push(`${name}页按「说话」，说话栏没出来`);
    await page.keyboard.press('Escape');
    await wait(300);
  }

  // —— 桌面：放映厅按 / ——
  await boot(page, '#/space/cinema');
  await page.waitForSelector('.sp-cin-search', { timeout: 8000 }).catch(() => null);
  // 点页签那一排中间的空处，让焦点落在页面上（首页现在整面是剧照墙，点在墙上会直接开播）
  await page.mouse.click(700, 124);
  await page.keyboard.press('/');
  await wait(400);
  const cin = await page.evaluate(() => ({
    posture: document.querySelector('.hk-space-root')?.dataset.posture || '',
    focus: document.activeElement?.classList?.contains('sp-cin-search') || false,
    cellar: [...document.querySelectorAll('dialog[open]')].some((d) => /搜索|底册/.test(d.querySelector('.sp-dialog-titles')?.textContent || '')),
  }));
  if (!cin.focus) fails.push(`放映厅按 / 没落到搜片名的框：${JSON.stringify(cin)}`);
  if (cin.cellar) fails.push('放映厅按 / 打开了全局搜索');
  // 搜一部库里没有的片：「库里没有」和「去下载」占满一行，不被挤成一张海报宽（U35）
  await page.keyboard.type('库里没有的片');
  await page.keyboard.press('Enter');
  await page.waitForSelector('.sp-cin-empty', { timeout: 5000 }).catch(() => null);
  const empty = await page.evaluate(() => {
    const e = document.querySelector('.sp-cin-empty');
    const b = e?.querySelector('.sp-cin-play');
    return e ? { w: Math.round(e.getBoundingClientRect().width), btnH: Math.round(b?.getBoundingClientRect().height || 0) } : null;
  });
  if (!empty) fails.push('放映厅搜不到时没出「库里没有」（夹具问题）');
  else if (empty.w < 300 || empty.btnH > 56) fails.push(`放映厅「库里没有」被挤窄了：${JSON.stringify(empty)}`);
  await page.keyboard.press('Escape');

  // —— 半屏宽（944）和稍宽（1100、1250）：右上那几颗、左上歌词都不能盖住入口那排（U36）——
  for (const width of [944, 1100, 1250]) {
    const half = await browser.newPage({ viewport: { width, height: 741 }, reducedMotion: 'reduce' });
    await boot(half, '#/space/review');
    await wait(600);
    // 有歌在放：顶栏右上多出播放、下一首两颗，左上出歌词，这时最挤
    await half.evaluate(async () => {
      const mod = await import('/static/views/os-music.js');
      await mod.musicPlayer.play([{ id: 's1', title: '青春コンプレックス（とても長い曲名のテスト用バージョン）', artist: '結束バンド', album: '青春コンプレックス', duration: 3 }], 0);
      for (let i = 0; i < 40 && !mod.musicPlayer.snapshot().song; i += 1) await new Promise((r) => setTimeout(r, 50));
      mod.musicPlayer.pause?.();
    });
    await wait(400);
    const topLay = await half.evaluate(() => {
      const vis = (n) => n.getClientRects().length && getComputedStyle(n).visibility !== 'hidden' && getComputedStyle(n).display !== 'none';
      const box = (n) => { const r = n.getBoundingClientRect(); return { n: n.getAttribute('aria-label') || n.title || n.className, l: r.left, r: r.right }; };
      const tabs = [...document.querySelectorAll('.sp-topbar .sp-posture-tab')].filter(vis).map(box);
      const right = [...document.querySelectorAll('.sp-topbar .sp-top-right button, .sp-topbar .sp-top-right a')].filter(vis).map(box);
      const lyric = [...document.querySelectorAll('.sp-topbar .spm-topline')].filter(vis).map((n) => ({ ...box(n), n: '左上歌词' }));
      const hits = [];
      for (const t of tabs) for (const b of [...right, ...lyric]) if (Math.min(t.r, b.r) - Math.max(t.l, b.l) > 1) hits.push(`${t.n}×${b.n}`);
      return { hits, right: right.map((b) => b.n), lyric: lyric.length, lastTabR: Math.round(tabs.at(-1)?.r || 0), vw: innerWidth };
    });
    // 2026-11-22：1081 以上播放、下一首并到左上角歌名后面，右上少两颗
    if (topLay.right.length < (width > 1080 ? 4 : 6)) fails.push(`${width} 宽右上按钮不够多，测不出挤（夹具问题）：${JSON.stringify(topLay.right)}`);
    if (topLay.hits.length) fails.push(`${width} 宽顶栏有东西盖住了入口：${topLay.hits.join('、')}`);
    if (topLay.lastTabR > topLay.vw) fails.push(`${width} 宽顶栏最后一个入口出了屏幕：${JSON.stringify(topLay)}`);
    await half.close();
  }

  // —— 半屏宽听歌：右栏（接下来）浮在内容上面时要有自己的底（U38）——
  {
    const mp = await browser.newPage({ viewport: { width: 944, height: 741 }, reducedMotion: 'reduce' });
    await mp.addInitScript(() => { try { localStorage.setItem('hk.space.music.mode', 'library'); } catch { /* */ } });
    await boot(mp, '#/space/music');
    await wait(800);
    await mp.evaluate(() => [...document.querySelectorAll('.sp-vinyl-pod button')].find((b) => /^播放列表/.test(b.getAttribute('aria-label') || ''))?.click());
    await wait(600);
    const side = await mp.evaluate(() => {
      const s = document.querySelector('.spm-root > .spm-right');
      if (!s || !s.getClientRects().length) return { dbg: { found: !!s, open: document.querySelector('.spm-root')?.hasAttribute('data-right-open'), btns: [...document.querySelectorAll('.sp-vinyl-pod button')].map((b) => b.getAttribute('aria-label')).slice(0, 20), mode: document.querySelector('.spm-root')?.dataset.mode } };
      const cs = getComputedStyle(s);
      return { pos: cs.position, bgImg: cs.backgroundImage, bg: cs.backgroundColor };
    });
    if (!side || side.dbg) fails.push(`半屏宽听歌点「播放列表」右栏没出来（夹具问题）：${JSON.stringify(side?.dbg)}`);
    else if (side.pos === 'absolute' && side.bgImg === 'none' && /rgba\(0, 0, 0, 0\)|transparent/.test(side.bg)) fails.push(`半屏宽听歌右栏浮在内容上却是透明的：${JSON.stringify(side)}`);
    // 清爽模式：右栏浮起来时不盖唱机上的按钮（U43）
    await mp.evaluate(() => document.querySelector('.spm-right button[aria-label="收起"], .spm-right button[aria-label="关闭"]')?.click());
    await mp.evaluate(() => document.querySelector('.spm-to-clean')?.click());
    await wait(800);
    await mp.evaluate(() => [...document.querySelectorAll('.sp-vinyl-pod button')].find((b) => b.textContent.trim() === '播放列表')?.click());
    await wait(600);
    const podHidden = await mp.evaluate(() => {
      const side = document.querySelector('.spm-root > .spm-right');
      if (!side?.getClientRects().length) return 'no-side';
      return [...document.querySelectorAll('.sp-vinyl-pod button')].filter((b) => b.getClientRects().length).filter((b) => {
        const r = b.getBoundingClientRect();
        return document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)?.closest('.spm-right');
      }).map((b) => b.textContent.trim() || b.getAttribute('aria-label'));
    });
    if (podHidden === 'no-side') fails.push('半屏宽清爽模式点「接下来」右栏没出来（夹具问题）');
    else if (podHidden.length) fails.push(`半屏宽清爽模式右栏盖住了唱机上的：${podHidden.join('、')}`);
    await mp.close();
  }

  // —— 桌面：顶栏右上图标停上去出名字 ——
  for (const label of ['搜索', '设置', '打开对话']) {
    const btn = page.locator(`.sp-topbar .sp-top-right [aria-label="${label}"]`).first();
    if (!(await btn.count())) { fails.push(`顶栏右上找不到「${label}」（夹具问题）`); continue; }
    await btn.hover();
    let tip;
    try {
      const result = await page.waitForFunction((name) => {
        const tooltip = document.querySelector('.sp-top-tip[role="tooltip"][aria-hidden="false"]');
        if (!tooltip?.textContent.includes(name)) return false;
        const style = getComputedStyle(tooltip);
        const rect = tooltip.getBoundingClientRect();
        if (style.visibility !== 'visible' || Number(style.opacity) < 0.9 || !rect.width || !rect.height) return false;
        return { right: rect.right, viewportRight: document.documentElement.clientWidth };
      }, label, { timeout: 350 });
      tip = await result.jsonValue();
      await result.dispose();
    } catch (error) {
      if (error.name !== 'TimeoutError') throw error;
      fails.push(`顶栏右上「${label}」悬停后 350ms 内没有显示含按钮名字的提示`);
      continue;
    }
    if (tip.right > tip.viewportRight) fails.push(`顶栏右上「${label}」的提示超出视口右缘：${JSON.stringify(tip)}`);
  }

  // —— 桌面：听歌搜完歌按两次 Esc 离开搜框，单键快捷键（Q 接下来）又能用（U46）——
  {
    const mp = await browser.newPage({ viewport: { width: 1280, height: 860 }, reducedMotion: 'reduce' });
    await mp.addInitScript(() => { try { localStorage.setItem('hk.space.music.mode', 'library'); } catch { /* */ } });
    await boot(mp, '#/space/music');
    await wait(800);
    const box = mp.locator('.spm-search input');
    await box.click();
    await mp.keyboard.type('abc');
    await mp.keyboard.press('Enter');
    await wait(700);
    await mp.keyboard.press('Escape');
    await wait(200);
    await mp.keyboard.press('Escape');
    await wait(200);
    const st = await mp.evaluate(() => ({ inBox: document.activeElement === document.querySelector('.spm-search input'), val: document.querySelector('.spm-search input')?.value }));
    if (st.inBox) fails.push(`听歌搜框按两次 Esc 光标还在框里：${JSON.stringify(st)}`);
    await mp.keyboard.press('q');
    await wait(500);
    const q = await mp.evaluate(() => ({ open: document.querySelector('.spm-root')?.hasAttribute('data-right-open'), val: document.querySelector('.spm-search input')?.value }));
    if (!q.open || q.val) fails.push(`离开搜框后按 Q 没打开「接下来」（或打进了搜框）：${JSON.stringify(q)}`);
    await mp.close();
  }

  // —— 桌面：整页对话的输入框按 Esc 离开，切页单键（默认 1 回台面）能用（U47）——
  {
    const tp = await browser.newPage({ viewport: { width: 1280, height: 860 }, reducedMotion: 'reduce' });
    await boot(tp, '#/space/talk');
    await wait(900);
    await tp.locator('.ask-input').first().click();
    await tp.keyboard.press('Escape');
    await wait(200);
    const st = await tp.evaluate(() => ({ inBox: document.activeElement?.classList?.contains('ask-input'), val: document.querySelector('.ask-input')?.value }));
    if (st.inBox) fails.push(`整页对话输入框按 Esc 光标还在框里：${JSON.stringify(st)}`);
    await tp.keyboard.press('1');
    await wait(600);
    const after = await tp.evaluate(() => ({ posture: document.querySelector('.hk-space-root')?.dataset.posture, val: document.querySelector('.ask-input')?.value || '' }));
    if (after.posture !== 'desk' || after.val) fails.push(`对话页按 Esc 再按 1 没回台面（或打进了输入框）：${JSON.stringify(after)}`);
    await tp.close();
  }

  // —— 桌面：对话页每段对话各留一份没发出去的字：换到别的对话、切到日历、刷新再回来都还在；删空就不留（F14）——
  {
    const tp = await browser.newPage({ viewport: { width: 1280, height: 860 }, reducedMotion: 'reduce' });
    await boot(tp, '#/space/talk');
    await wait(900);
    const inputVal = () => tp.evaluate(() => document.querySelector('.ask-input')?.value ?? null);
    const openRow = async (title) => { await tp.locator('.ask-row-main', { hasText: title }).first().click(); await wait(700); };
    if (!(await tp.locator('.ask-row-main', { hasText: '甲对话' }).count())) fails.push('对话页左栏没有夹具里的两段对话（夹具问题）');
    else {
      await openRow('甲对话');
      await tp.locator('.ask-input').first().click();
      await tp.keyboard.type('草稿还没发');
      await wait(300);
      if (await inputVal() !== '草稿还没发') fails.push(`对话输入框打不进字：${JSON.stringify(await inputVal())}`);
      await openRow('乙对话');
      const other = await inputVal();
      if (other) fails.push(`换到另一段对话，输入框里带着上一段的字：${JSON.stringify(other)}`);
      await openRow('甲对话');
      if (await inputVal() !== '草稿还没发') fails.push(`换到另一段对话再回来，打了一半的字没了：${JSON.stringify(await inputVal())}`);
      if (await tp.locator('[data-posture-tab="calendar"]').first().isVisible()) await tp.locator('[data-posture-tab="calendar"]').first().click();
      else { await tp.locator('.sp-more-nav-btn').first().click(); await tp.locator('[data-launch="calendar"]').first().click(); }
      await wait(700);
      await tp.locator('[data-posture-tab="talk"]').first().click();
      await wait(900);
      if (await inputVal() !== '草稿还没发') fails.push(`切到日历再回来，打了一半的字没了：${JSON.stringify(await inputVal())}`);
      await tp.reload({ waitUntil: 'domcontentloaded' });
      await tp.waitForFunction(() => document.documentElement.dataset.spaceReady, null, { timeout: 25000 });
      await wait(1500);
      if (await inputVal() !== '草稿还没发') fails.push(`刷新以后打了一半的字没了：${JSON.stringify(await inputVal())}`);
      // 删空：不再留着，换走再回来是空的
      await tp.locator('.ask-input').first().click();
      await tp.keyboard.press(process.platform === 'darwin' ? 'Meta+A' : 'Control+A');
      await tp.keyboard.press('Backspace');
      await wait(300);
      await openRow('乙对话');
      await openRow('甲对话');
      const cleared = await inputVal();
      const stored = await tp.evaluate(() => localStorage.getItem('hk.ask.drafts'));
      if (cleared || stored) fails.push(`删空以后草稿还留着：${JSON.stringify({ cleared, stored })}`);
    }
    await tp.close();
  }

  // —— 桌面：放映厅「继续观看」能标看过、能拿掉（能撤销），详情页能标看过、能从头放（F08）——
  {
    const cp = await browser.newPage({ viewport: { width: 1280, height: 860 }, reducedMotion: 'reduce' });
    const sent = [];
    cp.on('request', (r) => { if (/\/api\/cinema\/(played|continue\/hide)$/.test(new URL(r.url()).pathname)) sent.push([new URL(r.url()).pathname, r.postDataJSON?.()]); });
    await boot(cp, '#/space/cinema');
    await wait(1200);
    const stills = () => cp.evaluate(() => [...document.querySelectorAll('.sp-cin-grid.is-stills .sp-cin-still-wrap')].map((w) => w.dataset.id));
    const before = await stills();
    if (before.length !== 6 || !(await cp.locator('.sp-cin-more-btn').count())) fails.push(`继续观看的卡上没有「⋯」（夹具 6 张）：${JSON.stringify(before)}`);
    else {
      const menuItems = () => cp.evaluate(() => [...document.querySelectorAll('.sp-cin-menu.is-pop [role="menuitem"]')].map((b) => b.textContent.trim()));
      await cp.locator('.sp-cin-still-wrap').first().hover();
      await cp.locator('.sp-cin-more-btn').first().click();
      await wait(250);
      const items = await menuItems();
      if (!items.includes('标成看过') || !items.includes('从继续观看拿掉')) fails.push(`「⋯」菜单里没有标看过 / 拿掉：${JSON.stringify(items)}`);
      await cp.keyboard.press('Escape');
      await wait(250);
      const afterEsc = await cp.evaluate(() => ({ menu: Boolean(document.querySelector('.sp-cin-menu.is-pop')), mode: document.querySelector('.sp-cin-posture')?.dataset.mode,
        posture: document.querySelector('.hk-space-root')?.dataset.posture }));
      if (afterEsc.menu || afterEsc.posture !== 'cinema') fails.push(`放映厅卡片菜单按 Esc 没只收菜单：${JSON.stringify(afterEsc)}`);
      // 右键第一张 → 从继续观看拿掉：这一张马上不见，提示条能撤销
      await cp.locator('.sp-cin-still').first().click({ button: 'right' });
      await wait(250);
      await cp.locator('.sp-cin-menu.is-pop [role="menuitem"]', { hasText: '从继续观看拿掉' }).click();
      await wait(500);
      const gone = await stills();
      const undo = await cp.evaluate(() => [...document.querySelectorAll('.toast-act')].map((b) => b.textContent.trim()));
      if (gone.includes(before[0]) || gone.length !== 5) fails.push(`拿掉以后那一张还在：${JSON.stringify(gone)}`);
      if (!sent.some(([p, b]) => p === '/api/cinema/continue/hide' && b?.id === before[0] && b?.hide === true)) fails.push(`拿掉没发给服务端：${JSON.stringify(sent)}`);
      if (!undo.includes('撤销')) fails.push(`拿掉以后提示条上没有「撤销」：${JSON.stringify(undo)}`);
      else {
        await cp.locator('.toast-act', { hasText: '撤销' }).first().click();
        await wait(800);
        if (!sent.some(([p, b]) => p === '/api/cinema/continue/hide' && b?.hide === false)) fails.push('点撤销没把它放回来');
        if ((await stills()).length !== 6) fails.push(`撤销以后继续观看没回到 6 张：${JSON.stringify(await stills())}`);
      }
      // 标成看过
      await cp.locator('.sp-cin-still-wrap').nth(1).hover();
      await cp.locator('.sp-cin-more-btn').nth(1).click();
      await wait(250);
      await cp.locator('.sp-cin-menu.is-pop [role="menuitem"]', { hasText: '标成看过' }).click();
      await wait(500);
      if (!sent.some(([p, b]) => p === '/api/cinema/played' && b?.played === true)) fails.push(`标成看过没发给服务端：${JSON.stringify(sent)}`);
      // 详情页：有「从头放」和「标成看过」。首页先停在「继续观看」那一栏，跳过「追番」切到第一个影视库才有海报
      await cp.locator('.sp-cin-cats.is-wallhead .sp-cin-cat').filter({ hasNotText: /^(继续观看|追番)$/ }).first().click();
      await wait(700);
      if (await cp.evaluate(() => Boolean(document.querySelector('.sp-cin-row')))) fails.push('放映厅首页还有横着滑的一排');
      await cp.locator('.sp-cin-wall .sp-cin-poster').first().click();
      await wait(900);
      const acts = await cp.evaluate(() => [...document.querySelectorAll('.sp-cin-hero.is-detail .sp-cin-acts button')].map((b) => b.textContent.trim()));
      if (!acts.some((t) => /从头放/.test(t)) || !acts.includes('标成看过')) fails.push(`电影详情页没有「从头放」「标成看过」：${JSON.stringify(acts)}`);
    }
    await cp.close();
  }

  // —— 桌面：她答话里点到的地方带「去看看」（F17）：台面说话气泡、整页对话都有，点了才去 ——
  {
    const gp = await browser.newPage({ viewport: { width: 1280, height: 860 }, reducedMotion: 'reduce' });
    await boot(gp, '#/space/desk');
    await wait(900);
    await gp.evaluate(() => document.querySelector('.sp-topbar [aria-label="打开对话"]')?.click());
    await wait(500);
    await gp.keyboard.type('【验收】明天要做什么');
    await gp.keyboard.press('Enter');
    await wait(900);
    const chips = await gp.evaluate(() => [...document.querySelectorAll('.sp-turn.is-nijika .sp-turn-place')].map((b) => b.textContent.trim()));
    if (!chips.includes('去「日历」看看 ›')) fails.push(`台面说话气泡里她的回答下面没有「去看看」：${JSON.stringify(chips)}`);
    else {
      if (await posture(gp) !== 'desk') fails.push('「去看看」还没点就自己跳走了');
      await gp.locator('.sp-turn-place', { hasText: '日历' }).first().click();
      await wait(800);
      if (await posture(gp) !== 'calendar') fails.push(`点气泡里的「去「日历」看看」没到日历：${await posture(gp)}`);
    }
    await boot(gp, '#/space/talk');
    await wait(900);
    await gp.locator('.ask-row-main', { hasText: '甲对话' }).first().click();
    await wait(900);
    const links = await gp.evaluate(() => [...document.querySelectorAll('.ask-answer .ask-op.is-links .ask-link')].map((b) => b.textContent.trim()));
    if (!links.includes('去「煤炉经营」看看 ›')) fails.push(`整页对话里她答话点到煤炉，下面没有「去看看」：${JSON.stringify(links)}`);
    else {
      await gp.locator('.ask-link', { hasText: '煤炉经营' }).first().click();
      await wait(900);
      const board = await gp.evaluate(() => document.querySelector('.hk-space-root')?.dataset.board || '');
      if (!['economy', 'mercari'].includes(board)) fails.push(`点整页对话里的「去「煤炉经营」看看」没到经济页：${await posture(gp)} / ${board}`);
    }
    await gp.close();
  }

  // —— 桌面：搜索点进一条原件，看完按 Esc / 核对完毕 回到同一页结果（U40）——
  await page.keyboard.press('Escape');
  await page.evaluate(() => document.querySelector('.sp-topbar .sp-top-right [aria-label="搜索"]')?.click());
  await page.waitForSelector('dialog[open] .sp-search-input', { timeout: 5000 }).catch(() => null);
  await page.locator('dialog[open] .sp-search-input').fill('黑胶');
  await wait(500);
  const searchState = () => page.evaluate(() => {
    const d = [...document.querySelectorAll('dialog[open]')].find((x) => x.querySelector('.sp-search-input'));
    return d ? { q: d.querySelector('.sp-search-input').value, hits: d.querySelectorAll('.sp-search-hit').length } : null;
  });
  for (const how of ['Escape', '核对完毕']) {
    const before = await searchState();
    if (!before?.hits) { fails.push(`搜索「黑胶」没出结果（夹具问题）：${JSON.stringify(before)}`); break; }
    await page.locator('dialog[open] .sp-search-hit').first().click();
    await page.waitForFunction(() => [...document.querySelectorAll('dialog[open]')].some((d) => /底册原件核对/.test(d.textContent)), null, { timeout: 5000 }).catch(() => null);
    if (how === 'Escape') await page.keyboard.press('Escape');
    else await page.locator('dialog[open] button', { hasText: '核对完毕' }).click();
    await wait(500);
    const after = await searchState();
    if (!after || after.q !== '黑胶' || !after.hits) fails.push(`搜索点进原件后按「${how}」没回到刚才的结果：${JSON.stringify(after)}`);
  }

  // —— 桌面：右上搜索也搜对话、日程（F15）：先要真的搜出来，再点进去落到对的地方 ——
  {
    const sp = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
    await boot(sp, '#/space');
    await wait(500);
    const searchFor = async (q) => {
      await sp.evaluate(() => document.querySelector('.sp-topbar .sp-top-right [aria-label="搜索"]')?.click());
      await sp.waitForSelector('dialog[open] .sp-search-input', { timeout: 5000 });
      await sp.locator('dialog[open] .sp-search-input').fill(q);
      await wait(500);
      return sp.evaluate(() => {
        const d = [...document.querySelectorAll('dialog[open]')].find((x) => x.querySelector('.sp-search-input'));
        return {
          pills: [...d.querySelectorAll('.sp-filter-pills button')].map((b) => b.textContent.trim()),
          kinds: [...d.querySelectorAll('.sp-search-hit .sp-hit-kind')].map((k) => k.textContent.trim()),
        };
      });
    };
    const first = await searchFor('组会');
    for (const p of ['对话', '日程', '日记与经历', '项目与决定']) if (!first.pills.includes(p)) fails.push(`搜索没有「${p}」这一类：${JSON.stringify(first.pills)}`);
    for (const k of ['对话', '日程', '经历']) if (!first.kinds.includes(k)) fails.push(`搜「组会」没搜出${k}：${JSON.stringify(first.kinds)}`);
    await sp.locator('dialog[open] .sp-search-hit', { hasText: '研究室组会' }).first().click();
    await wait(1200);
    const cal = await sp.evaluate(() => ({ posture: document.querySelector('.hk-space-root')?.dataset.posture, sel: document.querySelector('.sp-cal-cell.is-selected')?.dataset.calDate, dialogs: document.querySelectorAll('dialog[open]').length }));
    if (cal.posture !== 'calendar' || cal.sel !== '2026-11-19' || cal.dialogs) fails.push(`点日程结果没翻到日历那一天：${JSON.stringify(cal)}`);
    await searchFor('组会');
    // 夹具里没有第 41 段对话，看不到它的内容；看对话页有没有去要第 41 段
    const asked = [];
    sp.on('request', (req) => { if (/\/api\/chat\/threads\/41(\b|\/|\?|$)/.test(req.url())) asked.push(req.url()); });
    await sp.locator('dialog[open] .sp-search-hit', { hasText: '组会发表的准备' }).first().click();
    await wait(1500);
    const talk = await sp.evaluate(() => ({ hash: location.hash, posture: document.querySelector('.hk-space-root')?.dataset.posture }));
    if (!asked.length || talk.posture !== 'talk') fails.push(`点对话结果没打开那段对话：${JSON.stringify({ ...talk, asked })}`);
    await sp.close();
  }

  // —— 手机：搜索的九个分类排一行横滑，不折成好几行把结果挤下去（F15 续）——
  {
    const pp = await browser.newPage({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce' });
    await boot(pp, '#/space');
    await wait(400);
    await pp.evaluate(() => document.querySelector('.sp-topbar .sp-top-right [aria-label="搜索"]')?.click());
    await pp.waitForSelector('dialog[open] .sp-filter-pills button', { timeout: 5000 }).catch(() => null);
    const rows = await pp.evaluate(() => new Set([...document.querySelectorAll('dialog[open] .sp-filter-pills button')].map((b) => Math.round(b.getBoundingClientRect().top))).size);
    if (rows !== 1) fails.push(`手机上搜索的分类折成了 ${rows} 行`);
    await pp.close();
  }

  // —— 桌面：画桌删作品（F16）：点「删掉」先问，删了列表里没了、提示条能撤销；「已删除」里能恢复 ——
  {
    const ap = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
    await boot(ap, '#/space/atelier?work=5&v=9');
    await ap.waitForSelector('.atl-work-title');
    assert.equal(new URL(ap.url()).hash, '#/space/atelier?work=5&v=9');
    assert.equal(await ap.locator('[data-posture-tab="gallery"]').getAttribute('aria-selected'), 'true');
    await boot(ap, '#/space/atelier');
    await ap.waitForSelector('.atl-tile', { timeout: 8000 }).catch(() => null);
    const tilesBefore = await ap.locator('.atl-tile').count();
    if (tilesBefore !== 1) fails.push(`画桌夹具没出那件空作品（夹具问题）：${tilesBefore}`);
    await ap.locator('.atl-tile').first().click();
    await wait(800);
    const trash = ap.locator('.atl-trash-btn');
    if (!(await trash.count()) || !(await trash.isVisible()) || (await trash.textContent()).trim() !== '删掉') fails.push('作品页没有「删掉」按钮');
    else {
      // 软删除有即时撤销提示条与「已删除」回收站，点「删掉」直接归档，不再弹冗余二次确认窗
      await trash.click();
      await wait(900);
      const after = await ap.evaluate(() => ({ home: !document.querySelector('.atl-home')?.hidden, tiles: document.querySelectorAll('.atl-tile').length,
        undo: [...document.querySelectorAll('.toast-act')].map((b) => b.textContent.trim()) }));
      if (!after.home || after.tiles !== 0) fails.push(`删掉以后列表里还有这件：${JSON.stringify(after)}`);
      if (!after.undo.includes('撤销')) fails.push(`删掉以后提示条上没有「撤销」：${JSON.stringify(after)}`);
      await ap.locator('.atl-filter', { hasText: '已删除' }).click();
      await wait(700);
      if ((await ap.locator('.atl-tile').count()) !== 1) fails.push('「已删除」里看不到刚删的作品');
      else {
        await ap.locator('.atl-tile').first().click();
        await wait(800);
        if ((await ap.locator('.atl-trash-btn').textContent()).trim() !== '恢复') fails.push('已删除的作品里按钮不是「恢复」');
        await ap.locator('.atl-trash-btn').click();
        await wait(800);
        await ap.locator('.atl-back').click();
        await ap.locator('.atl-filter', { hasText: '全部' }).click();
        await wait(700);
        if ((await ap.locator('.atl-tile').count()) !== 1) fails.push('恢复以后「全部」里没回来');
      }
    }
    await ap.close();
  }
} finally {
  await browser.close();
  server.close();
}

if (fails.length) {
  console.error('FAIL\n' + fails.map((f) => ' - ' + f).join('\n'));
  process.exit(1);
}
console.log('OK space_round2_checks: 手机播放条、手机说话栏、看图 Esc、放映厅 /、顶栏右上悬停名字、半屏顶栏不叠、半屏听歌右栏有底、手机接下来不挡播放、搜索看完原件回到结果、搜歌后 Esc 离开搜框、对话框 Esc 离开、看图能叫出说话栏、搜索搜到对话和日程、画桌删作品能恢复、对话草稿换对话和刷新都在、放映厅能标看过和拿掉、她答话点到的地方能去看看');
