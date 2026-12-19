// 空间浮层、焦点归还、LIFO 退栈、CJK IME 防误触与软键盘视口同步原语（overlay-primitives.js）
// 零第三方运行时依赖纯 ESM：提炼自 Radix FocusScope/DismissableLayer 与 Floating UI 碰撞管线不变量。

const IME_END_GRACE_MS = 40;
const KB_LAYOUT_SHRINK_THRESHOLD_PX = 140;
const KB_EDITABLE_SHRINK_THRESHOLD_PX = 100;
const KB_IOS_BASELINE_SHRINK_PX = 150;

// ---------- 1. CJK IME 防误触守卫 ----------

export function createImeTracker(target = null) {
  let composing = false;
  let lastEndAt = 0;
  const now = () => (typeof performance !== 'undefined' ? performance.now() : Date.now());
  const onStart = () => { composing = true; };
  const onEnd = () => { composing = false; lastEndAt = now(); };
  if (target?.addEventListener) {
    target.addEventListener('compositionstart', onStart, true);
    target.addEventListener('compositionend', onEnd, true);
  }
  return {
    isComposing: () => composing,
    isInGraceWindow: () => lastEndAt > 0 && now() - lastEndAt < IME_END_GRACE_MS,
    isActive: () => composing || (lastEndAt > 0 && now() - lastEndAt < IME_END_GRACE_MS),
    destroy() {
      if (target?.removeEventListener) {
        target.removeEventListener('compositionstart', onStart, true);
        target.removeEventListener('compositionend', onEnd, true);
      }
    },
  };
}

let globalImeTracker = null;
function ensureGlobalImeTracker() {
  if (globalImeTracker || typeof document === 'undefined' || typeof document.addEventListener !== 'function') return globalImeTracker;
  globalImeTracker = createImeTracker(document);
  return globalImeTracker;
}

export function isImeProtected(e, tracker = null) {
  const g = ensureGlobalImeTracker();
  if (!e) return Boolean(tracker?.isActive?.() || g?.isActive?.());
  return Boolean(
    e.isComposing
    || e.keyCode === 229
    || e.which === 229
    || tracker?.isActive?.()
    || g?.isActive?.(),
  );
}

/** 阻止原生 <dialog> 在输入法组字态及 Safari 40ms 保护窗内按 Esc 时被清空或误关闭。 */
export function guardDialogImeCancel(dlg, onSafeCancel = null, { imeTracker = null } = {}) {
  if (!dlg) return () => {};
  const ownTracker = imeTracker ? null : createImeTracker(dlg);
  const tracker = imeTracker || ownTracker;
  let lastImeEscAt = 0;
  const now = () => (typeof performance !== 'undefined' ? performance.now() : Date.now());
  const onKeyDown = (e) => {
    if (e.key === 'Escape' && isImeProtected(e, tracker)) {
      lastImeEscAt = now();
      e.preventDefault();
      e.stopImmediatePropagation();
    }
  };
  const onCancel = (e) => {
    if (isImeProtected(null, tracker) || (lastImeEscAt > 0 && now() - lastImeEscAt < 120)) {
      e.preventDefault();
      return;
    }
    if (onSafeCancel) onSafeCancel(e);
  };
  dlg.addEventListener('keydown', onKeyDown, true);
  dlg.addEventListener('cancel', onCancel);
  return () => {
    ownTracker?.destroy();
    dlg.removeEventListener('keydown', onKeyDown, true);
    dlg.removeEventListener('cancel', onCancel);
  };
}

// ---------- 2. VisualViewport 实时度量与移动端软键盘 CSS 变量同步 ----------

const vvListeners = new Set();
let vvInstalled = false;
let boundVisualViewport = null;
let baselineHeight = 0;
let baselineWidth = 0;

function isEditableElement(el) {
  if (!el || typeof el !== 'object') return false;
  if (el.isContentEditable) return true;
  const tag = String(el.tagName || '').toLowerCase();
  if (tag === 'textarea') return !el.disabled && !el.readOnly;
  if (tag !== 'input') return false;
  const type = String(el.type || 'text').toLowerCase();
  return !['button', 'checkbox', 'color', 'file', 'hidden', 'image', 'radio', 'range', 'reset', 'submit'].includes(type);
}

