import { api, el } from '../lib.js';
import { createScopedFeed } from './async-state.js';

// 基于统一原语 createScopedFeed：分页状态由当前片库/筛选归属键驱动，天然具备 AbortController、游标防环、去重与失败保旧列表。
export function createCinemaLibraryPagination({ scroller, grid, countNote, current, replace, scope, onFirst, card }) {
  const more = el('div', { class: 'sp-cin-more', 'aria-hidden': 'true' });
  const pageStatus = el('p', { class: 'sp-cin-note', role: 'status', tabindex: '-1' });
  const pageButton = el('button', { type: 'button', class: 'sp-cin-ghost', onclick: () => void loadLibrary(false) }, '加载更多');
  const pagination = el('div', { class: 'sp-cin-pagination' }, pageStatus, pageButton);
  const redraw = () => void loadLibrary(true, { redraw: true });
  const drawButton = el('button', { type: 'button', class: 'sp-cin-ghost', onclick: redraw }, '换一批影片');
  const drawStatus = el('span', { class: 'sp-cin-draw-status', role: 'status' });
  const drawTools = el('div', { class: 'sp-cin-draw', hidden: true }, drawButton, drawStatus);
  let totalCount = 0, drawState = '';

  function paintPagination() {
    const lib = current();
    const { sort, watchedFilter, genreFilter } = scope();
    drawTools.hidden = sort !== 'random';
    if (lib.loading) drawButton.setAttribute('aria-disabled', 'true');
    else drawButton.removeAttribute('aria-disabled');
    drawStatus.textContent = drawState === 'loading' ? '正在换一批…'
      : drawState === 'error' ? (lib.items.length ? '没换成，已保留这一批。' : '没换成，可以再试一次。') : '';
    const hadFocus = document.activeElement === pageButton;
    const message = drawState ? '' : lib.error
      ? (lib.items.length ? '下一页读不到，已保留这页之前的影片。' : '影片暂时读不到。')
      : lib.finished && !lib.items.length ? (watchedFilter || genreFilter ? '这个筛选下还没有影片' : '这个库还没有影片')
      : lib.finished && hadFocus ? '已到片库末尾' : '';
    pageStatus.textContent = message;
    pageStatus.hidden = !message;
    const retrying = lib.loading && hadFocus && pageButton.textContent === '重试';
    pageButton.textContent = lib.error || retrying ? '重试' : '加载更多';
    pageButton.hidden = Boolean(drawState) || lib.finished || (!lib.error && !retrying && !lib.items.length);
    if (lib.loading) pageButton.setAttribute('aria-disabled', 'true');
    else pageButton.removeAttribute('aria-disabled');
    if (hadFocus && pageButton.hidden && message) pageStatus.focus({ preventScroll: true });
  }

  const feed = createScopedFeed({
    keyOf: (it) => (it && it.id != null ? String(it.id) : null),
    fetchPage: async ({ key, cursor, signal }) => {
      const { active, sort, watchedFilter, genreFilter } = scope();
      if (!active) throw Object.assign(new Error('Inactive'), { name: 'AbortError' });
      const offset = cursor == null ? 0 : Number(cursor);
      const qs = new URLSearchParams({ sort, offset: String(offset), size: '60' });
      if (watchedFilter) qs.set('watched', watchedFilter);
      if (genreFilter) qs.set('genre', genreFilter);
      const r = await api(`/api/cinema/library/${encodeURIComponent(key.view)}?${qs.toString()}`, { signal });
      if (!Array.isArray(r.items) || !Number.isFinite(r.total)) throw new Error('Invalid cinema library page');
      totalCount = r.total;
      const nextOffset = offset + r.items.length;
      const hasMore = r.items.length > 0 && nextOffset < r.total;
      return { items: r.items, next: hasMore ? nextOffset : null, hasMore };
    },
    onChange: (st) => {
      const lib = current();
      lib.loading = st.status === 'loading' || st.status === 'loadingMore';
      lib.error = Boolean(st.error || st.errorMore);
      lib.finished = st.status === 'ready' && !st.hasMore && !st.errorMore;
      // On success the controls must describe the new wall, not the previous page.
      if (st.status !== 'ready' || lib.error) paintPagination();
    },
  });

  async function loadLibrary(reset, { auto = false, redraw: replaceRandom = false } = {}) {
    const { active, sort, watchedFilter, genreFilter } = scope();
    const lib0 = current();
    if (!lib0.view || !active || (replaceRandom && (sort !== 'random' || lib0.loading)) || (!reset && drawState)) return;
    if (reset) drawState = replaceRandom ? 'loading' : '';
    if (reset && !replaceRandom) {
      totalCount = 0;
      replace({ ...lib0, items: [], total: 0, loading: false, finished: false, error: false });
      grid.replaceChildren();
      countNote.textContent = '';
    }
    const key = reset ? { view: current().view, sort, watchedFilter, genreFilter } : feed.state().key;
    const res = reset ? await feed.reset(key) : await feed.more({ manual: !auto });
    if (!scope().active || res.stale) return;
    if (!res.ok) {
      if (replaceRandom) { drawState = 'error'; paintPagination(); }
      return;
    }
    const lib = current();
    if (replaceRandom) {
      drawState = '';
      lib.items = [];
      grid.replaceChildren();
    }
    if (!lib.items.length && res.added[0]) onFirst(res.added[0]);
    lib.items.push(...res.added);
    lib.total = totalCount;
    grid.append(...res.added.map(card));
    countNote.textContent = `${lib.total} 部`;
    paintPagination();
  }

  const observer = new IntersectionObserver((entries) => {
    if (entries.some((entry) => entry.isIntersecting)) void loadLibrary(false, { auto: true });
  }, { root: scroller, rootMargin: '600px 0px' });
  observer.observe(more);
  return {
    footer: pagination,
    drawTools, redraw, more,
    load: loadLibrary,
    dispose: () => { observer.disconnect(); feed.dispose(); },
  };
}
