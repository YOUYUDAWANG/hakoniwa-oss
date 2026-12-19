// 曲绘 2.0 第三期：「曲绘画册」PinPix 无框瀑布流 + 「专辑统一画风连载」工具条（music-art-gallery.js）
// 视觉样板：PinPix + macOS 照片（三列窄缝瀑布流、12px 圆角、图即卡片无边框、0.16s 干脆切换不黑屏）。

import { el, api, post, toast, confirmDialog } from '../lib.js';
import { spIcon } from './space-icons.js';
import {
  STYLE_CATALOG, selectSongArt, setSongArtCover, archiveSongArtImage, deleteSongArtImage,
  resolveSongArtOrientation, songArtItemOrientation,
} from './music-song-art.js';
import { openSharedArtViewer, closeSharedArtViewer } from './music-art-lightbox.js';
import { musicPlayer } from '../views/os-music.js';

export function closeSongArtGalleryViewer() {
  closeSharedArtViewer();
}

function attachThumbFallback(imgEl, fullUrl) {
  if (!fullUrl) return;
  imgEl.addEventListener('error', () => {
    if (!imgEl.dataset.fb) {
      imgEl.dataset.fb = '1';
      imgEl.src = fullUrl;
    }
  });
}

const albumStyleWrites = new Map();

