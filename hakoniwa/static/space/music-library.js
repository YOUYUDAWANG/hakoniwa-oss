// 新空间听歌页的曲库（2026-11-12）：左栏导航 + 中间一页。页面：现在听、专辑、歌单、歌手、喜欢的歌、助手带来的、搜索、助手接着放。
// 数据都来自 /api/music/*（和旧桌面的音乐同一套接口）。全部专辑、歌手、歌曲一页一页取；歌单能新建、改名、删除、加歌、移出。

import { el, api, post, toast, confirmDialog } from '../lib.js';
import { SONG_SORTS, songSort, songListQuery, applySongPage, songListSubtitle, songListFoot, newSongSeed } from './music-library-list.js';
import { spIcon } from './space-icons.js';
import { formatChord, getBinding } from './space-shortcuts.js';
import { musicPlayer, musicAuto, musicSession, mmss } from '../views/os-music.js';
import { cleanName, iconBtn, chip, coverImg, toggleStar, openSongMenu } from './music-parts.js';
import { createIngestController, ingestWorkbenchPage } from './music-ingest.js';
import {
  cloudHomePage, cloudFmPage, cloudPlaylistsPage, cloudDailyPage,
  cloudPlaylistDetailPage, cloudAlbumDetailPage, unifiedSearchPage,
  cloudShelfPage, trackMenuExtras, createTtlCache, abortActiveSearch,
} from './music-online.js';
import { createSearchTrigger } from './music-online-model.js';
import { artistPage } from './music-artist.js';

const hours = (sec) => {
  const m = Math.round((sec || 0) / 60);
  return m >= 60 ? `${Math.floor(m / 60)} 小时 ${m % 60} 分` : `${m} 分钟`;
};

