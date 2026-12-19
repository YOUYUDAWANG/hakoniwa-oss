// 箱庭新空间 · 原生设置弹层（2026-11-23 重写：脱离旧后台壳，6 分页按需懒加载、局部刷新、零阻塞瞬开）
import { el } from '../lib.js';
import { mountModalDialog } from './cellar-dialog.js';
import { getResolvedSpaceAppearance, getSpaceAppearancePref, setSpaceAppearancePref } from './space-appearance.js';
import { renderShortcutsPanel } from './space-shortcuts.js';
import { renderHerSources } from './her-sources.js';
import { renderHerRoutines } from './her-routines.js';
import { createPersonasPanel } from './settings-personas.js';
import { createModelsPanel } from './settings-models.js';
import { createUnderstandingPanel } from './settings-understanding.js';
import { createConnectionsPanel } from './settings-connections.js';
import { createSecurityPanel } from './settings-security.js';
import { createNotchSettingsPanel } from './settings-notch.js';
import { createProactivityControls } from './settings-proactivity.js';

const STORAGE_KEY = 'hk-tab-space-settings';
const LEGACY_TAB_MAP = {
  skin: 'general',
  butler: 'models',
  'her-routines': 'models',
  attention: 'understanding',
  mail: 'connections',
  quota: 'connections',
  flow: 'connections',
  'her-sources': 'connections',
  security: 'security',
  shortcuts: 'shortcuts',
};

function readControlEnabled() {
  try {
    const space = localStorage.getItem('hk.space.control') ?? sessionStorage.getItem('hk.space.control');
    const music = localStorage.getItem('hk.music.control') ?? sessionStorage.getItem('hk.music.control');
    return space !== 'off' && music !== 'off';
  } catch {
    return true;
  }
}

