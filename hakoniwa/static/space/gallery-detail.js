// 大图下方的一体化 PinPix 详情与无限相似瀑布流（作者行 + 关注、简介、双语标签、同画师作品、多列无限相似作品）。
import { el } from '../lib.js';
import { spIcon } from './space-icons.js';
import {
  tileRatio,
  syncGalleryInfoSize,
  loadGalleryRelatedPage,
  loadGalleryAuthor,
  loadGalleryAuthorWorks,
  setGalleryAuthorFollow,
} from './gallery-remote.js';

const EMPTY_PAGE_LIMIT = 3;

function itemKey(item) {
  if (!item) return '';
  return item.kind === 'remote' ? `${item.source}:${item.id}` : `${item.kind}:${item.localKey || item.id || item.src || ''}`;
}

function normalizedTagItems(item, wallTags) {
  if (Array.isArray(item.tag_items) && item.tag_items.length) {
    return item.tag_items.map((t) => ({
      name: String(t?.name || '').trim(),
      translated: String(t?.translated || '').trim(),
    })).filter((t) => t.name);
  }
  const raw = (item.tags || []).length ? item.tags : wallTags;
  return raw.map((name) => ({ name: String(name || '').trim(), translated: '' })).filter((t) => t.name);
}

/**
 * 创建大图下方的一体化详情区。
 * @param {object} opts
 */