export function readVisualViewport() {
  if (typeof window === 'undefined') {
    return { left: 0, top: 0, width: 1440, height: 900, layoutWidth: 1440, layoutHeight: 900, keyboardInset: 0, kbOpen: false };
  }
  const layoutWidth = Math.round(window.innerWidth || document.documentElement?.clientWidth || 1440);
  const layoutHeight = Math.round(window.innerHeight || document.documentElement?.clientHeight || 900);
  const vv = window.visualViewport;
  const width = Math.round(vv?.width || layoutWidth);
  const height = Math.round(vv?.height || layoutHeight);
  const top = Math.max(0, Math.round(vv?.offsetTop || 0));
  const left = Math.max(0, Math.round(vv?.offsetLeft || 0));
  const editableFocused = typeof document !== 'undefined' && isEditableElement(document.activeElement);

  // Pinch zoom changes visual viewport CSS pixels without opening a keyboard.
  // Keep raw geometry for floating UI; compare only scale-normalized heights
  // for keyboard detection. Pinch panning is not a keyboard inset.
  const viewportScale = Number(vv?.scale);
  const zoomed = Number.isFinite(viewportScale) && viewportScale > 1.02;
  const keyboardViewportHeight = zoomed ? Math.round((vv?.height || height) * viewportScale) : height;
  const keyboardViewportTop = zoomed ? 0 : top;

  // 维护无键盘基线视口高：横竖屏切换（width 变化）重置；非编辑态或视口扩大时更新基线
  if (!baselineHeight || Math.abs(layoutWidth - baselineWidth) > 40) {
    baselineWidth = layoutWidth;
    baselineHeight = Math.max(layoutHeight, keyboardViewportHeight);
  } else if (!editableFocused && Math.abs(layoutHeight - keyboardViewportHeight) <= 40) {
    baselineHeight = Math.max(baselineHeight, layoutHeight, keyboardViewportHeight);
  } else if (keyboardViewportHeight > baselineHeight) {
    baselineHeight = keyboardViewportHeight;
  }

  // 模式 A：布局视口未收缩（Android/桌面/模拟），visualViewport.height 显著小于 innerHeight
  const layoutShrink = Math.max(0, layoutHeight - keyboardViewportHeight);
  const keyboardInset = Math.max(0, layoutHeight - keyboardViewportHeight - keyboardViewportTop);
  const modeAOpen = layoutShrink > KB_LAYOUT_SHRINK_THRESHOLD_PX
    || (editableFocused && layoutShrink > KB_EDITABLE_SHRINK_THRESHOLD_PX);

  // 模式 B：iOS Safari / PWA 上 innerHeight 与 visualViewport.height 同步收缩，依赖基线高 + 编辑态聚焦判定
  const baselineShrink = Math.max(0, baselineHeight - keyboardViewportHeight);
  const modeBOpen = editableFocused && baselineShrink > KB_IOS_BASELINE_SHRINK_PX;

  const kbOpen = modeAOpen || modeBOpen;
  return {
    left,
    top,
    width,
    height,
    layoutWidth,
    layoutHeight,
    keyboardInset: modeAOpen ? keyboardInset : 0,
    kbOpen,
  };
}

export function syncVisualViewportVars() {
  if (typeof document === 'undefined') return readVisualViewport();
  const vv = readVisualViewport();
  const root = document.documentElement;
  if (root?.style?.setProperty) {
    root.style.setProperty('--hk-vv-height', `${vv.height}px`);
    root.style.setProperty('--hk-vv-top', `${vv.top}px`);
    root.style.setProperty('--hk-kb-inset', `${vv.keyboardInset}px`);
    if (root.dataset) {
      if (vv.kbOpen) root.dataset.hkKbOpen = '1';
      else delete root.dataset.hkKbOpen;
    }
  }
  for (const fn of vvListeners) {
    try { fn(vv); } catch { /* ignore */ }
  }
  return vv;
}

function bindCurrentVisualViewport(handler) {
  if (typeof window === 'undefined') return;
  const cur = window.visualViewport || null;
  if (boundVisualViewport === cur) return;
  if (boundVisualViewport?.removeEventListener) {
    boundVisualViewport.removeEventListener('resize', handler);
    boundVisualViewport.removeEventListener('scroll', handler);
  }
  boundVisualViewport = cur;
  if (cur?.addEventListener) {
    cur.addEventListener('resize', handler);
    cur.addEventListener('scroll', handler);
  }
}

function onViewportEvent() {
  bindCurrentVisualViewport(onViewportEvent);
  syncVisualViewportVars();
}

