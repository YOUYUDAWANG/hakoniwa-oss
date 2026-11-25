// 可以打字的下拉：输入框照常能手填，点开是一张候选列表（可分组，可带一项「留空」）。
// 列表里没有的名字照填的用，所以取不到候选时这个框仍然是一个普通输入框。
// 浮层用 popover 放进顶层：设置弹层里有滚动区，普通的绝对定位会被裁掉。
import { el, icon } from '../lib.js';

/** 候选分组 + 现在的筛选词和已填的值 → 要画的行。纯函数，tests/ui_combo_logic.mjs 直接测它。 */
export function comboRows(groups, { filter = '', value = '', emptyLabel = '' } = {}) {
  const q = String(filter || '').trim().toLowerCase();
  const current = String(value || '').trim();
  const seen = new Set();
  const clean = [];
  for (const g of groups || []) {
    const items = [];
    for (const raw of g?.items || []) {
      const name = String(raw || '').trim();
      if (!name || seen.has(name)) continue;
      seen.add(name);
      items.push(name);
    }
    if (items.length) clean.push({ label: g.label || '', items });
  }
  const rows = [];
  if (!q) {
    if (emptyLabel) rows.push({ kind: 'item', value: '', text: emptyLabel, empty: true, current: !current });
    // 已存的名字不在这次取到的列表里（列表没取全、或者是手填的）：也列出来，不让它凭空消失
    if (current && !seen.has(current)) rows.push({ kind: 'item', value: current, text: current, current: true });
  }
  const titled = clean.filter((g) => g.label).length > 1;
  for (const g of clean) {
    const hit = q ? g.items.filter((name) => name.toLowerCase().includes(q)) : g.items;
    if (!hit.length) continue;
    if (titled) rows.push({ kind: 'group', text: g.label });
    for (const name of hit) rows.push({ kind: 'item', value: name, text: name, current: name === current });
  }
  return { rows, total: seen.size, matched: rows.some((r) => r.kind === 'item' && !r.empty) };
}

let seq = 0;

/**
 * 把一个 input 包成下拉。返回 { node, setOptions }：
 * node 放进表单，setOptions(名字数组 或 [{label, items}]) 换候选。表单照旧读 input.value。
 */
