// PDF 沉浸阅读器：底层使用 Apache-2.0 Mozilla PDF.js，外壳复用箱庭纸感胶囊、跨端划线同步、515k 查词/渐进精解与页内跟读朗读。
import { el, api, toast } from '../lib.js';
import { HL_COLORS } from './books-core.js';
import { createCognitionController } from './books-cognition.js';

const SAVE_DEBOUNCE_MS = 1200;
const PDF_THEMES = {
  paper: { label: '原稿', viewerBg: '#ece8df', filter: 'none', pageBg: '#ffffff', barBg: 'rgba(247,244,238,0.88)', barInk: '#23201c' },
  sepia: { label: '暖纸', viewerBg: '#ede4cf', filter: 'sepia(0.24) brightness(0.96) contrast(0.98)', pageBg: '#f6eedb', barBg: 'rgba(242,234,214,0.9)', barInk: '#3b3124' },
  night: { label: '护眼夜读', viewerBg: '#151413', filter: 'invert(0.89) hue-rotate(180deg) brightness(0.94) contrast(0.94)', pageBg: '#1d1c1a', barBg: 'rgba(28,27,25,0.88)', barInk: '#d8d3c8' },
};

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const pct = (f) => `${Math.round(clamp(Number(f) || 0, 0, 1) * 100)}%`;
const pageOfCfi = (cfi) => Number(/^pdf:(\d+)/.exec(String(cfi || ''))?.[1]) || 0;
const normText = (s) => String(s || '').replace(/\s+/g, ' ').trim();

function splitPdfSentences(raw) {
  const parts = String(raw || '').split(/(?<=[。！？!?\.])\s+|\n+/);
  const out = [];
  for (const seg of parts) {
    const t = normText(seg);
    if (!t) continue;
    if (out.length && out[out.length - 1].length < 18 && t.length < 28) out[out.length - 1] += ' ' + t;
    else out.push(t);
  }
  return out;
}

function guessPdfLang(text, fallback = 'zh') {
  const s = String(text || '');
  if (/[\u3040-\u30ff]/.test(s)) return 'ja';
  if (/[\u4e00-\u9fff]/.test(s)) return 'zh';
  return fallback === 'ja' || fallback === 'zh' ? fallback : 'en';
}

