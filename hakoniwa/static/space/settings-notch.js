// 箱庭新空间 · Mac 硬件刘海灵动岛设置面板（仅在 Mac 外壳内显示，改动实时同步到头顶灵动岛）
import { el } from '../lib.js';

const ALL_TABS = [
  ['xiaoxia', '小夏'],
  ['focus', '专注'],
  ['burn', '算力'],
  ['shelf', '暂存'],
  ['music', '音栖'],
];

function makeSeg(ariaLabel, options, getValue, onPick) {
  const btns = new Map();
  const group = el('div', { class: 'sp-set-seg', role: 'radiogroup', 'aria-label': ariaLabel },
    ...options.map(([val, label]) => {
      const btn = el('button', {
        type: 'button',
        role: 'radio',
        class: 'sp-set-seg-btn',
        'aria-checked': 'false',
        onclick: () => onPick(val),
      }, label);
      btns.set(String(val), btn);
      return btn;
    }));
  const sync = () => {
    const cur = String(getValue());
    for (const [val, btn] of btns.entries()) {
      const on = val === cur;
      btn.classList.toggle('is-active', on);
      btn.setAttribute('aria-checked', String(on));
    }
  };
  return { node: group, sync };
}

function makeSwitch(label, getValue, onToggle) {
  const input = el('input', {
    type: 'checkbox',
    role: 'switch',
    class: 'ui-switch',
    'aria-label': label,
    onchange: (ev) => onToggle(ev.target.checked),
  });
  return { node: input, sync: () => { input.checked = Boolean(getValue()); } };
}

