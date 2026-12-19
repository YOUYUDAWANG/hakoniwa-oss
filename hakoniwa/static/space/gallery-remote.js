// 看图远程源（pixiv / 拼趣）请求、图像地址与重试辅助，从 wallpaper-picker.js 外拆。
import { api, el } from '../lib.js';

export function renderGalleryEmptyState(node, msg = '', { retry = false, onRetry = null, actionLabel = '', onAction = null } = {}) {
  if (!msg) {
    node.hidden = true;
    node.classList.remove('is-error');
    node.replaceChildren();
    return;
  }
  node.hidden = false;
  node.classList.toggle('is-error', Boolean(retry));
  const action = retry ? onRetry : onAction;
  const label = retry ? '重试' : actionLabel;
  node.replaceChildren(
    el('p', { class: 'sp-wall-empty-msg' }, msg),
    ...(label && action ? [el('button', { type: 'button', class: 'sp-wall-retry', onclick: action }, label)] : []),
  );
}

export function fetchGalleryFeed(url, signal) {
  // 保留一次快速重试，不把图源等待叠到公共 API 的整段重试上。
  return api(url, signal ? { signal } : {}, { gatewayRetryMs: [600] });
}

export function formatGalleryRemoteError(err, source) {
  const srcLabel = source === 'pixiv' ? 'pixiv' : '拼趣';
  return err?.gateway ? `${srcLabel}这会儿没连上，点重试再拉一次` : (err?.message || `${srcLabel}没载入成`);
}

/** 一件作品的每一页：pixiv 多图作品有好几页，其余就一页 */
export function pagesOf(item) {
  if (item?.kind === 'remote' && item.ugoira) return [{ src: item.src, full: item.src, anim: item.ugoira }];
  if (item?.kind === 'remote' && Array.isArray(item.page_full) && item.page_full.length > 1) {
    return item.page_full.map((full, i) => ({ src: item.page_src?.[i] || full, reg: item.page_reg?.[i] || full, full, thumb: item.page_thumb?.[i] || item.page_src?.[i] || full }));
  }
  const full = item?.full || item?.src || '';
  return [{ src: item?.thumb || item?.src || '', reg: item?.regular || full, full }];
}

export function remoteItem(it) {
  const rawTags = Array.isArray(it.tags) ? it.tags.map((t) => String(t || '')).filter(Boolean) : [];
  const tagItems = Array.isArray(it.tag_items) && it.tag_items.length
    ? it.tag_items
      .map((t) => ({ name: String(t?.name || '').trim(), translated: String(t?.translated || '').trim() }))
      .filter((t) => t.name)
    : rawTags.map((name) => ({ name, translated: '' }));
  return { kind: 'remote', source: it.source, id: String(it.id), src: it.src, full: it.full || it.src,
    w: Number(it.w) || 0, h: Number(it.h) || 0, name: it.name || '', caption: String(it.caption || ''),
    author: it.author || '', author_avatar: String(it.author_avatar || ''), author_followed: Boolean(it.author_followed),
    create_date: String(it.create_date || ''),
    pages: Number(it.pages) || 1, faved: Boolean(it.faved), link: it.link || '',
    page_src: Array.isArray(it.page_src) ? it.page_src : [], page_full: Array.isArray(it.page_full) ? it.page_full : [],
    regular: it.regular || '', page_reg: Array.isArray(it.page_reg) ? it.page_reg : [],
    page_thumb: Array.isArray(it.page_thumb) ? it.page_thumb : [],
    ai: Boolean(it.ai), sensitive: Boolean(it.sensitive), type: it.type || '', author_id: String(it.author_id || ''),
    tags: rawTags.length ? rawTags : tagItems.map((t) => t.name), tag_items: tagItems, ugoira: it.ugoira || '' };
}

export function loadGalleryImage(img, pg, onStateChange) {
  const urls = [...new Set([pg.full, pg.reg].filter(Boolean))];
  if (!urls.length && pg.src) urls.push(pg.src);
  delete img.dataset.failed;
  img.referrerPolicy = 'no-referrer';
  img.onload = () => {
    img.onload = img.onerror = null;
    delete img.dataset.failed;
    onStateChange();
  };
  const next = () => {
    const url = urls.shift();
    if (url) img.src = url;
    else {
      img.onerror = null;
      img.removeAttribute('src');
      img.dataset.failed = '1';
      onStateChange();
    }
  };
  img.onerror = next;
  next();
  onStateChange();
}

// The shared viewer <img> may still contain decoded dimensions from the
// previous selection. Only use its intrinsic size once the requested image matches.
export function syncGalleryInfoSize(panel, item, img) {
  const size = panel.querySelector('[data-gx-image-size]');
  if (!size) return;
  const loaded = !item.video && pagesOf(item).length === 1
    && img.complete && img.currentSrc === img.src && img.naturalWidth;
  const w = item.w && item.h ? item.w : loaded ? img.naturalWidth : 0;
  const h = item.w && item.h ? item.h : loaded ? img.naturalHeight : 0;
  size.textContent = w && h ? `${w} × ${h}` : '';
  size.parentElement.hidden = !size.textContent;
}

const TILE_RATIOS = [0.667, 0.75, 1, 1.25, 0.667, 1.25, 1, 0.8];

/** 图块高宽比：同一张图每次都一样，换列数、刷新都不跳。 */
export function tileRatio(item) {
  // pixiv / 拼趣的图带原尺寸：按原比例排（PinPix 就是原比例瀑布流），太长太扁的收一收
  if (item?.w > 0 && item?.h > 0) return Math.min(2.2, Math.max(0.5, item.h / item.w));
  const key = String(item?.localKey || item?.id || item?.src || '');
  let h = 2166136261;
  for (let i = 0; i < key.length; i += 1) h = Math.imul(h ^ key.charCodeAt(i), 16777619);
  return TILE_RATIOS[(h >>> 0) % TILE_RATIOS.length];
}


