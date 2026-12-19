// 看图「我的图」数据整理与混排模块（2026-12-01 看图重构，从 wallpaper-picker.js 拆出）
// 把 313 张早期壁纸、画作（含画桌非曲绘、未并入的旧生成画作与 Colab 产出）以及音乐曲绘统一组织为 4 个固定顶栏大类。

import { WALL_THEMES, themeOfWallpaper } from './wallpaper-data.js';

export const MINE_ALL = 'all';
export const MINE_WALLS = 'walls';
export const MINE_WORKS = 'works';
export const MINE_SONG_ART = 'song_art';
export const TRASH_CAT = 'gallery_trash';
export const MINE_RENDER_BATCH = 24;

export const MINE_CATS = [
  { id: MINE_ALL, label: '全部' },
  { id: MINE_WALLS, label: '壁纸' },
  { id: MINE_WORKS, label: '画作' },
  { id: MINE_SONG_ART, label: '曲绘' },
];

export const THEME_LABELS = Object.fromEntries(WALL_THEMES.map((t) => [t.id, t.label]));

/** @type {Set<string> | null} 磁盘 static/ 实存路径集（null 表示尚未拉取，保持纯函数默认全收） */
let presentStaticPaths = null;
/** @type {Map<string, string> | null} 最近同步的谷歌相册映射，供未显式传 galleryUrls 的主题统计共用 */
let sharedGalleryUrls = null;
/** @type {Set<string>} 运行时加载失败的死链标记（wall id 或干净路径） */
const brokenWallKeys = new Set();
/** @type {number | null} 最近一次过滤缺失壁纸后的真实未删壁纸总数 */
let latestAliveWallCount = null;

export function setPresentStaticPaths(paths) {
  presentStaticPaths = paths == null ? null : new Set(Array.from(paths, (p) => String(p || '').split('?')[0]));
}

export function markBrokenWall(keyOrSrc) {
  const s = String(keyOrSrc || '').trim();
  if (s) brokenWallKeys.add(s);
}

export function resetBrokenWalls() {
  brokenWallKeys.clear();
  latestAliveWallCount = null;
}

export function isWallAvailable(w, galleryUrls = sharedGalleryUrls) {
  if (!w || !w.src) return false;
  const cleanSrc = typeof w.src === 'string' ? w.src.split('?')[0] : '';
  if ((w.id && brokenWallKeys.has(w.id)) || (cleanSrc && brokenWallKeys.has(cleanSrc))) return false;
  if (galleryUrls?.has?.(w.id)) return true;
  if (cleanSrc.startsWith('/static/') && presentStaticPaths instanceof Set) {
    return presentStaticPaths.has(cleanSrc);
  }
  return true;
}

function extractStaticSrcFromUrl(rawUrl) {
  const u = String(rawUrl || '');
  if (!u) return '';
  try {
    const parsed = new URL(u, 'http://localhost');
    if (parsed.pathname === '/api/gallery/static-thumb') {
      return String(parsed.searchParams.get('src') || '').split('?')[0];
    }
    if (parsed.pathname.startsWith('/static/')) return parsed.pathname;
  } catch { /* ignore */ }
  return '';
}

export function rebalanceGalleryGrid(grid) {
  if (!grid) return;
  const cols = Array.from(grid.querySelectorAll(':scope > .sp-wall-col'));
  if (!cols.length) return;
  const cards = Array.from(grid.querySelectorAll('.sp-wall-card'))
    .sort((a, b) => (Number(a.dataset?.idx) || 0) - (Number(b.dataset?.idx) || 0));
  const heights = new Array(cols.length).fill(0);
  const layout = cols.map(() => []);
  const columnOf = new Map();
  for (const card of cards) {
    let k = 0;
    for (let i = 1; i < cols.length; i += 1) {
      if (heights[i] < heights[k] - 0.001) k = i;
    }
    layout[k].push(card);
    columnOf.set(card, k);
    heights[k] += Number(card.dataset?.ratio) || 1;
  }
  // Only relocate cards whose positions changed. Clearing all columns drops
  // keyboard focus and temporarily detaches every already loaded image.
  for (const [i, col] of cols.entries()) {
    const nextInColumn = (start) => {
      let node = start;
      while (node && columnOf.get(node) !== i) node = node.nextElementSibling;
      return node;
    };
    let cursor = nextInColumn(col.firstElementChild);
    for (const card of layout[i]) {
      if (card === cursor) cursor = nextInColumn(cursor.nextElementSibling);
      else col.insertBefore(card, cursor);
    }
  }
  return cards;
}

function isGalleryUnloadSuppressed() {
  if (typeof navigator !== 'undefined' && navigator.onLine === false) return true;
  if (typeof location !== 'undefined' && typeof location.search === 'string' && location.search) {
    try {
      if (new URLSearchParams(location.search).get('fixture') === '1') return true;
    } catch { /* ignore */ }
  }
  return false;
}

