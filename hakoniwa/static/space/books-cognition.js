// 箱庭阅读器非破坏性认知增强层 v2（2026-12-08 重构）。
// 核心几何、段落锚点索引、非交互假名层与点词解析全部复用 `./books-core.js`（Web 与 iOS 单一真相源）：
// - 零 DOM 改写，EPUB CFI 100% 字节级零漂移；
// - 按需假名挂在 Overlayer <svg> 内独立的非交互 <g class="hk-furi-layer">，永不劫持划线与翻页；
// - 竖排误读细点线严格画在字符左侧，彻底避开右侧原书 <ruby> 与按需假名；
// - <10ms 本地预编译表 + 离线三语词典 /lookup，展开 L3/L4 时携带真实所在段落上下文；
// - 双通道诚实反馈（读音我会 / 词义懂了 / 纠正 AI 区分「其实我懂」与「解释讲错了」）+ 抽屉内「认知」透明画像。

import { el, api, toast } from '../lib.js';
import {
  buildParagraphIndex,
  locateRange,
  findBaseRange,
  baseTextRects,
  extractBaseTextFromRange,
  drawCueDotted,
  mountFuriganaLayer,
  clearFuriganaLayer,
  resolveWordAtPoint,
  syncMatchLookup,
} from './books-core.js';

export { findBaseRange, baseTextRects, extractBaseTextFromRange };

const DB_NAME = 'hk-reading-enh-v2';
const STORE_NAME = 'chapters';

export function openEnhancementDB() {
  return new Promise((resolve) => {
    try {
      const req = indexedDB.open(DB_NAME, 1);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(STORE_NAME)) db.createObjectStore(STORE_NAME);
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => resolve(null);
    } catch { resolve(null); }
  });
}

async function idbGet(key) {
  const db = await openEnhancementDB();
  if (!db) return null;
  return new Promise((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, 'readonly');
      const rq = tx.objectStore(STORE_NAME).get(key);
      rq.onsuccess = () => resolve(rq.result || null);
      rq.onerror = () => resolve(null);
    } catch { resolve(null); }
  });
}

async function idbSet(key, val) {
  const db = await openEnhancementDB();
  if (!db) return;
  try {
    const tx = db.transaction(STORE_NAME, 'readwrite');
    tx.objectStore(STORE_NAME).put(val, key);
  } catch { /* ignore quota / private mode */ }
}