export function createLibrary({ onAskNijika = null, offerHost = null, openQueue = () => {}, onPush = () => {}, onBack = (go) => go() } = {}) {
  let view = 'home', arg = null, seq = 0, nowId = '', radioKey = '';
  const stack = [];
  let home = null, homeFailed = false, brought = null, radioCard = null;
  // 「为你」：今日一批（她每天挑的）和新发现（各家推荐里没听过的）。取一次留着，隔一阵或换一批后再取
  let forYou = null, forYouAt = 0, forYouAsking = null;
  // 改名 / 新建歌单正在打字：她或别处触发的 navigate/render 先寄存，别冲掉草稿（）
  let draftHold = null; // { kind, input, box?, original }
  let waitPoll = 0;      // 歌单里有在等入库的歌时，隔一会儿再问一次
  const WAIT_POLL_MS = 30000;
  let pendingNavigate = null; // { next, nextArg, push }
  let pendingRender = false;

  const searchState = { src: 'all', merge: true };
  let ingestBadgeCount = 0;
  const ingestCtrl = createIngestController({ onBadgeChange: (n) => { if (n !== ingestBadgeCount) { ingestBadgeCount = n; renderNav(); } } });
  const libCache = createTtlCache(90_000, 40);
  const onStarChange = () => { libCache.invalidate(); home = null; };
  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('hk-music-star-change', onStarChange);
  }
  const pageObservers = [];
  const trackObserver = (io) => { if (io) pageObservers.push(io); return io; };
  const clearPageObservers = () => { while (pageObservers.length) { try { pageObservers.pop().disconnect(); } catch { /* ignore */ } } };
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
  const main = el('main', { class: 'sp-glass-card spm-main' }, offerHost, page);
  const searchInput = el('input', { type: 'search', placeholder: '搜曲库与全网音乐', 'aria-label': '搜索曲库与全网音乐' });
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
  const navHost = el('div', { style: 'display:contents' });
  const side = el('nav', { class: 'sp-glass-card spm-side', 'aria-label': '音乐导航' },
    el('label', { class: 'spm-search' }, spIcon('search'), searchInput, searchKbd), recentBox, navHost);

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
    delay: 400,
    onSearch: (q) => {
      if (q) {
        rememberSearch(q);
        if (view !== 'search' || arg !== q) navigate('search', q, { push: view !== 'search' });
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
    if (e.key === 'Enter' && !e.isComposing && searchInput.value.trim()) {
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
  // 离开搜框：补做她寄存的切页（，对齐放映厅 ）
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
    try { home = await api('/api/music'); homeFailed = false; } catch { homeFailed = true; }
    renderNav();
    return home;
  }
  async function loadForYou(force = false) {
    if (forYou && !force && Date.now() - forYouAt < 10 * 60 * 1000) return forYou;
    const r = await api('/api/music/foryou').catch(() => null);
    if (r) { forYou = r; forYouAt = Date.now(); }
    return forYou;
  }
  // 今天这一批还没有：请她挑一次（要等一分钟左右）。同一时间只请一次；again 是点了「换一批」
  function askDaily(again = false) {
    if (forYouAsking) return forYouAsking;
    forYouAsking = post('/api/music/foryou/daily', { again }).then((r) => {
      if (r?.daily) { forYou = { ...(forYou || {}), daily: r.daily }; forYouAt = Date.now(); }
      return r;
    }).catch(() => null).finally(() => { forYouAsking = null; });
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
  const editable = (p) => Boolean(p) && !isAuto(p) && p.name !== '助手带来的';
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
        await loadHome(true);
        if (view === 'playlist' && arg === pid) render();
      } catch (e) { fail(e); }
    },
    async create(name, song = null) {
      try {
        const online = song && isOnlineSong(song) && !libraryIdOf(song);
        const first = song && !online ? [libraryIdOf(song) || song.id] : [];
        const r = await post('/api/music/playlists', { name, song_ids: first });
        await loadHome(true);
        if (online && r.playlist?.id) await addOnline(r.playlist.id, song);
        else toast(song ? `建了歌单「${r.playlist?.name || name}」，《${song.title || '这首'}》在里面了` : `建了歌单「${r.playlist?.name || name}」`);
        if (view === 'playlists') render();
        return r.playlist;
      } catch (e) { fail(e); return null; }
    },
  };
  // 从这首起让助手接：放这一首，她顺着往后接（接着放关着的话顺手打开）
  async function radioFrom(song) {
    await musicPlayer.play([song], 0);
    if (!musicAuto.state().on) await musicAuto.setOn(true);
    toast(`从《${song.title || '这首'}》起，她会接着放`);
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

  /** 曲库搜框有焦点：她切页先寄存，别冲正在打的字（） */
  function holdingSearchFocus() {
    return typeof document !== 'undefined' && document.activeElement === searchInput;
  }

  /** 页内筛框（歌手名、入库链接或元数据编辑框）有焦点：切页/重绘会冲掉输入，先寄存（） */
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

  /** 离开搜框：flush 则补做她寄存的切页；说话栏 hush 传 flush:false（） */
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

  /** 松手改名/新建：flush 则补做她寄存的切页；说话栏 hush 传 flush:false（） */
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
  function navigate(next, nextArg = null, { push = true, user = false } = {}) {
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
    // 改名/新建打字中：她或后台触发的切页先寄存，别冲草稿（）
    if (!user && holdingRenameDraft()) {
      pendingNavigate = { next, nextArg, push };
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkMusicPendingNav = pendingNavigate;
      }
      return false;
    }
    // 搜框有焦点：允许继续搜（next===search），别的后台切页先寄存（）
    if (!user && holdingSearchFocus() && next !== 'search') {
      pendingNavigate = { next, nextArg, push };
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkMusicPendingNav = pendingNavigate;
      }
      return false;
    }
    // 页内筛框有焦点：后台切页先寄存，别冲筛词（）
    if (!user && holdingPageFilter()) {
      pendingNavigate = { next, nextArg, push };
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkMusicPendingNav = pendingNavigate;
      }
      return false;
    }
    if (push && (next !== view || nextArg !== arg)) { stack.push([view, arg]); onPush(); }
    if (view === 'search' && next !== 'search') abortActiveSearch();
    view = next; arg = nextArg;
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
    // 搜框有字且仍焦点：后退也先寄存；清空搜词后的 back 放行（）
    if (!user && holdingSearchFocus() && searchInput.value.trim()) {
      pendingNavigate = { back: true };
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkMusicPendingNav = pendingNavigate;
      }
      return false;
    }
    // 页内筛框有焦点：后退也先寄存（）
    if (!user && holdingPageFilter()) {
      pendingNavigate = { back: true };
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkMusicPendingNav = pendingNavigate;
      }
      return false;
    }
    const [v, a] = stack.pop() || ['home', null];
    if (view === 'search' && v !== 'search') abortActiveSearch();
    view = v; arg = a;
    if (view !== 'search') searchInput.value = '';
    render();
    return true;
  }

  function renderNav() {
    const h = home?.home || {};
    const item = (id, ico, label, count, itemArg = null) => el('button', {
      type: 'button', class: `spm-nav${view === id && (itemArg == null || itemArg === arg) ? ' is-active' : ''}`,
      onclick: () => navigate(id, itemArg, { user: true }),
    }, spIcon(ico), el('span', {}, label), count != null ? el('em', { class: 'num' }, String(count)) : null);
    const lists = h.playlists || [];
    navHost.replaceChildren(
      el('h6', {}, '听'),
      item('home', 'home', '现在听'),
      item('foryou', 'sun', '为你'),
      item('radio', 'sparkles', '自动续播'),
      el('h6', {}, '云端'),
      item('cloud', 'cloud', '云端发现'),
      item('cloud-fm', 'radio', '电台'),
      item('cloud-lists', 'globe', '云端歌单'),
      el('h6', {}, '曲库'),
      item('albums', 'disc', '专辑'),
      item('artists', 'artist', '歌手'),
      item('songs', 'music', '歌曲'),
      el('h6', {}, '我的'),
      item('liked', 'heart', '喜欢的歌', h.starred_songs ? h.starred_songs.length : null),
      item('history', 'clock', '听歌足迹'),
      item('brought', 'sparkles', '每日推荐', brought?.ok ? brought.songs.length : null),
      item('ingest', 'download', '入库任务', ingestBadgeCount || null),
      el('h6', {}, '歌单'),
      item('playlists', 'list', '全部歌单', lists.length || null),
      // 「助手带来的」在曲库里也是一个歌单，上面「我的」里已经有了，这里不重复列
      ...lists.filter((p) => p.name !== '助手带来的').slice(0, 8).map((p) => item('playlist', 'list', cleanName(p.name), p.songCount, p.id)),
    );
  }

  // ---------- 小件 ----------
  const head = (title, sub, ...actions) => el('div', { class: 'spm-head' },
    el('div', {}, el('h1', {}, title), sub ? el('p', {}, sub) : null),
    actions.length ? el('div', { class: 'spm-row' }, ...actions) : null);
  const backBtn = () => (stack.length ? el('div', { class: 'spm-row', style: 'margin-bottom:14px' }, chip('返回', 'back', () => onBack(() => back({ user: true })))) : null);
  const note = (text) => el('p', { class: 'spm-note' }, text);
  const playAll = (songs) => chip('播放', 'play', () => musicPlayer.play(songs, 0), 'spm-chip-primary');
  const shuffleAll = (songs) => chip('随机', 'shuffle', () => musicPlayer.shuffle(songs));

  const albumCard = (a) => el('button', { type: 'button', class: 'spm-card', title: a.name || '', onclick: () => navigate('album', a.id, { user: true }) },
    el('span', { class: 'spm-cover' }, coverImg(a, 300, '', a.name || '专辑')),
    el('strong', {}, a.name || '未命名专辑'),
    el('small', {}, [a.artist, a.year].filter(Boolean).join(' · ')));
  const ONE_ROW_CAP = 10;
  const shelf = (title, albums, oneRow = true) => (albums?.length ? el('section', { class: 'spm-sect' },
    title ? el('h2', {}, title) : null,
    el('div', { class: `spm-shelf${oneRow ? ' is-one-row' : ''}` }, ...(oneRow ? albums.slice(0, ONE_ROW_CAP) : albums).map(albumCard))) : null);
  const mixTile = (p, i) => el('button', { type: 'button', class: `spm-mix c${i % 5}`, onclick: () => navigate('playlist', p.id, { user: true }) },
    el('strong', {}, cleanName(p.name)), el('span', { class: 'num' }, `${p.songCount ?? 0} 首`));

  // 推荐风格的切换：熟悉 / 平衡 / 探索。她接的歌、让她挑着放、新发现都跟着它；今天已经挑好的那一批要点「换一批」才重挑
  function styleSwitch() {
    const wrap = el('div', { class: 'spm-style' });
    const paint = () => {
      const list = forYou?.styles || [], cur = forYou?.style;
      if (!list.length) { wrap.hidden = true; return; }
      wrap.hidden = false;
      wrap.replaceChildren(
        el('small', {}, (list.find((x) => x.id === cur) || {}).hint || ''),
        el('div', { class: 'sp-seg', role: 'group', 'aria-label': '推荐风格' }, ...list.map((x) => el('button', {
          type: 'button', class: `sp-seg-btn${x.id === cur ? ' is-active' : ''}`, 'aria-pressed': String(x.id === cur),
          onclick: async () => {
            if (x.id === forYou.style) return;
            try { await post('/api/music/rec-style', { style: x.id }); } catch { toast('没改成，稍后再试', 'error'); return; }
            forYou = { ...forYou, style: x.id, fresh: null };
            paint();
            toast(`续播改按「${x.label}」选歌`);
            if (musicAuto.state().pending) musicAuto.act('music.repick');      // 队尾她已经接好的那几首按新风格换掉
            await loadForYou(true);
            if (view === 'home' || view === 'foryou') render();
          },
        }, x.label))));
    };
    paint();
    return { node: wrap, paint };
  }
  // 四张封面拼成一张：歌单没有自己的封面，用里面头几首的
  const mosaic = (songs, size = 150) => {
    const four = (songs || []).slice(0, 4);
    return el('span', { class: `spm-cover${four.length >= 4 ? ' spm-mosaic' : ''}` },
      ...(four.length >= 4 ? four : four.slice(0, 1)).map((x) => coverImg(x, four.length >= 4 ? size : size * 2, '', '')));
  };
  const listCard = (title, sub, songs, onclick) => el('button', { type: 'button', class: 'spm-card', title, onclick },
    mosaic(songs), el('strong', {}, title), el('small', {}, sub));
  const songCard = (x, i, songs) => el('button', { type: 'button', class: 'spm-card', title: `播放《${x.title || ''}》`, onclick: () => musicPlayer.play(songs, i) },
    el('span', { class: 'spm-cover' }, coverImg(x, 300, '', x.title || '歌曲')),
    el('strong', {}, x.title || '未知曲目'),
    el('small', {}, x.artist || ''));
  // 首页的「为你」：两张歌单卡，后面直接摆今天这一批的头几首。数据晚到，先占位，到了再填
  function buildForYou() {
    const shelfEl = el('div', { class: 'spm-shelf is-one-row' });
    const sw = styleSwitch();
    const sect = el('section', { class: 'spm-sect', hidden: true }, el('div', { class: 'spm-sect-head' }, el('h2', {}, '为你'), sw.node), shelfEl);
    const paint = (fy) => {
      const daily = fy?.daily?.songs || [], fresh = fy?.fresh?.songs || [];
      if (!daily.length && !fresh.length && !forYouAsking) { sect.hidden = true; return; }
      sect.hidden = false;
      sw.paint();
      shelfEl.replaceChildren(...[
        daily.length ? listCard('今日一批', `${daily.length} 首 · 每日精选`, daily, () => navigate('foryou', 'daily', { user: true }))
          // 当天还没有：封面留空。不拿旁边「新发现」的歌来拼，那是另一张单子
          : listCard('今日一批', forYouAsking ? '选曲中…' : '尚未生成', [], () => navigate('foryou', 'daily', { user: true })),
        fresh.length ? listCard('新发现', `${fresh.length} 首 · 你没听过的`, fresh.slice(4).concat(fresh.slice(0, 4)), () => navigate('foryou', 'fresh', { user: true })) : null,
        ...daily.slice(0, 8).map((x, i) => songCard(x, i, daily)),
      ].filter(Boolean));
    };
    loadForYou().then((fy) => {
      if (fy && !fy.daily && !forYouAsking) askDaily();
      if (forYouAsking) forYouAsking.then(() => paint(forYou));       // 她挑好了：把「她在挑…」换成这一批
      paint(fy);
    });
    return sect;
  }

  const artistCard = (a) => el('button', { type: 'button', class: 'spm-card is-round', title: a.name || '', onclick: () => navigate('artist', a.id, { user: true }) },
    el('span', { class: 'spm-cover' }, coverImg(a, 300, '', a.name || '歌手')),
    el('strong', {}, a.name || '未知'),
    a.albumCount ? el('small', {}, `${a.albumCount} 张专辑`) : null);

  // menuExtra(song, index)：这一页自己要加进歌曲菜单的项。songs 必须是播放用的那一整列（翻页往同一数组里 push），index 是它在这一列里的位置。
  // rest：分页取的长单子（曲库全部歌曲），点哪首放都从那首起，后面没取到的页接着取进队列（musicPlayer.playList）
  function trackRow(s, i, songs, { thumbs = true, menuExtra = null, rest = null } = {}) {
    const heart = iconBtn('heart', s.starred ? '取消喜欢' : '喜欢', async (e) => {
      e.stopPropagation();
      heart.classList.toggle('is-on', await toggleStar(s));
    }, `spm-heart${s.starred ? ' is-on' : ''}`);
    return el('div', {
      class: `spm-tr${s.id === nowId ? ' is-now' : ''}`, role: 'button', tabindex: '0', 'data-song-id': s.id, title: '播放',
      onclick: () => musicPlayer.playList(songs, i, { rest: rest?.() }),
      onkeydown: (e) => { if (e.key === 'Enter' && e.target === e.currentTarget) musicPlayer.playList(songs, i, { rest: rest?.() }); },
      oncontextmenu: (e) => { e.preventDefault(); openSongMenu({ x: e.clientX, y: e.clientY }, s, menuContext(menuExtra ? menuExtra(s, i) : [])); },
    },
      thumbs ? coverImg(s, 80, 'spm-thumb') : el('span', { class: 'spm-n num' }, String(s.track || i + 1)),
      el('span', { class: 'spm-t' }, el('span', {}, s.title || '未知曲目')),
      el('span', { class: 'spm-a' }, ...(view === 'artist' ? [s.album || ''] : artistLinks(s))),
      heart,
      el('span', { class: 'spm-d num' }, mmss(s.duration || 0)),
      // 单击一行是马上放（一般的音乐软件都这样，用户 2026-11-12：「没有问题」）；不想打断正在放的，点这个排到下一首
      iconBtn('playNext', '下一首播放', async (e) => { e.stopPropagation(); await musicPlayer.playNext(s); toast(`下一首放《${s.title || '这首'}》`); }, 'spm-next-btn'),
      iconBtn('more', '更多操作', (e) => { e.stopPropagation(); openSongMenu(e.currentTarget, s, menuContext(menuExtra ? menuExtra(s, i) : [])); }),
      s.why ? el('span', { class: 'spm-why' }, `推荐语：${s.why}`) : null,
      s.note ? el('span', { class: 'spm-why' }, s.note) : null);
  }
  const TRACK_BATCH = 120;
  function tracks(songs, opts = {}) {
    if (!songs.length) return note('这里还没有歌。');
    const { thumbs = true } = opts;
    const box = el('div', { class: 'spm-tracks' },
      el('div', { class: 'spm-tr spm-thead' }, el('span', { class: 'spm-n' }, thumbs ? '' : '#'), el('span', {}, '歌名'), el('span', { class: 'spm-a' }, '歌手'), el('span'), el('span', { class: 'spm-d' }, '时长'), el('span'), el('span')));
    let rendered = 0;
    let sentinel = null;
    let io = null;
    const appendChunk = () => {
      if (rendered >= songs.length) return;
      const end = Math.min(songs.length, rendered + TRACK_BATCH);
      const frag = document.createDocumentFragment();
      for (let i = rendered; i < end; i++) frag.append(trackRow(songs[i], i, songs, opts));
      rendered = end;
      if (sentinel) {
        box.insertBefore(frag, sentinel);
        if (rendered >= songs.length) { io?.disconnect(); sentinel.remove(); sentinel = null; }
      } else {
        box.append(frag);
      }
    };
    appendChunk();
    if (rendered < songs.length) {
      sentinel = el('div', { class: 'spm-row spm-more' },
        chip(`显示更多（还有 ${songs.length - rendered} 首）`, null, () => {
          appendChunk();
          if (sentinel) sentinel.firstChild.lastChild.textContent = `显示更多（还有 ${songs.length - rendered} 首）`;
        }));
      box.append(sentinel);
      if (typeof IntersectionObserver !== 'undefined') {
        io = trackObserver(new IntersectionObserver((es) => {
          if (es.some((x) => x.isIntersecting)) {
            appendChunk();
            if (sentinel) sentinel.firstChild.lastChild.textContent = `显示更多（还有 ${songs.length - rendered} 首）`;
          }
        }, { root: page, rootMargin: '400px' }));
        io.observe(sentinel);
      }
    }
    return box;
  }

  function switchRow(title, sub, get, set) {
    const tog = el('button', { type: 'button', class: 'spm-tog', 'aria-pressed': String(Boolean(get())), 'aria-label': title,
      onclick: async () => {
        tog.disabled = true;
        try { await set(!get()); } catch { toast('没改成，稍后再试', 'error'); }
        tog.disabled = false;
        tog.setAttribute('aria-pressed', String(Boolean(get())));
      } });
    return el('div', { class: 'spm-switch' }, el('div', {}, el('strong', {}, title), el('small', {}, sub)), tog);
  }

  // 她接着放的状态：只写程序知道的事实（开没开、后面有几首、是不是在挑）；她的话在上面的提议条里
  function radioText(a) {
    const bits = ['自动续播', a.on ? '开着' : '关着'];
    if (a.on && a.pending) bits.push(`待播推荐 ${a.pending} 首`);
    if (a.on && a.busy) bits.push('正在选曲');
    return bits.join(' · ');
  }
  function buildRadioCard() {
    const a = musicAuto.state();
    const label = el('span', {}, radioText(a));
    const actions = el('div', { class: 'spm-row' });
    const card = el('div', { class: 'spm-radio' }, el('span', { class: 'spm-eyebrow' }, spIcon('sparkles'), label), actions);
    // replaceChildren 会把 null 画成「null」四个字，先滤掉
    const paintActions = (st) => actions.replaceChildren(...[
      musicPlayer.has() ? null : chip(st.busy ? '选曲中…' : '开启智能漫游', 'play', () => musicAuto.startRadio(), 'spm-chip-primary'),
      chip('看接下来', 'queue', openQueue, musicPlayer.has() ? 'spm-chip-primary' : ''),
      st.pending ? chip('换一批', null, () => musicAuto.act('music.repick')) : null,
      chip(st.on ? '关闭自动续播' : '开启自动续播', null, () => musicAuto.setOn(!st.on)),
    ].filter(Boolean));
    paintActions(a);
    radioCard = { label, paintActions };
    return card;
  }

  // 音乐人页（music-artist.js）要的东西
  const artistCtx = () => ({
    navigate, backBtn, menuContext,
    nowId: () => nowId,
    refreshBadge: () => ingestCtrl.refreshSummary(),
    trackObserver,
    scrollRoot: page,
  });
  // 歌手名可以点：曲库里的歌有歌手编号就直接去；合唱、网上的歌按名字找（曲库里有就去曲库那位）
  function artistLinks(s) {
    const names = String(s.artist || '').split(/\s*(?:、|，|,|\/|／|&|＆|;|×|\bfeat\.?|\bft\.?)\s*/i).map((x) => x.trim()).filter(Boolean);
    if (!names.length) return [];
    const go = (e, n, i) => {
      e.stopPropagation();
      if (names.length === 1 && s.artistId && !String(s.id || '').startsWith('online:')) navigate('artist', s.artistId, { user: true });
      else navigate('artist-name', n, { user: true });
    };
    return names.flatMap((n, i) => [i ? '、' : null, el('button', { type: 'button', class: 'spm-artist-link', title: `去「${n}」的歌手页`, onclick: (e) => go(e, n, i) }, n)]).filter(Boolean);
  }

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
      const h = (await loadHome())?.home;
      if (homeFailed || !home) return [head('现在听'), note('曲库这会儿连不上。'), el('div', { class: 'spm-row', style: 'margin-top:10px' }, chip('重试', null, () => { loadHome(true).then(render); }))];
      if (home.configured === false || !h) return [head('现在听'), note('还没连上曲库。到经典桌面的音乐里连接一次，这里就能用。')];
      const mixes = (h.playlists || []).filter((p) => String(p.name).startsWith('🟠'));
      return [
        head('现在听'),
        buildRadioCard(),
        buildForYou(),
        shelf('最近在听', h.recent),
        mixes.length ? el('section', { class: 'spm-sect' }, el('h2', {}, '每日合辑', el('small', {}, '曲库按你的播放自动编的')),
          el('div', { class: 'spm-mixes' }, ...mixes.slice(0, 5).map(mixTile))) : null,
        shelf('新入库', h.newest),
        shelf('常听', h.frequent),
      ];
    },
    async foryou(which) {
      const fresh = which === 'fresh';
      const fy = await loadForYou();
      if (!fy) return [backBtn(), head('为你'), note('这会儿没取到，稍后再试。'), el('div', { class: 'spm-row', style: 'margin-top:10px' }, chip('重试', null, () => { loadForYou(true).then(render); }))];
      const tabs = el('div', { class: 'spm-sect-head', style: 'margin-bottom:16px' },
        el('div', { class: 'spm-row' },
          chip('今日一批', null, () => navigate('foryou', 'daily', { push: false, user: true }), fresh ? '' : 'spm-chip-primary'),
          chip('新发现', null, () => navigate('foryou', 'fresh', { push: false, user: true }), fresh ? 'spm-chip-primary' : '')),
        styleSwitch().node);
      if (fresh) {
        const songs = (fy.fresh?.songs || []).map((x) => ({ ...x, why: '' }));
        return [backBtn(), tabs,
          el('div', { class: 'spm-hero' }, mosaic(songs, 300),
            el('div', {},
              el('span', { class: 'spm-kicker' }, '为你'),
              el('h1', {}, '新发现'),
              el('p', { class: 'spm-meta' }, songs.length ? `${songs.length} 首你没听过的 · 从各家的推荐和曲库里合出来` : '这会儿没有合适的'),
              songs.length ? el('div', { class: 'spm-row' }, playAll(songs), shuffleAll(songs),
                chip('换一批', null, async () => { await loadForYou(true); render(); })) : null)),
          songs.length ? tracks(songs) : note('各家这会儿推的你都听过了，过一阵再来看。')];
      }
      const d = fy.daily;
      if (!d?.songs?.length) {
        const asked = askDaily();
        asked.then((r) => { if (view === 'foryou' && arg !== 'fresh') { if (r && !r.daily && r.reason) toast(`她这会儿没挑成：${r.reason}`, 'error'); if (r?.daily) render(); } });
        return [backBtn(), tabs, head('今日一批'), note('她在挑今天这一批，要等一分钟左右。挑好了这里会自己出来。')];
      }
      const songs = d.songs.map((x) => ({ ...x, note: '' }));
      const total = songs.reduce((n, x) => n + (x.duration || 0), 0);
      const again = chip('换一批', null, async () => {
        again.disabled = true; again.lastChild.textContent = '她在挑…';
        const r = await askDaily(true);
        if (r && r.reason) toast(`没换成：${r.reason}`, 'error');
        if (view === 'foryou') render();
      });
      return [backBtn(), tabs,
        el('div', { class: 'spm-hero' }, mosaic(songs, 300),
          el('div', {},
            el('span', { class: 'spm-kicker' }, '为你'),
            el('h1', {}, '今日一批'),
            el('p', { class: 'spm-meta' }, [`${songs.length} 首`, hours(total), '每日精选'].filter(Boolean).join(' · ')),
            d.line ? el('p', { class: 'spm-line' }, d.line) : null,
            el('div', { class: 'spm-row' }, playAll(songs), shuffleAll(songs), again))),
        tracks(songs)];
    },
    async album(id) {
      const cacheKey = `album:${id}`;
      let r = libCache.get(cacheKey);
      if (r === undefined) {
        r = await api(`/api/music/album/${encodeURIComponent(id)}`);
        if (r) libCache.set(cacheKey, r);
      }
      const a = r.album || {}, songs = r.songs || [];
      const total = songs.reduce((n, s) => n + (s.duration || 0), 0);
      return [backBtn(),
        el('div', { class: 'spm-hero' },
          el('span', { class: 'spm-cover' }, coverImg(a, 600, '', a.name || '专辑')),
          el('div', {},
            el('span', { class: 'spm-kicker' }, '专辑'),
            el('h1', {}, a.name || '未命名专辑'),
            el('p', { class: 'spm-meta' }, [a.artist, a.year, `${songs.length} 首`, hours(total)].filter(Boolean).join(' · ')),
            el('div', { class: 'spm-row' }, playAll(songs), shuffleAll(songs),
              a.artistId ? chip('去这位歌手', 'artist', () => navigate('artist', a.artistId)) : null))),
        tracks(songs, { thumbs: false })];
    },
    async albums(sort) {
      const by = sort || 'recent';
      const SORTS = [['recent', '最近在听'], ['newest', '新入库'], ['frequent', '常听'], ['name', '按名字'], ['year', '按年份']];
      const grid = el('div', { class: 'spm-shelf' });
      const moreHost = el('div', { class: 'spm-row spm-more' });
      const mine = seq;
      let next = 0, loading = false;
      async function more() {
        if (next == null || loading || mine !== seq) return;
        loading = true;
        try {
          const r = await api(`/api/music/albums?sort=${encodeURIComponent(by)}&offset=${next}&size=48`);
          if (mine !== seq) return;
          grid.append(...(r.albums || []).map(albumCard));
          next = r.next;
          moreHost.replaceChildren(next != null ? chip('再来一些', null, more) : note(grid.children.length ? `就这些，${grid.children.length} 张` : '曲库里还没有专辑。'));
        } catch {
          moreHost.replaceChildren(note('这一页没取到。'), chip('重试', null, more));
        } finally { loading = false; }
      }
      await more();
      // 滚到底自动接着取（切页时统一 disconnect）
      if (typeof IntersectionObserver !== 'undefined') trackObserver(new IntersectionObserver((es) => { if (es.some((x) => x.isIntersecting)) more(); }, { root: page, rootMargin: '400px' })).observe(moreHost);
      return [head('专辑', null, ...SORTS.map(([id, label]) => chip(label, null, () => navigate('albums', id, { push: false, user: true }), id === by ? 'is-active' : ''))), grid, moreHost];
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
      // 离开筛框：补做她寄存的切页（，对齐顶栏搜 ）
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
      const moreHost = el('div', { class: 'spm-row spm-more' });
      const sub = el('p', {});
      const mine = seq;
      let next = 0, loading = false, total = null;
      // 点了一首：从页面已取到的往后，同一粒种子、同一种排法接着取，整个曲库都排进队列（不设上限）
      const rest = () => {
        let off = next;
        const seen = new Set(songs.map((s) => s.id));
        return async () => {
          if (off == null) return [];
          const r = await api(songListQuery({ sort: by, offset: off, size: 200, seed }));
          const fresh = (r.songs || []).filter((s) => !seen.has(s.id));
          fresh.forEach((s) => seen.add(s.id));
          off = fresh.length && r.next != null ? r.next : null;
          return fresh;
        };
      };
      const paintSub = () => { sub.textContent = songListSubtitle({ total, shown: songs.length, sort: by }); };
      function paintTracks() {
        if (!songs.length) { host.replaceChildren(note('这里还没有歌。')); return; }
        let box = host.querySelector('.spm-tracks');
        if (!box) {
          box = el('div', { class: 'spm-tracks' },
            el('div', { class: 'spm-tr spm-thead' }, el('span', { class: 'spm-n' }, ''), el('span', {}, '歌名'), el('span', { class: 'spm-a' }, '歌手'), el('span'), el('span', { class: 'spm-d' }, '时长'), el('span'), el('span')));
          host.replaceChildren(box);
        }
        const have = box.querySelectorAll('.spm-tr[data-song-id]').length;
        if (have >= songs.length) return;
        const frag = document.createDocumentFragment();
        for (let i = have; i < songs.length; i++) frag.append(trackRow(songs[i], i, songs, { rest }));
        box.append(frag);
      }
      function paintFoot(failed) {
        if (failed) { moreHost.replaceChildren(note('这一页没取到。'), chip('重试', null, more)); return; }
        if (next != null) { moreHost.replaceChildren(chip('再往下', null, more)); return; }
        const foot = songs.length ? songListFoot({ total, shown: songs.length, sort: by, next }) : '';
        moreHost.replaceChildren(...(foot ? [note(foot)] : []));
      }
      async function more() {
        if (next == null || loading || mine !== seq) return;
        loading = true;
        try {
          const r = await api(songListQuery({ sort: by, offset: next, size: 100, seed }));
          if (mine !== seq) return;
          if (typeof r.total === 'number') total = r.total;
          const merged = applySongPage(songs, r.songs, r.next);
          songs.length = 0;
          songs.push(...merged.songs);
          next = merged.next;
          paintSub();
          paintTracks();
          paintFoot(false);
        } catch {
          if (mine === seq) paintFoot(true);
        } finally { loading = false; }
      }
      await more();
      if (typeof IntersectionObserver !== 'undefined') {
        trackObserver(new IntersectionObserver((es) => { if (es.some((x) => x.isIntersecting)) more(); }, { root: page, rootMargin: '400px' })).observe(moreHost);
      }
      const chips = SONG_SORTS.map(([id, label]) => chip(label, null, () => navigate('songs', id, { push: false, user: true }), id === by ? 'is-active' : ''));
      return [
        el('div', { class: 'spm-head' }, el('div', {}, el('h1', {}, '歌曲'), sub)),
        el('div', { class: 'spm-row', style: 'margin-bottom:14px' }, ...chips, chip('换一批', 'shuffle', () => navigate('songs', 'random', { push: false, user: true }))),
        host, moreHost,
      ];
    },
    async playlist(id) {
      const r = await api(`/api/music/playlist/${encodeURIComponent(id)}`);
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
          // 保存成功：清 hold 再刷；她寄存的切页一并补做（）
          clearDraftHold();
          nameInput.blur();      // 同新建歌单：焦点留在框里会被当成页内筛框，下面的重绘就一直寄存
          renameBox.hidden = true;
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
        try { await api(`/api/music/playlist/${encodeURIComponent(id)}`, { method: 'DELETE' }); toast(`歌单「${p.name}」删掉了`); await loadHome(true); stack.length = 0; navigate('playlists', null, { push: false }); } catch (err) { fail(err); }
      };
      const takeOut = (s, i) => [['ban', '从这张歌单移出', async () => {
        try {
          const out = await post(`/api/music/playlist/${encodeURIComponent(id)}`, { remove: { index: i, song_id: s.id } });
          toast(out.removed ? `《${s.title || '这首'}》移出去了` : '歌单在别处被改过，先刷新一下');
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
      // 还有在等的：隔一会儿再问一次，有入好的（或状态变了）才重画，不打断翻看
      clearTimeout(waitPoll);
      if (waits.some((w) => w.status === 'waiting')) {
        const sig = JSON.stringify(waits.map((w) => [w.id, w.status, w.message]));
        const recheck = async () => {
          if (view !== 'playlist' || arg !== id) return;
          if (document.visibilityState === 'visible') {
            const again = await api(`/api/music/playlist/${encodeURIComponent(id)}`).catch(() => null);
            if (view !== 'playlist' || arg !== id) return;
            if (again && JSON.stringify((again.waiting || []).map((w) => [w.id, w.status, w.message])) !== sig) { render(); return; }
          }
          waitPoll = setTimeout(recheck, WAIT_POLL_MS);
        };
        waitPoll = setTimeout(recheck, WAIT_POLL_MS);
      }
      return [backBtn(),
        head(cleanName(p.name) || '歌单', [`${songs.length} 首`, waits.length ? `${waits.length} 首在等入库` : '', hours(total), isAuto(p) ? '曲库自动编的，会定期重排' : p.comment].filter(Boolean).join(' · '),
          songs.length ? playAll(songs) : null, songs.length ? shuffleAll(songs) : null,
          mine ? chip('改名', null, () => {
            renameBox.hidden = false;
            nameInput.focus();
            nameInput.select();
            draftHold = { kind: 'rename', input: nameInput, box: renameBox, original: String(p.name || '') };
          }) : null,
          mine ? chip('删除', null, remove) : null),
        renameBox,
        songs.length ? tracks(songs, { menuExtra: mine ? takeOut : null }) : waits.length ? null : note(mine ? '这张歌单还是空的。在任何一首歌的「⋯」里点「加入歌单…」就能加进来，网上搜到的也行。' : '这张歌单是空的。'),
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
      const songs = (await loadHome(true))?.home?.starred_songs || [];
      const total = songs.reduce((n, s) => n + (s.duration || 0), 0);
      return [
        head('喜欢的歌', songs.length ? `${songs.length} 首 · ${hours(total)}` : '0 首', songs.length ? playAll(songs) : null, songs.length ? shuffleAll(songs) : null),
        songs.length ? tracks(songs) : note('还没有标喜欢的歌。点歌曲右边的 ♡ 就会收在这里。'),
      ];
    },
    async brought() {
      const b = await loadBrought(true);
      if (!b.ok) return [head('每日推荐'), note('推荐记录暂时无法读取。')];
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
          detail: '会从「助手带来的」歌单和曲库中移除。',
          confirm: '撤回',
          destructive: true,
        });
        if (!yes) return;
        await actBrought('withdraw', { song_id: s.id }, `已撤回《${s.title || '这首'}》`);
      };
      const asked = b.others.filter((s) => s.status === 'asked');
      const restOthers = b.others.filter((s) => s.status !== 'asked');
      return [
        head('每日推荐', '每天自动从曲库外找最多 5 首加进来；可随时撤回或决定待确认曲目。', b.songs.length ? playAll(b.songs) : null),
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
      // 新建歌单打字中也 hold 切页/刷新（）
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
      let cached = libCache.get('radio:data');
      if (cached === undefined) {
        const [taste, avoidRes] = await Promise.all([
          api('/api/music/taste').catch(() => null),
          api('/api/music/avoid').catch(() => null),
        ]);
        cached = { taste, avoided: avoidRes?.songs || [] };
        if (taste || avoidRes) libCache.set('radio:data', cached);
      }
      const { taste, avoided } = cached;
      const p = taste?.nijika_picks || {};
      const a = musicAuto.state();
      return [
        head('自动续播', '你排的歌播完后接着放推荐的，不打乱你排的顺序。'),
        buildRadioCard(),
        p.plays ? el('section', { class: 'spm-sect' }, el('h2', {}, '推荐统计', el('small', {}, `最近 ${taste.days || 30} 天，只算箱庭里放的`)),
          el('div', { class: 'spm-stats' },
            el('div', {}, el('b', { class: 'num' }, String(p.plays)), el('small', {}, '播放')),
            el('div', {}, el('b', { class: 'num' }, `${Math.round((p.finished / p.plays) * 100)}%`), el('small', {}, '完播率')),
            el('div', {}, el('b', { class: 'num' }, String(p.skipped || 0)), el('small', {}, '首跳过')))) : null,
        el('section', { class: 'spm-sect' }, el('h2', {}, '续播与协同', el('small', {}, '全局生效')),
          switchRow('播完自动续播', '队列剩余不足两首时自动追加 5 首', () => musicAuto.state().on, (v) => musicAuto.setOn(v)),
          switchRow('对话点歌', '让她能替你放歌、排歌；看图和放映厅的在设置里开关', () => musicSession.enabled(), (v) => musicSession.setEnabled(v)),
          a.bringAvailable ? switchRow('每日从曲库外发现新歌', '每天最多 5 首，收进「每日推荐」', () => musicAuto.state().bringOn, (v) => musicAuto.setBring(v)) : null),
        el('section', { class: 'spm-sect' }, el('h2', {}, '少放的歌', el('small', {}, '在歌曲「⋯」里点「以后少放这首」加进来，续播会跳过')),
          avoided.length ? el('div', { class: 'spm-tracks' }, ...avoided.map((s) => el('div', { class: 'spm-avoid' },
            el('span', { class: 'spm-t' }, el('span', {}, s.title || '未知曲目')), el('span', { class: 'spm-a' }, s.artist || ''),
            el('button', { type: 'button', class: 'spm-link', onclick: () => setAvoid(s, false) }, '取消')))) : note('还没有。')),
      ];
    },
  };

  async function render() {
    // 改名/新建打字中：整页重绘会冲掉草稿，先记下稍后再刷（）
    // 页内筛框有焦点：重绘会冲掉筛词与焦点（）
    // 搜框焦点不挡 render：还要刷搜索结果（）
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
    page.replaceChildren(...(Array.isArray(nodes) ? nodes : [nodes]).flat().filter(Boolean));
    page.scrollTop = 0;
    radioKey = '';
  }

  /** 播放状态变了：标出正在放的那一行，更新「接着放」那张卡。 */
  function sync(c) {
    const id = c.song?.id || '';
    if (id !== nowId) {
      nowId = id;
      for (const row of page.querySelectorAll('.spm-tr[data-song-id]')) row.classList.toggle('is-now', row.getAttribute('data-song-id') === id);
    }
    if (radioCard) {
      const key = `${c.auto.on}|${c.auto.pending}|${c.auto.busy}`;
      if (key !== radioKey) { radioKey = key; radioCard.label.textContent = radioText(c.auto); radioCard.paintActions(c.auto); }
    }
  }

  let shown = false;
  return {
    side, main, navigate, sync, menuContext, back, depth: () => stack.length,
    /** 正在放的是网上的歌：播放条「…」里也给「加入曲库」「核对标签入库…」（和搜索结果那一行一样） */
    trackExtras: (s) => trackMenuExtras(s, { navigate, refreshBadge: () => ingestCtrl.refreshSummary() }),
    reveal() { if (!shown) { shown = true; render(); loadBrought(); ingestCtrl.refreshSummary(); } },
    focusSearch() { searchInput.focus(); },
    /** 说话栏起来：改名/搜框/页内筛开着只丢掉切页寄存（ /  / ，说话栏应被挡住）；否则合上改名草稿不 flush（） */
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
      clearDraftHold();
      clearTimeout(waitPoll);
      clearPageObservers();
      abortActiveSearch();
      ingestCtrl.dispose();
      pendingNavigate = null;
      pendingRender = false;
      window.removeEventListener('hk-shortcuts-change', syncSearchChord);
      window.removeEventListener('hk-music-star-change', onStarChange);
    },
  };
}