export function handleGalleryTileError(target) {
  if (!target || target.tagName !== 'IMG') return false;
  if (isGalleryUnloadSuppressed()) return false;
  const card = typeof target.closest === 'function' ? target.closest('.sp-wall-card') : null;
  const grid = card && typeof card.closest === 'function' ? card.closest('.sp-wall-grid') : null;
  if (!card || !grid) return false;
  const finalizeUnload = () => {
    if (!card.isConnected || isGalleryUnloadSuppressed()) return;
    if (target.dataset?.fb === '1' && !target.dataset?.fbSettled) {
      target.dataset.fbSettled = '1';
      return;
    }
    const staticSrc = extractStaticSrcFromUrl(target.currentSrc || target.getAttribute('src') || '');
    if (staticSrc) brokenWallKeys.add(staticSrc);
    const root = typeof grid.closest === 'function' ? grid.closest('.sp-gal, .sp-wall-page, body') : null;
    const focused = grid.ownerDocument?.activeElement;
    const hadFocus = focused && grid.contains(focused);
    const removedFocus = hadFocus && card.contains(focused);
    card.remove();
    const remaining = rebalanceGalleryGrid(grid) || [];
    if (hadFocus && grid.ownerDocument.activeElement !== focused) {
      const next = removedFocus
        ? remaining.find((node) => Number(node.dataset.idx) > Number(card.dataset.idx)) || remaining.at(-1)
        : focused;
      if (next) next.focus({ preventScroll: true });
      else {
        if (!grid.hasAttribute('tabindex')) grid.tabIndex = -1;
        grid.focus({ preventScroll: true });
      }
    }
    const countEl = root?.querySelector?.('.sp-wall-count');
    if (countEl && typeof countEl.textContent === 'string') {
      countEl.textContent = countEl.textContent.replace(/(\d+)\s*张/g, (_, n) => `${Math.max(0, Number(n) - 1)} 张`);
    }
  };
  if (typeof queueMicrotask === 'function') queueMicrotask(finalizeUnload);
  else finalizeUnload();
  return true;
}

if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
  document.addEventListener('error', (ev) => { handleGalleryTileError(ev?.target); }, true);
}

export const trashKey = (item) => `${item.kind}:${item.kind === 'draw' ? item.id : item.localKey}`;