export async function loadGalleryRelatedPage(item, viewedIds = [], next = '') {
  const qs = new URLSearchParams({ source: item.source, feed: 'related', id: item.id });
  if (!next && item.source === 'pixiv' && viewedIds.length) qs.set('viewed', viewedIds.slice(0, 100).join(','));
  if (next) qs.set('next', next);
  const out = await api(`/api/gallery/feed?${qs}`);
  return { items: (out?.items || []).map(remoteItem), next: String(out?.next || '') };
}

export async function loadGalleryRelated(item, viewedIds) {
  const page = await loadGalleryRelatedPage(item, viewedIds);
  return page.items;
}

export async function loadGalleryAuthor(authorId) {
  const qs = new URLSearchParams({ source: 'pixiv', id: String(authorId || '') });
  const out = await api(`/api/gallery/author?${qs}`);
  return out?.author || null;
}

export async function loadGalleryAuthorWorks(authorId, { mode = 'all', next = '' } = {}) {
  const qs = new URLSearchParams({ source: 'pixiv', feed: 'author', author_id: String(authorId || ''), mode });
  if (next) qs.set('next', next);
  const out = await api(`/api/gallery/feed?${qs}`);
  return { items: (out?.items || []).map(remoteItem), next: String(out?.next || '') };
}

export async function setGalleryAuthorFollow(authorId, follow, privateFollow = false) {
  const out = await api('/api/gallery/follow', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source: 'pixiv', author_id: String(authorId || ''), follow: Boolean(follow), private: Boolean(privateFollow) }),
  });
  return Boolean(out?.followed);
}

export function renderGalleryRelated(node, items, makeImage, openItem) {
  node.replaceChildren(...(items.length ? items.slice(0, 24).map((item, k) => el('button', {
    type: 'button', class: 'gx-related-tile', 'aria-label': item.name || '相似作品',
    onclick: () => openItem(k),
  }, makeImage(item.src, { referrerpolicy: 'no-referrer' }))) : [el('p', { class: 'gx-related-empty' }, '没找到相似的')]));
}

/** Only accepted cursors are spent; a transient failure can retry the same cursor. */
export function createGalleryFeedCursor() {
  const cursors = new Set(), ids = new Set();
  return {
    reset() { cursors.clear(); ids.clear(); },
    accept(out, cursor, allowed) {
      if (!Array.isArray(out?.items)) throw new Error('图源没有返回可用的一页');
      const fresh = [];
      for (const raw of out.items) {
        if (raw?.id == null) continue;
        const item = remoteItem(raw);
        if (ids.has(item.id) || !allowed(item)) continue;
        ids.add(item.id);
        fresh.push(item);
      }
      if (cursor) cursors.add(cursor);
      const next = String(out.next || '');
      const repeated = next !== '' && cursors.has(next);
      return { fresh, next: repeated ? '' : next, repeated };
    },
  };
}

/** Pinterest boards load independently of the visible feed. */
export function createGalleryBoardPicker(tabBar, { visible, onChange }) {
  let items = [], loading = false, loaded = false, failed = false;
  const retry = el('button', { type: 'button', class: 'sp-chip-btn', onclick: () => void load(true) }, '重试读取画板');
  async function load(manual = false) {
    if (loaded || loading || (failed && !manual)) return;
    loading = true;
    retry.setAttribute('aria-disabled', 'true');
    try {
      const out = await api('/api/gallery/feed?source=pinterest&feed=boards');
      if (!Array.isArray(out?.boards)) throw new Error('Invalid board list');
      items = out.boards;
      loaded = true;
      failed = false;
      if (visible()) {
        const focused = document.activeElement === retry;
        onChange();
        if (focused) (tabBar.querySelector('[data-pin-board]') || tabBar.querySelector('button'))?.focus({ preventScroll: true });
      }
    } catch {
      failed = true;
      if (visible() && !retry.isConnected) onChange();
    } finally {
      loading = false;
      retry.removeAttribute('aria-disabled');
    }
  }
  return { items: () => items, controls: () => failed ? [retry] : [], load };
}

export async function downloadGalleryItem(item, page, toast) {
  if (item.kind === 'render') {
    const a = el('a', { href: item.src, download: item.file || 'file' });
    document.body.append(a);
    a.click();
    setTimeout(() => a.remove(), 1500);
    return;
  }
  const pg = pagesOf(item)[page] || pagesOf(item)[0];
  let url = pg.anim || pg.full || pg.src;
  if (/^https:\/\/i\.pinimg\.com\//.test(url)) url = `/api/gallery/px?${new URLSearchParams({ u: url })}`;
  try {
    const r = await fetch(url, { credentials: 'same-origin' });
    if (!r.ok) throw new Error(`没下载成（${r.status}）`);
    const blob = await r.blob();
    const ext = (blob.type.split('/')[1] || 'jpg').replace('jpeg', 'jpg');
    const base = item.kind === 'remote' ? `${item.source}_${item.id}${pagesOf(item).length > 1 ? `_p${page}` : ''}` : (item.localKey || item.id || 'image');
    const a = el('a', { href: URL.createObjectURL(blob), download: `${base}.${ext}` });
    document.body.append(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1500);
    toast('已下载');
  } catch (err) {
    toast(err?.message || '没下载成', 'error');
  }
}