export function createGalleryDetail({
  viewer,
  viewerImg,
  getPrefs,
  isAllowed,
  pagesOf,
  makeImage,
  onSearchTag,
  onTagMenu,
  onOpenAuthor,
  onFollowChanged,
  onDrill,
  onOpenRelatedGrid,
  onCardMenu,
  toast,
}) {
  const handle = el('div', { class: 'gx-detail-handle', 'aria-hidden': 'true' });
  const infoAside = el('aside', { class: 'gx-info', hidden: true, 'aria-label': '作品信息' });

  const authorMoreBtn = el('button', { type: 'button', class: 'gx-detail-more' }, '查看全部');
  const authorStrip = el('div', { class: 'gx-author-strip' });
  const authorSection = el('section', { class: 'gx-author-works', hidden: true, 'aria-label': '作者的其他作品' },
    el('div', { class: 'gx-detail-head' }, el('span', { class: 'gx-detail-head-title' }, '作者的其他作品'), authorMoreBtn),
    authorStrip,
  );

  const relatedAllBtn = el('button', { type: 'button', class: 'gx-related-all', onclick: () => onOpenRelatedGrid?.() }, '在网格里看全部');
  const relatedGrid = el('div', { class: 'gx-related-masonry' });
  const relatedFoot = el('div', { class: 'gx-related-foot' });
  const relatedSentinel = el('div', { class: 'gx-related-sentinel', 'aria-hidden': 'true' });
  const relatedSection = el('section', { class: 'gx-related', hidden: true, 'aria-label': '更多相似作品' },
    el('div', { class: 'gx-detail-head' }, el('span', { class: 'gx-detail-head-title' }, '更多相似作品'), relatedAllBtn),
    relatedGrid,
    relatedFoot,
    relatedSentinel,
  );

  const root = el('div', { class: 'gx-detail', hidden: true }, handle, infoAside, authorSection, relatedSection);
  root.addEventListener('click', (ev) => ev.stopPropagation());
  root.addEventListener('pointerdown', (ev) => ev.stopPropagation());

  let curItem = null;
  let curKey = '';
  let infoVisible = false;
  let detailGen = 0;

  let authorReqFor = '';
  let authorDetail = null;
  let authorItems = [];
  let authorFollowBusy = false;
  let authorFollowRevision = 0;
  let followBtnRef = null;
  let authorAvatarRef = null;
  let authorCountRef = null;

  let relatedFor = '';
  let relatedItems = [];
  let relatedIds = new Set();
  let relatedCursors = new Set();
  let relatedNext = '';
  let relatedLoading = false;
  let relatedFailed = false;
  let relatedEmptyPages = 0;
  let relatedColEls = [];
  let relatedColHeights = [];
  let relatedCols = 0;
  let relatedTiles = [];

  const authorCache = new Map();

  function columnCount() {
    const w = viewer.clientWidth || window.innerWidth || 1200;
    const prefCols = getPrefs?.()?.columns || 0;
    if (prefCols >= 2) return Math.min(prefCols, Math.max(2, Math.floor(w / 160)));
    return Math.max(2, Math.min(6, Math.round(w / 220)));
  }

  function layoutRelatedGrid(force = true) {
    const n = columnCount();
    if (!force && n === relatedCols) return;
    relatedCols = n;
    relatedColEls = Array.from({ length: n }, () => el('div', { class: 'gx-related-col' }));
    relatedColHeights = new Array(n).fill(0);
    relatedGrid.style.setProperty('--gx-rel-cols', String(n));
    relatedGrid.replaceChildren(...relatedColEls);
    appendRelatedTiles(relatedTiles);
  }

  function appendRelatedTiles(list) {
    if (!relatedColEls.length) { layoutRelatedGrid(true); return; }
    for (const tile of list) {
      let k = 0;
      for (let i = 1; i < relatedColEls.length; i += 1) {
        if (relatedColHeights[i] < relatedColHeights[k] - 0.001) k = i;
      }
      relatedColEls[k].append(tile);
      relatedColHeights[k] += Number(tile.dataset.ratio) || 1;
    }
  }

  function buildRelatedTile(item, idx) {
    const prefs = getPrefs?.() || {};
    const ratio = tileRatio(item);
    const btn = el('button', {
      type: 'button',
      class: `gx-related-tile${item.faved && prefs.badge_saved !== false ? ' is-faved' : ''}`,
      'aria-label': item.name || '相似作品',
      style: `aspect-ratio: 1000 / ${Math.round(ratio * 1000)}`,
      'data-ratio': String(ratio),
      onclick: () => onDrill?.(relatedItems, idx, `相似：${curItem?.name || '作品'}`),
      oncontextmenu: (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        onCardMenu?.(item, ev.clientX, ev.clientY);
      },
    },
      makeImage(item.src, { referrerpolicy: 'no-referrer' }),
      item.ugoira ? el('span', { class: 'sp-wall-badge is-anim' }, '动图') : null,
      item.pages > 1 ? el('span', { class: 'sp-wall-badge is-pages num' }, spIcon('image'), `1/${item.pages}`) : null,
      item.ai && prefs.badge_ai !== false ? el('span', { class: 'sp-wall-badge is-ai num' }, 'AI') : null,
    );
    return btn;
  }

  function makeAvatar(url, name) {
    const fallbackText = String(name || '?').trim().slice(0, 1).toUpperCase() || '?';
    const wrap = el('span', { class: 'gx-author-avatar', 'aria-hidden': 'true' });
    if (url) {
      const img = el('img', { src: url, alt: '', referrerpolicy: 'no-referrer', decoding: 'async' });
      img.onerror = () => { wrap.replaceChildren(el('span', { class: 'gx-author-initial' }, fallbackText)); };
      wrap.append(img);
    } else {
      wrap.append(el('span', { class: 'gx-author-initial' }, fallbackText));
    }
    return wrap;
  }

  function syncFollowButton(followed, busy = false) {
    if (!followBtnRef) return;
    followBtnRef.disabled = busy;
    followBtnRef.classList.toggle('is-followed', Boolean(followed));
    followBtnRef.classList.toggle('is-busy', Boolean(busy));
    followBtnRef.textContent = busy ? '…' : (followed ? '已关注' : '关注');
    followBtnRef.setAttribute('aria-pressed', String(Boolean(followed)));
  }

  async function toggleFollow() {
    const item = curItem;
    if (!item || item.kind !== 'remote' || item.source !== 'pixiv' || !item.author_id || authorFollowBusy) return;
    const aid = item.author_id;
    const prev = Boolean(authorDetail?.followed ?? item.author_followed);
    const want = !prev;
    authorFollowBusy = true;
    syncFollowButton(want, true);
    try {
      const prefs = getPrefs?.() || {};
      const next = await setGalleryAuthorFollow(aid, want, Boolean(prefs.private_fav));
      item.author_followed = next;
      if (curItem?.author_id === aid) {
        authorFollowRevision += 1;
        curItem.author_followed = next;
      }
      if (authorDetail && authorDetail.id === aid) authorDetail.followed = next;
      if (authorCache.has(aid)) authorCache.set(aid, { ...authorCache.get(aid), followed: next });
      onFollowChanged?.(aid, next);
      toast?.(next ? `已关注 ${item.author || '画师'}` : `已取消关注 ${item.author || '画师'}`);
    } catch (err) {
      toast?.(err?.message || (want ? '关注没成' : '取消关注没成'), 'error');
    } finally {
      authorFollowBusy = false;
      if (curItem?.author_id === aid) syncFollowButton(Boolean(authorDetail?.followed ?? curItem.author_followed), false);
    }
  }

  function renderInfoBody(item) {
    followBtnRef = null;
    authorAvatarRef = null;
    authorCountRef = null;
    infoAside.dataset.item = item.kind === 'remote' ? `${item.source}:${item.id}` : '';
    const pages = pagesOf(item).length;
    const sourceLabel = item.kind === 'remote'
      ? (item.source === 'pixiv' ? 'pixiv' : '拼趣')
      : item.kind === 'draw'
        ? '画作'
        : item.kind === 'atelier'
          ? (item.isSongArt ? '曲绘' : '画作')
          : item.kind === 'render'
            ? 'Colab'
            : (item.themeLabel ? `壁纸 · ${item.themeLabel}` : '壁纸');
    const wallTags = item.kind === 'wall'
      ? [item.themeLabel, ...(item.cast ? item.cast.split(/\s*·\s*/).filter(Boolean) : [])].filter((v, i, arr) => v && arr.indexOf(v) === i)
      : [];
    const tags = normalizedTagItems(item, wallTags);

    let authorRow = null;
    if (item.kind === 'remote' && (item.author || item.author_id)) {
      const isPixiv = item.source === 'pixiv' && Boolean(item.author_id);
      const cached = isPixiv ? authorCache.get(item.author_id) : null;
      const avatarUrl = cached?.avatar || item.author_avatar || '';
      const followed = cached ? Boolean(cached.followed) : Boolean(item.author_followed);
      const countText = cached ? `${(cached.total_illusts || 0) + (cached.total_manga || 0)} 件作品` : '';
      authorAvatarRef = makeAvatar(avatarUrl, item.author);
      authorCountRef = el('span', { class: 'gx-author-count', hidden: !countText }, countText);
      const authorBtn = isPixiv
        ? el('button', {
          type: 'button',
          class: 'gx-author-btn',
          onclick: () => onOpenAuthor?.({ id: item.author_id, name: item.author, avatar: avatarUrl, followed }),
        }, authorAvatarRef, el('span', { class: 'gx-author-meta' }, el('strong', {}, item.author || `画师 ${item.author_id}`), authorCountRef))
        : el('div', { class: 'gx-author-static' }, authorAvatarRef, el('span', { class: 'gx-author-meta' }, el('strong', {}, item.author)));
      if (isPixiv) {
        followBtnRef = el('button', {
          type: 'button',
          class: 'gx-follow-btn',
          onclick: () => { void toggleFollow(); },
        });
        syncFollowButton(followed, false);
      }
      authorRow = el('div', { class: 'gx-author-row' }, authorBtn, followBtnRef);
    }

    let captionBlock = null;
    const cap = String(item.caption || '').trim();
    if (cap) {
      const capEl = el('p', { class: 'gx-caption' }, cap);
      const needFold = cap.length > 110 || cap.split('\n').length > 3;
      if (needFold) {
        capEl.classList.add('is-clamped');
        const toggleBtn = el('button', {
          type: 'button',
          class: 'gx-caption-toggle',
          onclick: () => {
            const clamped = capEl.classList.toggle('is-clamped');
            toggleBtn.textContent = clamped ? '展开简介' : '收起';
          },
        }, '展开简介');
        captionBlock = el('div', { class: 'gx-caption-wrap' }, capEl, toggleBtn);
      } else {
        captionBlock = el('div', { class: 'gx-caption-wrap' }, capEl);
      }
    }

    const tagButtons = tags.map((t) => {
      const hasTr = Boolean(t.translated && t.translated !== t.name);
      const btn = el('button', {
        type: 'button',
        class: 'gx-tag',
        onclick: () => onSearchTag?.(t.name, { exact: item.kind === 'remote' && item.source === 'pixiv' }),
        oncontextmenu: (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          onTagMenu?.(t, ev.clientX, ev.clientY, btn);
        },
      }, ...(hasTr
        ? [el('span', { class: 'gx-tag-name' }, t.name), el('span', { class: 'gx-tag-sep', 'aria-hidden': 'true' }, '·'), el('span', { class: 'gx-tag-tr' }, t.translated)]
        : [t.name]));
      let lpTimer = 0;
      btn.addEventListener('pointerdown', (ev) => {
        if (ev.pointerType === 'mouse') return;
        clearTimeout(lpTimer);
        lpTimer = setTimeout(() => { onTagMenu?.(t, ev.clientX, ev.clientY, btn); }, 460);
      });
      for (const evName of ['pointerup', 'pointercancel', 'pointermove']) {
        btn.addEventListener(evName, () => clearTimeout(lpTimer));
      }
      return btn;
    });

    const row = (k, v) => (v ? el('div', { class: 'gx-info-row' }, el('span', {}, k), el('b', {}, v)) : null);
    const metaRows = [
      row('来源', sourceLabel),
      item.loc ? row('场景', item.loc) : null,
      el('div', { class: 'gx-info-row', hidden: true }, el('span', {}, '尺寸'), el('b', { 'data-gx-image-size': '' })),
      item.kind === 'render' && item.bytes ? row('大小', `${(item.bytes / 1e6).toFixed(1)} MB`) : null,
      item.kind === 'render' && item.at ? row('时间', new Date(item.at).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' })) : null,
      pages > 1 ? row('页数', `${pages} 张`) : null,
      item.ai ? row('标识', 'AI 生成') : null,
    ].filter(Boolean);

    infoAside.replaceChildren(...[
      authorRow,
      el('h3', { class: 'gx-detail-title' }, item.name || '（无题）'),
      captionBlock,
      tagButtons.length ? el('div', { class: 'gx-info-tags' }, ...tagButtons) : null,
      metaRows.length ? el('div', { class: 'gx-info-meta' }, ...metaRows) : null,
    ].filter(Boolean));
    syncGalleryInfoSize(infoAside, item, viewerImg);
  }

  function renderAuthorStrip(list, item) {
    if (!list.length) {
      authorSection.hidden = true;
      authorStrip.replaceChildren();
      return;
    }
    authorSection.hidden = false;
    authorMoreBtn.onclick = () => onOpenAuthor?.({
      id: item.author_id,
      name: item.author,
      avatar: authorDetail?.avatar || item.author_avatar || '',
      followed: Boolean(authorDetail?.followed ?? item.author_followed),
    });
    authorStrip.replaceChildren(...list.slice(0, 18).map((it, idx) => el('button', {
      type: 'button',
      class: 'gx-author-thumb',
      'aria-label': it.name || '作者作品',
      onclick: () => onDrill?.(list, idx, `${item.author || '画师'} 的作品`),
      oncontextmenu: (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        onCardMenu?.(it, ev.clientX, ev.clientY);
      },
    },
      makeImage(it.src, { referrerpolicy: 'no-referrer' }),
      it.pages > 1 ? el('span', { class: 'sp-wall-badge is-pages num' }, `1/${it.pages}`) : null,
    )));
  }

  async function loadAuthorSection(item, gen) {
    if (!item || item.kind !== 'remote' || item.source !== 'pixiv' || !item.author_id) {
      authorSection.hidden = true;
      return;
    }
    const aid = item.author_id;
    const key = `${curKey}:${aid}`;
    if (authorReqFor === key) return;
    authorReqFor = key;
    authorItems = [];
    authorSection.hidden = true;
    const cached = authorCache.get(aid);
    if (cached) authorDetail = cached;

    const readFollowRevision = authorFollowRevision;
    const detailJob = cached ? Promise.resolve(cached) : loadGalleryAuthor(aid).catch(() => null);
    const worksJob = loadGalleryAuthorWorks(aid, { mode: 'all' }).catch(() => null);
    const [fetched, works] = await Promise.all([detailJob, worksJob]);
    if (gen !== detailGen || itemKey(curItem) !== curKey) return;
    if (fetched) {
      // Profile metadata can arrive after a confirmed follow from either view.
      const detail = readFollowRevision !== authorFollowRevision
        ? { ...fetched, followed: Boolean(curItem.author_followed) } : fetched;
      authorCache.set(aid, detail);
      authorDetail = detail;
      item.author_followed = Boolean(detail.followed);
      if (detail.avatar && !item.author_avatar && authorAvatarRef) {
        item.author_avatar = detail.avatar;
        const freshAvatar = makeAvatar(detail.avatar, detail.name || item.author);
        authorAvatarRef.replaceWith(freshAvatar);
        authorAvatarRef = freshAvatar;
      }
      if (authorCountRef) {
        const total = (detail.total_illusts || 0) + (detail.total_manga || 0);
        if (total > 0) { authorCountRef.textContent = `${total} 件作品`; authorCountRef.hidden = false; }
      }
      syncFollowButton(Boolean(detail.followed), authorFollowBusy);
    }
    if (works && Array.isArray(works.items)) {
      authorItems = works.items.filter((it) => it.id !== item.id && isAllowed(it));
      renderAuthorStrip(authorItems, item);
    }
  }

  function renderRelatedFooter(msg = '', { retry = false, loadMore = false } = {}) {
    if (!msg && !retry && !loadMore) {
      relatedFoot.replaceChildren();
      return;
    }
    const nodes = [];
    if (msg) nodes.push(el('p', { class: 'gx-related-empty', role: retry ? 'status' : null }, msg));
    if (retry) {
      nodes.push(el('button', {
        type: 'button',
        class: 'sp-chip-btn',
        onclick: () => { void loadRelated({ more: relatedItems.length > 0, manual: true }); },
      }, '重试相似作品'));
    } else if (loadMore) {
      nodes.push(el('button', {
        type: 'button',
        class: 'sp-chip-btn',
        onclick: () => { void loadRelated({ more: true, manual: true }); },
      }, '加载更多相似作品'));
    }
    relatedFoot.replaceChildren(...nodes);
  }

  async function loadRelated({ more = false, manual = false, viewedIds = [] } = {}) {
    const item = curItem;
    if (!item || item.kind !== 'remote') { relatedSection.hidden = true; return; }
    relatedSection.hidden = false;
    const key = itemKey(item);
    if (more && (relatedLoading || !relatedNext || (relatedFailed && !manual))) return;
    if (!more && relatedFor === key && !relatedFailed && (relatedLoading || relatedItems.length > 0)) return;
    const gen = detailGen;
    if (!more) {
      relatedFor = key;
      relatedItems = [];
      relatedTiles = [];
      relatedIds = new Set([item.id]);
      relatedCursors = new Set();
      relatedNext = '';
      relatedEmptyPages = 0;
      relatedFailed = false;
      relatedCols = 0;
      layoutRelatedGrid(true);
      renderRelatedFooter('正在找相似的…');
    } else {
      relatedFailed = false;
      renderRelatedFooter('正在加载更多相似作品…');
    }
    relatedLoading = true;
    const cursor = more ? relatedNext : '';
    try {
      const page = await loadGalleryRelatedPage(item, viewedIds, cursor);
      if (gen !== detailGen || itemKey(curItem) !== key) return;
      if (cursor) relatedCursors.add(cursor);
      const fresh = [];
      for (const it of (page.items || [])) {
        if (!it?.id || relatedIds.has(it.id) || !isAllowed(it)) continue;
        relatedIds.add(it.id);
        fresh.push(it);
      }
      const next = page.next && !relatedCursors.has(page.next) ? page.next : '';
      relatedNext = next;
      relatedFailed = false;
      relatedLoading = false;
      if (fresh.length) {
        relatedEmptyPages = 0;
        const start = relatedItems.length;
        relatedItems = relatedItems.concat(fresh);
        const added = fresh.map((it, k) => buildRelatedTile(it, start + k));
        relatedTiles = relatedTiles.concat(added);
        appendRelatedTiles(added);
      } else {
        relatedEmptyPages += 1;
      }
      if (!relatedItems.length) {
        if (relatedNext && relatedEmptyPages < EMPTY_PAGE_LIMIT) {
          void loadRelated({ more: true, viewedIds });
          return;
        }
        renderRelatedFooter('没找到相似的');
      } else if (relatedNext && relatedEmptyPages >= EMPTY_PAGE_LIMIT) {
        renderRelatedFooter('暂时没有更多新作品', { loadMore: true });
      } else if (relatedNext) {
        renderRelatedFooter('');
        recheckSentinel();
      } else {
        renderRelatedFooter('');
      }
    } catch (err) {
      if (gen !== detailGen || itemKey(curItem) !== key) return;
      relatedLoading = false;
      relatedFailed = true;
      renderRelatedFooter(err?.message || '相似图这会儿读不到', { retry: true });
    }
  }

  let getViewedIds = () => [];
  const sentinelObs = typeof IntersectionObserver === 'function'
    ? new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting) && !root.hidden && !relatedSection.hidden && relatedNext && !relatedLoading && !relatedFailed && relatedEmptyPages < EMPTY_PAGE_LIMIT) {
        void loadRelated({ more: true, viewedIds: getViewedIds() });
      }
    }, { root: viewer, rootMargin: '0px 0px 900px 0px' })
    : null;
  if (sentinelObs) sentinelObs.observe(relatedSentinel);
  function recheckSentinel() {
    if (!sentinelObs) return;
    sentinelObs.unobserve(relatedSentinel);
    sentinelObs.observe(relatedSentinel);
  }

  let resizeObs = null;
  if (typeof ResizeObserver === 'function') {
    resizeObs = new ResizeObserver(() => {
      if (!root.hidden && relatedTiles.length) layoutRelatedGrid(false);
    });
    resizeObs.observe(viewer);
  }

  return {
    root,
    infoAside,
    relatedSection,
    setViewedProvider(fn) { getViewedIds = fn; },
    isOpen() { return infoVisible; },
    setItem(item, { autoLoadRemote = false } = {}) {
      const nextKey = itemKey(item);
      if (nextKey === curKey && curItem === item) {
        syncGalleryInfoSize(infoAside, item, viewerImg);
        return;
      }
      detailGen += 1;
      curItem = item || null;
      curKey = nextKey;
      authorReqFor = '';
      authorDetail = null;
      authorItems = [];
      relatedFor = '';
      relatedItems = [];
      relatedTiles = [];
      relatedNext = '';
      relatedLoading = false;
      relatedFailed = false;
      relatedEmptyPages = 0;
      authorSection.hidden = true;
      authorStrip.replaceChildren();
      relatedGrid.replaceChildren();
      relatedFoot.replaceChildren();
      if (!item) {
        root.hidden = true;
        infoAside.hidden = true;
        relatedSection.hidden = true;
        return;
      }
      root.hidden = false;
      infoAside.hidden = false;
      relatedSection.hidden = item.kind !== 'remote';
      renderInfoBody(item);
      if (autoLoadRemote && item.kind === 'remote') {
        const gen = detailGen;
        void loadAuthorSection(item, gen);
        void loadRelated({ more: false, viewedIds: getViewedIds() });
      }
    },
    ensureRemoteLoaded() {
      if (!curItem || curItem.kind !== 'remote') return;
      const gen = detailGen;
      void loadAuthorSection(curItem, gen);
      if (!relatedItems.length && !relatedLoading) {
        void loadRelated({ more: false, viewedIds: getViewedIds() });
      }
    },
    syncSize() {
      if (curItem && !infoAside.hidden) syncGalleryInfoSize(infoAside, curItem, viewerImg);
    },
    syncFollow(authorId, followed) {
      if (authorCache.has(authorId)) authorCache.set(authorId, { ...authorCache.get(authorId), followed: Boolean(followed) });
      if (curItem?.author_id === authorId) {
        authorFollowRevision += 1;
        curItem.author_followed = Boolean(followed);
        if (authorDetail && authorDetail.id === authorId) authorDetail.followed = Boolean(followed);
        syncFollowButton(Boolean(followed), authorFollowBusy);
      }
    },
    setOpenFlag(on) { infoVisible = Boolean(on); },
    getRelatedItems() { return relatedItems; },
    reset() {
      detailGen += 1;
      curItem = null;
      curKey = '';
      infoVisible = false;
      authorReqFor = '';
      relatedFor = '';
      relatedItems = [];
      relatedTiles = [];
      relatedNext = '';
      relatedLoading = false;
      relatedFailed = false;
      root.hidden = true;
      infoAside.hidden = true;
      authorSection.hidden = true;
      relatedSection.hidden = true;
    },
    destroy() {
      sentinelObs?.disconnect();
      resizeObs?.disconnect();
    },
  };
}

