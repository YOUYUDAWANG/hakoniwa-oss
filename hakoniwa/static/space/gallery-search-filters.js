import { el } from '../lib.js';

const PIXIV_FILTERS = [
  ['sort', '排序', [['popular_desc', '热门'], ['date_desc', '最新'], ['date_asc', '最早']]],
  ['since', '时间', [['', '不限'], ['1d', '一天内'], ['1w', '一周内'], ['1m', '一个月内'], ['6m', '半年内'], ['1y', '一年内']]],
  ['min_bm', '收藏', [['', '不限'], ['100', '≥ 100'], ['500', '≥ 500'], ['1000', '≥ 1000'], ['5000', '≥ 5000'], ['10000', '≥ 1 万']]],
  ['target', '匹配', [['tag', '标签部分一致'], ['exact', '标签完全一致'], ['text', '标题和说明']]],
  ['no_ai', 'AI', [['', '照常'], ['1', '排除']]],
];

// Render the rail only when the search opens or a choice is made, not when suggestions arrive.
export function renderGallerySearchFilters({ container, source, options, openMenu, onChange }) {
  container.hidden = source !== 'pixiv';
  if (container.hidden) return;
  container.replaceChildren(...PIXIV_FILTERS.map(([key, title, choices]) => {
    const current = choices.find(([value]) => value === options[key]) || choices[0];
    return el('button', {
      type: 'button', class: 'gx-token' + (current[0] ? ' is-set' : ''), 'aria-haspopup': 'menu',
      onclick: ({currentTarget}) => {
        const rect = currentTarget.getBoundingClientRect();
        const items = choices.map(([value, label]) => ({
          label: (value === options[key] ? '✓ ' : '　') + label,
          run: () => onChange(key, value),
        }));
        openMenu(items, rect.left, rect.bottom + 6, currentTarget);
      },
    }, title + '：' + current[1]);
  }));
}
