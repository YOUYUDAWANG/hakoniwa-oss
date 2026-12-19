import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

import { getAllWallpapers } from '../hakoniwa/static/space/wallpaper-data.js';
import {
  MINE_ALL, MINE_WALLS, buildMineItems, countWallsByTheme, describeMineStatus,
  setPresentStaticPaths, resetBrokenWalls, isWallAvailable, wallItem,
  handleGalleryTileError, createWallMigrator,
} from '../hakoniwa/static/space/gallery-mine.js';
import {
  createSongArt, applySongArtPrefs, songArtPrefs,
} from '../hakoniwa/static/space/music-song-art.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, '..');
const staticDir = path.join(rootDir, 'hakoniwa', 'static');

// --- 1. 看图页「我的图」缺失静态壁纸过滤与真实计数（保留 313 条原定义不删） ---
const allWalls = getAllWallpapers();
assert.equal(allWalls.length, 313, 'wallpaper-data.js 原 313 条定义必须完整保留');

const presentOnDisk = [];
function walkStatic(dir) {
  for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
    if (ent.name === 'vendor') continue;
    const full = path.join(dir, ent.name);
    if (ent.isDirectory()) walkStatic(full);
    else if (/\.(webp|jpg|jpeg|png|gif|avif)$/i.test(ent.name)) {
      presentOnDisk.push('/static/' + path.relative(staticDir, full).split(path.sep).join('/'));
    }
  }
}
walkStatic(staticDir);

resetBrokenWalls();
const galleryUrls = new Map();
const migrateBtn = { hidden: false, disabled: false, textContent: '' };
const migrator = createWallMigrator({
  api: async (url) => {
    if (url === '/api/atelier/static-walls') return { ok: true, paths: presentOnDisk };
    if (url === '/api/connect/gphotos') return { connected: false };
    if (url.startsWith('/api/gallery/media')) return { items: [] };
    return {};
  },
  toast: () => {},
  allWalls,
  galleryUrls,
  galleryDirectUrls: new Map(),
  migrateBtn,
  onDone: async () => {},
});
await migrator.refreshGalleryIndex();

const presentSet = new Set(presentOnDisk);
const expectedPresentCount = allWalls.filter((w) => presentSet.has(w.src.split('?')[0])).length;
assert.ok(expectedPresentCount > 0 && expectedPresentCount < 313, `磁盘实存壁纸数应介于 (0, 313)，实际 ${expectedPresentCount}`);

const { total: themeTotal } = countWallsByTheme(allWalls, new Set(), galleryUrls);
assert.equal(themeTotal, expectedPresentCount, '主题统计总数应等于实存壁纸数');

const feedItems = buildMineItems({
  activeCat: MINE_WALLS, mineQ: '', wallTheme: '', shuffleSeed: 0,
  allWalls, galleryUrls, galleryDirectUrls: new Map(),
  worksImages: [], drawings: [], renders: [],
  featuredSongArt: [], songArtImages: [], mineSearchSongArt: [], trashed: new Set(),
});
assert.equal(feedItems.length, expectedPresentCount, '网格壁纸数应排除磁盘不存在的死链');
for (const it of feedItems) {
  assert.ok(presentSet.has(it.localSrc.split('?')[0]), `不应包含缺失静态图 ${it.localSrc}`);
}
const stDesc = describeMineStatus({
  activeCat: MINE_WALLS, mineQ: '', wallTheme: '', shuffleSeed: 0,
  items: feedItems, aliveWallCount: 313, st: {},
});
assert.equal(stDesc.count, `全部壁纸 ${expectedPresentCount} 张 · 共 ${expectedPresentCount} 张`);

// 若某张缺失本地壁纸已迁入谷歌相册（galleryUrls 有映射），应照常展示不隐藏
const missingSample = allWalls.find((w) => !presentSet.has(w.src.split('?')[0]));
assert.ok(missingSample, '应存在缺失本地文件的早期壁纸样本');
galleryUrls.set(missingSample.id, '/api/gallery/media/999/image');
const withCloud = buildMineItems({
  activeCat: MINE_WALLS, mineQ: '', wallTheme: '', shuffleSeed: 0,
  allWalls, galleryUrls, galleryDirectUrls: new Map(),
  worksImages: [], drawings: [], renders: [],
  featuredSongArt: [], songArtImages: [], mineSearchSongArt: [], trashed: new Set(),
});
assert.equal(withCloud.length, expectedPresentCount + 1, '已迁相册的壁纸不受本地缺失影响');

