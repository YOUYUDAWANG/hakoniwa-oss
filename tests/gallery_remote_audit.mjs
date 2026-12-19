// 看图远程源夹具：双击收藏、相似作品、动图就地播（不依赖真账号 / 通行密钥）。
// 用法：node tests/gallery_remote_audit.mjs [截图目录]
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOTS = process.argv[2];

// 64×64 PNG（红 / 蓝）：动图两帧；太小会让真人鼠标双击点不中图面（1×1 曾假失败）
const PNG_RED = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAIAAAAlC+aJAAAAT0lEQVR42u3PQQkAAAgEsItz/fMYxgi+hcEKLNO+FgEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQGBywLzk8EPlvGqjQAAAABJRU5ErkJggg==', 'base64');
const PNG_BLUE = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAIAAAAlC+aJAAAAT0lEQVR42u3PQQkAAAgEsItjHPtjGCP4FgYrsFTPaxEQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQuCz7JkE8tKGrEgAAAABJRU5ErkJggg==', 'base64');

function crc32(buf) {
  let c = ~0;
  for (let i = 0; i < buf.length; i++) {
    c ^= buf[i];
    for (let k = 0; k < 8; k++) c = (c >>> 1) ^ (0xedb88320 & -(c & 1));
  }
  return ~c >>> 0;
}

function zipStore(entries) {
  const locals = [];
  const centrals = [];
  let offset = 0;
  for (const { name, data } of entries) {
    const nameBuf = Buffer.from(name, 'utf8');
    const local = Buffer.alloc(30 + nameBuf.length + data.length);
    local.writeUInt32LE(0x04034b50, 0);
    local.writeUInt16LE(20, 4);
    local.writeUInt16LE(0, 6);
    local.writeUInt16LE(0, 8); // store
    local.writeUInt16LE(0, 10);
    local.writeUInt16LE(0, 12);
    local.writeUInt32LE(crc32(data), 14);
    local.writeUInt32LE(data.length, 18);
    local.writeUInt32LE(data.length, 22);
    local.writeUInt16LE(nameBuf.length, 26);
    local.writeUInt16LE(0, 28);
    nameBuf.copy(local, 30);
    data.copy(local, 30 + nameBuf.length);
    const central = Buffer.alloc(46 + nameBuf.length);
    central.writeUInt32LE(0x02014b50, 0);
    central.writeUInt16LE(20, 4);
    central.writeUInt16LE(20, 6);
    central.writeUInt16LE(0, 8);
    central.writeUInt16LE(0, 10);
    central.writeUInt16LE(0, 12);
    central.writeUInt16LE(0, 14);
    central.writeUInt32LE(crc32(data), 16);
    central.writeUInt32LE(data.length, 20);
    central.writeUInt32LE(data.length, 24);
    central.writeUInt16LE(nameBuf.length, 28);
    central.writeUInt16LE(0, 30);
    central.writeUInt16LE(0, 32);
    central.writeUInt16LE(0, 34);
    central.writeUInt16LE(0, 36);
    central.writeUInt32LE(0, 38);
    central.writeUInt32LE(offset, 42);
    nameBuf.copy(central, 46);
    locals.push(local);
    centrals.push(central);
    offset += local.length;
  }
  const centralSize = centrals.reduce((n, b) => n + b.length, 0);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt16LE(0, 4);
  end.writeUInt16LE(0, 6);
  end.writeUInt16LE(entries.length, 8);
  end.writeUInt16LE(entries.length, 10);
  end.writeUInt32LE(centralSize, 12);
  end.writeUInt32LE(offset, 16);
  end.writeUInt16LE(0, 20);
  return Buffer.concat([...locals, ...centrals, end]);
}

const UGOIRA_ZIP = zipStore([
  { name: '000000.png', data: PNG_RED },
  { name: '000001.png', data: PNG_BLUE },
]);

