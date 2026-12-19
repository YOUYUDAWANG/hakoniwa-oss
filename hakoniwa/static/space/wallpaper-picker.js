// 看图画廊（wallpaper-picker.js）
// 2026-11-16 需求：「这些图片不止当做壁纸 也可以鉴赏」。浏览照 PinPix，点开全屏看，挂壁纸是明确动作。
// 同日续：「单独界面而不是弹窗」→ #/space/gallery；再续「参照 pinpix，全屏无缝，点开也是全屏」。
// 壁纸库来自 os.js，虹夏画作来自 GET /api/nijika/drawings。

import { createGallerySpotFocus, renderGallerySpotRows } from './gallery-spot-focus.js';
import { el, toast, api, post, confirmDialog } from '../lib.js';
import { getAllWallpapers } from './wallpaper-data.js';
import { spIcon } from './space-icons.js';
import { reduced as reduceMotion, run as motionRun } from './motion.js';
import { renderGallerySearchFilters } from './gallery-search-filters.js';
import { galleryReaderOptions, syncGalleryReaderOptions, createGalleryReaderScrollGuard } from './gallery-reader-controls.js';
import { firstGalleryTile, nextGalleryTile } from './gallery-navigation.js';
import { chooseWallpaper, localWallpaperSrc, WALLPAPER_KEY, DISMISS_KEY, resetVisibleWallpaper } from './wallpaper-choice.js';
import { formatChord, getBinding } from './space-shortcuts.js';
import { getResolvedSpaceAppearance } from './space-appearance.js';
import { nativeGalleryOn, createNativeGalleryProxy } from './gallery-native-proxy.js';
import { renderGalleryEmptyState, fetchGalleryFeed, createGalleryFeedCursor, createGalleryBoardPicker, formatGalleryRemoteError, remoteItem, pagesOf, loadGalleryImage, tileRatio, downloadGalleryItem } from './gallery-remote.js';
import { createGalleryDetail, buildTagMenuItems, createGalleryDrillController, createGalleryFeedFlow } from './gallery-detail.js';
import {
  MINE_ALL, MINE_WALLS, MINE_WORKS, MINE_SONG_ART, TRASH_CAT, MINE_CATS, THEME_LABELS, MINE_RENDER_BATCH,
  trashKey, atelierItem, wallItem, mergeMineWorks, matchMineItem, glyph,
  buildMineThemePanel, buildMineItems, createMineLoader, loadMineGridContent, mineViewNotes, createWallMigrator,
  isPermanentDeleteItem, runGalleryTrashAction, resetBrokenWalls,
} from './gallery-mine.js';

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

function isServerSrc(src) {
  return String(src || '').startsWith('/api/space/wallpaper/image');
}

/**
 * 整页看图姿态。current 可以是站内静态路径或服务端挂图 URL；onPick('') 表示回到默认。
 * @param {{ getCurrent?: () => string, defaultSrc?: string, onPick?: (src: string) => void, onPresenceChange?: (info: {label:string}) => void, onRevision?: () => void, onOpenAtelier?: () => void }} opts
 */