/** 专辑详情页顶部：「为本专定画风」+「补画未画曲目」控制条 */
export function buildAlbumArtSeriesBar({ album, songs }) {
  const albumId = String(album?.id || '');
  if (!albumId || !Array.isArray(songs) || !songs.length) return null;

  const wrap = el('div', { class: 'spm-alb-art-bar' });
  let curStyle = '';
  let curLabel = '';
  let picking = false;
  let filling = false;
  let prefSeq = 0;
  let loadingPref = true;
  let pendingStyle = null;
  const prefsPath = `/api/music/song-art/albums/${encodeURIComponent(albumId)}/prefs`;

  function applyStyle(receipt) {
    curStyle = String(receipt?.style_key || '');
    curLabel = String(receipt?.style_label || '');
  }

  async function loadPref() {
    const seq = ++prefSeq;
    try {
      let pending;
      while ((pending = albumStyleWrites.get(albumId))) await pending.catch(() => {});
      if (seq !== prefSeq) return;
      const r = await api(prefsPath);
      if (seq === prefSeq && r?.ok) applyStyle(r);
    } catch { /* fill can use the server's default when the read fails */ }
    finally {
      loadingPref = false;
      if (seq === prefSeq) paint();
    }
  }

  async function saveStyle(nextKey) {
    if (nextKey === pendingStyle || (pendingStyle === null && !loadingPref && nextKey === curStyle)) return;
    const seq = ++prefSeq;
    const prior = albumStyleWrites.get(albumId);
    pendingStyle = nextKey;
    paint();
    // A response guard alone won't stop an older write from persisting later.
    const write = (prior?.catch(() => {}) || Promise.resolve()).then(async () => {
      const r = await post(prefsPath, {
        album_name: album?.name || '', artist_name: album?.artist || '', style_key: nextKey,
      });
      if (!r?.ok) throw new Error(r?.error || '没存上，稍后再试');
      return r;
    });
    albumStyleWrites.set(albumId, write);
    try {
      const r = await write;
      // A superseded success is still the last confirmed state if the next write fails.
      applyStyle(r);
      if (seq !== prefSeq) return;
      picking = false;
      if (wrap.isConnected) toast(curLabel ? `这张专辑默认曲绘画风已定为「${curLabel}」` : '已解除专辑专属画风，恢复跟随全局');
    } catch (err) {
      if (seq === prefSeq && wrap.isConnected) toast(err?.message || '没存上，稍后再试', 'error');
    } finally {
      if (albumStyleWrites.get(albumId) === write) albumStyleWrites.delete(albumId);
      if (seq === prefSeq) {
        loadingPref = false;
        pendingStyle = null;
        paint();
      }
    }
  }

  async function doFill() {
    if (filling || loadingPref || pendingStyle !== null || albumStyleWrites.has(albumId)) return;
    const styleKey = curStyle, styleLabel = curLabel;
    filling = true;
    paint();
    try {
      const r = await post(`/api/music/song-art/albums/${encodeURIComponent(albumId)}/fill`, {
        album_name: album?.name || '',
        artist_name: album?.artist || '',
        style_key: styleKey,
        songs: songs.map((s) => ({
          id: s.id, title: s.title || '', artist: s.artist || album?.artist || '', album: s.album || album?.name || '',
        })),
      });
      if (!r || r.ok === false) {
        toast((r && r.error) || '补画没排上，请检查生图设置', 'error');
      } else if (r.queued === 0 && r.pending > 0) {
        toast(`还有 ${r.pending} 首正在排队或绘制`);
      } else if (r.queued === 0 && r.remaining > 0) {
        toast(r.error || `还有 ${r.remaining} 首未补画`, 'error');
      } else if (r.queued === 0) {
        toast(`这张专辑 ${r.total_tracks} 首的曲绘都已经齐了`);
      } else {
        const tail = r.remaining > 0 ? `（单次最多排 8 首，剩余 ${r.remaining} 首可稍后再点）` : '';
        toast(`已排入队列补画 ${r.queued} 首${styleLabel ? ` · ${styleLabel}` : ''}${tail}`);
      }
    } catch (err) {
      toast(err?.message || '补画请求失败', 'error');
    } finally {
      filling = false;
      paint();
    }
  }

  function paint() {
    const prevFocus = document.activeElement;
    const restore = wrap.contains(prevFocus);
    const activeKey = pendingStyle ?? curStyle;
    const styleBtn = el('button', {
      type: 'button', class: `sp-chip-btn${activeKey ? ' is-active' : ''}`, 'aria-expanded': String(picking),
      onclick: () => { picking = !picking; paint(); },
    }, spIcon('sparkles'), el('span', {}, pendingStyle !== null ? '正在保存画风…' : (curLabel ? `专辑画风 · ${curLabel}` : '为本专定画风')));

    const fillBtn = el('button', {
      type: 'button', class: 'sp-chip-btn', 'data-album-fill': '', disabled: (filling || loadingPref || pendingStyle !== null) || null,
      onclick: () => void doFill(),
    }, spIcon('image'), el('span', {}, filling ? '排队中…' : '补画未画曲目'));

    const children = [el('div', { class: 'spm-row' }, styleBtn, fillBtn)];
    if (picking) {
      const pills = [
        el('button', {
          type: 'button', class: `spm-gal-chip${!activeKey ? ' is-active' : ''}`, 'data-style-key': '', 'aria-pressed': String(!activeKey),
          onclick: () => void saveStyle(''),
        }, '跟随全局'),
        ...STYLE_CATALOG.map(([k, name]) => el('button', {
          type: 'button', class: `spm-gal-chip${activeKey === k ? ' is-active' : ''}`, 'data-style-key': k, 'aria-pressed': String(activeKey === k),
          onclick: () => void saveStyle(k),
        }, name)),
      ];
      children.push(el('div', { class: 'spm-alb-style-Sheet' }, ...pills));
    }
    wrap.replaceChildren(...children);
    if (restore) {
      const equivalent = Array.from(wrap.querySelectorAll('[data-style-key]')).find((button) => button.dataset.styleKey === prevFocus.dataset.styleKey);
      (equivalent || (prevFocus.dataset.albumFill != null && !fillBtn.disabled ? fillBtn : styleBtn)).focus({ preventScroll: true });
    }
  }

  paint();
  void loadPref();
  return wrap;
}


