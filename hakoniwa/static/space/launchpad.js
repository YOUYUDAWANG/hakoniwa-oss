// 启动台（2026-11-22）：顶栏只留每天用的几页，其余的页收在这里，一格一页。
// 设计说明：「这个二级菜单 我觉得可以做一个像是启动台那样的东西 把像是看图片 这个成长页 还有看视频之类的功能都收进去
// 这样比较清爽一些 把首页的这些功能也都给它分一分级」。哪几页留在顶栏、怎么分组是 agent 定的（space-shell.js 的 TOP_POSTURE_IDS、LAUNCH_GROUPS）。
// 样子照 user-taste「箱庭新空间」：壁纸还在，上面压一层虚化的暗纱；没有卡片和边框，图标是白色线条、垫一个 10% 白的圆。
// 打字就是筛选，回车进第一个，方向键挪，Esc 或点空白处收起。
import { el } from '../lib.js';
import { spIcon } from './space-icons.js';

/**
 * @param getGroups () => [{label, items: [{id, label, icon, chord, current}]}]：每次打开时现取
 * @param onPick    (id) => void：点了哪一页
 */
export function createLaunchpad({ getGroups, onPick }) {
  let open = false;
  let lastFocus = null;
  const search = el('input', { class: 'sp-launch-search', type: 'text', placeholder: '找一页', 'aria-label': '找一页', autocomplete: 'off', spellcheck: 'false' });
  const body = el('div', { class: 'sp-launch-body' });
  const empty = el('p', { class: 'sp-launch-empty', hidden: true }, '没有这一页');
  const root = el('div', { class: 'sp-launchpad', hidden: true, role: 'dialog', 'aria-modal': 'true', 'aria-label': '启动台' },
    el('div', { class: 'sp-launch-inner' }, search, body, empty));

  const tiles = () => [...body.querySelectorAll('.sp-launch-tile:not([hidden])')];
  const pick = (id) => { close({ restoreFocus: false }); onPick(id); };

  function render() {
    body.replaceChildren(...getGroups().map((g) => el('section', { class: 'sp-launch-group' },
      el('h3', { class: 'sp-launch-head' }, g.label),
      el('div', { class: 'sp-launch-grid' }, ...g.items.map((it) => el('button', {
        type: 'button', class: `sp-launch-tile${it.current ? ' is-current' : ''}`, 'data-launch': it.id, 'data-name': it.label,
        'aria-current': it.current ? 'page' : null, title: it.chord ? `${it.label}（按 ${it.chord}）` : it.label,
        onclick: () => pick(it.id),
      }, el('span', { class: 'sp-launch-ico' }, spIcon(it.icon)), el('span', { class: 'sp-launch-name' }, it.label)))))));
  }

  function filter() {
    const q = search.value.trim().toLowerCase();
    let shown = 0;
    for (const t of body.querySelectorAll('.sp-launch-tile')) {
      const hit = !q || t.dataset.name.toLowerCase().includes(q) || t.dataset.launch.includes(q);
      t.hidden = !hit;
      if (hit) shown += 1;
    }
    for (const g of body.querySelectorAll('.sp-launch-group')) g.hidden = !g.querySelector('.sp-launch-tile:not([hidden])');
    empty.hidden = shown > 0;
  }
  search.addEventListener('input', filter);

  // 方向键按屏幕上的位置挪：左右是前后一格，上下找上一行、下一行里横向最近的那格
  function move(from, key) {
    const list = tiles();
    if (!list.length) return;
    const i = list.indexOf(from);
    if (i < 0) { list[0].focus(); return; }
    if (key === 'ArrowRight' || key === 'ArrowLeft') { list[(i + (key === 'ArrowRight' ? 1 : -1) + list.length) % list.length].focus(); return; }
    const here = from.getBoundingClientRect();
    const down = key === 'ArrowDown';
    const rows = list.map((t) => ({ t, r: t.getBoundingClientRect() })).filter(({ r }) => (down ? r.top > here.top + 4 : r.top < here.top - 4));
    if (!rows.length) { if (!down) search.focus(); return; }
    const edge = down ? Math.min(...rows.map(({ r }) => r.top)) : Math.max(...rows.map(({ r }) => r.top));
    rows.filter(({ r }) => Math.abs(r.top - edge) < 4).sort((a, b) => Math.abs(a.r.left - here.left) - Math.abs(b.r.left - here.left))[0].t.focus();
  }

  /** 开着的时候壳把按键先交到这里；返回 true 表示这一下已经用掉了。 */
  function key(e) {
    if (!open) return false;
    if (e.key === 'Escape') { e.preventDefault(); close(); return true; }
    if (e.isComposing || e.metaKey || e.ctrlKey || e.altKey) return true;   // 开着的时候不让底下的页面抢快捷键
    const onTile = document.activeElement?.classList?.contains('sp-launch-tile') ? document.activeElement : null;
    if (e.key === 'Enter' && !onTile) { e.preventDefault(); const first = tiles()[0]; if (first) pick(first.dataset.launch); return true; }
    if (e.key.startsWith('Arrow')) {
      if (!onTile && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) return true;   // 在搜索框里左右是挪光标
      e.preventDefault();
      if (onTile) move(onTile, e.key); else if (e.key === 'ArrowDown') tiles()[0]?.focus();
      return true;
    }
    if (e.key === 'Tab') return true;
    if (onTile && e.key.length === 1 && e.key !== ' ') search.focus();   // 在格子上直接打字：接着筛选
    return true;
  }

  const onHashChange = () => close({ restoreFocus: false });

  function show() {
    if (open) return;
    open = true;
    lastFocus = document.activeElement;
    search.value = '';
    render();
    filter();
    root.hidden = false;
    window.addEventListener('hashchange', onHashChange);
    requestAnimationFrame(() => { root.classList.add('is-open'); search.focus({ preventScroll: true }); });
  }
  function close({ restoreFocus = true } = {}) {
    if (!open) return;
    open = false;
    window.removeEventListener('hashchange', onHashChange);
    root.classList.remove('is-open');
    root.hidden = true;
    if (restoreFocus) lastFocus?.focus?.({ preventScroll: true });
    lastFocus = null;
  }
  root.addEventListener('click', (e) => { if (!e.target.closest('.sp-launch-tile, .sp-launch-search')) close(); });

  return { root, open: show, close, toggle: () => (open ? close() : show()), isOpen: () => open, key };
}
