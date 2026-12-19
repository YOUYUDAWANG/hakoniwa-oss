// 箱庭 · 工坊浮层弹窗 / 宽幅响应式抽屉控制器（workshop-overlay.js）
// 对齐年轮 ref / ref 与 user-taste：
// - 从聊天消息、选择卡、任务条或侧栏点开工坊时，盖在当前页面之上承载复用后的 t3Instance，不切走原聊天、不丢滚动与草稿；
// - 支持异步取消（CSS/模块加载中 ESC/切页立即失效且零副作用）、焦点隔离与 Tab 循环、防框选误触遮罩关闭、全页展开同步当前会话。

import { el } from '../lib.js';
import { spIcon } from './space-icons.js';

const FOCUSABLE_SEL = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

export function closeTopWorkshopArtifacts() {
  const topArtifacts = [...document.querySelectorAll('.sp-wa[role="dialog"]')].at(-1);
  if (!topArtifacts) return false;
  if (typeof topArtifacts.__hkCloseArtifacts === 'function') topArtifacts.__hkCloseArtifacts();
  else topArtifacts.querySelector('.sp-wa-btn:last-of-type')?.click();
  return true;
}

export function createWorkshopOverlay({
  host,
  prepareCss = null,
  loadModule,
  mountInstance,
  getCurrentTarget = null,
  getBackgroundEls = null,
  getReturnLabel = () => '',
  onOpenChange = null,
  onExpandFullPage = null,
  onCloseConceal = null,
  onLoadError = null,
} = {}) {
  let open = false;
  let opening = false;
  let openToken = 0;
  let disposed = false;
  let currentNode = null;
  let currentTarget = null;
  let previouslyFocused = null;
  let backdropPointerDown = false;
  let themeObserver = null;
  let deskObserver = null;
  const inertSaved = new Map();

  const sourceChip = el('span', { class: 'sp-ws-overlay-source', hidden: true });
  const expandBtn = el('button', {
    type: 'button',
    class: 'sp-ws-overlay-btn is-quiet',
    title: '在整页打开工坊',
    'aria-label': '在整页打开工坊',
    onclick: () => {
      const live = typeof getCurrentTarget === 'function' ? getCurrentTarget() : null;
      const target = live && (live.threadId || live.envId || live.overview || live.mode)
        ? { ...live }
        : (currentTarget ? { ...currentTarget } : {});
      close({ restoreFocus: false, conceal: false });
      onExpandFullPage?.(target);
    },
  }, spIcon('arrowUpRight'), el('span', { class: 'sp-ws-overlay-btn-label' }, '全页'));

  const closeBtn = el('button', {
    type: 'button',
    class: 'sp-ws-overlay-btn is-close',
    title: '关闭工坊浮层（Esc）',
    'aria-label': '关闭工坊浮层',
    onclick: () => close(),
  }, el('kbd', { class: 'sp-ws-overlay-kbd' }, 'Esc'), spIcon('close'));

  const headerEl = el('header', { class: 'sp-ws-overlay-bar' },
    el('div', { class: 'sp-ws-overlay-title-group' },
      spIcon('code'),
      el('span', { class: 'sp-ws-overlay-title' }, '工坊'),
      sourceChip,
    ),
    el('div', { class: 'sp-ws-overlay-actions' }, expandBtn, closeBtn),
  );

  const loadingEl = el('div', { class: 'sp-ws-overlay-loading', role: 'status' }, '正在打开工坊…');
  const bodyEl = el('div', { class: 'sp-ws-overlay-body' });

  const panelEl = el('div', {
    class: 'sp-ws-overlay-panel',
    role: 'dialog',
    'aria-modal': 'true',
    'aria-label': '工坊',
    tabindex: '-1',
  }, headerEl, bodyEl);

  const backdropEl = el('div', {
    class: 'sp-ws-overlay-backdrop',
    'aria-hidden': 'true',
  });

  const root = el('div', {
    class: 'sp-ws-overlay',
    hidden: true,
    'data-open': 'false',
  }, backdropEl, panelEl);

  root.addEventListener('pointerdown', (e) => {
    backdropPointerDown = (e.target === backdropEl || e.target === root) && e.button === 0;
  });
  root.addEventListener('click', (e) => {
    const ok = backdropPointerDown && (e.target === backdropEl || e.target === root);
    backdropPointerDown = false;
    if (ok) close();
  });

  function resolveTheme() {
    const desk = bodyEl.querySelector('.wk-desk');
    if (desk) return desk.classList.contains('is-dark') ? 'dark' : 'light';
    if (host?.hasAttribute?.('data-light-stage')) return 'light';
    if (typeof document !== 'undefined' && document.documentElement?.dataset?.spaceAppearance === 'light') return 'light';
    return 'dark';
  }

  function syncTheme() {
    const theme = resolveTheme();
    root.dataset.theme = theme;
    panelEl.dataset.theme = theme;
  }

  function setBackgroundInert(on) {
    if (on) {
      const list = typeof getBackgroundEls === 'function' ? (getBackgroundEls() || []) : [];
      for (const node of list) {
        if (!node || node === root || root.contains(node) || inertSaved.has(node)) continue;
        inertSaved.set(node, { inert: Boolean(node.inert), ariaHidden: node.getAttribute('aria-hidden') });
        node.inert = true;
        node.setAttribute('aria-hidden', 'true');
      }
      return;
    }
    for (const [node, prev] of inertSaved) {
      try {
        node.inert = prev.inert;
        if (prev.ariaHidden == null) node.removeAttribute('aria-hidden');
        else node.setAttribute('aria-hidden', prev.ariaHidden);
      } catch { /* ignore */ }
    }
    inertSaved.clear();
  }

  function bindDeskObserver() {
    deskObserver?.disconnect();
    deskObserver = null;
    if (typeof MutationObserver !== 'function') return;
    const desk = bodyEl.querySelector('.wk-desk');
    if (!desk) return;
    deskObserver = new MutationObserver(() => syncTheme());
    deskObserver.observe(desk, { attributes: true, attributeFilter: ['class'] });
  }

  function ensureMounted() {
    if (!root.isConnected && host) {
      host.append(root);
      if (!themeObserver && typeof MutationObserver === 'function') {
        themeObserver = new MutationObserver(() => {
          if (open) syncTheme();
        });
        themeObserver.observe(host, { attributes: true, attributeFilter: ['data-light-stage', 'data-appearance'] });
      }
    }
  }

  function updateSourceLabel(rawLabel) {
    const label = String(rawLabel || '').trim();
    sourceChip.textContent = label ? `来自${label}` : '';
    sourceChip.hidden = !label;
  }

  function restoreElementFocus(target) {
    if (!target || typeof target.focus !== 'function' || target.isConnected === false) return;
    try {
      target.focus({ preventScroll: true });
    } catch { /* ignore */ }
  }

  function trapFocusTab(e) {
    if (e.key !== 'Tab' || e.metaKey || e.ctrlKey || e.altKey) return false;
    if (document.querySelector('dialog[open], .sp-wa[role="dialog"]')) return false;
    if (document.activeElement?.closest?.('.sp-omni-dock')) return false;
    const items = [...panelEl.querySelectorAll(FOCUSABLE_SEL)].filter((n) => (
      !n.closest('[hidden], [inert], .is-parked') && n.offsetParent !== null
    ));
    if (!items.length) {
      e.preventDefault();
      panelEl.focus({ preventScroll: true });
      return true;
    }
    const first = items[0];
    const last = items[items.length - 1];
    const active = document.activeElement;
    if (!panelEl.contains(active)) {
      e.preventDefault();
      (e.shiftKey ? last : first).focus({ preventScroll: true });
      return true;
    }
    if (e.shiftKey && (active === first || active === panelEl)) {
      e.preventDefault();
      last.focus({ preventScroll: true });
      return true;
    }
    if (!e.shiftKey && active === last) {
      e.preventDefault();
      first.focus({ preventScroll: true });
      return true;
    }
    return false;
  }

  function attachWorkshopNode(node) {
    if (!node) return;
    currentNode = node;
    node.classList.remove('is-parked');
    node.inert = false;
    node.setAttribute('aria-hidden', 'false');
    if (node.parentNode !== bodyEl) {
      bodyEl.replaceChildren(node);
    } else if (loadingEl.parentNode === bodyEl) {
      loadingEl.remove();
    }
    bindDeskObserver();
    syncTheme();
  }

  async function openOverlay(extra = {}) {
    if (disposed) return false;
    ensureMounted();
    const myToken = ++openToken;
    const tid = String(extra.threadId || extra.thread || '').trim();
    const eid = String(extra.envId || extra.env || '').trim();
    const proj = String(extra.project || '').trim();
    currentTarget = {
      threadId: tid,
      envId: eid,
      project: proj,
      mode: String(extra.mode || '').trim(),
      ...(extra.overview || (!tid && !proj) ? { overview: true } : {}),
      ...(extra.assistant ? { assistant: extra.assistant } : {}),
    };

    const wasActive = open || opening;
    if (!wasActive) {
      previouslyFocused = typeof document !== 'undefined' ? document.activeElement : null;
      opening = true;
    }

    try {
      if (!open) {
        if (typeof prepareCss === 'function') {
          await prepareCss();
          if (disposed || !opening || myToken !== openToken) return false;
        }
        opening = false;
        open = true;
        updateSourceLabel(getReturnLabel?.() || '');
        host?.classList?.add('is-workshop-overlay-open');
        setBackgroundInert(true);
        root.hidden = false;
        syncTheme();
        if (!currentNode || currentNode.parentNode !== bodyEl) {
          bodyEl.replaceChildren(loadingEl);
        }
        if (typeof requestAnimationFrame === 'function') {
          requestAnimationFrame(() => {
            if (open && myToken === openToken) root.dataset.open = 'true';
          });
        } else {
          root.dataset.open = 'true';
        }
        onOpenChange?.(true);
        try {
          panelEl.focus({ preventScroll: true });
        } catch { /* ignore */ }
      } else {
        opening = false;
        root.dataset.open = 'true';
        syncTheme();
      }

      const mod = await loadModule?.();
      if (disposed || !open || myToken !== openToken || !mod) return false;
      const node = mountInstance?.(mod, currentTarget);
      if (disposed || !open || myToken !== openToken) return false;
      if (node) attachWorkshopNode(node);
      return true;
    } catch (err) {
      if (!disposed && (open || opening) && myToken === openToken) {
        close({ restoreFocus: true, conceal: false });
        onLoadError?.(err);
      }
      return false;
    }
  }

  function close({ restoreFocus = true, conceal = true } = {}) {
    if (!open && !opening) return false;
    const wasOpen = open;
    openToken += 1;
    opening = false;
    open = false;
    backdropPointerDown = false;
    deskObserver?.disconnect();
    deskObserver = null;
    root.dataset.open = 'false';
    root.hidden = true;
    host?.classList?.remove('is-workshop-overlay-open');
    setBackgroundInert(false);
    if (wasOpen && currentNode && currentNode.parentNode === bodyEl) {
      if (document.activeElement && (document.activeElement === root || root.contains(document.activeElement))) {
        try { document.activeElement.blur?.(); } catch { /* ignore */ }
      }
      currentNode.classList.add('is-parked');
      currentNode.inert = true;
      currentNode.setAttribute('aria-hidden', 'true');
    }
    if (wasOpen && conceal) onCloseConceal?.();
    if (wasOpen) onOpenChange?.(false);
    const focusBack = previouslyFocused;
    previouslyFocused = null;
    if (restoreFocus) restoreElementFocus(focusBack);
    return true;
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    close({ restoreFocus: false, conceal: false });
    themeObserver?.disconnect();
    themeObserver = null;
    deskObserver?.disconnect();
    deskObserver = null;
    root.remove();
  }

  function handleKeyDown(e, {
    handleBackKey,
    keysShouldYieldToTyping,
    getChatChord,
    eventMatchesChord,
    onQuoteOrChat,
  } = {}) {
    if (!open && !opening) return false;
    if (handleBackKey?.(e)) return true;
    if (open && trapFocusTab(e)) return true;
    if (!open) return false;
    const typing = Boolean(keysShouldYieldToTyping?.(e));
    const chord = getChatChord?.();
    if (chord && (!typing || chord.startsWith('mod+')) && eventMatchesChord?.(e, chord)) {
      e.preventDefault();
      e.stopImmediatePropagation();
      onQuoteOrChat?.(e);
    }
    return true;
  }

  return {
    root,
    panelEl,
    bodyEl,
    open: openOverlay,
    close,
    isOpen: () => open,
    isActive: () => open || opening,
    handleKeyDown,
    syncTheme,
    getTarget: () => (currentTarget ? { ...currentTarget } : null),
    dispose,
  };
}