/** 曲库独立视图：「曲绘画册」（PinPix 瀑布流 + 多维筛选 + 全图沉浸速览与一键播歌） */
export function songArtGalleryPage({ navigate }) {
  let tab = 'all';         // 'all' | 'landscape' | 'portrait' | 'starred' | 'albums' | 'artists' | 'styles' | 'archived'
  let subAlbum = '';
  let subArtist = '';
  let subStyle = '';
  let searchQ = '';
  let data = null;
  let loading = true;
  let loadingMore = false;
  let loadError = false, pageError = false;
  let dataScope = '', moreButton = null, subBarTab = '';
  let pendingScope = '';
  let viewerIdx = -1;
  let searchTimer = 0, composingSearch = false;
  let reqSeq = 0;
  let activeRead = null;
  let playIntent = 0;

  const root = el('div', { class: 'spm-gal-root' });
  const topBar = el('div', { class: 'spm-gal-top' });
  const subBar = el('div', { class: 'spm-gal-sub' });
  const content = el('div', { class: 'spm-gal-content' });
  root.append(topBar, subBar, content);

  const curViewportOrientation = () => resolveSongArtOrientation();
  const itemOrientation = (im) => songArtItemOrientation(im);

  async function playSongOf(item, { applyArt = true } = {}) {
    if (!item?.song_id) return;
    const intent = ++playIntent;
    const control = musicPlayer.controlVersion();
    const stillHere = () => root.isConnected && intent === playIntent;
    try {
      let track = null;
      if (String(item.song_id).startsWith('online:')) {
        track = { id: item.song_id, title: item.title || '未知曲目', artist: item.artist || '', album: item.album || '', albumId: item.album_id || '' };
      } else {
        const res = await api(`/api/music/song/${encodeURIComponent(item.song_id)}`).catch(() => null);
        track = res?.song || { id: item.song_id, title: item.title || '未知曲目', artist: item.artist || '', album: item.album || '', albumId: item.album_id || '' };
      }
      if (!stillHere() || musicPlayer.controlVersion() !== control) return;
      const receipt = await musicPlayer.play([track], 0);
      if (!stillHere() || receipt?.reason === 'superseded') return;
      if (receipt?.ok === false) throw new Error('playback_failed');
      if (String(musicPlayer.current()?.id || '') !== String(item.song_id)) return;
      const imOrient = itemOrientation(item);
      const vpOrient = curViewportOrientation();
      if (applyArt && item.image_id && !item.archived) {
        if (imOrient === vpOrient) {
          void selectSongArt(Number(item.image_id), String(item.song_id)).catch(() => {});
          toast(`正在播放《${item.title || '这首歌'}》`);
        } else {
          toast(`正在播放《${item.title || '这首歌'}》（${imOrient === 'portrait' ? '竖屏' : '横屏'}曲绘已与当前画幅隔离）`);
        }
      } else {
        toast(`正在播放《${item.title || '这首歌'}》`);
      }
    } catch {
      if (stillHere()) toast('暂时没能播放这首歌', 'error');
    }
  }

  function updateMoreButton() {
    if (!moreButton) return;
    const shown = data?.items?.length || 0;
    moreButton.setAttribute('aria-disabled', String(loadingMore));
    moreButton.textContent = loadingMore ? '正在展开更多…' : pageError ? '再试一次加载更多'
      : `展开更多（已显示 ${shown} / ${data.total || shown} 张）`;
  }

  function searchParams() {
    const filterMode = tab === 'starred' ? 'starred' : tab === 'archived' ? 'archived' : 'all';
    const qs = new URLSearchParams({ filter: filterMode, limit: '160', offset: '0' });
    if (tab === 'landscape' || tab === 'portrait') qs.set('orientation', tab);
    if (subAlbum) qs.set('album_id', subAlbum);
    if (subArtist) qs.set('artist', subArtist);
    if (subStyle) qs.set('style', subStyle);
    if (searchQ.trim()) qs.set('q', searchQ.trim());
    return qs;
  }

  async function reload({ append = false } = {}) {
    const qs = searchParams();
    const scope = qs.toString();
    if (append && (loading || loadingMore || data?.next_offset == null || scope !== dataScope)) return;
    if (!append) { clearTimeout(searchTimer); searchTimer = 0; }
    const seq = ++reqSeq;
    activeRead?.abort();
    const read = new AbortController();
    activeRead = read;
    const ownsView = () => seq === reqSeq && scope === searchParams().toString();
    const appendFrom = append ? data.items.length : null;
    const retrying = loadError;
    loadError = false;
    pageError = false;
    if (append) {
      loadingMore = true;
      qs.set('offset', String(data.next_offset));
      updateMoreButton();
    } else {
      loading = true;
      if (scope !== dataScope || tab !== subBarTab || pendingScope || retrying) showPendingScope(scope);
    }
    try {
      const nextData = await api(`/api/music/song-art/gallery?${qs.toString()}`, { signal: read.signal });
      if (!ownsView()) return;
      if (append) {
        const items = [...data.items];
        const known = new Set(items.map((item) => item.image_id));
        for (const item of nextData.items || []) {
          if (item.image_id != null && known.has(item.image_id)) continue;
          known.add(item.image_id);
          items.push(item);
        }
        const next = nextData.next_offset;
        data = { ...nextData, playlist: data.playlist, items,
          next_offset: next != null && Number(next) > Number(qs.get('offset')) ? next : null };
      } else data = nextData;
      dataScope = scope;
    } catch {
      if (!ownsView()) return;
      if (append) pageError = true;
      else loadError = true;
    } finally {
      if (activeRead === read) activeRead = null;
      if (ownsView()) {
        loading = false;
        loadingMore = false;
        pendingScope = '';
        if (pageError) updateMoreButton();
        else render(appendFrom);
      }
    }
  }

  async function setCoverItem(item) {
    if (!item.song_id) return;
    const nextId = item.is_cover ? 0 : Number(item.image_id);
    const orient = itemOrientation(item);
    try {
      let ok = false;
      let savedCover = null;
      if (orient === curViewportOrientation()) {
        const r = await setSongArtCover(nextId, String(item.song_id));
        if (r && r.ok !== false) { ok = true; savedCover = r.cover_image_id; }
      }
      if (!ok) {
        const direct = await post(`/api/music/song-art/${encodeURIComponent(item.song_id)}/cover`, {
          image_id: nextId || null,
          orientation: orient,
        });
        if (direct && direct.ok !== false) { ok = true; savedCover = direct.cover_image_id; }
      }
      if (ok) {
        toast(savedCover ? `已设为《${item.title || '这首'}》的${orient === 'portrait' ? '竖屏' : '横屏'}主封面` : '已取消主封面锁定');
        await reload();
      }
    } catch {
      toast('主封面没存上', 'error');
    }
  }

  async function archiveItem(item, archived) {
    try {
      const r = await archiveSongArtImage(Number(item.image_id), archived, String(item.song_id || ''));
      if (!r || r.ok === false) {
        await post(`/api/music/song-art/images/${item.image_id}/archive`, { archived });
      }
      viewerIdx = -1;
      toast(archived ? '已归档隐藏' : '已恢复到画册');
      await reload();
    } catch {
      toast('操作没成，稍后再试', 'error');
    }
  }

  async function deleteItem(item) {
    const yes = await confirmDialog('彻底删除这张曲绘？', {
      detail: '删除后不可恢复；若只想从画册收起，点「归档隐藏」即可。',
      confirm: '彻底删除',
      destructive: true,
    });
    if (!yes) return;
    try {
      const r = await deleteSongArtImage(Number(item.image_id), String(item.song_id || ''));
      if (!r || r.ok === false) {
        await post(`/api/music/song-art/images/${item.image_id}/delete`, {});
      }
      viewerIdx = -1;
      toast('已彻底删除这张曲绘');
      await reload();
    } catch {
      toast('删除没成，稍后再试', 'error');
    }
  }

  function openViewer(idx) {
    const items = data?.items || [];
    if (idx < 0 || idx >= items.length) return;
    viewerIdx = idx;
    openSharedArtViewer({
      items,
      initialIndex: idx,
      onClose: () => { viewerIdx = -1; },
      renderActions: (item, { close: closeV }) => [
        item.song_id ? el('button', { type: 'button', class: 'spm-lb-pill is-apply', onclick: () => { closeV(); void playSongOf(item); } }, spIcon('play'), '播放并铺作背景') : null,
        Number.isSafeInteger(item.work_id) && item.work_id > 0 &&
          Number.isSafeInteger(item.version_id) && item.version_id > 0 ? el('button', {
          type: 'button', class: 'spm-lb-pill',
          onclick: () => {
            closeV();
            location.hash = `#/space/atelier?work=${item.work_id}&v=${item.version_id}`;
          },
        }, spIcon('pencil'), '回画桌接着改') : null,
        item.album_id && navigate ? el('button', { type: 'button', class: 'spm-lb-pill', onclick: () => { closeV(); navigate('album', item.album_id, { user: true }); } }, spIcon('disc'), '去专辑') : null,
        !item.archived && item.song_id ? el('button', {
          type: 'button', class: `spm-lb-pill${item.is_cover ? ' is-cover' : ''}`,
          onclick: async () => { closeV(); await setCoverItem(item); },
        }, spIcon('pin'), item.is_cover ? '主封面' : '设主封面') : null,
        el('button', {
          type: 'button', class: 'spm-lb-pill',
          onclick: () => { closeV(); void archiveItem(item, !item.archived); },
        }, spIcon(item.archived ? 'undo' : 'eyeOff'), item.archived ? '恢复' : '隐藏'),
        el('button', {
          type: 'button', class: 'spm-lb-pill is-danger',
          onclick: () => { void deleteItem(item).then(() => { if (viewerIdx === -1) closeV(); }); },
        }, spIcon('trash'), '删除'),
        el('button', { type: 'button', class: 'spm-lb-pill', onclick: closeV }, spIcon('close'), '关闭'),
      ],
    });
  }

  function queueGallerySearch() {
    searchQ = searchInput.value;
    const scope = searchParams().toString();
    if (scope !== dataScope || pendingScope) {
      // Draft IME text does not reach here. A committed filter owns the surface
      // immediately, including while the network request is still debounced.
      reqSeq++;
      activeRead?.abort();
      loading = true;
      showPendingScope(scope);
    }
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      if (root.isConnected) void reload();
    }, 240);
  }

  const searchInput = el('input', {
    type: 'search', class: 'sp-search-input is-compact', placeholder: '筛歌名、歌手、画风',
    'aria-label': '筛选曲绘画册', style: 'width:190px',
    oncompositionstart: () => {
      composingSearch = true;
      clearTimeout(searchTimer);
      searchTimer = 0;
    },
    oncompositionend: () => {
      composingSearch = false;
      queueGallerySearch();
    },
    oninput: (event) => { if (!composingSearch && !event.isComposing) queueGallerySearch(); },
  });

  const tabsWrap = el('div', { class: 'spm-lb-tabs spm-gal-tabs', role: 'tablist' });
  const tabBtns = new Map();
  for (const [id, initLabel] of [
    ['all', '全部 0'], ['landscape', '横屏 0'], ['portrait', '竖屏 0'], ['starred', '好评 0'], ['albums', '按专辑'],
    ['artists', '按歌手'], ['styles', '按画风'], ['archived', '已隐藏 0'],
  ]) {
    const b = el('button', {
      type: 'button', role: 'tab', 'aria-selected': String(tab === id),
      onclick: () => setTab(id),
    }, initLabel);
    tabBtns.set(id, b);
    tabsWrap.append(b);
  }
  topBar.append(tabsWrap, searchInput);

  function setTab(nextTab) {
    tab = nextTab;
    subAlbum = '';
    subArtist = '';
    subStyle = '';
    void reload();
  }

  function showPendingScope(scope) {
    const pendingView = `${tab}|${scope}`;
    if (pendingScope === pendingView) return;
    pendingScope = pendingView;
    moreButton = null;
    renderTabs();
    // Keep the facet filters usable within their own tab, but never retain
    // an album-specific play action or a previous tab's facet controls.
    if (tab !== subBarTab || tab === 'albums') subBar.replaceChildren();
    const label = data ? '正在切换曲绘筛选…' : '正在铺开曲绘画册…';
    if (content.firstElementChild?.textContent !== label || content.childElementCount !== 1) {
      content.replaceChildren(el('p', { class: 'spm-note', role: 'status' }, label));
    }
  }

  function renderTabs() {
    const counts = data?.facets?.counts || { all: 0, landscape: 0, portrait: 0, starred: 0, archived: 0 };
    const labels = {
      all: `全部 ${counts.all || 0}`,
      landscape: `横屏 ${counts.landscape || 0}`,
      portrait: `竖屏 ${counts.portrait || 0}`,
      starred: `好评 ${counts.starred || 0}`,
      albums: '按专辑',
      artists: '按歌手',
      styles: '按画风',
      archived: `已隐藏 ${counts.archived || 0}`,
    };
    for (const [id, btn] of tabBtns) {
      const nextText = labels[id] || id;
      if (btn.textContent !== nextText) btn.textContent = nextText;
      const selected = String(tab === id);
      if (btn.getAttribute('aria-selected') !== selected) btn.setAttribute('aria-selected', selected);
    }
  }

  function render(appendFrom = null) {
    const moreRow = appendFrom !== null ? moreButton?.parentElement : null;
    const keepPins = moreRow?.parentElement === content && content.querySelector('.spm-gal-masonry');
    if (!keepPins) moreButton = null;
    renderTabs();
    subBarTab = tab;
    subBar.replaceChildren();
    if (loadError) {
      content.replaceChildren(el('p', { class: 'spm-note', role: 'status' }, '曲绘画册读取失败。'),
        el('button', { type: 'button', class: 'sp-chip-btn', onclick: () => void reload() }, '重试'));
      return;
    }
    if (tab === 'artists') {
      const artists = data?.facets?.artists || [];
      subBar.append(...artists.map((a) => el('button', {
        type: 'button', class: `spm-gal-chip${subArtist === a.artist ? ' is-active' : ''}`,
        onclick: () => { subArtist = subArtist === a.artist ? '' : a.artist; void reload(); },
      }, `${a.artist} (${a.count})`)));
    } else if (tab === 'styles') {
      const styles = data?.facets?.styles || [];
      subBar.append(...styles.map((s) => el('button', {
        type: 'button', class: `spm-gal-chip${subStyle === s.style_key ? ' is-active' : ''}`,
        onclick: () => { subStyle = subStyle === s.style_key ? '' : s.style_key; void reload(); },
      }, `${s.style_label} (${s.count})`)));
    } else if (tab === 'albums' && subAlbum) {
      const curAlb = (data?.facets?.albums || []).find((a) => (a.album_id || a.album_key) === subAlbum);
      const albItems = (data?.items || []).filter((it) => it.song_id && !it.archived);
      const pageTracks = [...new Map(albItems.map((it) => [it.song_id, {
        id: it.song_id, title: it.title || '未知曲目', artist: it.artist || '', album: it.album || '', albumId: it.album_id || '',
      }])).values()];
      const playlist = data?.playlist;
      const fullTracks = Array.isArray(playlist?.tracks) ? playlist.tracks : null;
      const tracks = fullTracks || pageTracks;
      const isPartial = !fullTracks && data?.next_offset != null;
      const renderedAlbum = subAlbum;
      const readyScope = new URLSearchParams(dataScope);
      const playWholeBook = async () => {
        if (!tracks.length || loading || subAlbum !== renderedAlbum || readyScope.get('album_id') !== renderedAlbum
            || (readyScope.get('q') || '') !== searchQ.trim()) return;
        const intent = ++playIntent;
        const stillHere = () => root.isConnected && intent === playIntent;
        try {
          const firstSong = tracks[0].id;
          const receipt = await musicPlayer.play(tracks, 0);
          if (!stillHere() || receipt?.reason === 'superseded') return;
          if (receipt?.ok === false) throw new Error('playback_failed');
          const orient = curViewportOrientation();
          const firstImage = playlist?.first_art?.[orient]
            || albItems.find((it) => it.song_id === firstSong && itemOrientation(it) === orient)?.image_id;
          if (firstImage && String(musicPlayer.current()?.id || '') === String(firstSong)) {
            void selectSongArt(Number(firstImage), String(firstSong)).catch(() => {});
          }
          toast(isPartial ? `已播放已展开的 ${tracks.length} 首` : `开始连播画集《${curAlb?.album || '本专'}》（${tracks.length} 首）`);
        } catch {
          if (stillHere()) toast('画集暂时没能播放', 'error');
        }
      };
      subBar.append(
        el('div', { class: 'spm-gal-liner-hero' },
          curAlb?.cover_thumb ? el('img', { class: 'spm-gal-liner-cover', src: curAlb.cover_thumb, alt: '' }) : null,
          el('div', { class: 'spm-gal-liner-info' },
            el('div', { class: 'spm-gal-liner-top' },
              el('button', { type: 'button', class: 'spm-gal-chip', onclick: () => { subAlbum = ''; void reload(); } }, '← 全部画集'),
              curAlb?.style_label ? el('span', { class: 'spm-lb-badge is-cover', style: 'position:static' }, `连载画风 · ${curAlb.style_label}`) : null),
            el('strong', {}, curAlb?.album || '专辑画集'),
            el('small', {}, [curAlb?.artist, `${(data?.items || []).length} 幅曲绘`].filter(Boolean).join(' · '))),
          el('div', { class: 'spm-gal-liner-acts' },
            tracks.length ? el('button', { type: 'button', class: 'spm-art-go-btn', onclick: () => void playWholeBook() }, spIcon('play'), isPartial ? `播放已展开（${tracks.length} 首）` : '播放画集') : null,
            curAlb?.album_id && navigate ? el('button', { type: 'button', class: 'spm-gal-chip', onclick: () => navigate('album', curAlb.album_id, { user: true }) }, '定画风 / 补齐曲目') : null)),
      );
    }

    if (loading && !data) {
      content.replaceChildren(el('p', { class: 'spm-note', role: 'status' }, '正在铺开曲绘画册…'));
      return;
    }

    // 「按专辑」一级目录：精装专辑画集封面墙
    if (tab === 'albums' && !subAlbum) {
      const albums = data?.facets?.albums || [];
      if (!albums.length) {
        content.replaceChildren(el('p', { class: 'spm-note' }, '还没有带专辑信息的曲绘。'));
        return;
      }
      content.replaceChildren(el('div', { class: 'spm-gal-albums' },
        ...albums.map((a) => el('button', {
          type: 'button', class: 'spm-gal-book',
          onclick: () => { subAlbum = a.album_id || a.album_key; void reload(); },
        },
          el('div', { class: 'spm-gal-book-cover' },
            el('img', { src: a.cover_thumb, alt: a.album, loading: 'lazy' }),
            el('span', { class: 'spm-lb-badge' }, `${a.count} 张`),
            a.style_label ? el('span', { class: 'spm-lb-badge is-cover', style: 'left:auto;right:8px' }, a.style_label) : null),
          el('strong', {}, a.album),
          el('small', {}, a.artist || '')))));
      return;
    }

    const items = data?.items || [];
    if (!items.length) {
      content.replaceChildren(el('p', { class: 'spm-note' },
        searchQ.trim() ? '没有匹配的曲绘。' : tab === 'archived' ? '没有已隐藏的曲绘。' : tab === 'starred' ? '还没有打过「好」以上的曲绘。' : '还没有画过曲绘，在播放页点「曲绘」就能攒进这里。'));
      return;
    }

    const start = keepPins ? appendFrom : 0;
    const masonry = el('div', { class: 'spm-gal-masonry' },
      ...items.slice(start).map((im, localIndex) => {
        const idx = start + localIndex;
        const pinImg = el('img', { src: im.thumb_url || im.url, alt: im.title || '曲绘', loading: 'lazy', decoding: 'async' });
        attachThumbFallback(pinImg, im.url);
        return el('figure', {
          class: 'spm-gal-pin',
          onclick: () => openViewer(idx),
          ondblclick: (e) => { e.preventDefault(); void playSongOf(im); },
        }, el('button', {
          type: 'button', class: 'spm-gal-open',
          'aria-label': `查看曲绘《${im.title || '未命名曲目'}》${im.artist ? ` · ${im.artist}` : ''}`,
          onclick: (e) => { e.stopPropagation(); openViewer(idx); },
        }, pinImg),
          im.is_cover ? el('span', { class: 'spm-lb-badge is-cover' }, spIcon('pin'), '主封面')
            : im.song_image_count > 1 ? el('span', { class: 'spm-lb-badge' }, `${im.song_image_count} 张`) : null,
          el('figcaption', { class: 'spm-gal-cap' },
            el('strong', {}, im.title || '未命名曲目'),
            el('span', {}, [im.artist, im.style_label].filter(Boolean).join(' · ')),
            im.song_id ? el('button', {
              type: 'button', class: 'spm-gal-play', title: '播放这首歌', 'aria-label': `播放《${im.title || '这首歌'}》`,
              onclick: (e) => { e.stopPropagation(); void playSongOf(im); },
            }, spIcon('play')) : null));
      }));
    if (keepPins) {
      // Each loaded page is its own CSS columns group. Rebalancing the original
      // columns would move older pictures even if their DOM nodes survived.
      if (masonry.childElementCount) moreRow.before(masonry);
      if (data?.next_offset != null) {
        updateMoreButton();
      } else {
        if (document.activeElement === moreButton) {
          const pin = masonry.firstElementChild || moreRow.previousElementSibling?.lastElementChild;
          pin?.querySelector('.spm-gal-open')?.focus({ preventScroll: true });
        }
        moreRow.remove();
        moreButton = null;
      }
      return;
    }
    moreButton = data?.next_offset != null ? el('button', {
      type: 'button', class: 'sp-chip-btn', onclick: () => void reload({ append: true }),
    }) : null;
    updateMoreButton();
    const moreBtn = moreButton ? el('div', {
      class: 'spm-row', style: 'justify-content:center;margin:18px 0 8px', 'aria-live': 'polite',
    }, moreButton) : null;
    content.replaceChildren(...[masonry, moreBtn].filter(Boolean));
  }

  // Mount the filter and progress message without waiting for the first image page.
  void reload();
  return [el('div', { class: 'spm-head' },
    el('div', {}, el('h1', {}, '曲绘画册')),
    el('div', { class: 'spm-row' }, el('a', {
      class: 'sp-chip-btn spm-gal-rewind', href: '/static/lab/art-rewind/index.html', target: '_blank', rel: 'noopener',
      'aria-label': '听图 · 看曲绘猜歌（新标签页）',
    }, spIcon('music'), '听图 · 看曲绘猜歌'))), root];
}
