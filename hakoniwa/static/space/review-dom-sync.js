// 复盘模块原生最小局部更新与输入/IME/滚动/媒体保活原语（零外部依赖，保持 el() 新鲜闭包）
import { el } from '../lib.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
const SCROLL_SELECTORS = ['.sp-rev-transcript', '.sp-rev-fp-rail', '.sp-rev-day-strips'];
const NON_TEXT_INPUTS = new Set(['button', 'submit', 'reset', 'checkbox', 'radio', 'date', 'file', 'range', 'color']);

export function svgEl(tag, attrs = {}, ...children) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v != null && v !== false) node.setAttribute(k, String(v));
  }
  for (const ch of children) {
    if (ch == null || ch === false) continue;
    node.append(typeof ch === 'string' ? document.createTextNode(ch) : ch);
  }
  return node;
}

export function shiftIsoDate(isoStr, deltaDays) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoStr || '');
  const base = m ? new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 12, 0, 0)) : new Date();
  base.setUTCDate(base.getUTCDate() + deltaDays);
  return `${base.getUTCFullYear()}-${String(base.getUTCMonth() + 1).padStart(2, '0')}-${String(base.getUTCDate()).padStart(2, '0')}`;
}

export function renderDateHeading(target, isoStr, todayStr, weekdayHint = '') {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoStr || '');
  if (!m) { target.textContent = isoStr || '今日'; return; }
  const dt = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 12, 0, 0));
  const weekdays = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
  const wk = weekdayHint || weekdays[dt.getUTCDay()];
  const rel = isoStr === todayStr ? '今天' : (todayStr && isoStr === shiftIsoDate(todayStr, -1) ? '昨天' : '');
  target.replaceChildren(
    `${Number(m[2])}月${Number(m[3])}日 `,
    el('span', { class: 'sp-rev-wk' }, wk),
    ...(rel ? [el('span', { class: 'sp-rev-rel' }, ` · ${rel}`)] : []),
  );
}

export function shortWeekday(wk = '') {
  return String(wk || '').replace(/^周/, '') || '日';
}

export function highlightTurnText(fullText, anchorText) {
  const text = String(fullText || '');
  const anchor = String(anchorText || '').trim();
  if (!anchor || anchor.length < 3) return [text];
  const directIdx = text.indexOf(anchor);
  if (directIdx >= 0) {
    return [text.slice(0, directIdx), el('mark', { class: 'sp-rev-quote-mark' }, text.slice(directIdx, directIdx + anchor.length)), text.slice(directIdx + anchor.length)];
  }
  const probe = anchor.slice(0, Math.min(anchor.length, 16));
  const pIdx = probe.length >= 4 ? text.indexOf(probe) : -1;
  if (pIdx >= 0) {
    const end = Math.min(text.length, pIdx + anchor.length);
    return [text.slice(0, pIdx), el('mark', { class: 'sp-rev-quote-mark' }, text.slice(pIdx, end)), text.slice(end)];
  }
  return [text];
}

export function buildConcentricRingsSvg(rings = {}, scorePct = null) {
  const specs = [
    { key: 'focus', r: 62, cls: 'is-focus' },
    { key: 'sleep', r: 49, cls: 'is-sleep' },
    { key: 'walk', r: 36, cls: 'is-walk' },
  ];
  const svg = svgEl('svg', { class: 'sp-rev-rings-svg', viewBox: '0 0 148 148', role: 'img' });
  for (const sp of specs) {
    const info = rings?.[sp.key] || {};
    const c = 2 * Math.PI * sp.r;
    const pct = info.measured ? Math.max(3, Math.min(100, Number(info.pct) || 0)) : 0;
    svg.append(
      svgEl('circle', { class: 'sp-rev-ring-track', cx: 74, cy: 74, r: sp.r }),
      info.measured ? svgEl('circle', { class: `sp-rev-ring-arc ${sp.cls}`, cx: 74, cy: 74, r: sp.r, 'stroke-dasharray': c.toFixed(1), 'stroke-dashoffset': (c * (1 - pct / 100)).toFixed(1) }) : '',
    );
  }
  const measured = specs.filter((sp) => rings?.[sp.key]?.measured);
  const met = measured.filter((sp) => (Number(rings[sp.key].pct) || 0) >= 100).length;
  let [big, small] = ['—', '待同步'];
  if (measured.length && measured.length < specs.length) [big, small] = [`${met}/${measured.length}`, '达标'];
  else if (measured.length) [big, small] = [scorePct != null ? `${scorePct}%` : `${met}/${measured.length}`, '节律达成'];
  svg.setAttribute('aria-label', `${big} ${small}`);
  return el('div', { class: 'sp-rev-rings-figure' }, svg, el('div', { class: 'sp-rev-rings-center' }, el('strong', { class: 'num' }, big), el('span', {}, small)));
}

