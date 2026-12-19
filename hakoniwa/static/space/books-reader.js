// 全屏沉浸阅读器（2026-12-07）。内核是上游 foliate-js 的 <foliate-view>（static/vendor/foliate-js，原样引入，见 UPSTREAM.txt）：
// 解析 EPUB / MOBI / AZW3 / FB2 / CBZ、分页与滚动、日文竖排与右开、CFI 定位、划线几何、书内搜索、跳转历史全交给它，这里只做外壳：
// 纸面占满视口，上下两颗半透明胶囊（轻点中间切换显隐、翻页时收起，不再闲几秒自己消失）；纸面最底一行常驻极淡的章节与进度；
// 目录 / 书签 / 划线抽屉与书内搜索；跳转后浮出「回到刚才位置」；选中文字浮出「复制 / 划线 / 写想法 / 问小夏」；
// 进度防抖上报 PUT /api/books/{id}/reading，切走、关闭时用 keepalive 补一次。iOS 端 WKWebView 复用同一份内核，CFI 两端一致。
//
// 翻页方向只有一处说了算：turnAction()。点左右边、左右滑、← → 键都先问它「这一下是下一页还是上一页」，不再各算各的
// （2026-12-07 之前点击走 foliate 的 goLeft/goRight、横滑交给分页器——竖排书的分页器只认上下滑，两套一拧就成了「左滑右滑和左点右点相反」）。

import { el, api, toast } from '../lib.js';
import { createCognitionController, extractBaseTextFromRange } from './books-cognition.js';
import { createWebTTSController } from './books-tts.js';
import { createImeTracker } from './overlay-primitives.js';
import {
  THEMES,
  HL_COLORS,
  FACES,
  LINE_HEIGHTS,
  FURIGANA_STYLES,
  PAGE_TRANSITIONS,
  normalizeChapterTitle,
  turnAction,
  buildBookCSS,
  installRubySafeCFI, preparePagination, textAtPoint,
  resolveRubyTap, resolveOriginalRubyTap, resolveWordAtPoint,
} from './books-core.js';

const MARGINS = { narrow: { label: '窄', gap: [3, 4], inline: 880 }, medium: { label: '中', gap: [6, 7], inline: 720 }, wide: { label: '宽', gap: [9, 11], inline: 620 } };
const FONT_MIN = 80;
const FONT_MAX = 160;
const SAVE_DEBOUNCE_MS = 1500;
const IDLE_CUTOFF_MS = 5 * 60 * 1000;   // 五分钟没翻页、没动：不算在读
const SWIPE_MIN_PX = 36;
const SWIPE_CLICK_GUARD_MS = 320;
const BACK_PILL_TURNS = 4;              // 跳转后再翻这么多页，「回到刚才位置」自己淡出
const SEARCH_SHOW_MAX = 400;

// One ordered stream per book in this browser tab, including close and reopen.
const readingWrites = new Map();

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const pct = (f) => `${Math.round(clamp(Number(f) || 0, 0, 1) * 100)}%`;
const isTyping = (t) => Boolean(t?.closest?.('input, textarea, [contenteditable="true"]'));
const reducedMotion = () => { try { return matchMedia('(prefers-reduced-motion: reduce)').matches; } catch { return false; } };
const systemDark = () => { try { return matchMedia('(prefers-color-scheme: dark)').matches; } catch { return false; } };

export { turnAction };

function resolveTheme(theme) {
  return theme === 'auto' ? (systemDark() ? 'night' : 'paper') : (THEMES[theme] && theme !== 'auto' ? theme : 'paper');
}

function bookCSS({ theme, font, face, lineHeight, writingMode, furiganaStyle }) {
  return buildBookCSS({
    themeId: resolveTheme(theme),
    font,
    face,
    lineHeight,
    horizontal: writingMode === 'horizontal',
    furiganaStyle,
  });
}

function frameRect(doc) {
  try { return doc?.defaultView?.frameElement?.getBoundingClientRect() || { left: 0, top: 0 }; } catch { return { left: 0, top: 0 }; }
}

function flattenToc(items, depth = 0, out = []) {
  for (const it of items || []) {
    out.push({ label: normalizeChapterTitle(it.label) || '（无题）', href: it.href, depth });
    if (it.subitems?.length) flattenToc(it.subitems, depth + 1, out);
  }
  return out;
}