export function buildTagMenuItems({ tagItem, source, onSearchTag, onMuteTag, toast }) {
  const name = tagItem.name;
  return [
    { label: `精确搜 #${name}`, run: () => onSearchTag(name, { exact: source === 'pixiv' }) },
    ...(source === 'pixiv' ? [{ label: `模糊搜 #${name}`, run: () => onSearchTag(name, { exact: false }) }] : []),
    { label: '复制标签', run: () => { navigator.clipboard?.writeText?.(name).then(() => toast(`已复制 #${name}`)).catch(() => toast('复制失败', 'error')); } },
    ...(source !== 'mine' ? [{ label: `屏蔽标签 #${name}`, run: () => onMuteTag(name) }] : []),
  ];
}

const authorBannerViews = new WeakMap();

export function renderGalleryAuthorBanner(banner, { info, mode, followBusy, onToggleFollow, onModeChange }) {
  if (!info) {
    if (!banner.hidden) banner.replaceChildren();
    banner.hidden = true;
    authorBannerViews.delete(banner);
    return;
  }
  banner.hidden = false;
  let view = authorBannerViews.get(banner);
  if (view?.id !== info.id) {
    const avatar = el('span', { class: 'gx-author-avatar is-lg', 'aria-hidden': 'true' });
    const title = el('h2');
    const count = el('span', { class: 'gx-author-count', hidden: true });
    const bio = el('p', { class: 'gx-author-banner-bio', hidden: true });
    const follow = el('button', { type: 'button', class: 'gx-follow-btn' });
    const modes = [['all', '全部'], ['illust', '插画'], ['manga', '漫画']].map(([id, label]) => [
      id, el('button', { type: 'button', class: 'sp-chip-btn' }, label),
    ]);
    banner.replaceChildren(
      el('div', { class: 'gx-author-banner-main' }, avatar,
        el('div', { class: 'gx-author-banner-info' },
          el('div', { class: 'gx-author-banner-top' }, title, count), bio), follow),
      el('div', { class: 'gx-author-banner-modes' }, ...modes.map(([, button]) => button)),
    );
    view = { id: info.id, avatar, title, count, bio, follow, modes };
    authorBannerViews.set(banner, view);
  }
  const name = info.name || `画师 ${info.id}`;
  const initial = name.slice(0, 1).toUpperCase();
  const setText = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  if (view.avatarSrc !== (info.avatar || '') || (!info.avatar && view.initial !== initial)) {
    view.avatarSrc = info.avatar || '';
    const fallback = () => el('span', { class: 'gx-author-initial' }, view.initial);
    view.initial = initial;
    if (info.avatar) {
      const img = el('img', { src: info.avatar, alt: '', referrerpolicy: 'no-referrer', decoding: 'async' });
      img.onerror = () => { if (img.parentNode === view.avatar) view.avatar.replaceChildren(fallback()); };
      view.avatar.replaceChildren(img);
    } else {
      view.avatar.replaceChildren(fallback());
    }
  } else if (view.initial !== initial) {
    view.initial = initial;
    const fallback = view.avatar.querySelector('.gx-author-initial');
    if (fallback) setText(fallback, initial);
  }
  const stats = [];
  if (info.total_illusts > 0) stats.push(`${info.total_illusts} 插画`);
  if (info.total_manga > 0) stats.push(`${info.total_manga} 漫画`);
  setText(view.title, name);
  setText(view.count, stats.join(' · '));
  view.count.hidden = !stats.length;
  setText(view.bio, info.comment || '');
  view.bio.hidden = !info.comment;
  view.follow.classList.toggle('is-followed', Boolean(info.followed));
  view.follow.setAttribute('aria-disabled', String(followBusy));
  setText(view.follow, followBusy ? '…' : (info.followed ? '已关注' : '关注'));
  view.follow.onclick = () => { if (!followBusy) void onToggleFollow(); };
  for (const [id, button] of view.modes) {
    button.classList.toggle('is-active', mode === id);
    button.setAttribute('aria-pressed', String(mode === id));
    button.onclick = () => onModeChange(id);
  }
}

