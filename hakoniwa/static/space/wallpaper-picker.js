// 看图画廊（wallpaper-picker.js）
// 2026-11-16 需求说明：「这些图片不止当做壁纸 也可以鉴赏」。浏览照 PinPix，点开全屏看，挂壁纸是明确动作。
// 同日续：「单独界面而不是弹窗」→ #/space/gallery；再续「参照 pinpix，全屏无缝，点开也是全屏」。
// 壁纸库来自 os.js，助手画作来自 GET /api/nijika/drawings。

import { el, toast, api, post } from '../lib.js';
import { getAllWallpapers, WALL_CATEGORIES } from './wallpaper-data.js';
import { spIcon } from './space-icons.js';
import { reduced as reduceMotion, run as motionRun } from './motion.js';
import { chooseWallpaper, localWallpaperSrc, WALLPAPER_KEY, DISMISS_KEY } from './wallpaper-choice.js';
import { formatChord, getBinding } from './space-shortcuts.js';
import { nativeGalleryOn, createNativeGalleryProxy } from './gallery-native-proxy.js';

export { chooseWallpaper, localWallpaperSrc, WALLPAPER_KEY, DISMISS_KEY };

export function savedWallpaper() {
  try { return localWallpaperSrc(localStorage.getItem(WALLPAPER_KEY)); }
  catch { return ''; }
}

export function dismissedRevision() {
  try { return localStorage.getItem(DISMISS_KEY) || ''; }
  catch { return ''; }
}

export function rememberDismissed(revision) {
  const rev = String(revision || '');
  if (!rev) return;
  try { localStorage.setItem(DISMISS_KEY, rev); } catch { /* ignore */ }
}

export function clearDismissed() {
  try { localStorage.removeItem(DISMISS_KEY); } catch { /* ignore */ }
}

export async function fetchServerWallpaper() {
  try {
    const meta = await api('/api/space/wallpaper');
    if (!meta?.present || !meta.url || !meta.updated_at) return null;
    return { url: String(meta.url), updatedAt: String(meta.updated_at) };
  } catch {
    return null;
  }
}

function revertServerWallpaper() {
  fetchServerWallpaper().then(async (remote) => {
    if (remote?.updatedAt) rememberDismissed(remote.updatedAt);
    try { await post('/api/space/wallpaper/clear', {}); } catch { /* 忽略这一张也回到默认 */ }
  }).catch(() => {});
}

// 看图专用的线条图标，照 SF Symbols 的比例画：1.7 粗、圆头圆角、留足视觉余量（2026-11-16 用户嫌原生放大镜廉价）
const GLYPHS = {
  search: '<circle cx="10.6" cy="10.6" r="6.1"/><path d="M15.1 15.1 19.6 19.6"/>',
  sliders: '<path d="M4.5 7.5h9.5M17.5 7.5h2M4.5 16.5h2M10 16.5h9.5"/><circle cx="15.8" cy="7.5" r="1.9"/><circle cx="8.2" cy="16.5" r="1.9"/>',
  heart: '<path d="M12 19.2s-6.9-4.1-6.9-9.2A3.9 3.9 0 0 1 12 7.6a3.9 3.9 0 0 1 6.9 2.4c0 5.1-6.9 9.2-6.9 9.2z"/>',
  heartFill: '<path fill="currentColor" d="M12 19.2s-6.9-4.1-6.9-9.2A3.9 3.9 0 0 1 12 7.6a3.9 3.9 0 0 1 6.9 2.4c0 5.1-6.9 9.2-6.9 9.2z"/>',
  info: '<circle cx="12" cy="12" r="8.2"/><path d="M12 11v5"/><circle cx="12" cy="7.9" r=".6" fill="currentColor"/>',
  download: '<path d="M12 4.8v10M7.8 10.8 12 15l4.2-4.2M5.5 19.2h13"/>',
  more: '<circle cx="6.5" cy="12" r="1.1" fill="currentColor"/><circle cx="12" cy="12" r="1.1" fill="currentColor"/><circle cx="17.5" cy="12" r="1.1" fill="currentColor"/>',
  back: '<path d="M14.6 5.6 8.2 12l6.4 6.4"/>',
  open: '<path d="M9.5 6.5h-3a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h9a2 2 0 0 0 2-2v-3M13 4.8h6.2V11M19.2 4.8l-8.4 8.4"/>',
  trash: '<path d="M5 7.2h14M9.6 7.2V5.4h4.8v1.8M7 7.2l.8 11.2a1.6 1.6 0 0 0 1.6 1.4h5.2a1.6 1.6 0 0 0 1.6-1.4L17 7.2"/>',
  clock: '<circle cx="12" cy="12" r="7.6"/><path d="M12 8v4.3l2.8 1.7"/>',
  tag: '<path d="M4.8 12.4V5.6a.8.8 0 0 1 .8-.8h6.8l7 7a1.2 1.2 0 0 1 0 1.7l-5.1 5.1a1.2 1.2 0 0 1-1.7 0z"/><circle cx="8.6" cy="8.6" r="1.2"/>',
  close: '<path d="M7 7l10 10M17 7 7 17"/>',
  book: '<path d="M12 6.6c-1.8-1.3-4.3-1.8-7.2-1.6v12.6c2.9-.2 5.4.3 7.2 1.6 1.8-1.3 4.3-1.8 7.2-1.6V5c-2.9-.2-5.4.3-7.2 1.6zM12 6.6v12.6"/>',
  play: '<path d="M8.5 6.2v11.6L17.8 12z"/>',
  stack: '<rect x="4.8" y="8.4" width="14.4" height="10.8" rx="2.2"/><path d="M7.2 5.6h9.6M9.4 3.4h5.2"/>',
};
function glyph(name) {
  const span = document.createElement('span');
  span.className = 'gx-glyph';
  span.setAttribute('aria-hidden', 'true');
  span.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">${GLYPHS[name] || ''}</svg>`;
  return span;
}

const DRAW_CAT = 'her_drawings';
// 2026-11-16 画桌阶段 2：画桌画出来的图在看图页也有一类（GET /api/atelier/results）。不进「已删除」，删作品在画桌里归档。
const ATELIER_CAT = 'atelier';
// 2026-11-18：算力手的工作流跑出来的图和视频在看图页有一类（GET /api/compute/outputs）。
// 只看：不挂背景、不进「已删除」。视频在格子里露第一帧，点开就播。
const RENDER_CAT = 'compute_outputs';
// 2026-11-16 需求说明：「我想要一个图片删除功能」。删掉的进末尾「已删除」，能恢复；图本体不动
const TRASH_CAT = 'gallery_trash';
const trashKey = (item) => `${item.kind}:${item.kind === 'draw' ? item.id : item.localKey}`;