export function createGalleryView({ getCurrent = null, defaultSrc = '', onPick = null, onPresenceChange = null, onContinue = null, onRevision = null, onOpenAtelier = null } = {}) {
  // 开在 Mac 外壳里、外壳的原生看图开着：画面和操作都在外壳那边，这里只留一个代理。
  // 外壳层和虹夏的看图会话拿到的还是同一套接口，她照样看得到他在看哪张、照样能下指令。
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
  // 虹夏操纵用的状态版本：用户自己翻图/切源/收藏也会加一，旧指令作废（对齐听歌 engine.revision）
  let revision = 0;
  // 搜图框开着时她 next/open/切来源：先记着，合上搜框后再做，别冲掉正在打的字（ref）
  let pendingCommand = null;
  const bump = () => { revision += 1; try { onRevision?.(); } catch { /* */ } };
  const current = typeof getCurrent === 'function' ? String(getCurrent() || '') : '';
  const all = getAllWallpapers().filter((w) => w && w.src);
  let activeCat = MINE_ALL;
  let wallTheme = '';
  let shuffleSeed = 0;
  let themeOpen = false;
  let currentSrc = String(current || '');
  /** @type {any[]} */
  let items = [];
  const mine = createMineLoader(api);
  let viewerIndex = -1;
  let mounting = false;
  /** @type {Map<string, string>} local_key -> /api/gallery/media/N/image */
  const galleryUrls = new Map();
  const galleryDirectUrls = new Map();
  let live = false;
  // 鉴赏在浏览器历史里占一格：触控板左滑、鼠标侧键、浏览器返回都先退回网格，不离开看图页
  let viewerPushed = false;
  /** @type {Set<string>} 'wall:<壁纸 id>' / 'draw:<画作编号>' */
  const trashed = new Set();
  let deleting = false;
  let confirming = false;
  let ignorePop = false;
  /** @type {HTMLElement[]} */
  let tiles = [];
  let layoutCols = 0;
  /** @type {HTMLElement[]} */
  let colEls = [];
  let colHeights = [];

  // —— PinPix 的两个来源（2026-11-16 用户「把我的pinpix的那些都接进来」，年轮 ref）——
  // source：mine 壁纸库和她画的；pixiv；pinterest（拼趣）。登录态由 PinPix 设置里「同步到箱庭」送来。
  let source = 'mine';
  let mineQ = '';   // 「我的图」本页速查（/）：按名字筛网格；以前 openSpot 对 mine 直接 return，按 / 没反应
  const remoteCat = { pixiv: 'recommended', pinterest: 'home' };
  const remoteQ = { pixiv: '', pinterest: '' };
  let remoteNext = '';
  let remoteLoading = false;
  let remoteFailed = false;
  const remoteFeed = createGalleryFeedCursor();
  let remoteGen = 0;
  let remoteAbort = null;
  /** @type {Record<string, {connected: boolean, label?: string}>} */
  let sourceStatus = {};
  let sourceStatusError = '';
  let faving = false;
  // 看图偏好（照 PinPix 的设置；存在服务器，各设备共用）
  let prefs = { columns: 0, hide_ai: false, show_sensitive: false, badge_ai: true, badge_saved: true, private_fav: false,
    muted_works: [], muted_authors: [], muted_tags: [], dbl_fav: true,
    reader_mode: 'hlist', reader_gap: 'small', reader_fit: 'width', reader_width: '100', reader_auto: '3',
    reader_thumbs: true, reader_first_alone: true, reader_next: false };
  let confirmedPrefs = prefs;
  let prefsWriteTail = Promise.resolve();
  let prefsRevision = 0;
  const pendingPrefs = new Set();
  // pixiv 搜索筛选（照 PinPix 的搜索筛选；只在这次打开期间记着）
  const searchOpts = { target: 'tag', sort: 'popular_desc', since: '', min_bm: '', no_ai: '' };
  let filterOpen = false;

  const catBar = el('div', { class: 'sp-wall-cats', role: 'tablist', 'aria-label': '看图分类' });
  const boardPicker = createGalleryBoardPicker(catBar, { visible: () => source === 'pinterest', onChange: renderCats });
  // 搜索：照 macOS 照片工具条——点了或按本页速查键（默认 /）弹出 Spotlight；角标跟快捷键设置走，别写死 /
  const searchKbd = el('kbd', {}, formatChord(getBinding('global.search') || '/'));
  const searchBtn = el('button', {
    type: 'button', class: 'gx-glass gx-search', hidden: true,
    onclick: (ev) => { ev.stopPropagation(); openSpot(ev.currentTarget); },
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
  const authorBanner = el('div', { class: 'gx-author-banner', hidden: true });
  const emptyNote = el('div', { class: 'sp-wall-empty', hidden: true });
  const setEmptyState = (msg = '', opts = {}) => renderGalleryEmptyState(emptyNote, msg, { onRetry: () => { void renderGrid(); }, ...opts });
  const moreMark = el('div', { class: 'sp-wall-more', 'aria-hidden': 'true' });
  const moreNote = el('div', { class: 'sp-wall-empty', hidden: true });
  const wrap = el('div', { class: 'sp-wall-wrap' }, emptyNote, authorBanner, grid, moreMark, moreNote);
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
  const imageRetry = el('button', {
    type: 'button', class: 'sp-wall-retry gx-image-retry', hidden: true,
    onclick: () => {
      if (readingActive()) displayedReaderPages().forEach(i => {
        if (rImgs[i]?.dataset.failed) ensurePage(i, { retry: true });
      });
      else loadViewerImage(currentViewerItem());
    },
  }, '图片没载入 · 重试');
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
  const dlBtn = el('button', { type: 'button', class: 'gx-icon', 'aria-label': '下载（D）', onclick: () => { const it = currentViewerItem(); if (it) void download(it, viewerPage); } }, glyph('download'));
  const moreBtn = el('button', { type: 'button', class: 'gx-icon', 'aria-label': '更多',
    onclick: (ev) => { ev.stopPropagation(); const r = moreBtn.getBoundingClientRect(); openQuickItem(currentViewerItem(), r.right - 220, r.bottom + 8, viewerPage, drill.isDrilled ? -1 : viewerIndex); } }, glyph('more'));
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
  const continueBtn = el('button', { type: 'button', class: 'sp-gal-link-btn', hidden: true }, '在画桌里接着改');
  let continuing = false;
  const viewerBackLabel = el('span', {}, '返回');
  const viewerBackBtn = el('button', { type: 'button', class: 'gx-glass gx-back', 'aria-label': '返回（Esc）', onclick: () => popOrCloseViewer() }, glyph('back'), viewerBackLabel);
  const viewerGridBtn = el('button', { type: 'button', class: 'gx-glass gx-back-grid', hidden: true, 'aria-label': '回到网格', onclick: () => closeViewer({ closeAll: true }) }, '回网格');
  const drill = createGalleryDrillController({ getMainItems: () => items, backLabel: viewerBackLabel, gridBtn: viewerGridBtn });
  const currentViewerList = () => drill.currentList();
  const currentViewerItem = () => drill.currentItem(viewerIndex);
  const heroStage = el('div', { class: 'gx-hero-stage' },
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
    imageRetry,
  );
  const viewer = el('div', {
    class: 'sp-gal-viewer',
    hidden: true,
    role: 'dialog',
    'aria-modal': 'true',
    'aria-label': '鉴赏', tabindex: '-1',
  },
    el('div', { class: 'sp-gal-viewer-bar gx-vtop' },
      el('div', { class: 'gx-vleft' }, viewerBackBtn, viewerGridBtn),
      el('div', { class: 'gx-vtitle', onclick: () => { if (viewer.scrollTop > 20) viewer.scrollTo({ top: 0, behavior: reduceMotion() ? 'auto' : 'smooth' }); } }, viewerCaption),
      el('div', { class: 'gx-glass gx-vactions' }, continueBtn, useBtn, delBtn, readerBtn, autoBtn, linkBtn, dlBtn, relatedBtn, infoBtn, favBtn, moreBtn)),
    heroStage,
  );
  const detail = createGalleryDetail({
    viewer,
    viewerImg,
    getPrefs: () => prefs,
    isAllowed: (it) => !isMuted(it) && (!prefs.hide_ai || !it.ai) && (prefs.show_sensitive || !it.sensitive),
    pagesOf,
    makeImage: tileImg,
    onSearchTag: (tag, { exact = false } = {}) => {
      if (source !== 'mine') feedFlow.push();
      closeViewer({ closeAll: true, instant: true });
      if (source === 'pixiv') searchOpts.target = exact ? 'exact' : 'tag';
      runSearch(tag);
    },
    onTagMenu: (tagItem, x, y, trigger) => {
      openMenu(buildTagMenuItems({
        tagItem,
        source,
        onSearchTag: (name, opts) => {
          if (source !== 'mine') feedFlow.push();
          closeViewer({ closeAll: true, instant: true });
          if (source === 'pixiv') searchOpts.target = opts?.exact ? 'exact' : 'tag';
          runSearch(name);
        },
        onMuteTag: (name) => { void mute('tag', name, `标签 #${name}`); },
        toast,
      }), x, y, trigger);
    },
    onOpenAuthor: (info) => { feedFlow.openAuthor(info); },
    onFollowChanged: (authorId, followed) => { syncAuthorFollowState(authorId, followed); },
    onDrill: (list, idx) => { drillViewer(list, idx); },
    onOpenRelatedGrid: () => { openRelatedFeed(); },
    onCardMenu: (it, x, y) => { openQuickItem(it, x, y, 0, -1); },
    toast,
  });
  const viewerInfo = detail.infoAside;
  const relatedPanel = detail.relatedSection;
  viewer.append(detail.root);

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
  /** 翻到下一张/上一张：支持随时打断，连按方向键直接取消前一段退场动画落定下一张（motion-1） */
  let slideSeq = 0;
  async function slideTo(dir, fromDx = 0) {
    if (viewer.hidden) return;
    if (readingActive()) { stepViewer(dir); return; }
    const seq = ++slideSeq;
    const w = viewer.clientWidth || 1000;
    const anims = typeof viewerFrame.getAnimations === 'function' ? viewerFrame.getAnimations() : [];
    for (const a of anims) { try { a.cancel(); } catch { /* ignore */ } }
    if (reduceMotion() || anims.length) { viewerFrame.style.transform = ''; viewerFrame.style.opacity = ''; stepViewer(dir); return; }
    try {
      await motionRun(viewerFrame, [{ transform: `translateX(${fromDx}px)` }, { transform: `translateX(${-dir * w * 0.6}px)`, opacity: 0 }], { ease: 'in', dur: 1, id: 'gal-slide-out' })?.finished;
    } catch { /* 被打断就直接换 */ }
    if (seq !== slideSeq || viewer.hidden) return;
    viewerFrame.style.transform = '';
    stepViewer(dir);
    motionRun(viewerFrame, [{ transform: `translateX(${dir * w * 0.25}px)`, opacity: 0 }, { transform: 'none', opacity: 1 }], { ease: 'out', dur: 1, id: 'gal-slide-in' });
  }

  viewer.addEventListener('pointerdown', (ev) => {
    if (ev.target.closest('.gx-detail')) return;
    if (readingActive() && ev.target.closest('.gx-reader')) return;   // 阅读器里用原生滚动和点击分区，不接拖拽手势
    if (ev.button > 0 || ev.target.closest('button, a, input, video, .sp-gal-viewer-bar')) return;   // 视频上的拖动是拖进度条
    if (zoom.s === 1 && viewer.scrollTop > 4) return;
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
    if (zoom.s === 1 && !drag.axis && Math.hypot(dx, dy) > 6 && Math.abs(dy) > Math.abs(dx) && dy < 0) {
      // 在首屏手指上推：交给原生竖向滚动进入下方详情区，不锁指针
      drag = null;
      pointers.delete(ev.pointerId);
      return;
    }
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
    if (d.axis === 'y' && (d.dy > 110 || (d.dy > 30 && d.dy / dt > 0.6))) { popOrCloseViewer(); return; }
    settleFrame();
  }
  viewer.addEventListener('pointerup', endPointer);
  viewer.addEventListener('pointercancel', (ev) => { pointers.delete(ev.pointerId); drag = null; settleFrame(); });

  // 不动鼠标两秒半，按钮和说明条淡出、光标藏起来，只剩图；停在下方详情区时不隐藏
  let idleTimer = 0;
  function wake() {
    viewer.classList.remove('is-idle');
    clearTimeout(idleTimer);
    if (viewer.scrollTop > 40) return;
    idleTimer = setTimeout(() => {
      if (!viewer.hidden && viewer.scrollTop <= 40 && !viewer.querySelector('.sp-gal-viewer-bar:hover')) viewer.classList.add('is-idle');
    }, 2500);
  }
  viewer.addEventListener('pointermove', (ev) => { if (ev.pointerType === 'mouse') wake(); });
  viewer.addEventListener('scroll', () => {
    if (viewer.hidden) return;
    const inDetail = viewer.scrollTop > 48;
    viewer.classList.toggle('is-detail', inDetail);
    if (inDetail) {
      viewer.classList.remove('is-idle', 'is-bare');
      clearTimeout(idleTimer);
      infoBtn.classList.add('is-on');
      detail.ensureRemoteLoaded();
      const relTop = relatedPanel.offsetTop || (viewer.clientHeight * 0.9);
      const inRel = !relatedPanel.hidden && viewer.scrollTop + viewer.clientHeight * 0.6 > relTop;
      relatedBtn.classList.toggle('is-on', inRel);
    } else if (!viewer.classList.contains('is-info') && !viewer.classList.contains('is-related')) {
      infoBtn.classList.remove('is-on');
      relatedBtn.classList.remove('is-on');
    }
  }, { passive: true });

  /** 这一点是不是落在图上（按坐标判断，不靠事件目标） */
  function onImage(ev) {
    const r = viewerImg.getBoundingClientRect();
    return ev.clientX >= r.left && ev.clientX <= r.right && ev.clientY >= r.top && ev.clientY <= r.bottom;
  }
  // 单击进出裸图；开着「双击收藏」时把单击推迟一拍，否则双击的第一下会先闪工具条
  let bareTimer = 0;
  viewer.addEventListener('click', (ev) => {
    if (suppressClick) { suppressClick = false; return; }
    if (ev.target.closest('button, a, video, .sp-gal-viewer-bar, .gx-detail')) return;
    if (onImage(ev)) {
      const item = currentViewerItem();
      if (prefs.dbl_fav && item?.kind === 'remote' && zoom.s === 1) {
        const tappedRevision = revision; clearTimeout(bareTimer);
        bareTimer = setTimeout(() => { if (!viewer.hidden && revision === tappedRevision && zoom.s === 1) viewer.classList.toggle('is-bare'); }, 280);
        return;
      }
      viewer.classList.toggle('is-bare');
      return;
    }
    if (zoom.s > 1) { resetZoom(); return; }
    if (viewer.scrollTop > 48) { toggleInfo(false); return; }
    popOrCloseViewer();
  });
  viewer.addEventListener('dblclick', (ev) => {
    if (ev.target.closest('video, .gx-detail') || !onImage(ev)) return;
    ev.preventDefault();
    clearTimeout(bareTimer);
    const item = currentViewerItem();
    // 双击收藏（PinPix）；设置里关掉「双击收藏」就是双击放大。我的图没有收藏，双击放大
    if (prefs.dbl_fav && item?.kind === 'remote' && zoom.s === 1) {
      heartBurst(ev.clientX, ev.clientY);
      if (!item.faved) void favItem(item);
      return;
    }
    if (zoom.s > 1) resetZoom();
    else zoomAt(ev.clientX, ev.clientY, 2.5);
  });
  // 触控板：捏合缩放；放大时两指平移；顶部横向划翻页；纵向滚动直接平滑进出下方详情与相似瀑布流
  let wheelX = 0;
  let wheelLock = 0;
  viewer.addEventListener('wheel', (ev) => {
    if (viewer.hidden || ev.target.closest('.sp-gal-viewer-bar')) return;
    if (ev.target.closest('.gx-detail')) return;
    if (readingActive() && !ev.ctrlKey && viewer.scrollTop <= 2) {
      if (ev.target.closest('.gx-reader-bar, .gx-rset')) return;
      const m = rMode();
      if (m === 'scroll') return;
      if (m === 'hlist') {
        // 横向滚动走连续阅读，纯向下滚轮在到达/主动探索时允许进入下方详情
        if (Math.abs(ev.deltaX) >= Math.abs(ev.deltaY)) {
          ev.preventDefault();
          readerTrack.scrollLeft += ev.deltaX * (isRtlMode(m) ? -1 : 1);
          return;
        }
        return;
      }
      if (Math.abs(ev.deltaX) > Math.abs(ev.deltaY) && Math.abs(ev.deltaX) >= 25) {
        ev.preventDefault();
        if (performance.now() < wheelLock) return;
        wheelLock = performance.now() + 350;
        void slideTo(ev.deltaX > 0 ? 1 : -1);
      }
      return;
    }
    if (ev.ctrlKey) {
      ev.preventDefault();
      zoomAt(ev.clientX, ev.clientY, zoom.s * Math.exp(-ev.deltaY / 100));
      if (zoom.s < 1.02) resetZoom();
      return;
    }
    if (zoom.s > 1) { ev.preventDefault(); zoom.x -= ev.deltaX; zoom.y -= ev.deltaY; applyZoom(); return; }
    // 在顶部横向滑：翻上一张/下一张；纵向滚交给原生容器平滑露出下方详情与相似作品
    if (viewer.scrollTop <= 4 && Math.abs(ev.deltaX) > Math.abs(ev.deltaY) * 1.2) {
      ev.preventDefault();
      if (performance.now() < wheelLock) return;
      wheelX += ev.deltaX;
      if (Math.abs(wheelX) > 70) {
        const dir = wheelX > 0 ? 1 : -1;
        wheelX = 0;
        wheelLock = performance.now() + 420;
        void slideTo(dir);
      }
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
  function prefetchAround() {
    const list = currentViewerList();
    const item = list[viewerIndex];
    if (!item) return;
    const pages = pagesOf(item);
    // 直接预取前后各 1 张大图，不再先垫小图
    if (viewerPage + 1 < pages.length) {
      const np = pages[viewerPage + 1];
      warm(np.full || np.reg || np.src);
    }
    const next = list[viewerIndex + 1];
    if (next && !next.video) { const p = pagesOf(next)[0]; warm(p.full || p.reg || p.src); }
    const prev = list[viewerIndex - 1];
    if (prev && !prev.video) { const p = pagesOf(prev)[0]; warm(p.full || p.reg || p.src); }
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

  function tileImg(src, extra = {}) {
    const { fallback, ...attrs } = extra;
    const img = el('img', { alt: '', loading: 'lazy', decoding: 'async', draggable: 'false', referrerPolicy: 'no-referrer', ...attrs });
    const done = () => img.classList.add('is-loaded');
    img.addEventListener('load', done, { once: true });
    img.addEventListener('error', () => { if (fallback && !img.dataset.fb) { img.dataset.fb = '1'; img.src = fallback; } else done(); });
    img.src = src;
    return img;
  }

  // —— 打开和关上：图从格子里放大到全屏，关上时缩回原来那一格（View Transitions）——
  function heroOf(idx) { return tiles[idx]?.querySelector('img') || null; }
  function morph(update, hero) {
    if (typeof document.startViewTransition !== 'function' || reduceMotion() || !hero) { update(); return; }
    try {
      const vt = document.startViewTransition(update);
      vt.ready?.catch?.(() => {});
      vt.finished.catch(() => {}).finally(() => {
        hero.style.viewTransitionName = '';
        viewerImg.style.viewTransitionName = '';
      });
    } catch {
      update();
    }
  }

  function markInUse(item) {
    if (item.kind === 'wall') return item.src === currentSrc || Boolean(item.localSrc && item.localSrc === currentSrc);
    if (item.kind === 'atelier' || item.kind === 'render') return false;   // 挂上以后服务端壁纸是一份拷贝，认不出是哪张；按钮不显示「已是背景」
    if (!isServerSrc(currentSrc) || !mine.st.drawings.length) return false;
    const latest = mine.st.drawings.reduce((a, b) => {
      if (!a) return b;
      if (!b.mounted_at) return a;
      if (!a.mounted_at) return b;
      return a.mounted_at >= b.mounted_at ? a : b;
    }, null);
    return Boolean(latest && latest.id === item.id && latest.mounted_at);
  }

  function syncCatOverflow() {
    if (typeof requestAnimationFrame !== 'function') return;
    requestAnimationFrame(() => {
      const over = catBar.scrollWidth > catBar.clientWidth + 2;
      catBar.classList.toggle('is-scrollable', over);
    });
  }

  // 上下文轻辅助钮：「全部」时为「随机逛逛 / 换一批」；「壁纸」时为「主题 ▾」
  const mineToolBtn = el('button', {
    type: 'button',
    class: 'gx-glass gx-tool',
    hidden: true,
    onclick: (ev) => {
      ev.stopPropagation();
      if (activeCat === MINE_ALL) {
        shuffleSeed = (Date.now() ^ Math.floor(Math.random() * 0x7fffffff)) >>> 0 || 1;
        renderCats();
        void renderGrid();
        wrap.scrollTop = 0;
        return;
      }
      if (activeCat === MINE_WALLS) {
        toggleThemePanel();
      }
    },
  });
  const themePanel = el('div', {
    class: 'gx-theme-panel gx-glass',
    hidden: true,
    role: 'menu',
    'aria-label': '壁纸主题',
  });
  themePanel.addEventListener('click', (ev) => ev.stopPropagation());

  function positionThemePanel() {
    if (themePanel.hidden) return;
    const r = mineToolBtn.getBoundingClientRect();
    const vw = window.innerWidth || 1200;
    const pw = Math.min(248, vw - 24);
    const left = Math.max(12, Math.min(r.left, vw - pw - 12));
    themePanel.style.left = `${Math.round(left)}px`;
    themePanel.style.top = `${Math.round(r.bottom + 8)}px`;
  }

  function renderThemePanel() {
    buildMineThemePanel(themePanel, {
      allWalls: all,
      trashed,
      wallTheme,
      el,
      checkGlyph: () => glyph('check'),
      onPick: (id) => {
        wallTheme = id;
        toggleThemePanel(false);
        closeViewer();
        renderCats();
        void renderGrid();
        wrap.scrollTop = 0;
      },
    });
  }

  function toggleThemePanel(force) {
    const open = force ?? themePanel.hidden;
    themeOpen = open;
    themePanel.hidden = !open;
    mineToolBtn.classList.toggle('is-open', open);
    if (open) {
      toggleSheet(false);
      renderThemePanel();
      positionThemePanel();
    }
  }

  function syncMineTool() {
    const showAllShuffle = source === 'mine' && !mineQ && activeCat === MINE_ALL;
    const showWallTheme = source === 'mine' && !mineQ && activeCat === MINE_WALLS;
    if (!showWallTheme && themeOpen) toggleThemePanel(false);
    if (showAllShuffle) {
      mineToolBtn.hidden = false;
      mineToolBtn.classList.toggle('is-active', Boolean(shuffleSeed));
      mineToolBtn.setAttribute('aria-label', shuffleSeed ? '再随机换一批' : '随机逛逛');
      mineToolBtn.replaceChildren(glyph('shuffle'), el('span', {}, shuffleSeed ? '换一批' : '随机逛逛'));
    } else if (showWallTheme) {
      mineToolBtn.hidden = false;
      mineToolBtn.classList.toggle('is-active', Boolean(wallTheme));
      const label = wallTheme ? (THEME_LABELS[wallTheme] || '主题') : '主题';
      mineToolBtn.setAttribute('aria-label', `筛选壁纸主题：${label}`);
      mineToolBtn.replaceChildren(el('span', {}, label), glyph('chevronDown'));
    } else {
      mineToolBtn.hidden = true;
      mineToolBtn.classList.remove('is-active', 'is-open');
    }
  }

  const SOURCES = [['mine', '我的图'], ['pixiv', 'pixiv'], ['pinterest', '拼趣']];
  // 顺序照 PinPix：推荐 关注 排行 动图 R18 漫画，再加我的收藏；R18 只在设置里打开「显示敏感作品」后出现
  const PIXIV_CATS = [['recommended', '推荐'], ['follow', '关注'], ['ranking', '排行'], ['ugoira', '动图'], ['r18', 'R18'], ['manga', '漫画'], ['bookmarks', '收藏']];

  function remoteCats() {
    if (source === 'pixiv') {
      return PIXIV_CATS.filter(([id]) => id !== 'r18' || prefs.show_sensitive).map(([id, label]) => ({ id, label }));
    }
    return [{ id: 'home', label: '推荐' }, ...boardPicker.items().map((b) => ({ id: `board:${b.id}`, label: b.name || '画板' }))];
  }

  function switchSource(next) {
    if (next === source) return;
    feedFlow.clear();
    source = next;
    bump();
    filterOpen = false;
    toggleThemePanel(false);
    renderFilter();
    closeViewer({ closeAll: true });
    renderCats();
    void renderGrid();
    wrap.scrollTop = 0;
  }

  function renderCats() {
    if (activeCat === TRASH_CAT && !trashed.size) activeCat = MINE_ALL;
    const srcBtns = SOURCES.map(([id, label]) => el('button', {
      type: 'button',
      class: `sp-chip-btn sp-gal-src${source === id ? ' is-active' : ''}`,
      'aria-pressed': String(source === id),
      onclick: () => switchSource(id),
    }, label));
    srcBar.replaceChildren(...srcBtns);
    renderSub();
    feedFlow.syncBackBtn();
    feedFlow.renderBanner();
    if (root) root.dataset.source = source;   // 远程来源时左下角「换回默认」「迁相册」藏起来
    searchBtn.hidden = false;   // 我的图也能 / 搜（ref Spotlight）；以前 mine 把搜索胶囊藏掉
    syncMineTool();
    if (source !== 'mine') {
      const curCat = String(remoteCat[source] || '');
      const authorTab = curCat.startsWith('author:')
        ? [el('button', { type: 'button', role: 'tab', class: 'sp-chip-btn is-active', 'aria-selected': 'true' }, `画师：${(feedFlow.authorMeta?.name || curCat.slice(7)).slice(0, 12)}`)]
        : [];
      const relatedTab = curCat.startsWith('related:')
        ? [el('button', { type: 'button', role: 'tab', class: 'sp-chip-btn is-active', 'aria-selected': 'true' }, `相似：${relatedTitle.slice(0, 12)}`)]
        : [];
      const searchTab = curCat === 'search' && remoteQ[source]
        ? [el('button', { type: 'button', role: 'tab', class: 'sp-chip-btn is-active', 'aria-selected': 'true',
          onclick: (ev) => { ev.stopPropagation(); openSpot(ev.currentTarget); } }, `「${remoteQ[source]}」`)]
        : [];
      catBar.replaceChildren(...authorTab, ...relatedTab, ...searchTab, ...remoteCats().map((c) => el('button', {
        type: 'button',
        role: 'tab',
        class: `sp-chip-btn${remoteCat[source] === c.id ? ' is-active' : ''}`,
        'aria-selected': String(remoteCat[source] === c.id),
        'data-pin-board': c.id.startsWith('board:'),
        onclick: () => {
          feedFlow.clear();
          remoteCat[source] = c.id;
          closeViewer({ closeAll: true });
          renderCats(); centerActiveCat();
          void renderGrid();
          wrap.scrollTop = 0;
        },
      }, c.label)), ...(source === 'pinterest' ? boardPicker.controls() : []));
      syncCatOverflow();
      return;
    }
    if (activeCat === TRASH_CAT) {
      catBar.replaceChildren(
        el('button', {
          type: 'button', role: 'tab', class: 'sp-chip-btn is-active', 'aria-selected': 'true',
        }, `已删除 ${trashed.size}`),
        el('button', {
          type: 'button', class: 'sp-chip-btn',
          onclick: () => { activeCat = MINE_ALL; closeViewer(); renderCats(); void renderGrid(); wrap.scrollTop = 0; },
        }, '返回图库'),
      );
      syncCatOverflow();
      return;
    }
    const mineFilter = mineQ
      ? [el('button', {
        type: 'button', role: 'tab', class: 'sp-chip-btn is-active', 'aria-selected': 'true',
        onclick: (ev) => { ev.stopPropagation(); openSpot(ev.currentTarget); },
      }, `「${mineQ}」`),
      el('button', {
        type: 'button', class: 'sp-chip-btn',
        onclick: () => { mineQ = ''; renderCats(); void renderGrid(); wrap.scrollTop = 0; },
      }, '清除')]
      : [];
    catBar.replaceChildren(...mineFilter, ...MINE_CATS.map((c) => el('button', {
      type: 'button',
      role: 'tab',
      class: `sp-chip-btn${!mineQ && activeCat === c.id ? ' is-active' : ''}`,
      'aria-selected': String(!mineQ && activeCat === c.id),
      onclick: () => {
        if (mineQ) mineQ = '';
        if (c.id === MINE_ALL && activeCat === MINE_ALL && shuffleSeed) {
          shuffleSeed = 0;
        }
        activeCat = c.id;
        toggleThemePanel(false);
        closeViewer();
        renderCats(); centerActiveCat();
        void renderGrid();
        wrap.scrollTop = 0;
      },
    }, c.label)));
    syncCatOverflow();
  }
  function centerActiveCat() {
    const a = live && catBar.scrollWidth > catBar.clientWidth ? catBar.querySelector('.is-active') : null;
    if (!a) return;
    const br = catBar.getBoundingClientRect(), ar = a.getBoundingClientRect();
    if (br.width && ar.width) catBar.scrollLeft = Math.max(0, Math.min(catBar.scrollLeft + ar.left - br.left - (br.width - ar.width) / 2, catBar.scrollWidth - catBar.clientWidth));
  }

  async function loadSongArt({ more = false } = {}) {
    if (more && (mine.st.songArtLoading || !mine.st.songArtNext)) return;
    foot.classList.add('is-busy');
    countNote.textContent = more ? '正在加载更多曲绘…' : '正在加载曲绘…';
    const res = await mine.loadSongArtPage({ more });
    if (!mine.st.songArtLoading) foot.classList.remove('is-busy');
    if (res.stale || source !== 'mine' || activeCat !== MINE_SONG_ART || mineQ || !more) return;
    if (!res.error && res.fresh.length) {
      items = items.concat(res.fresh.map(atelierItem));
      appendMineBatch();
    }
    paintMineStatus();
    // 请求失败后保留已读结果与游标，下一次由用户点重试，不让观察器形成循环。
    if (!res.error && (tiles.length < items.length || mine.st.songArtNext)) recheckMore();
  }

  function buildItems() {
    items = buildMineItems({
      activeCat, mineQ, wallTheme, shuffleSeed,
      allWalls: all, galleryUrls, galleryDirectUrls, trashed,
      worksImages: mine.st.worksImages,
      drawings: mine.st.drawings,
      renders: mine.st.renders,
      featuredSongArt: mine.st.featuredSongArt,
      songArtImages: mine.st.songArtImages,
      mineSearchSongArt: mine.st.mineSearchSongArt,
    });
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

  /** 鉴赏里删掉（或在「已删除」里恢复）当前这张：曲绘/画作直接永久删除并移出谷歌相册「箱庭」，壁纸走回收站可撤销。 */
  async function toggleTrashCurrent(targetIdx = viewerIndex, originTile = null) {
    const item = items[targetIdx];
    if (!item || deleting || confirming || item.kind === 'render' || item.kind === 'remote') return;
    const targetKey = trashKey(item);
    await runGalleryTrashAction({
      item, restoring: activeCat === TRASH_CAT, viewer, delBtn, useBtn, confirmDialog, api, toast, mineSt: mine.st, setTrashed,
      fallbackTile: originTile || (viewer.hidden ? (tiles[targetIdx] || null) : null),
      isSameTarget: () => items[targetIdx] === item && trashKey(items[targetIdx]) === targetKey,
      onConfirmState: (v) => { confirming = v; syncViewer(); },
      onDeleteState: (v) => { if (v) viewerIndex = targetIdx; deleting = v; if (v || !viewer.hidden) syncViewer(); },
      onAfterMutation: async () => {
        const at = viewerIndex, wasCat = activeCat;
        renderCats();
        await renderGrid();
        if (!items.length || activeCat !== wasCat) closeViewer();
        else viewerIndex = Math.min(at, items.length - 1);
      },
      showUndoToast: (msg) => toast(msg, 'ok', {
        action: {
          label: '撤销',
          run: () => void setTrashed(item, false).then(() => { renderCats(); return renderGrid(); }).then(() => syncViewer()).catch((err) => toast(err?.message || '没撤销成', 'error')),
        },
      }),
      getAfterFocusNode: () => tiles[viewerIndex] || catsBar.querySelector('.sp-chip-btn.is-active'),
    });
  }

  const { refreshGalleryIndex, migrateWalls } = createWallMigrator({
    api, toast, allWalls: all, galleryUrls, galleryDirectUrls, migrateBtn, onDone: () => renderGrid(),
  });
  migrateBtn.addEventListener('click', () => { void migrateWalls(); });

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
    try {
      const out = await api('/api/gallery/sources');
      sourceStatus = out || {};
      sourceStatusError = '';
    } catch (err) {
      sourceStatusError = err?.message || '来源状态暂时读不到';
    }
  }

  function feedUrl(nxt = '') {
    const cat = remoteCat[source];
    const feed = cat.startsWith('board:') ? 'board'
      : (cat.startsWith('related:') ? 'related'
        : (cat.startsWith('author:') ? 'author' : cat));
    const qs = new URLSearchParams({ source, feed });
    if (cat.startsWith('board:')) qs.set('board', cat.slice(6));
    if (cat.startsWith('related:')) qs.set('id', cat.slice(8));
    if (cat.startsWith('author:')) {
      qs.set('author_id', cat.slice(7));
      qs.set('mode', feedFlow.authorMode || 'all');
    }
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

  function cancelRemote({ bump = false, resetBusy = false } = {}) {
    if (bump) ++remoteGen;
    try { remoteAbort?.abort(); } catch { /* ignore */ }
    remoteAbort = null;
    if (resetBusy) { remoteLoading = false; foot.classList.remove('is-busy'); }
  }

  async function loadRemote({ more = false } = {}) {
    // 接着翻页时正在载入就不重复要；换分类、换来源是新的一份，旧的那次立刻中止并作废（gen 变了它回来也不往上贴）。
    // 原来换分类时上一类的下一页还没回来就直接跳过，旧的翻页游标还会被拿去要新分类，回 502、页面空着（2026-11-16 实测）。
    if (more && (remoteLoading || !remoteNext)) return;
    const gen = more ? remoteGen : ++remoteGen;
    if (!more) {
      cancelRemote();
      remoteAbort = typeof AbortController === 'function' ? new AbortController() : null;
      items = []; tiles = []; remoteNext = ''; remoteFailed = false;
      remoteFeed.reset();
      layoutCols = 0; layoutGrid();
      setEmptyState('');
    }
    renderGalleryEmptyState(moreNote);
    if (!remoteAbort && typeof AbortController === 'function') remoteAbort = new AbortController();
    remoteLoading = true;
    foot.classList.add('is-busy');
    countNote.textContent = '正在载入…';
    try {
      const cursor = more ? remoteNext : '';
      const out = await fetchGalleryFeed(feedUrl(cursor), remoteAbort?.signal);
      if (gen !== remoteGen) return;
      const { fresh, next, repeated } = remoteFeed.accept(out, cursor, (it) =>
        (!prefs.hide_ai || !it.ai) && (prefs.show_sensitive || remoteCat[source] === 'r18' || !it.sensitive) && !isMuted(it));
      const start = items.length;
      items = items.concat(fresh);
      const added = fresh.map((it, k) => remoteTile(it, start + k));
      tiles = tiles.concat(added);
      remoteNext = next;
      remoteFailed = false;
      appendTiles(added);
      const cycleMessage = '图源返回了重复页，已停止自动翻页。';
      setEmptyState(items.length ? '' : (repeated ? cycleMessage : remoteCat[source] === 'search' ? '没搜到' : '这里还没有图'));
      if (repeated && items.length) renderGalleryEmptyState(moreNote, cycleMessage);
    } catch (err) {
      if (err?.name === 'AbortError' || gen !== remoteGen) return;
      const message = formatGalleryRemoteError(err, source);
      if (more) {
        remoteFailed = true;
        renderGalleryEmptyState(moreNote, message, { retry: true, onRetry: () => wantMore({ manual: true }) });
      }
      else setEmptyState(message, { retry: true });
      return;
    } finally {
      if (gen === remoteGen) {
        remoteLoading = false;
        foot.classList.remove('is-busy');
        countNote.textContent = '';
      }
    }
    // 筛掉的多、没铺满，就接着要下一页；失败时留在同一游标等重试。
    if (remoteNext) recheckMore();
  }

  function mineTile(item, idx) {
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
      item.video ? tileVideo(item.src) : tileImg(item.thumb || item.src, item.thumbFallback ? { fallback: item.thumbFallback } : {}),
      item.video ? el('span', { class: 'sp-wall-badge is-anim' }, '视频') : null,
      inUse ? el('span', { class: 'sp-wall-badge' }, '在用') : null,
    );
  }

  let gridRenderEpoch = 0;
  async function renderGrid({ retryPartial = false } = {}) {
    const epoch = ++gridRenderEpoch;
    renderGalleryEmptyState(moreNote);
    if (source !== 'mine' || !mineQ) void mine.loadMineSearch('');
    if (source !== 'mine') {
      if (!sourceStatus[source]) await loadSourceStatus();
      if (epoch !== gridRenderEpoch) return;
      const st = sourceStatus[source];
      if (!st && sourceStatusError) {
        cancelRemote({ bump: true, resetBusy: true });
        items = []; tiles = []; layoutCols = 0; layoutGrid();
        countNote.textContent = '';
        setEmptyState(sourceStatusError, { retry: true });
        return;
      }
      if (!st?.connected) {
        cancelRemote({ bump: true, resetBusy: true });
        items = []; tiles = []; layoutCols = 0; layoutGrid();
        countNote.textContent = source === 'pixiv' ? 'pixiv 还没接上' : '拼趣还没接上';
        setEmptyState(`${source === 'pixiv' ? 'pixiv' : '拼趣'}还没接上：在手机上打开 PinPix → 设置 → 「同步到箱庭」。`);
        return;
      }
      if (source === 'pinterest') void boardPicker.load();
      await loadRemote();
      return;
    }
    cancelRemote({ bump: true, resetBusy: true });
    await loadMineGridContent(mine, { mineQ, activeCat, retryPartial, showPending: paintMineGrid, loadSongArt });
    if (epoch !== gridRenderEpoch || source !== 'mine') return;
    paintMineGrid();
  }

  async function loadMoreMineMatches() {
    if (source !== 'mine' || !mineQ || !mine.st.mineSearchNext || mine.st.mineSearchLoading) return;
    const epoch = gridRenderEpoch;
    const pending = mine.loadMineSearch(mineQ, { more: true });
    paintMineStatus();
    await pending;
    if (epoch !== gridRenderEpoch || source !== 'mine' || !mineQ) return;
    buildItems();
    appendMineBatch();
    paintMineStatus();
  }

  function paintMineStatus() {
    const view = mineViewNotes({ activeCat, mineQ, wallTheme, shuffleSeed, items, all, trashed, st: mine.st },
      { loadMore: loadMoreMineMatches, retryGrid: renderGrid, retrySongArt: () => loadSongArt({more:true}) });
    countNote.textContent = view.count;
    setEmptyState(...view.empty);
    if (view.more) renderGalleryEmptyState(moreNote, ...view.more);
  }

  function paintMineGrid() {
    buildItems();
    paintMineStatus();
    tiles = items.slice(0, MINE_RENDER_BATCH).map((item, idx) => mineTile(item, idx));
    layoutCols = 0;
    layoutGrid();
    if (tiles.length < items.length || (activeCat === MINE_SONG_ART && !mineQ && mine.st.songArtNext)) recheckMore();
  }

  function appendMineBatch() {
    if (source !== 'mine' || tiles.length >= items.length) return false;
    const start = tiles.length;
    const added = items.slice(start, start + MINE_RENDER_BATCH).map((item, k) => mineTile(item, start + k));
    tiles = tiles.concat(added);
    appendTiles(added);
    if (tiles.length < items.length) recheckMore();
    return true;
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
    if (tileWatch && source !== 'mine') for (const t of list) tileWatch.observe(t);
    if (!colEls.length) { layoutCols = 0; layoutGrid(); return; }
    for (const tile of list) {
      let k = 0;
      for (let i = 1; i < colEls.length; i += 1) if (colHeights[i] < colHeights[k] - 0.001) k = i;
      colEls[k].append(tile);
      colHeights[k] += Number(tile.dataset.ratio) || 1;
    }
  }

  // 往下滚时收起箱庭顶栏、分类胶囊贴到最上；往上滚就回来（缓存节点与状态，不每帧查 DOM）
  let lastScroll = 0;
  let galScrolled = false;
  let cachedRoot = null;
  wrap.addEventListener('scroll', () => {
    const y = wrap.scrollTop;
    const want = y > 120 && y > lastScroll + 4 ? true : (y < lastScroll - 6 || y < 60 ? false : galScrolled);
    if (want !== galScrolled) {
      galScrolled = want;
      if (!cachedRoot || !cachedRoot.isConnected) cachedRoot = spaceRoot();
      cachedRoot?.classList.toggle('is-gal-scrolled', galScrolled);
    }
    lastScroll = y;
  }, { passive: true });

  const wantMore = ({ manual = false } = {}) => {
    if (source === 'mine') {
      if (appendMineBatch()) return;
      if (activeCat === MINE_SONG_ART && !mineQ && mine.st.songArtNext && !mine.st.songArtLoading && !mine.st.songArtError) {
        void loadSongArt({ more: true });
      }
      return;
    }
    if (!remoteNext || remoteLoading || (remoteFailed && !manual)) return;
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

  function isDetailActive() {
    return viewer.scrollTop > 48 || viewer.classList.contains('is-info') || viewer.classList.contains('is-related');
  }

  /** peek：按住空格的预览，不进浏览器历史（松开就回去）；快速点一下空格才升成正常打开 */
  function openViewer(idx, { peek = false } = {}) {
    if (idx < 0 || idx >= items.length) return;
    // 说话栏开着时先收起：他自己点图 / 她操纵 next·open 都别叠在输入上（ref）
    try { window.dispatchEvent(new CustomEvent('hakoniwa:dismiss-speak-bar')); } catch { /* ignore */ }
    drill.reset();
    const hero = isReadable(items[idx]) ? null : heroOf(idx);
    const show = () => {
      if (hero) hero.style.viewTransitionName = '';
      viewerImg.style.viewTransitionName = hero ? 'gal-hero' : '';
      viewerIndex = idx; viewerPage = 0; viewerImg.dataset.for = '';
      resetZoom(); viewerFrame.style.transform = ''; viewer.style.removeProperty('--gal-dim');
      viewer.hidden = false; viewer.scrollTop = 0;
      viewer.classList.remove('is-bare', 'is-detail', 'is-info', 'is-related');
      infoBtn.classList.remove('is-on'); relatedBtn.classList.remove('is-on');
      setViewing(true); bump(); syncViewer();
      if (!peek || viewerPushed) viewer.focus({ preventScroll: true });
      wake();
    };
    if (hero && hero.complete && hero.naturalWidth) hero.style.viewTransitionName = 'gal-hero';
    morph(show, hero && hero.style.viewTransitionName ? hero : null);
    if (!peek) pushViewerHistory();
  }

  function applyDrillTransition(nextIndex, nextPage, scrollTop) {
    viewerIndex = nextIndex; viewerPage = nextPage; viewerImg.dataset.for = '';
    resetZoom(); stopUgoira(viewerImg); stopVideo(); clearReader();
    const inDetail = scrollTop > 48;
    viewer.classList.toggle('is-detail', inDetail);
    viewer.classList.toggle('is-info', inDetail);
    viewer.classList.remove('is-bare', 'is-related');
    infoBtn.classList.toggle('is-on', inDetail); relatedBtn.classList.remove('is-on');
    bump(); syncViewer();
    if (scrollTop) requestAnimationFrame(() => { viewer.scrollTop = scrollTop; });
    else viewer.scrollTop = 0;
    viewer.focus({ preventScroll: true }); wake();
  }

  function drillViewer(list, idx) {
    if (!Array.isArray(list) || idx < 0 || idx >= list.length) return;
    drill.push(list, { index: viewerIndex, page: viewerPage, scrollTop: viewer.scrollTop });
    applyDrillTransition(idx, 0, 0);
  }

  function popOrCloseViewer() {
    if (viewer.hidden) return;
    const prev = drill.pop();
    if (prev) { applyDrillTransition(prev.index, prev.page || 0, prev.scrollTop || 0); return; }
    closeViewer();
  }

  function pushViewerHistory() {
    if (!viewerPushed) {
      try {
        history.pushState({ ...(history.state || {}), hkGalView: 1 }, '');
        viewerPushed = true;
      } catch { /* 记不了历史：×、Esc、点空白照样能关 */ }
    }
    if (!viewer.hidden) viewer.focus({ preventScroll: true });
  }

  /** fromPop：浏览器已经退了那一格（或地址换了页），这里只收起来，不再动历史；instant：切走页面时同步关闭，不走 view transition。 */
  function closeViewer({ fromPop = false, instant = false, closeAll = true } = {}) {
    if (viewer.hidden) return;
    if (!closeAll && drill.depth > 0) { popOrCloseViewer(); return; }
    const rootIdx = drill.rootIndex(viewerIndex);
    drill.reset();
    const lastTile = rootIdx >= 0 ? tiles[rootIdx] : null;
    stopUgoira(viewerImg); stopVideo(); clearReader();
    if (rootIdx >= 0) setSel(rootIdx, { scroll: false });   // 回网格时选框停在刚看的那张，方向键接着走
    detail.reset();
    viewer.classList.remove('is-detail', 'is-info', 'is-related');
    infoBtn.classList.remove('is-on'); relatedBtn.classList.remove('is-on');
    bump();
    const hero = lastTile?.querySelector('img') || null;
    if (!instant) lastTile?.scrollIntoView?.({ block: 'nearest' });
    const canMorph = !instant && Boolean(hero && hero.complete && hero.naturalWidth && zoom.s === 1 && viewer.scrollTop <= 4 && !viewer.classList.contains('is-reading'));
    const hide = () => {
      viewerImg.style.viewTransitionName = '';
      if (canMorph) hero.style.viewTransitionName = 'gal-hero';
      const returnToGrid = !instant && viewer.contains(document.activeElement);
      viewerIndex = -1; viewer.hidden = true; viewer.scrollTop = 0;
      if (returnToGrid) lastTile?.focus({ preventScroll: true });
      viewer.classList.remove('is-zoomed'); viewerFrame.style.transform = '';
      viewer.style.removeProperty('--gal-dim'); setViewing(false);
    };
    if (instant) { hide(); }
    else { if (canMorph) viewerImg.style.viewTransitionName = 'gal-hero'; morph(hide, canMorph ? hero : null); }
    resetZoom();
    if (viewerPushed) {
      viewerPushed = false;
      if (!fromPop) { ignorePop = true; try { history.back(); } catch { ignorePop = false; } }
    }
  }

  const onPop = () => {
    if (ignorePop) { ignorePop = false; return; }
    if (!viewer.hidden && viewerPushed) closeViewer({ fromPop: true });
  };
  window.addEventListener('popstate', onPop);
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
  let renderedReaderLayout = '';
  const readerLayout = () => JSON.stringify([rMode(), prefs.reader_fit, prefs.reader_gap,
    prefs.reader_width, prefs.reader_first_alone]);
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

  function displayedReaderPages() {
    return isDoubleMode(rMode()) ? (spreads()[spreadOf(rPage)] || [rPage]) : [rPage];
  }

  function syncImageRetry() {
    const failed = readingActive()
      ? displayedReaderPages().some(i => rImgs[i]?.dataset.failed)
      : !viewerVideo.src && viewerImg.dataset.failed;
    imageRetry.hidden = !failed;
  }

  function loadViewerImage(item) {
    const pg = item && pagesOf(item)[viewerPage];
    if (!pg) return;
    loadGalleryImage(viewerImg, pg, () => { syncImageRetry(); detail.syncSize(); });
    if (item.ugoira) playUgoira(viewerImg, item, `viewer:${viewerImg.dataset.for}`);
  }

  /** 几十页的作品只给快看到的几页地址。 */
  function ensurePage(i, { retry = false } = {}) {
    const im = rImgs[i];
    const pg = rPages[i];
    if (!im || !pg || (!retry && (im.getAttribute('src') || im.dataset.failed))) return;
    loadGalleryImage(im, pg, syncImageRetry);
  }

  function buildReader(item, keepPage = 0) {
    rItem = item;
    rPages = pagesOf(item);
    rPage = Math.min(Math.max(0, keepPage), rPages.length - 1);
    const m = rMode();
    reader.hidden = false;
    reader.dataset.for = `${item.source}:${item.id}`;
    reader.dataset.mode = m;
    renderedReaderLayout = readerLayout();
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
    readerTrack.scrollLeft = 0; readerScroll.reset();
    rObs?.disconnect();
    rObs = null;
    if (isListMode(m) && typeof IntersectionObserver === 'function') {
      // 连续模式：看得见的那页和后两页直接加载大图（当前页按滚动位置算，见 readerTrack 的 scroll）
      rObs = new IntersectionObserver((entries) => {
        for (const e of entries) {
          const i = Number(e.target.dataset.i);
          if (e.isIntersecting) { ensurePage(i); ensurePage(i + 1); ensurePage(i + 2); }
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
    const show = displayedReaderPages();
    rImgs.forEach((im, i) => { im.hidden = !show.includes(i); });
    show.forEach(i => ensurePage(i));
    const last = show[show.length - 1];
    ensurePage(last + 1);
    ensurePage(last + 2);
  }

  function setReaderPage(i, { scroll = true } = {}) {
    if (!rPages.length) return;
    const m = rMode();
    rPage = Math.min(Math.max(0, i), rPages.length - 1);
    viewerPage = rPage;
    if (isListMode(m)) readerScroll.jumpTo(rPage, { scroll });
    else renderPaged();
    const grp = displayedReaderPages();
    syncImageRetry();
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
      readerThumbs.scrollTo({ left: readerThumbs.scrollLeft + (a.left - b.left) - (b.width - a.width) / 2, behavior: reduceMotion() ? 'auto' : 'smooth' });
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

  function toggleReaderSet(force) {
    const open = force ?? readerSet.hidden;
    readerSet.hidden = !open;
    readerBtn.classList.toggle('is-on', open);
    if (open) readerSet.replaceChildren(el('h3', {}, '阅读设置'), ...galleryReaderOptions(prefs, setPref));
  }
  readerSet.addEventListener('click', (ev) => ev.stopPropagation());
  function applyReaderPrefs() {
    if (!readerSet.hidden) syncGalleryReaderOptions(readerSet, prefs);
    if (!rItem) return;
    // 翻页时间、缩略图等不是页面几何，不重建已加载页或重置阅读位置。
    if (renderedReaderLayout !== readerLayout()) buildReader(rItem, rPage);
    else if (readerBar.hidden !== (prefs.reader_thumbs === false)) {
      readerBar.hidden = prefs.reader_thumbs === false;
      if (!readerBar.hidden) setReaderPage(rPage, { scroll: false });
    }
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

  // 连续模式的当前页：屏幕上方 40% 那条线落在哪一页（长图也算得对），显式选页协同由 gallery-reader-controls.js 统一托管
  const readerScroll = createGalleryReaderScrollGuard({
    track: readerTrack, getMode: rMode, isActive: readingActive, getImages: () => rImgs,
    getPage: () => rPage, ensurePage, onSyncPage: (cur) => setReaderPage(cur, { scroll: false }),
  });
  readerTrack.addEventListener('scroll', readerScroll.onScroll, { passive: true });

  function stepViewer(delta) {
    const list = currentViewerList();
    if (viewerIndex < 0 || !list.length) return;
    // 阅读器开着：先在这一件里翻，翻到头再到上一件 / 下一件
    if (readingActive()) {
      if (readerStep(delta)) { bump(); return; }
      viewerPage = 0;
      if (!drill.isDrilled && source !== 'mine' && delta > 0 && viewerIndex >= list.length - 3) void loadRemote({ more: true });
      viewerIndex = (viewerIndex + delta + list.length) % list.length;
      bump();
      syncViewer();
      if (delta < 0 && readingActive() && !isListMode(rMode())) setReaderPage(rPages.length - 1);
      return;
    }
    // 多图作品先在这一件里一页页翻，翻完再到下一件
    const pages = pagesOf(list[viewerIndex]);
    if (viewerPage + delta >= 0 && viewerPage + delta < pages.length) {
      viewerPage += delta;
      bump();
      syncViewer();
      return;
    }
    viewerPage = 0;
    if (!drill.isDrilled && source !== 'mine' && delta > 0 && viewerIndex >= list.length - 3) void loadRemote({ more: true });
    viewerIndex = (viewerIndex + delta + list.length) % list.length;
    bump();
    syncViewer();
  }

  function syncViewer() {
    const item = currentViewerItem();
    if (!item) { closeViewer(); return; }
    viewerImg.alt = item.name;
    // 先放网格里已经载入的那张小图（打开时放大的就是它），原图到了再换上
    const pages = pagesOf(item);
    if (viewerPage >= pages.length) viewerPage = 0;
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
      viewerVideo.src = item.src;
      viewerVideo.play().catch(() => { /* 浏览器不让自动播就等他点 */ });
    }
    if (!isVideo && !reading && viewerImg.dataset.for !== key) {
      viewerImg.dataset.for = key;
      resetZoom();
      stopUgoira(viewerImg);
      loadViewerImage(item);
      prefetchAround();
    }
    syncImageRetry();
    if (!reading) {
      viewerCount.hidden = pages.length < 2;
      viewerCount.textContent = pages.length > 1 ? `${viewerPage + 1}/${pages.length}` : '';
    }
    detail.setItem(item, { autoLoadRemote: isDetailActive() });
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
      return;
    }
    delBtn.hidden = false;
    const inUse = markInUse(item);
    const inTrash = activeCat === TRASH_CAT;
    const isPerm = !inTrash && isPermanentDeleteItem(item);
    useBtn.hidden = inTrash;
    continueBtn.hidden = inTrash || typeof onContinue !== 'function';
    continueBtn.disabled = continuing;
    continueBtn.textContent = continuing ? '正在拿过去…' : (item.kind === 'atelier' ? '回画桌接着改' : '在画桌里接着改');
    useBtn.disabled = mounting || inUse;
    useBtn.textContent = mounting ? '正在挂上…' : (inUse ? '已是背景' : '用作背景');
    delBtn.disabled = deleting;
    if (confirming) delBtn.setAttribute('aria-busy', 'true');
    else delBtn.removeAttribute('aria-busy');
    delBtn.classList.toggle('is-restore', inTrash);
    delBtn.setAttribute('aria-label', inTrash ? '恢复这张' : (isPerm ? '永久删除这张' : '删除这张'));
    delBtn.title = inTrash ? '恢复' : (isPerm ? '永久删除（同时移出谷歌相册「箱庭」）' : '删除');
    delBtn.lastChild.textContent = inTrash ? (deleting ? '正在恢复…' : '恢复') : '';
  }

  // —— 一体化下拉详情（照 PinPix：默认满屏纯图，往下滚或按 I / R 露出画师、双语标签与无限相似瀑布流）——
  function toggleInfo(force) {
    const item = currentViewerItem();
    const open = force ?? !isDetailActive();
    if (!open || !item) {
      viewer.classList.remove('is-info', 'is-related', 'is-detail');
      infoBtn.classList.remove('is-on');
      relatedBtn.classList.remove('is-on');
      detail.setOpenFlag(false);
      if (viewer.scrollTop > 0) viewer.scrollTo({ top: 0, behavior: reduceMotion() ? 'auto' : 'smooth' });
      return;
    }
    viewer.classList.add('is-info', 'is-detail');
    viewer.classList.remove('is-idle', 'is-bare');
    infoBtn.classList.add('is-on');
    detail.setOpenFlag(true);
    detail.setItem(item, { autoLoadRemote: true });
    detail.ensureRemoteLoaded();
    const targetY = Math.max(Math.round((viewer.clientHeight || 720) * 0.72), 260);
    viewer.scrollTo({ top: targetY, behavior: reduceMotion() ? 'auto' : 'smooth' });
  }

  async function useAsWallpaper() {
    const item = currentViewerItem();
    if (!item || mounting || item.kind === 'render') return;
    mounting = true;
    syncViewer();
    try {
      const doneMsg = getResolvedSpaceAppearance() === 'light' ? '已设为画境背景（切回画境可见）' : '已用作背景';
      if (item.kind === 'wall') {
        // 挂壁纸仍用站内静态路径（本地优先规则）；相册图只负责鉴赏与备份。
        const localSrc = item.localSrc || item.src;
        const applySrc = String(localSrc).startsWith('/static/') ? localSrc : item.src;
        try { if (String(applySrc).startsWith('/static/')) localStorage.setItem(WALLPAPER_KEY, applySrc); } catch { /* ignore */ }
        currentSrc = applySrc;
        if (onPick) onPick(applySrc);
        toast(doneMsg);
      } else {
        const fromAtelier = item.kind === 'atelier';
        const hung = await post(fromAtelier ? `/api/atelier/images/${item.id}/mount` : `/api/nijika/drawings/${item.id}/mount`, {});
        const url = typeof hung?.url === 'string' ? hung.url.trim() : '';
        if (hung?.ok === false || !url) throw new Error('没有收到有效的背景地址，已保留原壁纸');
        try { localStorage.removeItem(WALLPAPER_KEY); } catch { /* ignore */ }
        currentSrc = url;
        const d = !fromAtelier && mine.st.drawings.find((x) => x.id === item.id);
        if (d) d.mounted_at = hung.updated_at || new Date().toISOString();
        if (onPick) onPick(url);
        toast(doneMsg);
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

  async function favCurrent() { await favItem(currentViewerItem()); }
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
      const inMain = items.findIndex((x) => x.kind === 'remote' && x.source === item.source && x.id === item.id);
      if (inMain >= 0) { items[inMain].faved = true; tiles[inMain]?.classList.add('is-faved'); }
      bump();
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
    const item = currentViewerItem();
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
    if (document.querySelector('dialog:modal')) { peeking = false; return; }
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
    if (scroll) t.scrollIntoView({ block: 'nearest', behavior: reduceMotion() ? 'auto' : 'smooth' });
  }
  function moveSel(dir) {
    if (!tiles.length) return;
    if (selIdx < 0 || !tiles[selIdx]) {
      setSel(Math.max(0, firstGalleryTile(colEls, wrap.getBoundingClientRect().top + 100)));
      return;
    }
    const best = nextGalleryTile(colEls, tiles[selIdx], dir);
    if (best >= 0) setSel(best);
    if (dir === 'down' && source !== 'mine' && selIdx >= tiles.length - 6) wantMore();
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
    // 先由外壳处理页面切换；进入图片网格或鉴赏时方向键留给看图；有模态框时交由原生弹层处理。
    if (!onScreen() || document.querySelector('dialog:modal')) return;
    if (ev.target?.closest?.('.sp-gal-search')) return;
    if (ev.key === 'Escape') {
      const stop = () => { ev.preventDefault(); ev.stopPropagation(); };
      if (!sheet.hidden) { stop(); toggleSheet(false); return; }
      if (!themePanel.hidden) { stop(); toggleThemePanel(false); return; }
      if (!filterPanel.hidden) { stop(); filterOpen = false; renderFilter(); renderCats(); return; }
      if (!quick.hidden) { stop(); closeQuick({ restoreFocus: true }); return; }
      if (!spot.hidden) { stop(); closeSpot({ restoreFocus: true }); return; }
      if (!viewer.hidden && isDetailActive()) { stop(); toggleInfo(false); return; }
      if (!viewer.hidden) { stop(); popOrCloseViewer(); return; }
      if (viewer.hidden && selIdx >= 0) { stop(); tiles[selIdx]?.classList.remove('is-sel'); selIdx = -1; return; }
      if (viewer.hidden && feedFlow.depth > 0) { stop(); feedFlow.pop(); return; }
      return;
    }
    if (!spot.hidden) return;
    if (ev.target?.closest?.('input, textarea, [contenteditable]')) return;
    const control = ev.target?.closest?.('button, a[href]');
    if (control && (ev.key === 'Enter' || (ev.key === ' ' && !control.matches('.sp-wall-card')))) return;
    const mod = ev.metaKey || ev.ctrlKey;
    const key = ev.key.toLowerCase();
    const take = () => { ev.preventDefault(); ev.stopImmediatePropagation(); };
    if ((ev.key === 'Backspace' || ev.key === 'Delete') && (!ev.altKey) && source === 'mine') {
      const idx = !viewer.hidden ? viewerIndex : (selIdx >= 0 ? selIdx : hoverIdx);
      if (idx >= 0 && items[idx] && items[idx].kind !== 'render') { take(); void toggleTrashCurrent(idx, tiles[idx] || null); return; }
    }
    if (mod && key === 'f') { take(); openSpot(); return; }
    if (mod && key === 's' && !viewer.hidden) { take(); const it = currentViewerItem(); if (it) void download(it, viewerPage); return; }
    if (mod && key === 'i' && !viewer.hidden) { take(); toggleInfo(); return; }
    if (mod && (ev.key === '=' || ev.key === '+')) { take(); setColumns(columnCount() - 1); return; }
    if (mod && ev.key === '-') { take(); setColumns(columnCount() + 1); return; }
    if (mod && ev.key === '0') { take(); void setPref({ columns: 0 }); return; }
    if (mod || ev.altKey) return;
    if (!viewer.hidden) {
      if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') {
        take();
        const fwd = ev.key === 'ArrowRight' ? 1 : -1;
        void slideTo(readingActive() && isRtlMode(rMode()) ? -fwd : fwd);
        return;
      }
      if (readingActive() && rMode() === 'scroll' && (ev.key === 'ArrowDown' || ev.key === 'ArrowUp' || ev.key === 'PageDown' || ev.key === 'PageUp')) return;
      if (key === 'a' && readingActive()) { take(); toggleAuto(); return; }
      if (ev.key === ' ') { take(); if (!peeking && !ev.repeat) closeViewer({ closeAll: true }); return; }
      if (key === 'f') { take(); void favCurrent(); return; }
      if (key === 'i') { take(); toggleInfo(); return; }
      if (key === 'r') { take(); void toggleRelated(); return; }
      if (key === 'w' && source === 'mine') { take(); void useAsWallpaper(); return; }
      if (key === 'd') { take(); const it = currentViewerItem(); if (it) void download(it, viewerPage); return; }
      return;
    }
    if (source === 'mine' && activeCat === MINE_ALL && key === 's') { take(); shuffleSeed = (Date.now() ^ Math.floor(Math.random() * 1e9)) >>> 0 || 1; renderCats(); void renderGrid(); return; }
    if (source === 'mine' && activeCat === MINE_WALLS && key === 't') { take(); toggleThemePanel(); return; }
    if (ev.key === 'ArrowUp' || ev.key === 'ArrowDown') { take(); hoverIdx = -1; moveSel(ev.key === 'ArrowUp' ? 'up' : 'down'); return; }
    if (ev.key === ' ') {
      take();
      if (ev.repeat) return;
      let idx = control?.matches('.sp-wall-card') ? Number(control.dataset.idx) : (hoverIdx >= 0 ? hoverIdx : selIdx);
      if (idx < 0 || !items[idx]) { moveSel('right'); idx = selIdx; }
      if (idx < 0 || !items[idx]) return;
      setSel(idx, { scroll: false });
      peeking = true;
      peekAt = performance.now();
      openViewer(idx, { peek: true });
      return;
    }
    const gIdx = selIdx >= 0 ? selIdx : hoverIdx;
    if (gIdx < 0 || !items[gIdx]) return;
    if (ev.key === 'Enter') { take(); openViewer(gIdx); return; }
    if (key === 'f') { take(); void favItem(items[gIdx]); return; }
    if (key === 'd') { take(); void download(items[gIdx]); return; }
    if (key === 'w' && source === 'mine') { take(); viewerIndex = gIdx; void useAsWallpaper(); return; }
    if (key === 'm' || ev.key === 'ContextMenu') {
      take();
      const r = tiles[gIdx]?.getBoundingClientRect();
      if (r) openQuick(gIdx, r.left + 12, r.top + 12);
    }
  };
  document.addEventListener('keydown', onKey, true);

  const rollbackBtn = el('button', {
    type: 'button', class: 'sp-chip-btn',
    onclick: async () => {
      try {
        const res = await post('/api/space/wallpaper/rollback', {});
        if (res?.ok === false) { toast(res.detail || '没有上一张壁纸可退回', 'error'); return; }
        try { localStorage.removeItem(WALLPAPER_KEY); } catch { /* ignore */ }
        window.dispatchEvent(new CustomEvent('hakoniwa:wallpaper-changed'));
        toast('已退回上一张壁纸');
      } catch (err) { toast(err?.message || '退回失败', 'error'); }
    },
  }, '退回上一张壁纸');
  const resetBtn = el('button', {
    type: 'button',
    class: 'sp-chip-btn',
    onclick: async () => {
      const visible = () => getCurrent ? String(getCurrent() || '') : currentSrc;
      if (mounting) return;
      mounting = true;
      try {
        const changed = await resetVisibleWallpaper(visible, { post, rememberDismissed, applyDefault: () => {
          currentSrc = '';
          try { localStorage.removeItem(WALLPAPER_KEY); } catch { /* ignore */ }
          onPick?.(''); closeViewer(); void renderGrid();
        } });
        if (changed) toast('已换回默认的晴窗');
      } catch (err) { toast(err?.message || '换回默认失败', 'error'); }
      finally { mounting = false; }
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
  const atelierBtn = onOpenAtelier && el('button', {
    type: 'button', class: 'gx-glass gx-atelier', onclick: onOpenAtelier,
  }, spIcon('pencil'), '去画桌');
  const feedBackLabel = el('span', {}, '返回');
  const feedBackBtn = el('button', {
    type: 'button',
    class: 'gx-glass gx-feed-back',
    hidden: true,
    onclick: (ev) => { ev.stopPropagation(); feedFlow.pop(); },
  }, glyph('back'), feedBackLabel);
  const chrome = el('div', { class: 'sp-gal-chrome' },
    el('div', { class: 'gx-glass gx-group' }, srcBar),
    el('div', { class: 'gx-glass gx-group gx-cats' }, catBar),
    mineToolBtn, atelierBtn, searchBtn, settingsBtn, feedBackBtn);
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
      ...galleryReaderOptions(prefs, setPref),
      el('h3', {}, '收藏'),
      sw('双击大图收藏', 'dbl_fav', '关掉就是双击放大'),
      sw('pixiv 收藏默认私密', 'private_fav'),
      el('h3', {}, '账号'),
      st('pixiv', 'pixiv'),
      st('pinterest', '拼趣'),
      el('h3', {}, '屏蔽'),
      ...mutedRows(),
      el('h3', {}, '我的图'),
      el('div', { class: 'sp-gal-sheet-chips' },
        trashed.size ? el('button', {
          type: 'button',
          class: `sp-chip-btn${activeCat === TRASH_CAT ? ' is-active' : ''}`,
          onclick: () => {
            source = 'mine';
            mineQ = '';
            activeCat = activeCat === TRASH_CAT ? MINE_ALL : TRASH_CAT;
            toggleSheet(false);
            closeViewer();
            renderCats();
            void renderGrid();
            wrap.scrollTop = 0;
          },
        }, activeCat === TRASH_CAT ? '退出已删除' : `已删除（${trashed.size}）`) : null,
        rollbackBtn,
        resetBtn,
        migrateBtn,
      ),
    );
  }

  function toggleSheet(force) {
    const open = force ?? sheet.hidden;
    if (open) { toggleThemePanel(false); renderSheet(); void loadSourceStatus().then(() => { if (!sheet.hidden) renderSheet(); }); }
    sheet.hidden = !open;
    settingsBtn.classList.toggle('is-active', open);
  }
  sheet.addEventListener('click', (ev) => ev.stopPropagation());
  document.addEventListener('click', (ev) => {
    if (!sheet.hidden && !sheet.contains(ev.target)) toggleSheet(false);
    if (!themePanel.hidden && !themePanel.contains(ev.target) && !mineToolBtn.contains(ev.target)) toggleThemePanel(false);
  });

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
  const download = (item, page = 0) => downloadGalleryItem(item, page, toast);

  // —— 长按（手指）或右键（鼠标）：快捷菜单。照 PinPix 的长按收藏/下载，顺带屏蔽 ——
  const quick = el('div', { class: 'sp-gal-menu', hidden: true, role: 'menu' });
  quick.addEventListener('click', (ev) => ev.stopPropagation());
  let spotMenuTrigger = null;
  function closeQuick({ restoreFocus = false } = {}) {
    const origin = spotMenuTrigger;
    spotMenuTrigger = null;
    quick.hidden = true;
    quick.classList.remove('is-spot-menu');
    if (restoreFocus && origin?.isConnected) origin.focus({ preventScroll: true });
  }
  quick.addEventListener('keydown', (ev) => {
    if (!spotMenuTrigger || ev.isComposing || ev.altKey || ev.ctrlKey || ev.metaKey) return;
    const buttons = [...quick.querySelectorAll('button')];
    const index = buttons.indexOf(document.activeElement);
    if (ev.key === 'Escape') closeQuick({ restoreFocus: true });
    else if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
      buttons[(index + (ev.key === 'ArrowDown' ? 1 : -1) + buttons.length) % buttons.length]?.focus();
    } else return;
    ev.preventDefault();
    ev.stopPropagation();
  });
  /** 通用小菜单：items = [{ label, run }]，挂在 (x, y) */
  function openMenu(list, x, y, trigger) {
    spotMenuTrigger = trigger;
    quick.classList.add('is-spot-menu');
    quick.replaceChildren(...list.map((it) => el('button', { type: 'button', role: 'menuitem', onclick: () => { closeQuick(); it.run(); } }, it.label)));
    quick.hidden = false;
    const w = quick.offsetWidth || 200;
    const h = quick.offsetHeight || 160;
    quick.style.left = `${Math.min(Math.max(8, x), window.innerWidth - w - 8)}px`;
    quick.style.top = `${Math.min(Math.max(8, y), window.innerHeight - h - 8)}px`;
    quick.firstElementChild?.focus({ preventScroll: true });
  }
  function openQuick(idx, x, y, page = 0) {
    openQuickItem(items[idx], x, y, page, idx);
  }
  function openQuickItem(item, x, y, page = 0, idx = -1) {
    if (spotMenuTrigger) closeQuick();
    if (!item) return;
    const act = (label, fn, cls = '') => el('button', { type: 'button', role: 'menuitem', class: cls, onclick: () => { closeQuick(); fn(); } }, label);
    const rows = [];
    if (item.kind === 'remote') {
      rows.push(act(item.faved ? '已收藏' : (item.source === 'pixiv' ? '收藏' : '存进画板'), () => { void favItem(item); }, 'is-fav'));
      rows.push(act('下载原图', () => { void download(item, page); }));
      if (item.source === 'pixiv' && item.author_id) {
        rows.push(act(`看画师「${item.author || item.author_id}」作品`, () => {
          feedFlow.openAuthor({ id: item.author_id, name: item.author, avatar: item.author_avatar, followed: item.author_followed });
        }));
      }
      if (item.link) rows.push(act(item.source === 'pixiv' ? '在 pixiv 打开' : '在拼趣打开', () => window.open(item.link, '_blank', 'noopener')));
      rows.push(el('hr'));
      rows.push(act('不看这件', () => { void mute('work', workKey(item), '这件'); }));
      if (item.author_id && item.author) rows.push(act(`屏蔽作者「${item.author}」`, () => { void mute('author', { id: authorKey(item), name: item.author }, `作者「${item.author}」`); }));
      for (const t of (item.tags || []).slice(0, 4)) rows.push(act(`屏蔽标签 #${t}`, () => { void mute('tag', t, `标签 #${t}`); }));
    } else {
      rows.push(act('下载', () => { void download(item); }));
      if (source === 'mine' && activeCat !== TRASH_CAT && item.kind !== 'render' && idx >= 0) {
        const originTile = tiles[idx] || null;
        rows.push(act(isPermanentDeleteItem(item) ? '永久删除' : '删除', () => { void toggleTrashCurrent(idx, originTile); }, isPermanentDeleteItem(item) ? 'is-danger' : ''));
      }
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
    if (ev.target.closest('button, a, .sp-gal-viewer-bar, .gx-detail')) return;
    ev.preventDefault();
    openQuickItem(currentViewerItem(), ev.clientX, ev.clientY, viewerPage, drill.isDrilled ? -1 : viewerIndex);
  });

  // —— Spotlight 式搜索（照 macOS 的 Spotlight / 照片搜索）：/ 或 ⌘F 或点搜索胶囊；居中一个大框，
  // 没打字时列最近搜过的，打字时 pixiv 给标签联想（带中文译名），↑↓ 选、回车搜、Esc 关；pixiv 下面一行是筛选 ——
  const spotInput = el('input', { type: 'text', class: 'gx-spot-input', autocomplete: 'off', spellcheck: 'false', enterkeyhint: 'search', 'aria-label': '搜索' });
  const spotList = el('div', { class: 'gx-spot-list', role: 'listbox' });
  const spotFilters = el('div', { class: 'gx-spot-filters' });
  const spotScope = el('span', { class: 'gx-spot-scope' });
  const spotPanel = el('div', { class: 'gx-spot-panel gx-glass', role: 'dialog', 'aria-label': '搜索' },
    el('div', { class: 'gx-spot-row' }, glyph('search'), spotInput, spotScope),
    spotFilters, spotList);
  const spot = el('div', { class: 'gx-spot', hidden: true }, spotPanel);
  spot.addEventListener('click', (ev) => { if (ev.target === spot) closeSpot({ restoreFocus: true }); });
  spotPanel.addEventListener('click', (ev) => ev.stopPropagation());
  let spotRows = [];
  let spotSel = -1;
  let suggestTimer = 0;
  let suggestGen = 0;
  let spotComposing = false;
  const spotFocus = createGallerySpotFocus(spotInput, searchBtn);
  let suggestions = [];
  const recentOf = (src) => (prefs.recent_searches || []).filter((x) => x.startsWith(`${src}:`)).map((x) => x.slice(src.length + 1)).reverse();

  function openSpot(opener = document.activeElement) {
    // 搜图大框起来：先收起说话栏（⌘/ 路径外壳已收；点搜索胶囊也走这里）（ref）
    try { window.dispatchEvent(new CustomEvent('hakoniwa:dismiss-speak-bar')); } catch { /* ignore */ }
    closeQuick?.();
    toggleSheet(false);
    toggleThemePanel(false);
    spot.hidden = false;
    if (source === 'mine') {
      spotInput.value = mineQ || '';
      spotInput.placeholder = '搜全部壁纸、画作、曲绘…';
      spotScope.textContent = '我的图';
    } else {
      spotInput.value = remoteCat[source] === 'search' ? (remoteQ[source] || '') : '';
      spotInput.placeholder = source === 'pixiv' ? '搜 pixiv：作品、标签、画师' : '搜拼趣';
      spotScope.textContent = source === 'pixiv' ? 'pixiv' : '拼趣';
    }
    suggestions = [];
    renderSpotFilters();
    renderSpot();
    spotFocus.open(opener);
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

  function closeSpot({ flush = true, restoreFocus = false } = {}) {
    if (spotMenuTrigger) closeQuick();
    spot.hidden = true;
    clearTimeout(suggestTimer);
    suggestGen += 1; spotComposing = false;
    spotFocus.close(restoreFocus);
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
    const minePool = source === 'mine' ? [
      ...all.map((w) => wallItem(w, galleryUrls)),
      ...mergeMineWorks(mine.st.worksImages, mine.st.drawings, mine.st.renders, trashed),
      ...mine.st.featuredSongArt.map(atelierItem),
      ...mine.st.songArtImages.map(atelierItem),
    ] : [];
    const res = renderGallerySpotRows({
      spotList, typed: spotInput.value.trim(), source, mineQ, minePool, matchMineItem,
      recent: recentOf(source).slice(0, 8), suggestions, spotSel, glyph, el,
      onClearRecent: () => { void setPref({ recent_searches: (prefs.recent_searches || []).filter((x) => !x.startsWith(`${source}:`)) }, { reload: false }).then(renderSpot); },
      onPick: (q) => runSearch(q),
      onSelect: (idx) => { spotSel = idx; },
    });
    spotRows = res.spotRows;
    spotSel = res.spotSel;
  }
  function renderSpotFilters() {
    renderGallerySearchFilters({ container: spotFilters, source, options: searchOpts, openMenu,
      onChange: (key, value) => { searchOpts[key] = value; renderSpotFilters(); spotInput.focus(); } });
  }
  function scheduleSpotSuggest() {
    suggestions = []; // 联想属于上一份输入，去抖期间也不能拿它替新文本搜索。
    spotSel = 0;
    renderSpot();
    clearTimeout(suggestTimer);
    const q = spotInput.value.trim();
    const gen = ++suggestGen;
    if (source !== 'pixiv' || !q || spot.hidden) return;
    suggestTimer = setTimeout(async () => {
      try {
        const out = await api(`/api/gallery/feed?${new URLSearchParams({ source: 'pixiv', feed: 'suggest', q })}`);
        if (gen === suggestGen && !spot.hidden) { suggestions = Array.isArray(out?.tags) ? out.tags : []; renderSpot(); }
      } catch { /* 联想拿不到就只给直接搜 */ }
    }, 220);
  }
  spotInput.addEventListener('compositionstart', () => {
    spotComposing = true; clearTimeout(suggestTimer); suggestGen += 1;
    if (suggestions.length) { suggestions = []; spotSel = 0; renderSpot(); }
  });
  spotInput.addEventListener('compositionend', () => { spotComposing = false; scheduleSpotSuggest(); });
  spotInput.addEventListener('input', (ev) => { if (!spotComposing && !ev.isComposing) scheduleSpotSuggest(); });
  spotInput.addEventListener('keydown', (ev) => {
    ev.stopPropagation();   // 打字时左右键、数字键不切页
    if (spotComposing || ev.isComposing || ev.keyCode === 229) return;
    if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
      ev.preventDefault();
      if (!spotRows.length) return;
      spotSel = (spotSel + (ev.key === 'ArrowDown' ? 1 : -1) + spotRows.length) % spotRows.length;
      spotList.querySelectorAll('.gx-spot-item').forEach((n, i) => {
        const sel = i === spotSel; n.classList.toggle('is-sel', sel); n.setAttribute('aria-selected', String(sel)); if (sel) n.scrollIntoView?.({ block: 'nearest' });
      });
    } else if (ev.key === 'Enter') { ev.preventDefault(); runSearch(spotRows[spotSel]?.q || spotInput.value); }
    else if (ev.key === 'Escape') { ev.preventDefault(); closeSpot({ restoreFocus: true }); }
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

  detail.setViewedProvider(() => viewedIds);

  // —— 相似作品、画师主页流与主网格流返回栈 ——
  let relatedTitle = '';
  const feedFlow = createGalleryFeedFlow({
    authorBanner, feedBackBtn, feedBackLabel, wrap,
    getState: () => ({ source, remoteCat, remoteQ, subMode, searchOpts, relatedTitle, items, remoteNext, remoteFailed, selIdx }),
    setState: (snap, restoredTiles) => {
      if (snap.enterAuthorId) { source = 'pixiv'; remoteCat.pixiv = `author:${snap.enterAuthorId}`; return; }
      gridRenderEpoch += 1;
      source = snap.source; Object.assign(remoteCat, snap.remoteCat); Object.assign(remoteQ, snap.remoteQ);
      Object.assign(subMode, snap.subMode); Object.assign(searchOpts, snap.searchOpts);
      relatedTitle = snap.relatedTitle || ''; items = snap.items;
      remoteNext = snap.remoteNext || ''; remoteFailed = Boolean(snap.remoteFailed);
      remoteFeed.reset(); tiles = restoredTiles;
    },
    getPrefs: () => prefs,
    getRemoteCats: remoteCats,
    cancelRemote: () => cancelRemote({ bump: true, resetBusy: true }),
    buildRemoteTile: remoteTile,
    setEmptyState,
    clearMoreNote: () => renderGalleryEmptyState(moreNote),
    renderCats,
    relayoutGrid: () => { layoutCols = 0; layoutGrid(true); },
    setSel,
    recheckMore,
    renderGrid,
    closeViewerAll: () => closeViewer({ closeAll: true, instant: true }),
    bump,
    toast,
    onFollowSync: syncAuthorFollowState,
  });

  function syncAuthorFollowState(authorId, followed) {
    if (!authorId) return;
    const aid = String(authorId);
    for (const it of items) if (it?.author_id === aid) it.author_followed = Boolean(followed);
    drill.syncFollow(aid, followed);
    feedFlow.syncFollow(aid, followed);
    detail.syncFollow(aid, followed);
  }

  async function toggleRelated(force) {
    const item = currentViewerItem();
    const open = force ?? !viewer.classList.contains('is-related');
    if (!open || !item || item.kind !== 'remote') {
      viewer.classList.remove('is-related');
      relatedBtn.classList.remove('is-on');
      if (viewer.scrollTop > 0 && !viewer.classList.contains('is-info')) {
        viewer.scrollTo({ top: 0, behavior: reduceMotion() ? 'auto' : 'smooth' });
      }
      return;
    }
    viewer.classList.add('is-related', 'is-detail');
    viewer.classList.remove('is-idle', 'is-bare');
    relatedBtn.classList.add('is-on');
    detail.setItem(item, { autoLoadRemote: true });
    detail.ensureRemoteLoaded();
    const targetY = Math.max(relatedPanel.offsetTop - 72, Math.round((viewer.clientHeight || 720) * 0.92));
    viewer.scrollTo({ top: targetY, behavior: reduceMotion() ? 'auto' : 'smooth' });
  }

  /** 网格换成这件作品的相似作品（带返回栈，随时一键退回原流位置） */
  function openRelatedFeed(k = -1) {
    const item = currentViewerItem();
    if (!item || item.kind !== 'remote') return;
    const batch = detail.getRelatedItems();
    if (k >= 0 && batch[k]) { drillViewer(batch, k); return; }
    feedFlow.push();
    relatedTitle = item.name || '这件';
    remoteCat[source] = `related:${item.id}`;
    closeViewer({ closeAll: true, instant: true });
    renderCats();
    void renderGrid();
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
    if (pendingPrefs.size) return;
    const revision = prefsRevision;
    try {
      const out = await api('/api/gallery/prefs');
      if (out?.prefs && revision === prefsRevision && !pendingPrefs.size) {
        confirmedPrefs = prefs = { ...prefs, ...out.prefs };
      }
    } catch { /* 用默认 */ }
  }

  function paintPrefIntent() {
    prefs = Object.assign({}, confirmedPrefs, ...pendingPrefs);
    renderSheet();
    applyReaderPrefs();
  }

  async function setPref(patch, { reload = true } = {}) {
    prefsRevision += 1;
    pendingPrefs.add(patch);
    paintPrefIntent();
    // 接口回完整偏好；同一视图按点击顺序保存，同时叠加尚未保存的新选择。
    const save = prefsWriteTail.then(async () => {
      try {
        const out = await api('/api/gallery/prefs', {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(patch),
        });
        confirmedPrefs = { ...confirmedPrefs, ...patch, ...out?.prefs };
      } catch (err) {
        toast(err?.message || '没存上', 'error');
      } finally {
        pendingPrefs.delete(patch);
        paintPrefIntent();
      }
    });
    prefsWriteTail = save.catch(() => {});
    await save;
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
  }, chrome, subRow, themePanel, sheet, filterPanel, wrap, foot, viewer, quick, spot);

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
    resizeObs = new ResizeObserver(() => {
      if (tiles.length) layoutGrid(false);
      syncCatOverflow();
      if (!themePanel.hidden) positionThemePanel();
    });
    resizeObs.observe(wrap);
  }

  function snapshot() {
    const item = viewer.hidden ? null : currentViewerItem();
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
      // 搜图框开着：她 next/open/切来源先寄存，别冲正在打的字（ref）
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
    getTalkContext() { const s = snapshot(), title = s?.name ? `看图 · ${s.name}` : '看图'; return { area: '看图', title, scope: { area: 'gallery', object: s?.item_id ? `img:${s.item_id}` : '' } }; },
    invalidate() { bump(); },
    reveal({ wallpaperPicker = false } = {}) {
      live = true;
      if (wallpaperPicker) {
        if (!spot.hidden) closeSpot({ flush: false });
        closeViewer({ instant: true });
        const changed = source !== 'mine' || activeCat !== MINE_WALLS || Boolean(mineQ);
        source = 'mine'; activeCat = MINE_WALLS; mineQ = ''; filterOpen = false;
        cancelRemote({ bump: true, resetBusy: true }); gridRenderEpoch += 1;
        toggleThemePanel(false); renderFilter(); renderCats();
        if (changed && root.isConnected) { renderGalleryEmptyState(moreNote); paintMineGrid(); }
        wrap.scrollTop = 0;
      }
      syncCurrent();
      resetBrokenWalls(); // 上次打开时的缩略图失败不等于文件消失；仍以服务端清单为准。
      mine.resetFresh();
      if (typeof onPresenceChange === 'function') onPresenceChange({ label: '看图' });
      void (async () => {
        await Promise.all([refreshGalleryIndex(), refreshTrash(), loadPrefs()]);
        renderCats();
        await renderGrid();
        setTimeout(() => { centerActiveCat(); syncCatOverflow(); }, 60);
      })();
    },
    // 外壳退栈键先问这里：鉴赏/小面板/钻取流开着先退当前层，避免按 Esc 连看图一起退回上一页（docs/ux-ledger.md U05）
    hasBackLayer() { return onScreen() && (!viewer.hidden || !sheet.hidden || !themePanel.hidden || !filterPanel.hidden || !quick.hidden || feedFlow.depth > 0); },
    dismissBackLayer() {
      if (!sheet.hidden) { toggleSheet(false); return true; }
      if (!themePanel.hidden) { toggleThemePanel(false); return true; }
      if (!filterPanel.hidden) { filterOpen = false; renderFilter(); renderCats(); return true; }
      if (!quick.hidden) { closeQuick(); return true; }
      if (!viewer.hidden) {
        if (isDetailActive()) { toggleInfo(false); return true; }
        popOrCloseViewer();
        return true;
      }
      if (feedFlow.depth > 0) { return feedFlow.pop(); }
      return false;
    },
    /** 唤起说话栏时收起鉴赏（ref）；搜框开着只丢掉 pending 不关搜框（ref，说话栏应被挡住） */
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
    conceal() {
      live = false; peeking = false;
      if (!viewer.hidden) { viewerPushed = false; closeViewer({ fromPop: true, instant: true }); }
      if (!spot.hidden) closeSpot({ flush: false });
      if (!quick.hidden) closeQuick();
      if (!sheet.hidden) toggleSheet(false);
      if (!themePanel.hidden) toggleThemePanel(false);
      if (!filterPanel.hidden) { filterOpen = false; renderFilter(); renderCats(); }
    },
    destroy() {
      live = false;
      cancelRemote({ bump: true });
      setViewing(false);
      document.removeEventListener('keydown', onKey, true);
      window.removeEventListener('popstate', onPop);
      window.removeEventListener('hk-gallery-search', onSearchKey);
      window.removeEventListener('hk-shortcuts-change', syncSearchChord);
      document.removeEventListener('keyup', onKeyUp, true);
      window.removeEventListener('hashchange', onHash);
      resizeObs?.disconnect();
      detail.destroy();
    },
  };
}

/** @deprecated 用 createGalleryView / #/space/gallery */
export function openWallpaperPicker(opts = {}) {
  console.warn('openWallpaperPicker 已退役：请走 #/space/gallery');
  return createGalleryView(opts);
}
