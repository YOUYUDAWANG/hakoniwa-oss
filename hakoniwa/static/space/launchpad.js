// 启动台（2026-11-22）：顶栏只留每天用的几页，其余的页收在这里，一格一页。
// 设计约定：「这个二级菜单 我觉得可以做一个像是启动台那样的东西 把像是看图片 这个成长页 还有看视频之类的功能都收进去
// 这样比较清爽一些 把首页的这些功能也都给它分一分级」。现行入口顺序按 2026-12-01 用户选的方案 A，见 space-postures.js。
// 样子照 user-taste「箱庭新空间」：壁纸还在，上面压一层虚化的暗纱；没有卡片和边框，图标是白色线条、垫一个 10% 白的圆。
// 打字就是筛选，回车进第一个，方向键挪，Esc 或点空白处收起。
import { el } from '../lib.js';
import { spIcon } from './space-icons.js';
import { createImeTracker, isImeProtected } from './overlay-primitives.js';

/**
 * @param getGroups       () => [{label, items: [{id, label, icon, chord, current, keywords?}]}]：未搜索时的默认分组
 * @param getSearchGroups () => [{label, items: [...]}]：输入筛选词时覆盖的全部页面与子页（可选，缺省退回 getGroups）
 * @param onPick          (id) => void：点了哪一页
 */
export function createLaunchpad({ getGroups, getSearchGroups = null, onPick }) {
  let open = false;
  let showFrame = 0;
  let lastFocus = null;
  let renderedScope = '';
  let filteredValue = null;
  const search = el('input', { class: 'sp-launch-search', type: 'text', placeholder: '找一页', 'aria-label': '找一页', autocomplete: 'off', spellcheck: 'false' });
  const ime = createImeTracker(search);
  const body = el('div', { class: 'sp-launch-body' });
  const empty = el('p', { class: 'sp-launch-empty', hidden: true }, '没有这一页');
  const root = el('div', { class: 'sp-launchpad', hidden: true, role: 'dialog', 'aria-modal': 'true', 'aria-label': '启动台' },
    el('div', { class: 'sp-launch-inner' }, search, body, empty));

  const tiles = () => [...body.querySelectorAll('.sp-launch-tile:not([hidden])')];
  const pick = (id) => { close({ restoreFocus: false }); onPick(id); };

  function renderScope(scope) {
    renderedScope = scope;
    const groups = (scope === 'all' && typeof getSearchGroups === 'function') ? getSearchGroups() : getGroups();
    body.replaceChildren(...groups.map((g) => el('section', { class: 'sp-launch-group' },
      el('h3', { class: 'sp-launch-head' }, g.label),
      el('div', { class: 'sp-launch-grid' }, ...g.items.map((it) => el('button', {
        type: 'button', class: `sp-launch-tile${it.current ? ' is-current' : ''}`, 'data-launch': it.id, 'data-name': it.label,
        'data-keywords': it.keywords || '',
        'aria-current': it.current ? 'page' : null, title: it.chord ? `${it.label}（按 ${it.chord}）` : it.label,
        onclick: () => pick(it.id),
      }, el('span', { class: 'sp-launch-ico' }, spIcon(it.icon)), el('span', { class: 'sp-launch-name' }, it.label)))))));
  }

  function filter() {
    if (!open || ime.isComposing() || filteredValue === search.value) return;
    filteredValue = search.value;
    const words = filteredValue.toLowerCase().split(/\s+/u).filter(Boolean);
    const wantScope = words.length && typeof getSearchGroups === 'function' ? 'all' : 'default';
    if (renderedScope !== wantScope) renderScope(wantScope);
    let shown = 0;
    for (const t of body.querySelectorAll('.sp-launch-tile')) {
      const hay = `${t.dataset.name || ''} ${t.dataset.launch || ''} ${t.dataset.keywords || ''}`.toLowerCase();
      const hit = words.every((word) => hay.includes(word));
      t.hidden = !hit;
      if (hit) shown += 1;
    }
    for (const g of body.querySelectorAll('.sp-launch-group')) g.hidden = !g.querySelector('.sp-launch-tile:not([hidden])');
    empty.hidden = shown > 0;
  }
  search.addEventListener('compositionend', filter);
  search.addEventListener('input', (e) => { if (!e.isComposing) filter(); });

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
    if (isImeProtected(e, ime)) return true;   // 让 Esc 留给输入法候选，不关启动台
    if (e.key === 'Escape') { e.preventDefault(); close(); return true; }
    if (e.metaKey || e.ctrlKey || e.altKey) return true;   // 开着的时候不让底下的页面抢快捷键
    const onTile = document.activeElement?.classList?.contains('sp-launch-tile') ? document.activeElement : null;
    if (e.key === 'Enter' && !onTile) { e.preventDefault(); const first = tiles()[0]; if (first) pick(first.dataset.launch); return true; }
    if (e.key.startsWith('Arrow')) {
      if (!onTile && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) return true;   // 在搜索框里左右是挪光标
      e.preventDefault();
      if (onTile) move(onTile, e.key); else if (e.key === 'ArrowDown') tiles()[0]?.focus();
      return true;
    }
    if (e.key === 'Tab') {
      e.preventDefault();
      const items = [search, ...tiles()];
      const current = items.indexOf(document.activeElement);
      const next = current < 0 ? (e.shiftKey ? items.length - 1 : 0)
        : (current + (e.shiftKey ? -1 : 1) + items.length) % items.length;
      items[next].focus();
      return true;
    }
    if (onTile && e.key.length === 1 && e.key !== ' ') search.focus();   // 在格子上直接打字：接着筛选
    return true;
  }

  const onHashChange = () => close({ restoreFocus: false });

  function show() {
    if (open) return;
    open = true;
    lastFocus = document.activeElement;
    search.value = '';
    filteredValue = null;
    renderScope('default');
    filter();
    root.hidden = false;
    root.scrollTop = 0;
    window.addEventListener('hashchange', onHashChange);
    showFrame = requestAnimationFrame(() => {
      showFrame = 0;
      root.classList.add('is-open');
      search.focus({ preventScroll: true });
    });
  }
  function close({ restoreFocus = true } = {}) {
    if (!open) return;
    open = false;
    cancelAnimationFrame(showFrame);
    showFrame = 0;
    window.removeEventListener('hashchange', onHashChange);
    if (root.contains(document.activeElement)) document.activeElement.blur?.();
    root.classList.remove('is-open');
    root.hidden = true;
    if (restoreFocus && lastFocus && lastFocus !== document.body) lastFocus.focus?.({ preventScroll: true });
    lastFocus = null;
  }
  root.addEventListener('click', (e) => { if (!e.target.closest('.sp-launch-tile, .sp-launch-search')) close(); });

  return { root, open: show, close, toggle: () => (open ? close() : show()), isOpen: () => open, key };
}
