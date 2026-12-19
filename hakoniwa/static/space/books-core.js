// 箱庭双端共享阅读核心引擎（Web books-reader/books-cognition 与 iOS reader-bridge 共用同一份纯 ESM，零漂移）。
// Apple Books 级质感原则：
// 1. 真原生 <ruby data-hk-furi> + 送り仮名精确拆分（脱[ぬ]ぎ捨[す]て）：与原书 <ruby> 100% 同引擎、同明朝体、同 OpenType ruby 字形、同定位；
// 2. EPUB CFI 零漂移：通过 foliate-js epubcfi.js 原生 NodeFilter（FILTER_SKIP/FILTER_REJECT）对 <ruby data-hk-furi>/<rt data-hk-rt> 完全透明，
//    原书进度、书签、划线、全书搜索与 Web↔iOS 同步 100% 字节级一致，且不改动一字节上游 foliate-js；
// 3. 出版级日文/中文版心 CSS：两端齐行、严格禁则、标点悬挂、两位数字纵中横、低眩光暖纸墨色；
// 4. 误读风险微点线严格绘于竖排字符左侧（r.left - 2.5），极细克制不抢戏；
// 5. 精准点词解析（Tap-to-Lookup / 单击智能 <ruby> 直查）+ 220ms 轻高亮脉动反馈。

const SVG_NS = 'http://www.w3.org/2000/svg';
const BLOCK_SELECTOR = 'p, li, blockquote, dd, dt, h1, h2, h3, h4, h5, h6, pre';

export const THEMES = {
  auto: { label: '自动' },
  paper: { label: '暖纸', bg: '#F7F4EE', ink: '#23201C', scheme: 'light' },
  sepia: { label: '米黄', bg: '#F2EAD6', ink: '#3B3124', scheme: 'light' },
  night: { label: '暖黑', bg: '#171615', ink: '#D8D3C8', scheme: 'dark' },
};

export const HL_COLORS = {
  amber: 'rgb(232 170 60)',
  rose: 'rgb(232 110 130)',
  mint: 'rgb(90 196 150)',
  sky: 'rgb(96 160 230)',
  violet: 'rgb(160 130 230)',
};

export const FACES = {
  book: { label: '原书', css: '' },
  mincho: { label: '明朝', css: '"Hiragino Mincho ProN", "YuMincho", "Noto Serif CJK JP", "Songti SC", "STSong", serif' },
  gothic: { label: '黑体', css: '"Hiragino Sans", "Hiragino Kaku Gothic ProN", "PingFang SC", system-ui, sans-serif' },
};

export const LINE_HEIGHTS = [[1.5, '紧'], [1.75, '适中'], [2, '松']];

export const PAGE_TRANSITIONS = {
  slide: { label: '平推' },
  curl: { label: '卷页' },
  fade: { label: '淡入' },
};

export const FURIGANA_STYLES = {
  blend: { label: '同原书', opacity: 0.94 },
  subtle: { label: '轻淡', opacity: 0.64 },
};

/** 规范化目录/页眉章节名中商业 EPUB 常见多余全角空格（如「第　一　章」→「第一章」）。 */
export function normalizeChapterTitle(raw) {
  const s = String(raw || '').trim();
  if (!s) return '';
  return s
    .replace(/([\u3000-\u9fff\uff00-\uffef])[\u3000\s]+(?=[\u3000-\u9fff\uff00-\uffef])/g, '$1')
    .replace(/\u3000+/g, ' ')
    .replace(/\s{2,}/g, ' ')
    .trim();
}

export function preparePagination(v) {
  if (!v.isFixedLayout) {
    // ResizeObserver 可能早于章节 iframe 的 body。章节加载完会上游自行排版。
    const renderer = v.renderer;
    const render = renderer.render.bind(renderer);
    renderer.render = () => {
      if (renderer.getContents()[0]?.doc?.body) render();
    };
  }
}

/**
 * 翻页方向的唯一出处（Web 与 iOS 共用）。
 * gesture：'tap-left' | 'tap-right' | 'swipe-left'（手指向左滑 dx<0）| 'swipe-right' | 'key-left' | 'key-right'。
 */
export function turnAction(gesture, bookDir, turnMode = 'book') {
  const rtl = turnMode === 'book' && bookDir === 'rtl';
  const towardLeft = gesture === 'tap-left' || gesture === 'key-left' || gesture === 'swipe-right';
  return towardLeft === rtl ? 'next' : 'prev';
}

export const LETTER_SPACINGS = {
  tight: { label: '紧', css: '0em' },
  normal: { label: '适中', css: '0.02em' },
  wide: { label: '松', css: '0.06em' },
};

export const PARA_SPACINGS = {
  tight: { label: '紧', css: '0.45em' },
  normal: { label: '适中', css: '0.85em' },
  wide: { label: '松', css: '1.35em' },
};