function buildGeneralPanel({ modal, onWallpaper, cleanups }) {
  const controlSwitch = el('input', {
    type: 'checkbox',
    role: 'switch',
    class: 'ui-switch',
    'aria-label': '页面里让她动手',
    checked: readControlEnabled(),
    onchange: (ev) => {
      const want = ev.target.checked;
      const v = want ? 'on' : 'off';
      try {
        localStorage.setItem('hk.space.control', v);
        sessionStorage.setItem('hk.space.control', v);
        localStorage.setItem('hk.music.control', v);
        sessionStorage.setItem('hk.music.control', v);
      } catch { /* ignore */ }
      window.dispatchEvent(new CustomEvent('hk-space-control-change', { detail: { enabled: want } }));
      window.dispatchEvent(new CustomEvent('hk-music-control-change', { detail: { enabled: want } }));
    },
  });
  const syncControl = () => { controlSwitch.checked = readControlEnabled(); };
  window.addEventListener('hk-space-control-change', syncControl);
  window.addEventListener('hk-music-control-change', syncControl);
  cleanups.push(() => {
    window.removeEventListener('hk-space-control-change', syncControl);
    window.removeEventListener('hk-music-control-change', syncControl);
  });

  const appearanceChoices = [
    ['dark', '画境'],
    ['light', '浅色'],
    ['auto', '跟随系统'],
  ];
  const appearanceBtns = new Map();
  const appearanceSeg = el('div', {
    class: 'sp-set-seg',
    role: 'radiogroup',
    'aria-label': '外观',
  }, ...appearanceChoices.map(([val, label]) => {
    const btn = el('button', {
      type: 'button',
      role: 'radio',
      class: 'sp-set-seg-btn',
      'data-appearance-opt': val,
      'aria-checked': 'false',
      onclick: () => {
        setSpaceAppearancePref(val);
        syncAppearanceRows();
      },
    }, label);
    appearanceBtns.set(val, btn);
    return btn;
  }));

  const wallSub = el('span', { class: 'sp-set-row-sub' });
  const wallRow = el('div', { class: 'sp-set-row' },
    el('div', { class: 'sp-set-row-copy' },
      el('span', { class: 'sp-set-row-title' }, '空间背景'),
      wallSub),
    el('button', { type: 'button', class: 'btn quiet', onclick: () => { modal.close(); onWallpaper?.(); } }, '选壁纸'));

  const syncAppearanceRows = () => {
    const cur = getSpaceAppearancePref();
    for (const [val, btn] of appearanceBtns.entries()) {
      const on = val === cur;
      btn.classList.toggle('is-active', on);
      btn.setAttribute('aria-checked', String(on));
    }
    const isLight = getResolvedSpaceAppearance() === 'light';
    wallRow.classList.toggle('is-backdrop-muted', isLight);
    wallSub.textContent = isLight ? '浅色下已收起壁纸，切回画境即可看到' : '';
    wallSub.hidden = !isLight;
  };
  syncAppearanceRows();
  window.addEventListener('hk-space-appearance-change', syncAppearanceRows);
  cleanups.push(() => window.removeEventListener('hk-space-appearance-change', syncAppearanceRows));

  return el('div', { class: 'sp-set-stack' },
    el('section', { class: 'sp-set-sec' },
      el('div', { class: 'sp-set-sec-head' }, el('h2', {}, '空间')),
      el('div', { class: 'sp-set-list' },
        el('div', { class: 'sp-set-row' },
          el('div', { class: 'sp-set-row-copy' },
            el('span', { class: 'sp-set-row-title' }, '外观')),
          appearanceSeg),
        wallRow,
        el('div', { class: 'sp-set-row' },
          el('span', { class: 'sp-set-row-title' }, '声学感知实验室'),
          el('a', { class: 'btn quiet', href: '/static/acoustics/index.html' }, '打开实验台')))),
    el('section', { class: 'sp-set-sec' },
      el('div', { class: 'sp-set-sec-head' }, el('h2', {}, '界面协同')),
      el('div', { class: 'sp-set-list' },
        el('div', { class: 'sp-set-row' },
          el('div', { class: 'sp-set-row-copy' },
            el('span', { class: 'sp-set-row-title' }, '页面里让她动手'),
            el('span', { class: 'sp-set-row-sub' }, '开着时能替你翻图、播放、暂停、切歌；关掉后只看不动手')),
          controlSwitch))),
    el('section', { class: 'sp-set-sec' },
      el('div', { class: 'sp-set-sec-head' }, el('h2', {}, '通知与打扰节律')),
      el('div', { class: 'sp-set-list' },
        createProactivityControls({ cleanups }),
        el('div', { class: 'sp-set-row' },
          el('div', { class: 'sp-set-row-copy' },
            el('span', { class: 'sp-set-row-title' }, '推送到手机'),
            el('span', { class: 'sp-set-row-sub' }, '有事等你定或交代办完时推送；iPhone 需先加到主屏幕再打开')),
          el('a', { href: '/push', class: 'btn quiet', target: '_blank', rel: 'noopener' }, '在这台设备上开启')))));
}