export const shortWallName = (w) => String(w?.name || '')
  .replace(/^(?:二十四節気|一日の光|四季の記憶|薄明かりの少女|記憶の風景|夕末×Rella实景|いる風景)\s+/, '')
  .replace(/^(?:へちま|xilmo@夕末|夕末|Rella|mignon)(?:风|×实景)?\s*·\s*/, '')
  .replace(/^[^\[]*\[([^\]]+)\].*$/, '$1')
  .replace(/\s*·\s*\[.*$/, '')
  .slice(0, 24);

export function seededShuffle(list, seed) {
  const arr = list.slice();
  let s = (Number(seed) || 1) >>> 0;
  for (let i = arr.length - 1; i > 0; i -= 1) {
    s = (s + 0x6D2B79F5) >>> 0;
    let t = Math.imul(s ^ (s >>> 15), 1 | s);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    const r = ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    const j = Math.floor(r * (i + 1));
    const tmp = arr[i]; arr[i] = arr[j]; arr[j] = tmp;
  }
  return arr;
}

/** 按 7 大主题轮询打散壁纸，避免首屏连刷同一个早期批次 */
export function spreadWallsByTheme(list) {
  const buckets = new Map();
  for (const w of list) {
    const tid = w.themeId || 'scenery';
    if (!buckets.has(tid)) buckets.set(tid, []);
    buckets.get(tid).push(w);
  }
  const queues = WALL_THEMES.map((t) => buckets.get(t.id) || []).filter((q) => q.length);
  const out = [];
  let idx = 0;
  while (queues.some((q) => idx < q.length)) {
    for (const q of queues) if (idx < q.length) out.push(q[idx]);
    idx += 1;
  }
  return out;
}

export const atelierItem = (im) => {
  const dBase = im.direct_base_url || '';
  return {
    kind: 'atelier',
    id: im.id,
    src: im.url,
    full: dBase ? `${dBase}=w2400` : im.url,
    regular: im.url,
    thumb: dBase ? `${dBase}=w600` : im.thumb_url,
    thumbFallback: im.thumb_url || im.url,
    name: String(im.title || (im.author === 'song_art' ? '曲绘' : '画作')).slice(0, 48),
    w: im.width,
    h: im.height,
    workId: im.work_id,
    versionId: im.version_id,
    author: im.author || '',
    isSongArt: im.author === 'song_art',
    starred: Boolean(im.starred_at),
  };
};

export const renderItem = (f) => ({
  kind: 'render',
  id: `${f.run}/${f.name}`,
  src: f.url,
  video: f.kind === 'video',
  name: String(f.name || '').replace(/\.[A-Za-z0-9]+$/, '').slice(0, 40),
  file: f.name,
  w: f.width || 0,
  h: f.height || 0,
  bytes: f.bytes || 0,
  at: f.at || '',
});

export const drawItem = (d) => ({
  kind: 'draw',
  id: d.id,
  src: d.url,
  name: String(d.note || d.prompt || `画作 ${d.id}`).slice(0, 40),
  mounted: Boolean(d.mounted_at),
  atelierImageId: d.atelier_image_id || null,
});

export function wallItem(w, galleryUrls, galleryDirectUrls) {
  const themeId = themeOfWallpaper(w);
  const isPortrait = w.orient === 'portrait' || w.mcat === 'numazu_vert';
  const gUrl = galleryUrls?.get?.(w.id) || '';
  const dBase = galleryDirectUrls?.get?.(w.id) || '';
  const staticThumb = !gUrl && typeof w.src === 'string' && w.src.startsWith('/static/nijika/')
    ? `/api/gallery/static-thumb?src=${encodeURIComponent(w.src.split('?')[0])}&w=600`
    : '';
  const ociThumb = gUrl ? `${gUrl}?w=600` : (staticThumb || w.src);
  const ociSrc = gUrl || w.src;
  const thumb = dBase ? `${dBase}=w600` : ociThumb;
  const rawFallback = dBase ? `${gUrl}?w=600` : (gUrl || w.src);
  const thumbFallback = rawFallback && rawFallback !== thumb ? rawFallback : '';
  return {
    kind: 'wall',
    src: ociSrc,
    full: dBase ? `${dBase}=w2400` : ociSrc,
    regular: ociSrc,
    // 优先直连谷歌图床 600px，失败自动回退云端缩略图；本地壁纸缩略图不可用时自然回退静态原图 w.src
    thumb,
    thumbFallback,
    localKey: w.id,
    localSrc: w.src,
    name: shortWallName(w),
    fullName: w.name || '',
    themeId,
    themeLabel: THEME_LABELS[themeId] || '壁纸',
    cast: w.cast || '',
    loc: w.loc || '',
    tag: w.tag || '',
    note: w.note || '',
    w: isPortrait ? 1024 : 0,
    h: isPortrait ? 1536 : 0,
  };
}

export function mergeMineWorks(worksImages, drawings, renders, trashed) {
  const seenAtelier = new Set((worksImages || []).map((im) => Number(im.id)));
  const extraDraws = (drawings || [])
    .map(drawItem)
    .filter((d) => !trashed.has(trashKey(d)) && !(d.atelierImageId && seenAtelier.has(Number(d.atelierImageId))));
  return [
    ...(worksImages || []).map(atelierItem),
    ...extraDraws,
    ...(renders || []).map(renderItem),
  ];
}

export function matchMineItem(it, q) {
  if (!q) return true;
  const low = String(q).toLowerCase();
  const hay = [it.name, it.fullName, it.localKey, it.themeLabel, it.cast, it.loc, it.tag, it.note]
    .filter(Boolean).join(' ').toLowerCase();
  return hay.includes(low);
}

/** 「全部」混排：壁纸与画作为主角，按节奏穿插精选/最新曲绘，避免 2600 张曲绘淹没早期壁纸 */
export function buildAllFeed(walls, works, songArts, shuffleSeed = 0) {
  const wList = shuffleSeed ? seededShuffle(walls, shuffleSeed) : spreadWallsByTheme(walls);
  const kList = shuffleSeed ? seededShuffle(works, shuffleSeed ^ 0x51a7) : works.slice();
  const sList = shuffleSeed ? seededShuffle(songArts, shuffleSeed ^ 0x9e37) : songArts.slice();
  const out = [];
  let wi = 0, ki = 0, si = 0;
  if (!shuffleSeed) {
    while (ki < kList.length && ki < 6) out.push(kList[ki++]);
  }
  while (wi < wList.length || ki < kList.length || si < sList.length) {
    for (let n = 0; n < 3 && wi < wList.length; n += 1) out.push(wList[wi++]);
    if (si < sList.length) out.push(sList[si++]);
    if (ki < kList.length) out.push(kList[ki++]);
    if (wi >= wList.length && ki >= kList.length) {
      while (si < sList.length) out.push(sList[si++]);
    }
  }
  return out;
}

export function countWallsByTheme(allWalls, trashed, galleryUrls = sharedGalleryUrls) {
  const counts = new Map();
  let total = 0;
  for (const w of allWalls) {
    if (!isWallAvailable(w, galleryUrls)) continue;
    if (trashed.has(`wall:${w.id}`)) continue;
    total += 1;
    const tid = themeOfWallpaper(w);
    counts.set(tid, (counts.get(tid) || 0) + 1);
  }
  return { total, counts };
}

export function buildMineThemePanel(panel, { allWalls, trashed, galleryUrls = sharedGalleryUrls, wallTheme, onPick, el, checkGlyph }) {
  const { total, counts } = countWallsByTheme(allWalls, trashed, galleryUrls);
  const row = (id, label, count) => {
    const active = wallTheme === id;
    return el('button', {
      type: 'button',
      role: 'menuitemradio',
      'aria-checked': String(active),
      class: `gx-theme-opt${active ? ' is-active' : ''}`,
      onclick: () => onPick(id),
    },
      el('span', { class: 'gx-theme-opt-name' }, label),
      el('span', { class: 'gx-theme-opt-right' },
        el('span', { class: 'gx-theme-opt-count num' }, String(count)),
        active ? checkGlyph() : el('span', { class: 'gx-theme-opt-gap', 'aria-hidden': 'true' }),
      ),
    );
  };
  panel.replaceChildren(
    row('', '全部壁纸', total),
    el('div', { class: 'gx-theme-sep', role: 'separator' }),
    ...WALL_THEMES.map((t) => row(t.id, t.label, counts.get(t.id) || 0)),
  );
}

export function buildMineItems({
  activeCat,
  mineQ,
  wallTheme,
  shuffleSeed,
  allWalls,
  galleryUrls,
  galleryDirectUrls,
  worksImages,
  drawings,
  renders,
  featuredSongArt,
  songArtImages,
  mineSearchSongArt,
  trashed,
}) {
  const toWall = (w) => wallItem(w, galleryUrls, galleryDirectUrls);
  const availWalls = allWalls.filter((w) => isWallAvailable(w, galleryUrls));
  const aliveWalls = availWalls.map(toWall).filter((it) => !trashed.has(trashKey(it)));
  latestAliveWallCount = aliveWalls.length;
  if (activeCat === TRASH_CAT) {
    return [...drawings.map(drawItem), ...availWalls.map(toWall)].filter((it) => trashed.has(trashKey(it)));
  }
  if (mineQ) {
    const wallHits = aliveWalls.filter((it) => matchMineItem(it, mineQ));
    const workHits = mergeMineWorks(worksImages, drawings, renders, trashed).filter((it) => matchMineItem(it, mineQ));
    const seen = new Set(workHits.filter((x) => x.kind === 'atelier').map((x) => x.id));
    const songHits = mineSearchSongArt.map(atelierItem).filter((x) => !seen.has(x.id));
    return [...workHits, ...wallHits, ...songHits];
  }
  if (activeCat === MINE_ALL) {
    return buildAllFeed(aliveWalls, mergeMineWorks(worksImages, drawings, renders, trashed), featuredSongArt.map(atelierItem), shuffleSeed);
  }
  if (activeCat === MINE_WALLS) {
    const filtered = wallTheme ? aliveWalls.filter((it) => it.themeId === wallTheme) : aliveWalls;
    return wallTheme ? filtered : spreadWallsByTheme(filtered);
  }
  if (activeCat === MINE_WORKS) {
    return mergeMineWorks(worksImages, drawings, renders, trashed);
  }
  if (activeCat === MINE_SONG_ART) {
    return songArtImages.map(atelierItem);
  }
  return aliveWalls;
}

export function createMineLoader(api) {
  const st = {
    drawings: [], drawingsLoaded: false, drawingsError: '',
    worksImages: [], worksLoaded: false, worksError: '',
    renders: [], rendersLoaded: false, rendersError: '',
    featuredSongArt: [], featuredSongArtLoaded: false, featuredSongArtError: '',
    songArtImages: [], songArtTotal: 0, songArtNext: null, songArtLoading: false, songArtError: '', songArtErrorMore: false,
    mineSearchSongArt: [], mineSearchFor: '', mineSearchLoading: false, mineSearchError: '',
    mineSearchNext: null, mineSearchIncomplete: false,
    gen: 0,
  };
  let mineSearchEpoch = 0;
  let mineSearchFlight = null;
  const sourceFlights = new Map();
  function refreshSource(key, path, field, orElse, force, refine = (rows) => rows) {
    const loaded = `${key}Loaded`, error = `${key}Error`;
    if (!force && sourceFlights.has(key)) return sourceFlights.get(key);
    if (!force && st[loaded]) return Promise.resolve();
    st[error] = '';
    const run = Promise.resolve().then(() => api(path)).then((out) => {
      if (sourceFlights.get(key) !== run) return;
      if (!Array.isArray(out?.[field])) throw new Error(orElse);
      st[key === 'works' ? 'worksImages' : key] = refine(out[field], out);
    }).catch(() => {
      if (sourceFlights.get(key) === run) st[error] = orElse;
    }).finally(() => {
      if (sourceFlights.get(key) === run) {
        st[loaded] = true;
        sourceFlights.delete(key);
      }
    });
    sourceFlights.set(key, run);
    return run;
  }
  return {
    st,
    resetFresh() { st.worksLoaded = false; st.featuredSongArtLoaded = false; },
    ensureDrawings({ force = false } = {}) {
      return refreshSource('drawings', '/api/nijika/drawings?limit=100', 'drawings', '读不到生成画作', force);
    },
    loadRenders({ force = false } = {}) {
      return refreshSource('renders', '/api/compute/outputs', 'files', '读不到 Colab 产出',
        force, (rows) => rows.filter((f) => f.kind === 'image' || f.kind === 'video'));
    },
    loadWorks({ force = false } = {}) {
      return refreshSource('works', '/api/atelier/results?scope=works&limit=300&direct=1', 'images', '读不到画作', force);
    },
    loadFeaturedSongArt({ force = false } = {}) {
      return refreshSource('featuredSongArt', '/api/atelier/results?scope=song_art&featured=1&limit=120&direct=1',
        'images', '读不到精选曲绘', force, (rows, out) => {
          if (typeof out?.total === 'number' && out.total > st.songArtTotal) st.songArtTotal = out.total;
          return rows;
        });
    },
    async loadSongArtPage({ more = false } = {}) {
      if (more && (st.songArtLoading || !st.songArtNext)) return { stale: true, fresh: [] };
      const gen = ++st.gen;
      st.songArtLoading = true;
      try {
        const qs = new URLSearchParams({ scope: 'song_art', limit: '120', direct: '1' });
        if (more && st.songArtNext) qs.set('before_id', String(st.songArtNext));
        const out = await api(`/api/atelier/results?${qs}`);
        if (gen !== st.gen) return { stale: true, fresh: [] };
        if (!Array.isArray(out?.images)) throw new Error('曲绘结果暂不可用');
        const next = out.has_more && out.next_before_id ? out.next_before_id : null;
        if (more && next != null && String(next) === String(st.songArtNext)) throw new Error('下一页没有更新');
        const seen = new Set((more ? st.songArtImages : []).map(x => String(x.id)));
        const fresh = out.images.filter(im => {
          const id = String(im?.id ?? '');
          if (!id || seen.has(id)) return false;
          seen.add(id);
          return true;
        });
        st.songArtImages = more ? st.songArtImages.concat(fresh) : fresh;
        st.songArtError = '';
        st.songArtErrorMore = false;
        if (typeof out?.total === 'number') st.songArtTotal = out.total;
        st.songArtNext = next;
        return { stale: false, fresh };
      } catch (err) {
        if (gen !== st.gen) return { stale: true, fresh: [] };
        st.songArtError = err?.message || '读不到曲绘';
        st.songArtErrorMore = more;
        return { stale: false, fresh: [], error: st.songArtError };
      } finally {
        if (gen === st.gen) st.songArtLoading = false;
      }
    },
    loadMineSearch(q, { more = false } = {}) {
      const word = String(q || '').trim();
      if (more && (!word || st.mineSearchFor !== word || !st.mineSearchNext)) return Promise.resolve();
      if (word && st.mineSearchFor === word) {
        if (mineSearchFlight) return mineSearchFlight;
        if (!more && !st.mineSearchError) return Promise.resolve();
      }
      const epoch = ++mineSearchEpoch;
      mineSearchFlight = null;
      st.mineSearchFor = word;
      if (!more) {
        st.mineSearchSongArt = [];
        st.mineSearchNext = null;
        st.mineSearchIncomplete = false;
      }
      st.mineSearchError = '';
      st.mineSearchLoading = Boolean(word);
      if (!word) return Promise.resolve();
      const qs = new URLSearchParams({ scope: 'song_art', q: word, limit: '120' });
      const priorCursor = more ? st.mineSearchNext : null;
      if (priorCursor) qs.set('before_id', String(priorCursor));
      mineSearchFlight = Promise.resolve()
        .then(() => api(`/api/atelier/results?${qs}`))
        .then((out) => {
          if (epoch !== mineSearchEpoch) return;
          if (!Array.isArray(out?.images)) throw new Error('invalid search results');
          const seen = new Set(st.mineSearchSongArt.map((item) => String(item.id)));
          const fresh = out.images.filter((item) => {
            if (item?.id == null || seen.has(String(item.id))) return false;
            seen.add(String(item.id));
            return true;
          });
          st.mineSearchSongArt = st.mineSearchSongArt.concat(fresh);
          const next = Number(out.next_before_id);
          const advances = Number.isSafeInteger(next) && next > 0 && (!priorCursor || next < priorCursor);
          st.mineSearchNext = out.has_more && advances ? next : null;
          st.mineSearchIncomplete = Boolean(out.has_more && !advances);
        })
        .catch(() => {
          if (epoch === mineSearchEpoch) st.mineSearchError = '曲绘搜索没完成，可重试';
        })
        .finally(() => {
          if (epoch !== mineSearchEpoch) return;
          st.mineSearchLoading = false;
          mineSearchFlight = null;
        });
      return mineSearchFlight;
    },
  };
}

export async function loadMineGridContent(mine, { mineQ, activeCat, retryPartial, showPending, loadSongArt }) {
  const loadLocalWorks = () => [
    mine.loadWorks({ force: Boolean(retryPartial && mine.st.worksError) }),
    mine.ensureDrawings({ force: Boolean(retryPartial && mine.st.drawingsError) }),
    mine.loadRenders({ force: Boolean(retryPartial && mine.st.rendersError) }),
  ];
  if (mineQ) {
    const pending = [...loadLocalWorks(), mine.loadMineSearch(mineQ)];
    showPending();
    await Promise.all(pending);
  } else if (activeCat === TRASH_CAT) {
    await mine.ensureDrawings();
  } else if (activeCat === MINE_ALL) {
    await Promise.all([...loadLocalWorks(),
      mine.loadFeaturedSongArt({ force: Boolean(retryPartial && mine.st.featuredSongArtError) })]);
  } else if (activeCat === MINE_WORKS) {
    await Promise.all([mine.loadWorks({ force: true }), mine.ensureDrawings({ force: true }), mine.loadRenders({ force: true })]);
  } else if (activeCat === MINE_SONG_ART) {
    await loadSongArt({ more: false });
  }
}

export function mineViewNotes({ activeCat, mineQ, wallTheme, shuffleSeed, items, all, trashed, st }, { loadMore, retryGrid, retrySongArt = null }) {
  const aliveWallCount = all.length - [...trashed].filter((k) => k.startsWith('wall:')).length;
  const status = describeMineStatus({ activeCat, mineQ, wallTheme, shuffleSeed, items, aliveWallCount, st });
  if (!mineQ && activeCat === MINE_SONG_ART) {
    const onRetry = () => st.songArtErrorMore && retrySongArt ? void retrySongArt() : void retryGrid();
    return {
      count: status.count,
      empty: [status.empty, {retry:status.retry, onRetry}],
      more: [items.length ? status.retryMessage : '', {retry:Boolean(status.retry && items.length), onRetry}],
    };
  }
  const canRetryPartial = mineQ || activeCat === MINE_ALL || activeCat === MINE_WORKS;
  const onRetry = () => {
    if (mineQ && st.mineSearchError && st.mineSearchNext) void loadMore();
    else void retryGrid({ retryPartial: true });
  };
  const empty = [status.empty, { retry: status.retry, ...(canRetryPartial ? { onRetry } : {}) }];
  if (!canRetryPartial) return { count: status.count, empty };
  const more = mineQ && st.mineSearchNext && !st.mineSearchLoading && !status.retry
    ? ['还有匹配的曲绘', { actionLabel: '加载更多曲绘', onAction: () => { void loadMore(); } }]
    : [items.length ? status.retryMessage : '', { retry: Boolean(status.retry && items.length), onRetry }];
  return { count: status.count, empty, more };
}

export function describeMineStatus({ activeCat, mineQ, wallTheme, shuffleSeed, items, aliveWallCount, st }) {
  const workErrors = st.worksError || st.drawingsError || st.rendersError;
  const partial = () => ({
    count: items.length ? `${items.length} 张 · 部分来源未刷新` : '部分来源未刷新',
    empty: items.length ? '' : '暂时读不到所有来源，可重试',
    retry: true,
    retryMessage: '部分来源未刷新，可以重试',
  });
  if (mineQ) {
    if (st.mineSearchFor === mineQ && (st.mineSearchLoading || st.mineSearchError || st.mineSearchIncomplete)) {
      const partial = items.length ? ` · 已有 ${items.length} 张` : '';
      return {
        count: (st.mineSearchLoading ? '曲绘搜索中' : '曲绘未查全') + partial,
        empty: items.length ? '' : (st.mineSearchError || (st.mineSearchLoading ? '正在搜索曲绘…' : '暂时无法继续加载曲绘')),
        retry: Boolean(st.mineSearchError),
        retryMessage: st.mineSearchError,
      };
    }
    if (workErrors) return partial();
    return {
      count: items.length
        ? `搜「${mineQ}」· ${items.length} 张${st.mineSearchNext ? ' · 还有更多曲绘' : ''}`
        : `没搜到「${mineQ}」`,
      empty: items.length > 0 ? '' : `没搜到和「${mineQ}」相关的壁纸、画作或曲绘`,
      retry: false,
    };
  }
  if (activeCat === TRASH_CAT) {
    return { count: `删掉的 ${items.length} 张 · 点开可以恢复`, empty: items.length > 0 ? '' : '没有删掉的图', retry: false };
  }
  if (activeCat === MINE_WORKS) {
    if (workErrors) return partial();
    return {
      count: items.length ? `画作 ${items.length} 张` : '还没有画作',
      empty: items.length > 0 ? '' : '还没有画作。点右上角「去画桌」画一张，或在对话里说想看什么画面。',
      retry: false,
    };
  }
  if (activeCat === MINE_SONG_ART) {
    const errMsg = st.songArtError;
    const count = st.songArtTotal ? `曲绘 ${items.length}/${st.songArtTotal} 张` : (items.length ? `曲绘 ${items.length} 张` : '还没有曲绘');
    return {
      count: errMsg ? (items.length ? `${count} · ${st.songArtErrorMore ? '下一页未加载' : '仍显示上次结果'}` : errMsg) : count,
      empty: items.length > 0 ? '' : (errMsg || '还没有曲绘，在听歌页就能自动生成。'),
      retry: Boolean(errMsg),
      retryMessage: errMsg,
    };
  }
  if (activeCat === MINE_WALLS) {
    const label = wallTheme ? (THEME_LABELS[wallTheme] || '壁纸') : '全部壁纸';
    const effTotal = (presentStaticPaths instanceof Set || brokenWallKeys.size > 0) && latestAliveWallCount !== null
      ? latestAliveWallCount
      : aliveWallCount;
    return { count: `${label} ${items.length} 张 · 共 ${effTotal} 张`, empty: items.length > 0 ? '' : '这一主题暂时没有壁纸', retry: false };
  }
  if (workErrors || st.featuredSongArtError) return partial();
  return {
    count: shuffleSeed ? `随机逛逛 · ${items.length} 张` : `全部 · ${items.length} 张`,
    empty: items.length > 0 ? '' : '还没有图',
    retry: false,
  };
}

// 看图专用的线条图标，照 SF Symbols 的比例画：1.7 粗、圆头圆角、留足视觉余量
const GLYPHS = {
  search: '<circle cx="10.6" cy="10.6" r="6.1"/><path d="M15.1 15.1 19.6 19.6"/>',
  sliders: '<path d="M4.5 7.5h9.5M17.5 7.5h2M4.5 16.5h2M10 16.5h9.5"/><circle cx="15.8" cy="7.5" r="1.9"/><circle cx="8.2" cy="16.5" r="1.9"/>',
  heart: '<path d="M12 19.2s-6.9-4.1-6.9-9.2A3.9 3.9 0 0 1 12 7.6a3.9 3.9 0 0 1 6.9 2.4c0 5.1-6.9 9.2-6.9 9.2z"/>',
  heartFill: '<path fill="currentColor" d="M12 19.2s-6.9-4.1-6.9-9.2A3.9 3.9 0 0 1 12 7.6a3.9 3.9 0 0 1 6.9 2.4c0 5.1-6.9 9.2-6.9 9.2z"/>',
  info: '<circle cx="12" cy="12" r="8.2"/><path d="M12 11v5"/><circle cx="12" cy="7.9" r=".6" fill="currentColor"/>',
  download: '<path d="M12 4.8v10M7.8 10.8 12 15l4.2-4.2M5.5 19.2h13"/>',
  more: '<circle cx="6.5" cy="12" r="1.1" fill="currentColor"/><circle cx="12" cy="12" r="1.1" fill="currentColor"/><circle cx="17.5" cy="12" r="1.1" fill="currentColor"/>',
  back: '<path d="M14.6 5.6 8.2 12l6.4 6.4"/>',
  open: '<path d="M9.5 6.5h-3a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h9a2 2 0 0 0 2-2v-3M13 4.8h6.2V11M19.2 4.8l-8.4 8.4"/>',
  trash: '<path d="M5 7.2h14M9.6 7.2V5.4h4.8v1.8M7 7.2l.8 11.2a1.6 1.6 0 0 0 1.6 1.4h5.2a1.6 1.6 0 0 0 1.6-1.4L17 7.2"/>',
  clock: '<circle cx="12" cy="12" r="7.6"/><path d="M12 8v4.3l2.8 1.7"/>',
  tag: '<path d="M4.8 12.4V5.6a.8.8 0 0 1 .8-.8h6.8l7 7a1.2 1.2 0 0 1 0 1.7l-5.1 5.1a1.2 1.2 0 0 1-1.7 0z"/><circle cx="8.6" cy="8.6" r="1.2"/>',
  close: '<path d="M7 7l10 10M17 7 7 17"/>',
  book: '<path d="M12 6.6c-1.8-1.3-4.3-1.8-7.2-1.6v12.6c2.9-.2 5.4.3 7.2 1.6 1.8-1.3 4.3-1.8 7.2-1.6V5c-2.9-.2-5.4.3-7.2 1.6zM12 6.6v12.6"/>',
  play: '<path d="M8.5 6.2v11.6L17.8 12z"/>',
  stack: '<rect x="4.8" y="8.4" width="14.4" height="10.8" rx="2.2"/><path d="M7.2 5.6h9.6M9.4 3.4h5.2"/>',
  shuffle: '<path d="M16.5 5.5h3v3M4.5 17.5h2.8a4 4 0 0 0 3.2-1.6l3-4a4 4 0 0 1 3.2-1.6h2.8M16.5 18.5h3v-3M4.5 6.5h2.8a4 4 0 0 1 3.2 1.6l.6.8M13.2 15.1l.3.4a4 4 0 0 0 3.2 1.6h2.8"/>',
  chevronDown: '<path d="M6.5 9.5 12 15l5.5-5.5"/>',
  check: '<path d="M5.5 12.6 10 17l8.5-9.5"/>',
};

export function glyph(name) {
  const span = document.createElement('span');
  span.className = 'gx-glyph';
  span.setAttribute('aria-hidden', 'true');
  span.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">${GLYPHS[name] || ''}</svg>`;
  return span;
}

export function createWallMigrator({ api, toast, allWalls, galleryUrls, galleryDirectUrls, migrateBtn, onDone }) {
  let photosConnected = false;
  let migrateBusy = false;
  sharedGalleryUrls = galleryUrls;
  async function refreshGalleryIndex() {
    const staticTask = (async () => {
      try {
        const stOut = await api('/api/atelier/static-walls');
        if (Array.isArray(stOut?.paths)) setPresentStaticPaths(stOut.paths);
      } catch { /* 接口不可达时不误杀本地清单 */ }
    })();
    try {
      const st = await api('/api/connect/gphotos');
      photosConnected = Boolean(st?.connected);
      migrateBtn.hidden = !photosConnected;
      migrateBtn.textContent = st?.walls_migrated ? `继续迁相册（已 ${st.walls_migrated}）` : '迁到谷歌相册';
    } catch {
      photosConnected = false;
      migrateBtn.hidden = true;
    }
    try {
      const out = await api('/api/gallery/media?kind=wall&limit=500&direct=1');
      galleryUrls.clear();
      galleryDirectUrls?.clear?.();
      for (const it of (out?.items || [])) {
        if (it.local_key && it.photos_media_id) {
          galleryUrls.set(it.local_key, it.url);
          if (it.direct_base_url) galleryDirectUrls?.set?.(it.local_key, it.direct_base_url);
        }
      }
    } catch { /* 没连或表空都行 */ }
    await staticTask;
  }
  async function migrateWalls() {
    if (!photosConnected || migrateBusy) return;
    migrateBusy = true;
    migrateBtn.disabled = true;
    migrateBtn.textContent = '正在迁…';
    const availTotal = allWalls.filter((w) => isWallAvailable(w, galleryUrls)).length;
    const pending = allWalls.filter((w) => w?.id && w?.src && !galleryUrls.has(w.id) && isWallAvailable(w, galleryUrls));
    let done = 0;
    let failed = 0;
    try {
      for (let i = 0; i < pending.length; i += 10) {
        const chunk = pending.slice(i, i + 10).map((w) => ({
          id: w.id, src: w.src, cat: w.cat || '', name: shortWallName(w),
        }));
        const out = await api('/api/gallery/migrate', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ items: chunk }),
        });
        let sampleErr = '';
        for (const r of (out?.results || [])) {
          if (r.ok) {
            done += 1;
            if (r.url && r.local_key) galleryUrls.set(r.local_key, r.url);
            else if (r.id && r.local_key) galleryUrls.set(r.local_key, `/api/gallery/media/${r.id}/image`);
          } else {
            failed += 1;
            if (!sampleErr && r.error) sampleErr = String(r.error);
          }
        }
        migrateBtn.textContent = `正在迁… ${galleryUrls.size}/${availTotal || allWalls.length}`;
        if (failed && !done && sampleErr) {
          toast(`没迁成：${sampleErr}`);
          break;
        }
      }
      if (!(failed && !done)) {
        toast(failed ? `迁了 ${done} 张，${failed} 张没成` : `已迁 ${done || galleryUrls.size} 张到谷歌相册`);
      }
      await refreshGalleryIndex();
      await onDone();
    } catch (err) {
      toast(err?.message || '没迁成');
    } finally {
      migrateBusy = false;
      migrateBtn.disabled = false;
      await refreshGalleryIndex();
    }
  }
  return { refreshGalleryIndex, migrateWalls };
}

