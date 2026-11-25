// 箱庭新空间 · 快捷键设置（space-shortcuts.js，2026-11-14）
// 设计说明：「想要有一个快捷键的设置功能」。
// 默认跟顶栏数字键 / ⌘K / / 一致；改动能落本地，顶栏角标与按键行为一起变。

import { el, toast } from '../lib.js';

const STORAGE_KEY = 'hk.space.shortcuts.v1';

/** @typedef {{ id: string, group: string, label: string, hint?: string, defaultChord: string, fixed?: boolean }} ShortcutDef */

/** @type {ShortcutDef[]} */
export const SHORTCUT_DEFS = [
  { id: 'global.chat', group: '全局', label: '打开对话', hint: '叫出 / 收起对话栏', defaultChord: 'mod+k' },
  { id: 'global.launchpad', group: '全局', label: '启动台', hint: '顶栏之外的页都收在这里；打字就是找', defaultChord: '0' },
  // `/` 在听歌/看图页是页内搜；底册总入口用 ⌘/（点右上角放大镜也是底册）。以前只有一个绑定，听歌页按 / 永远进不了底册。
  { id: 'global.search', group: '全局', label: '本页搜索', hint: '听歌搜歌、看图搜图、放映厅搜片；其它页面和右上「搜索」相同', defaultChord: '/' },
  { id: 'global.cellar', group: '全局', label: '搜索', hint: '任何页面都能搜聊过的事、日程、日记、决定、信和账（和右上角「搜索」是同一个）', defaultChord: 'mod+/' },
  // 2026-11-14 需求说明：「我希望esc键可以退出到上一层」「全局都想要有」。
  // 默认 Esc。已打开的层先收，没有了再回到进来之前的那一页。
  // 改键时 Esc 仍是取消捕获（chordFromEvent 返回 null），要改回 Esc 点这一行的「默认」。
  { id: 'global.back', group: '全局', label: '回到上一层', hint: '先关掉打开的这一层，再回到进来之前的那一页', defaultChord: 'Escape' },
  { id: 'global.review_quick', group: '全局', label: '速开复盘', hint: '随时切到复盘页（5）；看图页里 R 留给相关图', defaultChord: 'r' },
  // 2026-11-16 需求说明：「做一个全屏模式吧 最好顶上的刘海栏都能利用上」。默认 ⌘⇧F / Ctrl+Shift+F；浏览器自己的 F11 另算。
  { id: 'global.fullscreen', group: '全局', label: '全屏', hint: '进出全屏；壁纸铺进顶部刘海，控件避开安全区', defaultChord: 'mod+shift+f' },

  { id: 'posture.desk', group: '顶栏姿态', label: '台面', defaultChord: '1' },
  { id: 'posture.music', group: '顶栏姿态', label: '听歌', defaultChord: '2' },
  { id: 'posture.talk', group: '顶栏姿态', label: '对话', defaultChord: '3' },
  { id: 'posture.economy', group: '顶栏姿态', label: '经济', defaultChord: '4' },
  { id: 'posture.mercari', group: '顶栏姿态', label: '经济 · 煤炉（旧）', defaultChord: '', hidden: true },
  { id: 'posture.ledger', group: '顶栏姿态', label: '经济 · 个人（旧）', defaultChord: '', hidden: true },
  { id: 'posture.review', group: '顶栏姿态', label: '复盘', hint: '一日总览、身心节律与录音复盘', defaultChord: '5' },
  { id: 'posture.projects', group: '顶栏姿态', label: '项目', defaultChord: '6' },
  { id: 'posture.fleet', group: '顶栏姿态', label: '机器', defaultChord: '7' },
  { id: 'posture.sanctuary', group: '顶栏姿态', label: '自留地', defaultChord: '8' },
  { id: 'posture.calendar', group: '顶栏姿态', label: '日历', defaultChord: '9' },
  { id: 'posture.mail', group: '顶栏姿态', label: '邮箱', hint: '默认未绑；可自行指定', defaultChord: '' },
  { id: 'posture.gallery', group: '顶栏姿态', label: '看图', hint: '默认未绑；可自行指定', defaultChord: '' },
  { id: 'posture.atelier', group: '顶栏姿态', label: '画桌', hint: '默认未绑；可自行指定', defaultChord: '' },
  { id: 'posture.cinema', group: '顶栏姿态', label: '放映厅', hint: '默认未绑；可自行指定', defaultChord: '' },
  { id: 'posture.growth', group: '顶栏姿态', label: '成长', hint: '默认未绑；可自行指定', defaultChord: '' },

  { id: 'music.play', group: '听歌页', label: '播放 / 暂停', defaultChord: ' ' },
  { id: 'music.seek_back', group: '听歌页', label: '退 5 秒', defaultChord: 'ArrowLeft' },
  { id: 'music.seek_fwd', group: '听歌页', label: '进 5 秒', defaultChord: 'ArrowRight' },
  { id: 'music.lyrics', group: '听歌页', label: '歌词', defaultChord: 'l' },
  { id: 'music.queue', group: '听歌页', label: '接下来', defaultChord: 'q' },

  // 看图页键位照  / ：设置里可查看；fixed 不参与改绑与冲突检测（与听歌空格等同键位但场景不同）
  { id: 'gallery.preview', group: '看图页', label: '预览大图', hint: '按住像 Mac 预览；点按打开，再按或 Esc 回网格', defaultChord: ' ', fixed: true },
  { id: 'gallery.move', group: '看图页', label: '移动选框 / 翻图', hint: '网格移选框；大图左右翻', defaultChord: 'ArrowLeft', fixed: true },
  { id: 'gallery.related', group: '看图页', label: '相关图', hint: '大图里按 R；看图页时不触发「速开复盘」', defaultChord: 'r', fixed: true },
  { id: 'gallery.fav', group: '看图页', label: '收藏', defaultChord: 'f', fixed: true },
  { id: 'gallery.download', group: '看图页', label: '下载', defaultChord: 'd', fixed: true },
];