export function ensureVisualViewportSync() {
  if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
  if (vvInstalled) {
    bindCurrentVisualViewport(onViewportEvent);
    syncVisualViewportVars();
    return;
  }
  vvInstalled = true;
  window.addEventListener('resize', onViewportEvent);
  window.addEventListener('orientationchange', onViewportEvent);
  if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
    document.addEventListener('focusin', onViewportEvent, true);
    document.addEventListener('focusout', onViewportEvent, true);
  }
  bindCurrentVisualViewport(onViewportEvent);
  syncVisualViewportVars();
}

export function subscribeVisualViewport(fn) {
  ensureVisualViewportSync();
  vvListeners.add(fn);
  return () => { vvListeners.delete(fn); };
}

// ---------- 3. 安全焦点归还与防 relatedTarget===null / 重入死循环守卫 ----------

const TABBABLE_SELECTOR = [
  'button:not([disabled])',
  'a[href]',
  'input:not([disabled]):not([type="hidden"])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
].join(', ');

export function isElementFocusable(el) {
  if (!el || typeof el.focus !== 'function' || !el.isConnected) return false;
  if (el.disabled || el.hidden || el.inert) return false;
  if (el.closest?.('[hidden], [inert], [aria-hidden="true"]')) return false;
  if (typeof el.getClientRects === 'function' && el.getClientRects().length === 0) return false;
  return true;
}

export function getTabbableElements(container) {
  if (!container?.querySelectorAll) return [];
  return [...container.querySelectorAll(TABBABLE_SELECTOR)].filter((el) => isElementFocusable(el));
}

function focusTempFallback(stage) {
  if (!stage?.isConnected || typeof stage.focus !== 'function') return false;
  const hadTabindex = stage.hasAttribute('tabindex');
  if (!hadTabindex) {
    stage.setAttribute('tabindex', '-1');
    stage.dataset.hkTempTabindex = '1';
    stage.addEventListener('blur', () => {
      if (stage.dataset.hkTempTabindex === '1') {
        delete stage.dataset.hkTempTabindex;
        stage.removeAttribute('tabindex');
      }
    }, { once: true });
  }
  try {
    stage.focus({ preventScroll: true });
    return document.activeElement === stage;
  } catch {
    return false;
  }
}

export function captureFocusReturn({ fallbackEl = null, savedEl = undefined } = {}) {
  const prev = savedEl !== undefined ? savedEl : (typeof document !== 'undefined' ? document.activeElement : null);
  const saved = prev && prev !== document.body && prev !== document.documentElement ? prev : null;

  function applyRestore({ closedContainer = null } = {}) {
    if (typeof document === 'undefined') return false;
    const topAfter = getTopDismissableLayer();
    // 若已有新弹层在顶层且焦点已落入其中，绝不把焦点从新层拉走
    const cur = document.activeElement;
    const curInClosed = Boolean(closedContainer && closedContainer.contains(cur));
    if (topAfter?.element && topAfter.element !== closedContainer && !curInClosed && topAfter.element.contains(cur) && isElementFocusable(cur)) {
      return false;
    }
    const invalidActive = !cur
      || cur === document.body
      || cur === document.documentElement
      || curInClosed
      || !isElementFocusable(cur);
    if (!invalidActive) return false;

    const candidates = [saved, fallbackEl];
    if (topAfter?.element && topAfter.element !== closedContainer) {
      candidates.push(...getTabbableElements(topAfter.element), topAfter.element);
    }
    const topBtn = document.querySelector('.sp-topbar button');
    if (topBtn) candidates.push(topBtn);

    for (const target of candidates) {
      if (!target || (closedContainer && closedContainer.contains(target))) continue;
      if (isElementFocusable(target)) {
        try {
          target.focus({ preventScroll: true });
          if (document.activeElement === target) return true;
        } catch { /* next */ }
      }
    }
    const stage = document.getElementById('sp-stage-main') || document.querySelector('.hk-space-root');
    if (stage && (!closedContainer || !closedContainer.contains(stage))) {
      return focusTempFallback(stage);
    }
    return false;
  }

  function restoreFocus({ closedContainer = null, postCloseGuard = false } = {}) {
    const ok = applyRestore({ closedContainer });
    if (postCloseGuard && typeof queueMicrotask === 'function') {
      const topAtClose = getTopDismissableLayer();
      queueMicrotask(() => {
        // 仅当原生 <dialog> 在 close 之后又把焦点盖回 BODY/失活节点，且期间未打开新层时兜底修正
        if (getTopDismissableLayer() !== topAtClose) return;
        applyRestore({ closedContainer });
      });
    }
    return ok;
  }

  restoreFocus.savedElement = saved;
  return restoreFocus;
}