export function isPermanentDeleteItem(item) {
  return Boolean(item && (item.kind === 'atelier' || item.kind === 'draw'));
}

export function removeMineItemFromState(st, item) {
  if (!st || !item) return;
  if (item.kind === 'atelier') {
    const id = Number(item.id);
    const hadSong = st.songArtImages.some((x) => Number(x.id) === id);
    st.worksImages = st.worksImages.filter((x) => Number(x.id) !== id);
    st.featuredSongArt = st.featuredSongArt.filter((x) => Number(x.id) !== id);
    st.songArtImages = st.songArtImages.filter((x) => Number(x.id) !== id);
    st.mineSearchSongArt = st.mineSearchSongArt.filter((x) => Number(x.id) !== id);
    st.drawings = st.drawings.filter((x) => Number(x.atelier_image_id || 0) !== id);
    if ((hadSong || item.isSongArt) && st.songArtTotal > 0) st.songArtTotal -= 1;
  } else if (item.kind === 'draw') {
    const id = Number(item.id);
    const aid = Number(item.atelierImageId || 0);
    st.drawings = st.drawings.filter((x) => Number(x.id) !== id);
    if (aid) {
      st.worksImages = st.worksImages.filter((x) => Number(x.id) !== aid);
      st.featuredSongArt = st.featuredSongArt.filter((x) => Number(x.id) !== aid);
      st.songArtImages = st.songArtImages.filter((x) => Number(x.id) !== aid);
      st.mineSearchSongArt = st.mineSearchSongArt.filter((x) => Number(x.id) !== aid);
    }
  }
}