const DEFAULT_MAP = Object.fromEntries(SHORTCUT_DEFS.map((d) => [d.id, d.defaultChord]));

function isMacLike() {
  try {
    return /Mac|iPhone|iPad|iPod/.test(navigator.platform || '')
      || /Mac OS|iPhone|iPad/.test(navigator.userAgent || '');
  } catch {
    return false;
  }
}

/** 把存储里的 chord 显示成可读标签 */
export function formatChord(chord) {
  if (chord == null || chord === '') return '未设置';
  if (chord === ' ') return '空格';
  if (chord === 'ArrowLeft') return '←';
  if (chord === 'ArrowRight') return '→';
  if (chord === 'ArrowUp') return '↑';
  if (chord === 'ArrowDown') return '↓';
  if (chord === 'Escape') return 'Esc';
  if (chord.startsWith('mod+')) {
    let rest = chord.slice(4);
    let shift = '';
    if (rest.startsWith('shift+')) {
      shift = isMacLike() ? '⇧' : 'Shift+';
      rest = rest.slice(6);
    }
    const shown = rest.length === 1 ? rest.toUpperCase() : rest;
    return `${isMacLike() ? '⌘' : 'Ctrl+'}${shift}${shown}`;
  }
  if (chord.length === 1 && /[a-z]/i.test(chord)) return chord.toUpperCase();
  return chord;
}

/** 从键盘事件生成 chord；Esc / 纯修饰键返回 null（取消） */
export function chordFromEvent(e) {
  if (!e || e.key === 'Escape') return null;
  if (e.key === 'Meta' || e.key === 'Control' || e.key === 'Alt' || e.key === 'Shift') return null;
  if (e.metaKey || e.ctrlKey) {
    const k = String(e.key || '').toLowerCase();
    if (!k || k === 'meta' || k === 'control' || k === 'shift') return null;
    return `mod+${e.shiftKey ? 'shift+' : ''}${k}`;
  }
  if (e.altKey) return null; // 暂不支持纯 Alt 组合，避免和系统冲突
  if (e.key === ' ') return ' ';
  if (e.key.length === 1) return e.key.toLowerCase();
  return e.key;
}