/** 模态浮层的 Tab 循环与失焦守卫：严格跳过 relatedTarget===null，并加同步重入保护。 */
export function attachFocusTrapGuard(container, { loop = true, imeTracker = null } = {}) {
  if (!container || typeof document === 'undefined') return () => {};
  const ownTracker = imeTracker ? null : createImeTracker(container);
  const tracker = imeTracker || ownTracker;
  let lastInside = null;
  let refocusing = false;

  const onFocusIn = (e) => {
    if (container.contains(e.target)) lastInside = e.target;
  };
  const onFocusOut = (e) => {
    if (refocusing) return;
    // Radix FocusScope 核心不变量：relatedTarget === null 表示切窗或节点卸载，严禁强抢焦点（防 Chrome 100% CPU 死循环）
    if (e.relatedTarget === null) return;
    if (!container.isConnected || container.inert) return;
    if (container.tagName === 'DIALOG' && !container.open) return;
    if (getTopDismissableLayer()?.element !== container) return;
    if (!container.contains(e.relatedTarget)) {
      const target = isElementFocusable(lastInside) && container.contains(lastInside)
        ? lastInside
        : getTabbableElements(container)[0];
      if (!target) return;
      refocusing = true;
      try { target.focus({ preventScroll: true }); } finally { refocusing = false; }
    }
  };
  const onKeyDown = (e) => {
    if (!loop || e.key !== 'Tab' || e.altKey || e.ctrlKey || e.metaKey) return;
    if (isImeProtected(e, tracker)) return;
    const items = getTabbableElements(container);
    if (!items.length) {
      e.preventDefault();
      return;
    }
    const first = items[0];
    const last = items[items.length - 1];
    if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus({ preventScroll: true });
    } else if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus({ preventScroll: true });
    }
  };

  container.addEventListener('focusin', onFocusIn);
  container.addEventListener('focusout', onFocusOut);
  container.addEventListener('keydown', onKeyDown);
  return () => {
    ownTracker?.destroy();
    container.removeEventListener('focusin', onFocusIn);
    container.removeEventListener('focusout', onFocusOut);
    container.removeEventListener('keydown', onKeyDown);
  };
}

// ---------- 4. LIFO 浮层栈与栈顶 Escape 治理 ----------

const layerStack = [];
let stackInstalled = false;
let layerSeq = 0;

function isLayerAlive(entry) {
  const node = entry?.element;
  if (!node) return true;
  if (!node.isConnected || node.inert) return false;
  if (node.tagName === 'DIALOG' && !node.open) return false;
  return true;
}

function pruneLayerStack() {
  for (let i = layerStack.length - 1; i >= 0; i -= 1) {
    if (!isLayerAlive(layerStack[i])) {
      layerStack[i]._ownImeTracker?.destroy();
      layerStack.splice(i, 1);
    }
  }
}

export function getTopDismissableLayer() {
  pruneLayerStack();
  return layerStack.length ? layerStack[layerStack.length - 1] : null;
}

export function getDismissableLayerCount() {
  pruneLayerStack();
  return layerStack.length;
}

export function dismissTopLayer(e = null) {
  const top = getTopDismissableLayer();
  if (!top) return false;
  if (top.canDismiss && !top.canDismiss(e)) return false;
  if (top.onEscape) {
    const handled = top.onEscape(e);
    if (handled === true) return true;
    if (handled === 'pass') return false;
  }
  top.onDismiss?.(e);
  return true;
}