export function openSpaceSettings({ tab = '', onWallpaper, onShortcutsChange = null } = {}) {
  const cleanups = [];
  const body = el('div', { class: 'sp-settings-content' });
  const modal = mountModalDialog({
    title: '设置',
    wide: true,
    bodyNode: body,
    onClose: () => {
      for (const fn of cleanups) {
        try { fn(); } catch { /* ignore */ }
      }
    },
  });
  modal.dialog.classList.add('sp-settings');
  // 打开时不要把初始焦点留在右上角关闭按钮上（会凭空套一圈橙色焦点环）
  modal.dialog.tabIndex = -1;
  modal.dialog.focus({ preventScroll: true });

  const shortcuts = renderShortcutsPanel({
    onChange: () => { if (typeof onShortcutsChange === 'function') onShortcutsChange(); },
  });
  cleanups.push(() => shortcuts.dispatchEvent(new CustomEvent('hk-shortcuts-unmount')));

  const tabs = [
    { key: 'general', label: '通用', mount: () => ({ node: buildGeneralPanel({ modal, onWallpaper, cleanups }) }) },
    ...(window.__hkShell?.modules ? [{ key: 'notch', label: '灵动岛', mount: () => createNotchSettingsPanel({ cleanups }) }] : []),
    { key: 'models', label: '模型与定时', mount: () => createModelsPanel({ routinesNode: renderHerRoutines() }) },
    { key: 'personas', label: '角色', mount: () => { const panel = createPersonasPanel({ onOpen: () => modal.close() }); cleanups.push(panel.cleanup); return panel; } },
    { key: 'understanding', label: '理解与规则', mount: () => createUnderstandingPanel() },
    { key: 'connections', label: '数据与连接', mount: () => createConnectionsPanel({ sourcesNode: renderHerSources() }) },
    { key: 'shortcuts', label: '快捷键', eagerNode: shortcuts },
    { key: 'security', label: '设备与安全', mount: () => createSecurityPanel() },
  ];

  const validKeys = new Set(tabs.map((t) => t.key));
  const resolveKey = (raw) => {
    const mapped = LEGACY_TAB_MAP[raw] || raw;
    return validKeys.has(mapped) ? mapped : null;
  };
  let activeKey = 'general';
  try {
    const explicitTab = resolveKey(tab);
    const urlTab = resolveKey(new URLSearchParams((location.hash.split('?')[1]) || '').get('tab'));
    const saved = resolveKey(sessionStorage.getItem(STORAGE_KEY));
    activeKey = explicitTab || urlTab || saved || 'general';
  } catch { /* ignore */ }

  const bar = el('div', { class: 'subtabs', role: 'tablist', 'aria-label': '设置分类' });
  const panels = new Map();
  const btns = new Map();
  const mounted = new Set();

  const activate = (key) => {
    activeKey = key;
    try { sessionStorage.setItem(STORAGE_KEY, key); } catch { /* ignore */ }
    for (const [k, b] of btns.entries()) {
      const on = k === key;
      b.classList.toggle('on', on);
      b.setAttribute('aria-selected', String(on));
      b.tabIndex = on ? 0 : -1;
    }
    for (const [k, p] of panels.entries()) p.hidden = k !== key;
    if (!mounted.has(key)) {
      mounted.add(key);
      const tab = tabs.find((t) => t.key === key);
      if (tab?.mount) {
        const inst = tab.mount();
        panels.get(key)?.replaceChildren(inst.node);
        inst.load?.();
      }
    }
  };

  for (const t of tabs) {
    const btn = el('button', {
      type: 'button',
      role: 'tab',
      'data-tab': t.key,
      'aria-selected': 'false',
      onclick: () => activate(t.key),
      onkeydown: (e) => {
        if (e.isComposing || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
        const idx = tabs.indexOf(t);
        const step = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0;
        const next = step ? tabs[(idx + step + tabs.length) % tabs.length]
          : e.key === 'Home' ? tabs[0] : e.key === 'End' ? tabs.at(-1) : null;
        if (!next) return;
        e.preventDefault();
        const button = btns.get(next.key);
        // Focus before a lazily-created panel starts loading.
        button?.focus();
        activate(next.key);
      },
    }, t.label);
    btns.set(t.key, btn);
    bar.append(btn);
    const panel = el('div', { class: 'subtab-panel', role: 'tabpanel', hidden: true });
    if (t.eagerNode) {
      panel.append(t.eagerNode);
      mounted.add(t.key);
    }
    panels.set(t.key, panel);
  }

  body.replaceChildren(el('div', { class: 'sp-set-shell' }, bar, ...panels.values()));
  const selectTab = (raw) => {
    const k = resolveKey(raw);
    if (k) activate(k);
  };
  modal.dialog._hkSelectSettingsTab = selectTab;
  activate(activeKey);
  return { ...modal, selectTab };
}