export async function confirmPermanentDeleteItem(confirmDialog, { viewer, delBtn, fallbackTile } = {}) {
  const active = document.activeElement instanceof HTMLElement && document.activeElement.isConnected
    ? document.activeElement
    : null;
  const returnFocus = active
    && active !== document.body
    && !active.closest('[hidden]')
    && !active.closest('.sp-gal-menu')
    ? active
    : (fallbackTile || null);
  const ok = await confirmDialog('永久删除这张图？', {
    detail: '会从箱庭彻底删掉，并从谷歌相册「箱庭」移出（谷歌相册主图库因接口限制无法由第三方删除）。',
    confirm: '永久删除',
    cancel: '取消',
    destructive: true,
  });
  if (!ok) {
    if (returnFocus && returnFocus.isConnected && !returnFocus.closest('[hidden]') && !returnFocus.disabled) {
      returnFocus.focus({ preventScroll: true });
    } else if (viewer && !viewer.hidden && delBtn && !delBtn.hidden && !delBtn.disabled) {
      delBtn.focus({ preventScroll: true });
    }
  }
  return ok;
}

export function restoreGalleryViewerFocus({ viewer, delBtn, useBtn, fallbackNode } = {}) {
  if (document.activeElement && document.activeElement !== document.body && !document.activeElement.closest('[hidden]')) return;
  if (viewer && !viewer.hidden) {
    const fallback = delBtn && !delBtn.hidden && !delBtn.disabled ? delBtn : useBtn;
    if (fallback && !fallback.hidden && !fallback.disabled) fallback.focus({ preventScroll: true });
    return;
  }
  if (fallbackNode && fallbackNode.isConnected && !fallbackNode.closest('[hidden]')) {
    fallbackNode.focus({ preventScroll: true });
  }
}