// 模拟 DOM <img> 加载失败时干净卸载卡片并重排瀑布流与扣减计数
function makeMockGrid() {
  const countNode = { textContent: '全部 · 3 张' };
  const mkCard = (idx, ratio, src) => {
    const card = {
      isConnected: true,
      dataset: { idx: String(idx), ratio: String(ratio) },
      parentCol: null,
      get nextElementSibling() {
        const list = this.parentCol?.children || [];
        return list[list.indexOf(this) + 1] || null;
      },
      remove() {
        this.isConnected = false;
        if (this.parentCol) this.parentCol.children = this.parentCol.children.filter((x) => x !== this);
      },
      closest(sel) {
        if (sel === '.sp-wall-card') return card;
        if (sel === '.sp-wall-grid') return grid;
        return null;
      },
    };
    const img = {
      tagName: 'IMG',
      dataset: {},
      currentSrc: src,
      getAttribute: () => src,
      closest(sel) {
        if (sel === '.sp-wall-card') return card;
        return null;
      },
    };
    card.img = img;
    return card;
  };
  const column = () => ({
    children: [],
    get firstElementChild() { return this.children[0] || null; },
    insertBefore(c, cursor) {
      if (c.parentCol) c.parentCol.children = c.parentCol.children.filter(node => node !== c);
      c.parentCol = this;
      this.children.splice(cursor ? this.children.indexOf(cursor) : this.children.length, 0, c);
    },
    append(c) { this.insertBefore(c, null); },
  });
  const col0 = column(), col1 = column();
  const c0 = mkCard(0, 1.5, '/api/gallery/static-thumb?src=%2Fstatic%2Fnijika%2Fbroken_test.webp&w=600');
  const c1 = mkCard(1, 1.0, '/static/nijika/ok1.webp');
  const c2 = mkCard(2, 1.0, '/static/nijika/ok2.webp');
  col0.append(c0); col0.append(c2); col1.append(c1);
  const pageRoot = { querySelector: (s) => (s === '.sp-wall-count' ? countNode : null) };
  const grid = {
    closest: () => pageRoot,
    querySelectorAll(sel) {
      if (sel === ':scope > .sp-wall-col') return [col0, col1];
      if (sel === '.sp-wall-card') return [...col0.children, ...col1.children];
      return [];
    },
  };
  return { grid, col0, col1, c0, countNode };
}
const mock = makeMockGrid();
// a) 本地壁纸 thumb 走缩略图接口，thumbFallback 必须指向静态原图 w.src
const sampleLocalWall = allWalls.find((w) => w.src.startsWith('/static/nijika/'));
const sampleItem = wallItem(sampleLocalWall, new Map(), new Map());
assert.ok(sampleItem.thumb.startsWith('/api/gallery/static-thumb?'), '本地壁纸 thumb 应走 static-thumb');
assert.equal(sampleItem.thumbFallback, sampleLocalWall.src, '本地壁纸 thumbFallback 应回退静态原图而非重复缩略图接口');

// b) 离线态（navigator.onLine === false）或 ?fixture=1 静态夹具下绝不拔卡、绝不污染 brokenWallKeys
const origNavDesc = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
const origLocDesc = Object.getOwnPropertyDescriptor(globalThis, 'location');
try {
  Object.defineProperty(globalThis, 'navigator', { value: { onLine: false }, configurable: true });
  assert.equal(handleGalleryTileError(mock.c0.img), false, '离线态不得卸载卡片');
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(mock.c0.isConnected, true);
  assert.equal(isWallAvailable({ id: 'x', src: '/static/nijika/broken_test.webp' }, new Map()), false); // not in presentSet
  assert.equal(isWallAvailable(allWalls.find((w) => presentSet.has(w.src.split('?')[0])), new Map()), true);

  Object.defineProperty(globalThis, 'navigator', { value: { onLine: true }, configurable: true });
  Object.defineProperty(globalThis, 'location', { value: { search: '?fixture=1' }, configurable: true });
  assert.equal(handleGalleryTileError(mock.c0.img), false, 'fixture=1 静态夹具模式下不得卸载卡片');
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(mock.c0.isConnected, true);
} finally {
  if (origNavDesc) Object.defineProperty(globalThis, 'navigator', origNavDesc); else delete globalThis.navigator;
  if (origLocDesc) Object.defineProperty(globalThis, 'location', origLocDesc); else delete globalThis.location;
}