export function buildBookCSS({
  themeId = 'paper',
  font = 100,
  face = 'book',
  lineHeight = 1.75,
  letterSpacing = 'normal',
  paraSpacing = 'normal',
  customFontName = '',
  customFontURL = '',
  horizontal = false,
  iosTouchCallout = false,
  furiganaStyle = 'blend',
} = {}) {
  const t = THEMES[themeId] && themeId !== 'auto' ? THEMES[themeId] : THEMES.paper;
  const night = themeId === 'night';
  const cleanCustomName = String(customFontName || '').replace(/["'\\;{}<>]/g, '').trim();
  const cleanCustomURL = String(customFontURL || '').replace(/["'\\)<>]/g, '').trim();
  const customFontRule = cleanCustomName && cleanCustomURL
    ? `@font-face { font-family: "HKCustomFont"; src: url("${cleanCustomURL}"); font-display: swap; }`
    : '';
  const family = customFontRule
    ? `"HKCustomFont", ${FACES[face]?.css || FACES.mincho.css}`
    : (FACES[face]?.css || '');
  const lsCss = (LETTER_SPACINGS[letterSpacing] || LETTER_SPACINGS.normal).css;
  const psCss = (PARA_SPACINGS[paraSpacing] || PARA_SPACINGS.normal).css;
  const furiOpacity = (FURIGANA_STYLES[furiganaStyle] || FURIGANA_STYLES.blend).opacity;
  return `
    @namespace epub "http://www.idpf.org/2007/ops";
    ${customFontRule}
    html {
      color-scheme: ${t.scheme};
      color: ${t.ink};
      background: ${t.bg} !important;
      font-size: ${font}% !important;
      -webkit-text-size-adjust: 100%;
      -webkit-font-smoothing: antialiased;
      text-rendering: optimizeLegibility;
      --hk-furi-opacity: ${furiOpacity};
      ${iosTouchCallout ? '-webkit-touch-callout: default;' : ''}
    }
    body {
      background: transparent !important;
      line-height: ${lineHeight};
      font-kerning: normal;
      ${letterSpacing !== 'normal' ? `letter-spacing: ${lsCss} !important;` : ''}
    }
    p, li, blockquote, dd {
      line-height: ${lineHeight} !important;
      text-align: justify;
      text-justify: inter-ideograph;
      line-break: strict;
      hanging-punctuation: allow-end;
      ${paraSpacing !== 'normal' ? `margin-block-end: ${psCss} !important;` : ''}
    }
    ${family ? `html, body, body * { font-family: ${family} !important; }` : ''}
    ${horizontal ? `html, body { writing-mode: horizontal-tb !important; -webkit-writing-mode: horizontal-tb !important; direction: ltr !important; }
    body * { writing-mode: inherit !important; -webkit-writing-mode: inherit !important; }
    img, svg { max-width: 100% !important; height: auto !important; }` : ''}
    ${night ? `body, body * { color: ${t.ink} !important; background-color: transparent !important; }
    a:link, a:visited { color: #d9b77e !important; }` : ''}
    ruby[data-hk-furi], ruby {
      ruby-position: over;
      -webkit-ruby-position: before;
      ruby-align: center;
      cursor: pointer;
    }
    rt[data-hk-rt] {
      font-size: 0.5em;
      line-height: 1;
      font-weight: inherit;
      font-family: inherit;
      font-variant-east-asian: ruby;
      font-feature-settings: "ruby" 1;
      opacity: var(--hk-furi-opacity, 0.94);
      user-select: none;
      -webkit-user-select: none;
      pointer-events: none;
    }
    rt[data-hk-rt-tight="1"] {
      font-size: 0.44em;
      letter-spacing: -0.06em;
    }
    .tcy, span.tcy {
      text-combine-upright: all;
      -webkit-text-combine: horizontal;
    }
    @keyframes hk-word-flash {
      0% { background: rgb(217 148 42 / 0.34); }
      100% { background: transparent; }
    }
    .hk-tap-flash {
      border-radius: 3px;
      animation: hk-word-flash 320ms cubic-bezier(0.22, 1, 0.36, 1) forwards;
    }
    ::selection { background: rgb(224 162 56 / 0.34); }
    pre { white-space: pre-wrap !important; }
    aside[epub|type~="endnote"], aside[epub|type~="footnote"], aside[epub|type~="note"], aside[epub|type~="rearnote"] { display: none; }
  `;
}

// ---------- EPUB CFI 零漂移过滤器（透明穿过真 <ruby data-hk-furi>） ----------

/**
 * 供 foliate-js epubcfi.js 使用的标准 NodeFilter：
 * - <ruby data-hk-furi>：FILTER_SKIP（直接透出内部原书文本节点，参与相邻文本块合并）；
 * - <rt data-hk-rt> / <rp data-hk-rt>：FILTER_REJECT（在 CFI 索引树中完全隐形）。
 * 由此保证注入真 <ruby> 后所有 CFI 与原书 100% 字节级一致。
 */
export function hkRubyCfiFilter(node) {
  if (node?.nodeType === 1) {
    if (node.hasAttribute?.('data-hk-furi')) return NodeFilter.FILTER_SKIP;
    if (node.hasAttribute?.('data-hk-rt')) return NodeFilter.FILTER_REJECT;
  }
  return NodeFilter.FILTER_ACCEPT;
}

/**
 * 在 <foliate-view> 实例上挂接透明 CFI 过滤器（零改动 static/vendor/foliate-js）。
 */
export function installRubySafeCFI(view, CFI) {
  if (!view || !CFI || view.__hkRubyCfiInstalled) return;
  const origResolveCFI = view.resolveCFI.bind(view);

  view.getCFI = (index, range) => {
    const baseCFI = view.book?.sections?.[index]?.cfi ?? CFI.fake.fromIndex(index);
    if (!range) return baseCFI;
    return CFI.joinIndir(baseCFI, CFI.fromRange(range, hkRubyCfiFilter));
  };

  view.resolveCFI = (cfi) => {
    const base = origResolveCFI(cfi);
    const maxLen = view.book?.sections?.length;
    if (!base || typeof base.index !== 'number' || base.index < 0 || (typeof maxLen === 'number' && base.index >= maxLen)) {
      return null;
    }
    try {
      const parts = CFI.parse(cfi);
      (parts.parent ?? parts).shift();
      let startSteps = null;
      try { startSteps = CFI.collapse(parts)?.[0]; } catch { startSteps = null; }
      if (!Array.isArray(startSteps) || startSteps.length === 0) {
        return { index: base.index, anchor: () => 0 };
      }
      return {
        index: base.index,
        anchor: (doc) => {
          try { return CFI.toRange(doc, parts, hkRubyCfiFilter); } catch { return 0; }
        },
      };
    } catch {
      return { index: base.index, anchor: () => 0 };
    }
  };

  view.__hkRubyCfiInstalled = true;
}

// ---------- 送り仮名（送假名）精准拆分：脱ぎ捨て + ぬぎすて → 脱[ぬ]ぎ捨[す]て ----------

function kataToHira(str) {
  return String(str || '').replace(/[\u30a1-\u30f6]/g, (ch) => String.fromCharCode(ch.charCodeAt(0) - 0x60));
}

const KANJI_CHAR_RE = /[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff々〆ヶヵ]/;
const KANA_CHAR_RE = /[\u3041-\u3096\u30a1-\u30f6ー]/;

/**
 * 把「含汉字表面形 + 整词平假名读音」拆分为精准的 モノルビ / グループルビ 片段：
 * 例：
 * - 脱ぎ捨て / ぬぎすて -> [{text:'脱',rt:'ぬ'}, {text:'ぎ'}, {text:'捨',rt:'す'}, {text:'て'}]
 * - 切り離さ / きりはなさ -> [{text:'切',rt:'き'}, {text:'り'}, {text:'離',rt:'はな'}, {text:'さ'}]
 * - お父さん / おとうさん -> [{text:'お'}, {text:'父',rt:'とう'}, {text:'さん'}]
 * - 荘厳 / そうごん -> [{text:'荘厳',rt:'そうごん'}]
 * 无法无歧义对齐时安全回退为仅给汉字主干注音，绝不丢失或错改任何原文字。
 */
export function splitKanjiKanaSegments(surface, reading) {
  const surf = String(surface || '');
  const rd = kataToHira(String(reading || '').trim());
  if (!surf || !rd) return [{ text: surf }];

  // 1) 把 surface 切成连续 [kanji] / [kana] / [other] 块
  const runs = [];
  for (const ch of Array.from(surf)) {
    const kind = KANJI_CHAR_RE.test(ch) ? 'kanji' : (KANA_CHAR_RE.test(ch) ? 'kana' : 'other');
    if (runs.length && runs[runs.length - 1].kind === kind) runs[runs.length - 1].text += ch;
    else runs.push({ kind, text: ch });
  }
  const hasAnyKanji = runs.some((r) => r.kind === 'kanji');
  if (!hasAnyKanji) return [{ text: surf }];
  if (runs.length === 1 && runs[0].kind === 'kanji') {
    return [{ text: surf, rt: rd }];
  }
  if (runs.some((r) => r.kind === 'other')) {
    return [{ text: surf, rt: rd }];
  }

  // 2) 用全部 kana 块作为锚点，按顺序在 rd 中做回溯匹配（保证每段汉字读音至少 1 个假名）
  const out = [];
  const solve = (runIdx, rdPos) => {
    if (runIdx === runs.length) return rdPos === rd.length;
    const cur = runs[runIdx];
    if (cur.kind === 'kana') {
      const h = kataToHira(cur.text);
      if (!rd.startsWith(h, rdPos)) return false;
      out.push({ text: cur.text });
      if (solve(runIdx + 1, rdPos + h.length)) return true;
      out.pop();
      return false;
    }
    // cur.kind === 'kanji'
    if (runIdx === runs.length - 1) {
      const tail = rd.slice(rdPos);
      if (!tail) return false;
      out.push({ text: cur.text, rt: tail });
      return true;
    }
    const nextKana = kataToHira(runs[runIdx + 1].text);
    const minKanjiLen = Math.max(1, cur.text.length);
    for (let pos = rd.indexOf(nextKana, rdPos + 1); pos >= 0; pos = rd.indexOf(nextKana, pos + 1)) {
      const segRt = rd.slice(rdPos, pos);
      if (!segRt) continue;
      // 优先允许常规 1~5 假名/汉字，跳过明显荒谬的过长吞并
      if (segRt.length > cur.text.length * 5 && pos > rdPos + minKanjiLen) continue;
      out.push({ text: cur.text, rt: segRt });
      if (solve(runIdx + 1, pos)) return true;
      out.pop();
    }
    return false;
  };

  if (solve(0, 0) && out.length) return out;
  return [{ text: surf, rt: rd }];
}

function createSvgEl(tag) {
  return document.createElementNS(SVG_NS, tag);
}

function collectBaseSegs(doc, rootEl) {
  const walker = doc.createTreeWalker(rootEl, NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      if (node.parentElement?.closest('rt, rp, script, style, aside')) return NodeFilter.FILTER_REJECT;
      return NodeFilter.FILTER_ACCEPT;
    },
  });
  let text = '';
  const segs = [];
  let node;
  while ((node = walker.nextNode())) {
    const val = node.nodeValue || '';
    if (!val) continue;
    segs.push({ node, start: text.length, end: text.length + val.length });
    text += val;
  }
  return { text, segs };
}

function rangeFromSegs(doc, segs, startIdx, endIdx) {
  if (startIdx < 0 || endIdx <= startIdx || !segs.length) return null;
  const range = doc.createRange();
  let started = false;
  for (const s of segs) {
    if (!started && s.start <= startIdx && startIdx < s.end) {
      range.setStart(s.node, startIdx - s.start);
      started = true;
    }
    if (started && s.start < endIdx && endIdx <= s.end) {
      range.setEnd(s.node, endIdx - s.start);
      return range;
    }
  }
  return null;
}

/**
 * 构建章节段落级纯基座文本索引（与服务端 `_SpineHTMLParser` 的块切分同构），
 * 自动剔除 <rt>/<rp>，因此注音注入前后索引与偏移完全同构。
 */
export function buildParagraphIndex(doc) {
  if (!doc?.body) return { doc: null, paragraphs: [], flat: { text: '', segs: [] } };
  const rawBlocks = Array.from(doc.body.querySelectorAll(BLOCK_SELECTOR)).filter((b) => {
    if (b.closest('aside, script, style, rt, rp')) return false;
    return !b.querySelector(BLOCK_SELECTOR);
  });
  const paragraphs = [];
  for (const block of rawBlocks) {
    const { text, segs } = collectBaseSegs(doc, block);
    if (!text.trim()) continue;
    paragraphs.push({ pIdx: paragraphs.length, el: block, text, segs });
  }
  const flat = collectBaseSegs(doc, doc.body);
  if (!paragraphs.length && flat.text.trim()) {
    paragraphs.push({ pIdx: 0, el: doc.body, text: flat.text, segs: flat.segs });
  }
  return { doc, paragraphs, flat };
}

function findClosestInText(text, needle, hintOffset = 0) {
  if (!text || !needle) return -1;
  let pos = text.indexOf(needle);
  if (pos < 0) return -1;
  if (!Number.isFinite(hintOffset) || hintOffset <= 0) return pos;
  let best = pos;
  let bestDist = Math.abs(pos - hintOffset);
  while (pos >= 0) {
    const d = Math.abs(pos - hintOffset);
    if (d < bestDist) {
      bestDist = d;
      best = pos;
    }
    pos = text.indexOf(needle, pos + needle.length);
  }
  return best;
}

/**
 * 按段落锚点（pIdx + offset）精准定位 Range，找不到时平滑回退到临近段或含原句的段。
 */
export function locateRange(pIndex, { surface = '', pIdx = null, offset = 0, sentence = '' } = {}) {
  const q = String(surface || '').trim();
  if (!pIndex?.doc || !q) return null;
  const { doc, paragraphs, flat } = pIndex;

  if (Number.isInteger(pIdx) && pIdx >= 0 && paragraphs.length) {
    const order = [pIdx, pIdx - 1, pIdx + 1, pIdx - 2, pIdx + 2];
    for (const idx of order) {
      const p = paragraphs[idx];
      if (!p) continue;
      if (sentence && sentence.length >= 10) {
        const sHead = sentence.slice(0, 14);
        if (idx !== pIdx && !p.text.includes(sHead) && !p.text.includes(q)) continue;
      }
      const pos = findClosestInText(p.text, q, idx === pIdx ? offset : 0);
      if (pos >= 0) {
        const r = rangeFromSegs(doc, p.segs, pos, pos + q.length);
        if (r) return r;
      }
    }
  }

  if (sentence && sentence.length >= 8) {
    const anchor = sentence.slice(0, Math.min(20, sentence.length));
    for (const p of paragraphs) {
      if (p.text.includes(anchor)) {
        const pos = findClosestInText(p.text, q, offset);
        if (pos >= 0) {
          const r = rangeFromSegs(doc, p.segs, pos, pos + q.length);
          if (r) return r;
        }
      }
    }
  }

  const flatPos = flat.text.indexOf(q);
  if (flatPos >= 0) return rangeFromSegs(doc, flat.segs, flatPos, flatPos + q.length);
  return null;
}

export function findBaseRange(doc, needle) {
  return locateRange(buildParagraphIndex(doc), { surface: needle });
}

function isRangeInsideAnyRuby(range) {
  try {
    const s = range.startContainer;
    const e = range.endContainer;
    const elS = s.nodeType === 3 ? s.parentElement : s;
    const elE = e.nodeType === 3 ? e.parentElement : e;
    return Boolean(elS?.closest?.('ruby, rt, rp, a') || elE?.closest?.('ruby, rt, rp, a'));
  } catch {
    return false;
  }
}

/**
 * 为按需假名在全章解析多个精准出现点，并剔除原书已有 <ruby> / 链接的位置。
 */
export function locateAllRanges(pIndex, surface, occurrences = null, maxPerWord = 6) {
  const q = String(surface || '').trim();
  if (!pIndex?.doc || !q) return [];
  const out = [];
  const usedStarts = new Set();
  const pushUnique = (range) => {
    if (!range || isRangeInsideAnyRuby(range)) return;
    // 只处理单文本节点内连续切片，确保原书复杂跨标签结构零破坏
    if (range.startContainer !== range.endContainer || range.startContainer?.nodeType !== 3) return;
    const key = `${range.startOffset}:${range.endOffset}:${range.startContainer?.nodeValue?.slice(0, 12) || ''}`;
    if (usedStarts.has(key)) return;
    usedStarts.add(key);
    out.push(range);
  };

  if (Array.isArray(occurrences) && occurrences.length) {
    for (const occ of occurrences) {
      if (out.length >= maxPerWord) break;
      const op = Array.isArray(occ) ? Number(occ[0]) : Number(occ?.p_idx);
      const ooff = Array.isArray(occ) ? Number(occ[1]) : Number(occ?.offset || 0);
      const r = locateRange(pIndex, { surface: q, pIdx: Number.isFinite(op) ? op : null, offset: ooff });
      pushUnique(r);
    }
    if (out.length) return out;
  }

  for (const p of pIndex.paragraphs) {
    if (out.length >= maxPerWord) break;
    let pos = p.text.indexOf(q);
    while (pos >= 0) {
      const r = rangeFromSegs(pIndex.doc, p.segs, pos, pos + q.length);
      if (r && !isRangeInsideAnyRuby(r) && r.startContainer === r.endContainer) {
        pushUnique(r);
        break;
      }
      pos = p.text.indexOf(q, pos + q.length);
    }
  }
  return out;
}

/** 提取 Range 剔除 <rt>/<rp> 后的纯净基座字符矩形。 */
export function baseTextRects(range) {
  const doc = range?.startContainer?.ownerDocument;
  if (!doc) return [];
  const root = range.commonAncestorContainer?.nodeType === 3
    ? range.commonAncestorContainer.parentNode
    : range.commonAncestorContainer;
  if (!root) return [];
  const walker = doc.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      if (node.parentElement?.closest('rt, rp, script, style')) return NodeFilter.FILTER_REJECT;
      try {
        return range.intersectsNode(node) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
      } catch {
        return NodeFilter.FILTER_REJECT;
      }
    },
  });
  const rects = [];
  let n;
  while ((n = walker.nextNode())) {
    const r = doc.createRange();
    const s = n === range.startContainer ? range.startOffset : 0;
    const e = n === range.endContainer ? range.endOffset : (n.length || 0);
    if (e <= s) continue;
    r.setStart(n, s);
    r.setEnd(n, e);
    for (const rect of Array.from(r.getClientRects())) {
      if (rect.width > 0.5 && rect.height > 0.5) rects.push(rect);
    }
  }
  return rects;
}

export function extractBaseTextFromRange(range) {
  if (!range) return '';
  try {
    const frag = range.cloneContents();
    frag.querySelectorAll?.('rt, rp, script, style').forEach((n) => n.remove());
    return String(frag.textContent || '').replace(/\s+/g, ' ').trim();
  } catch {
    return String(range.toString?.() || '').replace(/\s+/g, ' ').trim();
  }
}

/**
 * 极细克制的误读微点线：
 * - 日文竖排（vertical-rl）画在字符【左侧】（r.left - 2.5），彻底避开右侧原书与智能 <ruby>；
 * - 横排画在字符基线下方（r.bottom + 1.5）。
 */
export function drawCueDotted(range, options = {}) {
  const rects = baseTextRects(range);
  const g = createSvgEl('g');
  const vert = /^vertical/.test(options.writingMode || '');
  const color = options.color || 'rgb(186 124 38 / 0.50)';
  for (const r of rects) {
    const line = createSvgEl('line');
    if (vert) {
      const x = r.left - 2.5;
      line.setAttribute('x1', String(x));
      line.setAttribute('y1', String(r.top + 1.5));
      line.setAttribute('x2', String(x));
      line.setAttribute('y2', String(r.bottom - 1.5));
    } else {
      const y = r.bottom + 1.5;
      line.setAttribute('x1', String(r.left + 1.5));
      line.setAttribute('y1', String(y));
      line.setAttribute('x2', String(r.right - 1.5));
      line.setAttribute('y2', String(y));
    }
    line.setAttribute('stroke', color);
    line.setAttribute('stroke-width', '1.15');
    line.setAttribute('stroke-dasharray', '1.4 3.2');
    line.setAttribute('stroke-linecap', 'round');
    g.append(line);
  }
  return g;
}

// ---------- 真原生 <ruby data-hk-furi> 注入与无痕还原 ----------

/**
 * 无痕还原全部智能注音节点，把文本节点 `normalize()` 回原始单节点形态。
 */
export function clearFuriganaLayer(contents) {
  const doc = contents?.doc;
  if (doc?.body) {
    const rubies = Array.from(doc.body.querySelectorAll('ruby[data-hk-furi]'));
    const parents = new Set();
    for (const ruby of rubies) {
      const parent = ruby.parentNode;
      if (!parent) continue;
      parents.add(parent);
      ruby.querySelectorAll('rt[data-hk-rt], rp[data-hk-rt]').forEach((n) => n.remove());
      while (ruby.firstChild) parent.insertBefore(ruby.firstChild, ruby);
      ruby.remove();
    }
    for (const p of parents) {
      try { p.normalize(); } catch { /* ignore */ }
    }
  }
  // 兼容清理旧版 SVG 假名层（若残留）
  contents?.overlayer?.element?.querySelector('g.hk-furi-layer')?.remove();
}

/**
 * 注入真正的原生 HTML `<ruby data-hk-furi="1">汉字<rt data-hk-rt="1">かな</rt></ruby>`：
 * - 严格按送り仮名拆分（只包汉字段，平假名送假名保留为原纯文本）；
 * - 按文本节点逆序切分并跳过重叠区间，绝不破坏已有原书 `<ruby>` 或文本偏移；
 * - 注入后自动调用 `overlayer.redraw()` 同步划线与虚点线矩形。
 */
export function mountFuriganaLayer(contents, furiganaCues) {
  if (!contents?.doc?.body) return 0;
  const { doc, overlayer } = contents;
  clearFuriganaLayer(contents);
  if (!Array.isArray(furiganaCues) || !furiganaCues.length) return 0;

  // 在干净 DOM 上构建最新段落索引
  const idx = buildParagraphIndex(doc);
  const opsByNode = new Map(); // TextNode -> [{ start, end, surface, reading, lemma }]

  for (const f of furiganaCues) {
    const surf = String(f?.surface || '').trim();
    const reading = String(f?.reading || '').trim();
    const lemma = String(f?.lemma || surf).trim();
    if (!surf || !reading) continue;
    const ranges = locateAllRanges(idx, surf, f.occurrences, 6);
    for (const range of ranges) {
      const node = range.startContainer;
      if (!node || node.nodeType !== 3 || range.endContainer !== node) continue;
      let list = opsByNode.get(node);
      if (!list) { list = []; opsByNode.set(node, list); }
      list.push({ start: range.startOffset, end: range.endOffset, surface: surf, reading, lemma });
    }
  }

  let injectedCount = 0;
  for (const [node, rawOps] of opsByNode.entries()) {
    if (!node.parentNode) continue;
    // 先按起点升序去重/去重叠，再逆序替换，保证每个偏移 100% 精准
    rawOps.sort((a, b) => a.start - b.start || (b.end - b.start) - (a.end - a.start));
    const cleanOps = [];
    let lastEnd = -1;
    for (const op of rawOps) {
      if (op.start < lastEnd || op.end <= op.start) continue;
      cleanOps.push(op);
      lastEnd = op.end;
    }
    if (!cleanOps.length) continue;

    const full = node.nodeValue || '';
    const frag = doc.createDocumentFragment();
    let cursor = 0;
    for (const op of cleanOps) {
      if (op.start > cursor) frag.append(doc.createTextNode(full.slice(cursor, op.start)));
      const slice = full.slice(op.start, op.end);
      const segments = splitKanjiKanaSegments(slice, op.reading);
      for (const seg of segments) {
        if (!seg.rt) {
          frag.append(doc.createTextNode(seg.text));
          continue;
        }
        const ruby = doc.createElement('ruby');
        ruby.setAttribute('data-hk-furi', '1');
        ruby.setAttribute('data-hk-word', op.surface);
        ruby.setAttribute('data-hk-lemma', op.lemma);
        ruby.setAttribute('data-hk-reading', op.reading);
        ruby.append(doc.createTextNode(seg.text));
        const rt = doc.createElement('rt');
        rt.setAttribute('data-hk-rt', '1');
        if (seg.rt.length > seg.text.length * 2) rt.setAttribute('data-hk-rt-tight', '1');
        rt.textContent = seg.rt;
        ruby.append(rt);
        frag.append(ruby);
        injectedCount += 1;
      }
      cursor = op.end;
    }
    if (cursor < full.length) frag.append(doc.createTextNode(full.slice(cursor)));
    node.parentNode.replaceChild(frag, node);
  }

  try { overlayer?.redraw?.(); } catch { /* ignore */ }
  return injectedCount;
}

/** 点词命中时的 320ms 轻柔琥珀闪亮反馈（无任何持久化 DOM 副作用）。 */
export function flashWordElement(el) {
  if (!el?.classList) return;
  el.classList.remove('hk-tap-flash');
  void el.offsetWidth;
  el.classList.add('hk-tap-flash');
  setTimeout(() => { try { el.classList.remove('hk-tap-flash'); } catch { /* ignore */ } }, 360);
}

/** 直接从被点击的 `<ruby data-hk-furi>` 提取词、所在句、所在段与视口矩形（0ms 零延迟查词）。 */
export function resolveRubyTap(doc, rubyEl, pIndex = null) {
  if (!doc?.body || !rubyEl) return null;
  const word = String(rubyEl.getAttribute('data-hk-word') || '').trim();
  if (!word) return null;
  flashWordElement(rubyEl);
  const idx = pIndex || buildParagraphIndex(doc);
  let targetPara = null;
  let charOffset = 0;
  const block = rubyEl.closest(BLOCK_SELECTOR);
  if (block) {
    targetPara = idx.paragraphs.find((p) => p.el === block) || null;
  }
  if (targetPara) {
    const pos = targetPara.text.indexOf(word);
    if (pos >= 0) charOffset = pos;
  }
  const pText = targetPara?.text || '';
  let rect = null;
  try {
    const r = rubyEl.getBoundingClientRect();
    const f = doc.defaultView?.frameElement?.getBoundingClientRect() || { left: 0, top: 0 };
    rect = { left: f.left + r.left, top: f.top + r.top, width: r.width, height: r.height, bottom: f.top + r.bottom };
  } catch { rect = null; }
  return {
    surface: word,
    lemma: String(rubyEl.getAttribute('data-hk-lemma') || word),
    reading: String(rubyEl.getAttribute('data-hk-reading') || ''),
    pIdx: targetPara ? targetPara.pIdx : null,
    offset: charOffset,
    sentence: extractEnclosingSentence(pText, charOffset),
    paragraph: pText.slice(0, 800),
    rect,
  };
}

function extractEnclosingSentence(paraText, offset) {
  if (!paraText) return '';
  const stops = /[。！？!?\n]/;
  let start = Math.max(0, Math.min(offset, paraText.length));
  while (start > 0 && !stops.test(paraText[start - 1])) start -= 1;
  let end = Math.max(0, Math.min(offset, paraText.length));
  while (end < paraText.length && !stops.test(paraText[end])) end += 1;
  if (end < paraText.length && stops.test(paraText[end])) end += 1;
  return paraText.slice(start, end).trim().slice(0, 360);
}

// 光标 API 会吸附到最近一行。用字形范围排除页边、段落之间的空白。
export function textAtPoint(doc, clientX, clientY) {
  if (!doc?.body) return null;
  let hitNode = null;
  let hitOffset = 0;
  try {
    if (typeof doc.caretRangeFromPoint === 'function') {
      const r = doc.caretRangeFromPoint(clientX, clientY);
      if (r && r.startContainer?.nodeType === 3) {
        hitNode = r.startContainer;
        hitOffset = r.startOffset;
      }
    } else if (typeof doc.caretPositionFromPoint === 'function') {
      const pos = doc.caretPositionFromPoint(clientX, clientY);
      if (pos && pos.offsetNode?.nodeType === 3) {
        hitNode = pos.offsetNode;
        hitOffset = pos.offset;
      }
    }
  } catch {
    return null;
  }
  if (!hitNode || hitNode.parentElement?.closest('rt, rp, script, style, aside, a, button')) return null;

  const textVal = hitNode.nodeValue || '';
  if (!textVal.trim()) return null;
  // WebKit 返回最近的插入点，点在字的后半边时它会指向下一个字。
  const probe = doc.createRange();
  for (let i of [hitOffset, hitOffset - 1]) {
    if (i < 0 || i >= textVal.length) continue;
    if (i && /[\uDC00-\uDFFF]/.test(textVal[i])) i--;
    probe.setStart(hitNode, i);
    probe.setEnd(hitNode, i + (textVal.codePointAt(i) > 0xffff ? 2 : 1));
    const b = probe.getBoundingClientRect();
    if (b.width && b.height && clientX >= b.left && clientX <= b.right && clientY >= b.top && clientY <= b.bottom) {
      return { hitNode, hitOffset: i };
    }
  }
  return null;
}

/**
 * Tap-to-Lookup / 双击点词解析：
 * 从 iframe 内局部坐标 (clientX, clientY) 精准抓出光标下的词、所在句、所在段、pIdx 与相对视口矩形。
 */
export function resolveWordAtPoint(doc, clientX, clientY, lang = 'ja', pIndex = null) {
  const hit = textAtPoint(doc, clientX, clientY);
  if (!hit) return null;
  const { hitNode, hitOffset } = hit;
  // 若正好点在我们的智能 <ruby data-hk-furi> 上，直接返回整词（避免被拆成单字）
  const hkRuby = hitNode.parentElement?.closest?.('ruby[data-hk-furi]');
  if (hkRuby) return resolveRubyTap(doc, hkRuby, pIndex);

  const idx = pIndex?.doc === doc ? pIndex : buildParagraphIndex(doc);
  let targetPara = null;
  let charOffset = -1;
  for (const p of idx.paragraphs) {
    const seg = p.segs.find((s) => s.node === hitNode);
    if (seg) {
      targetPara = p;
      charOffset = seg.start + Math.min(hitOffset, seg.end - seg.start);
      break;
    }
  }
  if (!targetPara) {
    const seg = idx.flat.segs.find((s) => s.node === hitNode);
    if (!seg) return null;
    targetPara = { pIdx: 0, text: idx.flat.text, segs: idx.flat.segs };
    charOffset = seg.start + Math.min(hitOffset, seg.end - seg.start);
  }

  const pText = targetPara.text;
  if (!pText) return null;
  const clampedOff = Math.max(0, Math.min(charOffset, pText.length - 1));

  let wStart = clampedOff;
  let wEnd = Math.min(pText.length, clampedOff + 1);
  let surface = '';
  try {
    if (typeof Intl !== 'undefined' && typeof Intl.Segmenter === 'function') {
      const locale = lang === 'en' ? 'en' : lang === 'zh' ? 'zh' : 'ja';
      const seg = new Intl.Segmenter(locale, { granularity: 'word' });
      for (const part of seg.segment(pText)) {
        const s = part.index;
        const e = s + part.segment.length;
        if (s <= clampedOff && clampedOff < e) {
          if (!part.isWordLike) return null;
          wStart = s;
          wEnd = e;
          surface = part.segment.trim();
          break;
        }
      }
    }
  } catch { /* fallback below */ }

  if (!surface) {
    const ch = pText[clampedOff] || '';
    if (/[A-Za-z]/.test(ch)) {
      while (wStart > 0 && /[A-Za-z'-]/.test(pText[wStart - 1])) wStart -= 1;
      while (wEnd < pText.length && /[A-Za-z'-]/.test(pText[wEnd])) wEnd += 1;
    } else if (/[\u4e00-\u9fff]/.test(ch)) {
      while (wStart > 0 && /[\u4e00-\u9fff]/.test(pText[wStart - 1]) && clampedOff - wStart < 3) wStart -= 1;
      while (wEnd < pText.length && /[\u4e00-\u9fff]/.test(pText[wEnd]) && wEnd - wStart < 4) wEnd += 1;
    }
    surface = pText.slice(wStart, wEnd).trim();
  }

  if (!surface || /^[\s\p{P}\p{S}]+$/u.test(surface)) return null;
  const wordRange = rangeFromSegs(doc, targetPara.segs, wStart, wEnd);
  let rect = null;
  if (wordRange) {
    try {
      const r = wordRange.getBoundingClientRect();
      const f = doc.defaultView?.frameElement?.getBoundingClientRect() || { left: 0, top: 0 };
      rect = { left: f.left + r.left, top: f.top + r.top, width: r.width, height: r.height, bottom: f.top + r.bottom };
    } catch { rect = null; }
  }

  return {
    surface,
    pIdx: targetPara.pIdx,
    offset: wStart,
    sentence: extractEnclosingSentence(pText, wStart),
    paragraph: pText.slice(0, 800),
    rect,
    range: wordRange,
  };
}

/**
 * 本地预编译表快速匹配（Web & iOS 同口径）：
 * - 精准命中直接返回；
 * - 长句（>=14字或含句号）绝不退化回传 2~3 字单词词条。
 */
export function syncMatchLookup(quote, enh) {
  const q = String(quote || '').replace(/\s+/g, ' ').trim();
  if (!enh || !q) return null;
  const lookup = enh.lookup || {};
  if (lookup[q]) return lookup[q];

  const isLongSentence = q.length >= 14 || /[。！？!?]/.test(q) || (q.split(/\s+/).length >= 4);
  if (isLongSentence) {
    let bestSent = null;
    for (const [k, v] of Object.entries(lookup)) {
      if (!k || k.length < 10) continue;
      if (q.includes(k) || k.includes(q)) {
        const sc = Math.min(k.length, q.length);
        if (!bestSent || sc > bestSent.sc) bestSent = { sc, v };
      }
    }
    if (bestSent) return bestSent.v;
    return null;
  }

  let best = null;
  for (const [k, v] of Object.entries(lookup)) {
    if (!k) continue;
    if (q.includes(k) || k.includes(q)) {
      const sc = k.includes(q) ? q.length : k.length;
      if (sc * 2 < Math.max(k.length, q.length)) continue;
      if (!best || sc > best.sc) best = { sc, v };
    }
  }
  if (best) return best.v;

  for (const cue of enh.inline_cues || enh.inlineCues || []) {
    const s = cue?.surface || '';
    if (s && (q.includes(s) || s.includes(q))) {
      return {
        target_kind: 'grammar',
        target_key: cue.pattern_key || cue.patternKey || s,
        lang: enh.language || 'ja',
        surface: s,
        l1: cue.l1 || '',
        l2: cue.l2 || '',
        l3: cue.l3 || '',
        l4: cue.l4 || '',
      };
    }
  }
  return null;
}

/**
 * 精准就地剥除某个已学会词汇的智能注音（用户点「读音我会」时 0 闪烁、零整章重刷）。
 */
export function stripFuriganaForWord(contents, targetWord) {
  const doc = contents?.doc;
  const word = String(targetWord || '').trim();
  if (!doc?.body || !word) return 0;
  const rubies = Array.from(doc.body.querySelectorAll('ruby[data-hk-furi]')).filter((r) => {
    const w = String(r.getAttribute('data-hk-word') || '').trim();
    const l = String(r.getAttribute('data-hk-lemma') || '').trim();
    return w === word || l === word;
  });
  if (!rubies.length) return 0;
  const parents = new Set();
  for (const ruby of rubies) {
    const parent = ruby.parentNode;
    if (!parent) continue;
    parents.add(parent);
    ruby.querySelectorAll('rt[data-hk-rt], rp[data-hk-rt]').forEach((n) => n.remove());
    while (ruby.firstChild) parent.insertBefore(ruby.firstChild, ruby);
    ruby.remove();
  }
  for (const p of parents) {
    try { p.normalize(); } catch { /* ignore */ }
  }
  try { contents?.overlayer?.redraw?.(); } catch { /* ignore */ }
  return rubies.length;
}

/**
 * 解析原书自带的 `<ruby>` 点击（如商业日文书的 `<ruby>欅<rt>けやき</rt></ruby>`），
 * 让所有注音词无论原书自带还是系统补全，都能 0ms 弹出轻查词卡。
 */
export function resolveOriginalRubyTap(doc, rubyEl, pIndex = null) {
  if (!doc?.body || !rubyEl) return null;
  if (rubyEl.hasAttribute?.('data-hk-furi')) return resolveRubyTap(doc, rubyEl, pIndex);
  const clone = rubyEl.cloneNode(true);
  const rtTexts = Array.from(clone.querySelectorAll('rt')).map((n) => String(n.textContent || '').trim()).filter(Boolean);
  clone.querySelectorAll('rt, rp').forEach((n) => n.remove());
  const surface = String(clone.textContent || '').replace(/\s+/g, '').trim();
  if (!surface) return null;
  flashWordElement(rubyEl);
  const idx = pIndex || buildParagraphIndex(doc);
  const block = rubyEl.closest(BLOCK_SELECTOR);
  const targetPara = block ? (idx.paragraphs.find((p) => p.el === block) || null) : null;
  const pText = targetPara?.text || '';
  const charOffset = pText ? Math.max(0, pText.indexOf(surface)) : 0;
  let rect = null;
  try {
    const r = rubyEl.getBoundingClientRect();
    const f = doc.defaultView?.frameElement?.getBoundingClientRect() || { left: 0, top: 0 };
    rect = { left: f.left + r.left, top: f.top + r.top, width: r.width, height: r.height, bottom: f.top + r.bottom };
  } catch { rect = null; }
  return {
    surface,
    lemma: surface,
    reading: rtTexts.join(''),
    pIdx: targetPara ? targetPara.pIdx : null,
    offset: charOffset,
    sentence: extractEnclosingSentence(pText, charOffset),
    paragraph: pText.slice(0, 800),
    rect,
  };
}

// ---------- 听书文本净化：剔除原书脚标、学术出处夹注、外文对照夹注与章末尾注区 ----------

const FOOTNOTE_MARKER_RE = /^[\[\(（〔【]?(\d{1,4}|[①-⑳⑴-⒇]|[*†‡※]+|(?:注|註)\s*\d{1,3}|[¹²³⁴⁵⁶⁷⁸⁹⁰]+)[\]\)）〕】]?$/;
const FOOTNOTE_HEADING_RE = /^(?:注\s*释|註\s*釋|脚\s*注|尾\s*注|参\s*考\s*文\s*献|原\s*注|notes?|footnotes?|endnotes?|references?)$/i;
const CJK_ANY_RE = /[\u3040-\u30ff\u4e00-\u9fff]/;
const READABLE_CHAR_RE = /[\u3040-\u30ff\u4e00-\u9fffA-Za-z0-9]/;

function isAcademicCitationParen(inner) {
  const s = String(inner || '').trim();
  if (!s) return true;
  // 必须包含页码/卷号特征词或页码区间/列表，避免误删单独年份如 (1984)
  const hasCue = /(?:^|[\s,，;；(（])(?:[IVXLCDM]{1,6}\s*\.\s*\d|cf\.?|ibid\.?|op\.?\s*cit\.?|pp?\.?\s*\d|vols?\.?\s*\d|ch(?:ap)?\.?\s*[\dIVX]+|比较|参见|另见|亦见|见\s*第|同上|第\s*\d+\s*[—–\-~～]?\s*\d*\s*页)/i.test(s);
  if (!hasCue) return false;
  const stripped = s
    .replace(/(?:op\.?\s*cit\.?|et\s+seq\.?|ibid\.?|cf\.?|pp?\.?|vols?\.?|ch(?:ap)?\.?|sec\.?|no\.?)/gi, '')
    .replace(/(?:比较|参见|另见|亦见|见|同上|原注|注|第|页|卷|章|节)/g, '')
    .replace(/\b[IVXLCDM]{1,6}\b/g, '')
    .replace(/[\d.,;:—–\-~～/\s，；：、（）()]/g, '');
  return stripped.length === 0;
}

/**
 * 面向 TTS 的朗读文本净化（纯文本层，不动原书 DOM 与高亮偏移）：
 * 1. 兜底剔除纯文本脚标（[1]、〔2〕、①、※1、上标数字等）；
 * 2. 剔除学术页码/卷号夹注（如（I.170）、（I.211, II.28，比较I.232-4）、（p. 42）、（第66—73页））；
 * 3. 中/日文正文内剔除括号里的纯外文原词对照夹注（如（Island of despair）、（Good））；
 * 4. 清理网址、长破折号与纯装饰符号。
 */
export function sanitizeTextForSpeech(rawText) {
  let text = String(rawText || '');
  if (!text.trim()) return '';

  // 1) 兜底清理无标签纯文本脚标（限定 1-3 位数字，不碰 [2020] 等四位年份）
  text = text
    .replace(/[\[\〔]\s*\d{1,3}\s*[\]\〕]/g, '')
    .replace(/[【（(]\s*(?:注|註)\s*\d{1,3}\s*[】）)]/g, '')
    .replace(/[①-⑳⑴-⒇¹²³⁴⁵⁶⁷⁸⁹⁰]+/g, '')
    .replace(/※\s*\d{1,3}/g, '');

  // 2) 清理网址
  text = text.replace(/\b(?:https?:\/\/|www\.)\S+/gi, '');

  // 3) 清理学术卷页夹注；若正文含中/日文，一并清理括号内纯外文原词对照夹注（含「Comfort within, I.129，比较I.189」这类混合夹注），
  //    并剔除保留中文引文括号首尾附带的卷页码（如「参见II.23-25：」/ 末尾「I.220」）
  const isCJK = CJK_ANY_RE.test(text);
  const isJapanese = /[\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fd-\u30ff\uff66-\uff9f]/.test(text);
  const inlineRomanRefRe = /(?:(?:比较|参见|另见|亦见|见|cf\.?|ibid\.?)\s*)?[IVXLCDM]{1,6}\s*\.\s*\d+(?:\s*[—–\-~～]\s*\d+)?(?:\s*[,，]\s*(?:(?:比较|参见|cf\.?)\s*)?(?:[IVXLCDM]{1,6}\s*\.\s*)?\d+(?:\s*[—–\-~～]\s*\d+)?)*\s*/gi;
  text = text.replace(/[（(]([^（）()]{1,160})[）)]/g, (whole, inner) => {
    const trimmed = String(inner || '').trim();
    if (!trimmed) return '';
    if (isAcademicCitationParen(trimmed)) return '';
    if (isCJK) {
      const withoutCitations = trimmed.replace(inlineRomanRefRe, '').replace(/(?:比较|参见|另见|亦见|同上|cf\.?|ibid\.?)/gi, '').trim();
      if (!withoutCitations) return '';
      if (/[A-Za-z]/.test(withoutCitations) && !CJK_ANY_RE.test(withoutCitations)) return '';
      // 保留含中文的解释/引文括号，但剔除首尾附带的学术卷页码
      const cleanedInner = trimmed
        .replace(/^(?:(?:比较|参见|另见|亦见|见|cf\.?)\s*)?[IVXLCDM]{1,6}\s*\.\s*\d+(?:\s*[—–\-~～,，]\s*(?:[IVXLCDM]{1,6}\s*\.\s*)?\d+)*\s*[：:,，]?\s*/i, '')
        .replace(/[\s,，;；]*(?:(?:比较|参见|另见|亦见|cf\.?)\s*)?[IVXLCDM]{1,6}\s*\.\s*\d+(?:\s*[—–\-~～,，]\s*(?:[IVXLCDM]{1,6}\s*\.\s*)?\d+)*$/i, '')
        .trim();
      if (!cleanedInner) return '';
      return cleanedInner === trimmed ? whole : `（${cleanedInner}）`;
    }
    return whole;
  });

  // 4) 长破折号在句中改为轻停顿，句首句尾移除；多点省略号归一；整理冗余空格与双标点
  text = text
    .replace(/[—―─]{2,}/g, (m, off, src) => {
      const before = src.slice(0, off).trim();
      const after = src.slice(off + m.length).trim();
      if (!before || !after) return '';
      if (/[，,、。！？!?;；：:]$/.test(before)) return '';
      return isJapanese ? '、' : (isCJK ? '，' : ', ');
    })
    .replace(/…{2,}|\.{4,}/g, '…')
    .replace(/\s+([，。、！？：；」』”’）)])/g, '$1')
    .replace(/([「『“‘（(])\s+/g, '$1')
    .replace(/([，,、])\s*[，,、]+/g, '$1')
    .replace(/\s{2,}/g, ' ')
    .trim();

  if (!READABLE_CHAR_RE.test(text)) return '';
  return text;
}

function collectReferencedNoteIds(doc) {
  const ids = new Set();
  if (!doc?.body) return ids;
  for (const a of doc.body.querySelectorAll('a[href^="#"]')) {
    const href = (a.getAttribute('href') || '').trim();
    const targetId = href.slice(1).trim();
    if (!targetId) continue;
    const epubType = (a.getAttribute('epub:type') || a.getAttribute('role') || '').toLowerCase();
    const cls = (a.className || '').toString().toLowerCase();
    const txt = (a.textContent || '').trim();
    const inSup = !!a.closest('sup');
    if (
      inSup
      || epubType.includes('noteref')
      || cls.includes('footnote')
      || cls.includes('noteref')
      || FOOTNOTE_MARKER_RE.test(txt)
    ) {
      ids.add(targetId);
    }
  }
  return ids;
}

function isFootnoteRefTextNode(node, textBeforeInPara) {
  const el = node?.parentElement;
  if (!el) return false;
  const sup = el.closest('sup');
  if (sup) {
    const supTxt = (sup.textContent || '').trim();
    if (!supTxt) return true;
    const hasLink = !!sup.querySelector('a[href]');
    if (hasLink) return true;
    if (FOOTNOTE_MARKER_RE.test(supTxt)) {
      // 保留数学幂次（如 10^6、m^2、x^2）：紧跟 ASCII 字母/数字且不带括号或星号的纯数字上标不剔除
      const prevChar = textBeforeInPara ? textBeforeInPara[textBeforeInPara.length - 1] : '';
      const plainNum = /^\d{1,3}$/.test(supTxt);
      if (plainNum && /[A-Za-z0-9]/.test(prevChar)) return false;
      return true;
    }
  }
  const link = el.closest('a');
  if (link) {
    const epubType = (link.getAttribute('epub:type') || link.getAttribute('role') || '').toLowerCase();
    const cls = (link.className || '').toString().toLowerCase();
    const txt = (link.textContent || '').trim();
    if (epubType.includes('noteref') || cls.includes('duokan-footnote') || cls.includes('footnote-ref') || cls.includes('noteref')) {
      return true;
    }
    if ((link.getAttribute('href') || '').startsWith('#') && FOOTNOTE_MARKER_RE.test(txt)) {
      return true;
    }
  }
  return false;
}

function isFootnoteBodyParagraph(el, referencedIds) {
  if (!el) return false;
  if (el.id && referencedIds.has(el.id)) return true;
  if (el.closest('[epub\\:type~="footnote"], [epub\\:type~="endnote"], [epub\\:type~="rearnote"], [role="doc-footnote"], [role="doc-endnote"], .footnote, .footnotes, .endnote, .endnotes, .duokan-footnote-content')) {
    return true;
  }
  for (const child of el.querySelectorAll('[id]')) {
    if (child.id && referencedIds.has(child.id)) return true;
  }
  // 回跳链接开头的注释段（如 <p><a href="#...">[42]</a> Ian Watt, ...</p>）
  const firstLink = el.querySelector('a[href^="#"]');
  if (firstLink) {
    const linkTxt = (firstLink.textContent || '').trim();
    const paraTxt = (el.textContent || '').trim();
    if (FOOTNOTE_MARKER_RE.test(linkTxt) && paraTxt.startsWith(linkTxt) && paraTxt.length > linkTxt.length) {
      return true;
    }
  }
  return false;
}

function buildMaskedParaText(para) {
  const raw = String(para.text || '');
  if (!para.segs?.length) return raw;
  let masked = '';
  let cursor = 0;
  for (const seg of para.segs) {
    if (seg.start > cursor) masked += raw.slice(cursor, seg.start);
    const slice = raw.slice(seg.start, seg.end);
    const before = raw.slice(0, seg.start);
    if (isFootnoteRefTextNode(seg.node, before)) {
      masked += ' '.repeat(slice.length);
    } else {
      masked += slice;
    }
    cursor = seg.end;
  }
  if (cursor < raw.length) masked += raw.slice(cursor);
  return masked;
}

const KANA_ONLY_READING_RE = /^[\u3041-\u3096\u30A1-\u30FA\u30FC]+$/;
const SMALL_KANA_RE = /[っゃゅょぁぃぅぇぉッャュョァィゥェォ]/;
// 日本文库本/轻小说传统「並字ルビ」会把促音/拗音写成大号假名（如 いつしよ/たつきゆう/かつて/ねつけつ），直接喂给 TTS 会读歪
const BIG_KANA_RUBY_SUSPECT_RE = /(?:[きしちにひみりぎじぢびぴ][やゆよ]|つ[かきくけこさしすせそたちつてとはひふへほぱぴぷぺぽ]|[キシチニヒミリギジヂビピ][ヤユヨ]|ツ[カキクケコサシスセソタチツテトハヒフヘホパピプペポ]|[フテデウヴ][アイウエオ])/;
const SPEECH_TAG_NEAR_RE = /(?:と言[っいうわえ]|と答[え]|と尋[ね]|と聞[いく]|と叫[んぶ]|と呟[いく]|とつぶや|と話[しす]|と語[っる]|と笑[っう]|と返[しす]|と訊[いく]|と囁[いく]|とささや|と怒鳴|と言いかけ|说道|问道|笑道|答道|喊道|叹道|低声说|轻声说|冷声说|说[：:]|问[：:]|答[：:]|喊[：:])/;
const INLINE_AFTER_CLAUSE_RE = /^(?:と(?:いう|いっ|思|おも|言|い|答|尋|聞|叫|呟|つぶや|話|語|笑|返|訊|囁|ささや|怒鳴|感|かん|考|かんが|書|か|呼|よ|見|み|き|は|も|の|だけ)|って|なんて|[のをがはにでもか、，,])/;
const BEFORE_CHINESE_INTRO_RE = /(?:说道|问道|笑道|答道|喊道|叹道|低声说|轻声说|冷声说|[说问答喊道])[，,：:]$/;

/** 收集原书自带 `<ruby>` 的精准注音区间（排除系统补全与傍点 `・・`），供朗读层纠正生僻词/人名读音而不改动原文高亮偏移。 */
function collectOriginalRubySpans(para) {
  if (!para?.segs?.length) return [];
  const byRuby = new Map();
  for (const seg of para.segs) {
    const ruby = seg.node?.parentElement?.closest?.('ruby:not([data-hk-furi])');
    if (!ruby) continue;
    let entry = byRuby.get(ruby);
    if (!entry) {
      const rtText = Array.from(ruby.querySelectorAll('rt'))
        .map((n) => String(n.textContent || '').trim())
        .join('')
        .replace(/\s+/g, '');
      entry = { start: seg.start, end: seg.end, rt: rtText };
      byRuby.set(ruby, entry);
    } else {
      entry.start = Math.min(entry.start, seg.start);
      entry.end = Math.max(entry.end, seg.end);
    }
  }
  const spans = [];
  const raw = String(para.text || '');
  for (const entry of byRuby.values()) {
    if (!entry.rt || !KANA_ONLY_READING_RE.test(entry.rt)) continue;
    const base = raw.slice(entry.start, entry.end);
    if (!/[\u4e00-\u9fff]/.test(base)) continue;
    spans.push(entry);
  }
  spans.sort((a, b) => a.start - b.start);
  return spans;
}

export function filterOriginalRubySpansForSpeech(paraRubyLists) {
  let smallKanaCount = 0;
  let bigSuspectCount = 0;
  for (const list of paraRubyLists || []) {
    for (const sp of list || []) {
      if (SMALL_KANA_RE.test(sp.rt)) smallKanaCount += 1;
      if (BIG_KANA_RUBY_SUSPECT_RE.test(sp.rt)) bigSuspectCount += 1;
    }
  }
  const usesBigKanaRuby = smallKanaCount === 0 && bigSuspectCount >= 1;
  if (!usesBigKanaRuby) return paraRubyLists || [];
  return (paraRubyLists || []).map((list) => (list || []).filter((sp) => !BIG_KANA_RUBY_SUSPECT_RE.test(sp.rt)));
}

function applyRubyReadingsToSlice(rawSlice, sliceStart, rubySpans) {
  if (!rubySpans?.length || !rawSlice) return rawSlice;
  const sliceEnd = sliceStart + rawSlice.length;
  let out = '';
  let cursor = sliceStart;
  for (const sp of rubySpans) {
    if (sp.end <= sliceStart) continue;
    if (sp.start >= sliceEnd) break;
    if (sp.start < sliceStart || sp.end > sliceEnd) continue;
    if (sp.start > cursor) out += rawSlice.slice(cursor - sliceStart, sp.start - sliceStart);
    out += sp.rt;
    cursor = sp.end;
  }
  if (cursor < sliceEnd) out += rawSlice.slice(cursor - sliceStart);
  return out || rawSlice;
}

/**
 * 将一段文本拆为「对话台词」与「旁白」连续区间，保留在段内的精确字符偏移。
 * 短小的强调引号（如 `彼は「自由」を論じた。`）保持归属旁白，避免文学/学术书误触发变声。
 */
export function splitParagraphDialogueSpans(masked) {
  const src = String(masked || '');
  if (!src.trim()) return [];
  const trimmedHead = src.trimStart();
  const startsWithOpener = /^[「『“]/.test(trimmedHead);
  const openerToCloser = { '「': '」', '『': '』', '“': '”' };
  const spans = [];

  let i = 0;
  let narStart = 0;
  while (i < src.length) {
    const ch = src[i];
    const closer = openerToCloser[ch];
    if (!closer) {
      i += 1;
      continue;
    }
    // 找匹配的闭合引号（允许同段嵌套）
    let depth = 1;
    let j = i + 1;
    while (j < src.length && depth > 0) {
      if (src[j] === ch) depth += 1;
      else if (src[j] === closer) depth -= 1;
      j += 1;
    }
    const qEnd = j;
    const inner = src.slice(i + 1, depth === 0 ? qEnd - 1 : qEnd).trim();
    const afterPeek = src.slice(qEnd, qEnd + 18);
    const beforePeek = src.slice(Math.max(0, i - 18), i);
    const beforeTrim = src.slice(narStart, i).trimEnd();
    const beforeHardBoundary = beforeTrim.length === 0 || /[。！？!?：:\n]$/.test(beforeTrim);
    const beforeChineseIntro = BEFORE_CHINESE_INTRO_RE.test(beforeTrim);
    const beforeClauseComma = /[、，,]$/.test(beforeTrim);
    const afterContinuesClause = INLINE_AFTER_CLAUSE_RE.test(afterPeek);
    // 嵌入在日语/中文句子文节中的引用（如「安達が「ピンポンしよう」と言い出したことが…」）绝不在助词后硬切，避免停顿断裂与频繁切声线
    const isInlineEmbedded = (depth === 0) && !beforeHardBoundary && !beforeChineseIntro && (
      !beforeClauseComma || (afterContinuesClause && inner.length < 16 && !/[。！？!?]/.test(inner))
    );
    const isRealDialogue = !isInlineEmbedded && (
      (startsWithOpener && i === src.length - trimmedHead.length)
      || (depth > 0) // 段尾未闭合跨段对话
      || (inner.length >= 6)
      || /[。！？!?…]/.test(inner)
      || SPEECH_TAG_NEAR_RE.test(afterPeek)
      || SPEECH_TAG_NEAR_RE.test(beforePeek)
    );

    if (isRealDialogue && inner.length > 0) {
      if (i > narStart) {
        spans.push({ start: narStart, end: i, isDialogue: false });
      }
      spans.push({ start: i, end: qEnd, isDialogue: true });
      narStart = qEnd;
    }
    i = qEnd;
  }
  if (narStart < src.length) {
    spans.push({ start: narStart, end: src.length, isDialogue: false });
  }
  return spans.length ? spans : [{ start: 0, end: src.length, isDialogue: false }];
}

/**
 * 听书逐句切分：从纯基座文本中先拆离段内引号台词与旁白，再按句号/问叹号/长段切分成自然朗读句。
 * 保留原 DOM 偏移供高亮与自动翻页，生成保留原书 `<ruby>` 假名的 `spokenText`，同时过滤脚标、学术夹注与尾注区。
 */
export function collectChapterSentences(doc, pIndex = null) {
  const idx = pIndex || buildParagraphIndex(doc);
  const paras = idx.paragraphs || [];
  const referencedIds = collectReferencedNoteIds(doc);
  const skipPara = paras.map((p) => isFootnoteBodyParagraph(p.el, referencedIds));
  // 若「注释 / 脚注 / Notes」标题紧邻下方注释段，一并跳过
  for (let i = 0; i < paras.length; i++) {
    if (!skipPara[i] && FOOTNOTE_HEADING_RE.test(String(paras[i].text || '').trim())) {
      if (skipPara[i + 1]) skipPara[i] = true;
    }
  }

  const out = [];
  // 连续标点（如「！？」）及紧随其后的右引号/括号并入当前句，避免把「」切到下一句开头破坏对话识别
  const sentenceRe = /[^。！？!?\n]+(?:[。！？!?]+[」』”’"'）)》】]*|\n)?/g;
  const rawRubyLists = paras.map((p, pi) => (skipPara[pi] ? [] : collectOriginalRubySpans(p)));
  const safeRubyLists = filterOriginalRubySpansForSpeech(rawRubyLists);
  for (let pi = 0; pi < paras.length; pi++) {
    if (skipPara[pi]) continue;
    const p = paras[pi];
    const masked = buildMaskedParaText(p);
    if (!masked.trim()) continue;
    const rubySpans = safeRubyLists[pi] || [];
    const dialogueSpans = splitParagraphDialogueSpans(masked);

    for (const dspan of dialogueSpans) {
      const subText = masked.slice(dspan.start, dspan.end);
      let m;
      sentenceRe.lastIndex = 0;
      while ((m = sentenceRe.exec(subText)) !== null) {
        const seg = m[0];
        const trimmed = seg.trim();
        if (!trimmed) continue;
        const lead = seg.indexOf(trimmed);
        const start = dspan.start + m.index + Math.max(0, lead);
        const end = start + trimmed.length;
        if (trimmed.length <= 240) {
          const display = sanitizeTextForSpeech(trimmed);
          const spokenRaw = applyRubyReadingsToSlice(trimmed, start, rubySpans);
          const spoken = sanitizeTextForSpeech(spokenRaw) || display;
          if (display) {
            out.push({
              id: out.length,
              pIdx: p.pIdx,
              start,
              end,
              text: display,
              spokenText: spoken,
              isDialogue: dspan.isDialogue,
            });
          }
        } else {
          let pos = 0;
          while (pos < trimmed.length) {
            let cut = Math.min(trimmed.length, pos + 200);
            if (cut < trimmed.length) {
              const comma = Math.max(
                trimmed.lastIndexOf('、', cut),
                trimmed.lastIndexOf('，', cut),
                trimmed.lastIndexOf(',', cut),
                trimmed.lastIndexOf(' ', cut),
              );
              if (comma > pos + 60) cut = comma + 1;
            }
            const piece = trimmed.slice(pos, cut).trim();
            const pieceStart = start + pos;
            const display = sanitizeTextForSpeech(piece);
            const spokenRaw = applyRubyReadingsToSlice(piece, pieceStart, rubySpans);
            const spoken = sanitizeTextForSpeech(spokenRaw) || display;
            if (display) {
              out.push({
                id: out.length,
                pIdx: p.pIdx,
                start: pieceStart,
                end: start + cut,
                text: display,
                spokenText: spoken,
                isDialogue: dspan.isDialogue,
              });
            }
            pos = cut;
          }
        }
      }
    }
  }
  return out;
}

/** 根据听书句锚点构造 DOM Range（供高亮与自动翻页使用）。 */
export function rangeForSentence(pIndex, sentence) {
  if (!pIndex?.doc || !sentence) return null;
  const para = (pIndex.paragraphs || []).find((p) => p.pIdx === sentence.pIdx);
  if (!para) return null;
  return rangeFromSegs(pIndex.doc, para.segs, sentence.start, sentence.end);
}

/** 绘制听书当前朗读句的高雅暖琥珀高亮底色（SVG Overlayer，零 DOM 污染）。 */
export function drawTtsSentenceHighlight(range, options = {}) {
  const rects = baseTextRects(range);
  const g = createSvgEl('g');
  const fill = options.color || 'rgb(232 170 60 / 0.24)';
  for (const r of rects) {
    const rect = createSvgEl('rect');
    rect.setAttribute('x', String(r.left - 1));
    rect.setAttribute('y', String(r.top - 1));
    rect.setAttribute('width', String(r.width + 2));
    rect.setAttribute('height', String(r.height + 2));
    rect.setAttribute('rx', '3');
    rect.setAttribute('fill', fill);
    g.append(rect);
  }
  return g;
}

// Foliate passes rectangles to draw(), not the original Range. Retain the
// anchors so redraw after reflow and karaoke both skip ruby annotations.
export function trackSpeech(layer, key, index, sent, range) {
  const para = index.paragraphs.find(p => p.pIdx === sent.pIdx);
  const raw = para.text.slice(sent.start, sent.end);
  const segments = new Intl.Segmenter(undefined, { granularity: 'grapheme' });
  const ends = Array.from(segments.segment(raw), s => s.index + s.segment.length);
  let group, prefix, end = 0;
  function paint() {
    prefix?.remove();
    if (!end) return;
    const part = rangeFromSegs(index.doc, para.segs, sent.start, sent.start + end);
    if (!part) return;
    prefix = drawTtsSentenceHighlight(part, { color: 'rgb(232 152 32 / 0.36)' });
    prefix.dataset.spoken = String(end);
    group.append(prefix);
  }
  layer.add(key, range, () => {
    group = drawTtsSentenceHighlight(range);
    group.dataset.sentence = String(sent.id);
    paint();
    return group;
  }, {});
  return fraction => {
    const next = ends[Math.min(ends.length - 1, Math.floor(fraction * ends.length))] || 0;
    if (next === end) return;
    end = next;
    paint();
  };
}