const cover = 'data:image/png;base64,' + PNG_RED.toString('base64');
const items = [
  { id: '101', source: 'pixiv', type: 'illust', name: '静图 A', author: '夹具', author_id: '9',
    src: cover, full: '/fixture/img/unavailable', regular: '/fixture/img/preview', w: 800, h: 1200, pages: 1, faved: false, tags: ['a'], ugoira: '' },
  { id: '202', source: 'pixiv', type: 'ugoira', name: '动图 B', author: '夹具', author_id: '9',
    src: cover, full: cover, regular: cover, w: 600, h: 600, pages: 1, faved: false, tags: ['ugo'],
    ugoira: '/api/gallery/ugoira/202' },
];
const related = [
  { id: '303', source: 'pixiv', type: 'illust', name: '相似 C', author: '夹具', author_id: '9',
    src: cover, full: cover, regular: cover, w: 700, h: 900, pages: 1, faved: false, tags: ['rel'] },
];

const favPosts = [];
let failInitialFeed = true; // W01：在明确点击首屏重试前，重复进源或自动快重试都返回网关 502。
let initialFeedAttempts = 0;
let nextPageFails = true;
const recommendedCursors = [];
let boardRequests = 0;
let imagesRecovered = false;
const imageHits = [];
const recoveredItem = { ...items[0], id: '401', name: '翻页恢复图', full: '/fixture/img/recover-full', regular: '/fixture/img/recover-preview' };
const readerItem = { ...items[0], id: '501', name: '翻页续载多图', pages: 2,
  page_full: ['/fixture/img/unavailable', '/fixture/img/recover-reader-full'],
  page_reg: ['/fixture/img/preview', '/fixture/img/recover-reader-preview'], page_src: [cover, cover] };
const W01_SHOT = process.env.GALLERY_W01_SHOT || '';
const API = {
  '/api/auth/passkeys': { you: 'passkey:test', passkeys: [] },
  '/api/butler': { config: { enabled: false, ready: false }, prefs: {}, loop: false, runs: [], usage: null, chat_turns: [], chat_titles: [] },
  '/api/keys': { keys: [], audit: [] },
  '/api/mail': { accounts: [], configured: false },
  '/api/quotas/keys': { keys: [] },
  '/api/understanding': { identity: [], feedback: {} },
  '/api/butler/notes': { notes: [] },
  '/api/backfill': { sources: [] },
  '/api/events': { sources: [], items: [] },
  '/api/attention/rules': { rules: [] },
  '/api/subscriptions': [],
  '/api/music': { now: null, queue: [], recent: [], liked: [], albums: [], playlists: [], artists: [], brought: [], status: { ok: true } },
  '/api/music/autocontinue': { on: false },
  '/api/music/brought': { songs: [], items: [] },
  '/api/nijika/drawings': { items: [] },
  '/api/gallery/media': { items: [] },
  '/api/gallery/trash': { items: [] },
  '/api/gallery/sources': { pixiv: { connected: true }, pinterest: { connected: true } },
  '/api/gallery/prefs': { prefs: { columns: 4, dbl_fav: true, badge_saved: true, show_sensitive: true, hide_ai: false } },
  '/api/space/wallpaper': { url: '', revision: '' },
  '/api/connect/gphotos': { connected: false },
  '/api/cinema': { connected: false, detail: '夹具不测放映厅' },
};

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>看图远程夹具</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<style>html,body{margin:0;height:100%;background:#1c1916}</style>
<div id="toast-host" popover="manual"></div>
<div id="host" style="height:100%"></div>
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

function safeFile(root, rel) {
  const file = path.resolve(root, rel);
  if (file !== root && !file.startsWith(root + path.sep)) return null;
  return fs.existsSync(file) ? file : null;
}

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/hk-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (url.pathname === '/api/gallery/ugoira/202') {
    res.writeHead(200, { 'content-type': 'application/zip', 'cache-control': 'no-store' });
    res.end(UGOIRA_ZIP);
    return;
  }
  if (url.pathname === '/api/gallery/ugoira/202/meta') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({
      zip: '/api/gallery/ugoira/202',
      frames: [{ file: '000000.png', delay: 80 }, { file: '000001.png', delay: 80 }],
    }));
    return;
  }
  if (url.pathname === '/api/gallery/feed') {
    const feed = url.searchParams.get('feed');
    const cursor = url.searchParams.get('next');
    if (feed === 'boards') {
      if (++boardRequests === 1) {
        res.writeHead(500, { 'content-type': 'application/json' });
        return res.end(JSON.stringify({ error: 'fixture_board_error', detail: '画板暂时读不到' }));
      }
      if (boardRequests === 2) {
        res.writeHead(200, { 'content-type': 'application/json' });
        return res.end(JSON.stringify({}));
      }
      res.writeHead(200, { 'content-type': 'application/json' });
      return res.end(JSON.stringify({ boards: [{ id: 'sample', name: '合成画板' }] }));
    }
    if (url.searchParams.get('source') === 'pinterest') {
      res.writeHead(200, { 'content-type': 'application/json' });
      return res.end(JSON.stringify({ items: [{ ...items[0], source:'pinterest', name: '保留拼趣推荐图' }], next: '' }));
    }
    if (feed === 'recommended' && !cursor && failInitialFeed) {
      initialFeedAttempts += 1;
      res.writeHead(502, { 'content-type': 'text/html; charset=utf-8' });
      res.end('<html><body>502 Bad Gateway</body></html>');
      return;
    }
    if (feed === 'recommended' && cursor) recommendedCursors.push(cursor);
    if (cursor === 'second' && nextPageFails) {
      nextPageFails = false;
      res.writeHead(500, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ error: 'fixture_page_error', detail: '下一页暂时失败' }));
      return;
    }
    const body = feed === 'related'
      ? { items: related, next: '' }
      : cursor === 'second' ? { items: [recoveredItem], next: 'third' }
        : cursor === 'third' ? { items: [readerItem, readerItem], next: recommendedCursors.length <= 4 ? 'second' : '' }
          : feed === 'search' ? { items: [], next: '' } : { items, next: 'second' };
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(body));
    return;
  }
  if (url.pathname.startsWith('/fixture/img/')) {
    imageHits.push(url.pathname);
    const ok = url.pathname.endsWith('/preview') || (imagesRecovered && url.pathname.includes('recover-'));
    res.writeHead(ok ? 200 : 503, { 'content-type': 'image/png', 'cache-control': 'no-store' });
    res.end(ok ? PNG_RED : undefined);
    return;
  }
  if (req.method === 'POST' && url.pathname === '/api/gallery/fav') {
    let raw = '';
    req.on('data', (c) => { raw += c; });
    req.on('end', () => {
      try { favPosts.push(JSON.parse(raw || '{}')); } catch { favPosts.push({ raw }); }
      res.writeHead(200, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ ok: true }));
    });
    return;
  }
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
  if (url.pathname.startsWith('/api/')) {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(API[url.pathname] ?? {}));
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

