// 箱庭新空间 · 外观模式单一真源（space-appearance.js）
// - 存储键：hk.space.appearance（'dark' 画境深色 | 'light' 现代浅色 | 'auto' 跟随系统；默认 'dark' 保持原画境体验）
// - 顶栏太阳/月亮按钮走 toggleSpaceAppearance() 两档直切；设置 → 通用可切三档（含跟随系统）
// - 同步更新 html[data-space-appearance]、html[data-theme]（供共享组件 tokens.css 自适应）及内嵌工坊 T3 外观

import { installFocusModality, scheduleStageFocus } from './focus-modality.js';

export const APPEARANCE_STORAGE_KEY = 'hk.space.appearance';
export const APPEARANCE_PREFS = ['dark', 'light', 'auto'];

const darkMql = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
  ? window.matchMedia('(prefers-color-scheme: dark)')
  : null;

let listenerInstalled = false;

export function normalizeAppearancePref(raw) {
  return APPEARANCE_PREFS.includes(raw) ? raw : 'dark';
}

export function getSpaceAppearancePref() {
  try {
    const raw = localStorage.getItem(APPEARANCE_STORAGE_KEY);
    return normalizeAppearancePref(raw);
  } catch {
    return 'dark';
  }
}

export function resolveSpaceAppearance(pref = getSpaceAppearancePref()) {
  const clean = normalizeAppearancePref(pref);
  if (clean === 'light') return 'light';
  if (clean === 'dark') return 'dark';
  return darkMql && !darkMql.matches ? 'light' : 'dark';
}

export function getResolvedSpaceAppearance() {
  return resolveSpaceAppearance(getSpaceAppearancePref());
}

/** 同步工坊外观偏好键（已退役旧 /t3-app/ iframe 跨窗通知） */
export function syncT3Appearance(resolved = getResolvedSpaceAppearance()) {
  const mode = resolved === 'light' ? 'light' : 'dark';
  try {
    localStorage.setItem('t3code:theme-follow-system', 'false');
    localStorage.setItem('t3code:theme-appearance-mode', mode);
  } catch { /* ignore */ }
}

export function applySpaceAppearance(pref = getSpaceAppearancePref(), { notify = true } = {}) {
  const clean = normalizeAppearancePref(pref);
  const resolved = resolveSpaceAppearance(clean);
  if (typeof document !== 'undefined') {
    const root = document.documentElement;
    root.dataset.spaceAppearance = resolved;
    root.dataset.spaceAppearancePref = clean;
    root.dataset.theme = resolved;
    const schemeMeta = document.querySelector('meta[name="color-scheme"]');
    if (schemeMeta) schemeMeta.content = resolved;
    const themeColorMeta = document.querySelector('meta[name="theme-color"]:not([media])');
    if (themeColorMeta) themeColorMeta.content = resolved === 'light' ? '#F6F4F0' : '#141210';
  }
  syncT3Appearance(resolved);
  if (notify && typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('hk-space-appearance-change', {
      detail: { pref: clean, resolved },
    }));
  }
  return { pref: clean, resolved };
}

export function setSpaceAppearancePref(pref) {
  const clean = normalizeAppearancePref(pref);
  try {
    localStorage.setItem(APPEARANCE_STORAGE_KEY, clean);
  } catch { /* ignore */ }
  return applySpaceAppearance(clean, { notify: true });
}

/** 顶栏一键直切：当前实际是深色就切浅色，当前实际是浅色就切回画境深色 */
export function toggleSpaceAppearance() {
  const cur = getResolvedSpaceAppearance();
  return setSpaceAppearancePref(cur === 'light' ? 'dark' : 'light');
}

export function initSpaceAppearance() {
  const state = applySpaceAppearance(getSpaceAppearancePref(), { notify: false });
  if (!listenerInstalled && typeof window !== 'undefined') {
    listenerInstalled = true;
    darkMql?.addEventListener?.('change', () => {
      if (getSpaceAppearancePref() === 'auto') {
        applySpaceAppearance('auto', { notify: true });
      }
    });
    window.addEventListener('storage', (ev) => {
      if (!ev.key || ev.key === APPEARANCE_STORAGE_KEY) {
        applySpaceAppearance(getSpaceAppearancePref(), { notify: true });
      }
    });
  }
  return state;
}