// c) 首次缩略图失败切 fallback（dataset.fb='1'）时不拔卡、不扣计数；若最终 fallback 原图仍 404 才卸载
const fbTestSrc = allWalls.find((w) => presentSet.has(w.src.split('?')[0])).src.split('?')[0];
mock.c0.img.currentSrc = `/api/gallery/static-thumb?src=${encodeURIComponent(fbTestSrc)}&w=600`;
handleGalleryTileError(mock.c0.img);
// 模拟目标阶段 tileImg 切入 fallback 原图
mock.c0.img.dataset.fb = '1';
mock.c0.img.currentSrc = fbTestSrc;
await new Promise((r) => setTimeout(r, 0));
assert.equal(mock.c0.isConnected, true, '首次缩略图失败回退原图期间不得提前拔除卡片');
assert.equal(mock.countNode.textContent, '全部 · 3 张');
assert.equal(isWallAvailable({ id: 'fb-ok', src: fbTestSrc }, new Map()), true, '回退期间不得污染 brokenWallKeys');

// 模拟连最终 fallback 原图也 404 失败 -> 此时在线非夹具，干净卸载破图卡片并重排扣减计数
assert.equal(handleGalleryTileError(mock.c0.img), true);
await new Promise((r) => setTimeout(r, 0));
assert.equal(mock.c0.isConnected, false, '最终回退原图仍失败的破图卡片应从 DOM 卸载');
assert.equal(mock.col0.children.length, 1);
assert.equal(mock.col1.children.length, 1);
assert.equal(mock.countNode.textContent, '全部 · 2 张');
assert.equal(isWallAvailable({ id: 'fb-dead', src: fbTestSrc }, new Map()), false, '最终死链应记入 brokenWallKeys');

setPresentStaticPaths(null);
resetBrokenWalls();

// --- 2. music-song-art.js：开启「曲绘留作桌面」锁定失败时回滚 keep 状态并触发中文错误提示 ---
const artErrors = [];
let curSong = { id: 's-pin-1', title: 'Test Song', artist: 'Kessoku' };
const artCtl = createSongArt({
  getSnap: () => ({ song: curSong, listened: 10 }),
  post: async (url, body) => {
    if (url === '/api/music/song-art/pin') {
      return { ok: false, error: '默认曲绘保存失败' };
    }
    return {
      ok: true, mode: 'cached', url: '/api/atelier/images/77/image',
      image_id: 77, work_id: 7, variant: 'song.film',
    };
  },
  get: async () => ({ images: [{ image_id: 77, work_id: 7, url: '/api/atelier/images/77/image', variant: 'song.film' }] }),
  showArt: () => {},
  restore: () => {},
  onQueueError: (msg) => artErrors.push(msg),
  target: { addEventListener() {}, removeEventListener() {} },
});
applySongArtPrefs({ keep: false });
await artCtl.selectImage(77, 's-pin-1');
assert.equal(artCtl.state(), 'shown');
applySongArtPrefs({ keep: true });
await new Promise((r) => setTimeout(r, 10));
assert.equal(songArtPrefs().keep, false, 'pin 失败后应回滚 keep 锁定状态为 false');
assert.ok(artErrors.some((m) => m.includes('失败') || m.includes('没存上')), `应触发中文错误提示，实际: ${artErrors}`);
artCtl.dispose();