export function eventMatchesChord(e, chord) {
  if (!chord) return false;
  if (chord.startsWith('mod+')) {
    if (!(e.metaKey || e.ctrlKey) || e.altKey) return false;
    let rest = chord.slice(4);
    if (rest.startsWith('shift+')) {
      if (!e.shiftKey) return false;
      rest = rest.slice(6);
    } else if (e.shiftKey) {
      return false; // mod+f 不匹配 mod+shift+f
    }
    return String(e.key || '').toLowerCase() === rest;
  }
  if (e.metaKey || e.ctrlKey || e.altKey) return false;
  if (chord === ' ') return e.key === ' ';
  if (chord.length === 1) return String(e.key || '').toLowerCase() === chord;
  return e.key === chord;
}

function readStored() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
}

function writeStored(map) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(map));
  } catch { /* ignore quota */ }
  window.dispatchEvent(new CustomEvent('hk-shortcuts-change'));
}

/** 当前生效绑定（缺省用默认） */
export function getBindings() {
  const stored = readStored();
  const out = { ...DEFAULT_MAP };
  for (const def of SHORTCUT_DEFS) {
    if (Object.prototype.hasOwnProperty.call(stored, def.id)) {
      const v = stored[def.id];
      out[def.id] = typeof v === 'string' ? v : def.defaultChord;
    }
  }
  return out;
}

export function getBinding(id) {
  return getBindings()[id] ?? '';
}

/** 姿态 id → 当前数字/字母键（空串 = 未绑） */
export function postureChord(postureId) {
  return getBinding(`posture.${postureId}`) || '';
}

export function findConflict(chord, exceptId, bindings = getBindings()) {
  if (!chord) return null;
  for (const def of SHORTCUT_DEFS) {
    if (def.id === exceptId || def.fixed) continue;   // 看图等页内固定键不跟可改绑项抢
    if (bindings[def.id] === chord) return def;
  }
  return null;
}

export function setBinding(id, chord) {
  const def = SHORTCUT_DEFS.find((d) => d.id === id);
  if (!def) return { ok: false, error: '没有这项快捷键' };
  if (def.fixed) return { ok: false, error: '这项是页内固定键，不能改' };
  const next = { ...readStored() };
  if (chord === def.defaultChord) delete next[id];
  else next[id] = chord;
  const trial = { ...DEFAULT_MAP, ...next };
  if (chord) {
    const clash = findConflict(chord, id, trial);
    if (clash) return { ok: false, error: `已占用：${clash.label}`, conflict: clash };
  }
  writeStored(next);
  return { ok: true };
}

export function resetBindings() {
  try { localStorage.removeItem(STORAGE_KEY); } catch { /* ignore */ }
  window.dispatchEvent(new CustomEvent('hk-shortcuts-change'));
}

export function isModified(id) {
  const def = SHORTCUT_DEFS.find((d) => d.id === id);
  if (!def) return false;
  return getBinding(id) !== def.defaultChord;
}

/**
 * 设置面板：煤炉式一行一件事，点右侧键位进入捕获。
 * @param {{ onChange?: () => void }} [opts]
 */