/** 创建顶栏太阳/月亮切换按钮并维护 spaceRoot 上的 data-appearance 与 data-light-stage */
export function createSpaceAppearanceChrome({ el, spIcon, runViewTransition, getBinding, formatChord }) {
  initSpaceAppearance();
  let spaceRoot = null;
  let stageAttrMo = null;
  const trigger = () => {
    if (spaceRoot?.dataset.posture === 'workshop') {
      toggleSpaceAppearance();
      return;
    }
    runViewTransition(() => { toggleSpaceAppearance(); });
  };
  let renderedIcon = 'sun';
  const btn = el('button', {
    type: 'button',
    class: 'sp-top-pill is-quiet sp-appearance-btn',
    'aria-label': '切换到浅色',
    'aria-pressed': 'false',
    onclick: trigger,
  }, spIcon('sun'), el('span', {}, '外观'));

  function sync() {
    const resolved = getResolvedSpaceAppearance();
    const isLight = resolved === 'light';
    if (spaceRoot) {
      if (spaceRoot.dataset.appearance !== resolved) {
        spaceRoot.dataset.appearance = resolved;
      }
      const postureAttr = spaceRoot.dataset.posture || '';
      const immersiveMedia = postureAttr === 'cinema'
        || (postureAttr === 'music' && (
          spaceRoot.dataset.musicMode === 'clean'
          || spaceRoot.dataset.songArt === 'on'
          || spaceRoot.hasAttribute('data-music-mv')
        ));
      const wantLightStage = isLight && !immersiveMedia;
      if (spaceRoot.hasAttribute('data-light-stage') !== wantLightStage) {
        spaceRoot.toggleAttribute('data-light-stage', wantLightStage);
      }
    }
    const label = isLight ? '切换到画境' : '切换到浅色';
    const bound = getBinding?.('global.appearance') || '';
    const chordLabel = bound && formatChord ? `（${formatChord(bound)}）` : '';
    const pressed = String(isLight);
    const tip = `${label}${chordLabel}`;
    if (btn.getAttribute('aria-pressed') !== pressed) btn.setAttribute('aria-pressed', pressed);
    if (btn.classList.contains('is-active')) btn.classList.remove('is-active');
    if (btn.getAttribute('aria-label') !== label) btn.setAttribute('aria-label', label);
    if (btn.dataset.tip !== tip) btn.dataset.tip = tip;
    const iconName = isLight ? 'moon' : 'sun';
    if (renderedIcon !== iconName) {
      btn.querySelector('.sp-ico')?.replaceWith(spIcon(iconName));
      renderedIcon = iconName;
    }
  }

  const onAppearanceChange = () => sync();

  let lastPosture = '';
  function mount(root) {
    spaceRoot = root;
    installFocusModality();
    lastPosture = spaceRoot?.dataset?.posture || '';
    stageAttrMo = typeof MutationObserver === 'function' ? new MutationObserver(() => {
      sync();
      const nextPosture = spaceRoot?.dataset?.posture || '';
      if (nextPosture && nextPosture !== lastPosture) {
        lastPosture = nextPosture;
        scheduleStageFocus(spaceRoot);
      }
    }) : null;
    stageAttrMo?.observe(spaceRoot, {
      attributes: true,
      attributeFilter: ['data-posture', 'data-music-mode', 'data-song-art', 'data-music-mv'],
    });
    window.addEventListener('hk-space-appearance-change', onAppearanceChange);
    sync();
    scheduleStageFocus(spaceRoot);
  }

  function destroy() {
    stageAttrMo?.disconnect();
    stageAttrMo = null;
    window.removeEventListener('hk-space-appearance-change', onAppearanceChange);
  }

  return { btn, mount, sync, trigger, destroy };
}