// --- 3. 静态与契约校验：cinema-view.js 与 music-parts.js 无静默写吞错且收敛 ended/pause 竞态 ---
const cinemaSrc = fs.readFileSync(path.join(staticDir, 'space', 'cinema-view.js'), 'utf8');
assert.ok(cinemaSrc.includes('if (!video.ended && !sessionFinished && open) void save(false);'), 'pause 在 ended/sessionFinished 时不得发 save(false)');
assert.ok(cinemaSrc.includes("video.addEventListener('ended', () => { sessionFinished = true; void save(true); showNextCard(); });"), 'ended 必须立即锁定 sessionFinished');
assert.ok(cinemaSrc.includes('saveChain = saveChain.catch(() => {}).then(async () => {'), '同一会话进度上报必须经 saveChain 串行化');
assert.ok(!cinemaSrc.includes("post(`/api/cinema/prefs/${encodeURIComponent(sid)}`, patch).catch(() => {});"), 'saveSeriesPrefs 不得静默吞错');
assert.ok(!cinemaSrc.includes("post(`/api/cinema/prefs/${encodeURIComponent(info.series_id)}`, { sub_offset_item: info.id, sub_offset: subOffset }).catch(() => {});"), 'adjustSubOffset 不得静默吞错');
assert.ok(cinemaSrc.includes("toast('撤销没成功，稍后再试', 'error')"), '撤销看过/继续观看失败必须弹出中文错误提示');

const musicPartsSrc = fs.readFileSync(path.join(staticDir, 'space', 'music-parts.js'), 'utf8');
assert.ok(!musicPartsSrc.includes("post(`/api/music/lyrics/${encodeURIComponent(id)}/offset`, { offset_ms: v, cid: prevCid }).catch(() => {});"), '歌词偏移写服务端不得静默吞错');
assert.ok(musicPartsSrc.includes("toast('歌词时间轴偏移没存上，已恢复', 'error')"), '歌词偏移写失败必须回滚并弹中文 toast');

// --- 4. 运行时沙盒实测：setLyricOffset 失败回滚 & cinema 播完 pause+ended+close 并发竞态收敛 ---
{
  // 截取 music-parts.js 中 setLyricOffset 相关片段在真实 VM 中执行
  const startIdx = musicPartsSrc.indexOf('export function lyricOffsetMeta(');
  const endIdx = musicPartsSrc.indexOf('const LINE_LEAD =');
  const snippet = musicPartsSrc.slice(startIdx, endIdx).replace(/export\s+/g, '');
  const storage = new Map([['hk.lyricOffsets', JSON.stringify({ 'song-1': 120 })]]);
  const toasts = [];
  let postFail = true;
  const ctx = vm.createContext({
    OFFSET_KEY: 'hk.lyricOffsets',
    serverOffsets: new Map([['song-1', { ms: 120, source: 'user', confidence: 1, cid: 'c1' }]]),
    offsetSaveTimers: new Map(),
    loadOffsets: () => JSON.parse(storage.get('hk.lyricOffsets') || '{}'),
    globalLyricOffset: () => 0,
    notifyOffsetChanged: () => {},
    localStorage: {
      getItem: (k) => storage.get(k) ?? null,
      setItem: (k, v) => storage.set(k, String(v)),
    },
    post: async () => {
      if (postFail) throw new Error('500 write error');
      return { ok: true };
    },
    toast: (msg, kind) => toasts.push({ msg, kind }),
    setTimeout,
    clearTimeout,
    encodeURIComponent,
    Object,
    Map,
    String,
    Number,
    Math,
    JSON,
    Error,
    Boolean,
  });
  vm.runInContext(snippet, ctx);
  // 连续两次步进调到 320 -> 520，乐观更新立即生效
  ctx.setLyricOffset('song-1', 320);
  ctx.setLyricOffset('song-1', 520);
  assert.equal(ctx.lyricOffsetMeta('song-1').ms, 520);
  // 等待 320ms 防抖发送失败后回滚到初始 120ms
  await new Promise((r) => setTimeout(r, 380));
  assert.equal(ctx.lyricOffsetMeta('song-1').ms, 120, '服务端保存失败后应回滚回修改前基线 120ms');
  assert.equal(JSON.parse(storage.get('hk.lyricOffsets'))['song-1'], 120);
  assert.equal(toasts.length, 1);
  assert.equal(toasts[0].kind, 'error');
  assert.ok(toasts[0].msg.includes('已恢复'));

  // 并发乱序回归：慢请求 #1(200) 晚到失败不得回滚已成功落库的新请求 #2(400)；后续请求 #3(600) 失败应回滚至 400
  storage.set('hk.lyricOffsets', JSON.stringify({ 'song-race': 100 }));
  ctx.serverOffsets.set('song-race', { ms: 100, source: 'user', confidence: 1, cid: 'c2' });
  toasts.length = 0;
  const pendingPosts = [];
  ctx.post = (_url, body) => new Promise((resolve, reject) => {
    pendingPosts.push({ body, resolve, reject });
  });
  ctx.Boolean = Boolean;

  ctx.setLyricOffset('song-race', 200);
  await new Promise((r) => setTimeout(r, 340));
  assert.equal(pendingPosts.length, 1);
  assert.equal(pendingPosts[0].body.offset_ms, 200);

  ctx.setLyricOffset('song-race', 400);
  await new Promise((r) => setTimeout(r, 340));
  assert.equal(pendingPosts.length, 2);
  assert.equal(pendingPosts[1].body.offset_ms, 400);

  // 请求 #2 先成功落库
  pendingPosts[1].resolve({ ok: true });
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(ctx.lyricOffsetMeta('song-race').ms, 400);

  // 慢请求 #1 晚到失败：必须静默丢弃，不得抹掉已成功的 400，也不得误弹错误 toast
  pendingPosts[0].reject(new Error('late timeout'));
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(ctx.lyricOffsetMeta('song-race').ms, 400, '慢请求 #1 晚到失败不得覆盖已成功的新偏移 400');
  assert.equal(JSON.parse(storage.get('hk.lyricOffsets'))['song-race'], 400);
  assert.equal(toasts.length, 0, '慢请求晚到失败不得误弹错误提示');

  // 后续再调 600 失败时，应回滚到请求 #2 已落库的 400（而非最初过期的 100）
  ctx.setLyricOffset('song-race', 600);
  await new Promise((r) => setTimeout(r, 340));
  assert.equal(pendingPosts.length, 3);
  pendingPosts[2].reject(new Error('500 write error'));
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(ctx.lyricOffsetMeta('song-race').ms, 400, '新请求 #3 失败应回滚至上次成功落库的 400');
  assert.equal(toasts.length, 1);
}

