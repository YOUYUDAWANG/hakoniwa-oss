// 新空间听歌页的曲库（2026-11-12）：顶部搜索与分类 + 曲库内容。页面：现在听、专辑、歌单、歌手、喜欢的歌、虹夏带来的、搜索、虹夏接着放。
// 数据都来自 /api/music/*（和旧桌面的音乐同一套接口）。全部专辑、歌手、歌曲一页一页取；歌单能新建、改名、删除、加歌、移出。

import { el, api, post, toast, confirmDialog } from '../lib.js';
import { SONG_SORTS, songSort, songListQuery, applySongPage, songListSubtitle, songListFoot, newSongSeed, isNonSongTrack } from './music-library-list.js';
import { spIcon } from './space-icons.js';
import { formatChord, getBinding } from './space-shortcuts.js';
import { musicPlayer, musicAuto, musicRadio, musicSession, mmss, reportRecPresented } from '../views/os-music.js';
import { cleanName, iconBtn, chip, coverImg, toggleStar, openSongMenu, artistLinkNodes, albumLinkNode, filterPlayableList, songRowKeyboard } from './music-parts.js';
import { createIngestController, ingestWorkbenchPage } from './music-ingest.js';
import { buildHomeRecStage, buildRadioCockpitPage, syncHomeRadioStage } from './music-radio-view.js';
import {
  cloudHomePage, cloudFmPage, cloudPlaylistsPage, cloudDailyPage,
  cloudPlaylistDetailPage, cloudAlbumDetailPage, unifiedSearchPage,
  cloudShelfPage, trackMenuExtras, createTtlCache, abortActiveSearch,
} from './music-online.js';
import { createSearchTrigger } from './music-online-model.js';
import { artistPage } from './music-artist.js';
import { songArtGalleryPage, buildAlbumArtSeriesBar, closeSongArtGalleryViewer } from './music-art-gallery.js';

const hours = (sec) => {
  const m = Math.round((sec || 0) / 60);
  return m >= 60 ? `${Math.floor(m / 60)} 小时 ${m % 60} 分` : `${m} 分钟`;
};

