// 全站指针 / 键盘焦点模态追踪与切页焦点落位（focus-modality.js）
// - 仅在单元素上标记 data-pointer-focus="1"（严禁改写 <html> 属性触发全树样式重算）
// - 指针操作仅抑制非 :focus-visible 的多余焦点框；键盘 Tab / 读屏 / 输入框 / 高对比模式焦点环完整保留
// - 切页时经双帧 rAF（等待 View Transition / DOM 换页落地）在焦点落空时平滑落位到 #sp-stage-main

let installed = false;
let modality = 'pointer';
let lastMarked = null;

const KEYBOARD_NAV_KEYS = new Set([
  'Tab', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Home', 'End', 'PageUp', 'PageDown',
]);

function clearMarked() {
  if (lastMarked) {
    try { delete lastMarked.dataset.pointerFocus; } catch { /* ignore */ }
    lastMarked = null;
  }
}

export function installFocusModality() {
  if (installed || typeof window === 'undefined' || typeof document === 'undefined') return;
  installed = true;
  modality = 'pointer';

  const onPointer = () => { modality = 'pointer'; };
  const onKeyDown = (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (KEYBOARD_NAV_KEYS.has(e.key)) {
      modality = 'keyboard';
      clearMarked();
    }
  };
  const onFocusIn = (e) => {
    clearMarked();
    const target = e.target;
    if (modality === 'pointer' && target instanceof HTMLElement) {
      target.dataset.pointerFocus = '1';
      lastMarked = target;
    }
  };
  const onFocusOut = () => clearMarked();

  window.addEventListener('pointerdown', onPointer, { capture: true, passive: true });
  window.addEventListener('mousedown', onPointer, { capture: true, passive: true });
  window.addEventListener('touchstart', onPointer, { capture: true, passive: true });
  window.addEventListener('keydown', onKeyDown, { capture: true, passive: true });
  document.addEventListener('focusin', onFocusIn, { capture: true });
  document.addEventListener('focusout', onFocusOut, { capture: true });
}

export function restoreStageFocus(spaceRoot) {
  if (typeof document === 'undefined') return;
  const ae = document.activeElement;
  const orphaned = !ae || ae === document.body || ae === document.documentElement || !ae.isConnected;
  if (!orphaned) return;
  const stage = spaceRoot?.querySelector?.('#sp-stage-main') || document.getElementById('sp-stage-main');
  if (!stage || typeof stage.focus !== 'function') return;
  try {
    stage.focus({ preventScroll: true });
  } catch { /* ignore */ }
}

export function scheduleStageFocus(spaceRoot) {
  if (typeof requestAnimationFrame === 'function') {
    requestAnimationFrame(() => requestAnimationFrame(() => restoreStageFocus(spaceRoot)));
  } else {
    queueMicrotask(() => restoreStageFocus(spaceRoot));
  }
}