export function createGalleryFeedHistory(limit = 12) {
  const stack = [];
  return {
    get length() { return stack.length; },
    peek() { return stack[stack.length - 1] || null; },
    clear() { stack.length = 0; },
    push(entry) {
      if (stack.length >= limit) stack.shift();
      stack.push(entry);
    },
    pop() { return stack.pop() || null; },
  };
}

export function buildQuickMenuRows({
  item, page, idx, source, activeCat, trashCat, isPermanentDelete,
  onClose, onFav, onDownload, onOpenAuthor, onMuteWork, onMuteAuthor, onMuteTag, onDelete,
}) {
  const act = (label, fn, cls = '') => el('button', { type: 'button', role: 'menuitem', class: cls, onclick: () => { onClose(); fn(); } }, label);
  const rows = [];
  if (item.kind === 'remote') {
    rows.push(act(item.faved ? '已收藏' : (item.source === 'pixiv' ? '收藏' : '存进画板'), () => { void onFav(item); }, 'is-fav'));
    rows.push(act('下载原图', () => { void onDownload(item, page); }));
    if (item.source === 'pixiv' && item.author_id) {
      rows.push(act(`看画师「${item.author || item.author_id}」作品`, () => onOpenAuthor({
        id: item.author_id, name: item.author, avatar: item.author_avatar, followed: item.author_followed,
      })));
    }
    if (item.link) rows.push(act(item.source === 'pixiv' ? '在 pixiv 打开' : '在拼趣打开', () => window.open(item.link, '_blank', 'noopener')));
    rows.push(el('hr'));
    rows.push(act('不看这件', () => { void onMuteWork(item); }));
    if (item.author_id && item.author) rows.push(act(`屏蔽作者「${item.author}」`, () => { void onMuteAuthor(item); }));
    for (const t of (item.tags || []).slice(0, 4)) rows.push(act(`屏蔽标签 #${t}`, () => { void onMuteTag(t); }));
  } else {
    rows.push(act('下载', () => { void onDownload(item); }));
    if (source === 'mine' && activeCat !== trashCat && item.kind !== 'render' && idx >= 0) {
      rows.push(act(isPermanentDelete ? '永久删除' : '删除', () => { void onDelete(idx); }, isPermanentDelete ? 'is-danger' : ''));
    }
  }
  return rows;
}