export function createLibrary({ onAskNijika = null, offerHost = null, openQueue = () => {}, onToClean = null, onPush = () => {}, onBack = (go) => go() } = {}) {
  let view = 'home', arg = null, seq = 0, nowId = '', radioKey = '';
  const stack = [];
  let home = null, homeFailed = false, brought = null, radioCard = null;
  // 「为你」：今日一批（她每天挑的）和新发现（各家推荐里没听过的）。取一次留着，隔一阵或换一批后再取
  let homeRequest = null, likedRequest = null, liked = null, likedAt = 0;
  let forYou = null, forYouAt = 0, forYouAsking = null, dailyFallback = null;
  // 改名 / 新建歌单正在打字：她或别处触发的 navigate/render 先寄存，别冲掉草稿（ref）
  let draftHold = null; // { kind, input, box?, original }
  let waitPoll = 0;      // 歌单里有在等入库的歌时，隔一会儿再问一次
  const WAIT_POLL_MS = 30000;
  let pendingNavigate = null; // { next, nextArg, push }
  let pendingRender = false;
  const tuneDraft = { value: '', edits: 0, pending: false };

  const searchState = { src: 'all', merge: true };
  let ingestBadgeCount = 0;
  const ingestCtrl = createIngestController({ onBadgeChange: (n) => { if (n !== ingestBadgeCount) { ingestBadgeCount = n; renderNav(); } } });
  const libCache = createTtlCache(90_000, 40);
  const invalidateStackDom = () => { for (const item of stack) item.nodes = null; };
  const tracksByList = new WeakMap();
  const applyHeartSync = (rootEl, ids, starred) => {
    if (!rootEl?.querySelectorAll) return;
    // 列表外的行重新挂载时也要读到新红心，包含退栈后恢复的曲目。
    const lists = rootEl.matches?.('.spm-tracks') ? [rootEl] : rootEl.querySelectorAll('.spm-tracks');
    for (const list of lists) {
      for (const song of tracksByList.get(list) || []) if (ids.includes(song.id)) song.starred = starred;
    }
    for (const id of ids) {
      for (const hb of rootEl.querySelectorAll(`.spm-tr[data-song-id="${CSS.escape(id)}"] .spm-heart`)) {
        hb.classList.toggle('is-on', starred);
        const label = starred ? '取消喜欢' : '喜欢';
        hb.title = label; hb.setAttribute('aria-label', label);
      }
    }
  };
  const onStarChange = (e) => {
    libCache.invalidate();
    liked = likedRequest = null;
    for (const entry of stack) if (entry.view === 'liked') entry.nodes = null;
    const d = e?.detail;
    const ids = [d?.id, d?.onlineId].filter(Boolean);
    if (ids.length) {
      const starred = Boolean(d.starred);
      applyHeartSync(page, ids, starred);
      for (const item of stack) {
        if (item.nodes) {
          for (const n of item.nodes) applyHeartSync(n, ids, starred);
        }
      }
    }
  };
  const onResourceChanged = (e) => {
    const d = e?.detail;
    if (d?.collection === 'music_playlist') {
      libCache.invalidate();
      invalidateStackDom();
      void loadHome(true);
      if (view === 'playlist' && (!d.playlist_id || d.playlist_id === arg)) void render();
    } else if (d?.collection === 'music_star') {
      libCache.invalidate();
      liked = likedRequest = null;
      for (const entry of stack) if (entry.view === 'liked') entry.nodes = null;
      if (view === 'liked') void render({ keepPosition: true });
      else renderNav();
    }
  };
  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('hk-music-star-change', onStarChange);
    window.addEventListener('hakoniwa:resource-changed', onResourceChanged);
  }
  const pageObservers = [];
  const resumePage = new WeakMap();
  let paintedSeq = 0;
  const trackObserver = (io) => { if (io) pageObservers.push(io); return io; };
  const clearPageObservers = () => {
    clearTimeout(waitPoll);
    while (pageObservers.length) { try { pageObservers.pop().disconnect(); } catch { /* ignore */ } }
  };
  const RECENT_SEARCH_KEY = 'hk.music.recent_searches.v1';
  const readRecentSearches = () => {
    try {
      const arr = JSON.parse(localStorage.getItem(RECENT_SEARCH_KEY) || '[]');
      return Array.isArray(arr) ? arr.map((x) => String(x || '').trim()).filter(Boolean).slice(0, 8) : [];
    } catch { return []; }
  };
  const writeRecentSearches = (list) => {
    try { localStorage.setItem(RECENT_SEARCH_KEY, JSON.stringify(list.slice(0, 8))); } catch { /* ignore */ }
  };
  const rememberSearch = (raw) => {
    const q = String(raw || '').trim();
    if (!q) return;
    let cur = readRecentSearches().filter((x) => x.toLowerCase() !== q.toLowerCase());
    // 连续输入（如「春」→「春泥棒」）把上一条前缀合并成完整词，不刷屏半截词
    if (cur.length && q.toLowerCase().startsWith(cur[0].toLowerCase()) && q.length > cur[0].length) {
      cur = cur.slice(1);
    }
    writeRecentSearches([q, ...cur]);
    paintRecents();
  };

  const page = el('div', { class: 'spm-page' });
  const main = el('main', { class: 'spm-main' }, offerHost, page);
  const searchInput = el('input', { type: 'search', placeholder: '搜歌名、歌手或专辑', 'aria-label': '搜索曲库与全网音乐' });
  const recentBox = el('div', { class: 'spm-recent-searches', hidden: true, 'aria-label': '最近搜索' });
  // 角标跟快捷键设置：改「本页速查」后这里立刻换成新键（看图 Spotlight 同一约定）
  const searchKbd = el('kbd', { class: 'spm-search-kbd' }, formatChord(getBinding('global.search') || '/'));
  const syncSearchChord = () => {
    const chord = formatChord(getBinding('global.search') || '/');
    searchKbd.textContent = chord;
    searchInput.title = `搜歌（${chord}）`;
  };
  syncSearchChord();
  window.addEventListener('hk-shortcuts-change', syncSearchChord);
  const navHost = el('div', { class: 'spm-categories' });
  const moreNav = iconBtn('chevronDown', '更多分类', () => expandNav(!navHost.classList.contains('is-expanded')), 'spm-more-nav');
  function expandNav(open) {
    if (open === navHost.classList.contains('is-expanded')) return;
    navHost.classList.toggle('is-expanded', open);
    moreNav.setAttribute('aria-expanded', String(open));
    if (open || !navHost.querySelector('.is-active')) navHost.scrollLeft = 0;
  }
  moreNav.setAttribute('aria-expanded', 'false');
  const libraryTitle = el('strong', {}, '曲库');
  const toCleanBtn = onToClean
    ? el('button', {
      type: 'button',
      class: 'sp-chip-btn spm-to-clean',
      'aria-label': '回到歌词舞台',
      title: '回到歌词舞台',
      onclick: onToClean,
    }, spIcon('lyrics'), el('span', {}, '歌词'))
    : null;
  const side = el('nav', { class: 'spm-side', 'aria-label': '音乐导航' },
    el('div', { class: 'spm-library-head' }, libraryTitle,
      el('label', { class: 'spm-search' }, spIcon('search'), searchInput, searchKbd), toCleanBtn, recentBox),
    el('div', { class: 'spm-nav-line' }, navHost, moreNav));
  side.addEventListener('focusout', e => {
    if (e.relatedTarget && !side.contains(e.relatedTarget)) expandNav(false);
  });
  function closeNav(restoreFocus = false) {
    if (!navHost.classList.contains('is-expanded')) return;
    expandNav(false);
    if (restoreFocus) moreNav.focus();
  }

  function paintRecents() {
    const items = readRecentSearches();
    const show = Boolean(items.length && !searchInput.value.trim() && (document.activeElement === searchInput || view === 'search'));
    recentBox.hidden = !show;
    if (!show) { recentBox.replaceChildren(); return; }
    recentBox.replaceChildren(
      el('div', { class: 'spm-recent-head' },
        el('span', {}, '最近搜过'),
        el('button', {
          type: 'button', class: 'spm-recent-clear',
          onmousedown: (e) => e.preventDefault(),
          onclick: () => { writeRecentSearches([]); paintRecents(); },
        }, '清空')),
      el('div', { class: 'spm-recent-chips' },
        ...items.map((term) => el('span', { class: 'spm-recent-chip' },
          el('button', {
            type: 'button', class: 'spm-recent-pick',
            onmousedown: (e) => e.preventDefault(),
            onclick: () => {
              searchInput.value = term;
              rememberSearch(term);
              paintRecents();
              navigate('search', term, { push: view !== 'search', user: true });
            },
          }, term),
          el('button', {
            type: 'button', class: 'spm-recent-del', 'aria-label': `移除「${term}」`,
            onmousedown: (e) => e.preventDefault(),
            onclick: () => {
              writeRecentSearches(readRecentSearches().filter((x) => x !== term));
              paintRecents();
            },
          }, '×')))),
    );
  }

  // 停手才搜；输入法还在组字（拼音、假名没选字）时不搜，选完字再搜——不然每敲一下都发一次全网搜索，很快被网关限流
  const searchTrigger = createSearchTrigger({
    delay: 120,
    onSearch: (q) => {
      if (q) {
        rememberSearch(q);
        if (view !== 'search' || arg !== q) navigate('search', q, { push: view !== 'search', typing: true });
      } else if (view === 'search') {
        back();
      }
      paintRecents();
    },
  });
  searchInput.addEventListener('focus', () => paintRecents());
  searchInput.addEventListener('compositionstart', () => searchTrigger.compositionStart());
  searchInput.addEventListener('compositionend', () => searchTrigger.compositionEnd(searchInput.value));
  searchInput.addEventListener('input', (e) => { paintRecents(); searchTrigger.input(searchInput.value, Boolean(e.isComposing)); });
  searchInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229 && searchInput.value.trim()) {
      const q = searchInput.value.trim();
      searchTrigger.cancel();
      rememberSearch(q);
      if (view !== 'search' || arg !== q) navigate('search', q, { push: view !== 'search', user: true });
      return;
    }
    if (e.key === 'Escape' && searchInput.value) {
      e.stopPropagation();
      searchInput.value = '';
      searchTrigger.cancel();
      if (view === 'search') back();
      else leaveSearchFocus({ flush: true });
      paintRecents();
    }
  });
  // 离开搜框：补做她寄存的切页（ref，对齐放映厅 ref）
  searchInput.addEventListener('blur', () => {
    queueMicrotask(() => {
      paintRecents();
      if (document.activeElement === searchInput) return;
      if (holdingRenameDraft()) return;
      if (pendingNavigate || pendingRender) flushPendingNav();
    });
  });

  // ---------- 数据 ----------
  async function loadHome(force = false) {
    if (home && !homeFailed && !force) return home;
    if (homeRequest && !force) return homeRequest;
    const request = api('/api/music?view=library').then(result => {
      if (request === homeRequest) { home = result; homeFailed = false; }
      return result;
    }).catch(() => {
      if (request === homeRequest) homeFailed = true;
      return null;
    }).finally(() => {
      if (request === homeRequest) { homeRequest = null; renderNav(); }
    });
    return homeRequest = request;
  }
  async function loadLiked() {
    if (liked && Date.now() - likedAt < 90_000) return liked;
    if (likedRequest) return likedRequest;
    const request = api('/api/music?view=liked').then(result => {
      const rows = result?.home?.starred_songs;
      if (!Array.isArray(rows)) throw new Error('Missing favorite songs');
      if (request === likedRequest) {
        liked = rows;
        likedAt = Date.now();
        renderNav();
      }
      return rows;
    }).finally(() => { if (request === likedRequest) likedRequest = null; });
    return likedRequest = request;
  }
  function localDayKey() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  }
  async function loadForYou(force = false, refresh = false) {
    const sameDay = !forYou?.day || forYou.day === localDayKey();
    if (forYou && sameDay && !force && !refresh && Date.now() - forYouAt < 10 * 60 * 1000) return forYou;
    const url = refresh ? '/api/music/foryou?refresh=1' : '/api/music/foryou';
    const r = await api(url).catch(() => null);
    if (r) {
      if (r.day && forYou?.day && r.day !== forYou.day) dailyFallback = null;
      forYou = r;
      forYouAt = Date.now();
    }
    return forYou;
  }
  // 今日精选：默认走多源引擎秒出（fast=true），告别干等一分钟
  function askDaily(again = false, fast = true) {
    if (forYouAsking) return forYouAsking;
    forYouAsking = post('/api/music/foryou/daily', { again, fast }).then((r) => {
      if (r?.daily?.songs?.length) {
        forYou = { ...(forYou || {}), daily: r.daily };
        forYouAt = Date.now();
        dailyFallback = null;
      } else {
        dailyFallback = {
          forceRefresh: Boolean(r?.daily || forYou?.daily),
          message: r?.reason || (r?.daily ? '这会儿还没有可播放的今日精选。' : '暂时没取到今日精选。'),
        };
      }
      return r;
    }).catch(() => {
      dailyFallback = { forceRefresh: Boolean(forYou?.daily), message: '暂时没取到今日精选。' };
      return null;
    }).finally(() => { forYouAsking = null; });
    return forYouAsking;
  }
  async function loadBrought(force = false) {
    if (brought && !force) return brought;
    const b = await api('/api/music/brought').catch(() => null);
    const all = Array.isArray(b?.songs) ? b.songs : [];
    brought = {
      ok: Boolean(b),
      // 播放要用曲库的歌曲编号（library_id），不是带歌记录的编号
      songs: all.filter((s) => s.status === 'in_library' && s.library_id).map((s) => ({
        id: s.library_id, title: s.title, artist: s.artist + (s.cover_of ? `　翻唱 · 原唱 ${s.cover_of}` : ''), duration: s.duration, why: s.why || '', coverArt: `mf-${s.library_id}`,
      })),
      others: all.filter((s) => !(s.status === 'in_library' && s.library_id)),
    };
    renderNav();
    return brought;
  }

  // ---------- 歌单 ----------
  const isAuto = (p) => String(p?.name || '').startsWith('🟠');                       // 曲库按播放自动编的合辑：会被重新生成，不让改
  const editable = (p) => Boolean(p) && !isAuto(p) && p.name !== '虹夏带来的';
  const fail = (e) => toast(e?.message || '没做成，稍后再试', 'error');
  const isOnlineSong = (song) => String(song?.id || '').startsWith('online:');
  // 网上搜到的歌在曲库里的那一首（合并的搜索结果里可能带着曲库版本，或者后端认出了同名同歌手）
  const libraryIdOf = (song) => (song?._variants || []).find((v) => v.provider === 'local')?.id || song?.libraryId || '';
  const listName = (pid) => (home?.home?.playlists || []).find((p) => p.id === pid)?.name || '歌单';
  // 网上的歌进歌单：曲库里已有就直接加；没有就送去入库，记下入完要进哪张歌单，打开那张歌单能看到它在等
  async function addOnline(pid, song) {
    const have = libraryIdOf(song);
    if (have) return lists.add(pid, { ...song, id: have });
    const r = await post('/api/music/ingest/submit', { kind: 'track', ref: song.id, title: song.title || '', artist: song.artist || '', playlist_id: pid });
    if (r?.duplicate) {
      if (r.libraryId) return lists.add(pid, { ...song, id: r.libraryId });
      toast(r.detail || '曲库里好像已经有这首了，在曲库里找到它再加', 'error');
      return;
    }
    toast(`《${song.title || '这首'}》在入库，入好了自动加进「${cleanName(listName(pid))}」`, 'ok',
      { action: { label: '去歌单看', run: () => navigate('playlist', pid, { user: true }) } });
    void ingestCtrl.refreshSummary();
    if (view === 'playlist' && arg === pid) render();
  }
  const lists = {
    items: () => (home?.home?.playlists || []).filter(editable).map((p) => ({ id: p.id, name: p.name })),
    async add(pid, song) {
      try {
        if (isOnlineSong(song)) { await addOnline(pid, song); return; }
        const r = await post(`/api/music/playlist/${encodeURIComponent(pid)}`, { add: [song.id] });
        toast(r.added ? `《${song.title || '这首'}》加进歌单了` : '这首已经在歌单里了');
        invalidateStackDom();
        await loadHome(true);
        if (view === 'playlist' && arg === pid) render();
      } catch (e) { fail(e); }
    },
    async create(name, song = null) {
      try {
        const online = song && isOnlineSong(song) && !libraryIdOf(song);
        const first = song && !online ? [libraryIdOf(song) || song.id] : [];
        const r = await post('/api/music/playlists', { name, song_ids: first });
        invalidateStackDom();
        await loadHome(true);
        if (online && r.playlist?.id) await addOnline(r.playlist.id, song);
        else toast(song ? `建了歌单「${r.playlist?.name || name}」，《${song.title || '这首'}》在里面了` : `建了歌单「${r.playlist?.name || name}」`);
        if (view === 'playlists') render();
        return r.playlist;
      } catch (e) { fail(e); return null; }
    },
  };
  // 从这首起无限流电台：立即开播并顺着这首歌的同频圈层无限续流
  async function radioFrom(song) {
    await musicRadio.startFromSong(song);
  }
  // 以后少放这首：不动曲库，只是她接歌时不再排它
  async function setAvoid(song, on) {
    try {
      await post('/api/music/avoid', { song_id: song.id, title: song.title || '', artist: song.artist || '', on });
      libCache.invalidate('radio:');
      if (on) toast(`记下了，她以后少放《${song.title || '这首'}》`, 'ok', { action: { label: '撤销', run: () => setAvoid(song, false) } });
      else toast('好，取消了');
      if (view === 'radio') render();
    } catch (e) { fail(e); }
  }
  const menuContext = (extra = []) => ({ navigate, onAskNijika, lists, extra, onRadioFrom: radioFrom, onAvoid: (s) => setAvoid(s, true) });

  function holdingRenameDraft() {
    if (!draftHold?.input) return false;
    const inp = draftHold.input;
    if (!inp.isConnected) { draftHold = null; return false; }
    if (draftHold.kind === 'rename') {
      if (draftHold.box?.hidden) return false;
      return document.activeElement === inp
        || inp.value.trim() !== String(draftHold.original || '');
    }
    // 新建：焦点在输入框，或已打了字
    return document.activeElement === inp || Boolean(inp.value.trim());
  }

  /** 曲库搜框有焦点：她切页先寄存，别冲正在打的字（ref） */
  function holdingSearchFocus() {
    return typeof document !== 'undefined' && document.activeElement === searchInput;
  }

  /** 页内筛框（歌手名、入库链接或元数据编辑框）有焦点：切页/重绘会冲掉输入，先寄存（ref） */
  function holdingPageFilter() {
    const ae = typeof document !== 'undefined' ? document.activeElement : null;
    if (!ae || ae === searchInput) return false;
    if (draftHold?.input && ae === draftHold.input) return false;
    if (!ae.matches?.('input[type="search"], input[type="text"], input[type="url"], textarea')) return false;
    return Boolean(ae.closest?.('.spm-page'));
  }

  function holdingLibraryDraft() {
    return holdingRenameDraft() || holdingSearchFocus() || holdingPageFilter();
  }

  function leavePageFilter({ flush = true } = {}) {
    const ae = typeof document !== 'undefined' ? document.activeElement : null;
    if (
      ae
      && ae !== searchInput
      && ae !== draftHold?.input
      && ae.matches?.('input.sp-search-input, input[type="search"]')
      && ae.closest?.('.spm-page')
    ) {
      ae.blur();
    }
    if (flush) flushPendingNav();
    else {
      pendingNavigate = null;
      pendingRender = false;
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkMusicPendingNav = null;
        window.__hkMusicPendingRender = false;
      }
    }
  }

  function clearDraftHold() {
    draftHold = null;
  }

  /** 离开搜框：flush 则补做她寄存的切页；说话栏 hush 传 flush:false（ref） */
  function leaveSearchFocus({ flush = true } = {}) {
    if (document.activeElement === searchInput) searchInput.blur();
    if (flush) flushPendingNav();
    else {
      pendingNavigate = null;
      pendingRender = false;
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkMusicPendingNav = null;
        window.__hkMusicPendingRender = false;
      }
    }
  }

  function flushPendingNav() {
    const nav = pendingNavigate;
    const needRender = pendingRender;
    pendingNavigate = null;
    pendingRender = false;
    if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
      window.__hkMusicPendingNav = null;
      window.__hkMusicPendingRender = false;
      if (nav) window.__hkMusicFlushedNav = nav;
      else if (needRender) window.__hkMusicFlushedNav = { next: view, nextArg: arg, push: false, renderOnly: true };
    }
    if (nav?.back) {
      queueMicrotask(() => { back(); });
    } else if (nav) {
      queueMicrotask(() => { navigate(nav.next, nav.nextArg, { push: nav.push !== false }); });
    } else if (needRender) {
      queueMicrotask(() => { void render(); });
    }
  }

  /** 松手改名/新建：flush 则补做她寄存的切页；说话栏 hush 传 flush:false（ref） */
  function releaseLibraryDraft({ flush = true } = {}) {
    if (draftHold?.kind === 'rename' && draftHold.box) draftHold.box.hidden = true;
    if (draftHold?.input && document.activeElement === draftHold.input) draftHold.input.blur();
    clearDraftHold();
    if (flush) flushPendingNav();
    else {
      pendingNavigate = null;
      pendingRender = false;
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkMusicPendingNav = null;
        window.__hkMusicPendingRender = false;
      }
    }
  }

  // ---------- 导航 ----------
  function navigate(next, nextArg = null, { push = true, user = false, typing = false } = {}) {
    if (user) {
      clearDraftHold();
      pendingNavigate = null;
      pendingRender = false;
      if (typeof document !== 'undefined' && document.activeElement && document.activeElement !== searchInput) {
        document.activeElement.blur?.();
      }
      if (next !== 'search' && typeof document !== 'undefined' && document.activeElement === searchInput) {
        searchInput.blur?.();
      }
    }
    // 改名/新建打字中：她或后台触发的切页先寄存，别冲草稿（ref）
    if (!user && holdingRenameDraft()) {
      pendingNavigate = { next, nextArg, push };
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkMusicPendingNav = pendingNavigate;
      }
      return false;
    }
    // 搜框有焦点：允许继续搜（next===search），别的后台切页先寄存（ref）
    if (!user && holdingSearchFocus() && next !== 'search') {
      pendingNavigate = { next, nextArg, push };
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkMusicPendingNav = pendingNavigate;
      }
      return false;
    }
    // 页内筛框有焦点：后台切页先寄存，别冲筛词（ref）
    if (!user && holdingPageFilter()) {
      pendingNavigate = { next, nextArg, push };
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkMusicPendingNav = pendingNavigate;
      }
      return false;
    }
    if (user || next !== 'search') searchTrigger.cancel();
    if (push && (next !== view || nextArg !== arg)) {
      stack.push({
        view,
        arg,
        scrollTop: page.scrollTop || 0,
        nodes: paintedSeq === seq && page.childNodes.length ? [...page.childNodes] : null,
      });
      onPush();
    }
    if (view === 'search' && next !== 'search') abortActiveSearch();
    if (view === 'art-gallery' && next !== 'art-gallery') closeSongArtGalleryViewer();
    expandNav(false);
    view = next; arg = nextArg;
    searchState.typing = typing;
    if (next !== 'search' && searchInput.value) searchInput.value = '';
    render();
    return true;
  }
  function back({ user = false } = {}) {
    if (user) {
      clearDraftHold();
      pendingNavigate = null;
      pendingRender = false;
      if (typeof document !== 'undefined') document.activeElement?.blur?.();
    }
    if (!user && holdingRenameDraft()) {
      pendingNavigate = { back: true };
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkMusicPendingNav = pendingNavigate;
      }
      return false;
    }
    // 搜框有字且仍焦点：后退也先寄存；清空搜词后的 back 放行（ref）
    if (!user && holdingSearchFocus() && searchInput.value.trim()) {
      pendingNavigate = { back: true };
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkMusicPendingNav = pendingNavigate;
      }
      return false;
    }
    // 页内筛框有焦点：后退也先寄存（ref）
    if (!user && holdingPageFilter()) {
      pendingNavigate = { back: true };
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkMusicPendingNav = pendingNavigate;
      }
      return false;
    }
    searchTrigger.cancel();
    const popped = stack.pop() || { view: 'home', arg: null, scrollTop: 0, nodes: null };
    const v = popped.view, a = popped.arg;
    if (view === 'search' && v !== 'search') abortActiveSearch();
    if (view === 'art-gallery' && v !== 'art-gallery') closeSongArtGalleryViewer();
    view = v; arg = a;
    if (view !== 'search') searchInput.value = '';
    if (popped.nodes?.length) {
      seq++;
      clearPageObservers();
      if (view !== 'ingest') ingestCtrl.stopPoll();
      radioCard = null;
      renderNav();
      main.classList.remove('is-loading');
      page.removeAttribute('aria-busy');
      page.replaceChildren(...popped.nodes);
      if (view === 'home') syncHomeRadioStage(page);
      page.scrollTop = popped.scrollTop || 0;
      paintedSeq = seq;
      for (const node of popped.nodes) resumePage.get(node)?.();
      for (const list of page.querySelectorAll('.spm-tracks')) {
        if (list.parentElement !== page) resumePage.get(list)?.();
      }
      for (const row of page.querySelectorAll('.spm-tr[data-song-id]')) {
        row.classList.toggle('is-now', row.getAttribute('data-song-id') === nowId);
      }
      radioKey = '';
      return true;
    }
    render();
    return true;
  }

  function renderNav() {
    libraryTitle.textContent = view === 'liked' ? '喜欢的歌' : '曲库';
    side.dataset.view = view;
    const focused = document.activeElement;
    const focusKey = navHost.contains(focused) ? focused.dataset.musicNavKey : '';
    const h = home?.home || {};
    const item = (id, label, count, itemArg = null) => el('button', {
      type: 'button', class: `spm-nav${view === id && (itemArg == null || itemArg === arg) ? ' is-active' : ''}`,
      'aria-label': label,
      'data-music-nav-key': `${id}:${itemArg ?? ''}`,
      onclick: () => navigate(id, itemArg, { user: true }),
    }, el('span', {}, id === 'liked' ? ['喜欢', el('span', { class: 'spm-long' }, '的歌')]
      : id === 'playlists' ? [el('span', { class: 'spm-long' }, '全部'), '歌单'] : label), count != null ? el('em', { class: 'num' }, String(count)) : null);
    const lists = h.playlists || [];
    navHost.replaceChildren(
      el('div', { class: 'spm-primary-nav' },
        item('home', '现在听'),
        item('songs', '歌曲'),
        item('liked', '喜欢的歌', liked?.length),
        item('albums', '专辑'),
        item('artists', '歌手'),
        item('playlists', '全部歌单', lists.length || null),
        item('radio', '电台')),
      item('cloud', '云端发现'),
      item('cloud-lists', '云端歌单'),
      item('art-gallery', '曲绘画册'),
      item('history', '听歌足迹'),
      item('brought', '库外新歌', brought?.ok ? brought.songs.length : null),
      item('ingest', '入库任务', ingestBadgeCount || null),
      // 「虹夏带来的」在曲库里也是一个歌单，上面「我的」里已经有了，这里不重复列
      ...lists.filter((p) => p.name !== '虹夏带来的').slice(0, 8).map((p) => item('playlist', cleanName(p.name), p.songCount, p.id)),
    );
    if (!focusKey && !navHost.classList.contains('is-expanded')) {
      const current = navHost.querySelector('.is-active');
      if (!current || current.closest('.spm-primary-nav')) navHost.scrollLeft = 0;
      else current.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }
    if (focusKey && document.activeElement === document.body) {
      const restored = navHost.querySelector(`[data-music-nav-key="${CSS.escape(focusKey)}"]`);
      (restored || navHost.querySelector('[data-music-nav-key="playlists:"]'))?.focus({ preventScroll: true });
    }
  }

  // ---------- 小件 ----------
  const head = (title, sub, ...actions) => el('div', { class: 'spm-head' },
    el('div', {}, el('h1', {}, title), sub ? el('p', {}, sub) : null),
    actions.length ? el('div', { class: 'spm-row' }, ...actions) : null);
  const backBtn = () => (stack.length ? el('div', { class: 'spm-row', style: 'margin-bottom:14px' }, chip('返回', 'back', () => onBack(() => back({ user: true })))) : null);
  const note = (text) => el('p', { class: 'spm-note' }, text);
  // Songs and albums keep the same keyboard target when the next page needs a retry.
  function pageFooter(label, more) {
    const status = el('p', { class: 'spm-note', role: 'status', tabindex: '-1' });
    const button = chip(label, null, () => more(true));
    const root = el('div', { class: 'spm-row spm-more' }, status, button);
    let failed = false;
    function paint({ error = '', done = '' } = {}) {
      failed = Boolean(error);
      const hadFocus = document.activeElement === button;
      status.textContent = error || done;
      status.hidden = !status.textContent;
      const action = failed ? '重试' : label;
      button.firstElementChild.textContent = action;
      button.setAttribute('aria-label', action);
      button.title = action;
      button.hidden = Boolean(done);
      if (button.hidden && hadFocus) status.focus({ preventScroll: true });
    }
    paint();
    return {
      root, paint,
      allows: (manual) => manual || !failed,
      busy: (active) => active ? button.setAttribute('aria-disabled', 'true') : button.removeAttribute('aria-disabled'),
    };
  }
  function observePageFooter(root, more) {
    if (typeof IntersectionObserver === 'undefined') return;
    trackObserver(new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) more();
    }, { root: page, rootMargin: '400px' })).observe(root);
  }

  const playAll = (songs, source) => chip('播放', 'play', () => musicPlayer.play(filterPlayableList(songs).list, 0, source), 'spm-chip-primary');
  const playAlbum = (songs, source) => chip('播放', 'play', () => musicPlayer.play(filterPlayableList(songs, -1, { keepTalk: true }).list, 0, source), 'spm-chip-primary');
  const shuffleAll = (songs, source) => chip('随机', 'shuffle', () => musicPlayer.shuffle(songs, source));

  const albumCard = (a) => el('button', { type: 'button', class: 'spm-card', title: a.name || '', onclick: () => navigate('album', a.id, { user: true }) },
    el('span', { class: 'spm-cover' }, coverImg(a, 300, '', a.name || '专辑')),
    el('strong', {}, a.name || '未命名专辑'),
    el('small', {}, [a.artist, a.year].filter(Boolean).join(' · ')));
  const ONE_ROW_CAP = 10;
  const shelf = (title, albums, oneRow = true) => (albums?.length ? el('section', { class: 'spm-sect' },
    title ? el('h2', {}, title) : null,
    el('div', { class: `spm-shelf${oneRow ? ' is-one-row' : ''}` }, ...(oneRow ? albums.slice(0, ONE_ROW_CAP) : albums).map(albumCard))) : null);
  function recentShelf(albums) {
    if (!albums?.length) return null;
    const rail = el('div', { class: 'spm-shelf spm-recent-albums' }, ...albums.map(albumCard));
    const step = direction => {
      const stride = rail.children[1].offsetLeft - rail.children[0].offsetLeft;
      rail.scrollBy({ left: direction * stride * Math.max(1, Math.floor((rail.clientWidth + 16) / stride)) });
    };
    return el('section', { class: 'spm-sect' },
      el('div', { class: 'spm-section-line' }, el('h2', {}, '最近在听'),
        albums.length > 1 ? el('div', {}, iconBtn('chevronLeft', '上一组专辑', () => step(-1)),
          iconBtn('chevronRight', '下一组专辑', () => step(1))) : null), rail);
  }

  // 首页只展示队列的一段。点选跳到原队列对应位置，不能用这几行替换整个列表。
  function continueListening(recent) {
    const area = el('section', { class: 'spm-sect spm-continue' });
    const historyButton = chip('听歌足迹', 'clock', () => navigate('history', null, { user: true }));
    const heading = el('div', { class: 'spm-section-line' }, el('h2', {}, '接着听'), historyButton);
    let lastQueue, start = 0, albumSongs = [];
    function paint() {
      const queue = musicPlayer.queue();
      const index = musicPlayer.index();
      if (queue === lastQueue && (!queue.length || (index >= start && index < start + 8))) return;
      lastQueue = queue;
      start = Math.max(0, Math.min(index, queue.length - 8));
      if (queue.length) {
        const offset = start;
        area.replaceChildren(heading, tracks(queue.slice(offset, offset + 8), {
          onPlay: i => {
            if (queue !== musicPlayer.queue()) { paint(); return; }
            if (offset + i !== musicPlayer.index()) musicPlayer.jump(offset + i);
            else if (!musicPlayer.playing()) musicPlayer.toggle();
          },
        }));
      } else if (albumSongs.length) {
        area.replaceChildren(heading, tracks(albumSongs.slice(0, 8), { onPlay: i => musicPlayer.playList(albumSongs, i, { source: 'album' }) }));
      } else area.replaceChildren(historyButton);
    }
    paint();
    if (!lastQueue.length && recent?.id) {
      void loadAlbum(recent.id).then(r => {
        albumSongs = filterPlayableList(r.songs || []).list;
        if (!musicPlayer.has()) { lastQueue = null; paint(); }
      }).catch(() => {}); // 专辑暂不可用时仍能直接打开足迹
    }
    resumePage.set(area, paint);
    return area;
  }

  async function loadAlbum(id) {
    const key = 'album:' + id;
    const cached = libCache.get(key);
    if (cached !== undefined) return cached;
    const data = await api('/api/music/album/' + encodeURIComponent(id));
    if (data) libCache.set(key, data);
    return data;
  }
  const mixTile = (p, i) => el('button', { type: 'button', class: `spm-mix c${i % 5}`, onclick: () => navigate('playlist', p.id, { user: true }) },
    el('strong', {}, cleanName(p.name)), el('span', { class: 'num' }, `${p.songCount ?? 0} 首`));

  // 四张封面拼成一张：歌单没有自己的封面，用里面头几首的
  const mosaic = (songs, size = 150) => {
    const four = (songs || []).slice(0, 4);
    return el('span', { class: `spm-cover${four.length >= 4 ? ' spm-mosaic' : ''}` },
      ...(four.length >= 4 ? four : four.slice(0, 1)).map((x) => coverImg(x, four.length >= 4 ? size : size * 2, '', '')));
  };

  const artistCard = (a) => el('button', { type: 'button', class: 'spm-card is-round', title: a.name || '', onclick: () => navigate('artist', a.id, { user: true }) },
    el('span', { class: 'spm-cover' }, coverImg(a, 300, '', a.name || '歌手')),
    el('strong', {}, a.name || '未知'),
    a.albumCount ? el('small', {}, `${a.albumCount} 张专辑`) : null);

  // menuExtra(song, index)：这一页自己要加进歌曲菜单的项。songs 必须是播放用的那一整列（翻页往同一数组里 push），index 是它在这一列里的位置。
  // rest：分页取的长单子（曲库全部歌曲），点哪首放都从那首起，后面没取到的页接着取进队列（musicPlayer.playList）
  // source：这一列歌是从哪儿点开的（library 曲库 / album 专辑 / playlist 歌单）；推荐来的歌不用给，按歌上带回来的来处算
  function trackRow(s, i, songs, { thumbs = true, menuExtra = null, rest = null, preserveOrder = false, source = '', onPlay = null } = {}) {
    const heart = iconBtn('heart', s.starred ? '取消喜欢' : '喜欢', async (e) => {
      e.stopPropagation();
      heart.classList.toggle('is-on', await toggleStar(s));
    }, `spm-heart${s.starred ? ' is-on' : ''}`);
    const play = () => {
      if (onPlay) return onPlay(i);
      const { list, index } = filterPlayableList(songs, i, { keepTalk: preserveOrder });
      musicPlayer.playList(list, index, { rest: rest?.(), source });
    };
    return el('div', {
      class: `spm-tr${s.id === nowId ? ' is-now' : ''}`, role: 'button', tabindex: '0', 'data-song-id': s.id, title: '播放',
      onclick: play,
      ...songRowKeyboard(play),
      oncontextmenu: (e) => { e.preventDefault(); openSongMenu({ x: e.clientX, y: e.clientY }, s, menuContext(menuExtra ? menuExtra(s, i) : [])); },
    },
      thumbs ? coverImg(s, 80, 'spm-thumb') : el('span', { class: 'spm-n num' }, String(s.track || i + 1)),
      el('span', { class: 'spm-t' }, el('span', {}, s.title || '未知曲目')),
      el('span', { class: 'spm-a' }, ...(view === 'artist' ? [albumLinkNode(s, navigate, s.album || '') || ''] : artistLinkNodes(s, navigate))),
      heart,
      el('span', { class: 'spm-d num' }, mmss(s.duration || 0)),
      // 单击一行是马上放（一般的音乐软件都这样，用户 2026-11-12：「没有问题」）；不想打断正在放的，点这个排到下一首
      iconBtn('playNext', '下一首播放', async (e) => { e.stopPropagation(); await musicPlayer.playNext(s, source); toast(`下一首放《${s.title || '这首'}》`); }, 'spm-next-btn'),
      iconBtn('more', '更多操作', (e) => { e.stopPropagation(); openSongMenu(e.currentTarget, s, menuContext(menuExtra ? menuExtra(s, i) : [])); }),
      s.why ? el('span', { class: 'spm-why' }, `推荐语：${s.why}`) : null,
      s.note ? el('span', { class: 'spm-why' }, s.note) : null);
  }
  // 保留完整曲目与顺序，只挂载视口附近的固定高度行。含推荐语、备注的行高度不定，沿用自然排版。
  function trackList(songs, opts = {}) {
    const box = el('div', { class: 'spm-tracks spm-library-rows' },
      el('div', { class: 'spm-tr spm-thead' }, el('span', { class: 'spm-n' }, opts.thumbs === false ? '#' : ''),
        el('span', {}, '歌名'), el('span', { class: 'spm-a' }, '歌手'), el('span'), el('span', { class: 'spm-d' }, '时长'), el('span'), el('span')));
    tracksByList.set(box, songs);
    const windowed = typeof IntersectionObserver !== 'undefined' &&
      (opts.rest || songs.length > 120) && !songs.some(song => song.why || song.note);
    let rendered = 0;
    const mount = (group) => {
      if (group.childElementCount) return;
      const start = Number(group.dataset.start);
      const end = start + Number(group.dataset.rows);
      const fragment = document.createDocumentFragment();
      for (let i = start; i < end; i++) fragment.append(trackRow(songs[i], i, songs, opts));
      group.append(fragment);
    };
    const io = windowed && new IntersectionObserver(entries => {
      for (const { target, isIntersecting } of entries) {
        if (isIntersecting) mount(target);
        else if (!target.contains(document.activeElement)) target.replaceChildren();
      }
    }, { root: page, rootMargin: '900px 0px' });
    if (io) {
      trackObserver(io);
      resumePage.set(box, () => {
        trackObserver(io);
        for (const group of box.querySelectorAll('.spm-song-group')) io.observe(group);
      });
    }
    const append = () => {
      if (!io) {
        while (rendered < songs.length) {
          box.append(trackRow(songs[rendered], rendered, songs, opts));
          rendered++;
        }
        return;
      }
      while (rendered < songs.length) {
        const count = Math.min(opts.rest ? 100 : 50, songs.length - rendered);
        const group = el('div', { class: 'spm-song-group', 'data-start': String(rendered),
          'data-rows': String(count), style: `--song-rows:${count}` });
        if (!rendered) mount(group);
        box.append(group);
        io.observe(group);
        rendered += count;
      }
    };
    append();
    return { box, append };
  }
  function tracks(songs, opts = {}) {
    return songs.length ? trackList(songs, opts).box : note('这里还没有歌。');
  }

  // 音乐人页（music-artist.js）要的东西
  const artistCtx = () => ({
    navigate, backBtn, menuContext,
    nowId: () => nowId,
    refreshBadge: () => ingestCtrl.refreshSummary(),
    trackObserver,
    scrollRoot: page,
  });

  const onlineCtx = () => ({
    nowId,
    menuContext,
    navigate,
    backBtn,
    rerender: () => void render(),
    refreshBadge: () => ingestCtrl.refreshSummary(),
    searchState,
    trackObserver,
    scrollRoot: page,
  });

  // ---------- 各页 ----------
  const PAGES = {
    async home() {
      const library = loadHome();
      const recommendations = Promise.all([musicRadio.loadStations(), loadForYou()]);
      const hRes = await library;
      const h = hRes?.home;
      if (!hRes) return [head('现在听'), note('曲库这会儿连不上。'), el('div', { class: 'spm-row' }, chip('重试', null, render))];
      if (hRes.configured === false || !h) return [head('现在听'), note('还没连上曲库。')];
      // 推荐只能补进本次打开的首页，晚到时不替换歌曲架、不改变滚动位置。
      const stage = el('div', { class: 'spm-home-recs', 'aria-busy': 'true' });
      void recommendations.then(([stData, fy]) => {
        const paint = () => {
          stage.replaceChildren(...buildHomeRecStage({
            stationsData: stData, forYou,
            askDaily: (again, fast) => askDaily(again || Boolean(dailyFallback?.forceRefresh), fast),
            loadForYou, navigate, rerender: paint,
          }));
          stage.removeAttribute('aria-busy');
        };
        paint();
        if (view === 'home' && fy && !fy.daily?.songs?.length && !dailyFallback) {
          void askDaily(false, true).then(r => { if (r?.daily?.songs?.length) paint(); });
        }
      });
      const mixes = (h.playlists || []).filter((p) => String(p.name).startsWith('🟠'));
      return [
        head('现在听'),
        recentShelf(h.recent),
        continueListening(h.recent?.[0]),
        mixes.length ? el('section', { class: 'spm-sect' }, el('h2', {}, '每日合辑', el('small', {}, '曲库按你的播放自动编的')),
          el('div', { class: 'spm-mixes' }, ...mixes.slice(0, 5).map(mixTile))) : null,
        shelf('新入库', h.newest),
        shelf('常听', h.frequent),
        stage,
      ];
    },
    async foryou(which) {
      const fresh = which === 'fresh';
      const fy = await loadForYou();
      if (!fy) return [backBtn(), head('为你'), note('这会儿没取到，稍后再试。'), el('div', { class: 'spm-row', style: 'margin-top:10px' }, chip('重试', null, () => { loadForYou(true).then(render); }))];
      const tabs = el('div', { class: 'spm-sect-head', style: 'margin-bottom:16px' },
        el('div', { class: 'spm-row' },
          chip('今日精选', null, () => navigate('foryou', 'daily', { push: false, user: true }), fresh ? '' : 'spm-chip-primary'),
          chip('新发现', null, () => navigate('foryou', 'fresh', { push: false, user: true }), fresh ? 'spm-chip-primary' : '')));
      // 今日精选、新发现 2026-12-06 起是 YouTube Music 的「毎日のおすすめ」「ニューリリースミックス」，熟悉 / 探索那几档管不到，不摆
      if (fresh) {
        const songs = (fy.fresh?.songs || []).map((x) => ({ ...x, why: '' }));
        if (songs.length) reportRecPresented(songs);
        return [backBtn(), tabs,
          el('div', { class: 'spm-hero' }, mosaic(songs, 300),
            el('div', {},
              el('span', { class: 'spm-kicker' }, '推荐'),
              el('h1', {}, '新发现'),
              el('p', { class: 'spm-meta' }, songs.length ? `${songs.length} 首` : '这会儿没有合适的'),
              songs.length ? el('div', { class: 'spm-row' }, playAll(songs), shuffleAll(songs),
                chip('换一批', 'refresh', async () => { toast('正在换一批新发现…'); await loadForYou(true, true); render(); })) : null)),
          songs.length ? tracks(songs) : note('这会儿没取到，过一阵再来看。')];
      }
      const d = fy.daily;
      if (!d?.songs?.length) {
        const isDaily = () => view === 'foryou' && arg !== 'fresh';
        if (dailyFallback && !forYouAsking) {
          const retry = chip('重试今日精选', 'refresh', async () => {
            if (forYouAsking) return;
            retry.setAttribute('aria-disabled', 'true');
            retry.lastChild.textContent = '正在重试…';
            await askDaily(dailyFallback.forceRefresh, true);
            if (!isDaily()) return;
            const keepFocus = document.activeElement === retry;
            await render();
            if (keepFocus && document.activeElement === document.body) {
              const next = page.querySelector('[data-daily-retry], .spm-hero h1');
              if (next?.matches('h1')) next.tabIndex = -1;
              next?.focus({ preventScroll: true });
            }
          });
          retry.dataset.dailyRetry = '';
          return [backBtn(), tabs, head('今日精选'),
            el('p', { class: 'spm-note', role: 'status' }, dailyFallback.message),
            el('div', { class: 'spm-row' }, retry)];
        }
        void askDaily(false, true).then(() => { if (isDaily()) void render(); });
        return [backBtn(), tabs, head('今日精选'), el('p', { class: 'spm-note', role: 'status' }, '正在取今日精选…')];
      }
      const songs = d.songs.map((x) => ({ ...x, note: x.reasonTag || '' }));
      if (songs.length) reportRecPresented(songs);
      const total = songs.reduce((n, x) => n + (x.duration || 0), 0);
      const again = chip('换一批', 'refresh', async () => {
        again.disabled = true; again.lastChild.textContent = '换曲中…';
        const r = await askDaily(true, true);
        if (r && r.reason) toast(`没换成：${r.reason}`, 'error');
        if (view === 'foryou') render();
      });
      return [backBtn(), tabs,
        el('div', { class: 'spm-hero' }, mosaic(songs, 300),
          el('div', {},
            el('span', { class: 'spm-kicker' }, '推荐'),
            el('h1', {}, '今日精选'),
            el('p', { class: 'spm-meta' }, [`${songs.length} 首`, hours(total)].filter(Boolean).join(' · ')),
            d.line ? el('p', { class: 'spm-line' }, d.line) : null,
            el('div', { class: 'spm-row' }, playAll(songs), shuffleAll(songs), again))),
        tracks(songs)];
    },
    async album(id) {
      const r = await loadAlbum(id);
      const a = r.album || {}, songs = r.songs || [];
      const total = songs.reduce((n, s) => n + (s.duration || 0), 0);
      const artSeriesBar = buildAlbumArtSeriesBar({ album: a, songs });
      return [backBtn(),
        el('div', { class: 'spm-hero' },
          el('span', { class: 'spm-cover' }, coverImg(a, 600, '', a.name || '专辑')),
          el('div', {},
            el('span', { class: 'spm-kicker' }, '专辑'),
            el('h1', {}, a.name || '未命名专辑'),
            el('p', { class: 'spm-meta' }, [a.artist, a.year, `${songs.length} 首`, hours(total)].filter(Boolean).join(' · ')),
            el('div', { class: 'spm-row' }, playAlbum(songs, 'album'), shuffleAll(songs, 'album'),
              a.artistId ? chip('去这位歌手', 'artist', () => navigate('artist', a.artistId)) : null),
            artSeriesBar)),
        tracks(songs, { thumbs: false, preserveOrder: true, source: 'album' })];
    },
    'art-gallery': () => songArtGalleryPage({ navigate }),
    async albums(sort) {
      const by = sort || 'recent';
      const SORTS = [['recent', '最近在听'], ['newest', '新入库'], ['frequent', '常听'], ['name', '按名字'], ['year', '按年份']];
      const grid = el('div', { class: 'spm-shelf' });
      const footer = pageFooter('再来一些', more);
      let mine = seq;
      let next = 0, loading = false;
      async function more(manual = false) {
        if (next == null || loading || mine !== seq || !footer.allows(manual)) return;
        loading = true;
        footer.busy(true);
        try {
          const r = await api(`/api/music/albums?sort=${encodeURIComponent(by)}&offset=${next}&size=48`);
          if (mine !== seq) return;
          if (!Array.isArray(r.albums)) throw new Error('Invalid album page');
          grid.append(...r.albums.map(albumCard));
          next = r.next;
          footer.paint({ done: next != null ? '' : (grid.children.length ? `就这些，${grid.children.length} 张` : '曲库里还没有专辑。') });
        } catch {
          if (mine === seq) footer.paint({ error: '这一页没取到。' });
        } finally { loading = false; footer.busy(false); }
      }
      await more();
      // 滚到底自动接着取（切页时统一 disconnect）
      if (mine === seq) observePageFooter(footer.root, more);
      resumePage.set(footer.root, () => {
        mine = seq;
        observePageFooter(footer.root, more);
      });
      return [head('专辑', null, ...SORTS.map(([id, label]) => chip(label, null, () => navigate('albums', id, { push: false, user: true }), id === by ? 'is-active' : ''))), grid, footer.root];
    },
    async artists() {
      let r = libCache.get('artists');
      if (r === undefined) {
        r = await api('/api/music/artists');
        if (r) libCache.set('artists', r);
      }
      const all = (r.artists || []).slice().sort((a, b) => (b.albumCount || 0) - (a.albumCount || 0) || String(a.name).localeCompare(String(b.name), 'ja'));
      const grid = el('div', { class: 'spm-shelf' });
      const moreHost = el('div', { class: 'spm-row spm-more' });
      const filter = el('input', { type: 'search', class: 'sp-search-input is-compact', placeholder: '筛歌手名', 'aria-label': '筛歌手名', style: 'width:200px' });
      let list = all, shown = 0;
      function fill(reset) {
        if (reset) { grid.replaceChildren(); shown = 0; }
        const chunk = list.slice(shown, shown + 96);
        grid.append(...chunk.map(artistCard));
        shown += chunk.length;
        moreHost.replaceChildren(...(shown < list.length ? [chip(`再来一些（还有 ${list.length - shown} 位）`, null, () => fill(false))] : (list.length ? [] : [note('没有这个名字的歌手。')])));
      }
      filter.addEventListener('input', () => { const q = filter.value.trim().toLowerCase(); list = q ? all.filter((a) => String(a.name || '').toLowerCase().includes(q)) : all; fill(true); });
      // 离开筛框：补做她寄存的切页（ref，对齐顶栏搜 ref）
      filter.addEventListener('blur', () => {
        queueMicrotask(() => {
          if (holdingPageFilter()) return;
          if (holdingRenameDraft() || holdingSearchFocus()) return;
          if (pendingNavigate || pendingRender) flushPendingNav();
        });
      });
      fill(true);
      // 在歌手页点了收藏的，排在最上面一栏
      const starred = all.filter((a) => a.starred);
      return [head('歌手', `${all.length} 位，专辑多的排在前面`, filter),
        starred.length ? el('section', { class: 'spm-sect', style: 'margin:0 0 20px' }, el('h2', {}, '收藏的歌手', el('small', {}, `${starred.length} 位`)),
          el('div', { class: 'spm-shelf' }, ...starred.map(artistCard))) : null,
        grid, moreHost];
    },
    async songs(sort) {
      // 打开这一页、或点「换一批」，都是新的一粒种子，所以不会每次都是同一批 100 首
      const by = songSort(sort);
      const seed = newSongSeed();
      const songs = [];
      const host = el('div');
      const footer = pageFooter('再往下', more);
      const sub = el('p', {});
      let mine = seq;
      let next = 0, loading = false, total = null;
      // 点了一首：从页面已取到的往后，同一粒种子、同一种排法接着取，整个曲库都排进队列（不设上限）
      const rest = () => {
        let off = next;
        const seen = new Set(songs.map((s) => s.id));
        return async () => {
          while (off != null) {
            const r = await api(songListQuery({ sort: by, offset: off, size: 200, seed }));
            const fresh = (r.songs || []).filter((s) => !seen.has(s.id));
            fresh.forEach((s) => seen.add(s.id));
            off = fresh.length && r.next != null ? r.next : null;
            const playable = filterPlayableList(fresh).list.filter((s) => !isNonSongTrack(s));
            if (playable.length) return playable;
            if (!fresh.length) break;
          }
          return [];
        };
      };
      const paintSub = () => { sub.textContent = songListSubtitle({ total, shown: songs.length, sort: by }); };
      let list;
      function paintTracks() {
        if (!songs.length) return;
        if (list) list.append();
        else {
          list = trackList(songs, { rest, source: 'library' });
          host.replaceChildren(list.box);
        }
      }
      async function more(manual = false) {
        if (next == null || loading || mine !== seq || !footer.allows(manual)) return;
        loading = true;
        footer.busy(true);
        try {
          const r = await api(songListQuery({ sort: by, offset: next, size: 100, seed }));
          if (mine !== seq) return;
          if (!Array.isArray(r.songs)) throw new Error('Invalid song page');
          if (typeof r.total === 'number') total = r.total;
          const merged = applySongPage(songs, r.songs, r.next);
          songs.length = 0;
          songs.push(...merged.songs);
          next = merged.next;
          paintSub();
          paintTracks();
          footer.paint({ done: songListFoot({ total, shown: songs.length, sort: by, next }) });
        } catch {
          if (mine === seq) footer.paint({ error: '这一页没取到。' });
        } finally { loading = false; footer.busy(false); }
      }
      await more();
      if (mine === seq) observePageFooter(footer.root, more);
      resumePage.set(footer.root, () => {
        mine = seq;
        observePageFooter(footer.root, more);
      });
      const chips = SONG_SORTS.map(([id, label]) => chip(label, null, () => navigate('songs', id, { push: false, user: true }), id === by ? 'is-active' : ''));
      return [
        el('div', { class: 'spm-head' }, el('div', {}, el('h1', {}, '歌曲'), sub)),
        el('div', { class: 'spm-row', style: 'margin-bottom:14px' }, ...chips, chip('换一批', 'shuffle', () => navigate('songs', 'random', { push: false, user: true }))),
        host, footer.root,
      ];
    },
    async playlist(id) {
      const visit = seq;
      const url = `/api/music/playlist/${encodeURIComponent(id)}`;
      const r = await api(url);
      if (visit !== seq) return [];
      const p = r.playlist || {}, songs = r.songs || [];
      const total = songs.reduce((n, s) => n + (s.duration || 0), 0);
      const mine = editable(p);
      const nameInput = el('input', { type: 'text', class: 'sp-search-input is-compact', value: p.name || '', maxlength: '60', 'aria-label': '歌单的新名字', style: 'width:220px' });
      const renameBox = el('form', { class: 'spm-row', hidden: true, style: 'margin-bottom:14px' });
      renameBox.addEventListener('submit', async (e) => {
        e.preventDefault();
        const name = nameInput.value.trim();
        if (!name || name === p.name) {
          releaseLibraryDraft({ flush: true });
          return;
        }
        try {
          await post(`/api/music/playlist/${encodeURIComponent(id)}`, { name });
          toast('改好了');
          // 保存成功：清 hold 再刷；她寄存的切页一并补做（ref）
          clearDraftHold();
          nameInput.blur();      // 同新建歌单：焦点留在框里会被当成页内筛框，下面的重绘就一直寄存
          renameBox.hidden = true;
          invalidateStackDom();
          await loadHome(true);
          if (pendingNavigate || pendingRender) flushPendingNav();
          else render();
        } catch (err) { fail(err); }
      });
      renameBox.append(
        nameInput,
        el('button', { type: 'submit', class: 'sp-chip-btn spm-chip-primary' }, '保存'),
        chip('取消', null, () => { releaseLibraryDraft({ flush: true }); }),
      );
      const remove = async () => {
        const yes = await confirmDialog(`删掉歌单「${p.name}」？`, { detail: `里面的 ${songs.length} 首歌还在曲库里，只是这张歌单没了。删了找不回来。`, confirm: '删掉', destructive: true });
        if (!yes) return;
        try { await api(`/api/music/playlist/${encodeURIComponent(id)}`, { method: 'DELETE' }); toast(`歌单「${p.name}」删掉了`); invalidateStackDom(); await loadHome(true); stack.length = 0; navigate('playlists', null, { push: false }); } catch (err) { fail(err); }
      };
      const takeOut = (s, i) => [['ban', '从这张歌单移出', async () => {
        try {
          const out = await post(`/api/music/playlist/${encodeURIComponent(id)}`, { remove: { index: i, song_id: s.id } });
          toast(out.removed ? `《${s.title || '这首'}》移出去了` : '歌单在别处被改过，先刷新一下');
          invalidateStackDom();
          await loadHome(true); render();
        } catch (err) { fail(err); }
      }]];
      // 网上的歌点了「加入歌单」、还在入库的（或没入成的）：列在下面，入好了自动进来
      const waits = r.waiting || [];
      const toIngest = () => navigate('ingest', null, { user: true });
      const waitRows = waits.map((w) => el('div', { class: `spm-wait${w.status === 'failed' ? ' is-bad' : ''}` },
        el('span', { class: 'spm-tt' }, el('span', { class: 'spm-t' }, el('span', { title: w.title || '' }, w.title || '未知曲目')), el('span', { class: 'spm-a' }, w.artist || '')),
        el('span', { class: 'spm-wait-state' }, w.status === 'failed' ? `没入成：${w.message || '入库没成'}` : (w.message || '正在入库，入好了自动加进来')),
        w.status === 'failed' || w.message ? chip('入库任务', null, toIngest) : null,
        chip('不加了', null, async () => {
          try { await post(`/api/music/playlist/${encodeURIComponent(id)}/waits/${w.id}/cancel`, {}); toast(w.status === 'failed' ? '不再列着了' : `《${w.title || '这首'}》不加进来了，歌照样入库`); render(); } catch (err) { fail(err); }
        })));
      const waitSect = waits.length ? el('section', { class: 'spm-sect spm-waits', 'aria-label': '等入库' },
        el('h2', {}, '等入库', el('small', {}, `${waits.length} 首`)), ...waitRows) : null;
      // 轮询只归当前显示的这一轮；从返回栈取回原节点时重新接上。
      if (waits.some((w) => w.status === 'waiting')) {
        const signature = (rows) => JSON.stringify(rows.map((w) => [w.id, w.status, w.message]));
        const sig = signature(waits);
        const resumeWait = () => {
          const owner = seq;
          const recheck = async () => {
            if (owner !== seq) return;
            if (document.visibilityState === 'visible') {
              const again = await api(url).catch(() => null);
              if (owner !== seq) return;
              if (Array.isArray(again?.waiting) && signature(again.waiting) !== sig) { render(); return; }
            }
            waitPoll = setTimeout(recheck, WAIT_POLL_MS);
          };
          waitPoll = setTimeout(recheck, WAIT_POLL_MS);
        };
        resumePage.set(waitSect, resumeWait);
        resumeWait();
      }
      return [backBtn(),
        head(cleanName(p.name) || '歌单', [`${songs.length} 首`, waits.length ? `${waits.length} 首在等入库` : '', hours(total), isAuto(p) ? '曲库自动编的，会定期重排' : p.comment].filter(Boolean).join(' · '),
          songs.length ? playAll(songs, 'playlist') : null, songs.length ? shuffleAll(songs, 'playlist') : null,
          mine ? chip('改名', null, () => {
            renameBox.hidden = false;
            nameInput.focus();
            nameInput.select();
            draftHold = { kind: 'rename', input: nameInput, box: renameBox, original: String(p.name || '') };
          }) : null,
          mine ? chip('删除', null, remove) : null),
        renameBox,
        songs.length ? tracks(songs, { menuExtra: mine ? takeOut : null, source: 'playlist' }) : waits.length ? null : note(mine ? '这张歌单还是空的。在任何一首歌的「⋯」里点「加入歌单…」就能加进来，网上搜到的也行。' : '这张歌单是空的。'),
        waitSect];
    },
    artist: (id) => artistPage({ library: id }, artistCtx()),
    async history() {
      const r = await api('/api/music/history');
      const entries = r.entries || [];
      if (!entries.length) return [head('听歌足迹'), note('还没有听歌记录。')];
      const dayOf = (iso) => new Date(iso).toLocaleDateString('zh-CN', { month: 'long', day: 'numeric', weekday: 'short' });
      const timeOf = (iso) => new Date(iso).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
      const today = dayOf(new Date().toISOString());
      const groups = [];
      for (const e of entries) {
        const d = dayOf(e.at);
        if (!groups.length || groups[groups.length - 1][0] !== d) groups.push([d, []]);
        // 正在放的这首：箱庭要等它放完才记一条，曲库那边放到一半就记了，这几分钟里它看着像「别的设备」放的
        const playingNow = e.where === 'other' && e.id === musicPlayer.current()?.id && Date.now() - new Date(e.at).getTime() < 20 * 60000;
        const tag = playingNow ? '正在放' : e.where === 'other' ? '别的设备' : e.outcome === 'skipped' ? '切掉了' : e.outcome === 'finished' ? '听完' : '听了一部分';
        groups[groups.length - 1][1].push({ ...e, note: [timeOf(e.at), tag, e.queued_by === 'nijika' ? '她排的' : ''].filter(Boolean).join(' · ') });
      }
      return [
        head('听歌足迹', `最近 ${r.days || 14} 天。` + (r.other_devices ? '箱庭里放的和别的设备上放的都在这里；别的设备只知道听了哪首、什么时候。' : '只有箱庭里放的；这会儿读不到曲库的记录，别的设备上听的没列出来。')),
        ...groups.map(([d, songs]) => el('section', { class: 'spm-sect', style: 'margin-top:18px' }, el('h2', {}, d === today ? '今天' : d, el('small', {}, `${songs.length} 首`)), tracks(songs))),
      ];
    },
    async liked() {
      const songs = await loadLiked();
      const total = songs.reduce((n, s) => n + (s.duration || 0), 0);
      return [
        head('喜欢的歌', songs.length ? `${songs.length} 首 · ${hours(total)}` : '0 首', songs.length ? playAll(songs, 'library') : null, songs.length ? shuffleAll(songs, 'library') : null),
        songs.length ? tracks(songs, { source: 'library' }) : note('还没有标喜欢的歌。点歌曲右边的 ♡ 就会收在这里。'),
      ];
    },
    async brought() {
      const b = await loadBrought(true);
      if (!b.ok) return [head('库外新歌'), note('推荐记录暂时无法读取。')];
      const label = { failed: '未入库', withdrawn: '已撤回', asked: '待确认入库', submitted: '正在入库', refused: '已跳过' };
      const actBrought = async (act, body, okMsg) => {
        try {
          const r = await post(`/api/music/brought/${act}`, body);
          toast(r?.message || okMsg);
          brought = null;
          await musicAuto.pollBrought();
          render();
        } catch (e) {
          toast(e?.message || '操作没做成，稍后再试', 'error');
        }
      };
      const withdrawSong = async (s) => {
        const yes = await confirmDialog(`撤回《${s.title || '这首'}》？`, {
          detail: '会从「虹夏带来的」歌单和曲库中移除。',
          confirm: '撤回',
          destructive: true,
        });
        if (!yes) return;
        await actBrought('withdraw', { song_id: s.id }, `已撤回《${s.title || '这首'}》`);
      };
      const asked = b.others.filter((s) => s.status === 'asked');
      const restOthers = b.others.filter((s) => s.status !== 'asked');
      return [
        head('库外新歌', '每天自动从曲库外找最多 5 首加进来；可随时撤回或决定待确认曲目。', b.songs.length ? playAll(b.songs, 'library') : null),
        asked.length ? el('section', { class: 'spm-sect' },
          el('h2', {}, '待确认下载', el('small', {}, `${asked.length} 首`)),
          el('div', { class: 'spm-jobs' }, ...asked.map((s) => el('div', { class: 'spm-job' },
            el('div', { class: 'spm-job-top' },
              el('div', { class: 'spm-job-main' },
                el('div', { class: 'spm-job-title' }, el('strong', {}, s.title || '未命名'), el('span', { class: 'spm-src-pill is-warn' }, '待确认')),
                el('div', { class: 'spm-job-sub' }, el('span', {}, [s.artist, s.cover_of ? `翻唱 · 原唱 ${s.cover_of}` : '', s.day].filter(Boolean).join(' · '))),
                s.why ? el('div', { class: 'spm-job-note' }, s.why) : null),
              el('div', { class: 'spm-row spm-job-acts' },
                chip('同意下载', 'download', () => void actBrought('approve', { id: s.id }, `已同意下载《${s.title || '这首'}》`), 'spm-chip-primary'),
                chip('跳过', 'ban', () => void actBrought('skip', { id: s.id }, `已跳过《${s.title || '这首'}》`)))))))) : null,
        tracks(b.songs, {
          menuExtra: (s) => [['ban', '撤回（移出曲库）', () => void withdrawSong(s)]],
        }),
        restOthers.length ? el('details', { class: 'spm-sect' }, el('summary', { class: 'spm-note', style: 'cursor:pointer' }, `其他记录 ${restOthers.length} 首`),
          ...restOthers.map((s) => note(`《${s.title}》${s.artist ? ` ${s.artist}` : ''} · ${label[s.status] || s.status}${s.message ? `（${s.message}）` : ''}`))) : null,
      ];
    },
    async playlists() {
      const all = (await loadHome())?.home?.playlists || [];
      const nameInput = el('input', { type: 'text', class: 'sp-search-input is-compact', placeholder: '新歌单的名字', maxlength: '60', 'aria-label': '新歌单的名字', style: 'width:200px' });
      // 新建歌单打字中也 hold 切页/刷新（ref）
      nameInput.addEventListener('focus', () => {
        draftHold = { kind: 'create', input: nameInput, original: '' };
      });
      const form = el('form', { class: 'spm-row', onsubmit: async (e) => {
        e.preventDefault();
        const name = nameInput.value.trim();
        if (!name) { nameInput.focus(); return; }
        clearDraftHold();
        // 回车建完焦点还留在这个框里：不放手的话它会被当成「页内筛框有焦点」（holdingPageFilter），建完的重绘一直寄存，
        // 新歌单不出现在这一页，要点一下别处才出来
        nameInput.value = '';
        nameInput.blur?.();
        await lists.create(name);
        if (pendingNavigate || pendingRender) flushPendingNav();
      } },
        nameInput, el('button', { type: 'submit', class: 'sp-chip-btn' }, spIcon('plus'), el('span', {}, '新建歌单')));
      const own = all.filter((p) => !isAuto(p)), auto = all.filter(isAuto);
      return [head('歌单', `${all.length} 个`, form),
        own.length ? el('div', { class: 'spm-mixes' }, ...own.map(mixTile)) : note('还没有自己建的歌单。'),
        auto.length ? el('section', { class: 'spm-sect' }, el('h2', {}, '每日合辑', el('small', {}, '曲库按你的播放自动编的')), el('div', { class: 'spm-mixes' }, ...auto.map(mixTile))) : null];
    },
    async search(q) {
      return unifiedSearchPage(q, onlineCtx());
    },
    cloud: () => cloudHomePage(onlineCtx()),
    'cloud-fm': () => cloudFmPage(onlineCtx()),
    'cloud-lists': () => cloudPlaylistsPage(onlineCtx()),
    'cloud-daily': () => cloudDailyPage(onlineCtx()),
    'cloud-playlist': (spec) => cloudPlaylistDetailPage(spec, onlineCtx()),
    'cloud-album': (spec) => cloudAlbumDetailPage(spec, onlineCtx()),
    // 网上点进来的歌手也开音乐人页：曲库里有同一位就按曲库那位开，四家的作品合在一起
    'cloud-artist': (spec) => artistPage({ online: spec }, artistCtx()),
    'artist-name': (name) => artistPage({ name }, artistCtx()),
    'cloud-shelf': (spec) => cloudShelfPage(spec, onlineCtx()),
    ingest: () => ingestWorkbenchPage({ controller: ingestCtrl, navigate, isActiveView: () => view === 'ingest' }),
    async radio() {
      return buildRadioCockpitPage({
        navigate,
        rerender: () => void render(),
        openQueue,
        setAvoid,
        tuneDraft,
        onTuneBlur: () => { if (pendingNavigate || pendingRender) flushPendingNav(); },
      });
    },
  };

  async function render({ keepPosition = false } = {}) {
    // 改名/新建打字中：整页重绘会冲掉草稿，先记下稍后再刷（ref）
    // 页内筛框有焦点：重绘会冲掉筛词与焦点（ref）
    // 搜框焦点不挡 render：还要刷搜索结果（ref）
    if (holdingRenameDraft() || holdingPageFilter()) {
      pendingRender = true;
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkMusicPendingRender = true;
      }
      return;
    }
    const my = ++seq;
    clearPageObservers();
    if (view !== 'ingest') ingestCtrl.stopPoll();
    radioCard = null;
    renderNav();
    let nodes;
    // 数据 150ms 内到不了就亮出「正在取」：旧页面先留着但变淡，顶上走一条细线，不让人以为没点上
    const busy = setTimeout(() => { if (my === seq) { main.classList.add('is-loading'); page.setAttribute('aria-busy', 'true'); } }, 150);
    try { nodes = await (PAGES[view] || PAGES.home)(arg); } catch {
      nodes = [backBtn(), note('这一页没取到，曲库这会儿可能连不上。'), el('div', { class: 'spm-row', style: 'margin-top:10px' }, chip('重试', null, render))];
    } finally { clearTimeout(busy); }
    if (my !== seq) return;
    main.classList.remove('is-loading');
    page.removeAttribute('aria-busy');
    if (view === 'radio' && page.contains(document.activeElement) && document.activeElement?.matches('.spm-tune-input')) {
      pendingRender = true;
      return;
    }
    // Queue ticks are updates to the radio cockpit, not a new visit.
    // Capture at paint time so a user who scrolls or tabs while loading wins.
    const keepRadio = view === 'radio' && page.firstElementChild?.classList.contains('spm-cockpit');
    const scrollTop = keepRadio || keepPosition ? page.scrollTop : 0;
    const focus = keepRadio ? document.activeElement : null;
    const tuneActionFocused = focus?.matches('.spm-tune-submit') && page.contains(focus);
    const control = focus?.closest('.spm-radio-up-play, .spm-radio-up > .sp-icon-btn');
    const row = control?.closest('.spm-radio-up');
    const focusKey = row && page.contains(row) ? row.dataset.songId : '';
    const focusIndex = focusKey ? Array.from(row.parentElement.children).indexOf(row) : -1;
    const focusSelector = focusKey && control.matches('.spm-radio-up-play') ? '.spm-radio-up-play' : '.sp-icon-btn';
    page.replaceChildren(...(Array.isArray(nodes) ? nodes : [nodes]).flat().filter(Boolean));
    paintedSeq = my;
    page.scrollTop = scrollTop;
    if (focusKey) {
      const rows = Array.from(page.querySelectorAll('.spm-radio-up'));
      const target = rows.find((item) => item.dataset.songId === focusKey) || rows[Math.min(focusIndex, rows.length - 1)];
      target?.querySelector(focusSelector)?.focus({ preventScroll: true });
    } else if (tuneActionFocused) {
      page.querySelector('.spm-tune-submit')?.focus({ preventScroll: true });
    }
    radioKey = '';
  }

  /** 播放状态变了：标出正在放的那一行；在电台驾驶舱页时自动同步当前曲目与待播队列。 */
  function sync(c) {
    const id = c.song?.id || '';
    const rs = musicRadio.state();
    const nextRadioKey = `${rs.active}|${rs.station?.id || ''}|${rs.style}|${rs.busy}|${id}|${c.playing}|${view === 'home' ? musicPlayer.meta().status : ''}|${c.snap?.queueVersion ?? ''}`;
    if (view === 'home' && nextRadioKey !== radioKey) {
      resumePage.get(page.querySelector('.spm-continue'))?.();
    }
    if (id !== nowId) {
      nowId = id;
      for (const row of page.querySelectorAll('.spm-tr[data-song-id]')) row.classList.toggle('is-now', row.getAttribute('data-song-id') === id);
    }
    if (view === 'radio' && nextRadioKey !== radioKey) {
      if (holdingLibraryDraft()) {
        if (document.activeElement?.matches('.spm-tune-input')) pendingRender = true;
        return;
      }
      radioKey = nextRadioKey;
      void render();
    } else if (view !== 'radio') {
      if (view === 'home' && nextRadioKey !== radioKey) syncHomeRadioStage(page, rs);
      radioKey = nextRadioKey;
    }
  }

  let shown = false;
  return {
    side, main, navigate, sync, menuContext, back, closeNav, navOpen: () => navHost.classList.contains('is-expanded'), depth: () => stack.length,
    /** 正在放的是网上的歌：播放条「…」里也给「加入曲库」「核对标签入库…」（和搜索结果那一行一样） */
    trackExtras: (s) => trackMenuExtras(s, { navigate, refreshBadge: () => ingestCtrl.refreshSummary() }),
    reveal() { if (!shown) { shown = true; render(); loadBrought(); ingestCtrl.refreshSummary(); } },
    focusSearch() { searchInput.focus(); },
    cancelPendingSearch() { searchTrigger.cancel(); },
    /** 说话栏起来：改名/搜框/页内筛开着只丢掉切页寄存（ref / ref / ref，说话栏应被挡住）；否则合上改名草稿不 flush（ref） */
    hushForConverse() {
      if (!holdingLibraryDraft() && !pendingNavigate && !pendingRender) return false;
      if (holdingLibraryDraft()) {
        pendingNavigate = null;
        pendingRender = false;
        if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
          window.__hkMusicPendingNav = null;
          window.__hkMusicPendingRender = false;
        }
        return true;
      }
      releaseLibraryDraft({ flush: false });
      return true;
    },
    dispose() {
      searchTrigger.cancel();
      seq++;
      clearDraftHold();
      clearPageObservers();
      abortActiveSearch();
      ingestCtrl.dispose();
      pendingNavigate = null;
      pendingRender = false;
      window.removeEventListener('hk-shortcuts-change', syncSearchChord);
      window.removeEventListener('hk-music-star-change', onStarChange);
      window.removeEventListener('hakoniwa:resource-changed', onResourceChanged);
    },
  };
}