{
  // 截取 cinema-view.js 的 save 函数在真实 VM 中模拟 pause(ended=false) + ended(true) + close(true) 并发冲撞
  const saveStart = cinemaSrc.indexOf('function save(ended = false, keepalive = false)');
  const saveEnd = cinemaSrc.indexOf('function saveSeriesPrefs(');
  const saveCode = cinemaSrc.slice(saveStart, saveEnd);
  const calls = [];
  const cCtx = vm.createContext({
    info: { id: 'ep-12' },
    open: true,
    watchId: 'w-session-1',
    watched: 1400,
    lastSaved: 1380,
    DONE_SHARE: 0.92,
    WATCH_MIN: 30,
    sessionFinished: false,
    lastFinishedWatch: '',
    saveChain: Promise.resolve(),
    curDur: () => 1440,
    curPos: () => 1310, // 假定浏览器刚到末尾时长微抖 t/d < DONE_SHARE，若发 save(false) 原本会是 finished: false
    post: async (url, body) => {
      await new Promise((r) => setTimeout(r, 15));
      calls.push({ url, body: { ...body } });
      return { ok: true };
    },
    Boolean,
    Math,
    Object,
    Promise,
  });
  vm.runInContext(saveCode, cCtx);
  // 模拟同一瞬间先排入一次非 ended 保存，紧接着触发 ended 锁定 sessionFinished=true 并调 save(true)，再调 close 的 save(true)
  cCtx.save(false);
  cCtx.sessionFinished = true;
  cCtx.save(true);
  await cCtx.save(true);
  assert.ok(calls.length >= 1 && calls.length <= 2);
  assert.equal(calls.at(-1).body.finished, true, '串行落地的最终进度请求必须保持 finished=true，绝不被 false 覆盖');
  assert.ok(calls.every((c) => c.body.finished === true), '同微任务内被 ended 锁定的前置排队请求也自动升级为 finished=true');
}

console.log('ux_r1_media_gallery_check OK');