function onStackKeyDown(e) {
  if (e.key !== 'Escape' || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return;
  if (typeof document !== 'undefined') {
    if (document.querySelector('.sp-hk-chord.is-capturing')) return;
    if (e.target?.closest?.('.ui-combo[data-open]')) return;
  }
  const top = getTopDismissableLayer();
  if (!top) return;
  // 命中 IME 组字态或 Safari compositionend 40ms 保护窗：主动阻止清空 search 输入框与误关浮层
  if (isImeProtected(e, top.imeTracker)) {
    e.preventDefault();
    e.stopImmediatePropagation();
    return;
  }
  if (top.canDismiss && !top.canDismiss(e)) return;
  if (top.onEscape) {
    const handled = top.onEscape(e);
    if (handled === true) {
      e.preventDefault();
      e.stopImmediatePropagation();
      return;
    }
    if (handled === 'pass') return;
  }
  e.preventDefault();
  e.stopImmediatePropagation();
  top.onDismiss?.(e);
}

function ensureStackListener() {
  if (stackInstalled || typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
  stackInstalled = true;
  ensureGlobalImeTracker();
  window.addEventListener('keydown', onStackKeyDown, true);
}

export function registerDismissableLayer({ element = null, onDismiss, onEscape = null, canDismiss = null, imeTracker = null } = {}) {
  ensureStackListener();
  ensureVisualViewportSync();
  const ownImeTracker = imeTracker || !element ? null : createImeTracker(element);
  const entry = {
    id: ++layerSeq,
    element,
    onDismiss,
    onEscape,
    canDismiss,
    imeTracker: imeTracker || ownImeTracker,
    _ownImeTracker: ownImeTracker,
  };
  layerStack.push(entry);
  return () => {
    ownImeTracker?.destroy();
    const idx = layerStack.indexOf(entry);
    if (idx !== -1) layerStack.splice(idx, 1);
  };
}

// ---------- 5. 同步固定浮层碰撞几何管线（offset → flip → shift → size + 裁剪祖先） ----------

export function isAnchorClippedByAncestor(anchorEl) {
  if (!anchorEl || typeof getComputedStyle !== 'function' || !(anchorEl instanceof Element)) return false;
  const ar = anchorEl.getBoundingClientRect();
  if (ar.width === 0 && ar.height === 0) return false;
  let cur = anchorEl.parentElement;
  while (cur && cur !== document.body && cur !== document.documentElement) {
    const cs = getComputedStyle(cur);
    const ox = cs.overflowX;
    const oy = cs.overflowY;
    if (/hidden|clip|scroll|auto/.test(ox) || /hidden|clip|scroll|auto/.test(oy)) {
      const cr = cur.getBoundingClientRect();
      if (ar.bottom <= cr.top + 1 || ar.top >= cr.bottom - 1 || ar.right <= cr.left + 1 || ar.left >= cr.right - 1) {
        return true;
      }
    }
    cur = cur.parentElement;
  }
  return false;
}

export function getFixedContainingBlockOffset(popEl) {
  if (!popEl || typeof getComputedStyle !== 'function' || !(popEl instanceof Element)) return { x: 0, y: 0 };
  let cur = popEl.parentElement;
  while (cur && cur !== document.body && cur !== document.documentElement) {
    const cs = getComputedStyle(cur);
    if (
      cur.tagName === 'DIALOG'
      || cs.transform !== 'none'
      || cs.filter !== 'none'
      || cs.perspective !== 'none'
      || /paint|layout|strict|content/.test(cs.contain || '')
    ) {
      const r = cur.getBoundingClientRect();
      return { x: Math.round(r.left), y: Math.round(r.top) };
    }
    cur = cur.parentElement;
  }
  return { x: 0, y: 0 };
}

export function computeFixedPopoverPosition({
  anchorRect,
  hostRect = null,
  popWidth = 240,
  popHeight = 200,
  preferredSide = 'top',
  align = 'end',
  centerX = false,
  offset = 8,
  edgePad = 8,
  minTop = 0,
  maxHeight = 640,
  fillHeight = false,
  viewport = null,
  containingBlockOffset = null,
} = {}) {
  const vv = viewport || readVisualViewport();
  const safeLeft = vv.left + edgePad;
  const safeRight = vv.left + vv.width - edgePad;
  const safeTop = Math.max(vv.top + edgePad, vv.top + minTop);
  const safeBottom = vv.top + vv.height - edgePad;
  const maxAvailW = Math.max(120, Math.floor(safeRight - safeLeft));
  const width = Math.min(Math.max(1, Math.round(popWidth)), maxAvailW);

  // 统一坐标基准：将相对视觉视口的矩形平移叠加 vv.left / vv.top 后再与安全区做碰撞计算
  const shiftRect = (r) => ({
    left: r.left + vv.left,
    right: r.right + vv.left,
    top: r.top + vv.top,
    bottom: r.bottom + vv.top,
    width: r.width ?? (r.right - r.left),
    height: r.height ?? (r.bottom - r.top),
  });
  const ar = anchorRect
    ? shiftRect(anchorRect)
    : { left: safeLeft, right: safeLeft, top: safeBottom, bottom: safeBottom, width: 0, height: 0 };
  const hr = hostRect ? shiftRect(hostRect) : ar;

  // 若软键盘把宿主顶出可视区下方，参照底沿自动贴紧软键盘上沿，确保浮层露在键盘上方
  const refTop = Math.min(hr.top, safeBottom);
  const refBottom = Math.min(Math.max(ar.bottom, safeTop), safeBottom);

  const spaceAbove = Math.max(0, Math.floor(refTop - offset - safeTop));
  const spaceBelow = Math.max(0, Math.floor(safeBottom - (refBottom + offset)));

  let side = preferredSide;
  if (fillHeight) {
    side = 'top';
  } else if (preferredSide === 'top') {
    if (spaceAbove < Math.min(popHeight, 180) && spaceBelow > spaceAbove) side = 'bottom';
  } else if (spaceBelow < Math.min(popHeight, 180) && spaceAbove > spaceBelow) {
    side = 'top';
  }

  const sideSpace = side === 'top' ? spaceAbove : spaceBelow;
  const totalSafeH = Math.max(80, Math.floor(safeBottom - safeTop));
  let availHeight = Math.min(maxHeight, sideSpace > 0 ? sideSpace : totalSafeH);
  if (fillHeight) {
    availHeight = Math.max(0, Math.min(totalSafeH, spaceAbove > 0 ? spaceAbove : totalSafeH));
  }
  const effectiveH = fillHeight ? availHeight : Math.min(Math.round(popHeight || availHeight), availHeight);

  let top;
  if (fillHeight) {
    top = safeTop;
  } else if (side === 'top') {
    top = Math.max(safeTop, Math.round(refTop - offset - effectiveH));
  } else {
    top = Math.max(safeTop, Math.min(safeBottom - effectiveH, Math.round(refBottom + offset)));
  }

  let left;
  if (centerX || align === 'center') {
    left = Math.round(vv.left + (vv.width - width) / 2);
  } else if (align === 'start') {
    left = Math.round(hr.left);
  } else {
    left = Math.round(ar.right - width);
  }
  left = Math.max(safeLeft, Math.min(Math.max(safeLeft, safeRight - width), left));

  const cb = containingBlockOffset || { x: 0, y: 0 };
  const originX = centerX || align === 'center' ? 'center' : (align === 'start' ? 'left' : 'right');
  const originY = side === 'top' ? 'bottom' : 'top';

  return {
    left: Math.round(left - cb.x),
    top: Math.round(top - cb.y),
    width,
    maxHeight: Math.max(0, Math.floor(availHeight)),
    side,
    transformOrigin: `${originX} ${originY}`,
  };
}

/** 0ms 同步首帧定位 + 双向 ResizeObserver（anchor + popEl 统一 rAF 单帧防 loop）/ scroll / visualViewport 跟随。 */
export function watchFixedPopover(popEl, anchorEl, updateFn) {
  if (typeof window === 'undefined' || typeof window.addEventListener !== 'function' || !popEl || typeof updateFn !== 'function') {
    return () => {};
  }
  let rafId = 0;
  let stopped = false;
  let inUpdate = false;
  const runUpdate = () => {
    if (stopped || inUpdate || !popEl.isConnected) return;
    inUpdate = true;
    try { updateFn(); } finally { inUpdate = false; }
  };
  const schedule = () => {
    if (stopped || rafId || inUpdate) return;
    rafId = requestAnimationFrame(() => {
      rafId = 0;
      runUpdate();
    });
  };
  const onScroll = (e) => {
    if (e.target && popEl.contains(e.target)) return;
    schedule();
  };
  runUpdate();
  const unsubVv = subscribeVisualViewport(schedule);
  window.addEventListener('scroll', onScroll, true);
  let ro = null;
  if (typeof ResizeObserver === 'function') {
    ro = new ResizeObserver(schedule);
    if (anchorEl instanceof Element) ro.observe(anchorEl);
    if (popEl instanceof Element) ro.observe(popEl);
  }
  return () => {
    stopped = true;
    if (rafId) cancelAnimationFrame(rafId);
    unsubVv();
    window.removeEventListener('scroll', onScroll, true);
    ro?.disconnect();
  };
}

// 模块求值即注册捕获监听与视口同步，确保严格早于 space-shell.js 挂载
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  ensureStackListener();
  ensureVisualViewportSync();
}