export function createCognitionController({
  bookId,
  sha256 = '',
  bookLanguage = 'ja',
  getPrefs,
  getSpoilerMode = () => 'protect',
  placeFloating,
  onAskNijika,
  getChapterTitle,
  getFraction,
  onSpoilerUpdated,
  onProfileMutated = null,
}) {
  const cache = new Map();
  const overlayKeys = new Map(); // chapter_index -> Set(key)
  const pIndexByDoc = new WeakMap();
  let currentChapter = 0;
  let disposed = false;
  let cardEl = null;
  let footnoteEl = null;
  let cardState = {
    entry: null,
    depth: 1,
    quote: '',
    sentence: '',
    paragraph: '',
    pIdx: null,
    chapterIndex: 0,
    anchorRect: null,
    openThought: false,
    openCorrect: false,
    correctionKind: 'already_known',
    loadingDeep: false,
  };

  const getPIndex = (doc, forceRebuild = false) => {
    if (!doc) return null;
    if (!forceRebuild && pIndexByDoc.has(doc)) return pIndexByDoc.get(doc);
    const idx = buildParagraphIndex(doc);
    pIndexByDoc.set(doc, idx);
    return idx;
  };

  const cfgKey = (ch) => {
    const p = getPrefs();
    return `${bookId}:${sha256}:${ch}:${p.aidMode || 'adaptive'}:${p.furiganaMode || 'smart'}:${getSpoilerMode() || 'protect'}`;
  };

  async function fetchChapter(ch, { prefetch = false } = {}) {
    if (disposed) return null;
    const key = cfgKey(ch);
    if (cache.has(key)) return cache.get(key);
    const offlineHit = await idbGet(key);
    if (disposed) return null;
    if (offlineHit && (!offlineHit.book_id || Number(offlineHit.book_id) === Number(bookId)) && !prefetch) {
      cache.set(key, offlineHit);
    }
    const p = getPrefs();
    try {
      const url = `/api/books/${bookId}/enhancement?chapter=${ch}&furigana=${encodeURIComponent(p.furiganaMode || 'smart')}&aid=${encodeURIComponent(p.aidMode || 'adaptive')}`;
      const data = await api(url);
      if (disposed || (data?.book_id && Number(data.book_id) !== Number(bookId))) return null;
      if (data?.ok) {
        cache.set(key, data);
        void idbSet(key, data);
        return data;
      }
    } catch {
      if (disposed) return null;
      if (offlineHit && (!offlineHit.book_id || Number(offlineHit.book_id) === Number(bookId))) return offlineHit;
    }
    return offlineHit && (!offlineHit.book_id || Number(offlineHit.book_id) === Number(bookId)) ? offlineHit : null;
  }

  function warmAdjacent(ch, total) {
    for (const next of [ch + 1, ch + 2]) {
      if (!total || next < total) void fetchChapter(next, { prefetch: true });
    }
  }

  function clearSectionOverlays(view, index) {
    const contents = view?.renderer?.getContents?.()?.find((x) => x.index === index);
    const ov = contents?.overlayer;
    const keys = overlayKeys.get(index);
    if (ov && keys) for (const k of keys) ov.remove(k);
    if (contents) {
      clearFuriganaLayer(contents);
      if (contents.doc) pIndexByDoc.delete(contents.doc);
    }
    overlayKeys.delete(index);
  }

  function clearAllOverlays(view) {
    for (const { index } of view?.renderer?.getContents?.() || []) clearSectionOverlays(view, index);
  }

  function paintSection(view, index, enh) {
    const contents = view?.renderer?.getContents?.()?.find((x) => x.index === index);
    if (!contents?.doc || !contents?.overlayer) return;
    clearSectionOverlays(view, index);
    if (!enh || getPrefs().aidMode === 'off') return;
    const { doc, overlayer } = contents;
    let wm = 'horizontal-tb';
    try { wm = getComputedStyle(doc.body).writingMode || 'horizontal-tb'; } catch { wm = 'horizontal-tb'; }
    const keys = new Set();
    const dark = getPrefs().theme === 'night' || (getPrefs().theme === 'auto' && matchMedia('(prefers-color-scheme: dark)').matches);

    // 1. 先注入真原生 <ruby data-hk-furi>（送り仮名拆分 + OpenType ruby 字形 + CFI 零漂移）
    if (getPrefs().furiganaMode !== 'off' && (enh.furigana_cues || []).length) {
      mountFuriganaLayer(contents, enh.furigana_cues);
    }

    // 2. 在最新真 <ruby> DOM 上重建段落索引并绘制极细左侧误读微点线
    const pIndex = getPIndex(doc, true);
    for (const cue of enh.inline_cues || []) {
      const range = locateRange(pIndex, {
        surface: cue.surface,
        pIdx: Number.isInteger(cue.p_idx) ? cue.p_idx : null,
        offset: Number(cue.offset || 0),
        sentence: cue.sentence || '',
      }) || (cue.sentence ? locateRange(pIndex, { surface: cue.sentence, pIdx: Number.isInteger(cue.p_idx) ? cue.p_idx : null }) : null);
      if (!range) continue;
      const k = `hk-cue:${index}:${cue.id}`;
      overlayer.add(k, range, () => drawCueDotted(range, {
        writingMode: wm,
        color: dark ? 'rgb(232 178 88 / 0.48)' : 'rgb(186 124 38 / 0.50)',
      }), {});
      keys.add(k);
    }
    overlayKeys.set(index, keys);
  }

  async function onSectionReady(view, index) {
    currentChapter = index;
    const enh = await fetchChapter(index);
    if (disposed || !enh || (enh.book_id && Number(enh.book_id) !== Number(bookId))) return null;
    paintSection(view, index, enh);
    warmAdjacent(index, enh.compile?.chapter_count || 0);
    return enh;
  }

  function syncLookupFast(quote, chapterIndex) {
    const ch = Number.isFinite(chapterIndex) ? chapterIndex : currentChapter;
    const enh = cache.get(cfgKey(ch));
    return syncMatchLookup(quote, enh);
  }

  function ensureCard(root) {
    if (!cardEl) {
      cardEl = el('div', { class: 'bk-cog-card', hidden: true, role: 'dialog', 'aria-label': '渐进理解卡片' });
      root.append(cardEl);
    }
    if (!footnoteEl) {
      footnoteEl = el('div', { class: 'bk-footnote-pop', hidden: true, role: 'dialog', 'aria-label': '原文注释' });
      root.append(footnoteEl);
    }
  }

  function hidePopups() {
    if (cardEl) cardEl.hidden = true;
    if (footnoteEl) footnoteEl.hidden = true;
  }

  async function submitFeedback(kind, detail = '', role = 'user_view', extra = {}) {
    const ent = cardState.entry || {};
    try {
      if (kind === 'save_thought') {
        await api('/api/books/cognition/feedback', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            kind: 'save_thought',
            book_id: bookId,
            chapter_title: getChapterTitle(),
            quote: cardState.quote || ent.surface || '',
            comment: detail,
            epistemic_role: role,
          }),
        });
        toast('已按来源标记存入灵感琥珀');
      } else {
        const body = {
          kind,
          lang: ent.lang || bookLanguage || 'ja',
          target_kind: ent.target_kind || 'lexicon',
          target_key: ent.target_key || ent.lemma || ent.surface || cardState.quote,
          reading: ent.reading || '',
          book_id: bookId,
          chapter_index: cardState.chapterIndex,
          quote: cardState.quote,
          detail,
          ...extra,
        };
        await api('/api/books/cognition/feedback', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        cache.clear();
        if (typeof onProfileMutated === 'function') onProfileMutated();
        if (kind === 'correct_ai') {
          toast(extra.correction_kind === 'wrong_explanation' ? '已记下释义纠错，未改你的掌握状态' : '已锁定纠偏，不会再记为缺陷');
        } else if (kind === 'known_reading') {
          toast('已记住读音，后续不再给它注音');
        } else if (kind === 'known_meaning' || kind === 'mastered_less') {
          toast('记下了，后续少打扰');
        } else {
          toast('已记录误读提醒反馈');
        }
      }
      cardState.openCorrect = false;
      cardState.openThought = false;
      renderCard();
    } catch (err) {
      toast(err?.message || '没保存成功', 'error');
    }
  }

  async function upgradeDepth(depth) {
    cardState.depth = depth;
    const ent = cardState.entry;
    const needFetch = (depth >= 2 && !ent?.l2) || (depth >= 3 && !ent?.l3) || (depth === 4 && !ent?.l4);
    if (!needFetch) {
      renderCard();
      return;
    }
    cardState.loadingDeep = true;
    renderCard();
    try {
      const res = await api(`/api/books/${bookId}/explain`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          chapter_index: cardState.chapterIndex,
          quote: cardState.quote,
          depth,
          p_idx: cardState.pIdx,
          sentence: cardState.sentence,
          paragraph: cardState.paragraph,
        }),
      });
      if (!disposed && res?.ok && res.entry) {
        cardState.entry = { ...(cardState.entry || {}), ...res.entry };
      }
    } catch { /* fallback keeps deterministic layer visible */ }
    finally {
      cardState.loadingDeep = false;
      if (!disposed) renderCard();
    }
  }

  function renderCard() {
    if (!cardEl || !cardState.entry) return;
    const ent = cardState.entry;
    const d = cardState.depth;
    const tabs = [
      [1, '识义/读音'],
      [2, '句法/避坑'],
      [3, '背景/概念'],
      [4, '深思'],
    ].map(([lvl, lbl]) => el('button', {
      type: 'button', class: 'bk-cog-tab', 'aria-pressed': String(d === lvl),
      onclick: () => void upgradeDepth(lvl),
    }, lbl));

    const metaBits = [ent.reading && ent.reading !== ent.surface ? ent.reading : '', ent.pos || '', ent.jlpt || ''].filter(Boolean);
    const bodyLines = [];
    if (ent.l1) bodyLines.push(el('p', { class: 'bk-cog-l1' }, ent.l1));
    if (d === 1 && Array.isArray(ent.senses) && ent.senses.length > 1) {
      bodyLines.push(el('ul', { class: 'bk-cog-senses' }, ...ent.senses.slice(0, 4).map((s) => el('li', {}, s))));
    }
    if (d >= 2 && ent.l2) bodyLines.push(el('p', { class: 'bk-cog-body' }, ent.l2));
    if (d >= 3 && ent.l3) bodyLines.push(el('p', { class: 'bk-cog-body is-bg' }, ent.l3));
    if (d >= 4 && ent.l4) bodyLines.push(el('p', { class: 'bk-cog-body is-deep' }, ent.l4));
    if (cardState.loadingDeep) {
      bodyLines.push(el('p', { class: 'bk-cog-muted' }, '正在结合所在段落展开解析…'));
    } else if (d >= 2 && !ent.l2 && !ent.l3 && !ent.l4) {
      bodyLines.push(el('p', { class: 'bk-cog-muted' }, '可切到「背景/概念」联网精解，或点下方「问小夏」结合已读章节深聊。'));
    }

    let extraBox = null;
    if (cardState.openCorrect) {
      const ck = cardState.correctionKind || 'already_known';
      const inp = el('input', {
        type: 'text',
        class: 'bk-cog-inp',
        placeholder: ck === 'wrong_explanation' ? '哪里讲错了？（不会误标成你已掌握）' : '一句话说明（如：其实我看懂了，只是转述歧义）',
      });
      extraBox = el('div', { class: 'bk-cog-extra' },
        el('div', { class: 'bk-cog-mode-row' },
          el('button', {
            type: 'button', class: 'bk-cog-chip', 'aria-pressed': String(ck === 'already_known'),
            onclick: () => { cardState.correctionKind = 'already_known'; renderCard(); },
          }, '其实我懂（锁定）'),
          el('button', {
            type: 'button', class: 'bk-cog-chip', 'aria-pressed': String(ck === 'wrong_explanation'),
            onclick: () => { cardState.correctionKind = 'wrong_explanation'; renderCard(); },
          }, '这条解释讲错了')),
        inp,
        el('button', {
          type: 'button', class: 'bk-btn is-solid',
          onclick: () => void submitFeedback('correct_ai', inp.value, 'user_view', { correction_kind: ck }),
        }, ck === 'wrong_explanation' ? '提交释义纠错' : '锁定纠偏'));
    } else if (cardState.openThought) {
      const roleSel = el('select', { class: 'bk-cog-sel', 'aria-label': '观点归属' },
        el('option', { value: 'user_view' }, '我的想法'),
        el('option', { value: 'author_view' }, '作者命题'),
        el('option', { value: 'character_view' }, '人物视角'),
        el('option', { value: 'speculation' }, '待考证推测'));
      const ta = el('textarea', { class: 'bk-cog-inp', rows: '2', placeholder: '记一句此时此刻的判断或反问…' });
      extraBox = el('div', { class: 'bk-cog-extra' }, roleSel, ta,
        el('button', { type: 'button', class: 'bk-btn is-solid', onclick: () => void submitFeedback('save_thought', ta.value, roleSel.value) }, '存进灵感琥珀'));
    }

    const showReadingBtn = (ent.lang === 'ja' || bookLanguage === 'ja') && ent.reading && ent.target_kind === 'lexicon' && ent.reading !== ent.surface;
    const footButtons = [
      showReadingBtn ? el('button', { type: 'button', class: 'bk-cog-chip', onclick: () => void submitFeedback('known_reading') }, '读音我会') : null,
      el('button', { type: 'button', class: 'bk-cog-chip', onclick: () => void submitFeedback('mastered_less') }, '懂了（少标）'),
      el('button', { type: 'button', class: 'bk-cog-chip', onclick: () => void submitFeedback('misread_caught') }, '避开了误读'),
      el('button', { type: 'button', class: 'bk-cog-chip', onclick: () => { cardState.openCorrect = !cardState.openCorrect; cardState.openThought = false; renderCard(); } }, '纠正 AI'),
      el('button', { type: 'button', class: 'bk-cog-chip', onclick: () => { cardState.openThought = !cardState.openThought; cardState.openCorrect = false; renderCard(); } }, '记思考'),
      typeof onAskNijika === 'function' ? el('button', {
        type: 'button', class: 'bk-cog-chip is-accent',
        onclick: () => {
          hidePopups();
          onAskNijika(cardState.quote, getChapterTitle());
        },
      }, '问小夏') : null,
    ].filter(Boolean);

    cardEl.replaceChildren(...[
      el('div', { class: 'bk-cog-head' },
        el('div', { class: 'bk-cog-head-main' },
          el('span', { class: 'bk-cog-title' }, ent.surface || cardState.quote.slice(0, 22)),
          metaBits.length ? el('span', { class: 'bk-cog-meta' }, metaBits.join(' · ')) : null),
        ent.user_locked ? el('span', { class: 'bk-cog-tag' }, '已纠偏锁定') : null,
        el('button', { type: 'button', class: 'bk-btn is-quiet', 'aria-label': '关闭解析卡片', onclick: hidePopups }, '×')),
      el('div', { class: 'bk-cog-tabs' }, ...tabs),
      el('div', { class: 'bk-cog-content' }, ...bodyLines),
      extraBox,
      el('div', { class: 'bk-cog-foot' }, ...footButtons),
    ].filter(Boolean));
    if (cardState.anchorRect && !cardEl.hidden) placeFloating(cardEl, cardState.anchorRect);
  }

  function showDirectEntry(root, { entry, quote, chapterIndex, rect, startDepth = 2, pIdx = null, sentence = '', paragraph = '' }) {
    if (!entry) return false;
    ensureCard(root);
    cardState = {
      entry,
      depth: startDepth,
      quote: String(quote || entry.surface || ''),
      sentence: String(sentence || ''),
      paragraph: String(paragraph || ''),
      pIdx: Number.isInteger(pIdx) ? pIdx : null,
      chapterIndex: Number.isFinite(chapterIndex) ? chapterIndex : currentChapter,
      anchorRect: rect,
      openThought: false,
      openCorrect: false,
      correctionKind: 'already_known',
      loadingDeep: false,
    };
    renderCard();
    if (rect) placeFloating(cardEl, rect);
    else cardEl.hidden = false;
    return true;
  }

  function showForSelection(root, { quote, chapterIndex, rect, startDepth = 1, pIdx = null, sentence = '', paragraph = '' }) {
    if (getPrefs().aidMode === 'off') { hidePopups(); return false; }
    const hit = syncLookupFast(quote, chapterIndex);
    if (!hit) { hidePopups(); return false; }
    return showDirectEntry(root, { entry: hit, quote, chapterIndex, rect, startDepth, pIdx, sentence, paragraph });
  }

  async function lookupFromHit(root, hit, chapterIndex) {
    if (getPrefs().aidMode === 'off' || !hit?.surface) return false;
    const ch = Number.isFinite(chapterIndex) ? chapterIndex : currentChapter;
    const enh = cache.get(cfgKey(ch));
    const lang = enh?.language || bookLanguage || 'ja';

    const fast = syncMatchLookup(hit.surface, enh);
    if (fast) {
      return showDirectEntry(root, {
        entry: fast,
        quote: hit.surface,
        chapterIndex: ch,
        rect: hit.rect,
        startDepth: 1,
        pIdx: hit.pIdx,
        sentence: hit.sentence,
        paragraph: hit.paragraph,
      });
    }

    try {
      const res = await api(`/api/books/${bookId}/lookup`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          surface: hit.surface,
          lang,
          chapter_index: ch,
          p_idx: hit.pIdx,
          sentence: hit.sentence,
          paragraph: hit.paragraph,
        }),
      });
      if (!disposed && res?.ok && res.entry) {
        return showDirectEntry(root, {
          entry: res.entry,
          quote: hit.surface,
          chapterIndex: ch,
          rect: hit.rect,
          startDepth: 1,
          pIdx: hit.pIdx,
          sentence: hit.sentence,
          paragraph: hit.paragraph,
        });
      }
    } catch { /* ignore offline lookup miss */ }
    return false;
  }

  /**
   * 真正的 Tap-to-Lookup / 双击点词：
   * 1. 先命中本章预编译查词表（<1ms）；
   * 2. 未命中时直调服务端离线三语词典 `POST /api/books/{id}/lookup`（<10ms），绝不返回空白！
   */
  async function lookupAtPoint(root, doc, clientX, clientY, chapterIndex) {
    if (getPrefs().aidMode === 'off') return false;
    const ch = Number.isFinite(chapterIndex) ? chapterIndex : currentChapter;
    const enh = cache.get(cfgKey(ch));
    const lang = enh?.language || bookLanguage || 'ja';
    const hit = resolveWordAtPoint(doc, clientX, clientY, lang, getPIndex(doc));
    if (!hit || !hit.surface) return false;
    return lookupFromHit(root, hit, ch);
  }

  function handleShowCue(root, { value, index, range, rect }) {
    const enh = cache.get(cfgKey(index));
    if (!enh || !String(value || '').startsWith('hk-cue:')) return false;
    const cue = (enh.inline_cues || []).find((c) => `hk-cue:${index}:${c.id}` === value);
    if (!cue) return false;
    return showDirectEntry(root, {
      entry: {
        target_kind: 'grammar',
        target_key: cue.pattern_key || cue.surface,
        lang: enh.language || bookLanguage || 'ja',
        surface: cue.surface,
        l1: cue.l1,
        l2: cue.l2,
        l3: cue.l3,
        l4: cue.l4,
      },
      quote: cue.sentence || cue.surface,
      chapterIndex: index,
      rect,
      startDepth: cue.l2 ? 2 : 1,
      pIdx: Number.isInteger(cue.p_idx) ? cue.p_idx : null,
      sentence: cue.sentence || '',
    });
  }

  function handleLinkClick(root, doc, event) {
    const a = event.target?.closest?.('a[href]');
    if (!a) return false;
    const href = a.getAttribute('href') || '';
    const isNote = a.getAttribute('epub:type')?.includes('noteref') || a.getAttribute('role') === 'doc-noteref';
    if (!href.startsWith('#') || !href.slice(1)) return false;
    const target = doc.getElementById(href.slice(1));
    if (!target) return false;
    const epType = target.getAttribute('epub:type') || '';
    if (!isNote && !/note|footnote|endnote|rearnote/.test(epType)) return false;
    event.preventDefault();
    event.stopPropagation();
    ensureCard(root);
    const body = String(target.textContent || '').replace(/\s+/g, ' ').trim();
    if (!body) return false;
    const r = a.getBoundingClientRect();
    const f = doc.defaultView?.frameElement?.getBoundingClientRect() || { left: 0, top: 0 };
    footnoteEl.replaceChildren(
      el('div', { class: 'bk-cog-head' }, el('span', { class: 'bk-cog-title' }, '原书注释'), el('button', { type: 'button', class: 'bk-btn is-quiet', onclick: hidePopups }, '×')),
      el('p', { class: 'bk-cog-body' }, body),
    );
    placeFloating(footnoteEl, { left: f.left + r.left, top: f.top + r.top, width: r.width, height: r.height, bottom: f.top + r.bottom });
    return true;
  }

  async function setSpoilerMode(mode) {
    const out = await api(`/api/books/${bookId}/compile`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'set_spoiler_mode', spoiler_mode: mode }),
    });
    cache.clear();
    if (out?.spoiler_boundary && typeof onSpoilerUpdated === 'function') onSpoilerUpdated(out.spoiler_boundary);
    toast(mode === 'unlocked' ? '已允许后文剧透范围' : mode === 'reread_open' ? '已开启重读全书串联' : '已开启严格防剧透保护');
    return out;
  }

  /** 在阅读器抽屉第 4 页签渲染「我的认知画像」与可选自愿微校准（绝不强制打断阅读）。 */
  async function renderProfileDrawer(container) {
    container.replaceChildren(el('p', { class: 'bk-drawer-empty' }, '正在读取阅读认知画像…'));
    try {
      const lang = bookLanguage || 'ja';
      const data = await api(`/api/books/cognition/profile?detail=1&calibration=1&lang=${encodeURIComponent(lang)}`);
      if (disposed || !data?.ok) {
        container.replaceChildren(el('p', { class: 'bk-drawer-empty' }, '暂时读不到个人认知画像。'));
        return;
      }
      const ds = data.dict_status || {};
      const ja = data.languages?.ja || {};
      const en = data.languages?.en || {};
      const zh = data.languages?.zh || {};
      const cal = Array.isArray(data.calibration) ? data.calibration : [];
      const concepts = Array.isArray(data.concepts) ? data.concepts : [];
      const locked = Array.isArray(ja.user_locked) ? ja.user_locked : [];

      const sections = [];
      // 1) 离线词典底座状态
      sections.push(el('section', { class: 'bk-prof-card' },
        el('div', { class: 'bk-prof-title' }, '离线三语词典底座'),
        el('p', { class: 'bk-prof-desc' }, ds.ready
          ? `已就绪（${ds.size_mb || 0} MB）：日 ${Math.round((ds.ja_entries || 0) / 1000)}k · 英 ${Math.round((ds.en_entries || 0) / 1000)}k · 中 ${Math.round((ds.zh_entries || 0) / 1000)}k`
          : '离线词典库未安装，当前使用内置基础高危词表兜底。')));

      // 2) 三语画像概览（诚实呈现，不编造等级分）
      sections.push(el('section', { class: 'bk-prof-card' },
        el('div', { class: 'bk-prof-title' }, '跨语言阅读观察'),
        el('div', { class: 'bk-prof-stats' },
          el('div', { class: 'bk-prof-stat' }, el('strong', {}, String(ja.tracked_words || 0)), el('span', {}, '日语追踪词')),
          el('div', { class: 'bk-prof-stat' }, el('strong', {}, String(ja.kanji_known_reading_gap_count || 0)), el('span', {}, '懂义待补音')),
          el('div', { class: 'bk-prof-stat' }, el('strong', {}, String(locked.length)), el('span', {}, '纠偏锁定')),
          el('div', { class: 'bk-prof-stat' }, el('strong', {}, String((en.tracked_words || 0) + (zh.tracked_words || 0))), el('span', {}, '英/中追踪'))),
        en.note ? el('p', { class: 'bk-prof-desc' }, `英语画像：${en.note}`) : null));

      // 3) 自愿微校准（仅在抽屉内自愿点选，绝不弹窗打扰正文）
      if (cal.length) {
        sections.push(el('section', { class: 'bk-prof-card' },
          el('div', { class: 'bk-prof-title' }, '可选微校准（随时跳过）'),
          ...cal.map((item) => el('div', { class: 'bk-cal-item' },
            el('p', { class: 'bk-cal-q' }, item.question || `${item.lemma}（${item.reading || ''}）`),
            el('div', { class: 'bk-cal-acts' }, ...(item.choices || []).map((ch) => el('button', {
              type: 'button',
              class: 'bk-cog-chip',
              onclick: async () => {
                await api('/api/books/cognition/feedback', {
                  method: 'POST',
                  headers: { 'Content-Type': 'application/json' },
                  body: JSON.stringify({
                    kind: ch.action,
                    lang: item.lang || lang,
                    target_kind: item.target_kind || 'lexicon',
                    target_key: item.lemma,
                    reading: item.reading || '',
                    book_id: bookId,
                    chapter_index: currentChapter,
                    detail: '抽屉内自愿微校准',
                  }),
                });
                cache.clear();
                if (typeof onProfileMutated === 'function') onProfileMutated();
                toast('已更新画像');
                void renderProfileDrawer(container);
              },
            }, ch.label)))))));
      }

      // 4) 已纠偏锁定列表
      if (locked.length) {
        sections.push(el('section', { class: 'bk-prof-card' },
          el('div', { class: 'bk-prof-title' }, '已纠偏锁定（永不标为缺陷）'),
          el('ul', { class: 'bk-prof-list' }, ...locked.map((x) => el('li', {},
            el('strong', {}, x.lemma),
            x.note ? el('span', { class: 'bk-prof-muted' }, ` — ${x.note}`) : null)))));
      }

      // 5) 跨语言概念 8 阶掌握概览
      if (concepts.length) {
        const tierLabels = { deep: '已深通', core_known_nuance_needed: '通核心·重辨析', partial: '待深化', unfamiliar: '未展开', misconception: '待澄清' };
        sections.push(el('section', { class: 'bk-prof-card' },
          el('div', { class: 'bk-prof-title' }, '跨语言核心概念'),
          el('div', { class: 'bk-prof-concepts' }, ...concepts.slice(0, 12).map((c) => el('span', { class: `bk-prof-pill is-${c.tier || 'partial'}` },
            `${c.label} · ${tierLabels[c.tier] || c.tier}`)))));
      }

      container.replaceChildren(el('div', { class: 'bk-prof-wrap' }, ...sections.filter(Boolean)));
    } catch {
      container.replaceChildren(el('p', { class: 'bk-drawer-empty' }, '暂时连不上服务器，离线阅读照常进行。'));
    }
  }

  function dispose() {
    disposed = true;
    cache.clear();
    hidePopups();
  }

  return {
    onSectionReady,
    paintSection,
    clearAllOverlays,
    fetchChapter,
    syncLookupFast,
    showDirectEntry,
    showForSelection,
    lookupFromHit,
    lookupAtPoint,
    handleShowCue,
    handleLinkClick,
    hidePopups,
    setSpoilerMode,
    renderProfileDrawer,
    getPIndex,
    dispose,
    getCurrentChapter: () => currentChapter,
  };
}