const shortName = (w) => String(w?.name || '')
  .replace(/^[^\[]*\[([^\]]+)\].*$/, '$1')
  .replace(/\s*·\s*\[.*$/, '')
  .slice(0, 24);

const TILE_RATIOS = [0.667, 0.75, 1, 1.25, 0.667, 1.25, 1, 0.8];

/** 图块高宽比：同一张图每次都一样，换列数、刷新都不跳。 */
function tileRatio(item) {
  // pixiv / 拼趣的图带原尺寸：按原比例排（PinPix 就是原比例瀑布流），太长太扁的收一收
  if (item?.w > 0 && item?.h > 0) return Math.min(2.2, Math.max(0.5, item.h / item.w));
  const key = String(item?.localKey || item?.id || item?.src || '');
  let h = 2166136261;
  for (let i = 0; i < key.length; i += 1) h = Math.imul(h ^ key.charCodeAt(i), 16777619);
  return TILE_RATIOS[(h >>> 0) % TILE_RATIOS.length];
}

function catLabel(raw) {
  return String(raw || '')
    .replace(/^[\p{Emoji_Presentation}\p{Extended_Pictographic}\uFE0F\u200D]+\s*/u, '')
    .replace(/\s*·.*$/, '')
    .trim() || String(raw || '');
}

function isServerSrc(src) {
  return String(src || '').startsWith('/api/space/wallpaper/image');
}

/**
 * 整页看图姿态。current 可以是站内静态路径或服务端挂图 URL；onPick('') 表示回到默认。
 * @param {{ getCurrent?: () => string, defaultSrc?: string, onPick?: (src: string) => void, onPresenceChange?: (info: {label:string}) => void, onRevision?: () => void }} opts
 */
export function createGalleryView({ getCurrent = null, defaultSrc = '', onPick = null, onPresenceChange = null, onContinue = null, onRevision = null } = {}) {
  // 开在 Mac 外壳里、外壳的原生看图开着：画面和操作都在外壳那边，这里只留一个代理。
  // 外壳层和助手的看图会话拿到的还是同一套接口，她照样看得到他在看哪张、照样能下指令。
  if (nativeGalleryOn()) {
    return createNativeGalleryProxy({
      onPick,
      onPresenceChange,
      onRevision,
      rememberWallpaper: (src) => {
        // 和网页版挂壁纸同一条规则：站内静态图记进本机，别的不记
        try {
          if (String(src).startsWith('/static/')) localStorage.setItem(WALLPAPER_KEY, src);
          else localStorage.removeItem(WALLPAPER_KEY);
        } catch { /* ignore */ }
      },
      notify: (text) => toast(text),
    });
  }
  // 助手操纵用的状态版本：用户自己翻图/切源/收藏也会加一，旧指令作废（对齐听歌 engine.revision）
  let revision = 0;
  // 搜图框开着时她 next/open/切来源：先记着，合上搜框后再做，别冲掉正在打的字（）
  let pendingCommand = null;
  const bump = () => { revision += 1; try { onRevision?.(); } catch { /* */ } };
  const current = typeof getCurrent === 'function' ? String(getCurrent() || '') : '';
  const all = getAllWallpapers().filter((w) => w && w.src);
  const cats = WALL_CATEGORIES
    .filter((c) => c.id !== 'all' && all.some((w) => w.cat === c.id || w.mcat === c.id))
    .map((c) => ({ id: c.id, label: catLabel(c.label) }));
  cats.unshift({ id: DRAW_CAT, label: '生成画作' }, { id: ATELIER_CAT, label: '画桌' }, { id: RENDER_CAT, label: 'Colab' });

  const curItem = all.find((w) => w.src === current);
  let activeCat = curItem?.cat && cats.some((c) => c.id === curItem.cat)
    ? curItem.cat
    : (cats.find((c) => c.id === 'artist_fav') || cats.find((c) => c.id !== DRAW_CAT && c.id !== ATELIER_CAT && c.id !== RENDER_CAT) || cats[0])?.id;
  let currentSrc = String(current || '');
  /** @type {{ kind: 'wall' | 'draw', src: string, name: string, id?: number, mounted?: boolean }[]} */
  let items = [];
  let drawings = [];
  let drawingsLoaded = false;
  let drawingsError = '';
  let viewerIndex = -1;
  let mounting = false;
  /** @type {Map<string, string>} local_key -> /api/gallery/media/N/image */
  const galleryUrls = new Map();
  let photosConnected = false;
  let migrateBusy = false;
  let live = false;
  // 鉴赏在浏览器历史里占一格：触控板左滑、鼠标侧键、浏览器返回都先退回网格，不离开看图页
  let viewerPushed = false;
  /** @type {Set<string>} 'wall:<壁纸 id>' / 'draw:<画作编号>' */
  const trashed = new Set();
  let deleting = false;
  let ignorePop = false;
  /** @type {HTMLElement[]} */
  let tiles = [];
  let layoutCols = 0;
  /** @type {HTMLElement[]} */
  let colEls = [];
  let colHeights = [];

  // —— PinPix 的两个来源（2026-11-16 用户「把我的pinpix的那些都接进来」，年轮 ）——
  // source：mine 壁纸库和她画的；pixiv；pinterest（拼趣）。登录态由 PinPix 设置里「同步到箱庭」送来。
  let source = 'mine';
  let mineQ = '';   // 「我的图」本页速查（/）：按名字筛网格；以前 openSpot 对 mine 直接 return，按 / 没反应
  const remoteCat = { pixiv: 'recommended', pinterest: 'home' };
  const remoteQ = { pixiv: '', pinterest: '' };
  let remoteNext = '';
  let remoteLoading = false;
  let remoteGen = 0;
  let remoteError = '';
  /** @type {Record<string, {connected: boolean, label?: string}>} */
  let sourceStatus = {};
  /** @type {{id: string, name: string}[]} */
  let pinBoards = [];
  let pinBoardsLoaded = false;
  let faving = false;
  // 看图偏好（照 PinPix 的设置；存在服务器，各设备共用）
  let prefs = { columns: 0, hide_ai: false, show_sensitive: false, badge_ai: true, badge_saved: true, private_fav: false,
    muted_works: [], muted_authors: [], muted_tags: [], dbl_fav: true,
    reader_mode: 'hlist', reader_gap: 'small', reader_fit: 'width', reader_width: '100', reader_auto: '3',
    reader_thumbs: true, reader_first_alone: true, reader_next: false };
  let searching = false;
  // pixiv 搜索筛选（照 PinPix 的搜索筛选；只在这次打开期间记着）
  const searchOpts = { target: 'tag', sort: 'popular_desc', since: '', min_bm: '', no_ai: '' };
  let filterOpen = false;

  const catBar = el('div', { class: 'sp-wall-cats', role: 'tablist', 'aria-label': '看图分类' });
  // 搜索：照 macOS 照片工具条——点了或按本页速查键（默认 /）弹出 Spotlight；角标跟快捷键设置走，别写死 /
  const searchKbd = el('kbd', {}, formatChord(getBinding('global.search') || '/'));
  const searchBtn = el('button', {
    type: 'button', class: 'gx-glass gx-search', hidden: true,
    onclick: (ev) => { ev.stopPropagation(); openSpot(); },
  }, glyph('search'), el('span', { class: 'gx-search-label' }, '搜索'), searchKbd);
  function syncSearchChord() {
    const chord = formatChord(getBinding('global.search') || '/');
    searchKbd.textContent = chord;
    searchBtn.setAttribute('aria-label', `搜索（${chord}）`);
    searchBtn.title = `搜图（${chord}）；封存底册按 ${formatChord(getBinding('global.cellar') || 'mod+/')}`;
  }
  syncSearchChord();
  window.addEventListener('hk-shortcuts-change', syncSearchChord);
  const srcBar = el('div', { class: 'gx-seg', role: 'tablist', 'aria-label': '来源' });
  const countNote = el('span', { class: 'sp-wall-count num' });
  const grid = el('div', { class: 'sp-wall-grid', role: 'list' });
  const emptyNote = el('p', { class: 'sp-wall-empty', hidden: true });
  const moreMark = el('div', { class: 'sp-wall-more', 'aria-hidden': 'true' });
  const wrap = el('div', { class: 'sp-wall-wrap' }, emptyNote, grid, moreMark);
  const moreWatch = typeof IntersectionObserver === 'function'
    ? new IntersectionObserver((entries) => { if (entries.some((e) => e.isIntersecting)) wantMore(); },
      { root: wrap, rootMargin: '0px 0px 250% 0px' })
    : null;
  /** 一页载入完：标记还在近处就接着要（重新挂一次，观察器会马上报一次当前状态，不用读 scrollHeight） */
  function recheckMore() {
    if (!moreWatch) return;
    moreWatch.unobserve(moreMark);
    moreWatch.observe(moreMark);
  }
  const migrateBtn = el('button', {
    type: 'button',
    class: 'sp-chip-btn',
    hidden: true,
  }, '迁到谷歌相册');

  const viewerImg = el('img', { class: 'sp-gal-viewer-img', alt: '', draggable: 'false' });
  // 手势只动这一层（拖着走、下拉、缩放），图片本身只管显示
  // Colab 那一类里的视频：和图共用同一个位置，哪个在看就露哪个
  const viewerVideo = el('video', { class: 'sp-gal-viewer-video', controls: true, loop: true, playsinline: true, preload: 'metadata', hidden: true });
  const stopVideo = () => {
    if (!viewerVideo.getAttribute('src')) return;
    try { viewerVideo.pause(); } catch { /* ignore */ }
    viewerVideo.removeAttribute('src');
    viewerVideo.load();
  };
  const viewerFrame = el('div', { class: 'sp-gal-viewer-frame' }, viewerImg, viewerVideo);
  const viewerCount = el('span', { class: 'sp-gal-viewer-count num', hidden: true });
  const viewerCaption = el('p', { class: 'sp-gal-viewer-cap' });
  const useBtn = el('button', { type: 'button', class: 'sp-gal-use-btn' }, '用作背景');
  const delBtn = el('button', { type: 'button', class: 'gx-icon gx-del', 'aria-label': '删除这张' }, glyph('trash'), el('span', { class: 'gx-del-label' }, ''));
  // 收藏：PinPix 的玫红只给收藏（user-taste）。pixiv 加书签，拼趣存进默认画板
  const favBtn = el('button', { type: 'button', class: 'gx-icon gx-fav', hidden: true, 'aria-label': '收藏（F）' }, glyph('heart'));
  const linkBtn = el('a', { class: 'gx-icon', target: '_blank', rel: 'noopener noreferrer', hidden: true, 'aria-label': '在原站打开' }, glyph('open'));
  const infoBtn = el('button', { type: 'button', class: 'gx-icon', 'aria-label': '信息（I）', onclick: () => toggleInfo() }, glyph('info'));
  const dlBtn = el('button', { type: 'button', class: 'gx-icon', 'aria-label': '下载（D）', onclick: () => { const it = items[viewerIndex]; if (it) void download(it, viewerPage); } }, glyph('download'));
  const moreBtn = el('button', { type: 'button', class: 'gx-icon', 'aria-label': '更多',
    onclick: (ev) => { ev.stopPropagation(); const r = moreBtn.getBoundingClientRect(); openQuick(viewerIndex, r.right - 220, r.bottom + 8, viewerPage); } }, glyph('more'));
  const viewerInfo = el('aside', { class: 'gx-info', hidden: true, 'aria-label': '作品信息' });
  const relatedBtn = el('button', { type: 'button', class: 'gx-icon', hidden: true, 'aria-label': '相似作品（R）', onclick: (ev) => { ev.stopPropagation(); void toggleRelated(); } }, glyph('stack'));
  // 多图作品的阅读器（照 JHenTai）：元素先建好，逻辑在后面 buildReader
  const readerTrack = el('div', { class: 'gx-reader-track' });
  const readerThumbs = el('div', { class: 'gx-reader-thumbs' });
  const readerSlider = el('input', { type: 'range', min: '1', max: '1', value: '1', class: 'gx-reader-slider', 'aria-label': '跳到第几页' });
  const readerBar = el('div', { class: 'gx-reader-bar gx-glass' }, readerSlider, readerThumbs);
  const readerSet = el('div', { class: 'gx-rset gx-glass', hidden: true, role: 'dialog', 'aria-label': '阅读设置' });
  const reader = el('div', { class: 'gx-reader', hidden: true }, readerTrack, readerBar, readerSet);
  const readerBtn = el('button', { type: 'button', class: 'gx-icon', hidden: true, 'aria-label': '阅读设置', onclick: (ev) => { ev.stopPropagation(); toggleReaderSet(); } }, glyph('book'));
  const autoBtn = el('button', { type: 'button', class: 'gx-icon', hidden: true, 'aria-label': '自动翻页（A）', onclick: (ev) => { ev.stopPropagation(); toggleAuto(); } }, glyph('play'));
  // 相似作品面板：元素先建好（下面拼大图时要用），逻辑在后面 toggleRelated
  const relatedRow = el('div', { class: 'gx-related-row' });
  const relatedPanel = el('div', { class: 'gx-related gx-glass', hidden: true },
    el('div', { class: 'gx-related-head' }, el('span', {}, '相似作品'),
      el('button', { type: 'button', class: 'gx-related-all', onclick: () => openRelatedFeed() }, '在网格里看全部')),
    relatedRow);
  relatedPanel.addEventListener('click', (ev) => ev.stopPropagation());
  relatedPanel.addEventListener('pointerdown', (ev) => ev.stopPropagation());
  // 2026-11-16 画桌：拿这张当底图开一个新作品（只给站内的壁纸和她画的；外站的图不往画桌里搬）
  const continueBtn = el('button', { type: 'button', class: 'sp-gal-link-btn', hidden: true }, '在画桌里接着改');
  let continuing = false;
  const viewer = el('div', {
    class: 'sp-gal-viewer',
    hidden: true,
    role: 'dialog',
    'aria-modal': 'true',
    'aria-label': '鉴赏',
  },
    el('button', {
      type: 'button',
      class: 'sp-gal-nav is-prev',
      'aria-label': '上一张',
      onclick: () => { void slideTo(-1); },
    }, '‹'),
    el('button', {
      type: 'button',
      class: 'sp-gal-nav is-next',
      'aria-label': '下一张',
      onclick: () => { void slideTo(1); },
    }, '›'),
    viewerCount,
    el('div', { class: 'sp-gal-viewer-stage' }, viewerFrame),
    reader,
    relatedPanel,
    // 顶上一条玻璃工具条（照 macOS 照片的看图）：左边返回，中间标题，右边一组图标；不动鼠标就淡出
    el('div', { class: 'sp-gal-viewer-bar gx-vtop' },
      el('button', { type: 'button', class: 'gx-glass gx-back', 'aria-label': '返回（Esc）', onclick: () => closeViewer() }, glyph('back'), el('span', {}, '返回')),
      el('div', { class: 'gx-vtitle' }, viewerCaption),
      el('div', { class: 'gx-glass gx-vactions' }, continueBtn, useBtn, delBtn, readerBtn, autoBtn, linkBtn, dlBtn, relatedBtn, infoBtn, favBtn, moreBtn)),
    viewerInfo,
  );

  // —— 大图手势（问题 #99，照 PinPix）——
  // 拖着走、松手再决定：左右拖翻页，往下拖缩小变淡、拖够了回网格；双指或触控板捏合缩放、双击放大，放大后拖动是平移。
  // 点图：收起/露出按钮只留图；点图外的空白：回到网格（放大时先缩回）。
  let viewerPage = 0;
  const zoom = { s: 1, x: 0, y: 0 };
  const pointers = new Map();
  let drag = null;
  let suppressClick = false;

  function applyZoom() {
    viewerImg.style.transform = zoom.s === 1 ? '' : `translate(${zoom.x}px, ${zoom.y}px) scale(${zoom.s})`;
    viewer.classList.toggle('is-zoomed', zoom.s > 1);
    if (zoom.s > 1.05) upgradeViewerFull();
  }
  /** 等图在后台解码好了再换上去：大图换上时不卡那一下（原来是载入完直接换，解码挤在主线程） */
  function swapDecoded(img, url, still) {
    if (!url || img.src.endsWith(url)) return;
    const big = new Image();
    big.referrerPolicy = 'no-referrer';
    big.decoding = 'async';
    big.src = url;
    big.decode().then(() => { if (still()) img.src = url; }).catch(() => {});
  }
  // 大图默认放 1200 那档（pixiv 网页版也这样），放大看细节时才换原图
  let viewerFull = null;   // { key, url }
  function upgradeViewerFull() {
    const f = viewerFull;
    if (!f || f.done) return;
    f.done = true;
    swapDecoded(viewerImg, f.url, () => viewerImg.dataset.for === f.key);
  }
  function resetZoom() { zoom.s = 1; zoom.x = 0; zoom.y = 0; applyZoom(); }
  /** 以屏幕上 (cx, cy) 这一点为中心缩放到 next 倍，这一点不动 */
  function zoomAt(cx, cy, next) {
    const s = Math.min(6, Math.max(1, next));
    const r = viewerFrame.getBoundingClientRect();
    const ox = cx - r.left - r.width / 2;
    const oy = cy - r.top - r.height / 2;
    zoom.x = ox - (ox - zoom.x) * (s / zoom.s);
    zoom.y = oy - (oy - zoom.y) * (s / zoom.s);
    zoom.s = s;
    if (s === 1) { zoom.x = 0; zoom.y = 0; }
    applyZoom();
  }
  function setFrame(dx, dy) {
    const pull = Math.max(0, dy);
    viewerFrame.style.transform = `translate(${dx}px, ${pull}px) scale(${1 - Math.min(0.3, pull / 1400)})`;
    viewer.style.setProperty('--gal-dim', String(1 - Math.min(0.9, pull / 420)));
  }
  function settleFrame() {
    const from = viewerFrame.style.transform;
    viewerFrame.style.transform = '';
    viewer.style.removeProperty('--gal-dim');
    if (from) motionRun(viewerFrame, [{ transform: from }, { transform: 'none' }], { spring: 'snappy', id: 'gal-settle' });
  }
  /** 翻到下一张/上一张：当前这张顺着方向滑走，新的一张从另一边接上 */
  async function slideTo(dir, fromDx = 0) {
    if (viewer.hidden) return;
    if (readingActive()) { stepViewer(dir); return; }
    const w = viewer.clientWidth || 1000;
    if (reduceMotion()) { viewerFrame.style.transform = ''; stepViewer(dir); return; }
    try {
      await motionRun(viewerFrame,
        [{ transform: `translateX(${fromDx}px)` }, { transform: `translateX(${-dir * w * 0.6}px)`, opacity: 0 }],
        { ease: 'in', dur: 1, id: 'gal-slide-out' })?.finished;
    } catch { /* 被打断就直接换 */ }
    viewerFrame.style.transform = '';
    stepViewer(dir);
    motionRun(viewerFrame,
      [{ transform: `translateX(${dir * w * 0.25}px)`, opacity: 0 }, { transform: 'none', opacity: 1 }],
      { spring: 'smooth', id: 'gal-slide-in' });
  }

  viewer.addEventListener('pointerdown', (ev) => {
    if (readingActive() && ev.target.closest('.gx-reader')) return;   // 阅读器里用原生滚动和点击分区，不接拖拽手势
    if (ev.button > 0 || ev.target.closest('button, a, input, video, .sp-gal-viewer-bar')) return;   // 视频上的拖动是拖进度条
    pointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
    if (pointers.size === 2) {
      const [a, b] = [...pointers.values()];
      viewerFrame.style.transform = '';
      viewer.style.removeProperty('--gal-dim');
      drag = { pinch0: Math.hypot(a.x - b.x, a.y - b.y) || 1, s0: zoom.s, cx: (a.x + b.x) / 2, cy: (a.y + b.y) / 2, moved: true };
      return;
    }
    drag = { x0: ev.clientX, y0: ev.clientY, t0: performance.now(), axis: '', dx: 0, dy: 0, zx: zoom.x, zy: zoom.y, moved: false };
  });
  viewer.addEventListener('pointermove', (ev) => {
    if (!drag || !pointers.has(ev.pointerId)) return;
    pointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
    if (drag.pinch0) {
      if (pointers.size < 2) return;
      const [a, b] = [...pointers.values()];
      zoomAt(drag.cx, drag.cy, drag.s0 * (Math.hypot(a.x - b.x, a.y - b.y) / drag.pinch0));
      return;
    }
    const dx = ev.clientX - drag.x0;
    const dy = ev.clientY - drag.y0;
    if (!drag.moved && Math.hypot(dx, dy) > 6) {
      drag.moved = true;
      // 真拖起来才锁定指针：一按就锁的话，点在图上的点击会被当成点在空白处（双击放大反而关掉，上线实测踩过）
      try { viewer.setPointerCapture(ev.pointerId); } catch { /* 拿不到也照样跟 */ }
    }
    if (!drag.moved) return;
    if (zoom.s > 1) { zoom.x = drag.zx + dx; zoom.y = drag.zy + dy; applyZoom(); return; }
    if (!drag.axis) drag.axis = Math.abs(dx) >= Math.abs(dy) ? 'x' : 'y';
    drag.dx = dx;
    drag.dy = dy;
    if (drag.axis === 'x') setFrame(dx, 0);
    else setFrame(0, dy);
  });
  function endPointer(ev) {
    pointers.delete(ev.pointerId);
    if (!drag) return;
    if (drag.pinch0) {
      if (pointers.size === 0) { drag = null; if (zoom.s < 1.05) resetZoom(); }
      return;
    }
    const d = drag;
    drag = null;
    if (d.moved) suppressClick = true;
    if (!d.moved || zoom.s > 1) return;
    const dt = Math.max(1, performance.now() - d.t0);
    const w = viewer.clientWidth || 1;
    if (d.axis === 'x' && (Math.abs(d.dx) > w * 0.16 || Math.abs(d.dx) / dt > 0.5)) { void slideTo(d.dx < 0 ? 1 : -1, d.dx); return; }
    if (d.axis === 'y' && (d.dy > 110 || (d.dy > 30 && d.dy / dt > 0.6))) { closeViewer(); return; }
    settleFrame();
  }
  viewer.addEventListener('pointerup', endPointer);
  viewer.addEventListener('pointercancel', (ev) => { pointers.delete(ev.pointerId); drag = null; settleFrame(); });

  // 不动鼠标两秒半，按钮和说明条淡出、光标藏起来，只剩图；一动就回来（看图软件的做法）
  let idleTimer = 0;
  function wake() {
    viewer.classList.remove('is-idle');
    clearTimeout(idleTimer);
    idleTimer = setTimeout(() => {
      if (!viewer.hidden && !viewer.querySelector('.sp-gal-viewer-bar:hover')) viewer.classList.add('is-idle');
    }, 2500);
  }
  viewer.addEventListener('pointermove', (ev) => { if (ev.pointerType === 'mouse') wake(); });

  /** 这一点是不是落在图上（按坐标判断，不靠事件目标） */
  function onImage(ev) {
    const r = viewerImg.getBoundingClientRect();
    return ev.clientX >= r.left && ev.clientX <= r.right && ev.clientY >= r.top && ev.clientY <= r.bottom;
  }
  // 单击进出裸图；开着「双击收藏」时把单击推迟一拍，否则双击的第一下会先闪工具条
  let bareTimer = 0;
  viewer.addEventListener('click', (ev) => {
    if (suppressClick) { suppressClick = false; return; }
    if (ev.target.closest('button, a, video, .sp-gal-viewer-bar')) return;
    if (onImage(ev)) {
      const item = items[viewerIndex];
      if (prefs.dbl_fav && item?.kind === 'remote' && zoom.s === 1) {
        clearTimeout(bareTimer);
        bareTimer = setTimeout(() => { if (!viewer.hidden) viewer.classList.toggle('is-bare'); }, 280);
        return;
      }
      viewer.classList.toggle('is-bare');
      return;
    }
    if (zoom.s > 1) { resetZoom(); return; }
    closeViewer();
  });
  viewer.addEventListener('dblclick', (ev) => {
    if (ev.target.closest('video') || !onImage(ev)) return;
    ev.preventDefault();
    clearTimeout(bareTimer);
    const item = items[viewerIndex];
    // 双击收藏（PinPix）；设置里关掉「双击收藏」就是双击放大。我的图没有收藏，双击放大
    if (prefs.dbl_fav && item?.kind === 'remote' && zoom.s === 1) {
      heartBurst(ev.clientX, ev.clientY);
      if (!item.faved) void favItem(item);
      return;
    }
    if (zoom.s > 1) resetZoom();
    else zoomAt(ev.clientX, ev.clientY, 2.5);
  });
  // 触控板：捏合（浏览器报成带 ctrl 的滚轮）缩放；放大时两指拖是平移；没放大时两指左右划翻页
  let wheelX = 0;
  let wheelLock = 0;
  viewer.addEventListener('wheel', (ev) => {
    if (viewer.hidden || ev.target.closest('.sp-gal-viewer-bar')) return;
    // 阅读器：上下连续就原生滚动；左右连续把竖着滚变成横着走；单页 / 双页滚一下翻一页
    if (readingActive() && !ev.ctrlKey) {
      if (ev.target.closest('.gx-reader-bar, .gx-rset')) return;
      const m = rMode();
      if (m === 'scroll') return;
      ev.preventDefault();
      if (m === 'hlist') { readerTrack.scrollLeft += (Math.abs(ev.deltaY) > Math.abs(ev.deltaX) ? ev.deltaY : ev.deltaX) * (isRtlMode(m) ? -1 : 1); return; }
      if (performance.now() < wheelLock) return;
      const d = Math.abs(ev.deltaY) > Math.abs(ev.deltaX) ? ev.deltaY : ev.deltaX;
      if (Math.abs(d) < 25) return;
      wheelLock = performance.now() + 350;
      void slideTo(d > 0 ? 1 : -1);
      return;
    }
    ev.preventDefault();
    if (ev.ctrlKey) {
      zoomAt(ev.clientX, ev.clientY, zoom.s * Math.exp(-ev.deltaY / 100));
      if (zoom.s < 1.02) resetZoom();
      return;
    }
    if (zoom.s > 1) { zoom.x -= ev.deltaX; zoom.y -= ev.deltaY; applyZoom(); return; }
    // 往下滚：升起相似作品；往上滚：收回去（PinPix 作品页往下就是相关推荐）
    if (Math.abs(ev.deltaY) > Math.abs(ev.deltaX) && Math.abs(ev.deltaY) > 30 && performance.now() > wheelLock) {
      wheelLock = performance.now() + 400;
      void toggleRelated(ev.deltaY > 0);
      return;
    }
    if (performance.now() < wheelLock) return;
    wheelX += ev.deltaX;
    if (Math.abs(wheelX) > 70) {
      const dir = wheelX > 0 ? 1 : -1;
      wheelX = 0;
      wheelLock = performance.now() + 420;
      void slideTo(dir);
    }
  }, { passive: false });

  // —— 预先载入：前后几张的原图先拿，翻过去就是现成的 ——
  const warmed = new Set();
  function warm(url) {
    if (!url || warmed.has(url)) return;
    if (warmed.size > 160) warmed.clear();
    warmed.add(url);
    const img = new Image();
    img.referrerPolicy = 'no-referrer';
    img.decoding = 'async';
    img.src = url;
  }
  /** 一件作品的每一页：pixiv 多图作品有好几页，其余就一页 */
  function pagesOf(item) {
    if (item?.kind === 'remote' && item.ugoira) return [{ src: item.src, full: item.src, anim: item.ugoira }];
    if (item?.kind === 'remote' && Array.isArray(item.page_full) && item.page_full.length > 1) {
      return item.page_full.map((full, i) => ({ src: item.page_src?.[i] || full, reg: item.page_reg?.[i] || full, full, thumb: item.page_thumb?.[i] || item.page_src?.[i] || full }));
    }
    const full = item?.full || item?.src || '';
    return [{ src: item?.thumb || item?.src || '', reg: item?.regular || full, full }];
  }
  function prefetchAround() {
    const item = items[viewerIndex];
    const pages = pagesOf(item);
    // 预取只取 1200 那档：原图动辄几 MB，预取几张就把带宽和解码占满了
    if (viewerPage + 1 < pages.length) warm(pages[viewerPage + 1].reg);
    for (const k of [1, 2]) {
      const next = items[viewerIndex + k];
      if (next && !next.video) { const p = pagesOf(next)[0]; warm(p.src); if (k === 1) warm(p.reg); }   // 视频不当图片预取
    }
    const prev = items[viewerIndex - 1];
    if (prev && !prev.video) warm(pagesOf(prev)[0].reg);
  }

  /** 网格里的视频：只取开头一小段、露第一帧，不自动播 */
  function tileVideo(src) {
    const v = el('video', { class: 'sp-wall-video', muted: true, playsinline: true, preload: 'metadata', draggable: 'false', tabindex: '-1' });
    v.muted = true;
    const done = () => v.classList.add('is-loaded');
    v.addEventListener('loadeddata', done, { once: true });
    v.addEventListener('error', done, { once: true });
    v.src = `${src}#t=0.1`;
    return v;
  }

  /** 网格里的图：先透明，载入完淡出来，不从灰块突然蹦出 */
  function tileImg(src, extra = {}) {
    const img = el('img', { alt: '', loading: 'lazy', decoding: 'async', draggable: 'false', ...extra });
    const done = () => img.classList.add('is-loaded');
    img.addEventListener('load', done, { once: true });
    img.addEventListener('error', done, { once: true });
    img.src = src;
    return img;
  }

  // —— 打开和关上：图从格子里放大到全屏，关上时缩回原来那一格（View Transitions）——
  function heroOf(idx) { return tiles[idx]?.querySelector('img') || null; }
  function morph(update, hero) {
    if (typeof document.startViewTransition !== 'function' || reduceMotion() || !hero) { update(); return; }
    try {
      const vt = document.startViewTransition(update);
      vt.finished.catch(() => {}).finally(() => {
        hero.style.viewTransitionName = '';
        viewerImg.style.viewTransitionName = '';
      });
    } catch {
      update();
    }
  }

  function markInUse(item) {
    if (item.kind === 'wall') return item.src === currentSrc;
    if (item.kind === 'atelier' || item.kind === 'render') return false;   // 挂上以后服务端壁纸是一份拷贝，认不出是哪张；按钮不显示「已是背景」
    if (!isServerSrc(currentSrc) || !drawings.length) return false;
    const latest = drawings.reduce((a, b) => {
      if (!a) return b;
      if (!b.mounted_at) return a;
      if (!a.mounted_at) return b;
      return a.mounted_at >= b.mounted_at ? a : b;
    }, null);
    return Boolean(latest && latest.id === item.id && latest.mounted_at);
  }

  function shownCats() {
    return trashed.size ? [...cats, { id: TRASH_CAT, label: `已删除 ${trashed.size}` }] : cats;
  }

  const SOURCES = [['mine', '我的图'], ['pixiv', 'pixiv'], ['pinterest', '拼趣']];
  // 顺序照 PinPix：推荐 关注 排行 动图 R18 漫画，再加我的收藏；R18 只在设置里打开「显示敏感作品」后出现
  const PIXIV_CATS = [['recommended', '推荐'], ['follow', '关注'], ['ranking', '排行'], ['ugoira', '动图'], ['r18', 'R18'], ['manga', '漫画'], ['bookmarks', '收藏']];

  function remoteCats() {
    if (source === 'pixiv') {
      return PIXIV_CATS.filter(([id]) => id !== 'r18' || prefs.show_sensitive).map(([id, label]) => ({ id, label }));
    }
    return [{ id: 'home', label: '推荐' }, ...pinBoards.map((b) => ({ id: `board:${b.id}`, label: b.name || '画板' }))];
  }

  function switchSource(next) {
    if (next === source) return;
    source = next;
    bump();
    filterOpen = false;
    renderFilter();
    closeViewer();
    renderCats();
    void renderGrid();
    wrap.scrollTop = 0;
  }

  /** 搜索：点放大镜，分类条换成输入框（PinPix 的搜索是单独一页，这里就地展开） */
  function searchField() {
    const input = el('input', {
      type: 'search',
      class: 'sp-gal-search',
      placeholder: source === 'pixiv' ? '搜 pixiv 的作品、标签' : '搜拼趣',
      value: remoteQ[source] || '',
      'aria-label': '搜索',
      enterkeyhint: 'search',
      autocomplete: 'off',
    });
    input.addEventListener('keydown', (ev) => {
      ev.stopPropagation();   // 打字时左右键、数字键不切页
      if (ev.key === 'Enter') {
        const q = input.value.trim();
        if (!q) return;
        remoteQ[source] = q;
        remoteCat[source] = 'search';
        searching = false;
        renderCats();
        void renderGrid();
        wrap.scrollTop = 0;
      } else if (ev.key === 'Escape') {
        searching = false;
        renderCats();
      }
    });
    setTimeout(() => input.focus(), 0);
    return input;
  }

  function renderCats() {
    if (activeCat === TRASH_CAT && !trashed.size) activeCat = cats.find((c) => c.id !== DRAW_CAT)?.id || cats[0]?.id;
    const srcBtns = SOURCES.map(([id, label]) => el('button', {
      type: 'button',
      class: `sp-chip-btn sp-gal-src${source === id ? ' is-active' : ''}`,
      'aria-pressed': String(source === id),
      onclick: () => switchSource(id),
    }, label));
    srcBar.replaceChildren(...srcBtns);
    renderSub();
    const sep = null;
    if (root) root.dataset.source = source;   // 远程来源时左下角「换回默认」「迁相册」藏起来
    searchBtn.hidden = false;   // 我的图也能 / 搜（ Spotlight）；以前 mine 把搜索胶囊藏掉
    if (source !== 'mine' && searching) {
      catBar.replaceChildren(searchField(),
        source === 'pixiv' ? el('button', {
          type: 'button', class: `sp-chip-btn${filterOpen ? ' is-active' : ''}`,
          onclick: (ev) => { ev.stopPropagation(); filterOpen = !filterOpen; renderFilter(); renderCats(); },
        }, '筛选') : '',
        el('button', {
          type: 'button', class: 'sp-chip-btn', onclick: () => { searching = false; filterOpen = false; renderFilter(); renderCats(); },
        }, '取消'));
      return;
    }
    if (source !== 'mine') {
      const relatedTab = String(remoteCat[source]).startsWith('related:')
        ? [el('button', { type: 'button', role: 'tab', class: 'sp-chip-btn is-active', 'aria-selected': 'true' }, `相似：${relatedTitle.slice(0, 12)}`)]
        : [];
      const searchTab = remoteCat[source] === 'search' && remoteQ[source]
        ? [el('button', { type: 'button', role: 'tab', class: 'sp-chip-btn is-active', 'aria-selected': 'true',
          onclick: (ev) => { ev.stopPropagation(); openSpot(); } }, `「${remoteQ[source]}」`)]
        : [];
      catBar.replaceChildren(...relatedTab, ...searchTab, ...remoteCats().map((c) => el('button', {
        type: 'button',
        role: 'tab',
        class: `sp-chip-btn${remoteCat[source] === c.id ? ' is-active' : ''}`,
        'aria-selected': String(remoteCat[source] === c.id),
        onclick: () => {
          remoteCat[source] = c.id;
          closeViewer();
          renderCats(); centerActiveCat();
          void renderGrid();
          wrap.scrollTop = 0;
        },
      }, c.label)));
      return;
    }
    const mineFilter = mineQ
      ? [el('button', {
        type: 'button', role: 'tab', class: 'sp-chip-btn is-active', 'aria-selected': 'true',
        onclick: (ev) => { ev.stopPropagation(); openSpot(); },
      }, `「${mineQ}」`),
      el('button', {
        type: 'button', class: 'sp-chip-btn',
        onclick: () => { mineQ = ''; renderCats(); void renderGrid(); },
      }, '清除筛选')]
      : [];
    catBar.replaceChildren(...mineFilter, ...shownCats().map((c) => el('button', {
      type: 'button',
      role: 'tab',
      class: `sp-chip-btn${activeCat === c.id ? ' is-active' : ''}`,
      'aria-selected': String(activeCat === c.id),
      onclick: () => {
        activeCat = c.id;
        closeViewer();
        renderCats(); centerActiveCat();
        void renderGrid();
        wrap.scrollTop = 0;
      },
    }, c.label)));
  }
  function centerActiveCat() {
    const a = live && catBar.scrollWidth > catBar.clientWidth ? catBar.querySelector('.is-active') : null;
    if (!a) return;
    const br = catBar.getBoundingClientRect(), ar = a.getBoundingClientRect();
    if (br.width && ar.width) catBar.scrollLeft = Math.max(0, Math.min(catBar.scrollLeft + ar.left - br.left - (br.width - ar.width) / 2, catBar.scrollWidth - catBar.clientWidth));
  }

  async function ensureDrawings() {
    if (drawingsLoaded) return;
    drawingsLoaded = true;
    drawingsError = '';
    try {
      const out = await api('/api/nijika/drawings?limit=30');
      drawings = Array.isArray(out?.drawings) ? out.drawings : [];
    } catch (err) {
      drawings = [];
      drawingsError = err?.message || '读不到生成画作';
    }
  }

  let atelierImages = [];
  let atelierError = '';
  async function loadAtelier() {
    // 每次进这一类都重取：画桌刚画完的要马上看得到
    atelierError = '';
    try {
      const out = await api('/api/atelier/results?limit=300');
      atelierImages = Array.isArray(out?.images) ? out.images : [];
    } catch (err) {
      atelierImages = [];
      atelierError = err?.message || '读不到画桌的图';
    }
  }
  const atelierItem = (im) => ({
    kind: 'atelier',
    id: im.id,
    src: im.url,
    thumb: im.thumb_url,
    name: String(im.title || '画桌').slice(0, 40),
    w: im.width,
    h: im.height,
    workId: im.work_id,
    versionId: im.version_id,
  });

  let renders = [];
  let rendersError = '';
  async function loadRenders() {
    // 每次进这一类都重取：刚跑完的要马上看得到
    rendersError = '';
    try {
      const out = await api('/api/compute/outputs');
      renders = (Array.isArray(out?.files) ? out.files : []).filter((f) => f.kind === 'image' || f.kind === 'video');
    } catch (err) {
      renders = [];
      rendersError = err?.message || '读不到 Colab 跑出来的东西';
    }
  }
  const renderItem = (f) => ({
    kind: 'render',
    id: `${f.run}/${f.name}`,
    src: f.url,
    video: f.kind === 'video',
    name: String(f.name || '').replace(/\.[A-Za-z0-9]+$/, '').slice(0, 40),
    file: f.name,
    w: f.width || 0,
    h: f.height || 0,
    bytes: f.bytes || 0,
    at: f.at || '',
  });

  const drawItem = (d) => ({
    kind: 'draw',
    id: d.id,
    src: d.url,
    name: String(d.note || d.prompt || `画作 ${d.id}`).slice(0, 40),
    mounted: Boolean(d.mounted_at),
  });
  const wallItem = (w) => ({
    kind: 'wall',
    src: galleryUrls.get(w.id) || w.src,
    // 网格只要小图：相册那边缩到 600 宽再给，服务器也存一份（问题 #98，原来网格也取原图，单张 0.6–1 秒）
    thumb: galleryUrls.has(w.id) ? `${galleryUrls.get(w.id)}?w=600` : w.src,
    localKey: w.id,
    localSrc: w.src,
    name: shortName(w),
  });

  function buildItems() {
    const matchMine = (it) => {
      if (!mineQ) return true;
      const q = mineQ.toLowerCase();
      return String(it.name || '').toLowerCase().includes(q)
        || String(it.localKey || '').toLowerCase().includes(q);
    };
    if (activeCat === TRASH_CAT) {
      items = [...drawings.map(drawItem), ...all.map(wallItem)].filter((it) => trashed.has(trashKey(it))).filter(matchMine);
      return;
    }
    if (activeCat === RENDER_CAT) {
      items = renders.map(renderItem).filter(matchMine);
      return;
    }
    if (activeCat === DRAW_CAT) {
      items = drawings.map(drawItem).filter((it) => !trashed.has(trashKey(it))).filter(matchMine);
      return;
    }
    if (activeCat === ATELIER_CAT) {
      items = atelierImages.map(atelierItem).filter(matchMine);
      return;
    }
    // 按壁纸 id 认删没删：同一张挂在两个分类下，删一处两处都不见
    items = all
      .filter((w) => w.cat === activeCat || w.mcat === activeCat)
      .map(wallItem)
      .filter((it) => !trashed.has(trashKey(it)))
      .filter(matchMine);
  }

  async function refreshTrash() {
    try {
      const out = await api('/api/gallery/trash');
      trashed.clear();
      for (const it of (out?.items || [])) if (it?.kind && it?.key) trashed.add(`${it.kind}:${it.key}`);
    } catch { /* 读不到就当没删过，照常显示 */ }
  }

  async function setTrashed(item, on) {
    const key = trashKey(item);
    const [kind, k] = [key.slice(0, key.indexOf(':')), key.slice(key.indexOf(':') + 1)];
    await api('/api/gallery/trash', {
      method: on ? 'POST' : 'DELETE',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ kind, key: k }),
    });
    if (on) trashed.add(key); else trashed.delete(key);
  }

  /** 鉴赏里删掉（或在「已删除」里恢复）当前这张：从这一类拿掉，停在下一张；这一类空了就回网格。 */
  async function toggleTrashCurrent() {
    const item = items[viewerIndex];
    if (!item || deleting || item.kind === 'render') return;
    const restoring = activeCat === TRASH_CAT;
    deleting = true;
    syncViewer();
    try {
      await setTrashed(item, !restoring);
      const at = viewerIndex;
      const wasCat = activeCat;
      renderCats();
      await renderGrid();
      // 这一类空了，或「已删除」恢复完、分类跟着没了：回网格，不接着看别的分类的图
      if (!items.length || activeCat !== wasCat) closeViewer();
      else { viewerIndex = Math.min(at, items.length - 1); }
      if (restoring) {
        toast('已恢复');
      } else {
        toast('已删除', 'ok', {
          action: {
            label: '撤销',
            run: () => {
              void (async () => {
                try {
                  await setTrashed(item, false);
                  renderCats();
                  await renderGrid();
                  syncViewer();
                } catch (err) { toast(err?.message || '没撤销成', 'error'); }
              })();
            },
          },
        });
      }
    } catch (err) {
      toast(err?.message || (restoring ? '没恢复成' : '没删成'), 'error');
    } finally {
      deleting = false;
      if (!viewer.hidden) syncViewer();
    }
  }

  async function refreshGalleryIndex() {
    try {
      const st = await api('/api/connect/gphotos');
      photosConnected = Boolean(st?.connected);
      migrateBtn.hidden = !photosConnected;
      migrateBtn.textContent = st?.walls_migrated
        ? `继续迁相册（已 ${st.walls_migrated}）`
        : '迁到谷歌相册';
    } catch {
      photosConnected = false;
      migrateBtn.hidden = true;
    }
    try {
      const out = await api('/api/gallery/media?kind=wall&limit=500');
      galleryUrls.clear();
      for (const it of (out?.items || [])) {
        if (it.local_key && it.photos_media_id) galleryUrls.set(it.local_key, it.url);
      }
    } catch { /* 没连或表空都行 */ }
  }

  async function migrateWalls() {
    if (!photosConnected || migrateBusy) return;
    migrateBusy = true;
    migrateBtn.disabled = true;
    migrateBtn.textContent = '正在迁…';
    const pending = all.filter((w) => w?.id && w?.src && !galleryUrls.has(w.id));
    let done = 0;
    let failed = 0;
    try {
      for (let i = 0; i < pending.length; i += 10) {
        const chunk = pending.slice(i, i + 10).map((w) => ({
          id: w.id, src: w.src, cat: w.cat || '', name: shortName(w),
        }));
        const out = await api('/api/gallery/migrate', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ items: chunk }),
        });
        let sampleErr = '';
        for (const r of (out?.results || [])) {
          if (r.ok) {
            done += 1;
            if (r.url && r.local_key) galleryUrls.set(r.local_key, r.url);
            else if (r.id && r.local_key) galleryUrls.set(r.local_key, `/api/gallery/media/${r.id}/image`);
          } else {
            failed += 1;
            if (!sampleErr && r.error) sampleErr = String(r.error);
          }
        }
        migrateBtn.textContent = `正在迁… ${galleryUrls.size}/${all.length}`;
        if (failed && !done && sampleErr) {
          toast(`没迁成：${sampleErr}`);
          break;
        }
      }
      if (!(failed && !done)) {
        toast(failed ? `迁了 ${done} 张，${failed} 张没成` : `已迁 ${done || galleryUrls.size} 张到谷歌相册`);
      }
      await refreshGalleryIndex();
      await renderGrid();
    } catch (err) {
      toast(err?.message || '没迁成');
    } finally {
      migrateBusy = false;
      migrateBtn.disabled = false;
      await refreshGalleryIndex();
    }
  }
  migrateBtn.addEventListener('click', () => { void migrateWalls(); });

  function remoteItem(it) {
    return { kind: 'remote', source: it.source, id: String(it.id), src: it.src, full: it.full || it.src,
      w: Number(it.w) || 0, h: Number(it.h) || 0, name: it.name || '', author: it.author || '',
      pages: Number(it.pages) || 1, faved: Boolean(it.faved), link: it.link || '',
      page_src: Array.isArray(it.page_src) ? it.page_src : [], page_full: Array.isArray(it.page_full) ? it.page_full : [],
      regular: it.regular || '', page_reg: Array.isArray(it.page_reg) ? it.page_reg : [],
      page_thumb: Array.isArray(it.page_thumb) ? it.page_thumb : [],
      ai: Boolean(it.ai), sensitive: Boolean(it.sensitive), type: it.type || '', author_id: String(it.author_id || ''),
      tags: Array.isArray(it.tags) ? it.tags : [], ugoira: it.ugoira || '' };
  }

  function remoteTile(item, idx) {
    const ratio = tileRatio(item);
    return el('button', {
      type: 'button', class: `sp-wall-card${item.faved && prefs.badge_saved ? ' is-faved' : ''}`, role: 'listitem',
      'aria-label': [item.name, item.author].filter(Boolean).join(' · ') || `图片 ${idx + 1}`,
      style: `aspect-ratio: 1000 / ${Math.round(ratio * 1000)}`,
      'data-ratio': String(ratio),
      'data-idx': String(idx),
      onclick: () => openViewer(idx),
      // 悬停就先拆包：进视野或点开时更快开播（用户要「动图即动」）
      onpointerenter: item.ugoira ? () => { loadUgoira(item); } : null,
    },
      tileImg(item.src, { referrerpolicy: 'no-referrer' }),
      item.ugoira ? el('span', { class: 'sp-wall-badge is-anim' }, '动图') : null,
      item.pages > 1 ? el('span', { class: 'sp-wall-badge is-pages num' }, spIcon('image'), `1/${item.pages}`) : null,
      item.ai && prefs.badge_ai ? el('span', { class: 'sp-wall-badge is-ai num' }, 'AI') : null,
    );
  }

  async function loadSourceStatus() {
    try { sourceStatus = await api('/api/gallery/sources') || {}; } catch { sourceStatus = {}; }
  }

  async function ensureBoards() {
    if (pinBoardsLoaded) return;
    pinBoardsLoaded = true;
    try {
      const out = await api('/api/gallery/feed?source=pinterest&feed=boards');
      pinBoards = Array.isArray(out?.boards) ? out.boards : [];
      renderCats();
    } catch { pinBoards = []; }
  }

  function feedUrl(nxt = '') {
    const cat = remoteCat[source];
    const feed = cat.startsWith('board:') ? 'board' : (cat.startsWith('related:') ? 'related' : cat);
    const qs = new URLSearchParams({ source, feed });
    if (cat.startsWith('board:')) qs.set('board', cat.slice(6));
    if (cat.startsWith('related:')) qs.set('id', cat.slice(8));
    if (source === 'pixiv' && (cat === 'ranking' || cat === 'r18')) qs.set('mode', subMode[cat]);
    if (source === 'pixiv' && !nxt && ['recommended', 'manga', 'ugoira'].includes(feed) && viewedIds.length) qs.set('viewed', viewedIds.join(','));
    if (source === 'pixiv' && !nxt && feed === 'related' && viewedIds.length) qs.set('viewed', viewedIds.join(','));
    if (cat === 'search') {
      qs.set('q', remoteQ[source]);
      if (source === 'pixiv') for (const [k, v] of Object.entries(searchOpts)) if (v) qs.set(k, v);
    }
    if (nxt) qs.set('next', nxt);
    return `/api/gallery/feed?${qs}`;
  }

  async function loadRemote({ more = false } = {}) {
    // 接着翻页时正在载入就不重复要；换分类、换来源是新的一份，旧的那次作废（gen 变了它回来也不往上贴）。
    // 原来换分类时上一类的下一页还没回来就直接跳过，旧的翻页游标还会被拿去要新分类，回 502、页面空着（2026-11-16 实测）。
    if (more && (remoteLoading || !remoteNext)) return;
    const gen = more ? remoteGen : ++remoteGen;
    remoteLoading = true;
    if (!more) {
      items = []; tiles = []; remoteNext = ''; remoteError = '';
      layoutCols = 0; layoutGrid();
      emptyNote.hidden = true;
    }
    foot.classList.add('is-busy');
    countNote.textContent = '正在载入…';
    try {
      const out = await api(feedUrl(more ? remoteNext : ''));
      if (gen !== remoteGen) return;
      const fresh = (out?.items || []).map(remoteItem)
        .filter((it) => !items.some((x) => x.id === it.id))
        .filter((it) => (!prefs.hide_ai || !it.ai) && (prefs.show_sensitive || remoteCat[source] === 'r18' || !it.sensitive))
        .filter((it) => !isMuted(it));
      const start = items.length;
      items = items.concat(fresh);
      const added = fresh.map((it, k) => remoteTile(it, start + k));
      tiles = tiles.concat(added);
      remoteNext = String(out?.next || '');
      appendTiles(added);
    } catch (err) {
      if (gen !== remoteGen) return;
      remoteError = err?.message || '没载入成';
      if (!more) { emptyNote.hidden = false; emptyNote.textContent = remoteError; }
      else toast(remoteError, 'error');
    } finally {
      if (gen === remoteGen) {
        remoteLoading = false;
        foot.classList.remove('is-busy');
        if (!remoteError && !items.length) { emptyNote.hidden = false; emptyNote.textContent = remoteCat[source] === 'search' ? '没搜到' : '这里还没有图'; }
        // 筛掉的多、没铺满，就接着要下一页
        if (remoteNext && !remoteError) recheckMore();
      }
    }
  }

  async function renderGrid() {
    if (source !== 'mine') {
      if (!sourceStatus[source]) await loadSourceStatus();
      const st = sourceStatus[source];
      if (!st?.connected) {
        ++remoteGen;
        items = []; tiles = []; layoutCols = 0; layoutGrid();
        countNote.textContent = source === 'pixiv' ? 'pixiv 还没接上' : '拼趣还没接上';
        emptyNote.hidden = false;
        emptyNote.textContent = `${source === 'pixiv' ? 'pixiv' : '拼趣'}还没接上：在手机上打开 PinPix → 设置 → 「同步到箱庭」。`;
        return;
      }
      if (source === 'pinterest') void ensureBoards();
      await loadRemote();
      return;
    }
    if (activeCat === DRAW_CAT || activeCat === TRASH_CAT) await ensureDrawings();
    if (activeCat === ATELIER_CAT) await loadAtelier();
    if (activeCat === RENDER_CAT) await loadRenders();
    buildItems();
    const nWall = all.length;
    if (activeCat === DRAW_CAT) {
      countNote.textContent = drawingsError
        ? drawingsError
        : (items.length ? `生成画作 ${items.length} 张` : '暂无生成画作');
      emptyNote.hidden = items.length > 0 || Boolean(drawingsError);
      emptyNote.textContent = drawingsError || '还没有画作，在对话里说想看什么画面就能生成。';
    } else if (activeCat === ATELIER_CAT) {
      countNote.textContent = atelierError || (items.length ? `画桌画的 ${items.length} 张` : '画桌还没画过');
      emptyNote.hidden = items.length > 0 || Boolean(atelierError);
      emptyNote.textContent = atelierError || '画桌还没画过。去顶栏的「画桌」画一张。';
    } else if (activeCat === RENDER_CAT) {
      const nVideo = items.filter((it) => it.video).length;
      const parts = [nVideo ? `${nVideo} 段视频` : '', items.length - nVideo ? `${items.length - nVideo} 张图` : ''].filter(Boolean);
      countNote.textContent = rendersError || (items.length ? `Colab 跑出来的 ${parts.join('、')}` : 'Colab 还没跑出过东西');
      emptyNote.hidden = items.length > 0 || Boolean(rendersError);
      emptyNote.textContent = rendersError || 'Colab 还没跑出过东西。让她跑一条工作流，结果会出现在这里。';
    } else if (activeCat === TRASH_CAT) {
      countNote.textContent = `删掉的 ${items.length} 张 · 点开可以恢复`;
      emptyNote.hidden = items.length > 0;
      emptyNote.textContent = '没有删掉的图';
    } else {
      countNote.textContent = `这一类 ${items.length} 张 · 一共 ${nWall - [...trashed].filter((k) => k.startsWith('wall:')).length} 张`;
      emptyNote.hidden = items.length > 0;
      emptyNote.textContent = '这一类暂时没有图';
    }
    tiles = items.map((item, idx) => {
      const inUse = markInUse(item);
      const ratio = tileRatio(item);
      const baseLabel = item.name || (item.video ? `视频 ${idx + 1}` : `图片 ${idx + 1}`);
      return el('button', {
        type: 'button', class: `sp-wall-card${inUse ? ' is-active' : ''}`, role: 'listitem',
        'aria-label': inUse ? `${baseLabel}（在用壁纸）` : baseLabel,
        style: `aspect-ratio: 1000 / ${Math.round(ratio * 1000)}`,
        'data-ratio': String(ratio),
        'data-idx': String(idx),
        onclick: () => openViewer(idx),
      },
        item.video ? tileVideo(item.src) : tileImg(item.thumb || item.src),
        item.video ? el('span', { class: 'sp-wall-badge is-anim' }, '视频') : null,
        inUse ? el('span', { class: 'sp-wall-badge' }, '在用') : null,
      );
    });
    layoutCols = 0;
    layoutGrid();
  }

  // 瀑布流（照 PinPix / Pinterest）：按顺序把每张放进当前最矮的那一列，阅读顺序是一行一行往下走。
  // 壁纸库的图全是 3:2 横图，按原比例排出来就是整齐的方格；图块按名字稳定地取几种高矮裁切，点开看全图。
  function columnCount() {
    if (prefs.columns >= 2) return prefs.columns;
    const w = wrap.clientWidth || window.innerWidth || 1200;
    return Math.max(3, Math.min(8, Math.round(w / 240)));
  }

  function layoutGrid(force = true) {
    const n = columnCount();
    if (!force && n === layoutCols) return;
    layoutCols = n;
    tileWatch?.disconnect();
    colEls = Array.from({ length: n }, () => el('div', { class: 'sp-wall-col' }));
    colHeights = new Array(n).fill(0);
    grid.style.setProperty('--gal-cols', String(n));
    grid.replaceChildren(...colEls);
    appendTiles(tiles);
  }

  /** 往当前最矮的那一列追加（滚到底接着载入下一页时用，已排好的不动）。 */
  function appendTiles(list) {
    if (tileWatch) for (const t of list) tileWatch.observe(t);
    if (!colEls.length) { layoutCols = 0; layoutGrid(); return; }
    for (const tile of list) {
      let k = 0;
      for (let i = 1; i < colEls.length; i += 1) if (colHeights[i] < colHeights[k] - 0.001) k = i;
      colEls[k].append(tile);
      colHeights[k] += Number(tile.dataset.ratio) || 1;
    }
  }

  // 往下滚时收起箱庭顶栏、分类胶囊贴到最上；往上滚一点就回来（看图 App 的做法，不是网页那条一直钉着的导航）
  let lastScroll = 0;
  wrap.addEventListener('scroll', () => {
    const y = wrap.scrollTop;
    const sr = spaceRoot();
    const was = sr?.classList.contains('is-gal-scrolled');
    if (y > 120 && y > lastScroll + 4) { if (!was) sr?.classList.add('is-gal-scrolled'); }
    else if (y < lastScroll - 6 || y < 60) { if (was) sr?.classList.remove('is-gal-scrolled'); }
    lastScroll = y;
  }, { passive: true });

  // 滚近底部时载入下一页：网格底下放一个看不见的标记，离视口还有两屏半时就要下一页，滚到底时已经排好了。
  // 原来在滚动事件里读 scrollHeight，每次都逼浏览器当场重排，实测一次 77ms（2026-11-16）。
  const wantMore = () => {
    if (source === 'mine' || !remoteNext || remoteLoading) return;
    void loadRemote({ more: true });
  };
  if (moreWatch) {
    moreWatch.observe(moreMark);
  } else {
    wrap.addEventListener('scroll', () => {
      if (wrap.scrollTop + wrap.clientHeight > wrap.scrollHeight - wrap.clientHeight * 2.5) wantMore();
    }, { passive: true });
  }

  function spaceRoot() {
    return document.querySelector('.hk-space-root');
  }

  function setViewing(on) {
    spaceRoot()?.classList.toggle('is-gal-viewing', Boolean(on));
  }

  /** peek：按住空格的预览，不进浏览器历史（松开就回去）；快速点一下空格才升成正常打开 */
  function openViewer(idx, { peek = false } = {}) {
    if (idx < 0 || idx >= items.length) return;
    // 说话栏开着时先收起：他自己点图 / 她操纵 next·open 都别叠在输入上（）
    try { window.dispatchEvent(new CustomEvent('hakoniwa:dismiss-speak-bar')); } catch { /* ignore */ }
    // 进阅读器的多图作品不做放大过渡（目标图不在同一处）
    const hero = isReadable(items[idx]) ? null : heroOf(idx);
    const show = () => {
      if (hero) hero.style.viewTransitionName = '';
      viewerImg.style.viewTransitionName = hero ? 'gal-hero' : '';
      viewerIndex = idx;
      viewerPage = 0;
      viewerImg.dataset.for = '';
      resetZoom();
      viewerFrame.style.transform = '';
      viewer.style.removeProperty('--gal-dim');
      viewer.hidden = false;
      viewer.classList.remove('is-bare');
      setViewing(true);
      bump();
      syncViewer();
      wake();
    };
    if (hero && hero.complete && hero.naturalWidth) hero.style.viewTransitionName = 'gal-hero';
    morph(show, hero && hero.style.viewTransitionName ? hero : null);
    if (!peek) pushViewerHistory();
  }

  function pushViewerHistory() {
    if (!viewerPushed) {
      try {
        history.pushState({ ...(history.state || {}), hkGalView: 1 }, '');
        viewerPushed = true;
      } catch { /* 记不了历史：×、Esc、点空白照样能关 */ }
    }
    useBtn.focus({ preventScroll: true });
  }

  /** fromPop：浏览器已经退了那一格（或地址换了页），这里只收起来，不再动历史。 */
  function closeViewer({ fromPop = false } = {}) {
    if (viewer.hidden) return;
    const lastTile = tiles[viewerIndex];
    stopUgoira(viewerImg);
    stopVideo();
    toggleRelated(false);
    clearReader();
    if (viewerIndex >= 0) setSel(viewerIndex, { scroll: false });   // 回网格时选框停在刚看的那张，方向键接着走
    toggleInfo(false);
    bump();
    const hero = lastTile?.querySelector('img') || null;
    // 在鉴赏里翻过几张：先让网格停到最后看的那张，缩回去的时候它就在眼前
    lastTile?.scrollIntoView?.({ block: 'nearest' });
    const canMorph = Boolean(hero && hero.complete && hero.naturalWidth && zoom.s === 1 && !viewer.classList.contains('is-reading'));
    const hide = () => {
      viewerImg.style.viewTransitionName = '';
      if (canMorph) hero.style.viewTransitionName = 'gal-hero';
      viewerIndex = -1;
      viewer.hidden = true;
      viewer.classList.remove('is-zoomed');
      viewerFrame.style.transform = '';
      viewer.style.removeProperty('--gal-dim');
      setViewing(false);
    };
    if (canMorph) viewerImg.style.viewTransitionName = 'gal-hero';
    morph(hide, canMorph ? hero : null);
    resetZoom();
    if (viewerPushed) {
      viewerPushed = false;
      if (!fromPop) {
        ignorePop = true;
        try { history.back(); } catch { ignorePop = false; }
      }
    }
  }

  const onPop = () => {
    if (ignorePop) { ignorePop = false; return; }
    if (!viewer.hidden && viewerPushed) closeViewer({ fromPop: true });
  };
  window.addEventListener('popstate', onPop);
  // 鉴赏开着时按数字键、点顶栏换了页：只收起，多出来的那格历史留着无害
  const onHash = () => { if (!viewer.hidden) { viewerPushed = false; closeViewer({ fromPop: true }); } };
  window.addEventListener('hashchange', onHash);

  // ================= 阅读器（照 JHenTai 的 ReadSetting）=================
  // 多图作品不再一张张翻：上下连续 / 左右连续 / 单页左→右 / 单页右→左 / 双页（封面单独）/ 双页右→左；
  // 页间距、阅读区宽度、底部缩略图条和跳页滑杆、自动翻页（A）、点左右三分之一翻页、读完接下一件。
  let rItem = null;
  let rPages = [];
  let rPage = 0;
  let rImgs = [];
  let rObs = null;
  let thumbObs = null;
  let autoTimer = 0;
  const rMode = () => prefs.reader_mode || 'hlist';
  const isListMode = (m) => m === 'scroll' || m === 'hlist';
  const isDoubleMode = (m) => m === 'double' || m === 'double_rtl';
  const isRtlMode = (m) => m === 'rtl' || m === 'double_rtl';
  const isReadable = (item) => item?.kind === 'remote' && pagesOf(item).length > 1;
  const readingActive = () => !viewer.hidden && Boolean(rItem) && !reader.hidden;

  /** 双页的分组：封面单独一页（JHenTai 默认），之后两两一组 */
  function spreads() {
    const n = rPages.length;
    const out = [];
    let i = 0;
    if (prefs.reader_first_alone !== false && n) { out.push([0]); i = 1; }
    for (; i < n; i += 2) out.push(i + 1 < n ? [i, i + 1] : [i]);
    return out;
  }
  function spreadOf(page) { return Math.max(0, spreads().findIndex((g) => g.includes(page))); }

  /** 这一页还没给地址就给上。几十页一打开就全设地址，浏览器当场要发几十个请求、每张到了又重排一次，
   *  三十页的作品点开要卡四百多毫秒（2026-11-16 实测）；现在只给快看到的那几页。 */
  function ensurePage(i) {
    const im = rImgs[i];
    const pg = rPages[i];
    if (!im || !pg || im.getAttribute('src')) return;
    im.src = pg.src || pg.full;
  }

  function upgradePage(i) {
    const im = rImgs[i];
    const pg = rPages[i];
    ensurePage(i);
    if (!im || !pg || im.dataset.full) return;
    im.dataset.full = '1';
    // 阅读器换 1200 那档就够看清（pixiv 网页版阅读也是这档）；原图三四千像素，几十页一起换会卡
    swapDecoded(im, pg.reg || pg.full, () => rImgs[i] === im);
  }

  function buildReader(item, keepPage = 0) {
    rItem = item;
    rPages = pagesOf(item);
    rPage = Math.min(Math.max(0, keepPage), rPages.length - 1);
    const m = rMode();
    reader.hidden = false;
    reader.dataset.for = `${item.source}:${item.id}`;
    reader.dataset.mode = m;
    reader.dataset.fit = prefs.reader_fit || 'width';
    reader.style.setProperty('--rgap', { none: '0px', small: '6px', large: '18px' }[prefs.reader_gap] || '6px');
    reader.style.setProperty('--rwidth', `${prefs.reader_width || 100}%`);
    readerBar.hidden = prefs.reader_thumbs === false;
    rImgs = rPages.map((pg, i) => {
      const im = el('img', { class: 'gx-rpage', alt: '', draggable: 'false', decoding: 'async', referrerpolicy: 'no-referrer', 'data-i': String(i) });
      // 还没载入的页先按作品比例占好位，跳页和页码才准；地址等快看到时再给（ensurePage）
      if (item.w && item.h) im.style.aspectRatio = `${item.w} / ${item.h}`;
      im.addEventListener('load', () => { im.style.aspectRatio = ''; }, { once: true });
      return im;
    });
    readerTrack.replaceChildren(...rImgs);
    readerTrack.scrollTop = 0;
    readerTrack.scrollLeft = 0;
    rObs?.disconnect();
    rObs = null;
    if (isListMode(m) && typeof IntersectionObserver === 'function') {
      // 连续模式：看得见的那页和下一页换原图（当前页按滚动位置算，见 readerTrack 的 scroll）
      rObs = new IntersectionObserver((entries) => {
        for (const e of entries) {
          const i = Number(e.target.dataset.i);
          if (e.isIntersecting) { upgradePage(i); upgradePage(i + 1); ensurePage(i + 2); }
        }
      }, { root: readerTrack, rootMargin: '600px' });
      rImgs.forEach((im) => rObs.observe(im));
    } else if (isListMode(m)) {
      rPages.forEach((_, i) => ensurePage(i));
    }
    // 缩略条也一样：滚到附近才给地址
    thumbObs?.disconnect();
    thumbObs = typeof IntersectionObserver === 'function' ? new IntersectionObserver((entries) => {
      for (const e of entries) {
        if (!e.isIntersecting) continue;
        const img = e.target.querySelector('img');
        if (img && !img.getAttribute('src')) img.src = img.dataset.src;
        thumbObs.unobserve(e.target);
      }
    }, { root: readerThumbs, rootMargin: '0px 480px' }) : null;
    readerThumbs.replaceChildren(...rPages.map((pg, i) => {
      const img = el('img', { alt: '', decoding: 'async', referrerpolicy: 'no-referrer', draggable: 'false', 'data-src': pg.thumb || pg.src || pg.full });
      if (!thumbObs) img.src = img.dataset.src;
      const b = el('button', {
        type: 'button', class: 'gx-rthumb', 'aria-label': `第 ${i + 1} 页`,
        onclick: (ev) => { ev.stopPropagation(); setReaderPage(i); },
      }, img);
      thumbObs?.observe(b);
      return b;
    }));
    readerSlider.max = String(rPages.length);
    renderPaged();
    setReaderPage(rPage, { scroll: isListMode(m) });
  }

  function clearReader() {
    stopAuto();
    rObs?.disconnect();
    rObs = null;
    thumbObs?.disconnect();
    thumbObs = null;
    rItem = null;
    rPages = [];
    rImgs = [];
    reader.hidden = true;
    reader.dataset.for = '';
    readerTrack.replaceChildren();
    readerThumbs.replaceChildren();
    readerSet.hidden = true;
    viewer.classList.remove('is-reading');
  }

  /** 单页 / 双页模式：只显示当前这一页（或这一组），后面一页先载入原图 */
  function renderPaged() {
    const m = rMode();
    if (isListMode(m)) { rImgs.forEach((im) => { im.hidden = false; }); return; }
    const show = isDoubleMode(m) ? (spreads()[spreadOf(rPage)] || [rPage]) : [rPage];
    rImgs.forEach((im, i) => { im.hidden = !show.includes(i); });
    show.forEach(upgradePage);
    const last = show[show.length - 1];
    upgradePage(last + 1);
    upgradePage(last + 2);
  }

  function setReaderPage(i, { scroll = true } = {}) {
    if (!rPages.length) return;
    const m = rMode();
    rPage = Math.min(Math.max(0, i), rPages.length - 1);
    viewerPage = rPage;
    if (isListMode(m)) {
      // 只滚阅读器自己，不用 scrollIntoView（它会连外面几层一起算，点开时一次两三百毫秒）；刚打开停在第一页就不用滚
      const im = rImgs[rPage];
      if (scroll && im && (rPage > 0 || readerTrack.scrollLeft || readerTrack.scrollTop)) {
        ensurePage(rPage);
        const a = im.getBoundingClientRect();
        const b = readerTrack.getBoundingClientRect();
        if (m === 'hlist') readerTrack.scrollLeft += a.left - b.left;
        else readerTrack.scrollTop += a.top - b.top;
      }
    } else {
      renderPaged();
    }
    const grp = isDoubleMode(m) ? (spreads()[spreadOf(rPage)] || [rPage]) : [rPage];
    viewerCount.hidden = false;
    viewerCount.textContent = grp.length > 1 ? `${grp[0] + 1}–${grp[1] + 1} / ${rPages.length}` : `${rPage + 1} / ${rPages.length}`;
    readerSlider.value = String(rPage + 1);
    [...readerThumbs.children].forEach((b, k) => b.classList.toggle('is-cur', grp.includes(k)));
    // 缩略条把当前页挪到中间：放到下一帧再量，不在点开那一下逼浏览器重排
    const want = rPage;
    requestAnimationFrame(() => {
      const t = readerThumbs.children[want];
      if (!t || rPage !== want || readerBar.hidden) return;
      const a = t.getBoundingClientRect();
      const b = readerThumbs.getBoundingClientRect();
      readerThumbs.scrollTo({ left: readerThumbs.scrollLeft + (a.left - b.left) - (b.width - a.width) / 2, behavior: 'smooth' });
    });
  }

  /** 在这一件里往前/往后翻；翻到头了返回 false，交给外面去上一件/下一件 */
  function readerStep(delta) {
    const m = rMode();
    if (isDoubleMode(m)) {
      const g = spreads();
      const at = spreadOf(rPage) + delta;
      if (at < 0 || at >= g.length) return false;
      setReaderPage(g[at][0]);
      return true;
    }
    const to = rPage + delta;
    if (to < 0 || to >= rPages.length) return false;
    setReaderPage(to);
    return true;
  }

  function stopAuto() {
    clearInterval(autoTimer);
    autoTimer = 0;
    autoBtn.classList.remove('is-on');
  }
  /** 自动翻页（JHenTai 的 autoMode）：每隔几秒翻一页，读完按设置接下一件或停下 */
  function toggleAuto() {
    if (autoTimer) { stopAuto(); toast('自动翻页已停'); return; }
    if (!readingActive()) return;
    const sec = Number(prefs.reader_auto) || 3;
    autoBtn.classList.add('is-on');
    autoTimer = setInterval(() => {
      if (!readingActive()) { stopAuto(); return; }
      if (!readerStep(1)) {
        if (prefs.reader_next) void slideTo(1);
        else stopAuto();
      }
    }, sec * 1000);
    toast(`自动翻页：每 ${sec} 秒一页，再按 A 停`);
  }

  /** 阅读设置：同一套选项既放在设置面板里，也能在阅读器里就地调（JHenTai 的阅读菜单） */
  function readerOptions() {
    const pick = (title, key, choices) => el('div', { class: 'sp-gal-sheet-row' }, el('span', {}, title), el('div', { class: 'sp-gal-sheet-chips' },
      ...choices.map(([v, label]) => el('button', {
        type: 'button', class: `sp-chip-btn${String(prefs[key]) === v ? ' is-active' : ''}`,
        onclick: (ev) => { ev.stopPropagation(); void setPref({ [key]: v }, { reload: false }).then(applyReaderPrefs); },
      }, label))));
    const flip = (label, key, note = '') => {
      const on = prefs[key] !== false && Boolean(prefs[key] ?? true);
      return el('button', {
        type: 'button', role: 'switch', 'aria-checked': String(on), class: `sp-gal-switch${on ? ' is-on' : ''}`,
        onclick: (ev) => { ev.stopPropagation(); void setPref({ [key]: !on }, { reload: false }).then(applyReaderPrefs); },
      }, el('span', { class: 'sp-gal-switch-label' }, label, note ? el('small', {}, note) : null), el('span', { class: 'sp-gal-switch-knob', 'aria-hidden': 'true' }));
    };
    return [
      pick('阅读方式', 'reader_mode', [['scroll', '上下连续'], ['hlist', '左右连续'], ['ltr', '单页 左→右'], ['rtl', '单页 右→左'], ['double', '双页'], ['double_rtl', '双页 右→左']]),
      pick('上下连续时', 'reader_fit', [['width', '适应宽度'], ['height', '一页一屏']]),
      pick('页间距', 'reader_gap', [['none', '无'], ['small', '小'], ['large', '大']]),
      pick('阅读区宽度', 'reader_width', [['100', '100%'], ['80', '80%'], ['60', '60%']]),
      pick('自动翻页间隔', 'reader_auto', [['2', '2 秒'], ['3', '3 秒'], ['5', '5 秒'], ['8', '8 秒']]),
      flip('底部缩略图条', 'reader_thumbs'),
      flip('双页时封面单独一页', 'reader_first_alone'),
      flip('读完自动接下一件', 'reader_next', '自动翻页读到最后一页时'),
    ];
  }
  function toggleReaderSet(force) {
    const open = force ?? readerSet.hidden;
    readerSet.hidden = !open;
    readerBtn.classList.toggle('is-on', open);
    if (open) readerSet.replaceChildren(el('h3', {}, '阅读设置'), ...readerOptions());
  }
  readerSet.addEventListener('click', (ev) => ev.stopPropagation());
  function applyReaderPrefs() {
    if (!readerSet.hidden) readerSet.replaceChildren(el('h3', {}, '阅读设置'), ...readerOptions());
    if (!sheet.hidden) renderSheet();
    if (rItem) buildReader(rItem, rPage);
  }

  // 阅读器里的点击：单页 / 双页时左三分之一上一页、右三分之一下一页（右→左时反过来），中间收起 / 露出按钮
  reader.addEventListener('click', (ev) => {
    if (ev.target.closest('.gx-reader-bar, .gx-rset')) return;
    ev.stopPropagation();
    if (suppressClick) { suppressClick = false; return; }
    if (!readerSet.hidden) { toggleReaderSet(false); return; }
    const m = rMode();
    const x = ev.clientX / (reader.clientWidth || 1);
    if (!isListMode(m) && (x < 0.3 || x > 0.7)) {
      const forward = x > 0.7 ? 1 : -1;
      void slideTo(isRtlMode(m) ? -forward : forward);
      return;
    }
    viewer.classList.toggle('is-bare');
  });
  reader.addEventListener('dblclick', (ev) => {
    if (!ev.target.classList.contains('gx-rpage')) return;
    ev.preventDefault();
    ev.stopPropagation();
    if (prefs.dbl_fav && rItem) { heartBurst(ev.clientX, ev.clientY); if (!rItem.faved) void favItem(rItem); }
  });
  readerSlider.addEventListener('input', () => setReaderPage(Number(readerSlider.value) - 1));
  readerSlider.addEventListener('pointerdown', (ev) => ev.stopPropagation());
  readerBar.addEventListener('pointerdown', (ev) => ev.stopPropagation());
  readerBar.addEventListener('click', (ev) => ev.stopPropagation());
  readerBar.addEventListener('wheel', (ev) => {
    // 缩略图条上竖着滚 = 横着走
    if (Math.abs(ev.deltaY) > Math.abs(ev.deltaX)) { readerThumbs.scrollLeft += ev.deltaY; ev.preventDefault(); }
    ev.stopPropagation();
  }, { passive: false });

  // 连续模式的当前页：屏幕上方 40% 那条线落在哪一页（长图也算得对）
  let readerScrollRaf = 0;
  readerTrack.addEventListener('scroll', () => {
    if (readerScrollRaf || !isListMode(rMode())) return;
    readerScrollRaf = requestAnimationFrame(() => {
      readerScrollRaf = 0;
      const box = readerTrack.getBoundingClientRect();
      const horiz = rMode() === 'hlist';
      const line = horiz ? box.left + box.width * 0.4 : box.top + box.height * 0.4;
      let cur = 0;
      rImgs.forEach((im, i) => {
        const r = im.getBoundingClientRect();
        if ((horiz ? r.left : r.top) <= line) cur = i;
      });
      if (cur !== rPage) setReaderPage(cur, { scroll: false });
    });
  }, { passive: true });

  function stepViewer(delta) {
    if (viewerIndex < 0 || !items.length) return;
    // 阅读器开着：先在这一件里翻，翻到头再到上一件 / 下一件
    if (readingActive()) {
      if (readerStep(delta)) { bump(); return; }
      viewerPage = 0;
      if (source !== 'mine' && delta > 0 && viewerIndex >= items.length - 3) void loadRemote({ more: true });
      viewerIndex = (viewerIndex + delta + items.length) % items.length;
      bump();
      syncViewer();
      if (delta < 0 && readingActive() && !isListMode(rMode())) setReaderPage(rPages.length - 1);
      return;
    }
    // 多图作品先在这一件里一页页翻，翻完再到下一件
    const pages = pagesOf(items[viewerIndex]);
    if (viewerPage + delta >= 0 && viewerPage + delta < pages.length) {
      viewerPage += delta;
      bump();
      syncViewer();
      return;
    }
    viewerPage = 0;
    if (source !== 'mine' && delta > 0 && viewerIndex >= items.length - 3) void loadRemote({ more: true });
    viewerIndex = (viewerIndex + delta + items.length) % items.length;
    bump();
    syncViewer();
  }

  function syncViewer() {
    const item = items[viewerIndex];
    if (!item) { closeViewer(); return; }
    viewerImg.alt = item.name;
    // 先放网格里已经载入的那张小图（打开时放大的就是它），原图到了再换上
    const pages = pagesOf(item);
    if (viewerPage >= pages.length) viewerPage = 0;
    const pg = pages[viewerPage];
    const key = `${item.kind}:${item.id ?? item.localKey}:${viewerPage}`;
    // 多图作品进阅读器（照 JHenTai），单张还是原来的看图
    const reading = isReadable(item);
    viewer.classList.toggle('is-reading', reading);
    readerBtn.hidden = !reading;
    autoBtn.hidden = !reading;
    if (reading) {
      if (reader.dataset.for !== `${item.source}:${item.id}`) { stopUgoira(viewerImg); buildReader(item, 0); }
    } else if (rItem) {
      clearReader();
    }
    const isVideo = Boolean(item.video);
    viewer.classList.toggle('is-video', isVideo);
    viewerVideo.hidden = !isVideo;
    viewerImg.hidden = isVideo;
    if (!isVideo) stopVideo();
    if (isVideo && viewerImg.dataset.for !== key) {
      viewerImg.dataset.for = key;
      resetZoom();
      stopUgoira(viewerImg);
      viewerImg.removeAttribute('src');
      viewerFull = null;
      viewerVideo.src = item.src;
      viewerVideo.play().catch(() => { /* 浏览器不让自动播就等他点 */ });
    }
    if (!isVideo && !reading && viewerImg.dataset.for !== key) {
      viewerImg.dataset.for = key;
      resetZoom();
      stopUgoira(viewerImg);
      if (relatedFor && relatedFor !== `${item.source}:${item.id}` && !relatedPanel.hidden) { relatedFor = ''; void toggleRelated(true); }
      viewerImg.src = pg.src || pg.full;
      if (item.ugoira) playUgoira(viewerImg, item, `viewer:${key}`);
      viewerFull = pg.full && pg.full !== pg.reg ? { key, url: pg.full } : null;
      if (!item.ugoira) swapDecoded(viewerImg, pg.reg || pg.full, () => viewerImg.dataset.for === key && !viewerFull?.done);
      prefetchAround();
    }
    if (!reading) {
      viewerCount.hidden = pages.length < 2;
      viewerCount.textContent = pages.length > 1 ? `${viewerPage + 1}/${pages.length}` : '';
    }
    if (item.kind === 'remote') {
      viewerCaption.textContent = [item.name, item.author].filter(Boolean).join(' · ');
      useBtn.hidden = true;
      continueBtn.hidden = true;
      delBtn.hidden = true;
      relatedBtn.hidden = false;
      favBtn.hidden = false;
      favBtn.disabled = faving || item.faved;
      favBtn.classList.toggle('is-on', item.faved);
      favBtn.classList.toggle('is-busy', faving);
      const favLabel = item.faved ? '已收藏' : (item.source === 'pixiv' ? '收藏（F）' : '存进画板（F）');
      favBtn.setAttribute('aria-label', favLabel);
      favBtn.replaceChildren(glyph(item.faved ? 'heartFill' : 'heart'));
      linkBtn.hidden = !item.link;
      if (item.link) linkBtn.href = item.link;
      return;
    }
    viewerCaption.textContent = item.name;
    favBtn.hidden = true;
    relatedBtn.hidden = true;
    linkBtn.hidden = true;
    if (item.kind === 'render') {      // Colab 跑出来的只看：不挂背景、不拿去画桌、不删
      useBtn.hidden = true;
      continueBtn.hidden = true;
      delBtn.hidden = true;
      if (!viewerInfo.hidden) renderInfo();
      return;
    }
    delBtn.hidden = item.kind === 'atelier';
    const inUse = markInUse(item);
    const inTrash = activeCat === TRASH_CAT;
    useBtn.hidden = inTrash;
    continueBtn.hidden = inTrash || typeof onContinue !== 'function';
    continueBtn.disabled = continuing;
    continueBtn.textContent = continuing ? '正在拿过去…' : (item.kind === 'atelier' ? '回画桌接着改' : '在画桌里接着改');
    useBtn.disabled = mounting || inUse;
    useBtn.textContent = mounting ? '正在挂上…' : (inUse ? '已是背景' : '用作背景');
    delBtn.disabled = deleting;
    delBtn.classList.toggle('is-restore', inTrash);
    delBtn.setAttribute('aria-label', inTrash ? '恢复这张' : '删除这张');
    delBtn.lastChild.textContent = inTrash ? (deleting ? '正在恢复…' : '恢复') : '';
    if (!viewerInfo.hidden) renderInfo();
  }

  // —— 信息面板（照 macOS 照片的 ⓘ，⌘I 或 I）：标题、作者、尺寸、页数、标签；点标签就用它搜 ——
  function renderInfo() {
    const item = items[viewerIndex];
    if (!item) return;
    const row = (k, v) => (v ? el('div', { class: 'gx-info-row' }, el('span', {}, k), el('b', {}, v)) : null);
    const pages = pagesOf(item).length;
    const size = item.w && item.h ? `${item.w} × ${item.h}` : (viewerImg.naturalWidth ? `${viewerImg.naturalWidth} × ${viewerImg.naturalHeight}` : '');
    // replaceChildren 会把 null 写成「null」两个字：先滤掉空的行
    viewerInfo.replaceChildren(...[
      el('h3', {}, item.name || '（无题）'),
      item.author ? el('p', { class: 'gx-info-author' }, item.author) : null,
      row('来源', item.kind === 'remote' ? (item.source === 'pixiv' ? 'pixiv' : '拼趣') : (item.kind === 'draw' ? '生成画作' : (item.kind === 'render' ? 'Colab' : '壁纸库'))),
      row('尺寸', size),
      item.kind === 'render' && item.bytes ? row('大小', `${(item.bytes / 1e6).toFixed(1)} MB`) : null,
      item.kind === 'render' && item.at ? row('时间', new Date(item.at).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' })) : null,
      pages > 1 ? row('页数', `${pages} 张`) : null,
      item.ai ? row('标识', 'AI 生成') : null,
      (item.tags || []).length ? el('div', { class: 'gx-info-tags' }, ...(item.tags || []).map((t) => el('button', {
        type: 'button', class: 'gx-tag',
        onclick: () => { closeViewer(); runSearch(t); },
      }, glyph('tag'), t))) : null,
    ].filter(Boolean));
  }
  function toggleInfo(force) {
    const open = force ?? viewerInfo.hidden;
    viewerInfo.hidden = !open;
    viewer.classList.toggle('is-info', open);
    infoBtn.classList.toggle('is-on', open);
    if (open) renderInfo();
  }

  async function useAsWallpaper() {
    const item = items[viewerIndex];
    if (!item || mounting || item.kind === 'render') return;
    mounting = true;
    syncViewer();
    try {
      if (item.kind === 'wall') {
        // 挂壁纸仍用站内静态路径（本地优先规则）；相册图只负责鉴赏与备份。
        const localSrc = item.localSrc || item.src;
        const applySrc = String(localSrc).startsWith('/static/') ? localSrc : item.src;
                try {
          if (String(applySrc).startsWith('/static/')) localStorage.setItem(WALLPAPER_KEY, applySrc);
        } catch { /* ignore */ }
        currentSrc = applySrc;
        if (onPick) onPick(applySrc);
        toast('已用作背景');
      } else if (item.kind === 'atelier') {
        const hung = await post(`/api/atelier/images/${item.id}/mount`, {});
        try { localStorage.removeItem(WALLPAPER_KEY); } catch { /* ignore */ }
        const url = String(hung?.url || '');
        if (!url) throw new Error('挂上了但没有地址');
        currentSrc = url;
        if (onPick) onPick(url);
        toast('已用作背景');
      } else {
        const hung = await post(`/api/nijika/drawings/${item.id}/mount`, {});
        try { localStorage.removeItem(WALLPAPER_KEY); } catch { /* ignore */ }
        const url = String(hung?.url || '');
        if (!url) throw new Error('挂上了但没有地址');
        currentSrc = url;
        const d = drawings.find((x) => x.id === item.id);
        if (d) d.mounted_at = hung.updated_at || new Date().toISOString();
        if (onPick) onPick(url);
        toast('已用作背景');
      }
      await renderGrid();
      syncViewer();
    } catch (err) {
      toast(err?.message || '没挂上');
      syncViewer();
    } finally {
      mounting = false;
      syncViewer();
    }
  }

  async function favCurrent() { await favItem(items[viewerIndex]); }
  async function favItem(item) {
    if (!item || item.kind !== 'remote' || item.faved || faving) return;
    faving = true;
    syncViewer();
    try {
      await api('/api/gallery/fav', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ source: item.source, id: item.id, private: prefs.private_fav }),
      });
      item.faved = true;
      bump();
      tiles[items.indexOf(item)]?.classList.add('is-faved');
      toast(item.source === 'pixiv' ? '已收藏到 pixiv' : '已存进拼趣画板');
    } catch (err) {
      toast(err?.message || '没收藏成', 'error');
    } finally {
      faving = false;
      if (!viewer.hidden) syncViewer();
    }
  }
  favBtn.addEventListener('click', () => { void favCurrent(); });

  useBtn.addEventListener('click', () => { void useAsWallpaper(); });
  continueBtn.addEventListener('click', async () => {
    const item = items[viewerIndex];
    if (!item || continuing || typeof onContinue !== 'function') return;
    continuing = true;
    syncViewer();
    try {
      const src = item.kind === 'wall' ? (item.localSrc || item.src) : item.src;
      // 关鉴赏会 history.back() 退掉它记的那一格，这一步是异步的：等它退完再去画桌，
      // 不然画桌记下的地址会被这一退冲掉（本机实测：从这里进画桌后 Esc 不灵）
      const popped = viewerPushed ? new Promise((resolve) => {
        const done = () => { window.removeEventListener('popstate', done); clearTimeout(timer); resolve(); };
        const timer = setTimeout(done, 600);
        window.addEventListener('popstate', done);
      }) : Promise.resolve();
      closeViewer();
      await popped;
      await onContinue(src, item.name || '', item);
    } catch (err) {
      toast(err?.message || '没拿过去');
    } finally {
      continuing = false;
      syncViewer();
    }
  });
  delBtn.addEventListener('click', () => { void toggleTrashCurrent(); });

  const onScreen = () => live && root.isConnected && root.getClientRects().length > 0;

  // —— 网格里的选框（照 Eagle / macOS 照片）：方向键按画面位置移动，空格或回车预览，F 收藏，D 下载，
  // 右键或 M 出菜单；⌘+ / ⌘− 或触控板捏合调网格疏密（同照片的缩放）——
  let selIdx = -1;
  // 鼠标停在哪张上，空格就预览哪张（同 Eagle / 访达）；键盘移过选框就以选框为准
  let hoverIdx = -1;
  grid.addEventListener('pointerover', (ev) => {
    const card = ev.target.closest?.('.sp-wall-card');
    hoverIdx = card ? Number(card.dataset.idx) : -1;
  });
  grid.addEventListener('pointerleave', () => { hoverIdx = -1; });
  // 按住空格看大图，松开回网格（照 macOS 预览 / Quick Look）；按住时左右键在这一组图里前后翻
  let peeking = false;
  let peekAt = 0;
  const onKeyUp = (ev) => {
    if (ev.key !== ' ' || !peeking) return;
    peeking = false;
    ev.preventDefault();
    if (performance.now() - peekAt > 280) closeViewer();
    else pushViewerHistory();   // 只是点了一下：留在大图里，像 Quick Look 一样再按空格才关
  };
  document.addEventListener('keyup', onKeyUp, true);
  function setSel(idx, { scroll = true } = {}) {
    tiles[selIdx]?.classList.remove('is-sel');
    selIdx = idx;
    const t = tiles[selIdx];
    if (!t) return;
    t.classList.add('is-sel');
    if (scroll) t.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }
  function moveSel(dir) {
    if (!tiles.length) return;
    if (selIdx < 0 || !tiles[selIdx]) {
      // 没选中：选屏幕里第一张看得见的
      const vis = tiles.findIndex((t) => t.getBoundingClientRect().bottom > (wrap.getBoundingClientRect().top + 100));
      setSel(Math.max(0, vis));
      return;
    }
    const a = tiles[selIdx].getBoundingClientRect();
    const ax = a.left + a.width / 2;
    const ay = a.top + a.height / 2;
    let best = -1;
    let bestScore = Infinity;
    tiles.forEach((t, i) => {
      if (i === selIdx) return;
      const b = t.getBoundingClientRect();
      const bx = b.left + b.width / 2;
      const by = b.top + b.height / 2;
      const dx = bx - ax;
      const dy = by - ay;
      let main;
      let side;
      if (dir === 'left') { if (dx > -4) return; main = -dx; side = Math.abs(dy); }
      else if (dir === 'right') { if (dx < 4) return; main = dx; side = Math.abs(dy); }
      else if (dir === 'up') { if (b.bottom > a.top + 4) return; main = -dy; side = Math.abs(dx) * 3; }
      else { if (b.top < a.bottom - 4) return; main = dy; side = Math.abs(dx) * 3; }
      const score = main + side;
      if (score < bestScore) { bestScore = score; best = i; }
    });
    if (best >= 0) setSel(best);
    if (dir === 'down' && source !== 'mine' && selIdx >= tiles.length - 6) void loadRemote({ more: true });
  }
  function setColumns(n) {
    const next = Math.max(2, Math.min(8, n));
    if (next === columnCount() && prefs.columns === next) return;
    bump();
    void setPref({ columns: next });
  }
  let pinchAcc = 0;
  wrap.addEventListener('wheel', (ev) => {
    if (!ev.ctrlKey) return;
    ev.preventDefault();
    pinchAcc += ev.deltaY;
    if (Math.abs(pinchAcc) > 40) {
      setColumns(columnCount() + (pinchAcc > 0 ? 1 : -1));
      pinchAcc = 0;
    }
  }, { passive: false });

  const onKey = (ev) => {
    // 看图页：左右只翻图，不交给外壳切姿态（）；未开鉴赏时左右仍翻本类第一张起。
    // 外壳切到别的页时不会销毁看图页，所以要看它此刻在不在屏幕上，不然别的页左右键也被这里吃掉。
    if (!onScreen()) return;
    if (ev.target?.closest?.('.sp-gal-search')) return;
    // 显示选项、搜索筛选这两块小面板开着：Esc 只关面板，不把看图一起退掉（docs/ux-ledger.md U05）
    if (ev.key === 'Escape' && !sheet.hidden) { ev.preventDefault(); ev.stopPropagation(); toggleSheet(false); return; }
    if (ev.key === 'Escape' && !filterPanel.hidden) { ev.preventDefault(); ev.stopPropagation(); filterOpen = false; renderFilter(); renderCats(); return; }
    if (ev.key === 'Escape' && !quick.hidden) { ev.preventDefault(); ev.stopPropagation(); closeQuick(); return; }
    if (ev.key === 'Escape' && !spot.hidden) { ev.preventDefault(); ev.stopPropagation(); closeSpot(); return; }
    if (ev.key === 'Escape' && !viewerInfo.hidden) { ev.preventDefault(); ev.stopPropagation(); toggleInfo(false); return; }
    if (ev.key === 'Escape' && viewer.hidden && selIdx >= 0) { ev.preventDefault(); ev.stopPropagation(); tiles[selIdx]?.classList.remove('is-sel'); selIdx = -1; return; }
    if (ev.key === 'Escape') {
      if (viewer.hidden) return;
      ev.preventDefault();
      ev.stopPropagation();
      closeViewer();
      return;
    }
    if (ev.key === 'Delete' && !viewer.hidden && source === 'mine') {
      ev.preventDefault();
      ev.stopPropagation();
      void toggleTrashCurrent();
      return;
    }
    if (!spot.hidden) return;
    if (ev.target?.closest?.('input, textarea, [contenteditable]')) return;
    const mod = ev.metaKey || ev.ctrlKey;
    const key = ev.key.toLowerCase();
    const take = () => { ev.preventDefault(); ev.stopImmediatePropagation(); };
    if (mod && key === 'f' && source !== 'mine') { take(); openSpot(); return; }
    if (mod && key === 'i' && !viewer.hidden) { take(); toggleInfo(); return; }
    if (mod && (ev.key === '=' || ev.key === '+')) { take(); setColumns(columnCount() - 1); return; }   // 放大 = 列数变少
    if (mod && ev.key === '-') { take(); setColumns(columnCount() + 1); return; }
    if (mod && ev.key === '0') { take(); void setPref({ columns: 0 }); return; }
    if (mod || ev.altKey) return;
    if (!viewer.hidden) {
      if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') {
        take();
        const fwd = ev.key === 'ArrowRight' ? 1 : -1;
        void slideTo(readingActive() && isRtlMode(rMode()) ? -fwd : fwd);   // 右→左阅读时左键是下一页
        return;
      }
      if (readingActive() && rMode() === 'scroll' && (ev.key === 'ArrowDown' || ev.key === 'ArrowUp' || ev.key === 'PageDown' || ev.key === 'PageUp')) return;   // 连续滚动让原生滚
      if (key === 'a' && readingActive()) { take(); toggleAuto(); return; }
      if (ev.key === ' ') { take(); if (!peeking && !ev.repeat) closeViewer(); return; }   // 按住预览时忽略连发；点开后再按一次回网格（同 Quick Look）
      if (key === 'f') { take(); void favCurrent(); return; }
      if (key === 'i') { take(); toggleInfo(); return; }
      if (key === 'r') { take(); void toggleRelated(); return; }
      if (key === 'd') { take(); const it = items[viewerIndex]; if (it) void download(it, viewerPage); return; }
      return;
    }
    const dirs = { ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down' };
    if (dirs[ev.key]) { take(); hoverIdx = -1; moveSel(dirs[ev.key]); return; }
    if (ev.key === ' ') {
      take();
      if (ev.repeat) return;
      let idx = hoverIdx >= 0 ? hoverIdx : selIdx;
      if (idx < 0 || !items[idx]) { moveSel('right'); idx = selIdx; }
      if (idx < 0 || !items[idx]) return;
      setSel(idx, { scroll: false });
      peeking = true;
      peekAt = performance.now();
      openViewer(idx, { peek: true });
      return;
    }
    if (selIdx < 0 || !items[selIdx]) return;
    if (ev.key === 'Enter') { take(); openViewer(selIdx); return; }
    if (key === 'f') { take(); void favItem(items[selIdx]); return; }
    if (key === 'd') { take(); void download(items[selIdx]); return; }
    if (key === 'm' || ev.key === 'ContextMenu') {
      take();
      const r = tiles[selIdx].getBoundingClientRect();
      openQuick(selIdx, r.left + 12, r.top + 12);
    }
  };
  document.addEventListener('keydown', onKey, true);

  const resetBtn = el('button', {
    type: 'button',
    class: 'sp-chip-btn',
    onclick: () => {
      currentSrc = '';
      try { localStorage.removeItem(WALLPAPER_KEY); } catch { /* ignore */ }
      if (onPick) onPick('');
      closeViewer();
      void renderGrid();
      toast('已换回默认的晴窗');
      revertServerWallpaper();
    },
  }, '换回默认的晴窗');

  // 顶上照 PinPix：一条分类胶囊，右边两颗圆钮（搜索、设置）。换回默认、迁相册这类不常用的收进设置
  const sheet = el('div', { class: 'sp-gal-sheet', hidden: true, role: 'dialog', 'aria-label': '看图设置' });
  const settingsBtn = el('button', {
    type: 'button', class: 'gx-glass gx-round', 'aria-label': '显示选项',
    onclick: (ev) => { ev.stopPropagation(); toggleSheet(); },
  }, glyph('sliders'));
  // 工具条没有底板，每组是一块单独的玻璃浮在图上（照 macOS 26 照片）：来源一组、分类一组、搜索、显示选项
  // 排行 / R18 的子分类条：先建好，renderSub 在后面
  const subBar = el('div', { class: 'gx-glass gx-group gx-sub', hidden: true });
  const chrome = el('div', { class: 'sp-gal-chrome' },
    el('div', { class: 'gx-glass gx-group' }, srcBar),
    el('div', { class: 'gx-glass gx-group gx-cats' }, catBar),
    searchBtn, settingsBtn);
  const subRow = el('div', { class: 'gx-subrow' }, subBar);
  const foot = el('div', { class: 'sp-wall-foot', 'aria-live': 'polite' }, countNote);

  function sw(label, key, note = '') {
    const on = Boolean(prefs[key]);
    return el('button', {
      type: 'button', role: 'switch', 'aria-checked': String(on), class: `sp-gal-switch${on ? ' is-on' : ''}`,
      onclick: () => { void setPref({ [key]: !on }); },
    }, el('span', { class: 'sp-gal-switch-label' }, label, note ? el('small', {}, note) : null), el('span', { class: 'sp-gal-switch-knob', 'aria-hidden': 'true' }));
  }

  function renderSheet() {
    const colChoices = [0, 3, 4, 5, 6, 7].map((n) => el('button', {
      type: 'button', class: `sp-chip-btn${prefs.columns === n ? ' is-active' : ''}`,
      onclick: () => { void setPref({ columns: n }); },
    }, n === 0 ? '自动' : `${n} 列`));
    const st = (k, name) => {
      const v = sourceStatus[k];
      return el('p', { class: 'sp-gal-sheet-note' }, v?.connected ? `${name}：已接上 ${v.label || ''}` : `${name}：还没接上，在手机 PinPix 设置里点「同步到箱庭」`);
    };
    sheet.replaceChildren(
      el('h3', {}, '浏览'),
      el('div', { class: 'sp-gal-sheet-row' }, el('span', {}, '瀑布流列数'), el('div', { class: 'sp-gal-sheet-chips' }, ...colChoices)),
      sw('隐藏 AI 作品', 'hide_ai'),
      sw('显示敏感作品', 'show_sensitive', 'R-18 和敏感级；仍受 pixiv 账号自己的设置限制'),
      el('h3', {}, '缩略图标识'),
      sw('AI 标识', 'badge_ai'),
      sw('收藏标识', 'badge_saved'),
      el('h3', {}, '多图作品阅读（照 JHenTai）'),
      ...readerOptions(),
      el('h3', {}, '收藏'),
      sw('双击大图收藏', 'dbl_fav', '关掉就是双击放大'),
      sw('pixiv 收藏默认私密', 'private_fav'),
      el('h3', {}, '账号'),
      st('pixiv', 'pixiv'),
      st('pinterest', '拼趣'),
      el('h3', {}, '屏蔽'),
      ...mutedRows(),
      el('h3', {}, '我的图'),
      el('div', { class: 'sp-gal-sheet-chips' }, resetBtn, migrateBtn),
    );
  }

  function toggleSheet(force) {
    const open = force ?? sheet.hidden;
    if (open) { renderSheet(); void loadSourceStatus().then(() => { if (!sheet.hidden) renderSheet(); }); }
    sheet.hidden = !open;
    settingsBtn.classList.toggle('is-active', open);
  }
  sheet.addEventListener('click', (ev) => ev.stopPropagation());
  document.addEventListener('click', (ev) => { if (!sheet.hidden && !sheet.contains(ev.target)) toggleSheet(false); });

  // —— 屏蔽（照 PinPix：屏蔽这件、作者、标签；长按或右键菜单里加，设置里能撤） ——
  const workKey = (it) => `${it.source}:${it.id}`;
  const authorKey = (it) => `${it.source}:${it.author_id}`;
  function isMuted(it) {
    if (it.kind !== 'remote') return false;
    if ((prefs.muted_works || []).includes(workKey(it))) return true;
    if (it.author_id && (prefs.muted_authors || []).some((a) => a.id === authorKey(it))) return true;
    const tags = prefs.muted_tags || [];
    return tags.length > 0 && (it.tags || []).some((t) => tags.includes(t));
  }
  function dropMuted() {
    // 不重新载入：把这一页里被屏蔽的拿掉、重排，滚动位置不动
    const keep = wrap.scrollTop;
    items = items.filter((it) => !isMuted(it));
    tiles = items.map((it, k) => remoteTile(it, k));
    layoutCols = 0;
    layoutGrid();
    wrap.scrollTop = keep;
  }
  async function mute(kind, value, label) {
    const key = { work: 'muted_works', author: 'muted_authors', tag: 'muted_tags' }[kind];
    const before = [...(prefs[key] || [])];
    const next = kind === 'author' ? [...before.filter((a) => a.id !== value.id), value] : [...before.filter((x) => x !== value), value];
    await setPref({ [key]: next }, { reload: false });
    dropMuted();
    toast(`已屏蔽${label}`, 'ok', { action: { label: '撤销', run: () => { void setPref({ [key]: before }); } } });
  }
  function mutedRows() {
    const authors = prefs.muted_authors || [];
    const tags = prefs.muted_tags || [];
    const works = prefs.muted_works || [];
    if (!authors.length && !tags.length && !works.length) {
      return [el('p', { class: 'sp-gal-sheet-note' }, '还没屏蔽过。长按或右键一张图，可以屏蔽这件、这个作者或某个标签。')];
    }
    const chip = (text, onRemove) => el('button', { type: 'button', class: 'sp-chip-btn sp-gal-muted', onclick: onRemove }, text, ' ×');
    return [
      authors.length ? el('div', { class: 'sp-gal-sheet-chips' }, ...authors.map((a) => chip(a.name || a.id, () => { void setPref({ muted_authors: authors.filter((x) => x.id !== a.id) }); }))) : null,
      tags.length ? el('div', { class: 'sp-gal-sheet-chips' }, ...tags.map((t) => chip(`#${t}`, () => { void setPref({ muted_tags: tags.filter((x) => x !== t) }); }))) : null,
      works.length ? el('div', { class: 'sp-gal-sheet-chips' }, chip(`屏蔽的作品 ${works.length} 件，全部取消`, () => { void setPref({ muted_works: [] }); })) : null,
    ].filter(Boolean);
  }

  // —— 搜索筛选面板（pixiv）：匹配、排序、时间、最少收藏、排除 AI；改了立刻重搜 ——
  const filterPanel = el('div', { class: 'sp-gal-sheet sp-gal-filter', hidden: true, role: 'dialog', 'aria-label': '搜索筛选' });
  filterPanel.addEventListener('click', (ev) => ev.stopPropagation());
  function optRow(title, key, choices) {
    return el('div', { class: 'sp-gal-sheet-row' }, el('span', {}, title), el('div', { class: 'sp-gal-sheet-chips' },
      ...choices.map(([v, label]) => el('button', {
        type: 'button', class: `sp-chip-btn${searchOpts[key] === v ? ' is-active' : ''}`,
        onclick: () => {
          searchOpts[key] = v;
          renderFilter();
          if (remoteQ.pixiv && remoteCat.pixiv === 'search') { void renderGrid(); wrap.scrollTop = 0; }
        },
      }, label))));
  }
  function renderFilter() {
    filterPanel.hidden = !(filterOpen && source === 'pixiv');
    if (filterPanel.hidden) return;
    filterPanel.replaceChildren(
      optRow('匹配', 'target', [['tag', '标签部分一致'], ['exact', '标签完全一致'], ['text', '标题和说明']]),
      optRow('排序', 'sort', [['popular_desc', '热门'], ['date_desc', '最新'], ['date_asc', '最早']]),
      optRow('时间', 'since', [['', '不限'], ['1d', '一天内'], ['1w', '一周内'], ['1m', '一个月内'], ['6m', '半年内'], ['1y', '一年内']]),
      optRow('最少收藏', 'min_bm', [['', '不限'], ['100', '100'], ['500', '500'], ['1000', '1000'], ['5000', '5000'], ['10000', '1 万']]),
      optRow('AI 作品', 'no_ai', [['', '照常'], ['1', '排除']]),
    );
  }

  // —— 下载原图（照 PinPix 的长按下载）——
  async function download(item, page = 0) {
    if (item.kind === 'render') {      // 视频可能上百 MB：直接让浏览器存，不先整段读进内存
      const a = el('a', { href: item.src, download: item.file || 'file' });
      document.body.append(a);
      a.click();
      setTimeout(() => a.remove(), 1500);
      return;
    }
    const pg = pagesOf(item)[page] || pagesOf(item)[0];
    let url = pg.anim || pg.full || pg.src;
    if (/^https:\/\/i\.pinimg\.com\//.test(url)) url = `/api/gallery/px?${new URLSearchParams({ u: url })}`;
    try {
      const r = await fetch(url, { credentials: 'same-origin' });
      if (!r.ok) throw new Error(`没下载成（${r.status}）`);
      const blob = await r.blob();
      const ext = (blob.type.split('/')[1] || 'jpg').replace('jpeg', 'jpg');
      const base = item.kind === 'remote' ? `${item.source}_${item.id}${pagesOf(item).length > 1 ? `_p${page}` : ''}` : (item.localKey || item.id || 'image');
      const a = el('a', { href: URL.createObjectURL(blob), download: `${base}.${ext}` });
      document.body.append(a);
      a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1500);
      toast('已下载');
    } catch (err) {
      toast(err?.message || '没下载成', 'error');
    }
  }

  // —— 长按（手指）或右键（鼠标）：快捷菜单。照 PinPix 的长按收藏/下载，顺带屏蔽 ——
  const quick = el('div', { class: 'sp-gal-menu', hidden: true, role: 'menu' });
  quick.addEventListener('click', (ev) => ev.stopPropagation());
  function closeQuick() { quick.hidden = true; }
  /** 通用小菜单：items = [{ label, run }]，挂在 (x, y) */
  function openMenu(list, x, y) {
    quick.replaceChildren(...list.map((it) => el('button', { type: 'button', role: 'menuitem', onclick: () => { closeQuick(); it.run(); } }, it.label)));
    quick.hidden = false;
    const w = quick.offsetWidth || 200;
    const h = quick.offsetHeight || 160;
    quick.style.left = `${Math.min(Math.max(8, x), window.innerWidth - w - 8)}px`;
    quick.style.top = `${Math.min(Math.max(8, y), window.innerHeight - h - 8)}px`;
  }
  function openQuick(idx, x, y, page = 0) {
    const item = items[idx];
    if (!item) return;
    const act = (label, fn, cls = '') => el('button', { type: 'button', role: 'menuitem', class: cls, onclick: () => { closeQuick(); fn(); } }, label);
    const rows = [];
    if (item.kind === 'remote') {
      rows.push(act(item.faved ? '已收藏' : (item.source === 'pixiv' ? '收藏' : '存进画板'), () => { void favItem(item); }, 'is-fav'));
      rows.push(act('下载原图', () => { void download(item, page); }));
      if (item.link) rows.push(act(item.source === 'pixiv' ? '在 pixiv 打开' : '在拼趣打开', () => window.open(item.link, '_blank', 'noopener')));
      rows.push(el('hr'));
      rows.push(act('不看这件', () => { void mute('work', workKey(item), '这件'); }));
      if (item.author_id && item.author) rows.push(act(`屏蔽作者「${item.author}」`, () => { void mute('author', { id: authorKey(item), name: item.author }, `作者「${item.author}」`); }));
      for (const t of (item.tags || []).slice(0, 4)) rows.push(act(`屏蔽标签 #${t}`, () => { void mute('tag', t, `标签 #${t}`); }));
    } else {
      rows.push(act('下载', () => { void download(item); }));
      if (source === 'mine' && activeCat !== TRASH_CAT && item.kind !== 'render') rows.push(act('删除', () => { viewerIndex = idx; void toggleTrashCurrent(); }));
    }
    quick.replaceChildren(...rows);
    quick.hidden = false;
    const w = quick.offsetWidth || 220;
    const h = quick.offsetHeight || 200;
    quick.style.left = `${Math.min(Math.max(8, x), window.innerWidth - w - 8)}px`;
    quick.style.top = `${Math.min(Math.max(8, y), window.innerHeight - h - 8)}px`;
  }
  document.addEventListener('click', () => { if (!quick.hidden) closeQuick(); });
  let pressTimer = 0;
  let pressFired = false;
  grid.addEventListener('contextmenu', (ev) => {
    const card = ev.target.closest('.sp-wall-card');
    if (!card) return;
    ev.preventDefault();
    openQuick(Number(card.dataset.idx), ev.clientX, ev.clientY);
  });
  grid.addEventListener('pointerdown', (ev) => {
    if (ev.pointerType === 'mouse') return;
    const card = ev.target.closest('.sp-wall-card');
    if (!card) return;
    pressFired = false;
    clearTimeout(pressTimer);
    pressTimer = setTimeout(() => { pressFired = true; openQuick(Number(card.dataset.idx), ev.clientX, ev.clientY); }, 450);
  });
  for (const t of ['pointerup', 'pointercancel', 'pointermove']) {
    grid.addEventListener(t, (ev) => { if (t !== 'pointermove' || Math.abs(ev.movementX) + Math.abs(ev.movementY) > 6) clearTimeout(pressTimer); });
  }
  grid.addEventListener('click', (ev) => { if (pressFired) { pressFired = false; ev.stopPropagation(); ev.preventDefault(); } }, true);
  viewer.addEventListener('contextmenu', (ev) => {
    if (ev.target.closest('button, a, .sp-gal-viewer-bar')) return;
    ev.preventDefault();
    openQuick(viewerIndex, ev.clientX, ev.clientY, viewerPage);
  });

  // —— Spotlight 式搜索（照 macOS 的 Spotlight / 照片搜索）：/ 或 ⌘F 或点搜索胶囊；居中一个大框，
  // 没打字时列最近搜过的，打字时 pixiv 给标签联想（带中文译名），↑↓ 选、回车搜、Esc 关；pixiv 下面一行是筛选 ——
  const spotInput = el('input', { type: 'text', class: 'gx-spot-input', autocomplete: 'off', spellcheck: 'false', enterkeyhint: 'search', 'aria-label': '搜索' });
  const spotList = el('div', { class: 'gx-spot-list', role: 'listbox' });
  const spotFilters = el('div', { class: 'gx-spot-filters' });
  const spotScope = el('span', { class: 'gx-spot-scope' });
  const spotPanel = el('div', { class: 'gx-spot-panel gx-glass', role: 'dialog', 'aria-label': '搜索' },
    el('div', { class: 'gx-spot-row' }, glyph('search'), spotInput, spotScope),
    spotList, spotFilters);
  const spot = el('div', { class: 'gx-spot', hidden: true }, spotPanel);
  spot.addEventListener('click', (ev) => { if (ev.target === spot) closeSpot(); });
  spotPanel.addEventListener('click', (ev) => ev.stopPropagation());
  let spotRows = [];
  let spotSel = -1;
  let suggestTimer = 0;
  let suggestGen = 0;
  let suggestions = [];
  const recentOf = (src) => (prefs.recent_searches || []).filter((x) => x.startsWith(`${src}:`)).map((x) => x.slice(src.length + 1)).reverse();

  function openSpot() {
    // 搜图大框起来：先收起说话栏（⌘/ 路径外壳已收；点搜索胶囊也走这里）（）
    try { window.dispatchEvent(new CustomEvent('hakoniwa:dismiss-speak-bar')); } catch { /* ignore */ }
    closeQuick?.();
    toggleSheet(false);
    spot.hidden = false;
    if (source === 'mine') {
      spotInput.value = mineQ || '';
      spotInput.placeholder = '搜我的图：名字、分类…';
      spotScope.textContent = '我的图';
    } else {
      spotInput.value = remoteCat[source] === 'search' ? (remoteQ[source] || '') : '';
      spotInput.placeholder = source === 'pixiv' ? '搜 pixiv：作品、标签、画师' : '搜拼趣';
      spotScope.textContent = source === 'pixiv' ? 'pixiv' : '拼趣';
    }
    suggestions = [];
    renderSpot();
    requestAnimationFrame(() => { spotInput.focus(); spotInput.select(); });
  }
  function flushPendingCommand() {
    const pending = pendingCommand;
    pendingCommand = null;
    if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
      window.__hkGalleryPendingCmd = null;
      if (pending) window.__hkGalleryFlushedCmd = pending;
    }
    if (pending) {
      queueMicrotask(() => { void command(pending.action, pending.args || {}); });
    }
  }

  function closeSpot({ flush = true } = {}) {
    spot.hidden = true;
    clearTimeout(suggestTimer);
    // 关掉后若焦点还在隐藏的输入框里，方向键/空格会被「打字让路」吃掉，网格选不了
    if (typeof document !== 'undefined' && document.activeElement === spotInput) spotInput.blur();
    if (flush) flushPendingCommand();
    else pendingCommand = null;
  }
  function runSearch(q) {
    const word = String(q || '').trim();
    if (source === 'mine') {
      mineQ = word;
      closeSpot();
      if (word) {
        const key = `mine:${word}`;
        void setPref({ recent_searches: [...(prefs.recent_searches || []).filter((x) => x !== key), key] }, { reload: false });
      }
      renderCats();
      void renderGrid();
      wrap.scrollTop = 0;
      return;
    }
    if (!word) return;
    closeSpot();
    remoteQ[source] = word;
    remoteCat[source] = 'search';
    const key = `${source}:${word}`;
    void setPref({ recent_searches: [...(prefs.recent_searches || []).filter((x) => x !== key), key] }, { reload: false });
    renderCats();
    void renderGrid();
    wrap.scrollTop = 0;
  }
  function renderSpot() {
    const typed = spotInput.value.trim();
    spotRows = [];
    const rows = [];
    if (source === 'mine') {
      // 我的图：Spotlight 列本地名字联想；回车按关键字筛网格
      const pool = [
        ...all.map(wallItem),
        ...drawings.map(drawItem),
        ...atelierImages.map(atelierItem),
      ];
      const hits = typed
        ? pool.filter((it) => String(it.name || '').toLowerCase().includes(typed.toLowerCase())).slice(0, 12)
        : [];
      if (typed) {
        spotRows.push({ q: typed });
        rows.push(el('div', { class: 'gx-spot-head' }, '搜索'));
        rows.push({ q: typed, node: [glyph('search'), el('span', {}, typed)] });
        if (hits.length) {
          rows.push(el('div', { class: 'gx-spot-head' }, '匹配'));
          for (const it of hits) {
            spotRows.push({ q: it.name });
            rows.push({ q: it.name, node: [glyph('search'), el('span', {}, it.name)] });
          }
        }
      } else {
        const recent = recentOf('mine').slice(0, 8);
        if (mineQ) {
          rows.push(el('div', { class: 'gx-spot-head' }, '当前筛选'));
          spotRows.push({ q: '' });
          rows.push({ q: '', node: [glyph('close'), el('span', {}, `清除「${mineQ}」`)] });
        }
        if (recent.length) {
          rows.push(el('div', { class: 'gx-spot-head' }, '最近', el('button', {
            type: 'button', class: 'gx-spot-clear',
            onclick: () => { void setPref({ recent_searches: (prefs.recent_searches || []).filter((x) => !x.startsWith('mine:')) }, { reload: false }).then(renderSpot); },
          }, '清除')));
          for (const r of recent) { spotRows.push({ q: r }); rows.push({ q: r, node: [glyph('clock'), el('span', {}, r)] }); }
        } else if (!mineQ) {
          rows.push(el('p', { class: 'gx-spot-empty' }, '输入名字筛选壁纸和生成画作，回车应用'));
        }
      }
    } else if (typed) {
      spotRows.push({ q: typed });
      rows.push(el('div', { class: 'gx-spot-head' }, '搜索'));
      rows.push({ q: typed, node: [glyph('search'), el('span', {}, typed)] });
      if (suggestions.length) rows.push(el('div', { class: 'gx-spot-head' }, '标签'));
      for (const t of suggestions) {
        spotRows.push({ q: t.name });
        rows.push({ q: t.name, node: [glyph('tag'), el('span', {}, t.name), t.translated && t.translated !== t.name ? el('small', {}, t.translated) : null] });
      }
    } else {
      const recent = recentOf(source).slice(0, 8);
      if (recent.length) {
        rows.push(el('div', { class: 'gx-spot-head' }, '最近', el('button', {
          type: 'button', class: 'gx-spot-clear',
          onclick: () => { void setPref({ recent_searches: (prefs.recent_searches || []).filter((x) => !x.startsWith(`${source}:`)) }, { reload: false }).then(renderSpot); },
        }, '清除')));
        for (const r of recent) { spotRows.push({ q: r }); rows.push({ q: r, node: [glyph('clock'), el('span', {}, r)] }); }
      } else {
        rows.push(el('p', { class: 'gx-spot-empty' }, source === 'pixiv' ? '输入作品名、标签或画师，回车搜索' : '输入关键词，回车搜索'));
      }
    }
    if (spotSel >= spotRows.length) spotSel = spotRows.length - 1;
    if (spotSel < 0 && spotRows.length) spotSel = 0;
    let k = -1;
    spotList.replaceChildren(...rows.map((r) => {
      if (r instanceof Node) return r;
      k += 1;
      const idx = k;
      return el('button', {
        type: 'button', role: 'option', class: `gx-spot-item${idx === spotSel ? ' is-sel' : ''}`, 'aria-selected': String(idx === spotSel),
        onmousemove: () => { if (spotSel !== idx) { spotSel = idx; renderSpot(); } },
        onclick: () => runSearch(r.q),
      }, ...r.node);
    }));
    // pixiv 的筛选做成一行小标签，点一下弹菜单（照 macOS 搜索的范围标记）
    spotFilters.hidden = source !== 'pixiv';
    if (source === 'pixiv') {
      const token = (key, title, choices) => {
        const cur = choices.find(([v]) => v === searchOpts[key]) || choices[0];
        return el('button', {
          type: 'button', class: `gx-token${cur[0] ? ' is-set' : ''}`,
          onclick: (ev) => {
            const r = ev.currentTarget.getBoundingClientRect();
            openMenu(choices.map(([v, label]) => ({ label: `${v === searchOpts[key] ? '✓ ' : '　'}${label}`, run: () => {
              searchOpts[key] = v;
              renderSpot();
              spotInput.focus();
            } })), r.left, r.bottom + 6);
          },
        }, `${title}：${cur[1]}`);
      };
      spotFilters.replaceChildren(
        token('sort', '排序', [['popular_desc', '热门'], ['date_desc', '最新'], ['date_asc', '最早']]),
        token('since', '时间', [['', '不限'], ['1d', '一天内'], ['1w', '一周内'], ['1m', '一个月内'], ['6m', '半年内'], ['1y', '一年内']]),
        token('min_bm', '收藏', [['', '不限'], ['100', '≥ 100'], ['500', '≥ 500'], ['1000', '≥ 1000'], ['5000', '≥ 5000'], ['10000', '≥ 1 万']]),
        token('target', '匹配', [['tag', '标签部分一致'], ['exact', '标签完全一致'], ['text', '标题和说明']]),
        token('no_ai', 'AI', [['', '照常'], ['1', '排除']]),
      );
    }
  }
  spotInput.addEventListener('input', () => {
    spotSel = 0;
    renderSpot();
    clearTimeout(suggestTimer);
    const q = spotInput.value.trim();
    if (source !== 'pixiv' || !q) { suggestions = []; return; }
    const gen = ++suggestGen;
    suggestTimer = setTimeout(async () => {
      try {
        const out = await api(`/api/gallery/feed?${new URLSearchParams({ source: 'pixiv', feed: 'suggest', q })}`);
        if (gen === suggestGen && !spot.hidden) { suggestions = Array.isArray(out?.tags) ? out.tags : []; renderSpot(); }
      } catch { /* 联想拿不到就只给直接搜 */ }
    }, 220);
  });
  spotInput.addEventListener('keydown', (ev) => {
    ev.stopPropagation();   // 打字时左右键、数字键不切页
    if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
      ev.preventDefault();
      if (!spotRows.length) return;
      spotSel = (spotSel + (ev.key === 'ArrowDown' ? 1 : -1) + spotRows.length) % spotRows.length;
      renderSpot();
    } else if (ev.key === 'Enter') {
      ev.preventDefault();
      if (ev.isComposing) return;
      runSearch(spotRows[spotSel]?.q || spotInput.value);
    } else if (ev.key === 'Escape') {
      ev.preventDefault();
      closeSpot();
    }
  });
  const onSearchKey = () => { if (onScreen()) openSpot(); };
  window.addEventListener('hk-gallery-search', onSearchKey);

  // —— 动图（ugoira）就地播放：pixiv 给的是逐帧 jpg 的压缩包（不压缩），网页自己拆包按每帧时长换（pixiv 官方和 PinPix 都这样播）——
  const ugoiraData = new Map();   // 作品编号 -> Promise<{ urls, delays }>
  function readStoredZip(buf) {
    const dv = new DataView(buf);
    const out = new Map();
    let off = 0;
    while (off + 30 <= dv.byteLength && dv.getUint32(off, true) === 0x04034b50) {
      const method = dv.getUint16(off + 8, true);
      const flags = dv.getUint16(off + 6, true);
      const size = dv.getUint32(off + 18, true);
      const nameLen = dv.getUint16(off + 26, true);
      const extraLen = dv.getUint16(off + 28, true);
      const name = new TextDecoder().decode(new Uint8Array(buf, off + 30, nameLen));
      const start = off + 30 + nameLen + extraLen;
      if (method !== 0 || (flags & 8)) return null;   // 不是「只存不压」的包：交给服务器合成的那份
      out.set(name, new Uint8Array(buf, start, size));
      off = start + size;
    }
    return out.size ? out : null;
  }
  function loadUgoira(item) {
    if (ugoiraData.has(item.id)) return ugoiraData.get(item.id);
    const job = (async () => {
      const meta = await api(`/api/gallery/ugoira/${item.id}/meta`);
      const r = await fetch(meta.zip, { credentials: 'same-origin' });
      if (!r.ok) throw new Error('动图取不下来');
      const files = readStoredZip(await r.arrayBuffer());
      if (!files) return { fallback: item.ugoira };
      const blobs = [];
      const urls = [];
      const delays = [];
      for (const f of meta.frames || []) {
        const bytes = files.get(f.file);
        if (!bytes) continue;
        const type = /\.png$/i.test(f.file) ? 'image/png' : 'image/jpeg';
        const blob = new Blob([bytes], { type });
        blobs.push(blob);
        urls.push(URL.createObjectURL(blob));
        delays.push(Number(f.delay) || 100);
      }
      return { blobs, urls, delays, bitmaps: null };
    })();
    ugoiraData.set(item.id, job);
    job.catch(() => ugoiraData.delete(item.id));
    // 只留最近 16 件，旧的释放
    if (ugoiraData.size > 16) {
      const [oldId, oldJob] = ugoiraData.entries().next().value;
      ugoiraData.delete(oldId);
      oldJob.then((d) => { (d.urls || []).forEach((u) => URL.revokeObjectURL(u)); dropBitmaps(d); }).catch(() => {});
    }
    return job;
  }
  // 网格里的动图画在 canvas 上：每帧先在后台解码成位图，换帧只是贴一张图。
  // 原来是逐帧换 img 的地址，每换一次浏览器都要重新解码，动图页四张一起播就掉到每秒二十几帧（2026-11-16 实测）。
  const bitmapHeld = [];
  function dropBitmaps(d) {
    const pending = d.bitmaps;
    d.bitmaps = null;
    const k = bitmapHeld.indexOf(d);
    if (k >= 0) bitmapHeld.splice(k, 1);
    pending?.then((bs) => bs.forEach((b) => b.close())).catch(() => {});
  }
  function bitmapsOf(d) {
    const k = bitmapHeld.indexOf(d);
    if (k >= 0) bitmapHeld.splice(k, 1);
    if (!d.bitmaps) d.bitmaps = Promise.all(d.blobs.map((b) => createImageBitmap(b)));
    bitmapHeld.push(d);
    // 位图占内存（一帧一两 MB），只给最近播的 8 件留着
    while (bitmapHeld.length > 8) dropBitmaps(bitmapHeld[0]);
    return d.bitmaps.catch(() => []);
  }
  /** 在一个 img 上播：token 变了（翻走、关掉、滚出屏幕）就停 */
  function playUgoira(img, item, token) {
    img.dataset.play = token;
    const card = img.closest('.sp-wall-card');
    loadUgoira(item).then(async (d) => {
      if (img.dataset.play !== token) return;
      if (d.fallback) { img.src = d.fallback; return; }
      if (!d.urls.length) return;
      if (card && typeof createImageBitmap === 'function') {
        const frames = await bitmapsOf(d);
        if (img.dataset.play !== token || !img.isConnected || !frames.length) return;
        card.querySelector('canvas.gx-ugo')?.remove();
        const cv = el('canvas', { class: 'gx-ugo', 'aria-hidden': 'true' });
        cv.width = frames[0].width;
        cv.height = frames[0].height;
        img.after(cv);
        const ctx = cv.getContext('2d');
        let i = 0;
        const draw = () => {
          if (img.dataset.play !== token || !cv.isConnected) { cv.remove(); return; }
          try { ctx.drawImage(frames[i], 0, 0); } catch { cv.remove(); return; }   // 位图被腾走了就停在封面
          const wait = d.delays[i];
          i = (i + 1) % frames.length;
          setTimeout(draw, wait);
        };
        draw();
        return;
      }
      let i = 0;
      const tick = () => {
        if (img.dataset.play !== token || !img.isConnected) return;
        img.src = d.urls[i];
        const wait = d.delays[i];
        i = (i + 1) % d.urls.length;
        setTimeout(tick, wait);
      };
      tick();
    }).catch(() => {});
  }
  function stopUgoira(img, restore) {
    img.dataset.play = '';
    img.closest('.sp-wall-card')?.querySelector('canvas.gx-ugo')?.remove();
    if (restore && img.src !== new URL(restore, location.href).href) img.src = restore;
  }
  // 网格里看得见的动图格子自己播（同 PinPix），滚出屏幕就停，最多同时取两个包
  let ugoiraQueue = [];
  let ugoiraBusy = 0;
  function pumpUgoira() {
    while (ugoiraBusy < 2 && ugoiraQueue.length) {
      const { img, item } = ugoiraQueue.shift();
      if (!img.isConnected || img.dataset.want !== '1') continue;
      ugoiraBusy += 1;
      loadUgoira(item).finally(() => { ugoiraBusy -= 1; pumpUgoira(); });
      playUgoira(img, item, `tile:${item.id}:${Math.random()}`);
    }
  }
  const tileWatch = typeof IntersectionObserver === 'function' ? new IntersectionObserver((entries) => {
    for (const e of entries) {
      const card = e.target;
      const it = items[Number(card.dataset.idx)];
      if (!it) continue;
      if (e.isIntersecting) {
        // 推荐流里露过脸的作品记下来，下次推荐带给 pixiv（PinPix 的 recommendationExposed）
        if (it.kind === 'remote' && it.source === 'pixiv' && ['recommended', 'manga'].includes(remoteCat.pixiv)) noteViewed(it.id);
        if (it.ugoira) {
          const img = card.querySelector('img');
          img.dataset.want = '1';
          ugoiraQueue.push({ img, item: it });
          pumpUgoira();
        }
      } else if (it.ugoira) {
        const img = card.querySelector('img');
        img.dataset.want = '';
        if (img.dataset.play) stopUgoira(img, it.src);
      }
    }
  }, { root: wrap, threshold: 0.5 }) : null;

  const VIEWED_KEY = 'hk.gallery.pixiv.viewed';
  let viewedIds = [];
  try { viewedIds = (localStorage.getItem(VIEWED_KEY) || '').split(',').filter(Boolean); } catch { viewedIds = []; }
  let viewedSaveTimer = 0;
  function noteViewed(id) {
    if (!/^\d+$/.test(id) || viewedIds.includes(id)) return;
    viewedIds = [id, ...viewedIds].slice(0, 100);
    clearTimeout(viewedSaveTimer);
    viewedSaveTimer = setTimeout(() => { try { localStorage.setItem(VIEWED_KEY, viewedIds.join(',')); } catch { /* 存不了就算了 */ } }, 800);
  }

  // —— 双击收藏（PinPix 的「双击收藏」）：图上冒一颗心 ——
  function heartBurst(x, y) {
    const h = el('span', { class: 'gx-burst', 'aria-hidden': 'true' }, glyph('heartFill'));
    h.style.left = `${x}px`;
    h.style.top = `${y}px`;
    viewer.append(h);
    setTimeout(() => h.remove(), 900);
  }

  // —— 相似作品（PinPix：作品下面接着是相关推荐）：大图里往下滚、按 R 或点按钮，底部升起一排 ——
  let relatedFor = '';
  let relatedItems = [];
  async function toggleRelated(force) {
    const item = items[viewerIndex];
    const open = force ?? relatedPanel.hidden;
    if (!open || !item || item.kind !== 'remote') { relatedPanel.hidden = true; viewer.classList.remove('is-related'); return; }
    relatedPanel.hidden = false;
    viewer.classList.add('is-related');
    const key = `${item.source}:${item.id}`;
    if (relatedFor === key) return;
    relatedFor = key;
    relatedItems = [];
    relatedRow.replaceChildren(el('p', { class: 'gx-related-empty' }, '正在找相似的…'));
    try {
      const qs = new URLSearchParams({ source: item.source, feed: 'related', id: item.id });
      if (item.source === 'pixiv' && viewedIds.length) qs.set('viewed', viewedIds.slice(0, 100).join(','));
      const out = await api(`/api/gallery/feed?${qs}`);
      if (relatedFor !== key) return;
      relatedItems = (out?.items || []).map(remoteItem).filter((it) => !isMuted(it)
        && (!prefs.hide_ai || !it.ai) && (prefs.show_sensitive || !it.sensitive));
      relatedRow.replaceChildren(...(relatedItems.length ? relatedItems.slice(0, 24).map((it, k) => el('button', {
        type: 'button', class: 'gx-related-tile', 'aria-label': it.name || '相似作品',
        onclick: () => openRelatedFeed(k),
      }, tileImg(it.src, { referrerpolicy: 'no-referrer' }))) : [el('p', { class: 'gx-related-empty' }, '没找到相似的')]));
    } catch (err) {
      // 读不到 ≠ 没找到：失败时照实说，不落成空结果口吻
      relatedRow.replaceChildren(el('p', { class: 'gx-related-empty' }, err?.message || '相似图这会儿读不到'));
    }
  }
  let relatedTitle = '';
  /** 网格换成这件作品的相似作品（同 Pinterest / PinPix 点进相关图），可选直接打开第 k 张 */
  function openRelatedFeed(k = -1) {
    const item = items[viewerIndex];
    if (!item || item.kind !== 'remote') return;
    relatedTitle = item.name || '这件';
    remoteCat[source] = `related:${item.id}`;
    toggleRelated(false);
    viewerPushed = false;
    viewer.hidden = true;
    setViewing(false);
    renderCats();
    void renderGrid().then(() => { if (k >= 0) { const at = items.findIndex((x) => x.id === relatedItems[k]?.id); if (at >= 0) openViewer(at); } });
    wrap.scrollTop = 0;
  }

  // 排行、R18 的子分类（照 PinPix 的两排小标签）
  const RANK_SUB = [['day', '日榜'], ['week', '周榜'], ['month', '月榜'], ['rookie', '新人'], ['day_manga', '漫画'], ['day_male', '男性'], ['day_female', '女性'], ['week_original', '原创']];
  const R18_SUB = [['recommended', '推荐'], ['day_r18', '日榜'], ['week_r18', '周榜'], ['day_male_r18', '男性'], ['day_female_r18', '女性'], ['week_r18g', 'R18G']];
  const subMode = { ranking: 'day', r18: 'recommended' };
  function renderSub() {
    const cat = remoteCat.pixiv;
    const list = source === 'pixiv' && cat === 'ranking' ? RANK_SUB : (source === 'pixiv' && cat === 'r18' ? R18_SUB : null);
    subBar.hidden = !list;
    root?.classList.toggle('has-sub', Boolean(list));
    if (!list) return;
    subBar.replaceChildren(...list.map(([v, label]) => el('button', {
      type: 'button', class: `sp-chip-btn${subMode[cat] === v ? ' is-active' : ''}`,
      onclick: () => { subMode[cat] = v; renderSub(); void renderGrid(); wrap.scrollTop = 0; },
    }, label)));
  }

  async function loadPrefs() {
    try { const out = await api('/api/gallery/prefs'); if (out?.prefs) prefs = { ...prefs, ...out.prefs }; } catch { /* 用默认 */ }
  }

  async function setPref(patch, { reload = true } = {}) {
    const before = { ...prefs };
    prefs = { ...prefs, ...patch };
    renderSheet();
    try {
      const out = await api('/api/gallery/prefs', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(patch),
      });
      if (out?.prefs) prefs = { ...prefs, ...out.prefs };
    } catch (err) {
      prefs = before;
      toast(err?.message || '没存上', 'error');
    }
    renderSheet();
    if ('show_sensitive' in patch) {
      if (!prefs.show_sensitive && remoteCat.pixiv === 'r18') remoteCat.pixiv = 'recommended';
      renderCats();
    }
    if (!reload) return;
    // 列数只要重排；筛选和标识要重新载入这一类
    if ('columns' in patch && Object.keys(patch).length === 1) { layoutCols = 0; layoutGrid(); return; }
    if (source !== 'mine') void renderGrid();
  }
  const root = el('section', {
    class: 'sp-gal-posture',
    'aria-label': '看图',
  }, chrome, subRow, sheet, filterPanel, wrap, foot, viewer, quick, spot);

  function syncCurrent() {
    if (typeof getCurrent === 'function') currentSrc = String(getCurrent() || '');
  }

  // 刷新页面时如果正停在鉴赏那一格历史上，把标记去掉（不然返回要多按一次）
  try {
    if (history.state?.hkGalView) {
      const { hkGalView: _drop, ...rest } = history.state;
      history.replaceState(rest, '');
    }
  } catch { /* 改不了历史就算了 */ }

  renderCats();

  let resizeObs = null;
  if (typeof ResizeObserver === 'function') {
    resizeObs = new ResizeObserver(() => { if (tiles.length) layoutGrid(false); });
    resizeObs.observe(wrap);
  }

  function snapshot() {
    const item = viewer.hidden ? null : items[viewerIndex];
    return {
      revision,
      surface: 'gallery',
      viewing: !viewer.hidden,
      index: viewer.hidden ? (selIdx >= 0 ? selIdx : 0) : viewerIndex,
      item_id: item ? String(item.id ?? item.localKey ?? '') : '',
      name: item?.name || '',
      source,
      columns: columnCount(),
      faved: Boolean(item?.faved),
    };
  }

  async function command(action, args = {}, opts = {}) {
    const expected = opts.expectedRevision;
    if (expected != null && expected !== revision) {
      return { ok: false, reason: 'superseded', state: snapshot() };
    }
    try {
      // 搜图框开着：她 next/open/切来源先寄存，别冲正在打的字（）
      if (!spot.hidden && ['next', 'previous', 'open', 'source'].includes(action)) {
        pendingCommand = { action, args };
        if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
          window.__hkGalleryPendingCmd = pendingCommand;
        }
        return { ok: true, deferred: true, state: snapshot() };
      }
      if (!spot.hidden && action === 'close') {
        closeSpot({ flush: false });
        return { ok: true, state: snapshot() };
      }
      if (action === 'next') {
        if (viewer.hidden) {
          const idx = selIdx >= 0 ? selIdx : 0;
          if (items[idx]) openViewer(idx);
          else return { ok: false, reason: '没有可看的图', state: snapshot() };
        } else stepViewer(1);
      } else if (action === 'previous') {
        if (viewer.hidden) {
          const idx = selIdx >= 0 ? selIdx : 0;
          if (items[idx]) openViewer(idx);
          else return { ok: false, reason: '没有可看的图', state: snapshot() };
        } else stepViewer(-1);
      } else if (action === 'close') {
        if (!viewer.hidden) closeViewer();
      } else if (action === 'fav') {
        if (viewer.hidden) return { ok: false, reason: '没在鉴赏，没法收藏', state: snapshot() };
        await favCurrent();
      } else if (action === 'related') {
        if (viewer.hidden) return { ok: false, reason: '没在鉴赏', state: snapshot() };
        await toggleRelated(true);
        bump();
      } else if (action === 'columns') {
        const n = Number(args.columns ?? args.n);
        if (!Number.isFinite(n)) return { ok: false, reason: '列数无效', state: snapshot() };
        setColumns(n);
      } else if (action === 'source') {
        const next = String(args.source || '').trim();
        if (!['mine', 'pixiv', 'pinterest'].includes(next)) {
          return { ok: false, reason: '来源只能是 mine / pixiv / pinterest', state: snapshot() };
        }
        switchSource(next);
      } else if (action === 'open') {
        const want = String(args.item_id || args.id || '').trim();
        let idx = Number.isInteger(args.index) ? args.index : -1;
        if (want) idx = items.findIndex((it) => String(it.id ?? it.localKey) === want);
        if (idx < 0 || !items[idx]) return { ok: false, reason: '当前网格里没有这张', state: snapshot() };
        openViewer(idx);
      } else {
        return { ok: false, reason: `看图不支持 ${action}`, state: snapshot() };
      }
      return { ok: true, state: snapshot() };
    } catch (err) {
      return { ok: false, reason: err?.message || '执行失败', state: snapshot() };
    }
  }

  return {
    root,
    snapshot,
    command,
    invalidate() { bump(); },
    reveal() {
      live = true;
      syncCurrent();
      if (typeof onPresenceChange === 'function') onPresenceChange({ label: '看图' });
      void (async () => {
        await Promise.all([refreshGalleryIndex(), refreshTrash(), loadPrefs()]);
        renderCats();
        await renderGrid();
        setTimeout(centerActiveCat, 60);
      })();
    },
    /** 外壳的退栈键先问这里：鉴赏开着就先关鉴赏，回到网格。 */
    // 外壳在 window 捕获阶段先接 Esc / 后退键，只问这里「有没有要先关的一层」：小面板也算一层，
    // 不然开着「显示选项」按 Esc 会连看图一起退回上一页（docs/ux-ledger.md U05）
    hasBackLayer() { return onScreen() && (!viewer.hidden || !sheet.hidden || !filterPanel.hidden || !quick.hidden); },
    dismissBackLayer() {
      if (!sheet.hidden) { toggleSheet(false); return true; }
      if (!filterPanel.hidden) { filterOpen = false; renderFilter(); renderCats(); return true; }
      if (!quick.hidden) { closeQuick(); return true; }
      if (viewer.hidden) return false;
      if (!viewerInfo.hidden) { toggleInfo(false); return true; }   // 看大图时开着「信息」：先收信息，再按才回网格（docs/ux-ledger.md U44）
      closeViewer();
      return true;
    },
    /** 唤起说话栏时收起鉴赏（）；搜框开着只丢掉 pending 不关搜框（，说话栏应被挡住） */
    hushForConverse() {
      let did = false;
      if (!viewer.hidden) { closeViewer(); did = true; }
      if (!spot.hidden) {
        if (pendingCommand) {
          pendingCommand = null;
          if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
            window.__hkGalleryPendingCmd = null;
          }
          did = true;
        }
      }
      return did;
    },
    destroy() {
      live = false;
      setViewing(false);
      document.removeEventListener('keydown', onKey, true);
      window.removeEventListener('popstate', onPop);
      window.removeEventListener('hk-gallery-search', onSearchKey);
      window.removeEventListener('hk-shortcuts-change', syncSearchChord);
      document.removeEventListener('keyup', onKeyUp, true);
      window.removeEventListener('hashchange', onHash);
      resizeObs?.disconnect();
    },
  };
}

/** @deprecated 用 createGalleryView / #/space/gallery */
export function openWallpaperPicker(opts = {}) {
  console.warn('openWallpaperPicker 已退役：请走 #/space/gallery');
  return createGalleryView(opts);
}