export function createGalleryDrillController({ getMainItems, backLabel, gridBtn }) {
  let list = null;
  const stack = [];
  const syncUi = () => {
    const depth = stack.length;
    backLabel.textContent = depth > 0 ? `上一张 (${depth})` : '返回';
    gridBtn.hidden = depth === 0;
  };
  return {
    get depth() { return stack.length; },
    get isDrilled() { return list !== null; },
    get list() { return list; },
    currentList() { return list || getMainItems(); },
    currentItem(index) { return (list || getMainItems())[index] || null; },
    rootIndex(currentIndex) { return stack.length > 0 ? stack[0].index : (list ? -1 : currentIndex); },
    syncFollow(authorId, followed) {
      if (list) for (const it of list) if (it?.author_id === authorId) it.author_followed = Boolean(followed);
      for (const frame of stack) {
        if (frame.list) for (const it of frame.list) if (it?.author_id === authorId) it.author_followed = Boolean(followed);
      }
    },
    reset() { stack.length = 0; list = null; syncUi(); },
    push(nextList, { index, page, scrollTop }) {
      if (stack.length < 24) stack.push({ list, index, page, scrollTop });
      list = [...nextList];
      syncUi();
    },
    pop() {
      const prev = stack.pop();
      if (!prev) return null;
      list = prev.list;
      syncUi();
      return prev;
    },
  };
}

