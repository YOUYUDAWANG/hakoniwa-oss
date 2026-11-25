// 箱庭新空间 · 原生设置弹层（2026-11-23 重写：脱离旧后台壳，6 分页按需懒加载、局部刷新、零阻塞瞬开）
import { el } from '../lib.js';
import { mountModalDialog } from './cellar-dialog.js';
import { renderShortcutsPanel } from './space-shortcuts.js';
import { renderHerSources } from './her-sources.js';
import { renderHerRoutines } from './her-routines.js';
import { createModelsPanel } from './settings-models.js';
import { createUnderstandingPanel } from './settings-understanding.js';
import { createConnectionsPanel } from './settings-connections.js';
import { createSecurityPanel } from './settings-security.js';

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

function buildGeneralPanel({ modal, onWallpaper, videoEnabled, onVideo, cleanups }) {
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

  const videoSwitch = el('input', {
    type: 'checkbox',
    role: 'switch',
    class: 'ui-switch',
    'aria-label': '动态窗景',
    checked: typeof videoEnabled === 'function' ? videoEnabled() : Boolean(videoEnabled),
    onchange: onVideo,
  });

  return el('div', { class: 'sp-set-stack' },
    el('section', { class: 'sp-set-sec' },
      el('div', { class: 'sp-set-sec-head' }, el('h2', {}, '空间')),
      el('div', { class: 'sp-set-list' },
        el('div', { class: 'sp-set-row' },
          el('div', { class: 'sp-set-row-copy' },
            el('span', { class: 'sp-set-row-title' }, '空间背景'),
            el('span', { class: 'sp-set-row-sub' }, '在看图页挑选壁纸或她画的作品')),
          el('button', { type: 'button', class: 'btn quiet', onclick: () => { modal.close(); onWallpaper?.(); } }, '看图')),
        el('div', { class: 'sp-set-row' },
          el('div', { class: 'sp-set-row-copy' },
            el('span', { class: 'sp-set-row-title' }, '动态窗景'),
            el('span', { class: 'sp-set-row-sub' }, '启用有动效的背景视频')),
          videoSwitch))),
    el('section', { class: 'sp-set-sec' },
      el('div', { class: 'sp-set-sec-head' }, el('h2', {}, '界面协同')),
      el('div', { class: 'sp-set-list' },
        el('div', { class: 'sp-set-row' },
          el('div', { class: 'sp-set-row-copy' },
            el('span', { class: 'sp-set-row-title' }, '页面里让她动手'),
            el('span', { class: 'sp-set-row-sub' }, '开着时能替你翻图、播放、暂停、切歌；关掉后只看不动手')),
          controlSwitch))),
    el('section', { class: 'sp-set-sec' },
      el('div', { class: 'sp-set-sec-head' }, el('h2', {}, '通知')),
      el('div', { class: 'sp-set-list' },
        el('div', { class: 'sp-set-row' },
          el('div', { class: 'sp-set-row-copy' },
            el('span', { class: 'sp-set-row-title' }, '推送到手机'),
            el('span', { class: 'sp-set-row-sub' }, '有事等你定或交代办完时推送；iPhone 需先加到主屏幕再打开')),
          el('a', { href: '/push', class: 'btn quiet', target: '_blank', rel: 'noopener' }, '在这台设备上开启')))));
}

export function openSpaceSettings({ onWallpaper, videoEnabled, onVideo, onShortcutsChange = null } = {}) {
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
    { key: 'general', label: '通用', mount: () => ({ node: buildGeneralPanel({ modal, onWallpaper, videoEnabled, onVideo, cleanups }) }) },
    { key: 'models', label: '模型与定时', mount: () => createModelsPanel({ routinesNode: renderHerRoutines() }) },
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
    const urlTab = resolveKey(new URLSearchParams((location.hash.split('?')[1]) || '').get('tab'));
    const saved = resolveKey(sessionStorage.getItem(STORAGE_KEY));
    activeKey = urlTab || saved || 'general';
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
  activate(activeKey);
  return modal;
}