export function renderShortcutsPanel(opts = {}) {
  const root = el('div', { class: 'sp-hk-panel', 'aria-label': '快捷键设置' });
  let capturingId = '';
  let captureHandler = null;

  function stopCapture() {
    if (captureHandler) {
      window.removeEventListener('keydown', captureHandler, true);
      captureHandler = null;
    }
    capturingId = '';
  }

  function startCapture(id, btn) {
    stopCapture();
    capturingId = id;
    btn.classList.add('is-capturing');
    btn.textContent = '按下新键…';
    btn.setAttribute('aria-pressed', 'true');
    captureHandler = (e) => {
      e.preventDefault();
      e.stopImmediatePropagation();
      const chord = chordFromEvent(e);
      if (chord == null) {
        stopCapture();
        paint();
        return;
      }
      const res = setBinding(id, chord);
      stopCapture();
      if (!res.ok) {
        toast(res.error || '改不了', 'error');
        paint();
        return;
      }
      toast(`已设为 ${formatChord(chord)}`);
      opts.onChange?.();
      paint();
    };
    window.addEventListener('keydown', captureHandler, true);
  }

  function paint() {
    const bindings = getBindings();
    const groups = [];
    for (const def of SHORTCUT_DEFS) {
      if (def.hidden) continue;
      let g = groups.find((x) => x.name === def.group);
      if (!g) {
        g = { name: def.group, items: [] };
        groups.push(g);
      }
      g.items.push(def);
    }

    const sections = groups.map((g) => el('section', { class: 'sp-hk-sec' },
      el('h3', { class: 'sp-hk-sec-title' }, g.name),
      el('div', { class: 'sp-hk-rows' },
        ...g.items.map((def) => {
          const chord = bindings[def.id] || '';
          if (def.fixed) {
            return el('div', { class: 'sp-hk-row is-fixed' },
              el('div', { class: 'sp-hk-copy' },
                el('span', { class: 'sp-hk-label' }, def.label),
                def.hint ? el('span', { class: 'sp-hk-hint' }, def.hint) : null,
                el('span', { class: 'sp-hk-changed' }, '固定')),
              el('div', { class: 'sp-hk-acts' },
                el('span', {
                  class: 'sp-hk-chord is-fixed',
                  'aria-label': `「${def.label}」固定为 ${formatChord(chord)}`,
                }, formatChord(chord))));
          }
          const btn = el('button', {
            type: 'button',
            class: `sp-hk-chord${capturingId === def.id ? ' is-capturing' : ''}${!chord ? ' is-empty' : ''}`,
            'aria-label': `修改「${def.label}」的快捷键，当前 ${formatChord(chord)}`,
            'aria-pressed': capturingId === def.id ? 'true' : 'false',
            onclick: (e) => {
              e.preventDefault();
              if (capturingId === def.id) {
                stopCapture();
                paint();
                return;
              }
              startCapture(def.id, e.currentTarget);
            },
          }, formatChord(chord));
          // 次要操作放键帽左侧，键帽永远靠最右齐平，不再因为改过键位把整行键帽挤歪
          const acts = [];
          if (isModified(def.id)) {
            acts.push(el('button', {
              type: 'button',
              class: 'sp-hk-clear',
              title: '恢复这项默认',
              'aria-label': `恢复「${def.label}」默认快捷键`,
              onclick: () => {
                stopCapture();
                setBinding(def.id, def.defaultChord);
                opts.onChange?.();
                paint();
              },
            }, '默认'));
          }
          if (chord) {
            acts.push(el('button', {
              type: 'button',
              class: 'sp-hk-clear',
              title: '取消快捷键',
              'aria-label': `取消「${def.label}」快捷键`,
              onclick: () => {
                stopCapture();
                setBinding(def.id, '');
                opts.onChange?.();
                paint();
              },
            }, '取消'));
          }
          acts.push(btn);
          return el('div', { class: 'sp-hk-row' },
            el('div', { class: 'sp-hk-copy' },
              el('span', { class: 'sp-hk-label' }, def.label),
              def.hint ? el('span', { class: 'sp-hk-hint' }, def.hint) : null,
              isModified(def.id) ? el('span', { class: 'sp-hk-changed' }, '已改') : null),
            el('div', { class: 'sp-hk-acts' }, ...acts));
        })),
    ));

    root.replaceChildren(
      el('p', { class: 'sp-hk-lead' },
        '点右侧键位按新键即可修改，Esc 取消；仅保存在当前浏览器。'),
      ...sections,
      el('div', { class: 'sp-hk-foot' },
        el('button', {
          type: 'button',
          class: 'btn quiet',
          onclick: () => {
            stopCapture();
            resetBindings();
            toast('已恢复全部默认快捷键');
            opts.onChange?.();
            paint();
          },
        }, '全部恢复默认')),
    );
  }

  paint();
  root.addEventListener('hk-shortcuts-unmount', () => stopCapture(), { once: true });
  return root;
}