export function createGalleryFeedFlow({
  authorBanner, feedBackBtn, feedBackLabel, wrap,
  getState, setState, getPrefs, getRemoteCats, cancelRemote,
  buildRemoteTile, setEmptyState, clearMoreNote, renderCats,
  relayoutGrid, setSel, recheckMore, renderGrid, closeViewerAll,
  bump, toast, onFollowSync,
}) {
  const history = createGalleryFeedHistory(12);
  let authorRead = null;
  let authorMeta = null;
  let authorMode = 'all';
  let followBusy = false;

  const syncBackBtn = () => {
    const top = history.peek();
    feedBackBtn.hidden = !top;
    if (top) feedBackLabel.textContent = top.label ? `返回${top.label}` : '返回';
  };

  function currentLabel() {
    const st = getState();
    if (st.source === 'mine') return '我的图';
    const c = String(st.remoteCat[st.source] || '');
    if (c.startsWith('author:')) return authorMeta?.name ? authorMeta.name.slice(0, 8) : '画师';
    if (c.startsWith('related:')) return '相似';
    if (c === 'search') return st.remoteQ[st.source] ? `「${st.remoteQ[st.source].slice(0, 6)}」` : '搜索';
    return getRemoteCats().find((x) => x.id === c)?.label || '';
  }

  function renderBanner() {
    const st = getState();
    const cur = String(st.remoteCat[st.source] || '');
    if (st.source !== 'pixiv' || !cur.startsWith('author:')) {
      renderGalleryAuthorBanner(authorBanner, { info: null });
      return;
    }
    const aid = cur.slice(7);
    const info = authorMeta && authorMeta.id === aid ? authorMeta : { id: aid, name: `画师 ${aid}`, avatar: '', followed: false, comment: '' };
    renderGalleryAuthorBanner(authorBanner, {
      info,
      mode: authorMode,
      followBusy,
      onToggleFollow: async () => {
        if (followBusy) return;
        const want = !info.followed;
        followBusy = true;
        renderBanner();
        try {
          const next = await setGalleryAuthorFollow(aid, want, Boolean(getPrefs().private_fav));
          onFollowSync(aid, next);
          toast(next ? `已关注 ${info.name}` : `已取消关注 ${info.name}`);
        } catch (err) {
          toast(err?.message || '操作没成', 'error');
        } finally {
          followBusy = false;
          renderBanner();
        }
      },
      onModeChange: (m) => { if (authorMode !== m) { authorMode = m; renderBanner(); void renderGrid(); wrap.scrollTop = 0; } },
    });
  }

  return {
    get depth() { return history.length; },
    get authorMeta() { return authorMeta; },
    get authorMode() { return authorMode; },
    clear() { history.clear(); authorRead = null; authorMeta = null; syncBackBtn(); },
    syncBackBtn,
    renderBanner,
    syncFollow(authorId, followed) {
      if (authorMeta && authorMeta.id === authorId) {
        authorMeta.followed = Boolean(followed);
        if (authorRead?.id === authorId) authorRead.followChanged = true;
        renderBanner();
      }
    },
    push() {
      const st = getState();
      if (st.source === 'mine') return;
      history.push({
        label: currentLabel(),
        source: st.source,
        remoteCat: { ...st.remoteCat },
        remoteQ: { ...st.remoteQ },
        subMode: { ...st.subMode },
        searchOpts: { ...st.searchOpts },
        authorMeta: authorMeta ? { ...authorMeta } : null,
        authorMode,
        relatedTitle: st.relatedTitle,
        items: [...st.items],
        remoteNext: st.remoteNext,
        remoteFailed: st.remoteFailed,
        scrollTop: wrap.scrollTop,
        selIdx: st.selIdx,
      });
      syncBackBtn();
    },
    pop() {
      const snap = history.pop();
      if (!snap) { syncBackBtn(); return false; }
      cancelRemote();
      authorRead = null;
      authorMeta = snap.authorMeta;
      authorMode = snap.authorMode || 'all';
      const restoredTiles = snap.items.map((it, k) => buildRemoteTile(it, k));
      setState(snap, restoredTiles);
      setEmptyState(snap.items.length ? '' : '这里还没有图');
      clearMoreNote();
      renderCats();
      relayoutGrid();
      requestAnimationFrame(() => {
        wrap.scrollTop = snap.scrollTop || 0;
        if (snap.selIdx >= 0 && restoredTiles[snap.selIdx]) setSel(snap.selIdx, { scroll: false });
      });
      if (snap.remoteNext) recheckMore();
      bump();
      return true;
    },
    openAuthor(info) {
      const aid = String(info?.id || '').trim();
      if (!aid) return;
      this.push();
      closeViewerAll();
      authorMode = 'all';
      authorMeta = { id: aid, name: info.name || `画师 ${aid}`, avatar: info.avatar || '', followed: Boolean(info.followed), comment: '' };
      setState({ enterAuthorId: aid });
      renderCats();
      void renderGrid();
      wrap.scrollTop = 0;
      const read = authorRead = { id: aid, followChanged: false };
      void loadGalleryAuthor(aid).then((full) => {
        const st = getState();
        if (!full || authorRead !== read || st.source !== 'pixiv' || st.remoteCat.pixiv !== `author:${aid}`) return;
        authorMeta = read.followChanged ? { ...full, followed: authorMeta.followed } : full;
        renderCats();
      }).catch(() => {}).finally(() => { if (authorRead === read) authorRead = null; });
    },
  };
}