export function computePanelSig(payload) {
  try { return JSON.stringify(payload ?? null); } catch { return ''; }
}

function isTextEditingNode(node) {
  if (!node || node.nodeType !== 1) return false;
  const tag = node.tagName;
  if (tag === 'TEXTAREA' || tag === 'SELECT' || node.isContentEditable) return true;
  return tag === 'INPUT' && !NON_TEXT_INPUTS.has(String(node.type || 'text').toLowerCase());
}

export function createReviewDraftGuard(root, { isHoldingExtra, onIdleFlush } = {}) {
  let imeComposing = false;
  let pendingRefresh = false;
  let disposed = false;
  const ac = new AbortController();
  const hasTextFocus = () => {
    const active = typeof document !== 'undefined' ? document.activeElement : null;
    return Boolean(active && root.contains(active) && isTextEditingNode(active));
  };
  const isHolding = () => {
    const textFocus = hasTextFocus();
    if (!textFocus) imeComposing = false;
    return Boolean((imeComposing && textFocus) || isHoldingExtra?.() || textFocus);
  };
  const scheduleFlush = () => {
    setTimeout(() => {
      if (!hasTextFocus()) imeComposing = false;
      if (!disposed && pendingRefresh && !isHolding()) {
        pendingRefresh = false;
        onIdleFlush?.();
      }
    }, 0);
  };
  root.addEventListener?.('compositionstart', () => { imeComposing = true; }, { signal: ac.signal });
  root.addEventListener?.('compositionend', () => { imeComposing = false; scheduleFlush(); }, { signal: ac.signal });
  root.addEventListener?.('focusout', scheduleFlush, { signal: ac.signal });
  root.addEventListener?.('click', scheduleFlush, { signal: ac.signal });
  return {
    isHolding,
    deferRefresh() { pendingRefresh = true; },
    clearPending() { pendingRefresh = false; },
    flushIfIdle: scheduleFlush,
    dispose() { disposed = true; pendingRefresh = false; ac.abort(); },
  };
}

function detailsKey(det) {
  if (det.id) return `#${det.id}`;
  if (det.dataset?.detailsKey) return `k:${det.dataset.detailsKey}`;
  const sum = (det.querySelector('summary')?.textContent || '').replace(/\d+/g, '#').trim().slice(0, 40);
  return `${det.className}|${sum}`;
}

function captureFocus(active, scope) {
  if (!active || active === document.body || !scope.contains(active)) return null;
  let selector = '';
  if (active.id) selector = `#${CSS.escape(active.id)}`;
  else {
    for (const attr of ['data-rev-action', 'data-audio-trends-btn', 'data-voice-entry', 'data-session-pill', 'data-noise-session-id', 'data-spk-btn', 'data-turn-idx', 'data-rhythm-days', 'data-rhythm-metric']) {
      const val = active.getAttribute?.(attr);
      if (val != null) { selector = `[${attr}="${CSS.escape(val)}"]`; break; }
    }
    if (!selector && active.classList?.contains('sp-rev-note-input')) selector = 'input.sp-rev-note-input';
    if (!selector && active.classList?.contains('sp-rev-title-input')) selector = 'input.sp-rev-title-input';
    if (!selector && active.classList?.contains('sp-rev-techo-textarea')) {
      const tid = active.closest('.sp-rev-techo-guess')?.getAttribute('data-techo-target');
      if (tid) selector = `.sp-rev-techo-guess[data-techo-target="${CSS.escape(tid)}"] textarea.sp-rev-techo-textarea`;
    }
  }
  if (!selector) return null;
  let selection = null;
  if (typeof active.selectionStart === 'number' && typeof active.selectionEnd === 'number') {
    selection = [active.selectionStart, active.selectionEnd, active.selectionDirection || 'none'];
  }
  return { selector, pointerFocus: active.dataset?.pointerFocus || '', selection };
}