export function createNotchSettingsPanel({ cleanups = [] } = {}) {
  const shell = window.__hkShell;
  let state = {
    enabled: true,
    triggerMode: 'hover',
    hoverDelaySec: 0.2,
    gestureEnabled: true,
    hapticEnabled: true,
    animStyle: 'silky',
    sizePreset: 'standard',
    albumGlow: true,
    screenMode: 'builtin',
    hideInFullscreenApps: true,
    earMusic: true,
    earFocus: true,
    earBurn: true,
    autoOpenShelfOnDrag: true,
    defaultTab: 'smart',
    enabledTabs: ['xiaoxia', 'focus', 'burn', 'shelf', 'music'],
    ...(shell?.notchPrefs || {}),
  };

  const syncers = [];
  const syncAll = () => { for (const fn of syncers) fn(); };

  const patch = (diff) => {
    state = { ...state, ...diff };
    syncAll();
    shell?.setNotchPrefs?.(diff);
  };

  const row = (title, sub, control) => el('div', { class: 'sp-set-row' },
    el('div', { class: 'sp-set-row-copy' },
      el('span', { class: 'sp-set-row-title' }, title),
      sub ? el('span', { class: 'sp-set-row-sub' }, sub) : null),
    control);

  const enabledSw = makeSwitch('启用硬件刘海灵动岛', () => state.enabled, (on) => patch({ enabled: on }));
  const triggerSeg = makeSeg('触发方式', [['hover', '悬停展开'], ['click', '点击 / 手势']], () => state.triggerMode, (v) => patch({ triggerMode: v }));
  const delaySeg = makeSeg('悬停防误触', [['0.08', '瞬时'], ['0.2', '适中'], ['0.38', '稳重']], () => {
    const d = Number(state.hoverDelaySec) || 0.2;
    return d <= 0.12 ? '0.08' : (d >= 0.30 ? '0.38' : '0.2');
  }, (v) => patch({ hoverDelaySec: Number(v) }));
  const gestureSw = makeSwitch('触控板滑动手势', () => state.gestureEnabled, (on) => patch({ gestureEnabled: on }));
  const hapticSw = makeSwitch('触控板轻震反馈', () => state.hapticEnabled, (on) => patch({ hapticEnabled: on }));

  const animSeg = makeSeg('动画手感', [['snappy', '利落'], ['silky', '丝滑'], ['gentle', '柔和']], () => state.animStyle, (v) => patch({ animStyle: v }));
  const sizeSeg = makeSeg('展开尺寸', [['compact', '紧凑'], ['standard', '标准'], ['spacious', '宽敞']], () => state.sizePreset, (v) => patch({ sizePreset: v }));
  const glowSw = makeSwitch('音乐封面环境柔光', () => state.albumGlow, (on) => patch({ albumGlow: on }));
  const screenSeg = makeSeg('显示屏幕', [['builtin', '内置刘海屏'], ['mouse', '跟随鼠标']], () => state.screenMode, (v) => patch({ screenMode: v }));
  const fullHideSw = makeSwitch('全屏应用时自动隐藏', () => state.hideInFullscreenApps, (on) => patch({ hideInFullscreenApps: on }));

  const earMusicSw = makeSwitch('放歌时显示封面与音浪', () => state.earMusic, (on) => patch({ earMusic: on }));
  const earFocusSw = makeSwitch('专注中显示倒计时', () => state.earFocus, (on) => patch({ earFocus: on }));
  const earBurnSw = makeSwitch('AI 高流速时显示流速与费用', () => state.earBurn, (on) => patch({ earBurn: on }));
  const dragShelfSw = makeSwitch('拖文件靠近刘海自动弹开暂存架', () => state.autoOpenShelfOnDrag, (on) => patch({ autoOpenShelfOnDrag: on }));

  const defaultTabSeg = makeSeg('默认展开页', [
    ['smart', '智能'],
    ['xiaoxia', '小夏'],
    ['focus', '专注'],
    ['burn', '算力'],
    ['shelf', '暂存'],
    ['music', '音栖'],
  ], () => state.defaultTab, (v) => patch({ defaultTab: v }));

  const tabBtns = new Map();
  const tabChooser = el('div', { class: 'sp-set-seg', role: 'group', 'aria-label': '启用的页签' },
    ...ALL_TABS.map(([id, label]) => {
      const btn = el('button', {
        type: 'button',
        class: 'sp-set-seg-btn',
        'aria-pressed': 'true',
        onclick: () => {
          const cur = Array.isArray(state.enabledTabs) ? [...state.enabledTabs] : ['xiaoxia', 'focus', 'burn', 'shelf', 'music'];
          const has = cur.includes(id);
          if (has && cur.length <= 1) return;
          const next = has ? cur.filter((x) => x !== id) : ALL_TABS.map((t) => t[0]).filter((x) => cur.includes(x) || x === id);
          patch({ enabledTabs: next });
        },
      }, label);
      tabBtns.set(id, btn);
      return btn;
    }));
  const syncTabChooser = () => {
    const cur = new Set(Array.isArray(state.enabledTabs) ? state.enabledTabs : ['xiaoxia', 'focus', 'burn', 'shelf', 'music']);
    for (const [id, btn] of tabBtns.entries()) {
      const on = cur.has(id);
      btn.classList.toggle('is-active', on);
      btn.setAttribute('aria-pressed', String(on));
    }
  };

  const delayRow = row('悬停延迟', '防止鼠标快速扫过屏幕顶部时误触展开', delaySeg.node);
  syncers.push(
    enabledSw.sync, triggerSeg.sync, delaySeg.sync, gestureSw.sync, hapticSw.sync,
    animSeg.sync, sizeSeg.sync, glowSw.sync, screenSeg.sync, fullHideSw.sync,
    earMusicSw.sync, earFocusSw.sync, earBurnSw.sync, dragShelfSw.sync,
    defaultTabSeg.sync, syncTabChooser,
    () => { delayRow.hidden = state.triggerMode !== 'hover'; },
  );

  const onRemote = (ev) => {
    if (ev?.detail && typeof ev.detail === 'object') {
      state = { ...state, ...ev.detail };
      syncAll();
    }
  };
  window.addEventListener('hk-notch-prefs', onRemote);
  cleanups.push(() => window.removeEventListener('hk-notch-prefs', onRemote));

  const previewBtn = el('button', {
    type: 'button',
    class: 'btn quiet',
    onclick: () => shell?.previewNotch?.(),
  }, '预览展开');

  const node = el('div', { class: 'sp-set-stack' },
    el('section', { class: 'sp-set-sec' },
      el('div', { class: 'sp-set-sec-head' }, el('h2', {}, '硬件刘海灵动岛'), previewBtn),
      el('div', { class: 'sp-set-list' },
        row('启用跨桌面灵动岛', '贴合 MacBook 顶部硬件刘海，按 ⌥⌘N 可随时展开或收起', enabledSw.node),
        row('展开方式', '', triggerSeg.node),
        delayRow,
        row('触控板手势', '在刘海处双指下滑展开、上滑收起，音栖页左右轻扫切歌', gestureSw.node),
        row('触控板轻震反馈', '展开、切页与拖放文件时给出轻微震动确认', hapticSw.node))),
    el('section', { class: 'sp-set-sec' },
      el('div', { class: 'sp-set-sec-head' }, el('h2', {}, '动效与外观')),
      el('div', { class: 'sp-set-list' },
        row('动画手感', '调整展开与收起弹簧的回弹和节奏', animSeg.node),
        row('展开尺寸', '', sizeSeg.node),
        row('封面环境柔光', '音栖页底色叠加一层柔和的专辑封面氛围光晕', glowSw.node),
        row('显示屏幕', '', screenSeg.node),
        row('全屏应用时自动隐藏', '在其他 App 全屏看片或游戏时自动退让', fullHideSw.node))),
    el('section', { class: 'sp-set-sec' },
      el('div', { class: 'sp-set-sec-head' }, el('h2', {}, '微耳翼与页签')),
      el('div', { class: 'sp-set-list' },
        row('播放音乐时显示耳翼', '左侧小封面，右侧动态音浪', earMusicSw.node),
        row('专注倒计时显示耳翼', '在刘海两侧实时显示专注剩余时间', earFocusSw.node),
        row('AI 高流速时显示耳翼', '高速输出时显示实时速率与今日等效费用', earBurnSw.node),
        row('拖文件自动弹开暂存架', '拖动文件或截图靠近顶部刘海时立即展开接收', dragShelfSw.node),
        row('默认展开页', '「智能」会自动优先展示正在播放的音乐或进行中的专注', defaultTabSeg.node),
        row('显示页签', '点击开关不需要的页签（至少保留 1 项）', tabChooser))));

  syncAll();
  return {
    node,
    load() { shell?.requestNotchPrefs?.(); },
  };
}
