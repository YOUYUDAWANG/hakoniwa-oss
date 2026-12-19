// 本地 CBZ 漫画阅读器：用 zip.js 按需解压当前与邻近页面（滑动淘汰 ObjectURL 控内存），支持触屏横滑、放大拖拽与系列下一卷。
import { el, api, toast } from '../lib.js';
import { BlobReader, ZipReader, BlobWriter, configure } from '/static/vendor/foliate-js/vendor/zip.js';
import { turnAction } from './books-core.js';

try { configure({ useWebWorkers: false }); } catch { /* ignore */ }

const IMAGE_EXT_RE = /\.(?:jpe?g|png|gif|webp|avif|bmp)$/i;
const SAVE_DEBOUNCE_MS = 900;
const MAX_CACHED_URLS = 26;
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const cbzPageOf = (cfi) => Number(/^cbz:(\d+)/.exec(String(cfi || ''))?.[1]) || 0;
const natSort = (a, b) => a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' });

export async function openComicReader({ book, host = document.body, onAskNijika = null, onPresenceChange = () => {}, onClose = () => {}, onOpenBook = null, signal = null }) {
  if (signal?.aborted) return null;
  const bookId = Number(book?.id) || 0;
  const spaceRoot = host?.classList?.contains?.('hk-space-root') ? host : null;
  const life = new AbortController();
  const onAbort = () => life.abort();
  signal?.addEventListener?.('abort', onAbort, { once: true });

  const modeKey = `hk.cbz.prefs.${bookId}`;
  const loadSavedPrefs = () => { try { return JSON.parse(localStorage.getItem(modeKey) || '{}'); } catch { return {}; } };
  let meta = { ...book };
  let state = { cfi: '', fraction: 0, prefs: {} };
  let bookmarks = [];
  let nextVolume = null;
  let closed = false;
  let zipReader = null;
  let entries = [];
  let count = 0;
  let page = 0; // 0-based index
  let zoom = 1;
  let panX = 0;
  let panY = 0;
  let suppressClickUntil = 0;
  let chrome = true;
  let drawerOpen = false;
  let panelOpen = false;
  let lastSaved = '';
  let dirty = false;
  let saveTimer = 0;
  let pendingSeconds = 0;
  let lastTick = Date.now();
  let scrollTimer = 0;
  let layoutAbort = null;
  let backState = null; // { page, turns }
  const urlCache = new Map(); // idx -> { url, ratio }
  const inflight = new Map();

  const savedLocal = loadSavedPrefs();
  let opts = {
    layout: ['rtl', 'ltr', 'double', 'scroll'].includes(savedLocal.layout) ? savedLocal.layout : 'rtl',
    coverSingle: savedLocal.coverSingle !== false,
    brightness: Number.isFinite(Number(savedLocal.brightness)) ? clamp(Number(savedLocal.brightness), 0.45, 1) : 1,
  };

  try {
    const [reading, fileRes] = await Promise.all([
      api(`/api/books/${bookId}/reading?client=web`, { signal }),
      fetch(`/api/books/${bookId}/file`, { credentials: 'same-origin', signal }),
    ]);
    if (signal?.aborted) return null;
    if (!fileRes.ok) throw new Error(`漫画文件读取失败 (${fileRes.status})`);
    meta = { ...meta, ...(reading?.book || {}) };
    state = { ...state, ...(reading?.state || {}) };
    bookmarks = Array.isArray(reading?.bookmarks) ? reading.bookmarks : [];
    nextVolume = reading?.next_volume || null;
    const remotePrefs = state?.prefs || {};
    if (!savedLocal.layout && ['rtl', 'ltr', 'double', 'scroll'].includes(remotePrefs.comicLayout)) opts.layout = remotePrefs.comicLayout;
    if (savedLocal.coverSingle === undefined && typeof remotePrefs.coverSingle === 'boolean') opts.coverSingle = remotePrefs.coverSingle;
    if (savedLocal.brightness === undefined && Number.isFinite(Number(remotePrefs.brightness))) opts.brightness = clamp(Number(remotePrefs.brightness), 0.45, 1);
    const blob = await fileRes.blob();
    if (signal?.aborted) return null;
    zipReader = new ZipReader(new BlobReader(blob));
    const all = await zipReader.getEntries();
    entries = all
      .filter((e) => !e.directory && !e.filename.startsWith('__MACOSX/') && IMAGE_EXT_RE.test(e.filename))
      .sort((a, b) => natSort(a.filename, b.filename));
    count = entries.length;
    if (!count) throw new Error('这个 CBZ 压缩包里没有图片页面');
  } catch (err) {
    void zipReader?.close?.();
    if (signal?.aborted) return null;
    throw err;
  }

  page = clamp((cbzPageOf(state.cfi) || 1) - 1, 0, count - 1);
  const root = el('div', { class: 'bk-reader bk-cbz', 'data-theme': 'night', 'data-chrome': 'on', tabindex: '-1' });
  const backBtn = el('button', { type: 'button', class: 'bk-btn', onclick: () => close() }, '‹ 书架');
  const titleEl = el('span', { class: 'bk-top-title' }, meta.title || '漫画');
  const locEl = el('span', { class: 'bk-top-chapter bk-num' }, `${page + 1} / ${count}`);
  const markBtn = el('button', { type: 'button', class: 'bk-btn is-mark', 'aria-label': '添加书签', onclick: () => void toggleMark() }, '书签');
  const tocBtn = el('button', { type: 'button', class: 'bk-btn', onclick: () => toggleDrawer() }, '书签表');
  const optBtn = el('button', { type: 'button', class: 'bk-btn', onclick: () => togglePanel() }, '版式');
  const topBar = el('header', { class: 'bk-top' },
    el('div', { class: 'bk-capsule is-title' }, backBtn, el('div', { class: 'bk-top-text' }, titleEl, locEl)),
    el('div', { class: 'bk-capsule is-tools' }, tocBtn, markBtn, optBtn));
  const stage = el('main', { class: 'bk-cbz-stage' });
  const film = el('div', { class: 'bk-cbz-film' });
  const slider = el('input', { type: 'range', class: 'bk-slider', min: 0, max: Math.max(0, count - 1), value: page, 'aria-label': '页码滑块' });
  const dockOut = el('span', { class: 'bk-num bk-bottom-loc' }, `${page + 1} / ${count}`);
  const dock = el('footer', { class: 'bk-bottom bk-cbz-dock' },
    el('div', { class: 'bk-capsule is-wide' }, dockOut, slider),
    film);
  const backPillBtn = el('button', { type: 'button', class: 'bk-backpill', hidden: true, onclick: () => {
    const dest = backState?.page;
    backState = null;
    backPillBtn.hidden = true;
    if (Number.isInteger(dest)) { zoom = 1; panX = 0; panY = 0; setPage(dest, { recordBack: false }); renderStage(); }
  } }, '回到刚才位置');
  const formatVolLabel = (v) => {
    const s = v?.series;
    if (s?.label) return /^\d+(?:\.\d+)?$/.test(String(s.label)) ? `第 ${s.label} 卷` : String(s.label);
    if (s?.volume) return `第 ${s.volume} 卷`;
    return v?.title || '下一卷';
  };
  const nextVolBtn = el('button', { type: 'button', class: 'bk-nextvol-pill', hidden: true, onclick: () => {
    if (!nextVolume?.id) return;
    const target = nextVolume;
    const saved = dirty || pendingSeconds > 0 ? flushProgress({ keepalive: true }) : null;
    if (typeof onOpenBook === 'function') { void saved; onOpenBook(target); }
    else close();
  } });
  const scrim = el('div', { class: 'bk-scrim', hidden: true, onclick: () => hideLayers() });
  const drawer = el('aside', { class: 'bk-drawer', hidden: true, role: 'dialog', 'aria-label': '漫画书签' });
  const panel = el('div', { class: 'bk-panel', hidden: true, role: 'dialog', 'aria-label': '漫画阅读选项' });
  root.append(stage, topBar, dock, backPillBtn, nextVolBtn, scrim, drawer, panel);

  if (spaceRoot) { spaceRoot.classList.add('is-book-reading'); spaceRoot.append(root); }
  else host.append(root);
  onPresenceChange({ label: meta.title || '漫画中' });

  function saveOpts() {
    try { localStorage.setItem(modeKey, JSON.stringify(opts)); } catch { /* ignore */ }
    stage.style.filter = opts.brightness < 0.999 ? `brightness(${opts.brightness})` : '';
  }

  async function ensureImageUrl(idx) {
    if (idx < 0 || idx >= count || closed) return null;
    if (urlCache.has(idx)) {
      const hit = urlCache.get(idx);
      urlCache.delete(idx); urlCache.set(idx, hit); // LRU touch
      return hit;
    }
    if (inflight.has(idx)) return inflight.get(idx);
    const task = (async () => {
      const blob = await entries[idx].getData(new BlobWriter());
      if (closed) return null;
      const url = URL.createObjectURL(blob);
      const ratio = await new Promise((resolve) => {
        const im = new Image();
        im.onload = () => resolve(im.naturalWidth && im.naturalHeight ? im.naturalWidth / im.naturalHeight : 0.72);
        im.onerror = () => resolve(0.72);
        im.src = url;
      });
      const rec = { url, ratio };
      urlCache.set(idx, rec);
      while (urlCache.size > MAX_CACHED_URLS) {
        const oldestKey = urlCache.keys().next().value;
        if (Math.abs(oldestKey - page) <= 2) break;
        const old = urlCache.get(oldestKey);
        urlCache.delete(oldestKey);
        URL.revokeObjectURL(old.url);
      }
      return rec;
    })().finally(() => inflight.delete(idx));
    inflight.set(idx, task);
    return task;
  }

  function syncChrome(on = !chrome) {
    chrome = on;
    root.dataset.chrome = on ? 'on' : 'off';
  }

  function hideLayers() {
    drawerOpen = false; panelOpen = false;
    drawer.hidden = true; panel.hidden = true; scrim.hidden = true;
  }

  function dismissLayer() {
    if (!drawerOpen && !panelOpen) return false;
    hideLayers();
    return true;
  }

  function isMarked(p = page) {
    return bookmarks.some((b) => cbzPageOf(b.cfi) === p + 1);
  }

  function updateHud() {
    const p1 = page + 1;
    locEl.textContent = `${p1} / ${count}`;
    dockOut.textContent = `${p1} / ${count}`;
    slider.value = String(page);
    slider.dir = opts.layout === 'rtl' ? 'rtl' : 'ltr';
    const m = isMarked(page);
    markBtn.textContent = m ? '移除书签' : '书签';
    markBtn.setAttribute('aria-label', m ? '移除书签' : '添加书签');
    markBtn.setAttribute('aria-pressed', String(m));
    for (const thumb of film.querySelectorAll('.bk-cbz-thumb')) {
      thumb.setAttribute('aria-current', String(Number(thumb.dataset.page) === page));
    }
    const maxShown = Math.max(...doubleIndicesAt(page));
    if (nextVolume && count > 0 && maxShown >= count - 1) {
      nextVolBtn.textContent = `下一卷 · ${formatVolLabel(nextVolume)} ›`;
      nextVolBtn.hidden = false;
    } else {
      nextVolBtn.hidden = true;
    }
  }

  function flushProgress({ keepalive = false } = {}) {
    if (!count) return Promise.resolve();
    clearTimeout(saveTimer);
    dirty = false;
    const now = Date.now();
    pendingSeconds += Math.min(60, Math.max(0, Math.round((now - lastTick) / 1000)));
    lastTick = now;
    const p1 = page + 1;
    const body = {
      cfi: `cbz:${p1}`, fraction: clamp(p1 / count, 0, 1),
      chapter_title: `第 ${p1} 页`, chapter_index: page,
      session_seconds: pendingSeconds, client: 'web',
      prefs: { ...(state.prefs || {}), comicLayout: opts.layout, coverSingle: opts.coverSingle, brightness: opts.brightness },
      client_updated_at: new Date(now).toISOString(),
    };
    pendingSeconds = 0;
    lastSaved = body.cfi;
    return api(`/api/books/${bookId}/reading`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), keepalive,
    }).catch(() => {});
  }

  function scheduleSave() {
    if (`cbz:${page + 1}` === lastSaved) return;
    dirty = true;
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => { if (!closed) void flushProgress(); }, SAVE_DEBOUNCE_MS);
  }

  function doubleIndicesAt(p) {
    if (opts.layout !== 'double') return [p];
    if (opts.coverSingle && p === 0) return [0];
    const start = opts.coverSingle ? (p % 2 === 1 ? p : p - 1) : (p % 2 === 0 ? p : p - 1);
    const a = clamp(start, 0, count - 1);
    const cachedA = urlCache.get(a);
    if (cachedA && cachedA.ratio > 1.15) return [a];
    const b = a + 1;
    if (b >= count) return [a];
    const cachedB = urlCache.get(b);
    if (cachedB && cachedB.ratio > 1.15) return [a];
    return [a, b];
  }

  function setPage(p, { recordBack = true } = {}) {
    const prev = page;
    const target = clamp(p, 0, count - 1);
    if (recordBack && Math.abs(target - prev) >= 2) {
      backState = { page: prev, turns: 0 };
      backPillBtn.textContent = `回到第 ${prev + 1} 页`;
      backPillBtn.hidden = false;
    } else if (backState) {
      backState.turns += 1;
      if (backState.turns >= 4) { backState = null; backPillBtn.hidden = true; }
    }
    page = target;
    updateHud();
    scheduleSave();
  }

  function renderFilmstrip() {
    const start = clamp(page - 4, 0, Math.max(0, count - 9));
    const end = Math.min(count - 1, start + 8);
    const nodes = [];
    for (let i = start; i <= end; i += 1) {
      const btn = el('button', {
        type: 'button', class: 'bk-cbz-thumb', 'data-page': i,
        'aria-label': `跳到第 ${i + 1} 页`, 'aria-current': String(i === page),
        onclick: () => { zoom = 1; panX = 0; panY = 0; setPage(i); renderStage(); },
      }, el('span', { class: 'bk-num' }, String(i + 1)));
      void ensureImageUrl(i).then((rec) => {
        if (closed || !rec || !btn.isConnected) return;
        btn.replaceChildren(el('img', { src: rec.url, alt: '', draggable: 'false' }));
      });
      nodes.push(btn);
    }
    film.replaceChildren(...nodes);
  }

  async function renderPagedStage() {
    const myAbort = layoutAbort;
    const isRtl = opts.layout === 'rtl' || opts.layout === 'double';
    const indices = doubleIndicesAt(page);
    const recs = await Promise.all(indices.map((i) => ensureImageUrl(i)));
    if (closed || myAbort?.signal.aborted) return;
    // Preload next & prev pages
    const minI = Math.min(...indices), maxI = Math.max(...indices);
    void ensureImageUrl(maxI + 1);
    void ensureImageUrl(maxI + 2);
    void ensureImageUrl(minI - 1);
    const order = (opts.layout === 'double' && isRtl && recs.length === 2) ? [recs[1], recs[0]] : recs;
    const spread = el('div', {
      class: `bk-cbz-spread${order.length === 2 ? ' is-paired' : ''}`,
      style: `transform:translate3d(${panX}px,${panY}px,0) scale(${zoom});transition:transform .16s ease-out`,
    }, ...order.filter(Boolean).map((rec) => el('img', { src: rec.url, alt: `第 ${page + 1} 页`, draggable: 'false' })));
    stage.replaceChildren(spread);
    renderFilmstrip();
  }

  function renderScrollStage() {
    const myAbort = layoutAbort;
    const scroller = el('div', { class: 'bk-cbz-scroll', style: `transform-origin:top center;transform:scale(${zoom})` });
    const col = el('div', { class: 'bk-cbz-col' });
    scroller.append(col);
    stage.replaceChildren(scroller);
    let head = page, tail = page;
    const appendSlice = (idx, above = false) => {
      const box = el('div', { class: 'bk-cbz-slice', 'data-idx': idx });
      const prevH = box.offsetHeight;
      if (above) col.prepend(box);
      else col.append(box);
      void ensureImageUrl(idx).then((rec) => {
        if (closed || myAbort?.signal.aborted || !rec || !box.isConnected) return;
        box.style.aspectRatio = String(rec.ratio || 0.72);
        box.replaceChildren(el('img', { src: rec.url, alt: `第 ${idx + 1} 页`, draggable: 'false' }));
        if (above) scroller.scrollTop += box.offsetHeight - prevH;
      });
    };
    appendSlice(page, false);
    if (page > 0) appendSlice(--head, true);
    for (let k = 0; k < 2 && tail < count - 1; k += 1) appendSlice(++tail, false);
    const measure = () => {
      if (myAbort?.signal.aborted) return;
      const top = scroller.scrollTop, h = scroller.clientHeight || 600;
      const hit = Array.from(col.children).find((c) => c.offsetTop + c.offsetHeight > top + h * 0.35);
      if (hit && Number(hit.dataset.idx) !== page) { setPage(Number(hit.dataset.idx)); renderFilmstrip(); }
      if (head > 0 && top < h) appendSlice(--head, true);
      if (tail < count - 1 && scroller.scrollHeight - top < 2.2 * h) appendSlice(++tail, false);
    };
    scroller.addEventListener('scroll', () => {
      clearTimeout(scrollTimer);
      scrollTimer = setTimeout(measure, 60);
    }, { signal: myAbort.signal, passive: true });
    renderFilmstrip();
  }

  function renderStage() {
    clearTimeout(scrollTimer);
    layoutAbort?.abort();
    layoutAbort = new AbortController();
    saveOpts();
    updateHud();
    if (opts.layout === 'scroll') renderScrollStage();
    else void renderPagedStage();
  }

  function step(delta) {
    if (opts.layout === 'scroll') {
      const sc = stage.querySelector('.bk-cbz-scroll');
      sc?.scrollBy?.({ top: delta * Math.round((sc.clientHeight || 600) * 0.85), behavior: 'smooth' });
      return;
    }
    const cur = doubleIndicesAt(page);
    const target = delta > 0 ? Math.max(...cur) + 1 : Math.min(...cur) - 1;
    if (target < 0 || target >= count) { toast(target < 0 ? '已到第一页' : (nextVolume ? `已到末页，可点下方「下一卷」` : '已到最后一页')); return; }
    zoom = 1;
    panX = 0;
    panY = 0;
    setPage(target, { recordBack: false });
    void renderPagedStage();
  }

  async function toggleMark() {
    if (!count) return;
    const p1 = page + 1;
    const old = bookmarks.find((b) => cbzPageOf(b.cfi) === p1);
    markBtn.disabled = true;
    try {
      if (old) {
        await api(`/api/books/${bookId}/bookmarks/${old.id}`, { method: 'DELETE' });
        bookmarks = bookmarks.filter((x) => x.id !== old.id);
      } else {
        const out = await api(`/api/books/${bookId}/bookmarks`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ cfi: `cbz:${p1}`, fraction: p1 / count, chapter_title: `第 ${p1} 页`, excerpt: entries[page]?.filename || '' }),
        });
        if (out?.bookmark) bookmarks = [...bookmarks, out.bookmark].sort((a, b) => cbzPageOf(a.cfi) - cbzPageOf(b.cfi));
      }
      updateHud();
      if (drawerOpen) renderDrawer();
    } catch (err) { toast(err?.message || '书签操作没成', 'error'); }
    finally { markBtn.disabled = false; }
  }

  function renderDrawer() {
    drawer.replaceChildren(
      el('div', { class: 'bk-drawer-head' }, el('div', { class: 'bk-drawer-tabs' }, el('span', { class: 'bk-drawer-tab', 'aria-selected': 'true' }, `书签 ${bookmarks.length || ''}`))),
      el('div', { class: 'bk-drawer-body' }, bookmarks.length
        ? el('ul', { class: 'bk-notes' }, ...bookmarks.map((b) => el('li', { class: 'bk-mark-row' },
          el('button', { type: 'button', class: 'bk-note-item is-mark', onclick: () => { hideLayers(); zoom = 1; setPage((cbzPageOf(b.cfi) || 1) - 1); renderStage(); } },
            el('span', { class: 'bk-note-quote' }, b.chapter_title || `第 ${cbzPageOf(b.cfi)} 页`),
            el('span', { class: 'bk-note-meta' }, `${Math.round((Number(b.fraction) || 0) * 100)}%`)))))
        : el('p', { class: 'bk-drawer-empty' }, '点顶部「书签」记下这一页。')));
  }

  function toggleDrawer() {
    const next = !drawerOpen;
    hideLayers(); drawerOpen = next;
    if (!next) return;
    renderDrawer(); drawer.hidden = false; scrim.hidden = false;
  }

  function renderPanel() {
    const layouts = [['rtl', '日漫右开'], ['ltr', '左开单页'], ['double', '双页对开'], ['scroll', '条漫滚动']];
    panel.replaceChildren(
      el('div', { class: 'bk-panel-row' }, el('span', { class: 'bk-panel-label' }, '版式'),
        ...layouts.map(([id, label]) => el('button', {
          type: 'button', class: 'bk-chip', 'aria-pressed': String(opts.layout === id),
          onclick: () => { opts.layout = id; zoom = 1; renderPanel(); renderStage(); },
        }, label))),
      opts.layout === 'double' ? el('div', { class: 'bk-panel-row' }, el('span', { class: 'bk-panel-label' }, '跨页'),
        el('button', {
          type: 'button', class: 'bk-chip', 'aria-pressed': String(opts.coverSingle),
          onclick: () => { opts.coverSingle = !opts.coverSingle; renderPanel(); renderStage(); },
        }, '首页单页')) : null,
      el('div', { class: 'bk-panel-row' }, el('span', { class: 'bk-panel-label' }, '护眼'),
        el('input', {
          type: 'range', class: 'bk-slider', min: 0.45, max: 1, step: 0.05, value: opts.brightness, 'aria-label': '护眼亮度',
          oninput: (e) => { opts.brightness = Number(e.target.value) || 1; saveOpts(); },
        })));
  }

  function togglePanel() {
    const next = !panelOpen;
    hideLayers(); panelOpen = next;
    if (!next) return;
    renderPanel(); panel.hidden = false;
  }

  stage.addEventListener('dblclick', (e) => {
    if (e.target.closest('button,input')) return;
    zoom = zoom > 1.05 ? 1 : 2;
    if (zoom <= 1.05) { panX = 0; panY = 0; }
    renderStage();
  }, { signal: life.signal });
  let touchStart = null;
  stage.addEventListener('touchstart', (e) => {
    if (e.touches.length !== 1 || zoom > 1.05 || opts.layout === 'scroll') { touchStart = null; return; }
    touchStart = { x: e.touches[0].clientX, y: e.touches[0].clientY, t: Date.now() };
  }, { passive: true, signal: life.signal });
  stage.addEventListener('touchend', (e) => {
    if (!touchStart || e.changedTouches.length !== 1) return;
    const t = touchStart; touchStart = null;
    if (Date.now() - t.t > 700 || zoom > 1.05 || opts.layout === 'scroll') return;
    const dx = e.changedTouches[0].clientX - t.x;
    const dy = e.changedTouches[0].clientY - t.y;
    if (Math.abs(dx) < 36 || Math.abs(dx) < Math.abs(dy) * 1.3) return;
    suppressClickUntil = Date.now() + 300;
    const dir = (opts.layout === 'rtl' || opts.layout === 'double') ? 'rtl' : 'ltr';
    const act = turnAction(dx < 0 ? 'swipe-left' : 'swipe-right', dir, 'book');
    step(act === 'next' ? 1 : -1);
  }, { passive: true, signal: life.signal });
  let dragStart = null;
  stage.addEventListener('pointerdown', (e) => {
    if (zoom <= 1.05 || opts.layout === 'scroll' || e.target.closest('button,input')) return;
    dragStart = { x: e.clientX, y: e.clientY, px: panX, py: panY, moved: false };
    stage.setPointerCapture?.(e.pointerId);
  }, { signal: life.signal });
  stage.addEventListener('pointermove', (e) => {
    if (!dragStart) return;
    const dx = e.clientX - dragStart.x;
    const dy = e.clientY - dragStart.y;
    if (Math.abs(dx) > 4 || Math.abs(dy) > 4) dragStart.moved = true;
    const limX = Math.round(window.innerWidth * 0.65);
    const limY = Math.round(window.innerHeight * 0.65);
    panX = clamp(dragStart.px + dx, -limX, limX);
    panY = clamp(dragStart.py + dy, -limY, limY);
    const sp = stage.querySelector('.bk-cbz-spread');
    if (sp) sp.style.transform = `translate3d(${panX}px,${panY}px,0) scale(${zoom})`;
  }, { signal: life.signal });
  stage.addEventListener('pointerup', () => {
    if (dragStart?.moved) suppressClickUntil = Date.now() + 260;
    dragStart = null;
  }, { signal: life.signal });
  stage.addEventListener('click', (e) => {
    if (e.target.closest('button,input') || Date.now() < suppressClickUntil) return;
    if (drawerOpen || panelOpen) { hideLayers(); return; }
    if (opts.layout === 'scroll' || zoom > 1.05) { syncChrome(!chrome); return; }
    const x = e.clientX / Math.max(1, window.innerWidth);
    const rtl = opts.layout === 'rtl' || opts.layout === 'double';
    if (x < 0.28) step(rtl ? 1 : -1);
    else if (x > 0.72) step(rtl ? -1 : 1);
    else syncChrome(!chrome);
  }, { signal: life.signal });
  slider.addEventListener('input', () => { dockOut.textContent = `${Number(slider.value) + 1} / ${count}`; }, { signal: life.signal });
  slider.addEventListener('change', () => { zoom = 1; panX = 0; panY = 0; setPage(Number(slider.value)); renderStage(); }, { signal: life.signal });
  window.addEventListener('visibilitychange', () => { if (document.hidden && !closed) void flushProgress({ keepalive: true }); }, { signal: life.signal });
  window.addEventListener('pagehide', () => { if (!closed) void flushProgress({ keepalive: true }); }, { signal: life.signal });

  renderStage();

  function handleKey(e) {
    if (closed || e.metaKey || e.ctrlKey || e.altKey || !count) return false;
    const rtl = opts.layout === 'rtl' || opts.layout === 'double';
    if (e.key === 'ArrowLeft') { step(rtl ? 1 : -1); return true; }
    if (e.key === 'ArrowRight') { step(rtl ? -1 : 1); return true; }
    if (e.key === ' ' || e.key === 'PageDown' || e.key === 'ArrowDown') { step(e.shiftKey ? -1 : 1); return true; }
    if (e.key === 'PageUp' || e.key === 'ArrowUp') { step(-1); return true; }
    if (e.key === 'Home') { zoom = 1; setPage(0); renderStage(); return true; }
    if (e.key === 'End') { zoom = 1; setPage(count - 1); renderStage(); return true; }
    return false;
  }

  function close(optsClose = {}) {
    if (closed) return;
    closed = true;
    clearTimeout(scrollTimer);
    signal?.removeEventListener?.('abort', onAbort);
    layoutAbort?.abort();
    life.abort();
    const saved = dirty || pendingSeconds > 0 ? flushProgress({ keepalive: true }) : null;
    for (const rec of urlCache.values()) URL.revokeObjectURL(rec.url);
    urlCache.clear();
    void zipReader?.close?.().catch(() => {});
    root.remove();
    spaceRoot?.classList?.remove('is-book-reading');
    if (!optsClose?.silent) {
      onPresenceChange({ label: '阅读' });
      onClose(saved);
    }
  }
  return {
    book: { id: bookId, title: meta.title },
    close: (o) => close(o),
    key: handleKey,
    dismissLayer,
    hasLayer: () => drawerOpen || panelOpen,
    talkContext: () => ({
      area: '阅读', title: `《${meta.title || ''}》`,
      context: `正在看漫画《${meta.title || ''}》第 ${page + 1} / ${count} 页`,
      scope: { area: 'books', object: String(bookId) },
      focus_context: { kind: 'book', id: String(bookId), title: `《${meta.title || ''}》`, subtitle: `第 ${page + 1} 页`, summary: '', chapter_title: `第 ${page + 1} 页`, chapter_index: page, cfi: `cbz:${page + 1}`, excerpt: '' },
    }),
  };
}