function isExplicitMediaProbe(node) {
  return Boolean(node && node.nodeType === 1 && node.dataset?.hkPreserveMedia === '1' && !node.dataset?.mediaKey);
}

function syncContainerAttrs(dst, src) {
  for (const attr of [...dst.attributes]) {
    if (!src.hasAttribute(attr.name)) dst.removeAttribute(attr.name);
  }
  for (const attr of [...src.attributes]) {
    if (dst.getAttribute(attr.name) !== attr.value) dst.setAttribute(attr.name, attr.value);
  }
}

function preserveKeyedMedia(oldLeft, newLeft) {
  const oldByKey = new Map();
  oldLeft.querySelectorAll?.('[data-media-key]').forEach((elNode) => {
    const k = elNode.getAttribute('data-media-key');
    if (k && !oldByKey.has(k)) oldByKey.set(k, elNode);
  });
  if (!oldByKey.size) return;
  newLeft.querySelectorAll?.('[data-media-key]').forEach((nextNode) => {
    const k = nextNode.getAttribute('data-media-key');
    const prevNode = k ? oldByKey.get(k) : null;
    if (prevNode) nextNode.replaceWith(prevNode);
  });
}

function replaceAroundAnchor(parent, anchorNode, beforeNodes, afterNodes = []) {
  for (const ch of [...parent.childNodes]) {
    if (ch !== anchorNode) ch.remove();
  }
  for (const n of beforeNodes) if (n) parent.insertBefore(n, anchorNode);
  for (const n of afterNodes) if (n) parent.append(n);
}