export async function openReader({ book, host = document.body, onAskNijika = null, onPresenceChange = () => {}, onClose = () => {}, onOpenBook = null, signal = null }) {
  if (signal?.aborted) return null;
  const rawExt = String(book?.extension || '').toLowerCase();
  if (rawExt === 'pdf') {
    const { openPdfReader } = await import('./books-pdf.js');
    return openPdfReader({ book, host, onAskNijika, onPresenceChange, onClose, onOpenBook, signal });
  }
  if (rawExt === 'cbz') {
    const { openComicReader } = await import('./books-comic.js');
    return openComicReader({ book, host, onAskNijika, onPresenceChange, onClose, onOpenBook, signal });
  }
  const bookId = Number(book?.id) || 0;
  const spaceRoot = host?.classList?.contains?.('hk-space-root') ? host : null;
  let meta = { ...book };
  let state = { cfi: '', fraction: 0, chapter_title: '', prefs: {} };
  let highlights = [];
  let bookmarks = [];
  let nextVolume = null;
  const bookmarkAdds = new Set();    // start CFI
  const bookmarkDeletes = new Set(); // bookmark ID
  let closed = false;
  let view = null;
  let bookFile = null;
  let Overlayer = null;
  let CFI = null;                 // foliate-js epubcfi.js：collapse / compare
  let here = { fraction: 0, cfi: '', chapter: '', chapterIndex: 0, location: null, pageLabel: '' };
  let cognitionEnabled = false;
  let spoilerBoundary = null;
  let pendingSeconds = 0;
  let lastTick = Date.now();
  let lastActive = Date.now();
  let saveTimer = 0;
  let lastAnnotationAt = 0;
  let clickTimer;
  let wheelTime = -Infinity, wheelX = 0, wheelY = 0, wheelTurned = false;
  function onWheel(e) {
    poke();
    if (closed || e.defaultPrevented || e.ctrlKey || e.metaKey || anyLayer()) return;
    if (prefs().flow !== 'paginated') { tts.noteManualTurn(); return; }
    e.preventDefault();
    const now = performance.now();
    // Treat the momentum tail as part of the same trackpad gesture.
    if (now - wheelTime > 160) { wheelX = wheelY = 0; wheelTurned = false; }
    wheelTime = now;
    if (wheelTurned) return;
    const scale = e.deltaMode === 1 ? 18 : e.deltaMode === 2 ? innerHeight : 1;
    wheelX += e.deltaX * scale;
    wheelY += e.deltaY * scale;
    if (Math.max(Math.abs(wheelX), Math.abs(wheelY)) < 44) return;
    wheelTurned = true;
    clearTimeout(clickTimer);
    if (Math.abs(wheelX) > Math.abs(wheelY)) turn(wheelX > 0 ? 'swipe-left' : 'swipe-right');
    else turn(wheelY > 0 ? 'next' : 'prev');
  }
  let suppressClickUntil = 0;
  let selection = null;          // { cfi, quote, chapter, index, rect, doc }
  let bookVertical = false;      // 原书是不是竖排（强制横排时外观面板仍要给出「原书竖排」这一项）
  let backPill = { armed: false, turns: 0, programmatic: false };
  const hlByCfi = new Map();
  const hlIndex = new Map();     // cfi → section index

  const prefs = () => {
    const p = state.prefs || {};
    return {
      theme: THEMES[p.theme] ? p.theme : 'auto',
      font: clamp(Number(p.font) || 100, FONT_MIN, FONT_MAX),
      face: Object.hasOwn(FACES, p.face) ? p.face : 'book',
      flow: p.flow === 'scrolled' ? 'scrolled' : 'paginated',
      turnMode: p.turnMode === 'ltr' ? 'ltr' : 'book',
      lineHeight: LINE_HEIGHTS.some(([v]) => v === Number(p.lineHeight)) ? Number(p.lineHeight) : 1.75,
      margin: MARGINS[p.margin] ? p.margin : 'medium',
      writingMode: p.writingMode === 'horizontal' ? 'horizontal' : 'auto',
      tapLookup: p.tapLookup === 'doubleTap' ? 'doubleTap' : 'single',
      aidMode: p.aidMode === 'off' ? 'off' : 'adaptive',
      furiganaMode: ['smart', 'all', 'off'].includes(p.furiganaMode) ? p.furiganaMode : 'smart',
      furiganaStyle: Object.hasOwn(FURIGANA_STYLES, p.furiganaStyle) ? p.furiganaStyle : 'blend',
      pageTransition: Object.hasOwn(PAGE_TRANSITIONS, p.pageTransition) ? p.pageTransition : 'slide',
      ttsModel: ['irodori-v5', 's3-pro-free', 's2.1-pro-free', 'edge-neural'].includes(p.ttsModel) ? p.ttsModel : 's3-pro-free',
      ttsVoice: typeof p.ttsVoice === 'string' ? p.ttsVoice : '',
      ttsRate: clamp(Number(p.ttsRate) || 1.0, 0.75, 2.0),
      ttsMultiVoice: p.ttsMultiVoice !== false,
      ttsEmotionTags: p.ttsEmotionTags !== false,
      ttsNarration: [0, 1, 2, 3].includes(p.ttsNarration) ? p.ttsNarration : 2,
      ttsDialogue: [0, 1, 2, 3].includes(p.ttsDialogue) ? p.ttsDialogue : 3,
      ttsPauseMs: [0, 120, 240, 400, 600].includes(p.ttsPauseMs) ? p.ttsPauseMs : 120,
    };
  };
  // 实际排出来的翻页方向：强制横排就是左开；否则看书的 page-progression，没写时竖排书按右开算
  const bookDir = () => {
    if (prefs().writingMode === 'horizontal') return 'ltr';
    if (view?.book?.dir === 'rtl') return 'rtl';
    return bookVertical ? 'rtl' : 'ltr';
  };
  function turn(gesture) {
    if (!view) return;
    clearTimeout(clickTimer);
    tts?.noteManualTurn?.();
    const p = prefs();
    const act = ['next', 'prev'].includes(gesture) ? gesture : turnAction(gesture, bookDir(), p.turnMode);
    const v = view;
    const done = act === 'next' ? v.next() : v.prev();
    setChrome(false);
    if (p.flow === 'paginated' && !reducedMotion()) {
      if (p.pageTransition === 'fade') {
        void Promise.resolve(done).then(() => {
          if (view !== v || closed) return;
          v.animate?.([{ opacity: 0.38 }, { opacity: 1 }],
            { duration: 130, easing: 'ease-out' });
        });
      } else if (root.dataset.vertical === '1') {
        // 竖排书关闭 paginator 的上下滚动画，统一用与手势方向一致的水平轻推过渡
        const fromLeft = (act === 'next') === (p.turnMode === 'book' && bookDir() === 'rtl');
        void Promise.resolve(done).then(() => {
          if (view !== v || closed) return;
          v.animate?.([{ transform: `translateX(${fromLeft ? -24 : 24}px)`, opacity: 0.6 }, { transform: 'none', opacity: 1 }],
            { duration: 180, easing: 'cubic-bezier(0.2, 0.85, 0.25, 1)' });
        });
      }
    }
  }

  // —— 外壳 ——
  const titleEl = el('span', { class: 'bk-top-title' }, meta.title || '');
  const chapterEl = el('span', { class: 'bk-top-chapter' });
  const pctEl = el('span', { class: 'bk-num' }, '0%');
  const locEl = el('span', { class: 'bk-bottom-loc' });
  const slider = el('input', { class: 'bk-slider', type: 'range', min: '0', max: '1', step: '0.0005', value: '0', 'aria-label': '阅读进度' });
  const btn = (label, onclick, extra = {}) => el('button', { type: 'button', class: 'bk-btn', onclick, ...extra }, label);
  const markBtn = btn('书签', () => void toggleBookmark(), { class: 'bk-btn is-mark', 'aria-pressed': 'false', 'aria-disabled': 'true', 'aria-label': '正在定位当前阅读页' });
  const ttsBtn = btn('听书', () => tts.toggle(), { class: 'bk-btn is-tts', 'aria-pressed': 'false', 'aria-label': '多角色听书' });
  const top = el('header', { class: 'bk-top' },
    el('div', { class: 'bk-capsule is-title' },
      btn('书架', () => close(), { class: 'bk-btn is-back', 'aria-label': '回到书架' }),
      el('div', { class: 'bk-top-text' }, titleEl, chapterEl)),
    el('div', { class: 'bk-capsule is-tools' },
      ttsBtn,
      btn('目录', () => openDrawer('toc'), { 'aria-label': '目录' }),
      btn('搜索', () => openSearch(), { 'aria-label': '书内搜索' }),
      markBtn,
      btn('Aa', () => togglePanel(), { 'aria-label': '排版与主题' })));
  const bottom = el('footer', { class: 'bk-bottom' },
    el('div', { class: 'bk-capsule is-wide' }, pctEl, slider, locEl));
  const footChapter = el('span', { class: 'bk-foot-chapter' });
  const footPos = el('span', { class: 'bk-foot-pos bk-num' });
  const foot = el('div', { class: 'bk-foot', 'aria-hidden': 'true' }, footChapter, footPos);
  const ribbon = el('div', { class: 'bk-ribbon', 'aria-hidden': 'true' });
  const backBtn = el('button', { type: 'button', class: 'bk-backpill', hidden: true, onclick: () => goBack() }, '回到刚才位置');
  const formatVolLabel = (v) => {
    const s = v?.series;
    if (s?.label) return /^\d+(?:\.\d+)?$/.test(String(s.label)) ? `第 ${s.label} 卷` : String(s.label);
    if (s?.volume) return `第 ${s.volume} 卷`;
    return v?.title || '下一卷';
  };
  const nextVolBtn = el('button', { type: 'button', class: 'bk-nextvol-pill', hidden: true, onclick: () => void goNextVolume() });
  function goNextVolume() {
    if (!nextVolume?.id) return;
    if (typeof onOpenBook === 'function') {
      onOpenBook(nextVolume);
    } else {
      close();
    }
  }
  const drawerBody = el('div', { class: 'bk-drawer-body' });
  const drawerHead = el('div', { class: 'bk-drawer-head' });
  const drawer = el('aside', { class: 'bk-drawer', hidden: true, 'aria-label': '目录、书签与划线' }, drawerHead, drawerBody);
  const scrim = el('div', { class: 'bk-scrim', hidden: true, onclick: () => dismissLayer() });
  const panel = el('div', { class: 'bk-panel', hidden: true, role: 'dialog', 'aria-label': '排版与主题' });
  const selBar = el('div', { class: 'bk-sel', hidden: true, role: 'toolbar', 'aria-label': '选中的文字' },
    btn('从这读', () => {
      const sel = selection;
      if (!sel) return;
      selBar.hidden = true; view?.deselect?.(); selection = null;
      tts.startFromSelection({ pIdx: sel.pIdx, quote: sel.quote });
    }),
    btn('复制', () => void copySelection()),
    btn('划线', () => void saveSelection({ edit: false })),
    btn('写想法', () => void saveSelection({ edit: true })),
    btn('精解', () => explainSelection()),
    btn('纠音', () => {
      const sel = selection;
      if (!sel) return;
      selBar.hidden = true; view?.deselect?.(); selection = null;
      void tts.addPronunciation(sel.quote);
    }),
    btn('问小夏', () => askSelection()));
  const noteBox = el('div', { class: 'bk-note', hidden: true, role: 'dialog', 'aria-label': '划线与想法' });
  const loadingEl = el('div', { class: 'bk-loading' }, el('span', {}, '正在打开…'));
  const root = el('div', { class: 'bk-reader', 'data-chrome': 'on', 'data-theme': resolveTheme(prefs().theme) },
    loadingEl, foot, ribbon, backBtn, nextVolBtn, top, bottom, scrim, drawer, panel, selBar, noteBox);

  host.append(root);
  spaceRoot?.classList.add('is-book-reading');
  onPresenceChange({ label: `读《${meta.title || ''}》` });

  // —— 显隐：轻点中间切换；翻页时收起；鼠标移到上下边缘叫回。不再计时自己消失（点空的元凶） ——
  const anyLayer = () => !drawer.hidden || !panel.hidden || !noteBox.hidden || !selBar.hidden
    || tts.hasLayer()
    || Boolean(root.querySelector('.bk-cog-card:not([hidden]), .bk-footnote-pop:not([hidden])'));
  function setChrome(on) {
    root.dataset.chrome = on ? 'on' : 'off';
  }
  const poke = () => { lastActive = Date.now(); };
  const nearEdge = (y) => y < 90 || y > window.innerHeight - 90;
  root.addEventListener('pointermove', (e) => { poke(); if (e.pointerType === 'mouse' && nearEdge(e.clientY) && root.dataset.chrome !== 'on') setChrome(true); });

  const tts = createWebTTSController({
    bookId,
    bookLanguage: meta.language || '',
    getBook: () => meta,
    root,
    getView: () => view,
    getHere: () => here,
    getPrefs: prefs,
    setPref: (k, v) => {
      state.prefs = { ...prefs(), [k]: v };
      scheduleSave();
    },
    onStateChange: ({ active: on }) => {
      ttsBtn.setAttribute('aria-pressed', String(Boolean(on)));
      root.dataset.tts = on ? 'on' : 'off';
    },
  });

  const cognition = createCognitionController({
    bookId,
    sha256: meta.sha256 || '',
    bookLanguage: meta.language || 'ja',
    getPrefs: prefs,
    getSpoilerMode: () => spoilerBoundary?.spoiler_mode || 'protect',
    placeFloating,
    getChapterTitle: () => here.chapter,
    getFraction: () => here.fraction,
    onSpoilerUpdated: (b) => {
      spoilerBoundary = b;
      if (view && cognitionEnabled) for (const { index } of view.renderer?.getContents?.() || []) void cognition.onSectionReady(view, index);
    },
    onProfileMutated: () => {
      if (view && cognitionEnabled) for (const { index } of view.renderer?.getContents?.() || []) void cognition.onSectionReady(view, index);
    },
    onAskNijika: (quote, chapter) => {
      if (typeof onAskNijika !== 'function') { toast('打开对话就能问她', 'ok'); return; }
      const title = meta.title || '';
      const where = chapter ? `「${chapter}」` : '';
      onAskNijika({
        area: '阅读',
        title: `《${title}》`,
        prompt: quote ? `我在读《${title}》${where}，读到这一段想和你聊聊：\n「${quote}」` : `我在读《${title}》${where}，想和你聊聊`,
        context: `来自阅读《${title}》${chapter ? ` · ${chapter}` : ''}（进度 ${pct(here.fraction)}）${quote ? `\n原文：${quote}` : ''}`,
        scope: { area: 'books', object: String(bookId) },
        focus_context: { kind: 'book', id: String(bookId), title: `《${title}》`, subtitle: chapter || '', summary: quote || '', chapter_title: chapter, chapter_index: here.chapterIndex, excerpt: quote || '' },
      });
    },
  });

  // —— 进度与时长 ——
  function tick() {
    const now = Date.now();
    const dt = Math.min(now - lastTick, 60_000);
    lastTick = now;
    if (document.visibilityState === 'visible' && (now - lastActive < IDLE_CUTOFF_MS || tts.isPlaying?.())) pendingSeconds += dt / 1000;
  }
  const ticker = setInterval(tick, 15_000);
  function payload() {
    tick();
    const secs = Math.floor(pendingSeconds);
    return {
      body: {
        cfi: here.cfi, fraction: here.fraction, chapter_title: here.chapter,
        chapter_index: here.chapterIndex,
        session_seconds: secs, client: 'web', prefs: prefs(),
        client_updated_at: new Date().toISOString(),
      },
      secs,
    };
  }
  const checkpointKey = 'hk.books.position.' + bookId;
  function localPosition() {
    try { return JSON.parse(localStorage.getItem(checkpointKey)); } catch { return null; }
  }
  let warned = false;
  async function flush({ keepalive = false } = {}) {
    clearTimeout(saveTimer);
    if (!here.cfi) return;
    const { body, secs } = payload();
    let persisted = false;
    try {
      localStorage.setItem(checkpointKey, JSON.stringify(body));
      persisted = true;
    } catch { /* private browsing */ }
    pendingSeconds -= secs;   // Reserve these seconds before a second flush can read them.
    const previous = readingWrites.get(bookId)?.task || Promise.resolve();
    const task = previous.then(async () => {
      try {
        const r = await fetch(`/api/books/${bookId}/reading`, {
          method: 'PUT', credentials: 'same-origin', keepalive,
          headers: { 'Content-Type': 'application/json', Accept: 'application/json' }, body: JSON.stringify(body),
        });
        if (!r.ok) throw Error();
        const receipt = await r.json();
        if (receipt.position_conflict) toast('另一台设备有更新的进度，重新打开可查看', 'error');
        if (localPosition()?.client_updated_at === body.client_updated_at) {
          try { localStorage.removeItem(checkpointKey); } catch { /* private browsing */ }
        }
        warned = false;
      } catch {
        pendingSeconds += secs;
        if (!warned) toast(persisted ? '进度已保留在本机，暂未同步' : '阅读进度保存失败', 'error');
        warned = true;
      }
    });
    const write = { body, task };
    readingWrites.set(bookId, write);
    await task;
    if (readingWrites.get(bookId) === write) readingWrites.delete(bookId);
  }
  const scheduleSave = () => { clearTimeout(saveTimer); saveTimer = setTimeout(() => void flush(), SAVE_DEBOUNCE_MS); };
  const onVisibility = () => { if (document.visibilityState === 'hidden') void flush({ keepalive: true }); else { lastTick = Date.now(); poke(); } };
  const onPageHide = () => void flush({ keepalive: true });
  document.addEventListener('visibilitychange', onVisibility);
  window.addEventListener('pagehide', onPageHide);
  const darkQuery = (() => { try { return matchMedia('(prefers-color-scheme: dark)'); } catch { return null; } })();
  const onSchemeChange = () => { if (prefs().theme === 'auto') applyPrefs(); };
  darkQuery?.addEventListener?.('change', onSchemeChange);

  // —— 排版面板 ——
  function updatePageAnimation() {
    const p = prefs();
    view?.renderer?.toggleAttribute('animated', !reducedMotion() && root.dataset.vertical !== '1' && p.pageTransition !== 'fade');
  }
  function applyPrefs() {
    const p = prefs();
    root.dataset.theme = resolveTheme(p.theme);
    const renderer = view?.renderer;
    if (!renderer) return;
    const narrow = window.innerWidth < 720;
    const m = MARGINS[p.margin];
    renderer.setStyles?.(bookCSS(p));
    const layout = {
      flow: p.flow,
      margin: '12px',
      gap: `${m.gap[narrow ? 0 : 1]}%`,
      'max-inline-size': `${m.inline}px`,
      'max-column-count': narrow ? '1' : '2',
    };
    for (const [key, value] of Object.entries(layout)) {
      if (renderer.getAttribute(key) !== value) renderer.setAttribute(key, value);
    }
    updatePageAnimation();
  }
  function setPref(k, v) {
    const before = prefs();
    state.prefs = { ...before, [k]: v };
    if (k === 'writingMode' && before.writingMode !== v) void remount();
    else if ((k === 'aidMode' || k === 'furiganaMode') && cognitionEnabled && view) {
      if (state.prefs.aidMode === 'off') { cognition.clearAllOverlays(view); cognition.hidePopups(); }
      else for (const { index } of view.renderer?.getContents?.() || []) void cognition.onSectionReady(view, index);
    } else applyPrefs();
    renderPanel();
    scheduleSave();
  }
  function turnHint() {
    const p = prefs();
    const next = turnAction('tap-left', bookDir(), p.turnMode) === 'next' ? '点左边、向右滑' : '点右边、向左滑';
    return `现在${next}是下一页`;
  }
  function renderPanel() {
    const p = prefs();
    const chips = (key, options, current) => options.map(([id, label]) => el('button', {
      type: 'button', class: 'bk-chip', 'aria-pressed': String(current) === String(id) ? 'true' : 'false', onclick: () => setPref(key, id),
    }, label));
    const row = (label, ...kids) => el('div', { class: 'bk-panel-row' }, el('span', { class: 'bk-panel-label' }, label), ...kids);
    panel.replaceChildren(...[
      row('主题', ...Object.entries(THEMES).map(([id, t]) => {
        const shown = THEMES[id === 'auto' ? resolveTheme('auto') : id];
        return el('button', {
          type: 'button', class: `bk-swatch${id === 'auto' ? ' is-auto' : ''}`, 'data-theme-swatch': id, 'aria-pressed': p.theme === id ? 'true' : 'false',
          style: `--sw-bg:${shown.bg};--sw-ink:${shown.ink}`, onclick: () => setPref('theme', id),
        }, t.label);
      })),
      row('字号',
        btn('A−', () => setPref('font', clamp(p.font - 10, FONT_MIN, FONT_MAX)), { 'aria-label': '字号小一点', disabled: p.font <= FONT_MIN }),
        el('span', { class: 'bk-num bk-panel-val' }, `${p.font}%`),
        btn('A+', () => setPref('font', clamp(p.font + 10, FONT_MIN, FONT_MAX)), { 'aria-label': '字号大一点', disabled: p.font >= FONT_MAX })),
      row('字形', ...chips('face', Object.entries(FACES).map(([id, f]) => [id, f.label]), p.face)),
      row('行距', ...chips('lineHeight', LINE_HEIGHTS, p.lineHeight)),
      row('页边', ...chips('margin', Object.entries(MARGINS).map(([id, m]) => [id, m.label]), p.margin)),
      row('方式', ...chips('flow', [['paginated', '翻页'], ['scrolled', '滚动']], p.flow)),
      p.flow === 'paginated' ? row('动效', ...chips('pageTransition', [['slide', '平推'], ['fade', '淡入']], p.pageTransition === 'fade' ? 'fade' : 'slide')) : null,
      bookVertical ? row('排版', ...chips('writingMode', [['auto', '原书竖排'], ['horizontal', '横排']], p.writingMode)) : null,
      p.flow === 'paginated' ? row('翻页', ...chips('turnMode', [['book', '跟着书'], ['ltr', '总是左开']], p.turnMode)) : null,
      cognitionEnabled ? el('strong', { class: 'bk-aid-label' }, '阅读辅助') : null,
      cognitionEnabled ? row('查词', ...chips('tapLookup', [['single', '单点'], ['doubleTap', '双击']], p.tapLookup)) : null,
      cognitionEnabled ? row('理解', ...chips('aidMode', [['adaptive', '轻助读'], ['off', '纯原文']], p.aidMode)) : null,
      cognitionEnabled && p.aidMode !== 'off' && (bookVertical || meta.language === 'ja')
        ? row('注音', ...chips('furiganaMode', [['smart', '按需'], ['all', '全注'], ['off', '关']], p.furiganaMode))
        : null,
      cognitionEnabled && p.aidMode !== 'off' && p.furiganaMode !== 'off' && (bookVertical || meta.language === 'ja')
        ? row('融色', ...chips('furiganaStyle', [['blend', '同原书'], ['subtle', '轻淡']], p.furiganaStyle))
        : null,
      cognitionEnabled ? row('剧透', ...(['protect', 'reread_open', 'unlocked'].map((m) => el('button', {
        type: 'button', class: 'bk-chip',
        'aria-pressed': String((spoilerBoundary?.spoiler_mode || 'protect') === m),
        onclick: async () => { await cognition.setSpoilerMode(m); renderPanel(); },
      }, { protect: '防剧透', reread_open: '重读开', unlocked: '允许剧透' }[m])))) : null,
      p.flow === 'paginated' ? el('p', { class: 'bk-panel-hint' }, turnHint()) : null,
    ].filter(Boolean));
  }
  function togglePanel() {
    if (!panel.hidden) { panel.hidden = true; return; }
    hideLayers();
    renderPanel();
    panel.hidden = false;
    setChrome(true);
  }

  // —— 抽屉：目录 / 书签 / 划线 / 认知；另一种是书内搜索 ——
  let drawerTab = 'toc';
  let drawerMode = 'tabs';      // 'tabs' | 'search'
  const tabLabel = (id) => ({
    toc: '目录',
    marks: `书签${bookmarks.length ? ` ${bookmarks.length}` : ''}`,
    notes: `划线${highlights.length ? ` ${highlights.length}` : ''}`,
    cognition: '认知',
  })[id];
  function jumpTo(target) {
    hideLayers();
    if (!view) return;
    tts.noteManualTurn();
    void view.goTo(target);
  }
  function renderDrawer() {
    if (drawerMode === 'search') { renderSearchHead(); renderSearchResults(); return; }
    const tabList = cognitionEnabled ? ['toc', 'marks', 'notes', 'cognition'] : ['toc', 'marks', 'notes'];
    drawerHead.replaceChildren(el('div', { class: 'bk-drawer-tabs', role: 'tablist' }, ...tabList.map((id) => el('button', {
      type: 'button', role: 'tab', class: 'bk-drawer-tab', 'aria-selected': drawerTab === id ? 'true' : 'false',
      onclick: () => { drawerTab = id; renderDrawer(); },
    }, tabLabel(id)))));
    if (drawerTab === 'cognition') {
      void cognition.renderProfileDrawer(drawerBody);
      return;
    }
    if (drawerTab === 'toc') {
      const toc = flattenToc(view?.book?.toc);
      const current = view?.lastLocation?.tocItem?.href || '';
      drawerBody.replaceChildren(toc.length
        ? el('ol', { class: 'bk-toc' }, ...toc.map((t) => el('li', {},
          el('button', {
            type: 'button', class: 'bk-toc-item', style: `--d:${t.depth}`, 'aria-current': t.href && t.href === current ? 'true' : null,
            onclick: () => jumpTo(t.href),
          }, t.label))))
        : el('p', { class: 'bk-drawer-empty' }, '这本书没有目录。'));
      drawerBody.querySelector('[aria-current="true"]')?.scrollIntoView?.({ block: 'center' });
      return;
    }
    if (drawerTab === 'marks') {
      drawerBody.replaceChildren(bookmarks.length
        ? el('ul', { class: 'bk-notes' }, ...bookmarks.map((b) => el('li', { class: 'bk-mark-row' },
          el('button', { type: 'button', class: 'bk-note-item is-mark', onclick: () => jumpTo(b.cfi) },
            el('span', { class: 'bk-note-quote' }, b.excerpt || b.chapter_title || '（这一页）'),
            el('span', { class: 'bk-note-meta' }, [b.chapter_title, pct(b.fraction), (b.created_at || '').slice(0, 10)].filter(Boolean).join(' · '))),
          el('button', { type: 'button', class: 'bk-btn is-quiet bk-mark-del', 'aria-label': '删除这枚书签', 'data-mark-id': b.id,
            'aria-disabled': String(bookmarkDeletes.has(b.id)), onclick: () => void removeBookmark(b) }, '删除'))))
        : el('p', { class: 'bk-drawer-empty' }, '点顶上的「书签」把这一页折个角。'));
      return;
    }
    drawerBody.replaceChildren(highlights.length
      ? el('ul', { class: 'bk-notes' }, ...highlights.map((h) => el('li', {},
        el('button', {
          type: 'button', class: 'bk-note-item', style: `--hl:${HL_COLORS[h.color] || HL_COLORS.amber}`,
          onclick: () => jumpTo(h.cfi),
        },
        el('span', { class: 'bk-note-quote' }, h.quote),
        h.note ? el('span', { class: 'bk-note-text' }, h.note) : null,
        el('span', { class: 'bk-note-meta' }, [h.chapter_title, (h.created_at || '').slice(0, 10)].filter(Boolean).join(' · '))))))
      : el('p', { class: 'bk-drawer-empty' }, '选中文字就能划线、写想法。'));
  }
  function showDrawer() {
    drawer.hidden = false;
    scrim.hidden = false;
    setChrome(true);
  }
  function openDrawer(tab) {
    if (!drawer.hidden && drawerMode === 'tabs' && drawerTab === tab) { hideLayers(); return; }
    hideLayers();
    drawerMode = 'tabs';
    drawerTab = tab;
    renderDrawer();
    showDrawer();
  }

  // —— 书内搜索：foliate-js 的 view.search() 流式给结果，命中处由它画框 ——
  const search = { query: '', seq: 0, groups: [], count: 0, progress: 0, done: false, failed: false };
  const searchInput = el('input', {
    class: 'bk-search-input', type: 'search', placeholder: '在这本书里搜', 'aria-label': '在这本书里搜', enterkeyhint: 'search', autocomplete: 'off',
  });
  let searchIme = createImeTracker(searchInput);
  searchInput.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' && e.key !== 'Escape') return;
    if (searchIme.isComposing() || e.isComposing || e.keyCode === 229 || e.which === 229) {
      e.stopPropagation();
      return; // the input method still owns this key
    }
    e.preventDefault();
    if (searchIme.isInGraceWindow()) { e.stopPropagation(); return; }
    if (e.key === 'Escape') { e.stopPropagation(); closeSearch(); }
    else if (!e.repeat) void runSearch(searchInput.value);
  });
  const searchStatus = el('span', { class: 'bk-search-status bk-num', 'aria-live': 'polite' });
  function renderSearchHead() {
    drawerHead.replaceChildren(el('form', { class: 'bk-search', role: 'search', onsubmit: (e) => { e.preventDefault(); if (!searchIme.isActive()) void runSearch(searchInput.value); } },
      searchInput, searchStatus));
  }
  function excerptNode(ex) {
    if (!ex || typeof ex === 'string') return el('span', { class: 'bk-search-ex' }, String(ex || ''));
    return el('span', { class: 'bk-search-ex' }, ex.pre || '', el('mark', {}, ex.match || ''), ex.post || '');
  }
  function renderSearchResults() {
    searchStatus.textContent = !search.query ? '' : search.failed ? (search.count ? `已找到 ${search.count} 处，搜索中断` : '搜索中断')
      : search.done ? `${search.count} 处` : `搜索中 ${Math.round(search.progress * 100)}%`;
    const interrupted = search.failed ? el('p', { class: 'bk-drawer-empty' }, '搜索暂时没完成，可以按回车重试。') : null;
    if (interrupted && !search.count) { drawerBody.replaceChildren(interrupted); return; }
    if (!search.query) { drawerBody.replaceChildren(el('p', { class: 'bk-drawer-empty' }, '输入词语，回车搜全书。')); return; }
    if (search.done && !search.count) { drawerBody.replaceChildren(el('p', { class: 'bk-drawer-empty' }, `书里没有「${search.query}」。`)); return; }
    let shownCount = 0;
    const groups = [];
    for (const g of search.groups) {
      if (shownCount >= SEARCH_SHOW_MAX) break;
      const items = g.subitems.slice(0, SEARCH_SHOW_MAX - shownCount);
      shownCount += items.length;
      groups.push(el('li', { class: 'bk-search-group' },
        g.label ? el('div', { class: 'bk-search-chapter' }, g.label) : null,
        el('ul', {}, ...items.map((it) => el('li', {},
          el('button', { type: 'button', class: 'bk-search-hit', onclick: () => jumpTo(it.cfi) }, excerptNode(it.excerpt)))))));
    }
    drawerBody.replaceChildren(el('ol', { class: 'bk-search-list' }, ...groups),
      ...([interrupted, search.count > SEARCH_SHOW_MAX ? el('p', { class: 'bk-drawer-empty' }, `只列出前 ${SEARCH_SHOW_MAX} 处，换个更具体的词试试。`) : null].filter(Boolean)));
  }
  async function runSearch(raw) {
    const query = String(raw || '').trim();
    const seq = ++search.seq;
    try { view?.clearSearch(); } catch { /* ignore */ }
    Object.assign(search, { query, groups: [], count: 0, progress: 0, done: !query, failed: false });
    renderSearchResults();
    if (!query || !view) return;
    let lastPaint = 0;
    try {
      for await (const r of view.search({ query, drawOptions: { color: HL_COLORS.amber } })) {
        if (seq !== search.seq || closed) return;
        if (r === 'done') { search.done = true; break; }
        if (r.progress != null) search.progress = r.progress;
        if (r.subitems?.length) { search.groups.push(r); search.count += r.subitems.length; }
        if (Date.now() - lastPaint > 120) { lastPaint = Date.now(); renderSearchResults(); }
      }
    } catch {
      if (seq !== search.seq || closed) return;
      search.failed = true;
    }
    if (seq !== search.seq || closed) return;
    search.done = true;
    renderSearchResults();
  }
  function openSearch() {
    if (!drawer.hidden && drawerMode === 'search') { closeSearch(); return; }
    hideLayers();
    drawerMode = 'search';
    renderDrawer();
    showDrawer();
    setTimeout(() => {
      if (!closed && !drawer.hidden && drawerMode === 'search') { searchInput.focus(); searchInput.select(); }
    }, 30);
  }
  function closeSearch() {
    search.seq += 1;
    Object.assign(search, { query: '', groups: [], count: 0, progress: 0, done: false, failed: false });
    searchIme.destroy();
    searchIme = createImeTracker(searchInput);
    searchInput.value = '';
    try { view?.clearSearch(); } catch { /* ignore */ }
    hideLayers();
  }

  function hideLayers() {
    drawer.hidden = true;
    scrim.hidden = true;
    panel.hidden = true;
    noteBox.hidden = true;
    selBar.hidden = true;
    tts.hideLayer();
    cognition.hidePopups();
  }
  function dismissLayer() {
    if (tts.hideLayer()) return true;
    if (!drawer.hidden && drawerMode === 'search') { closeSearch(); return true; }
    if (!noteBox.hidden || !panel.hidden || !drawer.hidden || !selBar.hidden) {
      if (!selBar.hidden) view?.deselect?.();
      hideLayers();
      return true;
    }
    return false;
  }

  // —— 跳转回退：foliate-js 自己的 view.history 记着跳转前的位置；从目录、书签、划线、搜索、进度条跳过去后浮出一颗胶囊 ——
  function onHistoryChange() {
    if (closed || !view) return;
    if (backPill.programmatic) { backPill.programmatic = false; hideBackPill(); return; }
    if (!view.history?.canGoBack) { hideBackPill(); return; }
    backPill = { armed: true, turns: -1, programmatic: false };   // 跳过去那一次 relocate 不算翻页
    backBtn.dataset.side = bookDir() === 'rtl' ? 'right' : 'left';
    backBtn.hidden = false;
  }
  function hideBackPill() {
    backPill.armed = false;
    backBtn.hidden = true;
  }
  function goBack() {
    if (!view?.history?.canGoBack) { hideBackPill(); return; }
    backPill.programmatic = true;
    view.history.back();
    hideBackPill();
  }

  // —— 书签 ——
  const startCfi = () => { try { return CFI.collapse(here.cfi); } catch { return here.cfi; } };
  function marksOnPage() {
    if (!here.cfi || !CFI) return [];
    let lo;
    let hi;
    try { lo = CFI.collapse(here.cfi); hi = CFI.collapse(here.cfi, true); } catch { return []; }
    return bookmarks.filter((b) => {
      try { return CFI.compare(b.cfi, lo) >= 0 && CFI.compare(b.cfi, hi) <= 0; } catch { return false; }
    });
  }
  function syncMarkState() {
    const onPage = marksOnPage();
    const on = onPage.length > 0;
    const pending = !here.cfi || bookmarkAdds.has(startCfi()) || onPage.some(b => bookmarkDeletes.has(b.id));
    markBtn.setAttribute('aria-pressed', String(on));
    markBtn.setAttribute('aria-disabled', String(pending));
    markBtn.setAttribute('aria-label', !here.cfi ? '正在定位当前阅读页' : on ? '取消这一页的书签' : '给这一页加书签');
    root.dataset.marked = on ? '1' : '0';
    for (const button of drawerBody.querySelectorAll('[data-mark-id]')) {
      button.setAttribute('aria-disabled', String(bookmarkDeletes.has(Number(button.dataset.markId))));
    }
  }
  async function toggleBookmark() {
    if (!view || !here.cfi || closed) return;
    const cfi = startCfi();
    if (bookmarkAdds.has(cfi)) return;
    const onPage = marksOnPage();
    if (onPage.length) {
      if (onPage.some(b => bookmarkDeletes.has(b.id))) return;
      const results = await Promise.all(onPage.map(b => removeBookmark(b, { quiet: true })));
      if (!closed && results.every(Boolean)) toast('已取消书签');
      return;
    }
    let excerpt = '';
    try { excerpt = String(view.lastLocation?.range?.toString() || '').replace(/\s+/g, ' ').trim().slice(0, 80); } catch { excerpt = ''; }
    const body = JSON.stringify({ cfi, fraction: here.fraction, chapter_title: here.chapter, excerpt });
    bookmarkAdds.add(cfi);
    syncMarkState();
    try {
      const out = await api(`/api/books/${bookId}/bookmarks`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body,
      });
      if (closed) return;
      const b = out.bookmark;
      if (!b?.id || b.cfi !== cfi) throw new Error('没有收到这页的书签回执');
      bookmarks = [...bookmarks.filter((x) => x.id !== b.id), b].sort((a, c) => a.fraction - c.fraction || a.id - c.id);
      if (!drawer.hidden && drawerMode === 'tabs') renderDrawer();
      toast('已加书签');
    } catch (err) {
      if (!closed) toast(err?.message || '书签没加上', 'error');
    } finally {
      bookmarkAdds.delete(cfi);
      if (!closed) syncMarkState();
    }
  }
  async function removeBookmark(b, { quiet = false } = {}) {
    if (closed || bookmarkDeletes.has(b.id)) return false;
    bookmarkDeletes.add(b.id);
    syncMarkState();
    try {
      const receipt = await api(`/api/books/${bookId}/bookmarks/${b.id}`, { method: 'DELETE' });
      if (receipt?.ok !== true) throw new Error('没有收到书签取消回执');
      if (closed) return true;
      bookmarks = bookmarks.filter((x) => x.id !== b.id);
      if (!drawer.hidden && drawerMode === 'tabs') renderDrawer();
      if (!quiet) toast('已删掉这枚书签');
      return true;
    } catch (err) {
      if (!closed) toast(err?.message || '没删掉', 'error');
      return false;
    } finally {
      bookmarkDeletes.delete(b.id);
      if (!closed) syncMarkState();
    }
  }

  // —— 划线 ——
  function indexOfCfi(cfi) {
    if (hlIndex.has(cfi)) return hlIndex.get(cfi);
    let idx = null;
    try { idx = view.resolveNavigation(cfi)?.index ?? null; } catch { idx = null; }
    hlIndex.set(cfi, idx);
    return idx;
  }
  function drawHighlight(h) {
    hlByCfi.set(h.cfi, h);
    void view?.addAnnotation({ value: h.cfi }).catch(() => {});
  }
  async function copySelection() {
    const sel = selection;
    if (!sel) return;
    let ok = false;
    try { await navigator.clipboard.writeText(sel.quote); ok = true; } catch { ok = false; }
    if (!ok) { try { ok = sel.doc?.execCommand?.('copy') === true; } catch { ok = false; } }
    hideLayers();
    view?.deselect?.();
    selection = null;
    toast(ok ? '已复制' : '没复制上，长按自己复制吧', ok ? 'ok' : 'error');
  }
  async function saveSelection({ edit }) {
    const sel = selection;
    if (!sel) return;
    selBar.hidden = true;
    try {
      const out = await api(`/api/books/${bookId}/highlights`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ cfi: sel.cfi, quote: sel.quote, chapter_title: sel.chapter, color: 'amber' }),
      });
      const h = out.highlight;
      highlights.unshift(h);
      drawHighlight(h);
      view.deselect();
      selection = null;
      if (edit) openNote(h, sel.rect);
      else toast('已划线');
    } catch (err) {
      toast(err?.message || '划线没存上', 'error');
    }
  }
  function explainSelection() {
    const sel = selection;
    if (!sel) return;
    selBar.hidden = true;
    const ok = cognition.showForSelection(root, {
      quote: sel.quote,
      chapterIndex: sel.index,
      rect: sel.rect,
      startDepth: 2,
      pIdx: sel.pIdx,
      paragraph: sel.paragraph,
    });
    if (!ok) {
      // 未进预编译缓存时立刻走互动深度解析并带上真实段落上下文
      void api(`/api/books/${bookId}/explain`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          chapter_index: sel.index,
          quote: sel.quote,
          depth: 2,
          p_idx: sel.pIdx,
          paragraph: sel.paragraph,
        }),
      }).then((res) => {
        if (closed || !res?.entry) return;
        cognition.showDirectEntry(root, {
          entry: res.entry,
          quote: sel.quote,
          chapterIndex: sel.index,
          rect: sel.rect,
          startDepth: 2,
          pIdx: sel.pIdx,
          paragraph: sel.paragraph,
        });
      }).catch(() => {});
    }
  }
  function askSelection() {
    const sel = selection;
    if (!sel) return;
    hideLayers();
    view.deselect();
    const title = meta.title || '';
    const where = sel.chapter ? `「${sel.chapter}」` : '';
    if (typeof onAskNijika !== 'function') { toast('打开对话就能问她', 'ok'); return; }
    onAskNijika({
      area: '阅读',
      title: `《${title}》`,
      prompt: `我在读《${title}》${where}，读到这一段想和你聊聊：\n「${sel.quote}」`,
      context: `来自阅读《${title}》${sel.chapter ? ` · ${sel.chapter}` : ''}（进度 ${pct(here.fraction)}）\n原文：${sel.quote}`,
      scope: { area: 'books', object: String(bookId) },
    });
  }
  function placeFloating(node, rect) {
    if (!rect) return;
    node.style.visibility = 'hidden';
    node.hidden = false;
    const w = node.offsetWidth || 220;
    const h = node.offsetHeight || 44;
    let x;
    let y;
    if (root.dataset.vertical === '1') {
      // 竖排：选区是一条竖列，浮层放在这一列左边（读的方向的下一列），放不下再放右边，不压住正在读的字
      x = rect.left - w - 12;
      if (x < 12) x = rect.left + rect.width + 12;
      x = clamp(x, 12, window.innerWidth - w - 12);
      y = clamp(rect.top + Math.min(rect.height, 240) / 2 - h / 2, 12, window.innerHeight - h - 12);
    } else {
      x = clamp(rect.left + rect.width / 2 - w / 2, 12, window.innerWidth - w - 12);
      y = rect.top - h - 12;
      if (y < 12) y = Math.min(rect.bottom + 12, window.innerHeight - h - 12);
    }
    if (node.classList.contains('bk-cog-card') && !selBar.hidden) {
      const sr = selBar.getBoundingClientRect();
      if (y < sr.bottom + 8 && y + h > sr.top - 8) {
        const below = sr.bottom + 8;
        y = below + h <= window.innerHeight - 12 ? below : Math.max(12, sr.top - h - 8);
      }
    }
    node.style.left = `${Math.round(x)}px`;
    node.style.top = `${Math.round(y)}px`;
    node.style.visibility = '';
  }
  const noteWrites = new Set();
  function openNote(h, rect) {
    hideLayers();
    const id = String(h.id);
    noteBox.dataset.noteId = id;
    const area = el('textarea', { class: 'bk-note-input', rows: '4', placeholder: '写下这一刻的想法…', 'aria-label': '想法' });
    area.value = h.note || '';
    const isCurrent = () => !closed && !noteBox.hidden && noteBox.contains(area);
    function syncButtons() {
      if (noteBox.dataset.noteId !== id) return;
      const busy = String(noteWrites.has(id));
      for (const button of noteBox.querySelectorAll('button')) button.setAttribute('aria-disabled', busy);
    }
    async function write(action, fallback) {
      if (!isCurrent() || noteWrites.has(id)) return;
      noteWrites.add(id);
      syncButtons();
      try { await action(); }
      catch (err) { if (isCurrent()) toast(err?.message || fallback, 'error'); }
      finally { noteWrites.delete(id); syncButtons(); }
    }
    const quote = el('blockquote', { class: 'bk-note-quote' }, h.quote);
    const patch = async (value) => {
      const out = await api(`/api/books/${bookId}/highlights/${id}`, {
        method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(value),
      });
      if (out?.ok !== true || String(out.highlight?.id) !== id) throw new Error('没有收到这条划线的保存回执');
      Object.assign(h, out.highlight);
    };
    const save = () => write(async () => {
      const draft = area.value;
      await patch({ note: draft });
      if (!isCurrent()) return;
      if (area.value !== draft) { toast('刚才的版本已保存，新改动还没保存。'); return; }
      noteBox.hidden = true;
      toast(h.note ? '想法记下了' : '已清空想法');
    }, '没存上');
    const recolor = (color) => write(async () => {
      await patch({ color });
      if (!closed) drawHighlight(h);
      if (noteBox.dataset.noteId === id) updateColor();
    }, '没改成');
    const remove = () => write(async () => {
      const out = await api(`/api/books/${bookId}/highlights/${id}`, { method: 'DELETE' });
      if (out?.ok !== true) throw new Error('没收到删除回执');
      highlights = highlights.filter((x) => x.id !== h.id);
      hlByCfi.delete(h.cfi);
      if (!closed) void view?.deleteAnnotation({ value: h.cfi }).catch(() => {});
      if (!isCurrent()) return;
      noteBox.hidden = true;
      toast('已删掉这条划线');
    }, '没删掉');
    const colorButtons = Object.entries(HL_COLORS).map(([key, color]) => el('button', {
      type: 'button', class: 'bk-dot', style: `--c:${color}`, 'aria-label': `换成${key}`,
      'data-color': key, onclick: () => void recolor(key),
    }));
    function updateColor() {
      const currentQuote = noteBox.querySelector('.bk-note-quote');
      currentQuote?.style.setProperty('--hl', HL_COLORS[h.color] || HL_COLORS.amber);
      for (const button of noteBox.querySelectorAll('.bk-dot')) {
        button.setAttribute('aria-pressed', String(button.dataset.color === h.color));
      }
    }
    noteBox.replaceChildren(
      quote,
      area,
      el('div', { class: 'bk-note-row' },
        el('div', { class: 'bk-note-colors' }, ...colorButtons),
        btn('删除', () => void remove(), { class: 'bk-btn is-quiet' }),
        btn('保存', () => void save(), { class: 'bk-btn is-solid' })));
    updateColor();
    syncButtons();
    placeFloating(noteBox, rect || { left: window.innerWidth / 2, top: window.innerHeight / 3, width: 0, height: 0, bottom: window.innerHeight / 3 });
    setChrome(true);
    setTimeout(() => { if (isCurrent()) area.focus(); }, 30);
  }

  // —— 键盘（壳在 iframe 外转进来；iframe 里的在 load 时各自挂） ——
  function key(e) {
    if (closed || isTyping(e.target)) return false;
    if (e.altKey && (e.key === 'a' || e.key === 'A')) {
      setPref('aidMode', prefs().aidMode === 'off' ? 'adaptive' : 'off');
      toast(prefs().aidMode === 'off' ? '已切至纯原文' : '已开启轻助读');
      return true;
    }
    if (e.metaKey || e.ctrlKey || e.altKey) return false;
    poke();
    const k = e.key;
    if (tts.hasLayer()) {
      if (k === ' ' && !e.target?.closest?.('button')) { tts.togglePause(); return true; }
      return false;
    }
    if (k === 'ArrowLeft') { turn('key-left'); return true; }
    if (k === 'ArrowRight') { turn('key-right'); return true; }
    if (k === ' ' && e.target?.closest?.('button')) return false;
    if (k === 'ArrowUp' || k === 'PageUp') { turn('prev'); return true; }
    if (k === 'ArrowDown' || k === 'PageDown' || (k === ' ' && !e.shiftKey)) { turn('next'); return true; }
    if (k === ' ' && e.shiftKey) { turn('prev'); return true; }
    return false;
  }

  // —— 触摸横滑：捕获阶段先认手势。单指、横向为主才归外壳，按 turnAction 翻；其余（竖滑、捏合、选字）原样交给分页器 ——
  function attachSwipe(target) {
    let g = null;
    const isIframeDoc = target && target !== view && target.nodeType === 9;
    const resetDrag = () => {
      if (view) {
        view.style.transition = '';
        view.style.transform = '';
      }
    };
    const hasSelection = () => {
      for (const { doc } of view?.renderer?.getContents?.() || []) {
        const s = doc?.getSelection?.();
        if (s && !s.isCollapsed) return true;
      }
      return false;
    };
    target.addEventListener('touchstart', (e) => {
      g = null;
      if (closed || prefs().flow !== 'paginated' || e.touches.length !== 1 || (globalThis.visualViewport?.scale || 1) > 1.01) return;
      const t = e.touches[0];
      g = { x: t.clientX, y: t.clientY, dx: 0, dy: 0, mode: null, shift: 0 };
    }, { capture: true, passive: true });
    target.addEventListener('touchmove', (e) => {
      if (prefs().flow === 'scrolled' && e.touches.length === 1) tts.noteManualTurn();
      if (!g) return;
      if (e.touches.length !== 1) { g = null; resetDrag(); return; }
      const t = e.touches[0];
      // iframe 随 view 产生 translateX 偏移时，iframe 内 t.clientX 会同步回退 shift，补回 shift 保持真实屏幕位移
      g.dx = (t.clientX + (isIframeDoc ? g.shift : 0)) - g.x;
      g.dy = t.clientY - g.y;
      if (!g.mode) {
        if (Math.abs(g.dx) < 10 && Math.abs(g.dy) < 10) { e.stopPropagation(); if (e.cancelable) e.preventDefault(); return; }
        g.mode = Math.abs(g.dx) > Math.abs(g.dy) * 1.2 && !hasSelection() ? 'swipe' : 'native';
      }
      if (g.mode === 'swipe') {
        e.stopPropagation();
        if (e.cancelable) e.preventDefault();
        if (view && !reducedMotion()) {
          g.shift = clamp(g.dx * 0.24, -44, 44);
          view.style.transition = 'none';
          view.style.transform = `translateX(${g.shift.toFixed(1)}px)`;
        }
      } else {
        g = null;   // 交还分页器：上下滑在竖排书里照旧翻页
        resetDrag();
      }
    }, { capture: true, passive: false });
    target.addEventListener('touchend', (e) => {
      const cur = g;
      g = null;
      if (!cur || cur.mode !== 'swipe') { resetDrag(); return; }
      e.stopPropagation();
      resetDrag();
      if (Math.abs(cur.dx) > SWIPE_MIN_PX && Math.abs(cur.dx) > Math.abs(cur.dy) * 1.2) {
        suppressClickUntil = Date.now() + SWIPE_CLICK_GUARD_MS;
        turn(cur.dx > 0 ? 'swipe-right' : 'swipe-left');
      }
    }, { capture: true });
    target.addEventListener('touchcancel', () => { g = null; resetDrag(); }, { capture: true });
  }

  function onSectionLoad({ doc, index }) {
    try {
      const vertical = /^vertical/.test(getComputedStyle(doc.body).writingMode);
      root.dataset.vertical = vertical ? '1' : '0';
      if (vertical) bookVertical = true;
      updatePageAnimation();
    } catch { /* ignore */ }
    attachSwipe(doc);
    const checkSelection = () => {
      const sel = doc.getSelection?.();
      if (!sel || sel.isCollapsed || !sel.rangeCount) { if (!selBar.hidden) selBar.hidden = true; selection = null; return; }
      const range = sel.getRangeAt(0);
      const quote = extractBaseTextFromRange(range) || sel.toString().replace(/\s+\n/g, '\n').trim();
      if (!quote) return;
      let cfi = '';
      try { cfi = view.getCFI(index, range); } catch { cfi = ''; }
      if (!cfi) return;
      const r = range.getBoundingClientRect();
      const f = frameRect(doc);
      const rect = { left: f.left + r.left, top: f.top + r.top, width: r.width, height: r.height, bottom: f.top + r.bottom };
      const chapter = normalizeChapterTitle(view.getProgressOf?.(index, range)?.tocItem?.label || here.chapter || '');
      // 顺手提取所在段落与段号，展开深层精解时可送完整语境给后端
      let pIdx = null;
      let paragraph = '';
      try {
        const pIndex = cognition.getPIndex(doc);
        const startNode = range.startContainer?.nodeType === 3 ? range.startContainer : null;
        const foundP = startNode ? pIndex?.paragraphs?.find((p) => p.segs.some((s) => s.node === startNode)) : null;
        if (foundP) { pIdx = foundP.pIdx; paragraph = foundP.text.slice(0, 800); }
      } catch { /* ignore */ }
      selection = { cfi, quote: quote.slice(0, 4000), chapter: String(chapter).trim(), index, rect, doc, pIdx, paragraph };
      panel.hidden = true;
      noteBox.hidden = true;
      placeFloating(selBar, rect);
      if (cognitionEnabled && prefs().aidMode !== 'off') {
        const hitRect = { left: rect.left, top: Math.max(12, rect.top - 16), width: rect.width, height: 1, bottom: rect.top };
        cognition.showForSelection(root, { quote: selection.quote, chapterIndex: index, rect: hitRect, startDepth: 1, pIdx, paragraph });
      }
    };
    let selTimer = 0;
    doc.addEventListener('selectionchange', () => { clearTimeout(selTimer); selTimer = setTimeout(checkSelection, 280); });
    doc.addEventListener('pointerup', () => { clearTimeout(selTimer); selTimer = setTimeout(checkSelection, 30); });
    doc.addEventListener('dblclick', (e) => {
      clearTimeout(clickTimer);
      if (!cognitionEnabled || prefs().aidMode === 'off' || prefs().tapLookup !== 'doubleTap') return;
      if (e.target?.closest?.('a[href], button, img')) return;
      lastAnnotationAt = Date.now();
      void cognition.lookupAtPoint(root, doc, e.clientX, e.clientY, index);
    });
    doc.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') { e.preventDefault(); if (!dismissLayer()) close(); return; }
      if (key(e)) e.preventDefault();
    });
    doc.addEventListener('pointermove', (e) => {   // 书页在 iframe 里：鼠标移到上下边缘也要叫回胶囊
      poke();
      if (e.pointerType === 'mouse' && root.dataset.chrome !== 'on' && nearEdge(frameRect(doc).top + e.clientY)) setChrome(true);
    }, { passive: true });
    doc.addEventListener('wheel', onWheel, { passive: false });
    doc.addEventListener('click', (e) => {
      poke();
      clearTimeout(clickTimer);
      if (e.detail > 1 || Date.now() < suppressClickUntil) return;            // 刚横滑翻过页：手指抬起的那一下不再算点击
      if (cognitionEnabled && cognition.handleLinkClick(root, doc, e)) { lastAnnotationAt = Date.now(); return; }
      if (e.target?.closest?.('a[href]')) return;
      if (e.altKey && cognitionEnabled && prefs().aidMode !== 'off') {
        e.preventDefault();
        lastAnnotationAt = Date.now();
        void cognition.lookupAtPoint(root, doc, e.clientX, e.clientY, index);
        return;
      }
      const sel = doc.getSelection?.();
      if (sel && !sel.isCollapsed) return;
      if (cognitionEnabled && prefs().aidMode !== 'off') {
        const ruby = e.target?.closest?.('ruby');
        const pIndex = cognition.getPIndex(doc);
        const hit = ruby
          ? (ruby.hasAttribute('data-hk-furi') ? resolveRubyTap : resolveOriginalRubyTap)(doc, ruby, pIndex)
          : prefs().tapLookup === 'single' && resolveWordAtPoint(doc, e.clientX, e.clientY, meta.language?.slice(0, 2), pIndex);
        if (hit?.surface) {
          lastAnnotationAt = Date.now();
          void cognition.lookupFromHit(root, hit, index).then(ok => {
            if (!ok && !closed) toast('未查到「' + hit.surface + '」的释义');
          });
          return;
        }
      }
      const f = frameRect(doc);
      const x = f.left + e.clientX;
      const delay = prefs().tapLookup === 'doubleTap' && textAtPoint(doc, e.clientX, e.clientY) ? 300 : 0;
      const clickedAt = Date.now();
      clickTimer = setTimeout(() => {
        if (closed || !doc.defaultView || clickedAt - lastAnnotationAt < 120 || !doc.getSelection()?.isCollapsed) return;     // 点的是一条划线：交给 show-annotation
        if (anyLayer()) { hideLayers(); return; }
        const w = window.innerWidth;
        if (prefs().flow === 'paginated' && x < w * 0.28) turn('tap-left');
        else if (prefs().flow === 'paginated' && x > w * 0.72) turn('tap-right');
        else setChrome(root.dataset.chrome !== 'on');
      }, delay);
    });
  }

  function onRelocate({ detail }) {
    if (closed) return;
    poke();
    const prevChapterIndex = here.chapterIndex;
    const frac = Number(detail?.fraction) || 0;
    const loc = detail?.location || null;
    const resolvedIdx = Number.isFinite(detail?.index) ? Number(detail.index)
      : (detail?.cfi ? (indexOfCfi(detail.cfi) ?? here.chapterIndex) : here.chapterIndex);
    here = {
      fraction: frac, cfi: detail?.cfi || here.cfi, chapter: normalizeChapterTitle(detail?.tocItem?.label || ''),
      chapterIndex: Math.max(0, Number(resolvedIdx) || 0),
      location: loc, pageLabel: detail?.pageItem?.label ? String(detail.pageItem.label) : '',
    };
    pctEl.textContent = pct(frac);
    slider.value = String(frac);
    chapterEl.textContent = here.chapter;
    const where = here.pageLabel ? `第 ${here.pageLabel} 页`
      : (loc && Number.isFinite(loc.current) && loc.total ? `${loc.current + 1} / ${loc.total}` : '');
    locEl.textContent = where || here.chapter;
    footChapter.textContent = here.chapter;
    footPos.textContent = [pct(frac), where].filter(Boolean).join(' · ');
    if (!selBar.hidden) { selBar.hidden = true; selection = null; }
    if (backPill.armed && ++backPill.turns >= BACK_PILL_TURNS) hideBackPill();
    if (nextVolume) {
      nextVolBtn.textContent = `下一卷 · ${formatVolLabel(nextVolume)} ›`;
      nextVolBtn.hidden = frac < 0.985;
    } else {
      nextVolBtn.hidden = true;
    }
    syncMarkState();
    if (here.chapterIndex !== prevChapterIndex && here.cfi) void flush();
    else scheduleSave();
  }

  const cancelOpen = () => close({ silent: true });
  signal?.addEventListener('abort', cancelOpen, { once: true });
  function close({ silent = false } = {}) {
    if (closed) return;
    closed = true;
    clearTimeout(clickTimer);
    signal?.removeEventListener('abort', cancelOpen);
    tts.dispose();
    cognition.dispose();
    searchIme.destroy();
    const saved = flush({ keepalive: true });
    clearInterval(ticker);
    search.seq += 1;
    document.removeEventListener('visibilitychange', onVisibility);
    window.removeEventListener('pagehide', onPageHide);
    darkQuery?.removeEventListener?.('change', onSchemeChange);
    try { view?.close?.(); } catch { /* ignore */ }
    root.remove();
    spaceRoot?.classList.remove('is-book-reading');
    if (!silent) onClose(saved);
  }

  // 拖进度条只预览到哪儿，松手才跳：一次拖动只记一条跳转历史，「回到刚才位置」回的是拖之前那页
  slider.addEventListener('input', () => { poke(); pctEl.textContent = pct(slider.value); });
  slider.addEventListener('change', () => { poke(); tts.noteManualTurn(); void view?.goToFraction(Number(slider.value)); });

  // —— 内核：建一个 <foliate-view> 打开书。强制横排 / 回原书竖排要整本重排（分页器只在载入章节时认排版方向），所以同一份文件在当前位置重开一次 ——
  async function mountView(lastLocation) {
    const v = document.createElement('foliate-view');
    v.className = 'bk-view';
    v.addEventListener('load', (e) => onSectionLoad(e.detail));
    v.addEventListener('relocate', onRelocate);
    v.addEventListener('create-overlay', (e) => {
      const { index } = e.detail;
      for (const h of highlights) if (indexOfCfi(h.cfi) === index) drawHighlight(h);
      if (cognitionEnabled) void cognition.onSectionReady(v, index);
    });
    v.addEventListener('draw-annotation', (e) => {
      const { draw, annotation } = e.detail;
      const h = hlByCfi.get(annotation.value);
      draw(Overlayer.highlight, { color: HL_COLORS[h?.color] || HL_COLORS.amber });
    });
    v.addEventListener('show-annotation', (e) => {
      const val = String(e.detail?.value || '');
      const range = e.detail?.range;
      let rect = null;
      try {
        const r = range.getBoundingClientRect();
        const f = frameRect(range.startContainer?.ownerDocument);
        rect = { left: f.left + r.left, top: f.top + r.top, width: r.width, height: r.height, bottom: f.top + r.bottom };
      } catch { rect = null; }
      if (cognitionEnabled && val.startsWith('hk-cue:')) {
        if (cognition.handleShowCue(root, { value: val, index: e.detail.index, range, rect })) {
          lastAnnotationAt = Date.now();
          return;
        }
      }
      const h = hlByCfi.get(val);
      if (!h) return;
      lastAnnotationAt = Date.now();
      openNote(h, rect);
    });
    v.addEventListener('external-link', (e) => { e.preventDefault(); window.open(e.detail.href_ || e.detail.a?.href, '_blank', 'noopener'); });
    attachSwipe(v);
    v.addEventListener('wheel', onWheel, { passive: false });
    const old = view;
    view = v;
    root.prepend(v);
    try { old?.close?.(); } catch { /* ignore */ }
    old?.remove();
    await v.open(bookFile);
    if (closed || view !== v) return false;
    installRubySafeCFI(v, CFI);
    preparePagination(v);
    applyPrefs();
    slider.dir = bookDir();
    root.dataset.dir = bookDir();
    hlIndex.clear();
    const fallbackLoc = Number.isInteger(state.current_chapter_index) && state.current_chapter_index > 0
      ? state.current_chapter_index
      : (Number(state.fraction) > 0.005 ? { fraction: Number(state.fraction) } : null);
    const targetLoc = lastLocation || fallbackLoc || null;
    try {
      await v.init({ lastLocation: targetLoc, showTextStart: true });
    } catch (err) {
      if (!targetLoc) throw err;
      await v.init({ lastLocation: null, showTextStart: true });
    }
    if (closed || view !== v) return false;
    slider.dir = bookDir();
    root.dataset.dir = bookDir();
    v.history?.addEventListener('index-change', onHistoryChange);
    return true;
  }
  async function remount() {
    if (!bookFile || closed) return;
    const at = here.cfi || state.cfi;
    hideBackPill();
    search.seq += 1;
    try {
      await mountView(at);
      renderPanel();
    } catch (err) { toast(err?.message || '重排没成', 'error'); }
  }

  // —— 打开 ——
  try {
    const checkpointAtOpen = readingWrites.get(bookId)?.body;
    const fileURL = ext => ext === 'txt' ? `/api/books/${bookId}/ebook` : `/api/books/${bookId}/file`;
    const fetchFile = ext => fetch(fileURL(ext), { credentials: 'same-origin', signal });
    const knownExt = meta.readable && meta.extension?.toLowerCase();
    const [{ Overlayer: OL }, reading, , cfiMod, earlyFile] = await Promise.all([
      import('/static/vendor/foliate-js/overlayer.js'),
      api(`/api/books/${bookId}/reading?client=web`, { signal }),
      import('/static/vendor/foliate-js/view.js'),
      import('/static/vendor/foliate-js/epubcfi.js'),
      knownExt ? fetchFile(knownExt) : null,
    ]);
    if (closed) return null;
    Overlayer = OL;
    CFI = cfiMod;
    meta = { ...meta, ...(reading?.book || {}) };
    const resolvedExt = String(meta.extension || '').toLowerCase();
    if (resolvedExt === 'pdf' || resolvedExt === 'cbz') {
      close({ silent: true });
      const mod = await import(resolvedExt === 'pdf' ? './books-pdf.js' : './books-comic.js');
      const fn = resolvedExt === 'pdf' ? mod.openPdfReader : mod.openComicReader;
      return fn({ book: meta, host, onAskNijika, onPresenceChange, onClose, onOpenBook, signal });
    }
    nextVolume = reading?.next_volume || null;
    const local = localPosition();
    const newerLocal = local && (!reading?.state?.last_read_at ||
      Date.parse(local.client_updated_at) > Date.parse(reading.state.last_read_at));
    const latest = readingWrites.get(bookId)?.body || checkpointAtOpen || (newerLocal ? local : null);
    state = { ...state, ...(reading?.state || {}), ...(latest ? {
      cfi: latest.cfi, fraction: latest.fraction, chapter_title: latest.chapter_title, prefs: latest.prefs,
    } : {}) };
    highlights = Array.isArray(reading?.highlights) ? reading.highlights : [];
    bookmarks = (Array.isArray(reading?.bookmarks) ? reading.bookmarks : []).slice().sort((a, b) => a.fraction - b.fraction || a.id - b.id);
    cognitionEnabled = Boolean(reading?.cognition_enabled);
    spoilerBoundary = reading?.spoiler_boundary || null;
    titleEl.textContent = meta.title || '';
    root.dataset.theme = resolveTheme(prefs().theme);
    if (!meta.readable) throw new Error(`${(meta.extension || '').toUpperCase() || '这种'}格式先下载原文件来读`);
    const ext = String(meta.extension || 'epub').toLowerCase();
    const res = earlyFile && fileURL(knownExt) === fileURL(ext) ? earlyFile : await fetchFile(ext);
    if (!res.ok) throw new Error(res.status === 404 ? '本地文件已不在了' : `书文件取不到（${res.status}）`);
    const blob = await res.blob();
    if (closed) return null;
    const openExt = ext === 'txt' ? 'epub' : ext;
    const openName = ext === 'txt' ? `${meta.title || 'book'}.epub` : (meta.file_name || `book.${openExt}`);
    bookFile = new File([blob], openName, { type: ext === 'txt' ? 'application/epub+zip' : (blob.type || '') });
    await mountView(state.cfi);
    if (closed) return null;
    loadingEl.remove();
    setChrome(true);
  } catch (err) {
    if (closed) return null;
    close({ silent: true });
    throw err;
  }

  return {
    book: { id: bookId, title: meta.title },
    close: (opts) => { close(opts); },
    key,
    dismissLayer,
    hasLayer: anyLayer,
    talkContext: () => {
      const liveExcerpt = selection?.quote || extractBaseTextFromRange(view?.lastLocation?.range).slice(0, 480);
      return {
        area: '阅读',
        title: `《${meta.title || ''}》`,
        context: `正在读《${meta.title || ''}》${here.chapter ? `「${here.chapter}」` : ''}，进度 ${pct(here.fraction)}${liveExcerpt ? `\n眼前段落：${liveExcerpt}` : ''}`,
        scope: { area: 'books', object: String(bookId) },
        focus_context: {
          kind: 'book',
          id: String(bookId),
          title: `《${meta.title || ''}》`,
          subtitle: here.chapter,
          summary: liveExcerpt,
          chapter_title: here.chapter,
          chapter_index: here.chapterIndex,
          cfi: here.cfi,
          excerpt: liveExcerpt,
        },
      };
    },
  };
}