export function combo(input, { emptyLabel = '', listLabel = '候选', loadingNote = '还没取到列表，可以直接填名字' } = {}) {
  const id = `ui-combo-${++seq}`;
  let groups = [];
  let open = false;
  let filter = '';
  let cursor = -1;
  let items = [];   // 现在画着的可选行（不含分组标题）

  const list = el('ul', { class: 'ui-combo-list', role: 'listbox', id: `${id}-list`, 'aria-label': listLabel });
  const note = el('p', { class: 'ui-combo-note' });
  const pop = el('div', { class: 'ui-combo-pop' }, list, note);
  const topLayer = typeof pop.showPopover === 'function';
  if (topLayer) pop.setAttribute('popover', 'manual');
  const toggle = el('button', { class: 'ui-combo-toggle', type: 'button', tabindex: '-1', 'aria-label': `展开${listLabel}` }, icon('chevronDown'));
  const node = el('span', { class: 'ui-combo' }, input, toggle, pop);
  input.setAttribute('role', 'combobox');
  input.setAttribute('aria-autocomplete', 'list');
  input.setAttribute('aria-expanded', 'false');
  input.setAttribute('aria-controls', `${id}-list`);

  const place = () => {
    if (!topLayer) return;
    const r = input.getBoundingClientRect();
    const vh = window.innerHeight;
    const vw = window.innerWidth;
    const below = vh - r.bottom - 12;
    const above = r.top - 12;
    const up = below < 200 && above > below;
    const width = Math.min(Math.max(r.width, 240), vw - 16);
    pop.style.inlineSize = `${width}px`;
    pop.style.left = `${Math.max(8, Math.min(r.left, vw - width - 8))}px`;
    pop.style.maxBlockSize = `${Math.max(120, Math.min(340, up ? above : below))}px`;
    pop.style.top = up ? 'auto' : `${r.bottom + 6}px`;
    pop.style.bottom = up ? `${vh - r.top + 6}px` : 'auto';
  };

  const paint = () => {
    const { rows, total, matched } = comboRows(groups, { filter, value: input.value, emptyLabel });
    items = [];
    const nodes = rows.map((row) => {
      if (row.kind === 'group') return el('li', { class: 'ui-combo-group', role: 'presentation' }, row.text);
      const i = items.length;
      const li = el('li', {
        class: `ui-combo-item${row.empty ? ' is-empty' : ''}`, role: 'option', id: `${id}-opt-${i}`,
        'aria-selected': row.current ? 'true' : 'false',
        // 行在 label 里面：不拦的话这一下点击会被转给输入框
        onclick: (e) => { e.preventDefault(); choose(row.value); },
        onpointermove: () => setCursor(i, { scroll: false }),
      }, el('span', {}, row.text), row.current ? icon('check') : null);
      items.push({ row, li });
      return li;
    });
    list.replaceChildren(...nodes);
    list.hidden = !nodes.length;
    note.textContent = !total ? loadingNote : (filter.trim() && !matched ? '列表里没有这个名字，会照你填的用' : '');
    if (cursor >= items.length) cursor = items.length - 1;
    setCursor(cursor, { scroll: true });
  };

  // 只滚列表自己：scrollIntoView 会连外面的弹层一起滚
  const reveal = (li, center) => {
    const a = li.getBoundingClientRect();
    const b = list.getBoundingClientRect();
    if (center) list.scrollTop += a.top - b.top - (b.height - a.height) / 2;
    else if (a.top < b.top) list.scrollTop -= b.top - a.top;
    else if (a.bottom > b.bottom) list.scrollTop += a.bottom - b.bottom;
  };

  const setCursor = (i, { scroll = true, center = false } = {}) => {
    cursor = i;
    items.forEach((it, n) => { if (n === i) it.li.dataset.cursor = '1'; else delete it.li.dataset.cursor; });
    const at = items[i];
    if (at) input.setAttribute('aria-activedescendant', at.li.id); else input.removeAttribute('aria-activedescendant');
    if (at && scroll) reveal(at.li, center);
  };

  const onOutside = (e) => { if (!node.contains(e.target)) hide(); };
  const onScroll = (e) => { if (!pop.contains(e.target)) place(); };

  const show = ({ keepFilter = false } = {}) => {
    if (!keepFilter) filter = '';
    if (!open) {
      open = true;
      node.dataset.open = '1';
      pop.dataset.open = '1';
      input.setAttribute('aria-expanded', 'true');
      if (topLayer) { try { pop.showPopover(); } catch { /* 不在文档里时不弹 */ } }
      document.addEventListener('pointerdown', onOutside, true);
      window.addEventListener('scroll', onScroll, true);
      window.addEventListener('resize', place);
    }
    cursor = -1;
    paint();
    place();   // 先定好高度，下面才滚得到已选的那一行
    if (!filter.trim()) setCursor(items.findIndex((it) => it.row.current), { center: true });
    else if (items.length) setCursor(0);
  };

  function hide() {
    if (!open) return;
    open = false;
    delete node.dataset.open;
    delete pop.dataset.open;
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute('aria-activedescendant');
    if (topLayer) { try { pop.hidePopover(); } catch { /* 已经收了 */ } }
    document.removeEventListener('pointerdown', onOutside, true);
    window.removeEventListener('scroll', onScroll, true);
    window.removeEventListener('resize', place);
  }

  function choose(value) {
    input.value = value;
    input.dispatchEvent(new Event('change', { bubbles: true }));
    hide();
  }

  // 只认真的按下：点字段名时浏览器转给输入框的那一下点击不展开
  input.addEventListener('pointerdown', () => { if (!open) show(); });
  input.addEventListener('input', () => { filter = input.value; show({ keepFilter: true }); });
  input.addEventListener('blur', hide);
  input.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return;   // 输入法选字的回车和方向键不算
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (!open) { show(); return; }
      if (!items.length) return;
      const step = e.key === 'ArrowDown' ? 1 : -1;
      setCursor(Math.max(0, Math.min(items.length - 1, cursor + step)));
    } else if (e.key === 'Enter' && open) {
      e.preventDefault();   // 展开着时回车是选这一行，不是提交表单
      if (items[cursor]) choose(items[cursor].row.value); else hide();
    } else if (e.key === 'Escape' && open) {
      e.preventDefault();   // 只收下拉，不连外面的弹层一起关
      e.stopPropagation();
      hide();
    }
  });
  // 在浮层上按下不抢焦点：焦点留在输入框，才不会一点就因为失焦收起
  pop.addEventListener('pointerdown', (e) => e.preventDefault());
  toggle.addEventListener('pointerdown', (e) => e.preventDefault());
  toggle.addEventListener('click', (e) => {
    e.preventDefault();
    if (open) { hide(); return; }
    input.focus();
    show();
  });

  return {
    node,
    setOptions(next) {
      const arr = Array.isArray(next) ? next : [];
      groups = arr.length && typeof arr[0] === 'object' && arr[0] !== null ? arr : [{ label: '', items: arr }];
      if (open) { paint(); place(); }
    },
  };
}