export function syncReviewPanel(panelInner, nextNodes, { contextKey = '' } = {}) {
  const clean = nextNodes.filter(Boolean);
  const nextCtx = String(contextKey || '');
  const prevCtx = panelInner.dataset?.syncCtx ?? '';
  const sameContext = !nextCtx || !prevCtx || prevCtx === nextCtx;
  if (panelInner.dataset) {
    if (nextCtx) panelInner.dataset.syncCtx = nextCtx;
    else delete panelInner.dataset.syncCtx;
  }

  const doc = typeof document !== 'undefined' ? document : null;
  const stageEl = panelInner.closest?.('.sp-stage-main') || doc?.scrollingElement || null;
  const savedStageTop = sameContext && stageEl ? stageEl.scrollTop : 0;
  const scrollSnap = new Map();
  if (sameContext) {
    for (const sel of SCROLL_SELECTORS) {
      const box = panelInner.querySelector?.(sel);
      if (box) scrollSnap.set(sel, [box.scrollTop, box.scrollLeft]);
    }
  }
  const openDetails = new Map();
  if (sameContext) {
    panelInner.querySelectorAll?.('details').forEach((d) => {
      const rendered = d.dataset?.renderedOpen;
      const overridden = rendered === undefined ? d.open : d.open !== (rendered === '1');
      if (overridden) openDetails.set(detailsKey(d), d.open);
    });
  }
  const techoSnap = new Map();
  if (sameContext) {
    panelInner.querySelectorAll?.('.sp-rev-techo-guess[data-techo-target]').forEach((g) => {
      const ed = g.querySelector('.sp-rev-techo-editor');
      const ta = g.querySelector('textarea.sp-rev-techo-textarea');
      if (ed && ta && (!ed.hidden || ta.value)) techoSnap.set(`${nextCtx}|${g.dataset.techoTarget}`, { open: !ed.hidden, value: ta.value });
    });
  }
  const focusDesc = sameContext && doc ? captureFocus(doc.activeElement, panelInner) : null;

  const oldSplit = sameContext ? panelInner.querySelector?.(':scope > .sp-rev-audio-split') : null;
  const splitIdx = clean.findIndex((n) => n?.classList?.contains?.('sp-rev-audio-split'));
  if (oldSplit && splitIdx >= 0) {
    const newSplit = clean[splitIdx];
    syncContainerAttrs(oldSplit, newSplit);
    replaceAroundAnchor(panelInner, oldSplit, clean.slice(0, splitIdx), clean.slice(splitIdx + 1));
    const oldLeft = oldSplit.querySelector(':scope > .sp-rev-critique-pane');
    const newLeft = newSplit.querySelector(':scope > .sp-rev-critique-pane');
    if (oldLeft && newLeft) {
      syncContainerAttrs(oldLeft, newLeft);
      preserveKeyedMedia(oldLeft, newLeft);
      const keptProbes = [...oldLeft.children].filter(isExplicitMediaProbe);
      for (const ch of [...oldLeft.childNodes]) {
        if (!keptProbes.includes(ch)) ch.remove();
      }
      const ref = keptProbes[0] || null;
      for (const n of [...newLeft.childNodes]) oldLeft.insertBefore(n, ref);
    }
    const oldRight = oldSplit.querySelector(':scope > .sp-rev-script-pane');
    const newRight = newSplit.querySelector(':scope > .sp-rev-script-pane');
    if (oldRight && newRight) {
      syncContainerAttrs(oldRight, newRight);
      const oldTx = oldRight.querySelector(':scope > .sp-rev-transcript');
      const newTx = newRight.querySelector(':scope > .sp-rev-transcript');
      if (oldTx && newTx) {
        const kids = [...newRight.childNodes];
        const txPos = kids.indexOf(newTx);
        replaceAroundAnchor(oldRight, oldTx, kids.slice(0, txPos), kids.slice(txPos + 1));
        syncContainerAttrs(oldTx, newTx);
        oldTx.replaceChildren(...newTx.childNodes);
      } else {
        oldRight.replaceChildren(...newRight.childNodes);
      }
    }
  } else {
    panelInner.replaceChildren(...clean);
  }

  panelInner.querySelectorAll?.('details').forEach((d) => {
    if (d.dataset) d.dataset.renderedOpen = d.open ? '1' : '0';
    if (sameContext) {
      const k = detailsKey(d);
      if (openDetails.has(k)) d.open = openDetails.get(k);
    }
  });
  if (sameContext) {
    panelInner.querySelectorAll?.('.sp-rev-techo-guess[data-techo-target]').forEach((g) => {
      const snap = techoSnap.get(`${nextCtx}|${g.dataset.techoTarget}`);
      if (!snap) return;
      const ed = g.querySelector('.sp-rev-techo-editor');
      const ta = g.querySelector('textarea.sp-rev-techo-textarea');
      const offBtn = g.querySelectorAll('.sp-rev-techo-fb-btn')[1];
      if (ed && snap.open) { ed.hidden = false; offBtn?.setAttribute('aria-expanded', 'true'); }
      if (ta && snap.value) ta.value = snap.value;
    });
    for (const [sel, [top, left]] of scrollSnap) {
      const box = panelInner.querySelector?.(sel);
      if (box) { box.scrollTop = top; box.scrollLeft = left; }
    }
    if (stageEl && stageEl.scrollTop !== savedStageTop) stageEl.scrollTop = savedStageTop;
  }
  if (focusDesc && doc && !panelInner.contains(doc.activeElement)) {
    const target = panelInner.querySelector?.(focusDesc.selector);
    if (target?.focus) {
      if (focusDesc.pointerFocus) target.dataset.pointerFocus = focusDesc.pointerFocus;
      target.focus({ preventScroll: true });
      if (focusDesc.selection && typeof target.setSelectionRange === 'function') {
        try { target.setSelectionRange(...focusDesc.selection); } catch { /* ignore */ }
      }
    }
  }
}