export async function permanentDeleteMineItem(api, item) {
  const endpoint = item.kind === 'atelier'
    ? `/api/atelier/images/${item.id}/delete`
    : `/api/nijika/drawings/${item.id}/delete`;
  const out = await api(endpoint, { method: 'POST' });
  if (out?.gphotos_removed) return '已永久删除，并已从谷歌相册「箱庭」移出';
  if (out?.gphotos_note) return '已在箱庭永久删除（谷歌相册未同步移出）';
  return '已永久删除';
}

export async function runGalleryTrashAction({
  item, restoring, fallbackTile, viewer, delBtn, useBtn,
  confirmDialog, api, toast, mineSt, setTrashed, isSameTarget,
  onConfirmState, onDeleteState, onAfterMutation, showUndoToast, getAfterFocusNode,
}) {
  const permanent = !restoring && isPermanentDeleteItem(item);
  if (permanent) {
    onConfirmState(true);
    let confirmed = false;
    try {
      confirmed = await confirmPermanentDeleteItem(confirmDialog, { viewer, delBtn, fallbackTile });
    } finally {
      onConfirmState(false);
    }
    if (!confirmed || !isSameTarget()) {
      restoreGalleryViewerFocus({ viewer, delBtn, useBtn, fallbackNode: fallbackTile });
      return;
    }
  }
  onDeleteState(true);
  try {
    let msg = restoring ? '已恢复' : '已删除';
    if (permanent) {
      msg = await permanentDeleteMineItem(api, item);
      removeMineItemFromState(mineSt, item);
    } else {
      await setTrashed(item, !restoring);
    }
    await onAfterMutation();
    if (restoring || permanent) toast(msg);
    else showUndoToast(msg);
  } catch (err) {
    toast(err?.message || (restoring ? '没恢复成' : '没删成'), 'error');
  } finally {
    onDeleteState(false);
    restoreGalleryViewerFocus({ viewer, delBtn, useBtn, fallbackNode: getAfterFocusNode() });
  }
}
