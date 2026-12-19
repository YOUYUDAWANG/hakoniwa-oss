import { el } from '../lib.js';
import { spIcon } from './space-icons.js';

const modes = [
  ['cinema', '电影一帧', '一处动作，留下前因后果'],
  ['time', '时间叠影', '同一处风景，两个时刻'],
  ['detail', '物件特写', '从使用痕迹读出关系'],
  ['shadow', '光影剪影', '让一束光、一道影讲故事'],
  ['classic', '经典插画', '原来的选角、穿搭与人物构图'],
  ['place', '场景叙事', '看见整个地方，再发现远处的人'],
  ['lyric', '歌词一幕', '截下歌里那件事发生前后的一秒'],
  ['metaphor', '超现实意象', '把歌里的情绪变成看得见的奇景'],
  ['rhythm', '光色节奏', '把音色画成形状、色块与留白'],
  ['poster', '限色海报', '用大色块与剪影抓住节奏'],
  ['gesture', '动画原画', '用未收住的线条留住动作'],
  ['snapshot', '杂志抓拍', '贴近一点，截住不经意的表情'],
  ['mv', '独立动画', '让身边的世界跟着节奏变化'],
];
const initial = { enabled: false, pool: modes.slice(0, 4).map(m => m[0]), stars: ['cinema', 'time'] };
export const selection = (key, cfg) => ({
  artForm: key || 'classic',
  formRotation: { enabled: !!cfg?.enabled, pool: cfg?.pool || initial.pool, stars: cfg?.stars || initial.stars },
});
const strategy = s => s.formRotation.enabled ? 'rotate' : s.artForm === 'interpret' ? 'interpret' : 'fixed';
export function formLabel(s) {
  if (strategy(s) === 'rotate') return '轮换 · ' + s.formRotation.pool.length + ' 种';
  if (s.artForm === 'interpret') return '随歌';
  return '指定 · ' + (modes.find(m => m[0] === s.artForm)?.[1] || '经典插画');
}

export function formEditor(change) {
  let draft, expanded = false, lastFixed;
  const btn = (attrs, ...children) => el('button', { type: 'button', ...attrs }, ...children);
  const update = (key, patch) => change(selection(key, { ...draft.formRotation, ...patch }));
  const tabs = el('div', { class: 'spm-form-tabs' },
    ...[['interpret', '随歌'], ['rotate', '轮换'], ['fixed', '指定']].map(([id, name]) =>
      btn({ 'data-form': id, onclick: () => {
        if (strategy(draft) === 'fixed') lastFixed = draft.artForm;
        const key = id === 'interpret' ? id : id === 'fixed' ? lastFixed || 'classic' : draft.artForm;
        update(key, { enabled: id === 'rotate', ...(!draft.formRotation.pool.length && id !== 'rotate' ? backup : {}) });
      } }, name)));
  const hint = el('small', { class: 'spm-form-guide', 'aria-live': 'polite' });
  const list = el('div', { class: 'spm-form-list' });
  let backup;
  const toggle = (arr, id) => arr.includes(id) ? arr.filter(x => x !== id) : [...arr, id];
  const rows = modes.map(([key, title, line]) => {
    const check = btn({ 'data-form': key, onclick: () => {
      if (!draft.formRotation.enabled) return update(key, {});
      const pool = toggle(draft.formRotation.pool, key);
      update(draft.artForm, { pool, stars: draft.formRotation.stars.filter(id => pool.includes(id)) });
    } }, el('span', { class: 'spm-form-art', 'aria-hidden': 'true' }),
    el('span', {}, el('strong', {}, title), el('small', {}, line)), spIcon('check'));
    const star = btn({ 'aria-label': title + '常画', 'data-star': key, onclick: () => {
      const { pool, stars } = draft.formRotation;
      update(draft.artForm, { pool: pool.includes(key) ? pool : [...pool, key], stars: toggle(stars, key) });
    } });
    const row = el('div', { class: 'spm-form-row' }, check, star);
    list.append(row);
    return { row, check, star, key };
  });
  const more = btn({ class: 'spm-pop-link', onclick: () => { expanded = !expanded; change(draft); } });
  const root = el('div', { hidden: true, role: 'group', 'aria-label': '曲绘模式' }, tabs, hint, list, more);
  return { root, reset() { expanded = false; lastFixed = null; backup = null; },
    sync(next, saved, busy) {
      draft = next;
      backup ||= { pool: saved.formRotation.pool, stars: saved.formRotation.stars };
      const active = strategy(next);
      const { pool, stars, enabled } = next.formRotation;
      for (const tab of tabs.children) tab.setAttribute('aria-pressed', String(tab.dataset.form === active));
      hint.textContent = active === 'interpret' ? '跟着词曲选取最动人的一瞬。多张时变化动作、机位和景别。'
        : !enabled ? '每张沿用同一种画法，构图随歌变化。'
        : !pool.length ? '至少选一种画法，或返回放弃修改。'
        : pool.length === 1 ? '只会画这一种。' : '勾选参与轮换，点星设为常画。' + (stars.length ? '其余偶尔画。' : '目前平等轮换。');
      list.hidden = active === 'interpret';
      for (const [i, { row, check, star, key }] of rows.entries()) {
        row.hidden = enabled && !expanded && i > 3 && !pool.includes(key);
        check.setAttribute('aria-pressed', String(enabled ? pool.includes(key) : key === next.artForm));
        check.toggleAttribute('data-default', !enabled && strategy(saved) === 'fixed' && key === saved.artForm);
        star.hidden = !enabled;
        star.textContent = stars.includes(key) ? '★' : '☆';
        star.setAttribute('aria-pressed', String(stars.includes(key)));
      }
      more.hidden = !enabled || modes.slice(4).every(([k]) => pool.includes(k));
      more.textContent = expanded ? '收起' : '更多画法';
      more.setAttribute('aria-expanded', String(expanded));
      for (const b of root.querySelectorAll('button')) b.disabled = busy;
    } };
}

export function extraFeedback(active, flip) {
  const tags = ['瞬间抓得好', '纸感舒服', '贴歌', '人物太抢', '像摆拍', '画面太满'];
  const box = el('details', { class: 'spm-feedback-more' }, el('summary', {}, '更多反馈'),
    el('div', { class: 'spm-taste-row' }, ...tags.map((tag, i) =>
      el('button', { type: 'button', class: 'spm-taste-chip ' + (i < 3 ? 'is-pos' : 'is-neg'),
        'aria-pressed': String(active.includes(tag)), onclick: () => void flip(tag) }, tag))));
  box.open = tags.some(t => active.includes(t));
  return box;
}