await new Promise((r) => server.listen(0, '127.0.0.1', r));
const port = server.address().port;
if (SHOTS) fs.mkdirSync(SHOTS, { recursive: true });
const browser = await launchChromium();

const rows = [];
const record = (row) => {
  rows.push(row);
  console.log(`${row.ok ? '✓' : '✗'} [${row.scene}] ${row.key}: 期望=${row.expect} | 实际=${row.actual}`);
};

try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
  page.on('pageerror', (e) => console.error('PAGE', e.message));
  await page.goto(`http://127.0.0.1:${port}/hk-harness.html#/space/desk`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 25000 });
  const bootErr = await page.evaluate(() => document.documentElement.dataset.spaceError || '');
  assert.equal(bootErr, '', bootErr);
  await page.evaluate(() => window.__hkSpaceShell.switchPosture('gallery', { wallpaperPicker: true }));
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'gallery', null, { timeout: 10000 });

  // 切到 pixiv：先触发 W01（上游 502 HTML），核实不死卡「正在载入…」、弹出错误文案与「重试」按钮、搜索栏仍在
  const openedAt = performance.now();
  await page.getByRole('button', { name: 'pixiv', exact: true }).click();
  const feedRetry = page.locator('.sp-wall-wrap > .sp-wall-empty:first-child.is-error').getByRole('button', { name: '重试', exact: true });
  const visibleRetries = page.locator('.sp-wall-retry:visible');
  await feedRetry.waitFor({ state: 'visible', timeout: 6000 });
  assert.equal(initialFeedAttempts, 2, '网关失败应只发一次原始请求和一次快速重试');
  console.log('initial gallery fallback: '+Math.round(performance.now()-openedAt)+' ms, '+initialFeedAttempts+' requests');
  const errState = await page.evaluate(() => ({
    msg: document.querySelector('.sp-wall-empty-msg')?.textContent?.trim() || '',
    busy: Boolean(document.querySelector('.sp-wall-foot.is-busy')),
    searchVisible: Boolean(document.querySelector('.gx-search') && getComputedStyle(document.querySelector('.gx-search')).display !== 'none'),
  }));
  record({
    scene: 'pixiv 502 失败态', key: 'W01 错误与重试', expect: '退出载入态并显示错误+重试按钮+搜索栏保留',
    actual: JSON.stringify(errState),
    ok: Boolean(errState.msg) && !errState.busy && errState.searchVisible,
  });
  if (W01_SHOT) {
    fs.mkdirSync(path.dirname(W01_SHOT), { recursive: true });
    await page.screenshot({ path: W01_SHOT });
  }
  assert.equal(await visibleRetries.count(), 1, '首屏失败时只显示一个重试入口');
  failInitialFeed = false;
  await feedRetry.click();
  await page.waitForFunction(() => {
    const anim = document.querySelectorAll('.sp-wall-badge.is-anim').length;
    const emptyHidden = document.querySelector('.sp-wall-empty')?.hidden === true;
    return anim >= 1 && emptyHidden;
  }, null, { timeout: 12000 });
  const tileCount = await page.locator('.sp-wall-card').count();
  const animCount = await page.locator('.sp-wall-badge.is-anim').count();
  const src = await page.evaluate(() => document.querySelector('[data-source]')?.getAttribute('data-source') || '');
  record({
    scene: 'pixiv 网格', key: '重试恢复进源', expect: '点重试后出远程图块（含动图角标）',
    actual: `tiles=${tileCount} anim=${animCount} source=${src}`,
    ok: tileCount >= 2 && animCount >= 1,
  });
  const pageRetry = page.locator('.sp-wall-more + .sp-wall-empty .sp-wall-retry');
  await pageRetry.waitFor({ state: 'visible' });
  assert.equal(await visibleRetries.count(), 1, '翻页失败时只显示一个重试入口');
  await pageRetry.click();
  await page.locator('.sp-wall-card[aria-label^="翻页恢复图"]').waitFor();
  await page.locator('.sp-wall-card[aria-label^="翻页续载多图"]').first().waitFor();
  await page.waitForTimeout(380);
  assert.deepEqual(recommendedCursors, ['second','second','third'], 'a cursor that goes back to an already accepted page must stop auto-loading');
  assert.equal(await page.locator('.sp-wall-card[aria-label^="翻页续载多图"]').count(), 1, 'duplicate IDs within the same remote response should only be painted once');
  assert.equal(await pageRetry.count(), 0, '重试成功后清掉旧错误，并自动接着加载下一页');

  // 动图：悬停预取 + 进视野就地播（canvas.gx-ugo）
  const ugoCard = page.locator('.sp-wall-card', { has: page.locator('.sp-wall-badge.is-anim') }).first();
  await ugoCard.hover();
  await page.waitForTimeout(700);
  const ugoPlaying = await page.waitForFunction(() => {
    const card = [...document.querySelectorAll('.sp-wall-card')].find((c) => c.querySelector('.sp-wall-badge.is-anim'));
    return Boolean(card?.querySelector('canvas.gx-ugo'));
  }, null, { timeout: 8000 }).then(() => true).catch(() => false);
  record({
    scene: '动图', key: '就地播', expect: '网格动图出现 canvas.gx-ugo',
    actual: `canvas=${ugoPlaying}`,
    ok: ugoPlaying,
  });
  if (SHOTS) await page.screenshot({ path: path.join(SHOTS, 'ugoira-inline.png') });

  // 打开静图大图 → 双击收藏
  await page.locator('.sp-wall-card').first().click();
  await page.waitForSelector('.sp-gal-viewer:not([hidden]), .gx-viewer:not([hidden]), [class*="viewer"]:not([hidden])', { timeout: 5000 }).catch(() => {});
  // 大图根：.sp-gal-viewer 或 wallpaper 的 viewer
  const viewerOpen = await page.evaluate(() => {
    const v = document.querySelector('.sp-gal-viewer, .gx-stage, [aria-label="鉴赏"]');
    // wallpaper-picker 用 .sp-gal-viewer? 查实际
    const any = [...document.querySelectorAll('[class*="viewer"], .gx-vtop')].find((el) => {
      const style = getComputedStyle(el);
      return style.display !== 'none' && !el.hidden;
    });
    return { hasVtop: !!document.querySelector('.gx-vtop'), hiddenAttr: document.querySelector('.gx-vtop')?.closest('[hidden]')?.tagName || null, any: !!any };
  });
  // 等 viewer 非 hidden
  await page.waitForFunction(() => {
    const v = document.querySelector('.gx-vtop')?.closest('[hidden], .sp-gal-viewer, section, div');
    // wallpaper-picker: viewer 是带 hidden 的根
    const root = document.querySelector('.gx-vtop')?.parentElement;
    return root && !root.hidden;
  }, null, { timeout: 5000 });
  await page.waitForFunction(() => {
    const img = document.querySelector('.sp-gal-viewer-img');
    return img.src.endsWith('/fixture/img/preview') && img.complete && img.naturalWidth > 0;
  });
  assert.deepEqual(imageHits.slice(0, 2), ['/fixture/img/unavailable', '/fixture/img/preview']);

  favPosts.length = 0;
  // 先用 F 确认收藏通路；再测双击（真人路径：开大图 → 双击）
  await page.keyboard.press('f');
  await page.waitForTimeout(400);
  const favByKey = favPosts.length >= 1 && String(favPosts[0].id) === '101';
  record({
    scene: '快捷键收藏', key: 'F', expect: 'POST /api/gallery/fav',
    actual: `posts=${JSON.stringify(favPosts)}`,
    ok: favByKey,
  });
  // 换未收藏的动图再双击（对 .sp-gal-viewer-img 派发 dblclick，避开点到工具条）
  await page.keyboard.press('Escape');
  await page.waitForTimeout(300);
  await page.locator('.sp-wall-card').nth(1).click();
  await page.waitForFunction(() => {
    const root = document.querySelector('.gx-vtop')?.parentElement;
    return root && !root.hidden && document.querySelector('.sp-gal-viewer-img');
  }, null, { timeout: 5000 });
  favPosts.length = 0;
  const hit = await page.evaluate(() => {
    const img = document.querySelector('.sp-gal-viewer-img');
    if (!img) return { ok: false, why: 'no-img' };
    const r = img.getBoundingClientRect();
    const ev = new MouseEvent('dblclick', { bubbles: true, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2 });
    // 挂在 viewer 根上：监听器在 viewer 上
    const root = document.querySelector('.gx-vtop')?.parentElement;
    root?.dispatchEvent(ev);
    return { ok: true, w: r.width, h: r.height, src: (img.getAttribute('src') || '').slice(0, 40) };
  });
  await page.waitForTimeout(700);
  const burst = await page.locator('.gx-burst, [class*="burst"]').count().catch(() => 0);
  const favOk = favPosts.length >= 1 && String(favPosts[0].id) === '202';
  const heartOn = await page.evaluate(() => [...document.querySelectorAll('button')].some((b) => /已收藏/.test(b.getAttribute('aria-label') || '')));
  record({
    scene: '双击收藏', key: 'dblclick', expect: 'POST /api/gallery/fav 且心形亮',
    actual: `posts=${JSON.stringify(favPosts)} burst≈${burst} heartOn=${heartOn} hit=${JSON.stringify(hit)}`,
    ok: favOk,
  });
  if (SHOTS) await page.screenshot({ path: path.join(SHOTS, 'dbl-fav.png') });

  // 相似作品：R
  await page.keyboard.press('r');
  await page.waitForTimeout(600);
  const relatedState = await page.evaluate(() => {
    const panel = document.querySelector('.gx-related');
    const tiles = document.querySelectorAll('.gx-related-tile');
    return {
      panelHidden: panel?.hidden ?? null,
      hasRelatedClass: document.querySelector('.is-related') != null,
      tiles: tiles.length,
      empty: document.querySelector('.gx-related-empty')?.textContent || '',
    };
  });
  record({
    scene: '相似作品', key: 'R', expect: '底部相关面板出现相似缩略图',
    actual: JSON.stringify(relatedState),
    ok: relatedState.tiles >= 1 && relatedState.panelHidden === false,
  });
  if (SHOTS) await page.screenshot({ path: path.join(SHOTS, 'related.png') });

  const viewer = page.locator('.sp-gal-viewer');
  const imageRetry = viewer.getByRole('button', { name: '图片没载入 · 重试' });
  await page.locator('.gx-back').evaluate(button => button.click());
  await viewer.waitFor({ state: 'hidden' });
  await page.locator('.sp-wall-card[aria-label^="翻页恢复图"]').click();
  await imageRetry.waitFor({ state: 'visible' });
  assert.equal(await visibleRetries.count(), 1, '单图加载失败时只显示一个重试入口');
  assert.equal(await viewer.locator('.sp-gal-viewer-img').getAttribute('src'), null);
  imagesRecovered = true;
  await imageRetry.click();
  await page.waitForFunction(() => document.querySelector('.sp-gal-viewer-img')?.naturalWidth > 0);
  assert.equal(await imageRetry.count(), 0);

  await page.locator('.gx-back').evaluate(button => button.click());
  await viewer.waitFor({ state: 'hidden' });
  imagesRecovered = false;
  await page.locator('.sp-wall-card[aria-label^="翻页续载多图"]').click();
  await page.waitForFunction(() => {
    const img = document.querySelector('.gx-rpage[data-i="0"]');
    return img?.src.endsWith('/fixture/img/preview') && img.complete && img.naturalWidth > 0;
  });
  await viewer.getByRole('button', { name: '第 2 页', exact: true }).click();
  await imageRetry.waitFor({ state: 'visible' });
  assert.equal(await visibleRetries.count(), 1, '阅读器加载失败时只显示一个重试入口');
  imagesRecovered = true;
  await imageRetry.click();
  await page.waitForFunction(() => document.querySelector('.gx-rpage[data-i="1"]')?.naturalWidth > 0);
  assert.equal(await imageRetry.count(), 0);

  await page.locator('.gx-back').evaluate(button => button.click());
  await viewer.waitFor({ state: 'hidden' });
  await page.locator('.gx-search').click();
  const search = page.locator('.gx-spot-input');
  await search.fill('找不到的图');
  await search.press('Enter');
  const empty = page.locator('.sp-wall-empty-msg').filter({ hasText: '没搜到' });
  await empty.waitFor();
  assert.equal(await page.locator('.sp-wall-empty:not([hidden])').textContent(), '没搜到');

  await page.getByRole('button',{name:'拼趣',exact:true}).click();
  const retained = page.locator('.sp-wall-card[aria-label^="保留拼趣推荐图"]');
  await retained.waitFor();
  const original = await retained.elementHandle();
  const retryBoard = page.getByRole('button',{name:'重试读取画板',exact:true});
  await retryBoard.waitFor({timeout:1500});
  assert.equal(boardRequests,1);
  await retryBoard.click();
  await retryBoard.waitFor();
  assert.equal(boardRequests,2,'a malformed board page offers another explicit retry');
  await retryBoard.click();
  const recoveredBoard = page.getByRole('tab',{name:'合成画板',exact:true});
  await recoveredBoard.waitFor();
  assert.equal(boardRequests,3);
  assert.ok(await retained.evaluate((n,o)=>n===o,original),'board recovery does not refresh the visible feed');
  assert.equal(await retryBoard.count(),0);
  assert.equal(await recoveredBoard.evaluate(n=>document.activeElement===n),true,'keyboard focus follows first recovered board');

  const failed = rows.filter((r) => !r.ok);
  console.log(JSON.stringify({ summary: { pass: rows.length - failed.length, fail: failed.length }, rows }, null, 2));
  if (failed.length) process.exitCode = 1;
} finally {
  await browser.close();
  server.close();
}