export async function openPdfReader({ book, host = document.body, onAskNijika = null, onPresenceChange = () => {}, onClose = () => {}, onOpenBook = null, signal = null }) {
  if (signal?.aborted) return null;
  const bookId = Number(book?.id) || 0;
  const spaceRoot = host?.classList?.contains?.('hk-space-root') ? host : null;
  const life = new AbortController();
  const abortCtrl = () => life.abort();
  signal?.addEventListener?.('abort', abortCtrl, { once: true });

  let meta = { ...book };
  let state = { cfi: '', fraction: 0, chapter_title: '', prefs: {} };
  let highlights = [];
  let bookmarks = [];
  let outline = [];
  let nextVolume = null;
  let closed = false;
  let app = null;
  let iframeDoc = null;
  let page = 0;
  let count = 0;
  let pdfTheme = 'paper';
  let selection = null;
  let selTimer = 0;
  let saveTimer = 0;
  let dirtySave = false;
  let lastSavedCfi = '';
  let lastTick = Date.now();
  let pendingSeconds = 0;
  let drawerOpen = false;
  let drawerTab = 'marks';
  let panelOpen = false;
  let ttsActive = false;
  let ttsPaused = false;
  let ttsAudio = null;
  let ttsObjUrl = '';
  let ttsSeq = 0;
  let ttsHighlightText = '';
  let backState = null; // { page, turns }
  const pageTextCache = new Map();
  const pageScanCache = new Map();
  const hlBySpan = new WeakMap();

  const localPosKey = `hk.books.read.${bookId}`;
  const loadLocalPos = () => {
    try {
      const p = JSON.parse(localStorage.getItem(localPosKey) || 'null');
      return p?.client_updated_at && pageOfCfi(p.cfi) ? p : null;
    } catch { return null; }
  };

  try {
    const reading = await api(`/api/books/${bookId}/reading?client=web`, { signal });
    if (signal?.aborted) return null;
    meta = { ...meta, ...(reading?.book || {}) };
    const local = loadLocalPos();
    const newerLocal = local && (!reading?.state?.last_read_at || Date.parse(local.client_updated_at) > Date.parse(reading.state.last_read_at));
    state = { ...state, ...(reading?.state || {}), ...(newerLocal ? { cfi: local.cfi, fraction: local.fraction, chapter_title: local.chapter_title, prefs: local.prefs || {} } : {}) };
    highlights = Array.isArray(reading?.highlights) ? reading.highlights : [];
    bookmarks = (Array.isArray(reading?.bookmarks) ? reading.bookmarks : []).slice().sort((a, b) => pageOfCfi(a.cfi) - pageOfCfi(b.cfi));
    nextVolume = reading?.next_volume || null;
    if (PDF_THEMES[state?.prefs?.pdfTheme]) pdfTheme = state.prefs.pdfTheme;
  } catch (err) {
    if (signal?.aborted) return null;
    throw err;
  }

  const initial = pageOfCfi(state.cfi) || 1;
  const root = el('div', { class: 'bk-reader bk-pdf', 'data-theme': pdfTheme, tabindex: '-1' });
  const backBtn = el('button', { type: 'button', class: 'bk-btn', onclick: () => close() }, '‹ 书架');
  const titleEl = el('span', { class: 'bk-top-title' }, meta.title || 'PDF 文档');
  const statusEl = el('span', { class: 'bk-pdf-status bk-num', role: 'status' }, '正在打开…');
  const themeBtn = el('button', { type: 'button', class: 'bk-btn', onclick: () => togglePanel() }, '纸色');
  const tocBtn = el('button', { type: 'button', class: 'bk-btn', onclick: () => toggleDrawer('toc') }, '目录');
  const markBtn = el('button', { type: 'button', class: 'bk-btn is-mark', disabled: true, 'aria-label': '添加书签', onclick: () => void toggleBookmark() }, '添加书签');
  const ttsBtn = el('button', { type: 'button', class: 'bk-btn is-tts', 'aria-pressed': 'false', onclick: () => toggleTtsBar() }, '朗读');
  const header = el('header', { class: 'bk-pdf-head' },
    el('div', { class: 'bk-pdf-head-l' }, backBtn, titleEl, statusEl),
    el('div', { class: 'bk-pdf-head-r' }, tocBtn, themeBtn, ttsBtn, markBtn));
  const frame = el('iframe', { class: 'bk-pdf-frame', title: meta.title || 'PDF 阅读器' });
  const scanPill = el('div', { class: 'bk-pdf-scan-pill', hidden: true, role: 'note' }, '扫描页 · 暂不支持选词与朗读');
  const backPillBtn = el('button', { type: 'button', class: 'bk-backpill', hidden: true, onclick: () => {
    const dest = backState?.page;
    backState = null;
    backPillBtn.hidden = true;
    if (dest) goToPage(dest, { recordBack: false });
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
    const saved = dirtySave || pendingSeconds > 0 ? flushProgress({ keepalive: true }) : null;
    if (typeof onOpenBook === 'function') { void saved; onOpenBook(target); }
    else close();
  } });
  const scrim = el('div', { class: 'bk-scrim', hidden: true, onclick: () => hideLayers() });
  const drawerHead = el('div', { class: 'bk-drawer-head' });
  const drawerBody = el('div', { class: 'bk-drawer-body' });
  const drawer = el('aside', { class: 'bk-drawer', hidden: true, role: 'dialog', 'aria-label': '目录与笔记' }, drawerHead, drawerBody);
  const panel = el('div', { class: 'bk-panel', hidden: true, role: 'dialog', 'aria-label': '纸色设置' });
  const selBar = el('div', { class: 'bk-sel', hidden: true });
  const noteBox = el('div', { class: 'bk-note', hidden: true, role: 'dialog', 'aria-label': '划线想法' });
  const ttsBar = el('div', { class: 'bk-tts-bar', hidden: true, role: 'region', 'aria-label': '页内朗读' });
  root.append(header, frame, scanPill, backPillBtn, nextVolBtn, scrim, drawer, panel, selBar, noteBox, ttsBar);

  if (spaceRoot) {
    spaceRoot.classList.add('is-book-reading');
    spaceRoot.append(root);
  } else {
    host.append(root);
  }
  onPresenceChange({ label: meta.title || '阅读中' });

  function poke() { lastTick = Date.now(); }

  function buildPayload(keepSeconds = true) {
    const now = Date.now();
    if (keepSeconds) {
      pendingSeconds += Math.min(60, Math.max(0, Math.round((now - lastTick) / 1000)));
      lastTick = now;
    }
    const p = Math.max(1, page || initial);
    const total = Math.max(1, count || p);
    return {
      cfi: `pdf:${p}`,
      fraction: clamp(p / total, 0, 1),
      chapter_title: `第 ${p} 页`,
      chapter_index: p - 1,
      session_seconds: pendingSeconds,
      client: 'web',
      prefs: { ...(state.prefs || {}), pdfTheme },
      client_updated_at: new Date(now).toISOString(),
    };
  }

  function flushProgress({ keepalive = false } = {}) {
    if (!page || !count) return Promise.resolve();
    clearTimeout(saveTimer);
    dirtySave = false;
    const body = buildPayload(true);
    pendingSeconds = 0;
    lastSavedCfi = body.cfi;
    try { localStorage.setItem(localPosKey, JSON.stringify(body)); } catch { /* ignore */ }
    return api(`/api/books/${bookId}/reading`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      keepalive,
    }).catch(() => {});
  }

  function scheduleSave() {
    dirtySave = true;
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => { if (!closed) void flushProgress(); }, SAVE_DEBOUNCE_MS);
  }

  function applyTheme(next = pdfTheme) {
    pdfTheme = PDF_THEMES[next] ? next : 'paper';
    root.dataset.theme = pdfTheme;
    if (!iframeDoc?.head) return;
    let st = iframeDoc.getElementById('hk-pdf-theme');
    if (!st) {
      st = iframeDoc.createElement('style');
      st.id = 'hk-pdf-theme';
      iframeDoc.head.append(st);
    }
    const t = PDF_THEMES[pdfTheme];
    st.textContent = `
      #editorModeButtons,#editorModeSeparator,#secondaryToolbarToggle,#sidebarToggleButton,#viewAttachments,#viewLayers,#openFile,#secondaryOpenFile,#viewBookmark,#printButton,#secondaryPrint,#downloadButton,#secondaryDownload,.splitToolbarButtonSeparator{display:none!important}
      #toolbarContainer,#toolbarSidebar{background:${t.barBg}!important;color:${t.barInk}!important;box-shadow:none!important;border-bottom:1px solid rgba(128,128,128,.14)!important}
      #viewerContainer{background:${t.viewerBg}!important;inset:32px 0 0!important}
      .canvasWrapper canvas{filter:${t.filter};transition:filter .18s ease}
      .page{background-color:${t.pageBg}!important}
      .textLayer .hk-pdf-hl{background:rgba(232,170,60,.36)!important;border-radius:2px;cursor:pointer;pointer-events:auto!important}
      .textLayer .hk-pdf-hl.is-blue{background:rgba(95,165,240,.34)!important}
      .textLayer .hk-pdf-hl.is-green{background:rgba(105,185,130,.34)!important}
      .textLayer .hk-pdf-hl.is-pink{background:rgba(226,128,150,.34)!important}
      .textLayer .hk-pdf-tts-cur{background:rgba(232,170,60,.45)!important;outline:1px solid rgba(195,122,30,.6);border-radius:2px}
    `;
  }

  const cognition = createCognitionController({
    bookId,
    sha256: meta.sha256 || '',
    bookLanguage: meta.language || 'ja',
    getPrefs: () => ({ furiganaMode: 'off', aidMode: 'adaptive' }),
    placeFloating: (node, rect) => placeFloating(node, rect),
    onAskNijika,
    getChapterTitle: () => `第 ${Math.max(1, page || initial)} 页`,
    getFraction: () => clamp((page || initial) / Math.max(1, count || 1), 0, 1),
  });

  function hasLayer() { return drawerOpen || panelOpen || !noteBox.hidden || !selBar.hidden || Boolean(root.querySelector('.bk-cog-card:not([hidden])')); }

  function hideLayers() {
    drawerOpen = false; panelOpen = false;
    drawer.hidden = true; panel.hidden = true; scrim.hidden = true;
    selBar.hidden = true; noteBox.hidden = true;
    cognition.hidePopups();
  }

  function dismissLayer() {
    if (!hasLayer()) return false;
    hideLayers();
    try { iframeDoc?.getSelection?.()?.removeAllRanges?.(); } catch { /* ignore */ }
    return true;
  }

  function refreshMarkState() {
    const marked = bookmarks.some((b) => pageOfCfi(b.cfi) === page);
    markBtn.textContent = marked ? '移除书签' : '添加书签';
    markBtn.setAttribute('aria-label', marked ? '移除书签' : '添加书签');
    markBtn.setAttribute('aria-pressed', String(marked));
  }

  function armBackPill(fromPage) {
    if (!fromPage || fromPage < 1) return;
    backState = { page: fromPage, turns: 0 };
    backPillBtn.textContent = `回到第 ${fromPage} 页`;
    backPillBtn.hidden = false;
  }

  function goToPage(p, { recordBack = true } = {}) {
    const prev = page;
    const target = clamp(Number(p) || 1, 1, Math.max(1, count || 1));
    if (recordBack && prev && Math.abs(target - prev) >= 2) armBackPill(prev);
    if (app) app.page = target;
  }

  async function toggleBookmark() {
    if (!page || !count) return;
    const n = page;
    const old = bookmarks.find((b) => pageOfCfi(b.cfi) === n);
    markBtn.disabled = true;
    try {
      if (old) {
        await api(`/api/books/${bookId}/bookmarks/${old.id}`, { method: 'DELETE' });
        bookmarks = bookmarks.filter((b) => b.id !== old.id);
      } else {
        const excerpt = String(pageTextCache.get(n) || '').slice(0, 90);
        const out = await api(`/api/books/${bookId}/bookmarks`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ cfi: `pdf:${n}`, fraction: clamp(n / count, 0, 1), chapter_title: `第 ${n} 页`, excerpt }),
        });
        if (out?.bookmark) bookmarks = [...bookmarks, out.bookmark].sort((a, b) => pageOfCfi(a.cfi) - pageOfCfi(b.cfi));
      }
      refreshMarkState();
      if (drawerOpen && drawerTab === 'marks') renderDrawer();
    } catch (err) {
      toast(err?.message || '书签操作没成', 'error');
    } finally {
      markBtn.disabled = false;
    }
  }

  function renderPanel() {
    panel.replaceChildren(el('div', { class: 'bk-panel-row' },
      el('span', { class: 'bk-panel-label' }, '纸色'),
      ...Object.entries(PDF_THEMES).map(([id, t]) => el('button', {
        type: 'button',
        class: 'bk-swatch',
        style: `--sw-bg:${t.pageBg};--sw-ink:${id === 'night' ? '#d8d3c8' : '#23201c'}`,
        'aria-pressed': String(pdfTheme === id),
        onclick: () => { applyTheme(id); renderPanel(); scheduleSave(); },
      }, t.label))));
  }

  function togglePanel() {
    const next = !panelOpen;
    hideLayers();
    panelOpen = next;
    if (!next) return;
    renderPanel();
    panel.hidden = false;
  }

  function toggleDrawer(tab = drawerTab) {
    const same = drawerOpen && drawerTab === tab;
    hideLayers();
    if (same) return;
    drawerTab = tab;
    drawerOpen = true;
    renderDrawer();
    drawer.hidden = false;
    scrim.hidden = false;
  }

  function renderDrawer() {
    const tabs = [['toc', '目录'], ['marks', `书签${bookmarks.length ? ` ${bookmarks.length}` : ''}`], ['notes', `划线${highlights.length ? ` ${highlights.length}` : ''}`]];
    drawerHead.replaceChildren(el('div', { class: 'bk-drawer-tabs', role: 'tablist' },
      ...tabs.map(([id, label]) => el('button', {
        type: 'button', role: 'tab', class: 'bk-drawer-tab', 'aria-selected': String(drawerTab === id),
        onclick: () => { drawerTab = id; renderDrawer(); },
      }, label))));
    if (drawerTab === 'toc') {
      if (!outline.length) {
        drawerBody.replaceChildren(el('p', { class: 'bk-drawer-empty' }, '这本 PDF 暂无内嵌目录。'));
        return;
      }
      drawerBody.replaceChildren(el('ol', { class: 'bk-toc' }, ...outline.map((it) => el('li', {},
        el('button', {
          type: 'button', class: 'bk-toc-item', style: `--d:${it.depth}`,
          onclick: async () => {
            const origin = page;
            hideLayers();
            if (it.dest && app?.pdfLinkService?.goToDestination) await app.pdfLinkService.goToDestination(it.dest);
            if (origin && page && Math.abs(page - origin) >= 2) armBackPill(origin);
          },
        }, it.title || '（无题）')))));
      return;
    }
    if (drawerTab === 'marks') {
      drawerBody.replaceChildren(bookmarks.length
        ? el('ul', { class: 'bk-notes' }, ...bookmarks.map((b) => el('li', { class: 'bk-mark-row' },
          el('button', { type: 'button', class: 'bk-note-item is-mark', onclick: () => { hideLayers(); goToPage(pageOfCfi(b.cfi) || 1); } },
            el('span', { class: 'bk-note-quote' }, b.excerpt || b.chapter_title || `第 ${pageOfCfi(b.cfi) || 1} 页`),
            el('span', { class: 'bk-note-meta' }, [b.chapter_title, pct(b.fraction)].filter(Boolean).join(' · '))),
          el('button', {
            type: 'button', class: 'bk-btn is-quiet bk-mark-del', 'aria-label': '删除书签',
            onclick: async () => {
              try {
                await api(`/api/books/${bookId}/bookmarks/${b.id}`, { method: 'DELETE' });
                bookmarks = bookmarks.filter((x) => x.id !== b.id);
                refreshMarkState();
                renderDrawer();
              } catch (err) { toast(err?.message || '没删掉', 'error'); }
            },
          }, '删除'))))
        : el('p', { class: 'bk-drawer-empty' }, '点顶上的「添加书签」记下这一页。'));
      return;
    }
    drawerBody.replaceChildren(highlights.length
      ? el('ul', { class: 'bk-notes' }, ...highlights.map((h) => el('li', {},
        el('button', {
          type: 'button', class: 'bk-note-item', style: `--hl:${HL_COLORS[h.color] || HL_COLORS.amber}`,
          onclick: () => { hideLayers(); goToPage(pageOfCfi(h.cfi) || 1); },
        },
        el('span', { class: 'bk-note-quote' }, h.quote),
        h.note ? el('span', { class: 'bk-note-text' }, h.note) : null,
        el('span', { class: 'bk-note-meta' }, [h.chapter_title || `第 ${pageOfCfi(h.cfi) || 1} 页`, (h.created_at || '').slice(0, 10)].filter(Boolean).join(' · '))))))
      : el('p', { class: 'bk-drawer-empty' }, '选中页面文字就能划线或写想法。'));
  }

  function decoratePageText(pageNum) {
    if (!iframeDoc) return;
    const layer = iframeDoc.querySelector(`.page[data-page-number="${pageNum}"] .textLayer`);
    if (!layer) return;
    const spans = Array.from(layer.querySelectorAll('span'));
    const pageHls = highlights.filter((h) => pageOfCfi(h.cfi) === pageNum && normText(h.quote));
    const normTts = normText(ttsHighlightText);
    for (const sp of spans) {
      sp.classList.remove('hk-pdf-hl', 'is-blue', 'is-green', 'is-pink', 'hk-pdf-tts-cur');
      const txt = normText(sp.textContent);
      if (!txt || txt.length < 2) continue;
      if (normTts && (normTts.includes(txt) || txt.includes(normTts.slice(0, 18)))) sp.classList.add('hk-pdf-tts-cur');
      const hit = pageHls.find((h) => {
        const q = normText(h.quote);
        return q.includes(txt) || (q.length >= 4 && txt.includes(q.slice(0, 16)));
      });
      if (hit) {
        sp.classList.add('hk-pdf-hl');
        if (hit.color && hit.color !== 'amber') sp.classList.add(`is-${hit.color}`);
        hlBySpan.set(sp, hit);
      }
    }
  }

  function refreshVisibleDecorations() {
    if (!iframeDoc) return;
    for (const pg of iframeDoc.querySelectorAll('.page[data-page-number]')) {
      const n = Number(pg.getAttribute('data-page-number')) || 0;
      if (n) decoratePageText(n);
    }
  }

  function placeFloating(node, rect) {
    if (!rect) return;
    node.style.visibility = 'hidden';
    node.hidden = false;
    const w = node.offsetWidth || 220;
    const h = node.offsetHeight || 44;
    const x = clamp(rect.left + rect.width / 2 - w / 2, 12, window.innerWidth - w - 12);
    let y = rect.top - h - 10;
    if (y < 12) y = clamp(rect.bottom + 10, 12, window.innerHeight - h - 12);
    node.style.left = `${Math.round(x)}px`;
    node.style.top = `${Math.round(y)}px`;
    node.style.visibility = '';
  }

  function screenRectForRange(range) {
    const r = range.getBoundingClientRect();
    const fr = frame.getBoundingClientRect();
    if (!r || (!r.width && !r.height)) return null;
    return { left: fr.left + r.left, top: fr.top + r.top, right: fr.left + r.right, bottom: fr.top + r.bottom, width: r.width, height: r.height };
  }

  function openNote(h, rect) {
    hideLayers();
    const area = el('textarea', { class: 'bk-note-input', rows: '4', placeholder: '写下这一刻的想法…', 'aria-label': '想法' });
    area.value = h.note || '';
    const saveBtn = el('button', { type: 'button', class: 'bk-btn is-solid', onclick: async () => {
      try {
        const out = await api(`/api/books/${bookId}/highlights/${h.id}`, {
          method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ note: area.value }),
        });
        if (out?.highlight) Object.assign(h, out.highlight);
        noteBox.hidden = true;
        refreshVisibleDecorations();
        if (drawerOpen && drawerTab === 'notes') renderDrawer();
        toast(h.note ? '想法记下了' : '已清空想法');
      } catch (err) { toast(err?.message || '没存上', 'error'); }
    } }, '保存');
    const delBtn = el('button', { type: 'button', class: 'bk-btn is-quiet', onclick: async () => {
      try {
        await api(`/api/books/${bookId}/highlights/${h.id}`, { method: 'DELETE' });
        highlights = highlights.filter((x) => x.id !== h.id);
        noteBox.hidden = true;
        refreshVisibleDecorations();
        if (drawerOpen && drawerTab === 'notes') renderDrawer();
        toast('已删掉这条划线');
      } catch (err) { toast(err?.message || '没删掉', 'error'); }
    } }, '删除');
    const dots = Object.entries(HL_COLORS).map(([key, color]) => el('button', {
      type: 'button', class: 'bk-dot', style: `--c:${color}`, 'aria-label': `换成${key}`, 'aria-pressed': String((h.color || 'amber') === key),
      onclick: async () => {
        try {
          const out = await api(`/api/books/${bookId}/highlights/${h.id}`, {
            method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ color: key }),
          });
          if (out?.highlight) Object.assign(h, out.highlight);
          refreshVisibleDecorations();
          openNote(h, rect);
        } catch (err) { toast(err?.message || '没改成', 'error'); }
      },
    }));
    noteBox.replaceChildren(
      el('blockquote', { class: 'bk-note-quote', style: `--hl:${HL_COLORS[h.color] || HL_COLORS.amber}` }, h.quote),
      area,
      el('div', { class: 'bk-note-row' }, el('div', { class: 'bk-note-colors' }, ...dots), delBtn, saveBtn));
    placeFloating(noteBox, rect || { left: window.innerWidth / 2, top: window.innerHeight / 3, bottom: window.innerHeight / 3, width: 0, height: 0 });
    setTimeout(() => area.focus(), 30);
  }

  async function saveSelection({ edit }) {
    if (!selection) return;
    const sel = selection;
    selBar.hidden = true;
    try {
      const cfi = `pdf:${sel.page}:${sel.quote.slice(0, 40)}`;
      const out = await api(`/api/books/${bookId}/highlights`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ cfi, quote: sel.quote, chapter_title: `第 ${sel.page} 页`, color: 'amber' }),
      });
      const h = out?.highlight;
      if (h) { highlights = [h, ...highlights]; refreshVisibleDecorations(); }
      iframeDoc?.getSelection?.()?.removeAllRanges?.();
      selection = null;
      if (edit && h) openNote(h, sel.rect);
      else toast('已划线');
    } catch (err) { toast(err?.message || '划线没存上', 'error'); }
  }

  async function explainPdfSelection() {
    const sel = selection;
    if (!sel) return;
    selBar.hidden = true;
    const chIdx = Math.max(0, (sel.page || 1) - 1);
    const pageTxt = await inspectPageText(sel.page || 1);
    if (closed) return;
    const isShort = sel.quote.length <= 24 && !/[。！？!?\n]/.test(sel.quote);
    try {
      let res = null;
      let startDepth = 1;
      if (isShort) {
        res = await api(`/api/books/${bookId}/lookup`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ chapter_index: chIdx, quote: sel.quote, sentence: sel.quote }),
        });
      }
      if (!res?.entry || (!isShort && !res?.entry?.l2)) {
        startDepth = 2;
        res = await api(`/api/books/${bookId}/explain`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ chapter_index: chIdx, quote: sel.quote, depth: 2, paragraph: pageTxt.slice(0, 1400) }),
        });
      }
      if (closed || !res?.entry) return;
      cognition.showDirectEntry(root, {
        entry: res.entry,
        quote: sel.quote,
        chapterIndex: chIdx,
        rect: sel.rect,
        startDepth,
        paragraph: pageTxt.slice(0, 1400),
      });
    } catch (err) {
      if (!closed) toast(err?.message || '查词没连上', 'error');
    }
  }

  function updateSelection() {
    if (closed || !iframeDoc) return;
    const s = iframeDoc.getSelection?.();
    const quote = normText(s?.toString());
    if (!s || s.isCollapsed || !quote) { selection = null; selBar.hidden = true; return; }
    const range = s.getRangeAt(0);
    const rect = screenRectForRange(range);
    if (!rect) { selection = null; selBar.hidden = true; return; }
    const anchor = range.startContainer?.nodeType === 1 ? range.startContainer : range.startContainer?.parentElement;
    const pg = Number(anchor?.closest?.('.page[data-page-number]')?.getAttribute('data-page-number')) || page || 1;
    selection = { quote, page: pg, rect };
    selBar.replaceChildren(
      el('button', { type: 'button', class: 'bk-btn', onclick: () => void explainPdfSelection() }, '精解'),
      el('button', { type: 'button', class: 'bk-btn', onclick: () => { selBar.hidden = true; void startPageTts(quote); } }, '从这读'),
      el('button', { type: 'button', class: 'bk-btn', onclick: () => void saveSelection({ edit: false }) }, '划线'),
      el('button', { type: 'button', class: 'bk-btn', onclick: () => void saveSelection({ edit: true }) }, '写想法'),
      el('button', { type: 'button', class: 'bk-btn', onclick: () => {
        hideLayers();
        if (typeof onAskNijika !== 'function') { toast('打开对话就能问她'); return; }
        onAskNijika({
          area: '阅读', title: `《${meta.title || ''}》`,
          prompt: `我在读《${meta.title || ''}》第 ${pg} 页，想聊聊这段：\n「${quote}」`,
          context: `来自阅读《${meta.title || ''}》第 ${pg} 页\n原文：${quote}`,
          scope: { area: 'books', object: String(bookId) },
        });
      } }, '问小夏'),
      el('button', { type: 'button', class: 'bk-btn', onclick: async () => {
        try { await navigator.clipboard.writeText(quote); toast('已复制'); } catch { toast('没复制上', 'error'); }
        hideLayers();
      } }, '复制'));
    placeFloating(selBar, rect);
  }

  async function inspectPageText(p) {
    if (!app?.pdfDocument || !p) return '';
    if (!pageTextCache.has(p)) {
      try {
        const pg = await app.pdfDocument.getPage(p);
        const tc = await pg.getTextContent();
        const txt = normText((tc?.items || []).map((i) => i.str || '').join(' '));
        pageTextCache.set(p, txt);
        if (!txt) {
          let scanned = false;
          try {
            const ops = await pg.getOperatorList();
            const fnArr = ops?.fnArray || [];
            const OPS = frame.contentWindow?.pdfjsLib?.OPS;
            if (OPS) {
              const imgOps = new Set([OPS.paintImageXObject, OPS.paintInlineImageXObject, OPS.paintImageMaskXObject, OPS.paintJpegXObject].filter((x) => x != null));
              scanned = fnArr.some((fn) => imgOps.has(fn));
            } else {
              scanned = fnArr.length > 25;
            }
          } catch { scanned = false; }
          pageScanCache.set(p, scanned);
        } else {
          pageScanCache.set(p, false);
        }
      } catch {
        pageTextCache.set(p, '');
        pageScanCache.set(p, false);
      }
    }
    const text = pageTextCache.get(p) || '';
    if (p === page) scanPill.hidden = !(!text && pageScanCache.get(p)) || !count;
    return text;
  }

  function stopTts() {
    ttsSeq += 1;
    ttsActive = false; ttsPaused = false; ttsHighlightText = '';
    if (ttsAudio) { try { ttsAudio.pause(); ttsAudio.removeAttribute('src'); } catch { /* ignore */ } }
    if (ttsObjUrl) { URL.revokeObjectURL(ttsObjUrl); ttsObjUrl = ''; }
    ttsBar.hidden = true;
    ttsBtn.setAttribute('aria-pressed', 'false');
    refreshVisibleDecorations();
  }

  function renderTtsBar(statusText = '朗读中') {
    ttsBar.hidden = !ttsActive;
    ttsBtn.setAttribute('aria-pressed', String(ttsActive));
    if (!ttsActive) return;
    ttsBar.replaceChildren(
      el('span', { class: 'bk-tts-line-txt', style: 'flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12.5px;' }, statusText),
      el('button', { type: 'button', class: 'bk-tts-ico bk-tts-play', 'aria-label': ttsPaused ? '继续' : '暂停', onclick: () => {
        if (!ttsAudio) return;
        if (ttsPaused) { ttsPaused = false; void ttsAudio.play().catch(() => {}); }
        else { ttsPaused = true; ttsAudio.pause(); }
        renderTtsBar(ttsHighlightText || statusText);
      } }, ttsPaused ? '▶' : 'Ⅱ'),
      el('button', { type: 'button', class: 'bk-tts-ico', 'aria-label': '停止朗读', onclick: () => stopTts() }, '×'));
  }

  async function startPageTts(startQuote = '') {
    const seq = ++ttsSeq;
    ttsActive = true; ttsPaused = false;
    renderTtsBar('正在准备本页朗读…');
    const text = await inspectPageText(page || 1);
    if (closed || seq !== ttsSeq) return;
    const sents = splitPdfSentences(text);
    if (!sents.length) {
      stopTts();
      toast('这一页没有可提取的文字（可能是扫描页）');
      return;
    }
    let idx = 0;
    if (startQuote) {
      const needle = normText(startQuote).slice(0, 16);
      const found = sents.findIndex((s) => s.includes(needle) || needle.includes(s.slice(0, 12)));
      if (found >= 0) idx = found;
    }
    const fetchOne = async (s) => {
      const res = await fetch(`/api/books/${bookId}/tts/synthesize`, {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', Accept: 'audio/mpeg' },
        body: JSON.stringify({ text: s, sentences: [s], lang: guessPdfLang(s, meta.language), model: state.prefs?.ttsModel || 's3-pro-free' }),
      });
      if (!res.ok) throw new Error(`合成失败 (${res.status})`);
      return res.blob();
    };
    let nextPromise = null;
    while (idx < sents.length && ttsActive && seq === ttsSeq && !closed) {
      const sent = sents[idx];
      ttsHighlightText = sent;
      decoratePageText(page);
      renderTtsBar(sent);
      const curPromise = nextPromise || fetchOne(sent);
      nextPromise = idx + 1 < sents.length ? fetchOne(sents[idx + 1]).catch(() => null) : null;
      let blob;
      try { blob = await curPromise; } catch (err) { toast(err?.message || '朗读没接上', 'error'); stopTts(); return; }
      if (!blob || !ttsActive || seq !== ttsSeq || closed) return;
      if (ttsObjUrl) URL.revokeObjectURL(ttsObjUrl);
      ttsObjUrl = URL.createObjectURL(blob);
      await new Promise((resolve) => {
        ttsAudio = new Audio(ttsObjUrl);
        ttsAudio.onended = () => resolve();
        ttsAudio.onerror = () => resolve();
        if (!ttsPaused) void ttsAudio.play().catch(() => resolve());
      });
      idx += 1;
    }
    if (!ttsActive || seq !== ttsSeq || closed) return;
    if (page < count) { goToPage(page + 1); setTimeout(() => { if (ttsActive && seq === ttsSeq) void startPageTts(); }, 350); }
    else stopTts();
  }

  function toggleTtsBar() {
    if (ttsActive) stopTts();
    else void startPageTts();
  }

  function updatePage() {
    if (life.signal.aborted || !count || page === app.page) return;
    const prev = page;
    page = app.page;
    if (prev && Math.abs(page - prev) >= 2 && backState?.page !== prev) {
      armBackPill(prev);
    } else if (backState) {
      backState.turns += 1;
      if (backState.turns >= 4) { backState = null; backPillBtn.hidden = true; }
    }
    statusEl.textContent = `${page} / ${count} 页`;
    if (nextVolume && page >= count && count >= 1) {
      nextVolBtn.textContent = `下一卷 · ${formatVolLabel(nextVolume)} ›`;
      nextVolBtn.hidden = false;
    } else {
      nextVolBtn.hidden = true;
    }
    refreshMarkState();
    void inspectPageText(page);
    if (drawerOpen && drawerTab === 'marks') renderDrawer();
    if (`pdf:${page}` !== lastSavedCfi) scheduleSave();
  }

  document.addEventListener('webviewerloaded', async (e) => {
    const win = frame.contentWindow;
    if (!win || e.detail?.source !== win) return;
    win.PDFViewerApplicationOptions.setAll({
      disablePreferences: true, enableScripting: false, disableHistory: true,
      enablePermissions: true, viewOnLoad: 1, defaultUrl: '', localeProperties: { lang: 'zh-CN' },
    });
    app = win.PDFViewerApplication;
    iframeDoc = win.document;
    applyTheme(pdfTheme);
    for (const type of ['dragover', 'drop']) win.addEventListener(type, (ev) => { ev.stopImmediatePropagation(); ev.preventDefault(); }, true);
    for (const type of ['pointerdown', 'wheel', 'keydown']) iframeDoc.addEventListener(type, poke, { passive: true, signal: life.signal });
    iframeDoc.addEventListener('selectionchange', () => { clearTimeout(selTimer); selTimer = setTimeout(updateSelection, 140); }, { signal: life.signal });
    iframeDoc.addEventListener('click', (ev) => {
      const sp = ev.target?.closest?.('.hk-pdf-hl');
      const hl = sp ? hlBySpan.get(sp) : null;
      if (hl) openNote(hl, screenRectForRange({ getBoundingClientRect: () => sp.getBoundingClientRect() }));
    }, { signal: life.signal });
    await app.initializedPromise;
    if (life.signal.aborted) return;
    app.eventBus.on('documenterror', () => { statusEl.textContent = '打开失败，请返回重试'; });
    app.eventBus.on('documentinit', async () => {
      if (life.signal.aborted) return;
      count = app.pagesCount || 1;
      app.page = clamp(initial, 1, count);
      markBtn.disabled = false;
      updatePage();
      app.eventBus.on('pagechanging', updatePage);
      app.eventBus.on('textlayerrendered', (ev) => {
        const n = Number(ev?.pageNumber) || 0;
        if (n) { void inspectPageText(n); decoratePageText(n); }
      });
      try {
        const rawOut = await app.pdfDocument?.getOutline?.();
        const flat = (arr, d = 0) => (arr || []).flatMap((x) => [{ title: x.title, dest: x.dest, depth: d }, ...flat(x.items, d + 1)]);
        outline = flat(rawOut);
      } catch { outline = []; }
      app.pdfViewer?.focus?.();
    });
  }, { signal: life.signal });

  window.addEventListener('visibilitychange', () => { if (document.hidden && !closed) void flushProgress({ keepalive: true }); }, { signal: life.signal });
  window.addEventListener('pagehide', () => { if (!closed) void flushProgress({ keepalive: true }); }, { signal: life.signal });

  frame.src = `/static/vendor/pdfjs/web/viewer.html?file=${encodeURIComponent(`/api/books/${bookId}/file`)}#page=${initial}`;

  function handleKey(e) {
    if (closed || e.metaKey || e.ctrlKey || e.altKey || !count) return false;
    poke();
    if (e.key === 'ArrowLeft' || e.key === 'PageUp') { app?.pdfViewer?.previousPage?.(); return true; }
    if (e.key === 'ArrowRight' || e.key === 'PageDown') { app?.pdfViewer?.nextPage?.(); return true; }
    return false;
  }

  function close(opts = {}) {
    if (closed) return;
    closed = true;
    clearTimeout(selTimer);
    stopTts();
    cognition.dispose();
    signal?.removeEventListener?.('abort', abortCtrl);
    life.abort();
    const saved = dirtySave || pendingSeconds > 0 ? flushProgress({ keepalive: true }) : null;
    void app?.close?.().catch(() => {});
    root.remove();
    spaceRoot?.classList?.remove('is-book-reading');
    if (!opts?.silent) {
      onPresenceChange({ label: '阅读' });
      onClose(saved);
    }
  }

  function talkContext() {
    const p = Math.max(1, page || initial);
    const live = selection?.quote || String(pageTextCache.get(p) || '').slice(0, 480);
    return {
      area: '阅读',
      title: `《${meta.title || ''}》`,
      context: `正在读 PDF《${meta.title || ''}》第 ${p} / ${Math.max(1, count || p)} 页${live ? `\n本页摘录：${live}` : ''}`,
      scope: { area: 'books', object: String(bookId) },
      focus_context: { kind: 'book', id: String(bookId), title: `《${meta.title || ''}》`, subtitle: `第 ${p} 页`, summary: live, chapter_title: `第 ${p} 页`, chapter_index: p - 1, cfi: `pdf:${p}`, excerpt: live },
    };
  }
  return {
    book: { id: bookId, title: meta.title },
    close: (opts) => close(opts),
    key: handleKey,
    dismissLayer,
    hasLayer,
    talkContext,
  };
}
