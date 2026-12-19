// 放映厅（#/space/cinema，2026-11-16）：箱庭里看自己的影视库（OCI 上的 Emby）。
// 需求：「往箱庭里面加入播放器 可以播放我的影视库资源」「开始做吧 主要在mac浏览器」。下面的样子是 agent 定的：
// - 样子：2026-11-16 用户嫌第一版「有点割裂感」，在三个设计方向里选了 B「影院」（照 Apple TV / Infuse）：
//   背景就是焦点那部片的剧照，左边 Logo、简介、播放键，下面「继续观看」一排、各库海报一排；点进一部剧，背景是这部剧，剧集带剧照横排。
//   设计稿和具体数值是 agent 定的。
// - 视频由浏览器直接从 115 CDN 拉（hakoniwa/cinema.py 的 stream 接口 302 过去）；放不了的交给 IINA / Infuse。
// - 和音乐只响一路：开片时曲库在放就暂停，关掉片子再接着放；看片时别处让音乐响了，片子就暂停。
// - 进度每 15 秒、暂停、关掉时写回 Emby，电视和 Infuse 上接着看是同一份。

import { cinemaProgress } from './cinema-progress.js';
import { createCinemaCardMenu } from './cinema-card-menu.js';
import { el, api, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { reduced as reduceMotion } from './motion.js';
import { cinemaJobStatus } from './cinema-job-status.js';
import { bindCinemaSearchInput } from './cinema-search-input.js';
import { createCinemaLibraryPagination } from './cinema-library-pagination.js';
import { createCinemaHomeReader } from './cinema-home-reader.js';
import { createCinemaSchedule } from './cinema-schedule.js';
import { createWebSubtitleDownload } from './cinema-web-subs.js';
import { cinemaMatchPreview, cinemaDetailError, paintCinemaDetail, readCinemaDetail } from './cinema-detail-read.js';
import { restoreCinemaInspectorFocus, stepCinemaInspectorTab } from './cinema-inspector-focus.js';
import {
  bindCinemaFilterButtons, buildDetailSeasonReset, buildDetailVersionReset,
  createCinemaMobileFilters,
} from './cinema-mobile-filters.js';
import { musicPlayer } from '../views/os-music.js';
import { createCinemaSoundHandoff } from './cinema-sound-handoff.js';
import { buildEpisodeScoreStrip, displayScore, episodeScoreBadge } from './cinema-score.js';

const SORTS = [['added', '最近入库'], ['rating', '评分降序'], ['rating_asc', '评分升序'], ['year', '日期降序'], ['year_asc', '日期升序'], ['name', '名字'], ['random', '随便看']];
const WATCH_FILTERS = [['', '全部'], ['unplayed', '未看'], ['played', '已看']];
const SAVE_EVERY = 15;        // 秒
const DONE_SHARE = 0.92;      // 看到这里算看完
const NEXT_COUNTDOWN = 8;     // 片尾自动放下一集前等几秒
const IDLE_MS = 2600;         // 不动鼠标多久藏起控制条
const WATCH_MIN = 30;         // 这一次看满几秒才记进观看记录（服务端另按满 1 分钟才算「看过」给虹夏）

/** 在箱庭 Mac 应用里（外壳带 mpv）。外壳在 window.__hkShell 上标了 cinema。 */
export function hasNative() {
  return Boolean(window.__hkShell?.cinema && window.webkit?.messageHandlers?.hkShell);
}

function newWatchId() {
  return (crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`).replace(/[^A-Za-z0-9]/g, '').slice(0, 40);
}

export function fmtTime(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}` : `${m}:${String(r).padStart(2, '0')}`;
}

export function epLabel(it) {
  if (it?.type !== 'Episode') return '';
  const s = Number.isInteger(it.season) ? `S${it.season}` : '';
  const e = Number.isInteger(it.episode) ? `E${it.episode}` : '';
  return [s && e ? `${s}·${e}` : s || e, it.name].filter(Boolean).join(' ');
}

export function remainText(p) {
  if (!p?.position || p.played) return '';
  if (!p.duration) return `已看 ${fmtTime(p.position)}`;
  const left = Math.max(0, p.duration - p.position);
  return left < 60 ? '快看完了' : `剩 ${Math.round(left / 60)} 分钟`;
}

/** 外部播放器的地址（STRM 里的公开跳转地址交给它们自己去要 115 直链）。 */
export function externalLink(app, url) {
  const u = encodeURIComponent(url);
  return app === 'infuse' ? `infuse://x-callback-url/play?url=${u}` : `iina://weblink?url=${u}`;
}

function openExternal(app, url) {
  if (!url) { toast('这一集没有能交给外部播放器的地址', 'warn'); return; }
  const a = el('a', { href: externalLink(app, url), rel: 'noreferrer' });
  document.body.append(a);
  a.click();
  a.remove();
}

const post = (path, body, keepalive = false) => fetch(path, {
  method: 'POST', credentials: 'same-origin', keepalive, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
});

function img(src, cls, alt = '') {
  if (!src) return el('span', { class: `${cls} is-empty`, 'aria-hidden': 'true' });
  return el('img', { class: cls, src, alt, loading: 'lazy', decoding: 'async' });
}

/** replaceChildren 不跳过 null（会写成字「null」）：先筛掉空的。 */
function fill(node, ...kids) {
  node.replaceChildren(...kids.flat().filter((k) => k != null && k !== false));
  return node;
}

/** 「S1·E5」这样的短号，不带集名（卡片下面一行放不下）。 */
export function epShort(it) {
  if (it?.type !== 'Episode') return '';
  return [Number.isInteger(it.season) ? `S${it.season}` : '', Number.isInteger(it.episode) ? `E${it.episode}` : ''].filter(Boolean).join('·');
}

function bar(percent) {
  if (!percent || percent <= 0) return null;
  const b = el('span', { class: 'sp-cin-bar', 'aria-hidden': 'true' }, el('i'));
  b.firstChild.style.width = `${Math.min(100, Math.max(2, percent))}%`;
  return b;
}

const FOCUS_DWELL = 220;      // 鼠标停在一张卡上多久才换背景（扫过去不闪）

/** 卡片的「接下来干什么」：剧集接着放；电影放或接着放；剧打开剧集。 */
function primaryAction(it) {
  const p = it?.progress || {};
  if (it.type === 'Episode') return { label: p.position ? `继续 ${fmtTime(p.position)}` : '播放', play: it.id };
  if (it.type === 'Series') return { label: '打开剧集', open: it.id };
  return { label: p.position && !p.played ? `继续 ${fmtTime(p.position)}` : '播放', play: it.id };
}

export function createCinemaView({ onPresenceChange = () => {}, onPlayingChange = () => {}, onRevision = null, onAskNijika = null } = {}) {
  let home = null, live = false, mode = 'home', shelfId = '', sort = 'added', watchedFilter = '', genreFilter = '';
  let genresCache = new Map();
  let focus = null, focusTimer = 0;
  let homeScroll = 0;           // 点进详情前海报墙滚到哪了，回来还在那
  let lib = { items: [], total: 0, loading: false, view: '', name: '' };
  let detail = null, detailSeason = null, detailVersion = '', prevMode = 'home';
  let seasonRequest = null, detailRequest = 0, detailSelection = 0;
  let searchSeq = 0;
  let bringQ = '', bringSeq = 0, bringPoll = 0, bringBusy = false;
  // 搜片名输入框正打字时她 open/play：先记着，离开搜框后再做，别抢焦点冲掉正在打的字（ref）
  let pendingCommand = null;
  // 虹夏操纵用的状态版本：开播/暂停/切集/关都会加一
  let revision = 0;
  const bump = () => { revision += 1; try { onRevision?.(); } catch { /* */ } };

  // —— 背景：两张剧照交替淡入（2026-11-16 用户选的 B「影院」：背景就是这部片的剧照） ——
  const bgA = el('img', { class: 'sp-cin-bgimg', alt: '', 'aria-hidden': 'true' });
  const bgB = el('img', { class: 'sp-cin-bgimg', alt: '', 'aria-hidden': 'true' });
  let bgFront = bgA, bgWant = '';
  const stage = el('div', { class: 'sp-cin-stage', 'aria-hidden': 'true' }, bgA, bgB, el('div', { class: 'sp-cin-veil' }));
  function setBackdrop(src, { poster = false } = {}) {
    const want = src || '';
    if (want === bgWant) return;
    bgWant = want;
    const back = bgFront === bgA ? bgB : bgA;
    if (!want) { bgA.classList.remove('is-on'); bgB.classList.remove('is-on'); return; }
    back.classList.toggle('is-poster', poster);
    back.onload = () => {
      if (bgWant !== want) return;
      back.classList.add('is-on');
      bgFront.classList.remove('is-on');
      bgFront = back;
    };
    back.src = want;
  }

  const { openCardMenu, closeCardMenu, cardMenuOpen } = createCinemaCardMenu();
  const page = el('div', { class: 'sp-cin-page' });
  const scroller = el('div', { class: 'sp-cin-scroll' }, page);
  const root = el('section', { class: 'sp-cin-posture', 'aria-label': '放映厅', 'data-mode': 'home' }, stage, scroller);

  function refreshAfterSave() {
    if (!live || player.isOpen()) return;
    if (mode === 'detail' && detail) void openDetail(detail.id, { keep: true });
    else if (mode === 'home') void refreshHome();
  }

  const progress = cinemaProgress((body, keepalive) => post('/api/cinema/progress', body, keepalive),
    retry => {
      if (live && !player.isOpen()) toast('观看进度尚未同步', 'warn', { action: { label: '重试', run: retry } });
    }, () => { toast('进度已同步'); refreshAfterSave(); });
  window.addEventListener('online', progress.retry);
  const player = createPlayer({
    progress,
    onClose: () => {
      bump();
      onPlayingChange(false);
      onPresenceChange({ label: detail ? detail.name : '放映厅' });
      // Close immediately. Do not race the final write with an old server snapshot.
      if (mode === 'detail' && detail) {
        progress.apply(detail);
        progress.apply(detail.next);
        detail.episodes?.forEach(progress.apply);
        renderDetail({ preserveScroll: true });
      } else if (mode === 'home' && home?.connected) {
        home.continue?.forEach(progress.apply);
        renderRefresh(home);
      }
      progress.notify();
      void progress.current().then(refreshAfterSave);
    },
    onStart: (info) => {
      bump();
      onPlayingChange(true);
      onPresenceChange({ label: `《${info.label}》` });
    },
    onControl: () => bump(),
    onAskNijika: (ctx) => onAskNijika?.(ctx),
  });

  function setMode(m) {
    mode = m;
    root.dataset.mode = m;
    if (m !== 'home') delete root.dataset.deep;
  }
  scroller.addEventListener('scroll', () => syncDeep(), { passive: true });

  // —— 卡片 ——
  /** 停在卡上（悬停、键盘焦点）一小会儿：背景和左边的字换成它。 */
  function focusable(node, it) {
    const go = () => { clearTimeout(focusTimer); focusTimer = setTimeout(() => { if (node.isConnected) setFocus(it); }, FOCUS_DWELL); };
    node.addEventListener('mouseenter', go);
    node.addEventListener('focus', go);
    node.addEventListener('mouseleave', () => clearTimeout(focusTimer));
    return node;
  }

  function still(it, { onclick, menu = null } = {}) {
    const p = it.progress || {};
    const card = focusable(el('button', { type: 'button', class: 'sp-cin-still', onclick: onclick || (() => play(it.id)) },
      el('span', { class: 'sp-cin-still-art' }, img(it.still || it.backdrop || it.poster, 'sp-cin-img'), bar(p.percent)),
      el('span', { class: 'sp-cin-cap' },
        el('b', {}, it.type === 'Episode' ? it.series : it.name),
        el('small', {}, [it.type === 'Episode' ? epShort(it) : it.year, remainText(p)].filter(Boolean).join(' · ')))), it);
    if (!menu) return card;
    // 「⋯」、右键、长按都能叫出这一张的操作（标成看过、从继续观看拿掉）
    card.addEventListener('contextmenu', (e) => { e.preventDefault(); openCardMenu(e.clientX, e.clientY, menu(it), card); });
    longPress(card, (x, y) => openCardMenu(x, y, menu(it), card));
    const more = el('button', {
      type: 'button', class: 'sp-cin-more-btn', 'aria-label': `「${itemName(it)}」的更多操作`, title: '更多', 'aria-haspopup': 'menu', 'aria-expanded': 'false',
      onclick: (e) => { e.stopPropagation(); const r = e.currentTarget.getBoundingClientRect(); openCardMenu(r.right - 180, r.bottom + 6, menu(it), e.currentTarget); },
    }, spIcon('more'));
    return el('div', { class: 'sp-cin-still-wrap' }, card, more);
  }

  const itemName = (it) => (it.type === 'Episode' ? `${it.series || ''} ${epShort(it)}`.trim() : it.name || '这一部');

  /** 触屏长按（鼠标不算）：按住 450ms 出菜单，松手那一下不再当成点击 */
  function longPress(node, fire) {
    let timer = 0;
    let fired = false;
    node.addEventListener('pointerdown', (e) => {
      if (e.pointerType === 'mouse') return;
      fired = false;
      clearTimeout(timer);
      timer = setTimeout(() => { fired = true; fire(e.clientX, e.clientY); }, 450);
    });
    for (const t of ['pointerup', 'pointercancel', 'pointerleave']) node.addEventListener(t, () => clearTimeout(timer));
    node.addEventListener('click', (e) => { if (fired) { fired = false; e.preventDefault(); e.stopImmediatePropagation(); } }, true);
  }

  // —— 标成看过 / 没看过、从「继续观看」拿掉：都在 Emby / 箱庭里记下，提示条上能撤销 ——
  async function markPlayed(it, played, after = refreshHome) {
    await progress.current();
    const r = await post('/api/cinema/played', { id: it.id, played }).catch(() => null);
    if (!r?.ok) { toast('没标上，稍后再试', 'error'); return false; }
    progress.forget(it.id);
    toast(`「${itemName(it)}」${played ? '标成看过了' : '标成没看过了'}`, 'ok', {
      action: { label: '撤销', run: async () => {
        const rev = await post('/api/cinema/played', { id: it.id, played: !played }).catch(() => null);
        if (!rev?.ok) { toast('撤销没成功，稍后再试', 'error'); return; }
        await after();
      } },
    });
    await after();
    return true;
  }
  async function hideFromContinue(it) {
    const r = await post('/api/cinema/continue/hide', { id: it.id, hide: true }).catch(() => null);
    if (!r?.ok) { toast('没拿掉，稍后再试', 'error'); return; }
    const previous = home;
    const wasFeatured = shelfId === CONTINUE && focus?.id === it.id;
    if (home?.continue) home = { ...home, continue: home.continue.filter((x) => x.id !== it.id) };
    if (mode === 'home' && home?.connected) renderRefresh(previous);
    toast(`「${itemName(it)}」从继续观看拿掉了，进度还留着`, 'ok', {
      action: { label: '撤销', run: async () => {
        const rev = await post('/api/cinema/continue/hide', { id: it.id, hide: false }).catch(() => null);
        if (!rev?.ok) { toast('撤销没成功，稍后再试', 'error'); return; }
        if (wasFeatured && shelfId === CONTINUE) focus = it;
        await refreshHome();
      } },
    });
  }
  const continueMenu = (it) => [
    [it.progress?.played ? '标成没看过' : '标成看过', () => markPlayed(it, !it.progress?.played)],
    ['从继续观看拿掉', () => hideFromContinue(it)],
  ];

  function poster(it, { caption = false } = {}) {
    const label = it.type === 'Episode' ? `${it.series} ${epLabel(it)}` : it.name;
    return focusable(el('button', { type: 'button', class: 'sp-cin-poster', 'aria-label': label, onclick: () => openItem(it) },
      el('span', { class: 'sp-cin-poster-art' },
        img(it.poster, 'sp-cin-img'),
        it.type === 'Series' && it.unplayed ? el('span', { class: 'sp-cin-badge num' }, String(it.unplayed)) : null,
        it.progress?.played ? el('span', { class: 'sp-cin-badge is-done', title: '看过了' }, spIcon('check')) : null,
        bar(it.progress?.percent)),
      caption ? el('span', { class: 'sp-cin-cap' }, el('b', {}, it.type === 'Episode' ? it.series : it.name),
        el('small', { class: 'num' }, it.type === 'Episode' ? epLabel(it) : [it.year, mode === 'search' && it.kind_label].filter(Boolean).join(' · '))) : null), it);
  }

  function openItem(it) {
    // 他自己点开：丢掉她寄存的操纵（ref）
    clearPendingCommand();
    if (it.type === 'Episode') { play(it.id); return; }
    void openDetail(it.id);
  }

  // —— 左边那一块：焦点这部片的 Logo、简介、按钮 ——
  const hero = el('section', { class: 'sp-cin-hero' });

  function setFocus(it) {
    if (!it || mode !== 'home') return;
    if (shelfId === SCHEDULE) { setBackdrop(it.backdrop || it.poster, { poster: true }); return; }
    focus = it;
    setBackdrop(it.backdrop || it.poster, { poster: !it.backdrop });
    const p = it.progress || {};
    const kicker = it.type === 'Episode'
      ? ['接着看', epShort(it)].filter(Boolean).join(' · ')
      : [it.year, ...(it.genres || [])].filter(Boolean).join(' · ');
    const name = it.type === 'Episode' ? it.series : it.name;
    const act = primaryAction(it);
    fill(hero,
      el('p', { class: 'sp-cin-kicker' }, kicker || ' '),
      it.logo ? el('img', { class: 'sp-cin-logo', src: it.logo, alt: name }) : el('h2', { class: 'sp-cin-title' }, name),
      it.type === 'Episode' ? el('p', { class: 'sp-cin-sub' }, it.name) : null,
      it.overview ? el('p', { class: 'sp-cin-ov' }, it.overview) : null,
      el('div', { class: 'sp-cin-acts' },
        el('button', { type: 'button', class: 'sp-cin-play', onclick: () => (act.play ? play(act.play) : openDetail(act.open)) }, spIcon('play'), act.label),
        it.type === 'Episode' && it.series_id ? el('button', { type: 'button', class: 'sp-cin-ghost', onclick: () => openDetail(it.series_id) }, '这部剧') : null,
        it.type === 'Movie' ? el('button', { type: 'button', class: 'sp-cin-ghost', onclick: () => openDetail(it.id) }, '详情') : null,
        el('span', { class: 'sp-cin-aside num' }, [remainText(p), displayScore(it)].filter(Boolean).join(' · '))));
  }

  // —— 首页：上面是焦点这部片的大剧照和 Logo、简介、播放键（鼠标停在哪张上就换成哪部），
  // 下面是海报墙：一排页签（继续观看 + 各个库），选中的那一栏整面铺开、往下滚接着取。
  // 2026-11-16 起是「影院」样式（大剧照 + 横排）；2026-11-18 横排换成海报墙（横着滑不顺手），大剧照和悬停换背景留着。 ——
  const CONTINUE = '@continue';
  const SCHEDULE = '@schedule';
  const catsNode = el('div', { class: 'sp-cin-cats is-wallhead' });
  const shelves = el('div', { class: 'sp-cin-shelves', role: 'tablist', 'aria-label': '影视库' });
  const wallHost = el('div', { class: 'sp-cin-wall' });
  const contGrid = el('div', { class: 'sp-cin-grid is-stills' });
  const DIRECT_LINK_RE = /^(?:magnet:\?\S*xt=urn:btih:|ed2k:\/\/\|file\||https?:\/\/(?:[a-z0-9-]+\.)?(?:115|115cdn|anxia|bgm|bangumi|chii|themoviedb|movie\.douban)\.[a-z]+|[0-9a-fA-F]{40}$|[A-Z2-7]{32}$)/i;
  const searchInput = el('input', { type: 'search', class: 'sp-cin-search', placeholder: '搜片名或贴链接', 'aria-label': '搜影视库或贴资源链接', enterkeyhint: 'search' });
  const searchBox = el('label', { class: 'sp-cin-searchbox' }, spIcon('search'), searchInput);

  /** 页签：有没看完的排「继续观看」，紧接「追番」（放送表+订阅），后面是各个库 */
  function tabs(data = home) {
    const cont = data?.continue || [];
    return [
      ...(cont.length ? [{ id: CONTINUE, name: '继续观看' }] : []),
      { id: SCHEDULE, name: '追番' },
      ...(data?.shelves || []),
    ];
  }

  const homeReader = createCinemaHomeReader(page, {
    isActive: () => live,
    isHome: () => mode === 'home',
    getHome: () => home,
    setHome: (next) => { next?.continue?.forEach(progress.apply); home = next; },
    renderHome, renderRefresh,
    focusHome: () => catsNode.querySelector('[aria-selected="true"]')?.focus({ preventScroll: true }),
  });
  const refreshHome = () => homeReader.load({ preserve: true });

  function renderCats() {
    const inLibrary = shelfId !== CONTINUE && shelfId !== SCHEDULE;
    hero.hidden = shelfId === SCHEDULE;
    const wasTab = shelves.contains(document.activeElement);
    shelves.replaceChildren(...tabs().map((s) => el('button', {
        type: 'button', role: 'tab', class: `sp-cin-cat${s.id === shelfId ? ' is-active' : ''}`, 'aria-selected': String(s.id === shelfId), 'data-shelf': s.id,
        onclick: () => {
          if (shelfId !== s.id) { shelfId = s.id; watchedFilter = ''; genreFilter = ''; renderCats(); renderWall(); }
          scroller.scrollTop = 0;
        },
      }, s.name)));
    const tools = el('div', { class: 'sp-cin-tools' }, filterNode, genreSelect, sortNode, resetFilterBtn);
    catsNode.replaceChildren(shelves, ...(inLibrary ? [countNote, tools] : []), searchBox);
    const active = shelves.querySelector('[aria-selected="true"]');
    if (wasTab) active?.focus({ preventScroll: true });
    if (active && shelves.isConnected) shelves.scrollLeft = Math.max(0, active.offsetLeft - shelves.offsetLeft + active.offsetWidth - shelves.clientWidth);
  }

  const renderSchedule = createCinemaSchedule({
    wallHost, scroller, scheduleActive: () => mode === 'home' && shelfId === SCHEDULE,
    openDetail, openBring, setBackdrop, focusable, img,
  });

  /** 选中的那一栏铺成墙：继续观看是剧照，追番是放送表，各个库是海报 */
  function renderWall() {
    clearTimeout(focusTimer);
    if (shelfId === CONTINUE) {
      lib = { items: [], total: 0, loading: false, view: '', name: '继续观看' };
      const cont = home?.continue || [];
      contGrid.replaceChildren(...cont.map((it) => { const w = still(it, { menu: continueMenu }); w.dataset.id = it.id; return w; }));
      wallHost.replaceChildren(contGrid);
      if (cont[0]) setFocus(cont[0]);
      onPresenceChange({ label: '放映厅' });
      return;
    }
    if (shelfId === SCHEDULE) {
      focus = null;
      hero.replaceChildren();
      setBackdrop('');
      lib = { items: [], total: 0, loading: false, view: '', name: '追番' };
      onPresenceChange({ label: '放映厅 · 追番' });
      void renderSchedule();
      return;
    }
    const s = (home?.shelves || []).find((x) => x.id === shelfId);
    lib = { items: [], total: 0, loading: false, view: shelfId, name: s?.name || '' };
    countNote.textContent = '';
    renderFilters();
    renderSorts();
    mobileFilters.genres(genresCache.get(shelfId) || [], genreFilter);
    void loadGenres(shelfId);
    wallHost.replaceChildren(mobileFilters.root, drawTools, grid, footer, more);
    mobileFilters.sync({ sort, watchedFilter, genreFilter });
    onPresenceChange({ label: s ? `放映厅 · ${s.name}` : '放映厅' });
    void loadLibrary(true);
  }

  // Background saves update Continue and the tab list, not a different shelf's live wall.
  function renderRefresh(previous) {
    const position = scroller.scrollTop;
    const active = document.activeElement;
    const activeShelf = active?.dataset.shelf;
    const activeItem = active?.closest('.sp-cin-still-wrap')?.dataset.id;
    const selectedCard = active?.matches('.sp-cin-more-btn') ? '.sp-cin-more-btn' : '.sp-cin-still';
    const all = tabs();
    const oldTabs = tabs(previous);
    const shelfLost = !all.some((tab) => tab.id === shelfId);
    if (shelfLost) shelfId = all[0]?.id || '';
    if (shelfLost || all.length !== oldTabs.length
        || all.some((tab, i) => tab.id !== oldTabs[i].id || tab.name !== oldTabs[i].name)) renderCats();
    if (shelfLost) {
      focus = null; hero.replaceChildren(); setBackdrop('');
      if (shelfId) renderWall();
    } else if (shelfId === CONTINUE) {
      const cont = home.continue || [];
      contGrid.replaceChildren(...cont.map((it) => { const w = still(it, { menu: continueMenu }); w.dataset.id = it.id; return w; }));
      if (cont.length) setFocus(cont.find((it) => it.id === focus?.id) || cont[0]);
    }
    if (live && document.activeElement !== active) {
      const tab = activeShelf && catsNode.querySelector(`[data-shelf="${CSS.escape(activeShelf)}"]`);
      const item = activeItem && contGrid.isConnected && contGrid.querySelector(`[data-id="${CSS.escape(activeItem)}"] ${selectedCard}`);
      const target = active?.isConnected ? active : item || tab
        || (activeShelf || activeItem ? catsNode.querySelector('[aria-selected="true"]') : null);
      target?.focus({ preventScroll: true });
    }
    scroller.scrollTop = position;
    syncDeep();
  }

  function renderHome() {
    setMode('home');
    if (!home?.connected) { homeReader.show(); return; }
    const all = tabs();
    if (!all.some((s) => s.id === shelfId)) shelfId = all[0]?.id || '';
    renderCats();
    page.replaceChildren(hero, catsNode, wallHost);
    if (shelfId) renderWall(); else { hero.replaceChildren(); wallHost.replaceChildren(el('p', { class: 'sp-cin-note' }, '影视库是空的')); }
    scroller.scrollTop = 0;
    syncDeep();
  }

  /** 往下滚进墙里以后暗纱加深（海报压在剧照上要看得清）；回到顶上大剧照又亮出来 */
  function syncDeep() {
    const deep = mode === 'home' && scroller.scrollTop > Math.max(120, hero.offsetHeight * 0.55);
    if (deep) root.dataset.deep = '1'; else delete root.dataset.deep;
  }

  // —— 一个库的全部：滚到底接着取 ——
  const grid = el('div', { class: 'sp-cin-grid' });
  const countNote = el('span', { class: 'sp-cin-count num' });
  const filterNode = el('div', { class: 'sp-cin-sorts sp-cin-filters', role: 'group', 'aria-label': '观看状态' });
  const genreSelect = el('select', { class: 'sp-cin-genre', 'aria-label': '按类型筛选', hidden: true });
  const resetFilterBtn = el('button', { type: 'button', class: 'sp-cin-cat is-small sp-cin-filter-reset', hidden: true, onclick: () => { const hadFocus = document.activeElement === resetFilterBtn; watchedFilter = ''; genreFilter = ''; sort = SORTS[0][0]; genreSelect.value = ''; renderFilters(); renderSorts(); mobileFilters.sync({ sort, watchedFilter, genreFilter }); if (hadFocus) filterNode.firstElementChild?.focus({ preventScroll: true }); void loadLibrary(true); } }, '恢复默认');
  const syncFilterReset = () => { resetFilterBtn.hidden = !(watchedFilter || genreFilter || sort !== SORTS[0][0]); };
  genreSelect.addEventListener('change', () => { genreFilter = genreSelect.value; syncFilterReset(); mobileFilters.sync({ sort, watchedFilter, genreFilter }); void loadLibrary(true); });
  const sortNode = el('div', { class: 'sp-cin-sorts', role: 'group', 'aria-label': '排序' });
  const mobileFilters = createCinemaMobileFilters({ watch: WATCH_FILTERS, sorts: SORTS, change: (patch) => { sort = patch.sort ?? sort; watchedFilter = patch.watchedFilter ?? watchedFilter; genreFilter = patch.genreFilter ?? genreFilter; genreSelect.value = genreFilter; renderFilters(); renderSorts(); syncFilterReset(); void loadLibrary(true); } });
  const { footer, more, drawTools, redraw, load: loadLibrary, dispose: disposeLibraryPagination } = createCinemaLibraryPagination({ scroller, grid, countNote, current: () => lib, replace: (value) => { lib = value; }, scope: () => ({ active: mode === 'home' && shelfId !== CONTINUE && shelfId !== SCHEDULE, sort, watchedFilter, genreFilter }), onFirst: setFocus, card: (item) => poster(item, { caption: true }) });
  const backLink = (label, fn) => el('button', { type: 'button', class: 'sp-cin-back', onclick: fn }, spIcon('chevronLeft'), label);
  const syncWatchButtons = bindCinemaFilterButtons(filterNode, WATCH_FILTERS, (id) => { if (watchedFilter !== id) { watchedFilter = id; renderFilters(); mobileFilters.sync({ sort, watchedFilter, genreFilter }); void loadLibrary(true); } });
  const syncSortButtons = bindCinemaFilterButtons(sortNode, SORTS, (id) => { if (sort === id) { if (id === 'random') redraw(); return; } sort = id; renderSorts(); mobileFilters.sync({ sort, watchedFilter, genreFilter }); void loadLibrary(true); });
  const renderFilters = () => { syncWatchButtons(watchedFilter); syncFilterReset(); };
  const renderSorts = () => { syncSortButtons(sort); syncFilterReset(); };
  async function loadGenres(viewId) {
    if (!viewId) { genreSelect.hidden = true; return; }
    let list = genresCache.get(viewId);
    if (!list) {
      try { list = (await api(`/api/cinema/library/${encodeURIComponent(viewId)}/genres`)).genres || []; genresCache.set(viewId, list); } catch { list = []; }
    }
    if (shelfId !== viewId) return;
    mobileFilters.genres(list, genreFilter);
    if (!list.length) { genreSelect.hidden = true; return; }
    genreSelect.replaceChildren(el('option', { value: '' }, '全部类型'), ...list.map((g) => el('option', { value: g }, g)));
    genreSelect.value = genreFilter;
    genreSelect.hidden = false;
  }

  // —— 搜索 / 库外一键去下 ——
  let committedSearch = '';
  function showPendingSearch(label) {
    if (grid.firstElementChild?.dataset.cinemaPending === label) return;
    grid.replaceChildren(el('p', { class: 'sp-cin-note', 'data-cinema-pending': label }, label));
  }
  const cancelSearchInput = bindCinemaSearchInput(searchInput, {
    isDirectLink: (value) => DIRECT_LINK_RE.test(value),
    runSearch, openBring,
    onDraft: (composing) => {
      if (mode !== 'search' || !page.contains(grid)) return;
      if (!composing && searchInput.value.trim() === committedSearch) return;
      searchSeq += 1;
      showPendingSearch(composing ? '等你选完字…' : searchInput.value.trim() ? '在找…' : '搜索已清空');
    },
    onDirectLink: () => {
      searchSeq += 1;
      if (mode === 'search' && page.contains(grid) && !grid.querySelector('[data-cinema-link-hint]')) {
        grid.replaceChildren(el('p', { class: 'sp-cin-note', 'data-cinema-link-hint': '1', role: 'status' }, '按回车处理链接。'));
      }
    },
    onEscape: () => mode === 'bring' && bringFromSearch ? dismissBackLayer() : leaveSearch({ flush: true }),
  });

  function holdingSearchDraft() {
    return typeof document !== 'undefined' && document.activeElement === searchInput;
  }

  function clearPendingCommand() {
    pendingCommand = null;
    if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
      window.__hkCinemaPendingCmd = null;
    }
  }

  function flushPendingCommand() {
    const pending = pendingCommand;
    pendingCommand = null;
    if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
      window.__hkCinemaPendingCmd = null;
      if (pending) window.__hkCinemaFlushedCmd = pending;
    }
    if (pending) {
      queueMicrotask(() => { void command(pending.action, pending.args || {}); });
    }
  }

  /** 离开搜片名：flush 则补做她寄存的 open/play；说话栏 hush 传 flush:false（ref） */
  function leaveSearch({ flush = true } = {}) {
    cancelSearchInput();
    stopBringPoll();
    if (typeof document !== 'undefined' && document.activeElement === searchInput) searchInput.blur();
    if (flush) flushPendingCommand();
    else clearPendingCommand();
    if (mode === 'search' || mode === 'bring') backHome({ fromSearchLeave: true });
  }

  function stopBringPoll() {
    clearTimeout(bringPoll);
    bringPoll = 0;
  }

  function searchHead() {
    return el('header', { class: 'sp-cin-libhead' },
      backLink('放映厅', () => { searchInput.value = ''; leaveSearch({ flush: true }); }),
      el('h2', { class: 'sp-cin-libtitle' }, '搜索'), searchBox);
  }

  function emptyInLibrary(q) {
    return el('div', { class: 'sp-cin-empty' },
      el('p', { class: 'sp-cin-empty-title' }, `库里没有「${q}」`),
      el('p', { class: 'sp-cin-empty-note' }, '可继续找片源。转存后还需核实入库与播放。'),
      el('div', { class: 'sp-cin-acts' },
        el('button', { type: 'button', class: 'sp-cin-play', onclick: () => void openBring(q) },
          spIcon('download'), '去下载')));
  }

  async function runSearch() {
    const q = searchInput.value.trim();
    if (!q) { if (mode === 'search' || mode === 'bring') backHome(); return; }
    stopBringPoll();
    committedSearch = q;
    const seq = ++searchSeq;
    const stillCurrent = () => seq === searchSeq && mode === 'search' && q === searchInput.value.trim();
    const needShell = mode !== 'search' || !page.contains(grid) || !page.querySelector('.sp-cin-libhead');
    setMode('search');
    if (needShell) {
      page.replaceChildren(searchHead(), grid);
      searchInput.focus();
    }
    showPendingSearch('在找…');
    try {
      const r = await api(`/api/cinema/search?q=${encodeURIComponent(q)}`);
      if (!stillCurrent()) return;
      if (!r.items.length) {
        grid.replaceChildren(emptyInLibrary(q));
        return;
      }
      const more = el('p', { class: 'sp-cin-empty-foot' },
        el('button', { type: 'button', class: 'sp-cin-textbtn', onclick: () => void openBring(q) }, '没找到想看的？去下载'));
      grid.replaceChildren(...(r.related ? [el('p', { class: 'sp-cin-note', role: 'status' }, '没找到这个年份，以下是相近结果')] : []),
        ...r.items.map((it) => poster(it, { caption: true })), more);
      const first = r.items[0];
      if (first) setBackdrop(first.backdrop || first.poster, { poster: !first.backdrop });
    } catch (e) {
      if (stillCurrent()) {
        grid.replaceChildren(el('div', { class: 'sp-cin-empty' },
          el('p', { class: 'sp-cin-note', role: 'status' }, `搜不了：${e.message}`),
          el('button', { type: 'button', class: 'sp-cin-ghost', onclick: () => {
            if (!stillCurrent()) return;
            searchInput.focus({ preventScroll: true });
            void runSearch();
          } }, '重试搜索')));
      }
    }
  }

  function candidateRow(c, title) {
    const sp = c.specs || {};
    const badges = [
      ...(c.recommended ? ['推荐'] : []),
      ...(Array.isArray(sp.badges) ? sp.badges.slice(0, 4) : []),
    ];
    const meta = [c.kind, c.size, c.date, c.channel].filter(Boolean).join(' · ');
    return el('div', { class: `sp-cin-src${c.recommended ? ' is-rec' : ''}` },
      el('div', { class: 'sp-cin-src-main' },
        el('b', {}, c.title || title),
        badges.length ? el('div', { class: 'sp-cin-src-badges' }, ...badges.map((b, idx) => el('span', { class: `sp-cin-spec${c.recommended && idx === 0 ? ' is-rec' : ''}` }, b))) : null,
        meta ? el('small', {}, meta) : null,
        sp.compat_note ? el('small', { class: 'sp-cin-compat-note' }, sp.compat_note) : null),
      el('button', {
        type: 'button', class: c.recommended ? 'sp-cin-play is-compact' : 'sp-cin-ghost', disabled: bringBusy ? '' : null,
        onclick: () => void saveBring(title, Number(c.pick) || 1, c.title || title),
      }, '下这份'));
  }

  function jobLine(j, refresh) {
    const playBtn = (j.status === 'in_library' && j.emby_id) ? el('button', {
      type: 'button', class: 'sp-cin-ghost is-job-play',
      onclick: () => (j.emby_type === 'Series' ? void openDetail(j.emby_id) : play(j.emby_id)),
    }, spIcon('play'), j.emby_type === 'Series' ? '打开剧集' : j.episode ? `播放第 ${j.episode} 集` : '播放') : null;
    return el('div', { class: 'sp-cin-job is-row' },
      el('div', { class: 'sp-cin-job-main' },
        el('b', {}, j.title || ''),
        el('small', {}, [cinemaJobStatus(j, refresh), j.kind].filter(Boolean).join(' · '))),
      playBtn);
  }

  const ingestReceipts = new WeakMap();
  async function triggerFastIngest(btn, host) {
    if (ingestReceipts.get(host)?.pending) return;
    const retry = ingestReceipts.get(host)?.retry;
    const body = retry === 'refresh' ? { refresh_only: true } : retry ? { retry_id: retry } : { title: bringQ || '' };
    ingestReceipts.set(host, { pending: true });
    btn.disabled = true;
    btn.textContent = retry === 'refresh' ? '刷新中…' : '整理中…';
    try {
      const r = await api('/api/cinema/media/ingest', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      });
      ingestReceipts.set(host, r);
    } catch (e) {
      ingestReceipts.set(host, { message: `整理结果未核实 · ${e.message}` });
    }
    if (host.isConnected) await refreshBringJobs(host);
  }

  let bringFromSearch = false;

  async function openBring(q) {
    const rawTitle = (q || searchInput.value || '').trim();
    if (!rawTitle) return;
    const isLink = DIRECT_LINK_RE.test(rawTitle);
    bringFromSearch = mode === 'search' && !isLink && rawTitle === committedSearch;
    bringQ = isLink ? '' : rawTitle;
    stopBringPoll();
    const seq = ++bringSeq;
    setMode('bring');
    searchInput.value = isLink ? '' : rawTitle;
    const body = el('div', { class: 'sp-cin-bring' });
    page.replaceChildren(
      el('header', { class: 'sp-cin-libhead' },
        backLink(bringFromSearch ? '搜索' : '放映厅', dismissBackLayer),
        el('h2', { class: 'sp-cin-libtitle' }, '选源与入库'), searchBox),
      body);
    body.replaceChildren(el('p', { class: 'sp-cin-note' }, isLink ? '正在识别链接并投递…' : `正在找「${rawTitle}」的源…`));
    try {
      let r;
      let effTitle = rawTitle;
      if (isLink) {
        const res = await api('/api/cinema/media/resolve', {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ input: rawTitle }),
        });
        if (seq !== bringSeq || mode !== 'bring') return;
        if (!res.ok) {
          body.replaceChildren(el('p', { class: 'sp-cin-note' }, res.error || '链接识别失败'));
          return;
        }
        if (res.input_kind === 'direct_link') {
          const jobsHost = el('div', { class: 'sp-cin-jobs', 'aria-live': 'polite' });
          toast(`已投递${res.link_type || '资源'}至 115 云下载`, 'ok');
          body.replaceChildren(
            el('p', { class: 'sp-cin-empty-note' }, res.hint || '已投递到 115 云下载并唤醒后台快速整理。'),
            jobsHost);
          void refreshBringJobs(jobsHost, { once: true });
          scheduleBringPoll(jobsHost);
          return;
        }
        effTitle = res.title || '';
        bringQ = effTitle;
        if (effTitle) searchInput.value = effTitle;
        if (res.in_library && effTitle) {
          toast(`《${effTitle}》已在片库中`, 'ok');
          void runSearch();
          return;
        }
        r = res.sources_preview || (effTitle ? await api(`/api/cinema/media/sources?q=${encodeURIComponent(effTitle)}`) : { ok: true, candidates: [] });
      } else {
        r = await api(`/api/cinema/media/sources?q=${encodeURIComponent(rawTitle)}`);
      }
      if (seq !== bringSeq || mode !== 'bring') return;
      if (r.ok === false) {
        body.replaceChildren(el('p', { class: 'sp-cin-note' }, r.error || '找不到源'));
        return;
      }
      const list = el('div', { class: 'sp-cin-srcs' });
      const jobsHost = el('div', { class: 'sp-cin-jobs', 'aria-live': 'polite' });
      if (!(r.candidates || []).length) {
        list.append(el('p', { class: 'sp-cin-note' }, '暂未搜到合适片源'));
      } else {
        list.append(...r.candidates.map((c) => candidateRow(c, effTitle)));
      }
      body.replaceChildren(
        el('p', { class: 'sp-cin-empty-note' }, r.tradeoff_hint || r.hint || '默认排首的是综合画质、中字与直放最稳的源。'),
        list, jobsHost);
      void refreshBringJobs(jobsHost, { once: true });
      scheduleBringPoll(jobsHost);
    } catch (e) {
      if (seq === bringSeq && mode === 'bring') {
        body.replaceChildren(el('p', { class: 'sp-cin-note' }, `找源失败：${e.message}`));
      }
    }
  }

  function scheduleBringPoll(host) {
    stopBringPoll();
    bringPoll = setTimeout(() => {
      if (mode !== 'bring' || !host.isConnected) return;
      void refreshBringJobs(host).finally(() => { if (host.isConnected && live && mode === 'bring') scheduleBringPoll(host); });
    }, 8000);
  }

  let jobRead = 0;
  async function refreshBringJobs(host, { once = false } = {}) {
    if (!host?.isConnected) return;
    const read = ++jobRead, sources = host.closest('.sp-cin-bring')?.querySelector('.sp-cin-srcs');
    try {
      const r = await api(`/api/cinema/media/jobs?refresh=${once ? '0' : '1'}&limit=8`);
      if (!host.isConnected || read !== jobRead) return;
      if (r.ok === false || !Array.isArray(r.jobs)) throw new Error('近期记录不可用');
      const jobs = r.jobs, offline = r.offline_tasks || [];
      const kids = [];
      if (jobs.length) {
        const hasPending = jobs.some((j) => j.status === 'submitted' || j.status === 'offline') || offline.length > 0;
        const receipt = ingestReceipts.get(host);
        const label = receipt?.retry === 'refresh' ? '重试刷新' : receipt?.retry ? '重试失败步骤' : '立即整理入库';
        const ingestBtn = (hasPending || receipt?.retry) && !r.refresh?.error ? el('button', {
          type: 'button', class: 'sp-cin-textbtn sp-cin-ingest-btn',
          disabled: Boolean(receipt?.pending), onclick: (e) => void triggerFastIngest(e.currentTarget, host),
        }, receipt?.pending ? '整理中…' : label) : null;
        kids.push(el('div', { class: 'sp-cin-jobs-head' }, el('p', { class: 'sp-cin-jobs-label' }, '最近记录 · 不限片名'), ingestBtn));
        if (receipt?.message && (hasPending || receipt.retry || receipt.state === 'failed')) {
          kids.push(el('p', { role: 'status', class: 'sp-cin-note' }, receipt.message));
        }
        kids.push(...jobs.map(j => jobLine(j, r.refresh)));
      }
      if (offline.length) {
        kids.push(el('p', { class: 'sp-cin-jobs-label' }, '115 离线'));
        kids.push(...offline.slice(0, 4).map((t) => el('div', { class: 'sp-cin-job' },
          el('b', {}, t.name || ''),
          el('small', {}, [t.status, t.percent != null ? `${t.percent}%` : '', t.size].filter(Boolean).join(' · ')))));
      }
      if (r.offline_error) kids.push(el('p', { class: 'sp-cin-note' }, `离线队列读不到：${r.offline_error}`));
      host.replaceChildren(...kids);
      if (sources) sources.inert = false;
    } catch (e) {
      if (!host.isConnected || read !== jobRead) return;
      if (sources) sources.inert = true;
      const denied = [401, 403].includes(e.status);
      const target = denied ? host.closest('.sp-cin-bring') || host : host;
      target.replaceChildren(el('p', { class: 'sp-cin-note' }, denied ? '当前无法查看任务记录。' : '近期记录未能刷新，入库情况未核实。'));
    }
  }

  async function saveBring(title, pick, label) {
    if (bringBusy) return;
    bringBusy = true;
    page.querySelectorAll('.sp-cin-src button').forEach((b) => { b.disabled = true; });
    try {
      const r = await api('/api/cinema/media/save', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title, pick }),
      });
      toast(r.ok ? `「${label || title}」${cinemaJobStatus(r)}` : (r.error || r.message || '提交失败'), r.ok ? 'ok' : 'error');
      const host = page.querySelector('.sp-cin-jobs');
      if (host) void refreshBringJobs(host, { once: true });
    } catch (e) {
      toast(`提交失败：${e.message}`, 'error');
    } finally {
      bringBusy = false;
      page.querySelectorAll('.sp-cin-src button').forEach((b) => { b.disabled = false; });
    }
  }

  function backHome({ fromSearchLeave = false } = {}) {
    stopBringPoll();
    bringQ = '';
    // 从搜/下页回到首页且不是 leaveSearch 已处理时：也带上她寄存的操纵（ref）
    if (!fromSearchLeave && (mode === 'search' || mode === 'bring')) {
      flushPendingCommand();
    }
    homeReader.ensure();
    onPresenceChange({ label: '放映厅' });
  }

  // —— 一部剧 / 一部电影：背景就是它，下面剧集带剧照横排 ——
  async function openDetail(id, { keep = false } = {}) {
    if (keep && (mode !== 'detail' || detail?.id !== id || seasonRequest)) return;
    const request = ++detailRequest;
    const selection = detailSelection;
    const current = () => mode === 'detail' && request === detailRequest;
    const canPublish = () => current() && (!keep || selection === detailSelection);
    const showReadError = (error) => {
      detail = null;
      seasonRequest = null;
      setBackdrop('');
      onPresenceChange({ label: '放映厅' });
      page.replaceChildren(backLink('返回', () => closeDetail()), cinemaDetailError(error, () => openDetail(id)));
    };
    const accessLost = (error) => error.status === 401 || error.status === 403;
    // 他自己点详情：丢掉她寄存的操纵（ref）
    if (!keep) {
      clearPendingCommand();
      cancelSearchInput(); // 详情是更新的导航意图，不让旧搜索防抖抢回页面。
      if (mode === 'home') homeScroll = scroller.scrollTop;
      prevMode = mode === 'detail' ? prevMode : mode;
      seasonRequest = null;
      detail = null;
      setMode('detail');
      page.replaceChildren(backLink('返回', () => closeDetail()), el('p', { class: 'sp-cin-note sp-cin-loading' }, '正在读…'));
    }
    let loaded;
    try {
      loaded = await readCinemaDetail(id, { keep, prevSeason: detailSeason, prevVersion: detailVersion }, canPublish);
    } catch (e) {
      if (current() && (!keep || accessLost(e))) showReadError(e);
      return;
    }
    if (!loaded || !canPublish()) return;
    const { item: d, selection: kept } = loaded;
    const top = keep ? scroller.scrollTop : 0;
    progress.apply(d);
    progress.apply(d.next);
    d.episodes?.forEach(progress.apply);
    detail = d;
    detailSeason = kept.detailSeason;
    detailVersion = kept.detailVersion;
    setBackdrop(d.backdrop || d.poster, { poster: !d.backdrop });
    renderDetail({ preserveScroll: keep });
    scroller.scrollTop = top;
    onPresenceChange({ label: d.name });
  }

  function closeDetail() {
    if (mode !== 'detail') return false;
    detail = null;
    if (prevMode === 'home' && home?.connected) {
      // 回到海报墙：墙还是原来那面，停在点进去之前滚到的位置
      setMode('home');
      renderCats();
      page.replaceChildren(hero, catsNode, wallHost);
      const keep = focus;
      if (shelfId === CONTINUE || shelfId === SCHEDULE) renderWall();
      if (keep) setFocus(keep);      // 背景从详情那部换回点进去之前的那部
      scroller.scrollTop = homeScroll;
      syncDeep();
      onPresenceChange({ label: lib.name && shelfId !== CONTINUE ? `放映厅 · ${lib.name}` : '放映厅' });
    } else if (prevMode === 'search' || prevMode === 'bring') {
      setMode('search');
      page.replaceChildren(searchHead(), grid);
      searchInput.focus({ preventScroll: true });
      if (searchInput.value.trim()) void runSearch();
    } else {
      backHome();
    }
    return true;
  }

  function renderDetail({ preserveScroll = false } = {}) {
    const d = detail;
    const count = d.type === 'Series' && d.child_count ? `${d.child_count} 季` : '';
    const meta = [d.year, displayScore(d), ...(d.genres || []).slice(0, 3),
      d.runtime ? `${Math.round(d.runtime / 60)} 分钟` : '', count].filter(Boolean).join(' · ');
    const acts = el('div', { class: 'sp-cin-acts' });
    if (d.type === 'Series') {
      const nxt = d.next;
      if (nxt) acts.append(el('button', { type: 'button', class: 'sp-cin-play', onclick: () => play(nxt.id) }, spIcon('play'),
        `${nxt.progress?.position ? '继续' : '播放'} ${epShort(nxt)}`));
      else if (d.episodes?.[0]) acts.append(el('button', { type: 'button', class: 'sp-cin-play', onclick: () => play(d.episodes[0].id) }, spIcon('play'), '从第一集看'));
      if (nxt && d.episodes?.[0] && d.episodes[0].id !== nxt.id) acts.append(el('button', { type: 'button', class: 'sp-cin-ghost', onclick: () => play(d.episodes[0].id) }, '从头看'));
    } else {
      const playOpts = () => (detailVersion ? { sourceId: detailVersion } : {});
      acts.append(el('button', { type: 'button', class: 'sp-cin-play', onclick: () => play(d.id, playOpts()) }, spIcon('play'),
        d.progress?.position && !d.progress.played ? `继续 ${fmtTime(d.progress.position)}` : '播放'));
      if (d.progress?.position && !d.progress.played) acts.append(el('button', { type: 'button', class: 'sp-cin-ghost', onclick: () => play(d.id, { ...playOpts(), fromStart: true }) }, '从头放'));
      if (Array.isArray(d.versions) && d.versions.length > 1) {
        const verSel = el('select', { class: 'sp-cin-ver', 'data-cin-choice': 'source', 'aria-label': '切换片源版本' }, ...d.versions.map((v) => el('option', { value: v.id }, v.label)));
        verSel.value = detailVersion || d.versions[0].id;
        const selectVersion = (value) => {
          detailSelection += 1;
          detailVersion = value;
          renderDetail({ preserveScroll: true });
        };
        verSel.addEventListener('change', () => selectVersion(verSel.value));
        acts.append(verSel);
        const verReset = buildDetailVersionReset(d.versions, detailVersion, selectVersion);
        if (verReset) acts.append(verReset);
      }
      if (!hasNative() && d.playable === false) acts.append(el('span', { class: 'sp-cin-aside' }, `${d.why}，会交给 IINA`));
      else if (!hasNative() && d.image_subs_only) acts.append(el('span', { class: 'sp-cin-aside' }, '字幕是图片字幕，浏览器里显示不了'));
    }
    // 自己标看过 / 没看过（整部剧标的话每一集一起标），不用回 Emby 或 Infuse 去标
    const watched = Boolean(d.progress?.played);
    acts.append(el('button', { type: 'button', class: 'sp-cin-ghost', onclick: () => markPlayed(d, !watched, () => openDetail(d.id, { keep: true })) },
      d.type === 'Series' ? (watched ? '整部标成没看过' : '整部标成看过') : (watched ? '标成没看过' : '标成看过')));
    const specs = d.versions?.find(v => v.id === detailVersion)?.specs || d.specs;
    const subHint = specs?.subs?.length ? `字幕 ${specs.subs.join('/')}` : d.type === 'Series' ? '' :
      (specs?.video ? '未发现字幕 · 播放时可在线查找' : '字幕待检测');
    const specBadges = [...(specs?.badges || []), subHint].filter(Boolean);
    const parts = [
      backLink(prevMode === 'search' ? '搜索' : (prevMode === 'home' && lib.name ? lib.name : '放映厅'), () => closeDetail()),
      el('section', { class: 'sp-cin-hero is-detail' },
        d.logo ? el('img', { class: 'sp-cin-logo', src: d.logo, alt: d.name }) : el('h2', { class: 'sp-cin-title' }, d.name),
        d.original && d.original !== d.name ? el('p', { class: 'sp-cin-orig' }, d.original) : null,
        meta ? el('p', { class: 'sp-cin-kicker is-meta num' }, meta) : null,
        specBadges.length ? el('div', { class: 'sp-cin-specs' }, ...specBadges.map((b) => el('span', { class: 'sp-cin-spec' }, b))) : null,
        d.overview ? el('p', { class: 'sp-cin-ov is-long' }, d.overview) : null,
        acts,
        cinemaMatchPreview(d, detailVersion, onAskNijika),
        d.people?.length ? el('p', { class: 'sp-cin-people' }, d.people.join('、')) : null),
    ];
    if (d.type === 'Series') {
      const seasonTabs = (d.seasons || []).map((s) => el('button', {
        type: 'button', role: 'tab', class: `sp-cin-cat${detailSeason === s.id ? ' is-active' : ''}`, 'aria-selected': String(detailSeason === s.id),
        'data-cin-choice': `season:${s.id}`, onclick: () => pickSeason(s.id),
      }, s.name));
      const resetSeason = buildDetailSeasonReset(d, detailSeason, pickSeason);
      if (resetSeason) seasonTabs.push(resetSeason);
      parts.push(el('section', { class: 'sp-cin-rows is-detail' },
        (d.seasons || []).length > 1 || (d.seasons || [])[0]
          ? el('div', { class: 'sp-cin-cats', role: 'tablist', 'aria-label': '季' }, seasonTabs) : null,
        buildEpisodeScoreStrip(el, d.episodes || [], page),
        el('div', { class: 'sp-cin-grid is-stills' }, (d.episodes || []).map(episodeCard))));
    }
    paintCinemaDetail(page, parts);
    // 集数多的时候把下一集（或正在看的）滚到眼前；原地保活刷新时不抢走用户刚才停的位置
    if (!preserveScroll) {
      const cur = page.querySelector('.sp-cin-ep.is-next');
      if (cur) requestAnimationFrame(() => cur.scrollIntoView({ block: 'nearest' }));
    }
  }

  async function pickSeason(id) {
    const target = detail;
    if (!target || mode !== 'detail') return;
    detailSelection += 1;
    if (detailSeason === id) { seasonRequest = null; return; }
    const request = Symbol();
    seasonRequest = request;
    const current = () => mode === 'detail' && detail === target && seasonRequest === request;
    try {
      const r = await api(`/api/cinema/episodes/${encodeURIComponent(target.id)}/${encodeURIComponent(id)}`);
      if (!current()) return;
      detailSeason = id;
      target.episodes = r.episodes;
      renderDetail({ preserveScroll: true });
    } catch (e) {
      if (current()) toast(`这一季读不到：${e.message}`, 'warn');
    } finally {
      if (seasonRequest === request) seasonRequest = null;
    }
  }

  function episodeCard(ep) {
    const p = ep.progress || {};
    const isNext = detail?.next?.id === ep.id;
    const epMenu = () => [
      [p.played ? '这一集标成没看过' : '这一集标成看过', () => markPlayed(ep, !p.played, () => detail && openDetail(detail.id, { keep: true }))],
      ['从头播放这一集', () => play(ep.id, { fromStart: true })],
    ];
    const scoreTag = episodeScoreBadge(el, ep);
    const metaText = [ep.runtime ? `${Math.round(ep.runtime / 60)} 分钟` : '', p.played ? '看过了' : remainText(p), !hasNative() && ep.playable === false ? ep.why : ''].filter(Boolean).join(' · ');
    const btn = el('button', { type: 'button', class: `sp-cin-ep${p.played ? ' is-played' : ''}${isNext ? ' is-next' : ''}`, 'data-ep-id': String(ep.id), onclick: () => play(ep.id) },
      el('span', { class: 'sp-cin-still-art' }, img(ep.still, 'sp-cin-img'), p.played ? null : bar(p.percent), p.played ? el('span', { class: 'sp-cin-badge is-done', title: '看过了' }, spIcon('check')) : null),
      el('span', { class: 'sp-cin-cap' }, el('b', {}, `${Number.isInteger(ep.episode) ? `${ep.episode}. ` : ''}${ep.name}`), el('small', { class: 'num sp-cin-ep-sub' }, scoreTag, scoreTag && metaText ? ' · ' : '', metaText)));
    btn.addEventListener('contextmenu', (e) => { e.preventDefault(); openCardMenu(e.clientX, e.clientY, epMenu(), btn); });
    longPress(btn, (x, y) => openCardMenu(x, y, epMenu(), btn));
    const moreBtn = el('button', {
      type: 'button', class: 'sp-cin-more-btn', 'aria-label': `「${ep.name}」的更多操作`, title: '更多', 'aria-haspopup': 'menu', 'aria-expanded': 'false',
      onclick: (e) => { e.stopPropagation(); const r = e.currentTarget.getBoundingClientRect(); openCardMenu(r.right - 180, r.bottom + 6, epMenu(), e.currentTarget); },
    }, spIcon('more'));
    return el('div', { class: 'sp-cin-still-wrap' }, btn, moreBtn);
  }

  function play(id, opts = {}) {
    // 他自己点播放：丢掉她寄存的操纵（ref）
    clearPendingCommand();
    void player.open(id, opts);
  }

  // —— 键：播放器开着时交给播放器 ——
  function key(e) {
    if (!live) return false;
    if (player.isOpen()) return player.key(e);
    return false;
  }

  /** 外壳的「后退」键：先关播放器，再关详情，再从「全部」「搜索」「去下载」回到首页。关掉了返回 true。 */
  function dismissBackLayer() {
    if (cardMenuOpen()) { closeCardMenu(true); return true; }
    if (player.isOpen()) {
      if (player.dismissOverlay?.()) return true;
      player.close();
      return true;
    }
    if (mode === 'detail') return closeDetail();
    if (mode === 'bring') {
      stopBringPoll();
      if (!bringFromSearch) {
        bringQ = '';
        searchInput.value = '';
        backHome();
        return true;
      }
      setMode('search');
      searchInput.value = committedSearch;
      page.replaceChildren(searchHead(), grid);
      searchInput.focus({ preventScroll: true });
      if (searchInput.value.trim()) void runSearch();
      else backHome();
      return true;
    }
    if (mode === 'search') { searchInput.value = ''; backHome(); return true; }
    return false;
  }

  function snapshot() {
    const st = player.state?.() || {};
    return {
      revision,
      surface: 'cinema',
      playing: player.isOpen(),
      paused: Boolean(st.paused),
      item_id: st.id || '',
      title: st.title || '',
      position: st.position || 0,
      duration: st.duration || 0,
    };
  }

  async function command(action, args = {}, opts = {}) {
    const expected = opts.expectedRevision;
    if (expected != null && expected !== revision) {
      return { ok: false, reason: 'superseded', state: snapshot() };
    }
    try {
      // 搜片名正打字：她 open/play 先寄存，别抢焦点冲掉正在打的字（ref）
      if (holdingSearchDraft() && (action === 'open' || action === 'play')) {
        pendingCommand = { action, args };
        if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
          window.__hkCinemaPendingCmd = pendingCommand;
        }
        return { ok: true, deferred: true, state: snapshot() };
      }
      if (action === 'open' || action === 'play') {
        const id = String(args.item_id || args.id || '').trim();
        if (!id) return { ok: false, reason: '要说放哪一集', state: snapshot() };
        await player.open(id);
        return { ok: true, state: snapshot() };
      }
      if (!player.isOpen() && action !== 'close') {
        return { ok: false, reason: '放映厅没在放片子', state: snapshot() };
      }
      if (action === 'pause') player.pause();
      else if (action === 'resume') player.resume();
      else if (action === 'toggle') player.toggle();
      else if (action === 'seek') {
        const sec = Number(args.seconds ?? args.position);
        if (!Number.isFinite(sec)) return { ok: false, reason: '进度无效', state: snapshot() };
        player.seek(sec);
      } else if (action === 'next') player.next();
      else if (action === 'cycle_sub') player.cycleSub();
      else if (action === 'cycle_audio') player.cycleAudio();
      else if (action === 'close') player.close();
      else return { ok: false, reason: `放映厅不支持 ${action}`, state: snapshot() };
      return { ok: true, state: snapshot() };
    } catch (err) {
      return { ok: false, reason: err?.message || '执行失败', state: snapshot() };
    }
  }

  function openTarget(extra = {}) {
    if (!extra || typeof extra !== 'object') return false;
    const playId = String(extra.play || '').trim();
    const itemId = String(extra.item || '').trim();
    const bringTitle = String(extra.bring || '').trim();
    const query = String(extra.q || '').trim();
    if (playId) {
      play(playId);
      return true;
    }
    if (itemId) {
      if (player.isOpen()) player.close();
      void openDetail(itemId);
      return true;
    }
    if (bringTitle) {
      if (player.isOpen()) player.close();
      void openBring(bringTitle);
      return true;
    }
    if (query) {
      if (player.isOpen()) player.close();
      searchInput.value = query;
      void runSearch();
      return true;
    }
    return false;
  }

  return {
    root,
    snapshot,
    command,
    openTarget,
    invalidate() { bump(); },
    reveal() {
      live = true;
      if (!home && mode === 'home') homeReader.ensure();
      try {
        const h = String(location.hash || '');
        const qIdx = h.indexOf('?');
        if (qIdx >= 0 && h.slice(0, qIdx).endsWith('/cinema')) {
          const qp = new URLSearchParams(h.slice(qIdx + 1));
          const handled = openTarget({
            play: qp.get('play') || '',
            item: qp.get('item') || '',
            bring: qp.get('bring') || '',
            q: qp.get('q') || '',
          });
          if (handled) {
            history.replaceState(history.state, '', '#/space/cinema');
          }
        }
      } catch { /* ignore */ }
      onPresenceChange({ label: detail ? detail.name : '放映厅' });
    },
    conceal() { live = false; closeCardMenu(); if (player.isOpen()) player.close(); stopBringPoll(); clearPendingCommand(); },
    getTalkContext() {
      const playing = player.isOpen() ? player.state() : null;
      const ttl = playing?.title || detail?.name || '';
      if (ttl) {
        return {
          area: '放映厅',
          title: ttl,
          context: `当前在放映厅查看或播放「${ttl}」`,
          scope: { area: 'cinema', object: String(playing?.id || detail?.id || ttl) },
        };
      }
      return { area: '放映厅', title: '放映厅', scope: { area: 'cinema', object: '' } };
    },
    key,
    /** 按 /（本页速查）：和听歌搜歌、看图搜图一样，落到搜片名的框（docs/ux-ledger.md U07） */
    focusSearch(query = '') {
      if (player.isOpen()) player.close();
      if (mode !== 'home' && mode !== 'search') backHome();
      const q = String(query || '').trim();
      if (q) {
        searchInput.value = q;
        searchInput.dispatchEvent(new Event('input', { bubbles: true }));
      }
      if (!page.contains(searchInput) && !root.contains(searchInput)) return Boolean(q);
      try { searchBox.scrollIntoView({ block: 'center', behavior: reduceMotion() ? 'auto' : 'smooth' }); } catch { /* ignore */ }
      searchInput.focus({ preventScroll: true });
      return true;
    },
    hasBackLayer: () => cardMenuOpen() || player.isOpen() || mode !== 'home',
    dismissBackLayer,
    isPlaying: () => player.isOpen(),
    pause: () => { if (player.isOpen()) player.pause(); },
    /** 唤起说话栏时先关掉播放器（ref）；搜框有焦点时只丢掉 pending 不关搜框（ref，说话栏应被挡住） */
    hushForConverse() {
      let did = false;
      if (holdingSearchDraft()) {
        if (pendingCommand) { clearPendingCommand(); did = true; }
      } else if (pendingCommand) {
        leaveSearch({ flush: false });
        did = true;
      }
      if (player.isOpen()) {
        player.close();
        did = true;
      }
      return did;
    },
    dispose() { window.removeEventListener('online', progress.retry); stopBringPoll(); clearPendingCommand(); disposeLibraryPagination(); player.dispose(); },
  };
}

// —————————————— 播放器 ——————————————

function readStoredNum(key, min, max, fallback) {
  try {
    const raw = localStorage.getItem(key);
    if (raw === null || raw === '') return fallback;
    const v = Number(raw);
    return Number.isFinite(v) && v >= min && v <= max ? v : fallback;
  } catch {
    return fallback;
  }
}

function coalesceDanmaku(rawItems) {
  if (!Array.isArray(rawItems) || !rawItems.length) return [];
  const sorted = [...rawItems].sort((a, b) => (Number(a.t) || 0) - (Number(b.t) || 0));
  const out = [];
  const recent = new Map();
  for (const it of sorted) {
    const text = String(it.s ?? it.text ?? '').trim();
    if (!text) continue;
    const t = Number(it.t) || 0;
    const prevIdx = recent.get(text);
    if (prevIdx !== undefined && t - out[prevIdx].t <= 3.0) {
      out[prevIdx].n += 1;
      continue;
    }
    recent.set(text, out.length);
    out.push({ t, m: Number(it.m ?? it.mode ?? 1), c: it.c ?? it.color ?? '#ffffff', s: text, n: 1 });
  }
  return out;
}

function createPlayer({ progress, onClose, onStart, onControl = () => {}, onAskNijika = null }) {
  let info = null, open = false, idleTimer = 0, lastSaved = 0, nextTimer = 0, seq = 0;
  let watchId = '', watched = 0, lastT = 0, scrubbing = false, isWaiting = false;
  let sessionFinished = false, lastFinishedWatch = '';
  let nativeSession = 0, retrySwitch = null, switchingDV = false;
  let nativeMode = false, nat = { pos: 0, dur: 0, paused: false };
  let showRemain = true, speed = 1.0, aspectFill = false, subScale = 1.0, subOffset = 0, secSubIndex = -1;
  const pendingSubOffsets = new Map();
  let subOffsetWriteTail = Promise.resolve();
  let holdTimer = 0, holdActive = false, holdFired = false, speedBeforeHold = 1.0;
  let pointerInChrome = false;
  let dmEnabled = false, dmLoadedId = '', dmLoadingId = '', dmItems = [], dmTotalCount = 0, dmCursor = 0;
  let dmMatched = '', dmEpTitle = '', dmSourceKey = '', dmLastError = '', dmCandidates = [];
  let dmSearchDraft = null, dmSearchSeq = 0, dmRepaintAfterIme = false;
  let dmOpacity = 0.82, dmArea = 0.50, dmFontScale = 1.0, dmOffset = 0, dmHideFixed = false, dmLaneFreeAt = [], dmLastT = -1;
  let autoSkipIntro = false, introSkippedThisEp = false, outroShownThisEp = false, outroDismissedThisEp = false;
  let activeTab = 'picture', subSearchLang = 'chi', subSearchItems = [], subSearchHint = '', subSearching = false, subSearchError = '', subSearchSeq = 0;
  const curPos = () => (nativeMode ? nat.pos : video.currentTime) || 0;
  const curDur = () => (nativeMode ? nat.dur : video.duration) || info?.duration || 0;

  const video = el('video', { class: 'sp-cin-video', playsinline: true, preload: 'auto' });
  const sound = createCinemaSoundHandoff({ music: musicPlayer, pauseFilm: () => video.pause() });
  video.volume = readStoredNum('hk.cinema.vol', 0, 1, 1.0);
  subScale = readStoredNum('hk.cinema.subScale', 0.7, 1.6, 1.0);
  dmOpacity = readStoredNum('hk.cinema.dmOpacity', 0.3, 1.0, 0.82);
  dmArea = readStoredNum('hk.cinema.dmArea', 0.25, 0.85, 0.50);
  dmFontScale = readStoredNum('hk.cinema.dmFontScale', 0.75, 1.4, 1.0);
  try {
    dmHideFixed = localStorage.getItem('hk.cinema.dmHideFixed') === '1';
    autoSkipIntro = localStorage.getItem('hk.cinema.autoSkipIntro') === '1';
  } catch { /* ignore */ }

  const seriesTitle = el('p', { class: 'sp-cin-pseries', hidden: true });
  const title = el('p', { class: 'sp-cin-ptitle' });
  const epDrawerBtn = el('button', { type: 'button', class: 'sp-cin-pbtn', hidden: true, 'aria-label': '选集', title: '选集（E）', onclick: () => openInspector('episodes') }, spIcon('list'));
  const inspectorBtn = el('button', { type: 'button', class: 'sp-cin-pbtn', 'aria-label': '播放设置', title: '字幕 / 弹幕 / 画面设置', onclick: () => openInspector(activeTab || 'picture') }, spIcon('sliders'));
  const top = el('div', { class: 'sp-cin-ptop' },
    el('button', { type: 'button', class: 'sp-cin-pbtn', 'aria-label': '返回', title: '返回（Esc）', onclick: () => close() }, spIcon('back')),
    el('div', { class: 'sp-cin-ptitle-wrap' }, seriesTitle, title),
    el('span', { class: 'sp-cin-pspacer' }),
    epDrawerBtn,
    inspectorBtn);

  const elapsedSpan = el('span', { class: 'sp-cin-pelapsed num' }, '0:00');
  const timeBtn = el('button', {
    type: 'button', class: 'sp-cin-ptimes num', title: '点击切换剩余时间与预计结束时刻',
    onclick: () => { showRemain = !showRemain; paint(); poke(); },
  }, '0:00');
  const buffered = el('i', { class: 'is-buffered' });
  const introSeg = el('i', { class: 'is-intro', hidden: true });
  const played = el('i', { class: 'is-played' });
  const ticksHost = el('span', { class: 'sp-cin-ticks', 'aria-hidden': 'true' });
  const seekTip = el('span', { class: 'sp-cin-seektip num', hidden: true });
  const seek = el('input', { type: 'range', min: '0', max: '10000', step: '1', value: '0', class: 'sp-cin-seek', 'aria-label': '进度' });
  const track = el('div', { class: 'sp-cin-track' }, buffered, introSeg, played, ticksHost, seekTip, seek);

  const muteBtn = el('button', { type: 'button', class: 'sp-cin-pbtn sp-cin-pbtn-sm', 'aria-label': '静音', title: '静音（M）', onclick: () => toggleMute() }, spIcon('volume'));
  const volRange = el('input', {
    type: 'range', min: '0', max: '100', step: '1', value: String(Math.round(video.volume * 100)),
    class: 'sp-cin-vol', 'aria-label': '音量',
  });
  const speedBtn = el('button', { type: 'button', class: 'sp-cin-ppill num', title: '倍速（[ / ]，点击展开设置）', onclick: () => openInspector('picture') }, '1×');

  const prevBtn = el('button', { type: 'button', class: 'sp-cin-pbtn', 'aria-label': '上一集', title: '上一集（P）', hidden: true, onclick: () => playPrev() }, spIcon('prev'));
  const rewindBtn = el('button', { type: 'button', class: 'sp-cin-pbtn', 'aria-label': '退 10 秒', title: '快退 10 秒（←）', onclick: () => jump(-10) }, spIcon('rewind'));
  const playBtn = el('button', { type: 'button', class: 'sp-cin-pplay', 'aria-label': '播放', title: '播放 / 暂停（空格）', onclick: () => toggle() }, spIcon('play'));
  const forwardBtn = el('button', { type: 'button', class: 'sp-cin-pbtn', 'aria-label': '进 10 秒', title: '快进 10 秒（→，长按 2×）', onclick: () => jump(10) }, spIcon('forward'));
  const nextBtn = el('button', { type: 'button', class: 'sp-cin-pbtn', 'aria-label': '下一集', title: '下一集（N）', hidden: true, onclick: () => playNext() }, spIcon('next'));

  const askBtn = el('button', { type: 'button', class: 'sp-cin-pbtn', 'aria-label': '问小夏当前台词', title: '问小夏当前这句台词（⇧D）', onclick: () => askNijikaCurrentLine() }, spIcon('sparkles'));
  const subsBtn = el('button', { type: 'button', class: 'sp-cin-pbtn', 'aria-label': '字幕设置', title: '字幕与双语设置（C 切换）', onclick: () => openInspector('subtitles') }, spIcon('captions'));
  const danmakuBtn = el('button', { type: 'button', class: 'sp-cin-ppill', title: '开关弹幕（D），右键切换弹幕源', onclick: () => toggleDanmaku() }, '弹');
  danmakuBtn.addEventListener('contextmenu', (e) => { e.preventDefault(); openInspector('danmaku'); });
  const pipBtn = el('button', { type: 'button', class: 'sp-cin-pbtn', 'aria-label': '画中画', title: '画中画', onclick: () => pip() }, spIcon('pip'));
  const fullBtn = el('button', { type: 'button', class: 'sp-cin-pbtn', 'aria-label': '全屏', title: '全屏（F）', onclick: () => fullscreen() }, spIcon('expand'));

  const bottom = el('div', { class: 'sp-cin-pbottom' },
    el('div', { class: 'sp-cin-trow' }, elapsedSpan, track, timeBtn),
    el('div', { class: 'sp-cin-prow' },
      el('div', { class: 'sp-cin-pleft' }, el('span', { class: 'sp-cin-pvol' }, muteBtn, volRange), speedBtn),
      el('div', { class: 'sp-cin-pcenter' }, prevBtn, rewindBtn, playBtn, forwardBtn, nextBtn),
      el('div', { class: 'sp-cin-pright' }, askBtn, subsBtn, danmakuBtn, pipBtn, fullBtn)));

  const dmLayer = el('div', { class: 'sp-cin-dm-layer', hidden: true, 'aria-hidden': 'true' });
  dmLayer.style.opacity = String(dmOpacity);
  dmLayer.style.setProperty('--cin-dm-scale', String(dmFontScale));
  const secSubOverlay = el('div', { class: 'sp-cin-secsub', hidden: true });
  const centerPulse = el('div', { class: 'sp-cin-pulse', 'aria-hidden': 'true' });
  const skipFloatBtn = el('button', { type: 'button', class: 'sp-cin-skipfloat', hidden: true, onclick: () => skipIntro() }, '跳过片头');
  const nextCard = el('div', { class: 'sp-cin-nextcard', hidden: true });
  const hud = el('div', { class: 'sp-cin-hud', hidden: true, 'aria-live': 'polite' });
  const holdPill = el('div', { class: 'sp-cin-hold', hidden: true }, '2.0× 倍速播放');
  const statsHud = el('pre', { class: 'sp-cin-stats num', hidden: true });
  const inspector = el('aside', { class: 'sp-cin-drawer', hidden: true, 'aria-label': '播放设置面板' });
  const notice = el('div', { class: 'sp-cin-notice', hidden: true, 'aria-live': 'polite' });
  const panel = el('div', { class: 'sp-cin-panel', hidden: true });
  const backdrop = el('img', { class: 'sp-cin-pbackdrop', alt: '', hidden: true });
  const root = el('div', { class: 'sp-cin-player', hidden: true, role: 'dialog', 'aria-modal': 'true', 'aria-label': '播放器' },
    backdrop, video, dmLayer, secSubOverlay, top, bottom, centerPulse, skipFloatBtn, nextCard, hud, holdPill, statsHud, inspector, notice, panel);

  const hasOverlayOpen = () => !inspector.hidden;

  function pulseCenter(iconName, caption = '') {
    centerPulse.replaceChildren(spIcon(iconName), caption ? el('small', { class: 'num' }, caption) : '');
    centerPulse.classList.add('is-on');
    clearTimeout(pulseCenter.t);
    pulseCenter.t = setTimeout(() => centerPulse.classList.remove('is-on'), 520);
  }

  function showHud(text, ms = 1400) {
    hud.textContent = text;
    hud.hidden = false;
    clearTimeout(showHud.t);
    if (ms) showHud.t = setTimeout(() => { hud.hidden = true; }, ms);
  }

  for (const barEl of [top, bottom, inspector]) {
    barEl.addEventListener('pointerenter', () => { pointerInChrome = true; poke(); });
    barEl.addEventListener('pointerleave', () => { pointerInChrome = false; poke(); });
  }

  function poke() {
    root.classList.remove('is-idle');
    clearTimeout(idleTimer);
    if (!video.paused && !pointerInChrome && !hasOverlayOpen() && !scrubbing) {
      idleTimer = setTimeout(() => root.classList.add('is-idle'), IDLE_MS);
    }
  }
  let hidAt = null;
  root.addEventListener('pointermove', (e) => {
    if (hidAt && Math.hypot(e.clientX - hidAt.x, e.clientY - hidAt.y) <= 6) return;
    hidAt = null;
    poke();
  });
  root.addEventListener('pointerdown', (e) => { if (e.target !== video) poke(); });
  video.addEventListener('click', () => {
    if (!inspector.hidden) { closeInspector(); return; }
    if (root.classList.contains('is-idle')) { poke(); return; }
    clearTimeout(idleTimer);
    root.classList.add('is-idle');
  });
  video.addEventListener('pointerdown', (e) => { if (!root.classList.contains('is-idle')) hidAt = { x: e.clientX, y: e.clientY }; });
  video.addEventListener('dblclick', () => fullscreen());

  function chapterAt(sec) {
    const chs = info?.chapters || [];
    let name = '';
    for (const c of chs) if (c.start <= sec + 0.5) name = c.name || '';
    return name;
  }
  track.addEventListener('pointermove', (e) => {
    const d = curDur();
    if (!d) { seekTip.hidden = true; return; }
    const r = track.getBoundingClientRect();
    const f = Math.max(0, Math.min(1, (e.clientX - r.left) / Math.max(1, r.width)));
    const t = f * d;
    const ch = chapterAt(t);
    seekTip.textContent = ch ? `${fmtTime(t)} · ${ch}` : fmtTime(t);
    seekTip.style.left = `${Math.min(94, Math.max(6, f * 100))}%`;
    seekTip.hidden = false;
  });
  track.addEventListener('pointerleave', () => { seekTip.hidden = true; });

  function renderChapterTicks() {
    ticksHost.replaceChildren();
    const d = curDur();
    const intro = info?.intro;
    if (d > 0 && intro && intro.end > intro.start + 2 && intro.end < d) {
      introSeg.hidden = false;
      introSeg.style.left = `${Math.max(0, (intro.start / d) * 100)}%`;
      introSeg.style.width = `${Math.min(100, ((intro.end - intro.start) / d) * 100)}%`;
    } else {
      introSeg.hidden = true;
    }
    const chs = info?.chapters || [];
    if (!d || chs.length <= 1) return;
    for (const c of chs) {
      if (c.start <= 2 || c.start >= d - 2) continue;
      const tick = el('span', { class: 'sp-cin-tick' });
      tick.style.left = `${(c.start / d) * 100}%`;
      ticksHost.append(tick);
    }
  }

  function paintVol() {
    const muted = video.muted || video.volume <= 0.005;
    muteBtn.replaceChildren(spIcon(muted ? 'volumeOff' : 'volume'));
    volRange.value = String(muted ? 0 : Math.round(video.volume * 100));
  }
  volRange.addEventListener('input', () => {
    const v = Math.max(0, Math.min(1, Number(volRange.value) / 100));
    video.muted = v === 0;
    video.volume = v;
    try { localStorage.setItem('hk.cinema.vol', String(v)); } catch { /* ignore */ }
    paintVol();
  });
  function toggleMute() {
    video.muted = !video.muted;
    paintVol();
    pulseCenter(video.muted ? 'volumeOff' : 'volume', video.muted ? '静音' : `${Math.round(video.volume * 100)}%`);
  }

  function setSpeed(rate) {
    speed = Math.max(0.5, Math.min(3.0, Math.round(rate * 100) / 100));
    video.playbackRate = speed;
    speedBtn.textContent = speed === 1 ? '1×' : `${speed}×`;
    speedBtn.classList.toggle('is-on', Math.abs(speed - 1) > 0.01);
    showHud(`倍速 ${speed}×`);
    updateMediaSession();
    if (!inspector.hidden && activeTab === 'picture') rebuildInspector();
  }

  function setSubScale(s) {
    subScale = Math.max(0.7, Math.min(1.6, s));
    root.style.setProperty('--cin-sub-scale', String(subScale));
    try { localStorage.setItem('hk.cinema.subScale', String(subScale)); } catch { /* ignore */ }
    showHud(`字幕大小 ${Math.round(subScale * 100)}%`);
    if (!inspector.hidden && activeTab === 'subtitles') rebuildInspector();
  }
  root.style.setProperty('--cin-sub-scale', String(subScale));

  function shiftTrackCues(t, offsetSec, forceRepaint = false) {
    if (!t || !t.cues || !t.cues.length) return false;
    const applied = Number(t._hkAppliedOffset || 0);
    if (!t._hkOrigSaved || Math.abs(applied - offsetSec) >= 0.005) {
      for (let i = 0; i < t.cues.length; i++) {
        const cue = t.cues[i];
        if (typeof cue._hkStart !== 'number') {
          cue._hkStart = cue.startTime;
          cue._hkEnd = cue.endTime;
        }
        const dur = Math.max(0.05, cue._hkEnd - cue._hkStart);
        const rawStart = cue._hkStart + offsetSec;
        const rawEnd = cue._hkEnd + offsetSec;
        if (rawEnd <= 0) {
          cue.startTime = 0;
          cue.endTime = 0;
          continue;
        }
        const newStart = Math.max(0, rawStart);
        const newEnd = Math.max(newStart + Math.min(0.05, dur), rawEnd);
        if (newStart >= cue.endTime) {
          cue.endTime = newEnd;
          cue.startTime = newStart;
        } else {
          cue.startTime = newStart;
          cue.endTime = newEnd;
        }
      }
      t._hkOrigSaved = true;
      t._hkAppliedOffset = offsetSec;
    }
    if (forceRepaint && t.mode === 'showing') {
      t.mode = 'hidden';
      t.mode = 'showing';
    }
    return true;
  }

  function applySubOffsetAll(forceRepaint = false) {
    for (const t of [...video.textTracks]) {
      if (t.mode === 'showing' || t.mode === 'hidden') shiftTrackCues(t, subOffset, forceRepaint);
    }
    updateSecondarySubCue();
    syncSubLivePreview();
  }

  function currentSubPreviewText() {
    const pri = [...video.textTracks].find((t) => t.mode === 'showing');
    if (!pri || !pri.cues || !pri.cues.length) return '';
    const cleanLine = (s) => String(s || '').replace(/\s+/g, ' ').trim().slice(0, 38);
    if (pri.activeCues?.length) {
      const txt = cleanLine([...pri.activeCues].map((c) => c.text).filter(Boolean).join(' / '));
      if (txt) return `当前：${txt}`;
    }
    const pos = curPos();
    let nextCue = null, prevCue = null;
    for (let i = 0; i < pri.cues.length; i++) {
      const c = pri.cues[i];
      if (c.endTime <= 0 || !String(c.text || '').trim()) continue;
      if (c.startTime >= pos && (!nextCue || c.startTime < nextCue.startTime)) nextCue = c;
      if (c.endTime <= pos && (!prevCue || c.endTime > prevCue.endTime)) prevCue = c;
    }
    if (prevCue && pos - prevCue.endTime <= 18 && (!nextCue || pos - prevCue.endTime <= nextCue.startTime - pos)) {
      return `刚过 ${(pos - prevCue.endTime).toFixed(1)}s：${cleanLine(prevCue.text)}`;
    }
    if (nextCue && nextCue.startTime - pos <= 25) {
      return `下句 +${(nextCue.startTime - pos).toFixed(1)}s：${cleanLine(nextCue.text)}`;
    }
    return '';
  }

  function syncSubLivePreview() {
    if (inspector.hidden || activeTab !== 'subtitles') return;
    const node = inspector.querySelector('.sp-cin-sub-live');
    if (!node) return;
    const txt = currentSubPreviewText();
    node.textContent = txt;
    node.hidden = !txt;
  }

  function bindSubTrack(tr) {
    tr.addEventListener('load', () => {
      if (tr.track) {
        tr.track.addEventListener('cuechange', syncSubLivePreview);
        shiftTrackCues(tr.track, subOffset, true);
      }
      updateSecondarySubCue();
      syncSubLivePreview();
    });
    return tr;
  }

  const subOffsetLabel = () => Math.abs(subOffset) < 0.02 ? '+0.0s'
    : subOffset > 0 ? `延后 +${subOffset.toFixed(1)}s` : `提前 ${subOffset.toFixed(1)}s`;
  const subOffsetKey = (id) => `hk.cinema.subOffset.${id}`;

  function storeSubOffset(id, value) {
    try {
      if (Math.abs(value) < 0.02) localStorage.removeItem(subOffsetKey(id));
      else localStorage.setItem(subOffsetKey(id), String(value));
    } catch { /* ignore */ }
  }

  function rememberEpisodeOffset(value) {
    const offsets = { ...(info.series_prefs?.ep_sub_offsets || {}) };
    if (Math.abs(value) < 0.02) delete offsets[info.id]; else offsets[info.id] = value;
    info.series_prefs = { ...(info.series_prefs || {}), ep_sub_offsets: offsets };
  }

  function paintSubOffset() {
    applySubOffsetAll(true);
    const label = inspector.querySelector('.sp-cin-sub-offset-label');
    if (!inspector.hidden && label) label.textContent = `字号与时间轴校准（${subOffsetLabel()}）`;
  }

  function adjustSubOffset(delta) {
    const prevOffset = subOffset;
    const value = delta === null ? 0 : Math.max(-120, Math.min(120, Math.round((subOffset + delta) * 10) / 10));
    if (value === prevOffset) return;
    subOffset = value;
    const id = info?.id, sid = info?.series_id;
    if (id) storeSubOffset(id, value);
    if (id && sid) {
      let state = pendingSubOffsets.get(id);
      if (!state) pendingSubOffsets.set(id, state = { confirmed: prevOffset, latest: value, revision: 0 });
      state.latest = value;
      const revision = ++state.revision;
      rememberEpisodeOffset(value);
      // 同一次观看中的偏移按操作顺序保存，失败只能退到最后确认值。
      subOffsetWriteTail = subOffsetWriteTail.then(async () => {
        let failed = false;
        try {
          const out = await post(`/api/cinema/prefs/${encodeURIComponent(sid)}`, { sub_offset_item: id, sub_offset: value });
          if (out?.ok === false) throw new Error(out.error || 'failed');
          state.confirmed = value;
        } catch {
          failed = true;
        }
        if (state.revision !== revision) return;
        pendingSubOffsets.delete(id);
        if (!failed) return;
        storeSubOffset(id, state.confirmed);
        if (info?.id === id && info?.series_id === sid) {
          subOffset = state.confirmed;
          rememberEpisodeOffset(subOffset);
          paintSubOffset();
          toast('字幕校准没保存，已恢复到上次保存的值', 'error');
        }
      }).catch(() => {});
    }
    paintSubOffset();
    showHud(Math.abs(subOffset) < 0.02 ? '字幕时间轴已归零' : `字幕${subOffsetLabel()}`, 1400);
  }

  function updateSecondarySubCue() {
    const tracks = [...video.textTracks];
    const t = secSubIndex >= 0 ? tracks[secSubIndex] : null;
    if (!t || !t.activeCues?.length) { secSubOverlay.hidden = true; return; }
    const lines = [...t.activeCues].map((c) => c.text).filter(Boolean).join('\n');
    if (!lines) { secSubOverlay.hidden = true; return; }
    secSubOverlay.textContent = lines;
    secSubOverlay.hidden = false;
  }

  function updateMediaSession() {
    if (nativeMode || !open || !info || !('mediaSession' in navigator)) return;
    try {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: info.label || info.name || '放映厅',
        artist: info.series_name || info.specs?.badges?.join(' · ') || '箱庭放映厅',
        artwork: info.backdrop ? [{ src: info.backdrop }] : [],
      });
      navigator.mediaSession.playbackState = video.paused ? 'paused' : 'playing';
      navigator.mediaSession.setActionHandler('play', () => resume());
      navigator.mediaSession.setActionHandler('pause', () => pause());
      navigator.mediaSession.setActionHandler('seekbackward', () => jump(-10));
      navigator.mediaSession.setActionHandler('seekforward', () => jump(10));
      navigator.mediaSession.setActionHandler('previoustrack', info.prev ? () => playPrev() : null);
      navigator.mediaSession.setActionHandler('nexttrack', info.next ? () => playNext() : null);
      navigator.mediaSession.setActionHandler('seekto', (d) => { if (Number.isFinite(d.seekTime)) seekAbs(d.seekTime); });
    } catch { /* ignore */ }
  }

  function paintTimeText(t, d) {
    elapsedSpan.textContent = fmtTime(t);
    if (showRemain && d > 0) {
      const left = Math.max(0, d - t);
      const end = new Date(Date.now() + (left / Math.max(0.25, speed)) * 1000);
      const hhmm = `${String(end.getHours()).padStart(2, '0')}:${String(end.getMinutes()).padStart(2, '0')}`;
      timeBtn.textContent = `-${fmtTime(left)} · ${hhmm}`;
    } else {
      timeBtn.textContent = d ? fmtTime(d) : '–:––';
    }
  }

  function paint() {
    const d = curDur();
    const t = curPos();
    const paused = nativeMode ? Boolean(nat.paused) : video.paused;
    if (!scrubbing) {
      paintTimeText(t, d);
      seek.value = d ? String(Math.round((t / d) * 10000)) : '0';
      played.style.width = d ? `${(t / d) * 100}%` : '0';
    }
    let b = 0;
    if (!nativeMode) {
      for (let i = 0; i < video.buffered.length; i++) if (video.buffered.start(i) <= t + 1) b = Math.max(b, video.buffered.end(i));
    }
    buffered.style.width = d ? `${Math.min(100, (b / d) * 100)}%` : '0';
    playBtn.replaceChildren(spIcon(paused ? 'play' : 'pause'));
    playBtn.setAttribute('aria-label', paused ? '播放' : '暂停');
    root.classList.toggle('is-paused', paused);
    paintVol();
    if (!statsHud.hidden) paintStats();
  }
  for (const ev of ['timeupdate', 'progress', 'durationchange', 'play', 'pause', 'seeked']) video.addEventListener(ev, paint);
  video.addEventListener('durationchange', renderChapterTicks);
  video.addEventListener('waiting', () => {
    isWaiting = true;
    root.classList.add('is-waiting');
    dmLayer.classList.add('is-paused');
  });
  for (const ev of ['playing', 'canplay']) {
    video.addEventListener(ev, () => {
      isWaiting = false;
      root.classList.remove('is-waiting');
      if (!video.paused) dmLayer.classList.remove('is-paused');
    });
  }
  video.addEventListener('pause', () => root.classList.remove('is-waiting'));
  seek.addEventListener('input', () => {
    const d = curDur();
    if (!d) return;
    scrubbing = true;
    const f = Number(seek.value) / 10000;
    played.style.width = `${f * 100}%`;
    paintTimeText(f * d, d);
  });
  seek.addEventListener('change', () => {
    const d = curDur();
    scrubbing = false;
    if (d) seekAbs((Number(seek.value) / 10000) * d);
  });
  video.addEventListener('play', () => { if (!isWaiting) dmLayer.classList.remove('is-paused'); poke(); updateMediaSession(); if (open && !nativeMode) sound.webStarted(); });
  video.addEventListener('pause', () => { dmLayer.classList.add('is-paused'); poke(); updateMediaSession(); if (!video.ended && !sessionFinished && open) void save(false); });
  video.addEventListener('timeupdate', () => {
    const ct = video.currentTime || 0;
    const dt = ct - lastT;
    lastT = ct;
    if (!video.paused && dt > 0 && dt < 3) watched += dt;
    if (!video.paused && Math.abs(ct - lastSaved) >= SAVE_EVERY) void save();
    checkIntroState(ct);
    pumpDanmaku(ct);
    syncSubLivePreview();
  });
  video.addEventListener('seeked', () => { lastT = video.currentTime || 0; resetDanmaku(lastT); checkIntroState(lastT); });
  video.addEventListener('ended', () => { sessionFinished = true; void save(true); showNextCard(); });
  video.addEventListener('error', () => {
    if (!open || nativeMode || !video.getAttribute('src')) return;
    const code = video.error?.code, resumeAt = curPos();
    const retry = code === 2 ? () => {
      panel.hidden = true; isWaiting = true; root.classList.add('is-waiting');
      video.load(); video.currentTime = resumeAt; video.playbackRate = speed;
      playBtn.focus({ preventScroll: true });
      sound.filmRequested();
      video.play().catch(() => { isWaiting = false; root.classList.remove('is-waiting'); paint(); });
    } : null;
    if (retry) cancelNextCard();
    fail(code === 4 ? '浏览器放不了这个文件的格式' : retry ? '网络断了，片子没拉下来' : '片子放不了', { retry });
  });
  const onMusic = () => {
    if (open && !nativeMode && !video.paused && musicPlayer.playing()) sound.webStarted();
  };
  window.addEventListener('nijika-music-change', onMusic);
  const onHide = () => { if (open && info) void save(false, true); };
  window.addEventListener('pagehide', onHide);
  function say(text, ms = 5000) {
    notice.replaceChildren(...[text].flat());
    notice.hidden = false;
    clearTimeout(say.t);
    if (ms) say.t = setTimeout(() => { notice.hidden = true; }, ms);
  }

  function save(ended = false, keepalive = false) {
    if (!info || !open || switchingDV) return progress.current();
    const itemId = info.id, curWatch = watchId, curWatched = Math.round(watched), d = curDur(), t = curPos();
    const finished = Boolean(sessionFinished || ended || (d > 0 && t / d >= DONE_SHARE));
    if (finished) sessionFinished = true;
    if (t < 5 && !finished) return progress.current();
    if (finished && curWatch && lastFinishedWatch === curWatch && !keepalive) return progress.current();
    lastSaved = t;
    if (finished && curWatch) lastFinishedWatch = curWatch;
    const body = { id: itemId, seconds: Math.round(t * 10) / 10, finished };
    if (curWatch && (curWatched >= WATCH_MIN || finished)) Object.assign(body, { watch: curWatch, watched: curWatched });
    return progress.save(body, d, keepalive);
  }

  function saveSeriesPrefs(patch, onRollback = null) {
    const sid = info?.series_id;
    if (!sid || !patch) return;
    const prevPrefs = { ...(info.series_prefs || {}) };
    info.series_prefs = { ...prevPrefs, ...patch };
    post(`/api/cinema/prefs/${encodeURIComponent(sid)}`, patch)
      .then((r) => { if (r?.ok === false) throw new Error(r.error || 'failed'); })
      .catch(() => {
        if (info?.series_id === sid) info.series_prefs = prevPrefs;
        onRollback?.();
        toast('剧集偏好没存上，已恢复', 'error');
      });
  }

  function paintStats() {
    const sp = info?.specs || {};
    const q = typeof video.getVideoPlaybackQuality === 'function' ? video.getVideoPlaybackQuality() : null;
    const dropStr = q ? ` · 掉帧 ${q.droppedVideoFrames}/${q.totalVideoFrames}` : '';
    const lines = [
      `片源  ${sp.badges?.join(' · ') || info?.container?.toUpperCase() || '-'}`,
      `画面  ${video.videoWidth || '-'}×${video.videoHeight || '-'} · ${speed}×${dropStr}`,
      `字幕  ${(sp.subs || []).join(' / ') || '无'}`,
    ];
    statsHud.textContent = lines.join('\n');
  }

  function checkIntroState(t) {
    if (nativeMode) { skipFloatBtn.hidden = true; return; }
    const d = curDur();
    const intro = info?.intro;
    if (intro && intro.end > intro.start + 2 && t >= Math.max(0, intro.start - 1) && t < intro.end - 1.5) {
      if (autoSkipIntro && !introSkippedThisEp && !video.paused) {
        introSkippedThisEp = true;
        skipFloatBtn.hidden = true;
        seekAbs(intro.end);
        showHud('已自动跳过片头');
      } else {
        skipFloatBtn.hidden = false;
      }
    } else {
      skipFloatBtn.hidden = true;
    }
    if (!outroShownThisEp && !outroDismissedThisEp && !video.paused && info?.next && d > 120) {
      const triggerAt = Math.max(d - 16, (intro?.outro || d) + 75);
      if (t >= Math.min(d - 10, triggerAt)) {
        outroShownThisEp = true;
        showNextCard();
      }
    }
  }

  function skipIntro() {
    const d = curDur();
    const t = curPos();
    const intro = info?.intro;
    if (intro && intro.end > intro.start + 2 && t >= Math.max(0, intro.start - 3) && t < intro.end - 1.5) {
      introSkippedThisEp = true;
      skipFloatBtn.hidden = true;
      seekAbs(intro.end);
      showHud('已跳过片头');
      return;
    }
    const chs = info?.chapters || [];
    const introEnd = chs.find((c) => c.marker === 'IntroEnd' && c.start > t + 2 && c.start - t <= 180);
    if (introEnd) { seekAbs(introEnd.start); showHud('已跳过片头'); return; }
    const nextCh = chs.find((c) => c.start > t + 3 && c.start - t <= 150);
    if (nextCh) { seekAbs(nextCh.start); showHud(`跳至：${nextCh.name || fmtTime(nextCh.start)}`); return; }
    seekAbs(Math.min(d ? d - 2 : t + 85, t + 85));
    showHud('快进 +85 秒');
  }

  async function saveCurrentIntroEnd() {
    const sid = info?.series_id;
    const pos = curPos();
    if (!sid || pos < 10 || pos > 600) {
      showHud('请在剧集前 10 分钟内标记片头终点', 2200);
      return;
    }
    const start = Math.max(0, pos - 90);
    try {
      await api(`/api/cinema/intro/${encodeURIComponent(sid)}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ start, end: pos }),
      });
      info.intro = { ...(info.intro || {}), start, end: pos, source: 'learned' };
      renderChapterTicks();
      showHud(`已记住本剧片头终点（${fmtTime(pos)}）`, 2200);
    } catch (e) {
      showHud(`保存失败：${e.message}`, 2400);
    }
  }

  // —— Web 弹幕引擎（媒体时间调度防追尾、3秒刷屏聚合、时间轴微调与多源切换） ——
  function clearDanmakuDom() {
    dmLayer.replaceChildren();
    dmLaneFreeAt = [];
  }

  function resetDanmaku(rawT) {
    clearDanmakuDom();
    const effT = rawT - dmOffset;
    dmLastT = effT;
    let lo = 0, hi = dmItems.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (dmItems[mid].t < effT - 0.15) lo = mid + 1;
      else hi = mid;
    }
    dmCursor = lo;
  }

  function pumpDanmaku(rawT) {
    if (!dmEnabled || video.paused || isWaiting || !dmItems.length) return;
    const t = rawT - dmOffset;
    if (dmLastT >= 0 && (t < dmLastT - 0.5 || t > dmLastT + 2.5)) resetDanmaku(rawT);
    dmLastT = t;
    const h = dmLayer.clientHeight || 640;
    const rowH = Math.round(30 * dmFontScale);
    const lanes = Math.max(3, Math.floor((h * dmArea - 52) / rowH));
    while (dmLaneFreeAt.length < lanes) dmLaneFreeAt.push(-9999);
    let spawned = 0;
    while (dmCursor < dmItems.length && dmItems[dmCursor].t <= t + 0.12 && spawned < 22) {
      const item = dmItems[dmCursor++];
      if (t - item.t > 1.6) continue;
      const mode = item.m;
      const labelText = item.n > 1 ? `${item.s} ×${item.n}` : item.s;
      const rawColor = item.c;
      const colorCss = typeof rawColor === 'string' && rawColor.startsWith('#')
        ? rawColor
        : `#${(Number(rawColor ?? 0xffffff) & 0xffffff).toString(16).padStart(6, '0')}`;
      if (mode === 4 || mode === 5) {
        if (dmHideFixed) continue;
        const node = el('span', { class: 'sp-cin-dm-fixed' }, labelText);
        node.style.color = colorCss;
        if (mode === 5) node.style.top = `${52 + (spawned % 4) * rowH}px`;
        else node.style.bottom = `${104 + (spawned % 4) * rowH}px`;
        node.addEventListener('animationend', () => node.remove());
        dmLayer.append(node);
        spawned++;
        continue;
      }
      let pick = -1;
      for (let i = 0; i < lanes; i++) {
        if (dmLaneFreeAt[i] <= t) { pick = i; break; }
      }
      if (pick < 0) continue;
      const wallDur = Math.max(5.0, 9.4 / Math.max(0.5, speed));
      const mediaSpan = Math.max(1.7, Math.min(4.4, (labelText.length * 0.14 + 1.3)));
      dmLaneFreeAt[pick] = t + mediaSpan;
      const node = el('span', { class: 'sp-cin-dm-item' }, labelText);
      node.style.top = `${48 + pick * rowH}px`;
      node.style.color = colorCss;
      node.style.animationDuration = `${wallDur.toFixed(2)}s`;
      node.addEventListener('animationend', () => node.remove());
      dmLayer.append(node);
      spawned++;
    }
  }

  async function loadDanmaku({ query = '', sourceKey = '', silent = false } = {}) {
    if (!info) return;
    const myId = info.id;
    dmLoadingId = myId;
    dmLastError = '';
    if (!inspector.hidden && activeTab === 'danmaku') rebuildInspector();
    if (!silent) showHud(sourceKey ? '正在切换弹幕源…' : (query ? '正在搜索匹配弹幕…' : '正在匹配弹幕…'), 1800);
    try {
      const qs = new URLSearchParams();
      if (query) qs.set('q', query);
      if (sourceKey) qs.set('source_key', sourceKey);
      const qstr = qs.toString() ? `?${qs.toString()}` : '';
      const r = await api(`/api/cinema/danmaku/${encodeURIComponent(myId)}${qstr}`);
      if (!info || info.id !== myId) return;
      dmLoadingId = '';
      if (Array.isArray(r.candidates) && r.candidates.length) dmCandidates = r.candidates;
      if (!r.ok || !(r.items || []).length) {
        dmLastError = r.error || '未匹配到弹幕，可在面板中输入番名或 BV 号手动选源';
        if (!silent) showHud(dmLastError, 2800);
        if (!inspector.hidden && activeTab === 'danmaku') rebuildInspector();
        return;
      }
      dmLoadedId = myId;
      dmItems = coalesceDanmaku(r.items);
      dmTotalCount = Number(r.total_count) || r.items.length;
      dmMatched = r.matched_title || '';
      dmEpTitle = r.episode_title || '';
      dmSourceKey = r.source_key || sourceKey;
      dmEnabled = true;
      dmLayer.hidden = false;
      dmLayer.classList.toggle('is-paused', video.paused || isWaiting);
      danmakuBtn.classList.add('is-on');
      resetDanmaku(curPos());
      const srcLabel = [dmMatched, dmEpTitle].filter(Boolean).join(' · ');
      if (!silent) showHud(`弹幕 ${dmTotalCount} 条${srcLabel ? ` · ${srcLabel}` : ''}`, 2200);
      if (!inspector.hidden && activeTab === 'danmaku') rebuildInspector();
    } catch (e) {
      if (info?.id === myId) {
        dmLoadingId = '';
        dmLastError = `弹幕拉取失败：${e.message}`;
        if (!silent) showHud(dmLastError, 2600);
        if (!inspector.hidden && activeTab === 'danmaku') rebuildInspector();
      }
    }
  }

  async function searchDanmakuSources(q) {
    const kw = String(q || '').trim();
    if (!kw || !info) return;
    const myId = info.id, searchId = ++dmSearchSeq;
    dmLoadingId = myId;
    if (!inspector.hidden && activeTab === 'danmaku') rebuildInspector();
    try {
      const qs = new URLSearchParams({ q: kw });
      if (Number.isInteger(info.episode)) qs.set('ep', String(info.episode));
      const r = await api(`/api/cinema/danmaku/search?${qs.toString()}`);
      if (info?.id !== myId || searchId !== dmSearchSeq) return;
      dmLoadingId = '';
      dmCandidates = r.items || [];
      if (!dmCandidates.length) dmLastError = `未搜到「${kw}」的弹幕源`;
      else {
        dmLastError = '';
        void loadDanmaku({ sourceKey: dmCandidates[0].source_key });
      }
      if (!inspector.hidden && activeTab === 'danmaku') rebuildInspector();
    } catch (e) {
      if (info?.id === myId && searchId === dmSearchSeq) {
        dmLoadingId = '';
        dmLastError = `搜索失败：${e.message}`;
        if (!inspector.hidden && activeTab === 'danmaku') rebuildInspector();
      }
    }
  }

  function toggleDanmaku() {
    if (!info) return;
    const prev = dmEnabled, next = !prev;
    const applyDmUi = (on) => {
      dmEnabled = on;
      try { localStorage.setItem('hk.cinema.dmOn', on ? '1' : '0'); } catch { /* ignore */ }
      if (!on) { dmLayer.hidden = true; clearDanmakuDom(); danmakuBtn.classList.remove('is-on'); }
      else { dmLayer.hidden = false; dmLayer.classList.toggle('is-paused', video.paused || isWaiting); danmakuBtn.classList.add('is-on'); }
      if (!inspector.hidden && activeTab === 'danmaku') rebuildInspector();
    };
    applyDmUi(next);
    saveSeriesPrefs({ dm_on: next }, () => applyDmUi(prev));
    if (!next) { showHud('弹幕已关闭', 1100); return; }
    if (dmLoadedId !== info.id) void loadDanmaku();
    else { resetDanmaku(curPos()); showHud(`弹幕已开启（${dmTotalCount} 条）`, 1300); }
  }

  function adjustDmOffset(delta) {
    const prevDm = dmOffset;
    dmOffset = delta === null ? 0 : Math.round((dmOffset + delta) * 10) / 10;
    saveSeriesPrefs({ dm_offset: dmOffset }, () => { dmOffset = prevDm; resetDanmaku(curPos()); if (!inspector.hidden && activeTab === 'danmaku') rebuildInspector(); });
    resetDanmaku(curPos());
    showHud(dmOffset === 0 ? '弹幕时间偏移已归零' : `弹幕偏移 ${dmOffset > 0 ? '+' : ''}${dmOffset.toFixed(1)}s`, 1300);
    if (!inspector.hidden && activeTab === 'danmaku') rebuildInspector();
  }

  function dispatchAskNijika({ id, title: t, pos, line, secondary }) {
    const timeStr = fmtTime(pos || 0);
    const parts = [];
    if (line) parts.push(`主字幕：${line}`);
    if (secondary) parts.push(`次字幕：${secondary}`);
    const quoted = parts.length ? `\n${parts.join('\n')}` : '';
    const prompt = parts.length
      ? `我刚看到《${t}》${timeStr} 这句台词，帮我拆解一下语法、词汇或文化梗：${quoted}`
      : `我刚看到《${t}》${timeStr}，想聊一下这一段：`;
    const context = `来自放映厅《${t}》${timeStr}${quoted}`;
    if (typeof onAskNijika === 'function') {
      onAskNijika({
        area: '放映厅',
        title: t,
        prompt,
        context,
        scope: { area: 'cinema', object: String(id || t) },
      });
    } else {
      toast('打开右上角和小夏聊聊即可提问', 'ok');
    }
  }

  function askNijikaCurrentLine() {
    if (!info) return;
    const tracks = [...video.textTracks];
    const pri = tracks.find((t) => t.mode === 'showing');
    const sec = secSubIndex >= 0 ? tracks[secSubIndex] : null;
    const line = pri?.activeCues?.length ? [...pri.activeCues].map((c) => c.text).filter(Boolean).join('\n') : '';
    const secondary = sec?.activeCues?.length ? [...sec.activeCues].map((c) => c.text).filter(Boolean).join('\n') : '';
    const payload = { id: info.id || '', title: info.label || '', pos: curPos(), line, secondary };
    pause();
    close();
    dispatchAskNijika(payload);
  }

  let inspectorOpener = null;
  function closeInspector() {
    inspector.hidden = true;
    inspectorBtn.classList.remove('is-on');
    epDrawerBtn.classList.remove('is-on');
    poke();
    inspectorOpener?.focus({ preventScroll: true });
    inspectorOpener = null;
  }

  function openInspector(tab = 'picture') {
    const hasEps = info?.episodes?.length > 1;
    const want = (tab === 'episodes' && !hasEps) ? 'picture' : tab;
    if (!inspector.hidden && activeTab === want) { closeInspector(); return; }
    inspectorOpener = want === 'episodes' ? epDrawerBtn : inspectorBtn;
    activeTab = want;
    inspector.hidden = false;
    inspectorBtn.classList.toggle('is-on', want !== 'episodes');
    epDrawerBtn.classList.toggle('is-on', want === 'episodes');
    clearTimeout(idleTimer);
    rebuildInspector();
  }

  async function runOnlineSubSearch(lang = 'chi') {
    if (!info) return;
    subSearchLang = lang;
    subSearching = true;
    subSearchError = '';
    const mySeq = ++subSearchSeq;
    if (!inspector.hidden && activeTab === 'subtitles') rebuildInspector();
    try {
      const r = await api(`/api/cinema/sub/search/${encodeURIComponent(info.id)}?lang=${encodeURIComponent(lang)}`);
      if (mySeq !== subSearchSeq) return;
      subSearching = false;
      subSearchItems = r.items || [];
      subSearchHint = String(r.context_hint || '');
      if (!subSearchItems.length) subSearchError = subSearchHint || '未搜到匹配的在线字幕，可换语种再试';
      if (!inspector.hidden && activeTab === 'subtitles') rebuildInspector();
    } catch (e) {
      if (mySeq !== subSearchSeq) return;
      subSearching = false;
      subSearchError = `搜索失败：${e.message}`;
      if (!inspector.hidden && activeTab === 'subtitles') rebuildInspector();
    }
  }

  const webSubs = createWebSubtitleDownload({
    playback: () => open && info ? { info, seq } : null,
    video, bindSubTrack, showHud,
    onApply: (index, secondary) => {
      if (secondary) applySecondarySub(index);
      else applySubs(index, true);
      if (!inspector.hidden && activeTab === 'subtitles') rebuildInspector();
    },
  });

  function rebuildInspector() {
    if (!info) return;
    const previous = document.activeElement;
    const inDrawer = inspector.contains(previous);
    if (activeTab === 'danmaku' && inDrawer && previous.dataset.ime === '1') { dmRepaintAfterIme = true; return; }

    const hasEps = info.episodes?.length > 1;
    const tabDefs = [
      ...(hasEps ? [['episodes', '选集']] : []),
      ['subtitles', '字幕'],
      ['danmaku', '弹幕'],
      ['picture', '画面'],
    ];
    const body = el('div', { class: 'sp-cin-drawer-body' });
    const pill = (label, active, onclick, extraCls = '', focusKey = '') => el('button', {
      type: 'button', class: `sp-cin-ppill${active ? ' is-on' : ''}${extraCls ? ` ${extraCls}` : ''}`, 'data-focus-key': focusKey || null, onclick,
    }, label);

    if (activeTab === 'episodes' && hasEps) {
      for (const ep of info.episodes) {
        const cur = ep.id === info.id;
        const p = ep.progress || {};
        const metaStr = [
          ep.runtime ? `${Math.max(1, Math.round(ep.runtime / 60))} 分钟` : '',
          cur ? '正在播放' : (p.played ? '已看' : (p.percent >= 2 ? `已看 ${Math.round(p.percent)}%` : '')),
        ].filter(Boolean).join(' · ');
        body.append(el('button', {
          type: 'button', class: `sp-cin-ep-row${cur ? ' is-cur' : ''}`,
          onclick: () => { inspector.hidden = true; epDrawerBtn.classList.remove('is-on'); if (!cur) void openItem(ep.id); },
        },
          el('span', { class: 'sp-cin-ep-thumb' }, img(ep.still || info.backdrop, 'sp-cin-img'), p.played ? null : bar(p.percent)),
          el('span', { class: 'sp-cin-drawer-meta' },
            el('b', {}, `${Number.isInteger(ep.episode) ? `${String(ep.episode).padStart(2, '0')} · ` : ''}${ep.name || ep.label}`),
            metaStr ? el('small', { class: 'num' }, metaStr) : null)));
      }
      requestAnimationFrame(() => body.querySelector('.sp-cin-ep-row.is-cur')?.scrollIntoView({ block: 'nearest' }));
    } else if (activeTab === 'subtitles') {
      const tracks = [...video.textTracks];
      const cur = tracks.findIndex((t) => t.mode === 'showing');
      body.append(el('p', { class: 'sp-cin-sec-label' }, '主字幕'),
        pill('关闭', cur < 0, () => { applySubs(-1, true); rebuildInspector(); }, 'sp-cin-full-pill'),
        ...tracks.map((t, i) => pill(t.label || `字幕 ${i + 1}`, cur === i, () => { applySubs(i, true); rebuildInspector(); }, 'sp-cin-full-pill')));
      if (tracks.length > 1) {
        body.append(el('p', { class: 'sp-cin-sec-label' }, '双语顶部次字幕'),
          pill('关', secSubIndex < 0, () => { applySecondarySub(-1); rebuildInspector(); }, 'sp-cin-full-pill'),
          ...tracks.map((t, i) => (i === cur ? null : pill(t.label || `字幕 ${i + 1}`, secSubIndex === i, () => { applySecondarySub(i); rebuildInspector(); }, 'sp-cin-full-pill'))).filter(Boolean));
      }
      const liveTxt = currentSubPreviewText();
      body.append(el('p', { class: 'sp-cin-sec-label sp-cin-sub-offset-label' }, `字号与时间轴校准（${subOffsetLabel()}）`),
        el('div', { class: 'sp-cin-chip-row' }, ...[['小', 0.85], ['标准', 1.0], ['大', 1.2], ['特大', 1.4]].map(([n, v]) => pill(n, Math.abs(subScale - v) < 0.05, () => setSubScale(v)))),
        el('div', { class: 'sp-cin-chip-row' }, ...[['-5s', -5], ['-0.5s', -0.5], ['归零', null], ['+0.5s', 0.5], ['+5s', 5]].map(([n, d]) => pill(n, false, () => adjustSubOffset(d)))),
        el('small', { class: 'sp-cin-sub-live', hidden: !liveTxt, style: 'color:rgb(255 255 255 / 0.62);padding:2px;' }, liveTxt),
        pill('问小夏当前这句台词（⇧D）', false, () => { inspector.hidden = true; askNijikaCurrentLine(); }, 'sp-cin-full-pill'),
        el('p', { class: 'sp-cin-sec-label' }, '在线搜索字幕'),
        el('div', { class: 'sp-cin-chip-row' }, ...[['chi', '中文'], ['jpn', '日语'], ['eng', '英语']].map(([c, n]) => pill(n, subSearchLang === c && (subSearching || subSearchItems.length > 0), () => void runOnlineSubSearch(c)))));
      const tvHint = subSearchHint || (info.video_cut === 'tv' ? `当前片源为 TV 放送版${info.cut_gap_sec ? `（比流媒体版长约 ${Math.round(info.cut_gap_sec)} 秒）` : ''}，若外挂字幕偏快可点上方 +5s 对齐` : '');
      if (!subSearching && !subSearchError && tvHint) {
        body.append(el('small', { style: 'color:#ffcf7a;padding:2px;' }, tvHint));
      }
      if (subSearching) body.append(el('small', { style: 'color:rgb(255 255 255 / 0.6);padding:4px 2px;' }, '正在搜索匹配的在线字幕…'));
      else if (subSearchError) body.append(el('small', { style: 'color:rgb(255 255 255 / 0.65);padding:4px 2px;' }, subSearchError));
      else {
        for (const it of subSearchItems.slice(0, 12)) {
          body.append(el('div', { class: 'sp-cin-subrow' },
            el('div', { class: 'sp-cin-subrow-main' }, el('b', {}, it.name), el('small', {}, [it.match_note, it.provider, (it.format || '').toUpperCase()].filter(Boolean).join(' · '))),
            el('div', { class: 'sp-cin-subrow-acts' },
              pill('主字幕', false, (e) => void webSubs.download(it, false, e.currentTarget)),
              cur >= 0 ? pill('叠双语', false, (e) => void webSubs.download(it, true, e.currentTarget)) : null)));
        }
      }
    } else if (activeTab === 'danmaku') {
      body.append(pill(dmEnabled ? `弹幕：已开启（${dmTotalCount} 条）` : '弹幕：已关闭（点击开启）', dmEnabled, () => toggleDanmaku(), 'sp-cin-full-pill'));
      if (dmMatched) {
        body.append(el('small', { style: 'color:rgb(255 255 255 / 0.65);padding:2px;' }, `当前源：${[dmMatched, dmEpTitle].filter(Boolean).join(' · ')}`));
      } else if (dmLoadingId) {
        body.append(el('small', { style: 'color:rgb(255 255 255 / 0.6);padding:2px;' }, '正在匹配并拉取弹幕…'));
      } else if (dmLastError) {
        body.append(el('small', { style: 'color:#ffcf7a;padding:2px;' }, dmLastError));
      }
      body.append(el('p', { class: 'sp-cin-sec-label' }, '显示区域与不透明度'),
        el('div', { class: 'sp-cin-chip-row' }, ...[['1/4 屏', 0.28], ['半屏', 0.50], ['3/4 屏', 0.76]].map(([n, v]) => pill(n, Math.abs(dmArea - v) < 0.08, () => {
          dmArea = v; try { localStorage.setItem('hk.cinema.dmArea', String(v)); } catch {} rebuildInspector();
        }))),
        el('div', { class: 'sp-cin-chip-row' }, ...[['轻柔 50%', 0.50], ['标准 82%', 0.82], ['清晰 96%', 0.96]].map(([n, v]) => pill(n, Math.abs(dmOpacity - v) < 0.08, () => {
          dmOpacity = v; dmLayer.style.opacity = String(v); try { localStorage.setItem('hk.cinema.dmOpacity', String(v)); } catch {} rebuildInspector();
        }))),
        el('p', { class: 'sp-cin-sec-label' }, `字号、屏蔽与时间偏移（${dmOffset >= 0 ? '+' : ''}${dmOffset.toFixed(1)}s）`),
        el('div', { class: 'sp-cin-chip-row' }, ...[['小', 0.85], ['标准', 1.0], ['大', 1.2]].map(([n, v]) => pill(n, Math.abs(dmFontScale - v) < 0.06, () => {
          dmFontScale = v; dmLayer.style.setProperty('--cin-dm-scale', String(v)); try { localStorage.setItem('hk.cinema.dmFontScale', String(v)); } catch {} rebuildInspector();
        })), pill(dmHideFixed ? '顶底已屏蔽' : '屏蔽顶底', dmHideFixed, () => {
          dmHideFixed = !dmHideFixed; try { localStorage.setItem('hk.cinema.dmHideFixed', dmHideFixed ? '1' : '0'); } catch {} rebuildInspector();
        })),
        el('div', { class: 'sp-cin-chip-row' }, ...[['-2s', -2], ['-0.5s', -0.5], ['归零', null], ['+0.5s', 0.5], ['+2s', 2]].map(([n, d]) => pill(n, false, () => adjustDmOffset(d)))),
        el('p', { class: 'sp-cin-sec-label' }, '切换或手动搜索弹幕源（番名 / BV号）'));
      const dmInput = el('input', {
        type: 'text', value: dmSearchDraft ?? (info.series_name || info.name || ''),
        placeholder: '输入番剧名或粘贴 BV 号', 'aria-label': '搜索弹幕源', 'data-focus-key': 'dm-source',
        oninput: (e) => { dmSearchDraft = e.currentTarget.value; },
        oncompositionstart: () => { dmInput.dataset.ime = '1'; },
        oncompositionend: () => {
          delete dmInput.dataset.ime;
          if (dmRepaintAfterIme) { dmRepaintAfterIme = false; setTimeout(() => { if (dmInput.isConnected) rebuildInspector(); }, 0); }
        },
      });
      const submitDm = () => void searchDanmakuSources(dmInput.value);
      dmInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !dmInput.dataset.ime && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); submitDm(); }
      });
      body.append(el('div', { class: 'sp-cin-insearch' }, dmInput, pill('搜索', false, submitDm)));
      for (const cd of dmCandidates.slice(0, 10)) {
        const isCur = cd.source_key && cd.source_key === dmSourceKey;
        const meta = [cd.source_tag || 'B站', cd.danmaku_count ? `${cd.danmaku_count} 条` : '', cd.duration ? fmtTime(cd.duration) : ''].filter(Boolean).join(' · ');
        body.append(el('div', { class: `sp-cin-subrow${isCur ? ' is-cur' : ''}` },
          el('div', { class: 'sp-cin-subrow-main' }, el('b', {}, cd.title || cd.source_key), el('small', { class: 'num' }, meta)),
          pill(isCur ? '当前' : '选用', isCur, () => { if (!isCur) void loadDanmaku({ sourceKey: cd.source_key }); })));
      }
    } else {
      body.append(el('p', { class: 'sp-cin-sec-label' }, '播放倍速'),
        el('div', { class: 'sp-cin-chip-row' }, ...[0.75, 1, 1.25, 1.5, 2].map((r) => pill(`${r}×`, Math.abs(speed - r) < 0.02, () => setSpeed(r)))),
        el('p', { class: 'sp-cin-sec-label' }, '画面比例与统计'),
        el('div', { class: 'sp-cin-chip-row' },
          pill('原始比例', !aspectFill, () => { aspectFill = false; video.classList.remove('is-fill'); rebuildInspector(); }),
          pill('裁黑边撑满', aspectFill, () => { aspectFill = true; video.classList.add('is-fill'); rebuildInspector(); }),
          pill('统计信息 (I)', !statsHud.hidden, () => { statsHud.hidden = !statsHud.hidden; if (!statsHud.hidden) paintStats(); rebuildInspector(); })),
        el('p', { class: 'sp-cin-sec-label' }, '片头跳过'),
        el('div', { class: 'sp-cin-chip-row' },
          pill('跳过片头 / +85s', false, () => skipIntro()),
          pill(autoSkipIntro ? '自动跳片头：开' : '自动跳片头：关', autoSkipIntro, () => {
            autoSkipIntro = !autoSkipIntro; try { localStorage.setItem('hk.cinema.autoSkipIntro', autoSkipIntro ? '1' : '0'); } catch {} rebuildInspector();
          }, '', 'auto-intro')),
        info.series_id ? pill('记住当前位置为本剧片头终点', false, () => void saveCurrentIntroEnd(), 'sp-cin-full-pill') : '');
      if (info.versions?.length > 1) {
        body.append(el('p', { class: 'sp-cin-sec-label' }, '片源版本'),
          ...info.versions.map((v) => pill(v.label, Boolean(v.selected), () => {
            inspector.hidden = true; if (!v.selected) void openItem(info.id, { sourceId: v.id, startOverride: curPos() });
          }, 'sp-cin-full-pill')));
      }
      if (info.external) {
        body.append(el('p', { class: 'sp-cin-sec-label' }, '外部播放器'),
          el('div', { class: 'sp-cin-chip-row' },
            pill('用 IINA 打开', false, () => { inspector.hidden = true; handOff('iina'); }),
            pill('用 Infuse 打开', false, () => { inspector.hidden = true; handOff('infuse'); })));
      }
    }

    inspector.replaceChildren(
      el('div', { class: 'sp-cin-drawer-head' },
        el('div', { class: 'sp-cin-drawer-tabs', role: 'tablist' }, ...tabDefs.map(([id, name]) => el('button', {
          type: 'button', role: 'tab', class: `sp-cin-drawer-tab${activeTab === id ? ' is-on' : ''}`,
          'aria-selected': String(activeTab === id), tabindex: activeTab === id ? '0' : '-1',
          onclick: () => { activeTab = id; inspectorBtn.classList.toggle('is-on', id !== 'episodes'); epDrawerBtn.classList.toggle('is-on', id === 'episodes'); rebuildInspector(); },
        }, name))),
        el('button', {
          type: 'button', class: 'sp-cin-pbtn sp-cin-pbtn-sm', 'aria-label': '关闭面板',
          onclick: closeInspector,
        }, spIcon('close'))),
      body);
    if (inDrawer) restoreCinemaInspectorFocus(inspector, previous);
  }

  async function openItem(id, { fromStart = false, sourceId = '', startOverride = null } = {}) {
    sound.filmRequested();
    const my = ++seq;
    const switching = nativeMode && info;
    retrySwitch = null;
    cancelNextCard();
    try { window.dispatchEvent(new CustomEvent('hakoniwa:dismiss-speak-bar')); } catch { /* ignore */ }
    if (!open) {
      open = true;
      root.hidden = false;
      document.documentElement.classList.add('is-cin-playing');
    }
    inspector.hidden = true;
    inspectorBtn.classList.remove('is-on');
    epDrawerBtn.classList.remove('is-on');
    panel.hidden = true;
    notice.hidden = true;
    secSubOverlay.hidden = true;
    secSubIndex = -1;
    subOffset = 0;
    subSearchSeq += 1;
    webSubs.reset();
    clearTimeout(showHud.t);
    hud.hidden = true;
    subSearchItems = []; subSearchHint = ''; subSearchError = ''; subSearching = false;
    introSkippedThisEp = false; outroShownThisEp = false; outroDismissedThisEp = false;
    skipFloatBtn.hidden = true;
    dmLoadedId = ''; dmLoadingId = ''; dmItems = []; dmTotalCount = 0; dmCursor = 0;
    dmMatched = ''; dmEpTitle = ''; dmSourceKey = ''; dmLastError = ''; dmCandidates = []; dmLastT = -1; dmSearchDraft = null; dmSearchSeq++; dmRepaintAfterIme = false;
    clearDanmakuDom();
    dmEnabled = false; dmLayer.hidden = true; danmakuBtn.classList.remove('is-on');
    seriesTitle.hidden = true;
    title.textContent = '正在准备…';
    video.removeAttribute('src');
    video.replaceChildren();
    video.load();
    isWaiting = true;
    root.classList.add('is-waiting');
    let fetched = null;
    try {
      const q = sourceId ? `?source=${encodeURIComponent(sourceId)}` : '';
      fetched = await api(`/api/cinema/play/${encodeURIComponent(id)}${q}`, { signal: AbortSignal.timeout(18000) });
      if (!fetched?.id || (switching && !fetched.external)) throw new Error('暂时没有可用片源');
    } catch (e) {
      if (my !== seq) return;
      if (switching) {
        isWaiting = false;
        root.classList.remove('is-waiting');
        retrySwitch = () => openItem(id, { fromStart, sourceId, startOverride });
        if (window.__hkShell?.cinemaRecovery) {
          window.webkit.messageHandlers.hkShell.postMessage({ cinema: {
            action: 'switch_failed', sessionId: nativeSession, attempt: my, version: Boolean(sourceId),
          } });
        }
        return;
      }
      info = null;
      fail(`读不到这一集：${e.message}`, { retry: () => openItem(id, { fromStart, sourceId, startOverride }) });
      return;
    }
    if (my !== seq) return;
    const local = progress.start(id);
    info = local == null ? fetched : { ...fetched, start: local };
    if (fromStart) info = { ...info, start: 0 };
    if (typeof startOverride === 'number' && startOverride >= 0) info = { ...info, start: startOverride };
    if (info.type === 'Episode' && info.series_name) {
      seriesTitle.textContent = info.series_name;
      seriesTitle.hidden = false;
      title.textContent = epLabel(info) || info.name || info.label;
    } else {
      seriesTitle.hidden = true;
      title.textContent = info.label;
    }
    prevBtn.hidden = !info.prev;
    nextBtn.hidden = !info.next;
    epDrawerBtn.hidden = !(info.episodes?.length > 1);
    backdrop.hidden = !info.backdrop;
    if (info.backdrop) backdrop.src = info.backdrop;
    if (hasNative() && info.external && info.dv_profile === 5) {
      if (switching) {
        switchingDV = true;
        window.webkit.messageHandlers.hkShell.postMessage({ cinema: { action: 'show_choice' } });
        root.hidden = false;
      }
      dvPanel(my);
      return;
    }
    if (hasNative() && info.external) { void nativeStart(my); return; }
    if (info.playable === false) { fail(info.why, { canTry: true }); return; }
    start();
  }

  function dvPanel(my) {
    isWaiting = false;
    root.classList.remove('is-waiting');
    fill(panel,
      el('p', { class: 'sp-cin-panel-why' }, '这部是杜比视界 Profile 5'),
      el('p', { class: 'sp-cin-panel-note' }, '内置播放器显示这种杜比视界颜色会偏，Infuse 能正确显示。'),
      el('div', { class: 'sp-cin-acts' },
        el('button', { type: 'button', class: 'sp-cin-play', onclick: () => { handOff('infuse'); close(); } }, spIcon('play'), '用 Infuse 播放'),
        el('button', { type: 'button', class: 'sp-cin-ghost', onclick: () => { panel.hidden = true; void nativeStart(my); } }, '还是用内置播放器'),
        el('button', { type: 'button', class: 'sp-cin-ghost', onclick: () => close() }, '关掉')));
    panel.hidden = false;
  }

  /** 秒开交给 Mac 原生 mpv：先零等待下发流地址与剧照起播，外挂字幕在后台并发拉完后再热挂载。 */
  async function nativeStart(my) {
    switchingDV = false;
    nativeSession = my;
    nativeMode = true; root.hidden = true; video.removeAttribute('src'); video.load();
    const targetId = info.id, targetSource = info.source || '';
    const startAt = info.start && (!info.duration || info.start < info.duration - 30) ? info.start : 0;
    lastSaved = startAt; watchId = newWatchId(); watched = 0; lastT = startAt; sessionFinished = false; lastFinishedWatch = '';
    nat = { pos: startAt, dur: info.duration || 0, paused: false };
    if (open) sound.nativeStarted();
    const absBackdrop = info.backdrop ? new URL(info.backdrop, location.origin).href : '';
    const absEpisodes = (info.episodes || []).map((ep) => ({ ...ep, still: ep.still ? new URL(ep.still, location.origin).href : '' }));
    window.webkit.messageHandlers.hkShell.postMessage({ cinema: {
      action: 'play', sessionId: my, id: targetId, seriesId: info.series_id || '', seriesName: info.series_name || '',
      sourceId: targetSource, url: info.external, backdrop: absBackdrop,
      title: info.type === 'Episode' && info.series_name ? (epLabel(info) || info.name || info.label) : info.label,
      start: startAt, hasPrev: Boolean(info.prev), hasNext: Boolean(info.next), nextLabel: info.next?.label || '',
      subtitles: [], episodes: absEpisodes, chapters: info.chapters || [], versions: info.versions || [],
      intro: info.intro || null, seriesPrefs: info.series_prefs || {},
    } });
    onStart(info);

    const extSubs = (info.subtitles || []).filter((x) => x.external);
    if (extSubs.length) {
      const loaded = await Promise.all(extSubs.map(async (s) => {
        const ext = ['ass', 'ssa'].includes(s.codec) ? 'ass' : 'srt';
        try {
          const r = await fetch(`/api/cinema/sub/${encodeURIComponent(targetId)}/${encodeURIComponent(targetSource)}/${s.index}.${ext}`, { credentials: 'same-origin' });
          return r.ok ? { label: s.label, lang: s.lang, ext, text: await r.text() } : null;
        } catch {
          return null;
        }
      }));
      const validSubs = loaded.filter(Boolean);
      if (validSubs.length && my === seq && nativeMode && info?.id === targetId) {
        window.webkit.messageHandlers.hkShell.postMessage({ cinema: {
          action: 'add_subtitles', sessionId: my, id: targetId, subtitles: validSubs,
        } });
      }
    }
  }

  const handleNativeEvent = (e) => {
    if (!nativeMode || !open || !e) return;
    if (e.sessionId != null && e.sessionId !== nativeSession) return;
    if (!info || switchingDV) { if (e.type === 'closed') finishClose(); return; }
    if (e.type === 'retry_switch' || e.type === 'stay') {
      if (e.attempt !== seq) return;
      const retry = retrySwitch;
      retrySwitch = null;
      if (e.type === 'retry_switch') void retry?.();
      return;
    }
    if (typeof e.pos === 'number') {
      const dt = e.pos - lastT;
      lastT = e.pos;
      if (!nat.paused && dt > 0 && dt < 3) watched += dt;
      nat.pos = e.pos;
    }
    if (typeof e.dur === 'number' && e.dur > 0) nat.dur = e.dur;
    if (e.type === 'time') {
      const was = nat.paused;
      nat.paused = Boolean(e.paused);
      paint();
      if ((!nat.paused && Math.abs(nat.pos - lastSaved) >= SAVE_EVERY) || (nat.paused && !was)) void save();
    } else if (e.type === 'ended') {
      void save(true);
      if (!info.next) window.webkit.messageHandlers.hkShell.postMessage({ cinema: { action: 'close' } });
    } else if (e.type === 'next') {
      playNext();
    } else if (e.type === 'prev') {
      playPrev();
    } else if (e.type === 'play_episode' && e.id) {
      void save(false);
      onControl();
      void openItem(String(e.id));
    } else if (e.type === 'switch_version' && e.source_id) {
      void openItem(info.id, { sourceId: String(e.source_id), startOverride: Number(e.pos) || 0 });
    } else if (e.type === 'handoff' && e.app) {
      handOff(String(e.app));
    } else if (e.type === 'search_subs') {
      const targetId = String(e.id || info.id);
      const lang = String(e.lang || 'chi');
      void api(`/api/cinema/sub/search/${encodeURIComponent(targetId)}?lang=${encodeURIComponent(lang)}`)
        .then((r) => window.webkit.messageHandlers.hkShell.postMessage({ cinema: { action: 'sub_search_result', id: targetId, lang, items: r.items || [] } }))
        .catch((err) => window.webkit.messageHandlers.hkShell.postMessage({ cinema: { action: 'sub_search_result', id: targetId, lang, items: [], error: err.message } }));
    } else if (e.type === 'download_sub' && e.subtitle_id) {
      const targetId = String(e.id || info.id);
      const secondary = Boolean(e.secondary);
      const prevIdx = new Set((info.subtitles || []).map((s) => s.index));
      void api(`/api/cinema/sub/download/${encodeURIComponent(targetId)}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ subtitle_id: String(e.subtitle_id) }),
      }).then(async (res) => {
        const updated = res.subtitles || [];
        if (info?.id === targetId) info.subtitles = updated;
        const added = updated.find((s) => !prevIdx.has(s.index) && s.external)
          || updated.find((s) => !prevIdx.has(s.index))
          || [...updated].reverse().find((s) => s.external);
        if (!added) {
          window.webkit.messageHandlers.hkShell.postMessage({ cinema: { action: 'sub_downloaded', id: targetId, error: '' } });
          return;
        }
        const ext = ['ass', 'ssa'].includes(added.codec) ? 'ass' : 'srt';
        const r = await fetch(`/api/cinema/sub/${encodeURIComponent(targetId)}/${encodeURIComponent(res.source || info?.source || '')}/${added.index}.${ext}`, { credentials: 'same-origin' });
        const text = r.ok ? await r.text() : '';
        window.webkit.messageHandlers.hkShell.postMessage({ cinema: {
          action: 'sub_downloaded', id: targetId, label: added.label, lang: added.lang || e.lang || '', ext, text, secondary,
        } });
      }).catch((err) => {
        window.webkit.messageHandlers.hkShell.postMessage({ cinema: { action: 'sub_downloaded', id: targetId, error: err.message } });
      });
    } else if (e.type === 'load_danmaku') {
      const targetId = String(e.id || info.id);
      const qs = new URLSearchParams();
      if (e.query) qs.set('q', String(e.query));
      if (e.source_key) qs.set('source_key', String(e.source_key));
      const qstr = qs.toString() ? `?${qs.toString()}` : '';
      void api(`/api/cinema/danmaku/${encodeURIComponent(targetId)}${qstr}`)
        .then((r) => window.webkit.messageHandlers.hkShell.postMessage({ cinema: {
          action: 'danmaku_loaded',
          id: targetId,
          ok: Boolean(r.ok),
          items: r.items || [],
          total_count: r.total_count || (r.items || []).length,
          matched_title: r.matched_title || '',
          episode_title: r.episode_title || '',
          source_key: r.source_key || '',
          candidates: r.candidates || [],
          error: r.error || '',
        } }))
        .catch((err) => window.webkit.messageHandlers.hkShell.postMessage({ cinema: {
          action: 'danmaku_loaded', id: targetId, ok: false, items: [], total_count: 0, matched_title: '', episode_title: '', source_key: '', candidates: [], error: err.message,
        } }));
    } else if (e.type === 'save_intro' && e.series_id) {
      void api(`/api/cinema/intro/${encodeURIComponent(String(e.series_id))}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ start: Number(e.start) || 0, end: Number(e.end) || 0 }),
      }).catch(() => toast('片头标记没存上，稍后再试', 'error'));
    } else if (e.type === 'save_prefs' && e.series_id) {
      const { type: _t, series_id: sid, ...patch } = e;
      const prev = info?.series_id === String(sid) ? { ...(info.series_prefs || {}) } : null;
      if (prev) info.series_prefs = { ...prev, ...patch };
      post(`/api/cinema/prefs/${encodeURIComponent(String(sid))}`, patch)
        .then((r) => { if (r?.ok === false) throw new Error(r.error || 'failed'); })
        .catch(() => { if (prev && info?.series_id === String(sid)) info.series_prefs = prev; toast('剧集偏好没存上，已恢复', 'error'); });
    } else if (e.type === 'ask_nijika') {
      const payload = {
        title: String(e.title || info.label || ''),
        pos: Number(e.pos) || curPos(),
        line: String(e.line || ''),
        secondary: String(e.secondary || ''),
      };
      window.webkit.messageHandlers.hkShell.postMessage({ cinema: { action: 'close' } });
      setTimeout(() => dispatchAskNijika(payload), 120);
    } else if (e.type === 'closed') {
      void save(Boolean(e.ended));
      finishClose();
    }
  };
  window.__hkCinemaEvent = handleNativeEvent;

  function start() {
    panel.hidden = true;
    const sp = info.series_prefs || {};
    dmOffset = Number.isFinite(Number(sp.dm_offset)) ? Number(sp.dm_offset) : 0;
    const epOffMap = (sp && typeof sp.ep_sub_offsets === 'object' && sp.ep_sub_offsets) ? sp.ep_sub_offsets : {};
    if (pendingSubOffsets.has(info.id)) {
      subOffset = pendingSubOffsets.get(info.id).latest;
    } else if (info.id && epOffMap[info.id] !== undefined && Number.isFinite(Number(epOffMap[info.id]))) {
      subOffset = Number(epOffMap[info.id]);
    } else {
      subOffset = readStoredNum(subOffsetKey(info.id), -120, 120, 0);
    }
    lastSaved = info.start || 0; watchId = newWatchId(); watched = 0; lastT = info.start || 0;
    sessionFinished = false; lastFinishedWatch = '';
    video.replaceChildren(...(info.subtitles || []).map((s, i) => bindSubTrack(el('track', {
      kind: 'subtitles', label: s.label, srclang: s.lang || 'und',
      src: `/api/cinema/sub/${encodeURIComponent(info.id)}/${encodeURIComponent(info.source)}/${s.index}.vtt`,
      default: i === 0 ? true : null,
    }))));
    video.src = `/api/cinema/stream/${encodeURIComponent(info.id)}/${encodeURIComponent(info.source)}?c=${encodeURIComponent(info.container)}`;
    video.playbackRate = speed;
    const startAt = info.start && (!info.duration || info.start < info.duration - 30) ? info.start : 0;
    if (startAt) video.currentTime = startAt;
    video.play().catch(() => { isWaiting = false; root.classList.remove('is-waiting'); paint(); });
    onStart(info);
    updateMediaSession();
    renderChapterTicks();
    const hints = [];
    if (startAt) hints.push(el('span', {}, `从 ${fmtTime(startAt)} 接着放`), el('button', { type: 'button', class: 'sp-cin-link', onclick: () => { video.currentTime = 0; notice.hidden = true; } }, '从头放'));
    if (info.why) hints.push(el('span', {}, info.why));
    if (info.image_subs_only) hints.push(el('span', {}, '这个片子只有图片字幕，浏览器显示不了'), el('button', { type: 'button', class: 'sp-cin-link', onclick: () => handOff('iina') }, '用 IINA 看'));
    if (hints.length) say(hints, 6000);
    setTimeout(() => {
      const tracks = [...video.textTracks];
      let priIdx = info.subtitles?.length ? 0 : -1;
      if (sp.sub_lang === 'no') priIdx = -1;
      else if (sp.sub_lang) {
        const hit = tracks.findIndex((t) => t.language === sp.sub_lang || t.label === sp.sub_lang);
        if (hit >= 0) priIdx = hit;
      }
      applySubs(priIdx);
      if (sp.sec_sub_lang && sp.sec_sub_lang !== 'no') {
        const secHit = tracks.findIndex((t, i) => i !== priIdx && (t.language === sp.sec_sub_lang || t.label === sp.sec_sub_lang));
        if (secHit >= 0) applySecondarySub(secHit);
      }
    }, 0);
    let wantDm = false;
    try { wantDm = sp.dm_on ?? (localStorage.getItem('hk.cinema.dmOn') === '1'); } catch { /* ignore */ }
    if (wantDm) {
      dmEnabled = true;
      dmLayer.hidden = false;
      danmakuBtn.classList.add('is-on');
      void loadDanmaku({ silent: true });
    }
    poke();
  }

  function fail(why, { canTry = false, retry = null } = {}) {
    const failedSeq = seq;
    isWaiting = false;
    root.classList.remove('is-waiting');
    video.pause();
    const ext = info?.external || '';
    panel.replaceChildren(...[
      el('p', { class: 'sp-cin-panel-why' }, why || '浏览器放不了'),
      el('div', { class: 'sp-cin-acts' },
        ext ? el('button', { type: 'button', class: 'sp-cin-play', onclick: () => { handOff('iina'); void save(); } }, spIcon('play'), '用 IINA 播放') : null,
        ext ? el('button', { type: 'button', class: 'sp-cin-ghost', onclick: () => handOff('infuse') }, '用 Infuse') : null,
        retry ? el('button', { type: 'button', class: 'sp-cin-play', onclick: () => { if (seq === failedSeq && !panel.hidden) void retry(); } }, '重试播放') : null,
        canTry ? el('button', { type: 'button', class: 'sp-cin-ghost', onclick: () => { sound.filmRequested(); start(); } }, '还是在这里试试') : null,
        el('button', { type: 'button', class: 'sp-cin-ghost', onclick: () => close() }, '关掉')),
      ext ? null : el('p', { class: 'sp-cin-panel-note' }, '这一项没有能交给外部播放器的地址'),
    ].filter(Boolean));
    panel.hidden = false;
    root.classList.remove('is-idle');
  }

  function handOff(app) {
    if (!info?.external) { openExternal(app, ''); return; }
    openExternal(app, info.external);
    post('/api/cinema/opened', { id: info.id, watch: newWatchId(), player: app }).catch(() => {});
  }

  function applySubs(index, persist = false) {
    const tracks = [...video.textTracks];
    const prevIdx = tracks.findIndex((t) => t.mode === 'showing'), prevSec = secSubIndex;
    if (index === secSubIndex) secSubIndex = -1;
    tracks.forEach((t, i) => { t.mode = i === index ? 'showing' : (i === secSubIndex ? 'hidden' : 'disabled'); });
    subsBtn.classList.toggle('is-on', index >= 0 || secSubIndex >= 0);
    if (persist) {
      const picked = index >= 0 ? tracks[index] : null;
      saveSeriesPrefs({ sub_lang: picked ? (picked.language || picked.label || '') : 'no' }, () => { secSubIndex = prevSec; applySubs(prevIdx, false); });
    }
    applySubOffsetAll();
  }

  function applySecondarySub(index, persist = true) {
    const tracks = [...video.textTracks], prevSec = secSubIndex;
    if (secSubIndex >= 0 && tracks[secSubIndex]) tracks[secSubIndex].oncuechange = null;
    secSubIndex = index;
    tracks.forEach((t, i) => {
      if (i === secSubIndex && t.mode !== 'showing') { t.mode = 'hidden'; t.oncuechange = updateSecondarySubCue; }
      else if (t.mode === 'hidden') t.mode = 'disabled';
    });
    subsBtn.classList.toggle('is-on', tracks.some((t) => t.mode === 'showing') || secSubIndex >= 0);
    if (persist) {
      const picked = index >= 0 ? tracks[index] : null;
      saveSeriesPrefs({ sec_sub_lang: picked ? (picked.language || picked.label || '') : 'no' }, () => applySecondarySub(prevSec, false));
    }
    applySubOffsetAll();
  }

  function toggle() {
    if (!info || !panel.hidden) return;
    if (nativeMode) {
      const next = !nat.paused;
      nat.paused = next;
      window.webkit.messageHandlers.hkShell.postMessage({ cinema: { action: next ? 'pause' : 'resume' } });
      paint();
      onControl();
      return;
    }
    if (video.paused) { sound.filmRequested(); video.play().catch(() => {}); pulseCenter('play'); }
    else { video.pause(); pulseCenter('pause'); }
    onControl();
  }

  function pause() {
    if (!info) return;
    if (nativeMode) {
      if (!nat.paused) {
        nat.paused = true;
        window.webkit.messageHandlers.hkShell.postMessage({ cinema: { action: 'pause' } });
        paint();
        onControl();
      }
      return;
    }
    if (!video.paused) { video.pause(); onControl(); }
  }

  function resume() {
    if (!info || !panel.hidden) return;
    if (nativeMode) {
      if (nat.paused) {
        nat.paused = false;
        window.webkit.messageHandlers.hkShell.postMessage({ cinema: { action: 'resume' } });
        paint();
        onControl();
      }
      return;
    }
    if (video.paused) { sound.filmRequested(); video.play().catch(() => {}); onControl(); }
  }

  function seekAbs(sec) {
    if (!info) return;
    const d = curDur();
    const t = Math.max(0, Math.min(d ? d - 0.5 : Infinity, Number(sec) || 0));
    if (nativeMode) {
      nat.pos = t;
      window.webkit.messageHandlers.hkShell.postMessage({ cinema: { action: 'seek', pos: t } });
      paint();
      onControl();
      poke();
      return;
    }
    video.currentTime = t;
    onControl();
    poke();
  }

  function jump(sec) {
    seekAbs(curPos() + sec);
    if (!nativeMode) pulseCenter(sec > 0 ? 'forward' : 'rewind', `${sec > 0 ? '+' : ''}${sec}s`);
  }

  function cycleSub() {
    if (!info) return;
    if (nativeMode) {
      window.webkit.messageHandlers.hkShell.postMessage({ cinema: { action: 'cycle_sub' } });
      onControl();
      return;
    }
    const n = video.textTracks.length;
    if (!n) { showHud('没有字幕', 1200); return; }
    const cur = [...video.textTracks].findIndex((t) => t.mode === 'showing');
    const next = cur + 1 >= n ? -1 : cur + 1;
    applySubs(next, true);
    showHud(next < 0 ? '字幕：关' : `字幕：${video.textTracks[next]?.label || `字幕 ${next + 1}`}`);
    if (!inspector.hidden && activeTab === 'subtitles') rebuildInspector();
    onControl();
  }

  function cycleAudio() {
    if (!info) return;
    if (nativeMode) {
      window.webkit.messageHandlers.hkShell.postMessage({ cinema: { action: 'cycle_audio' } });
      onControl();
      return;
    }
    showHud('浏览器切不了内封多音轨，Mac 客户端支持切换', 2000);
  }

  function fullscreen() {
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    else root.requestFullscreen?.().catch(() => {});
  }
  const onFsChange = () => {
    fullBtn.replaceChildren(spIcon(document.fullscreenElement ? 'shrink' : 'expand'));
  };
  document.addEventListener('fullscreenchange', onFsChange);

  function pip() {
    if (document.pictureInPictureElement) document.exitPictureInPicture().catch(() => {});
    else video.requestPictureInPicture?.().catch(() => toast('这个片子开不了画中画', 'warn'));
  }

  function cancelNextCard() {
    clearTimeout(nextTimer);
    nextTimer = 0;
    nextCard.hidden = true;
  }

  function showNextCard() {
    if (!info?.next) { if (video.ended) close(); return; }
    cancelNextCard();
    let left = NEXT_COUNTDOWN;
    const nxt = info.next;
    const kicker = el('small', { class: 'num' });
    nextCard.replaceChildren(
      kicker,
      el('b', {}, nxt.label),
      el('div', { class: 'sp-cin-nextcard-acts' },
        el('button', { type: 'button', class: 'sp-cin-ppill is-amber', onclick: () => playNext() }, '下一集'),
        el('button', { type: 'button', class: 'sp-cin-ppill', onclick: () => { outroDismissedThisEp = true; cancelNextCard(); } }, '留在本集')));
    nextCard.hidden = false;
    const tick = () => {
      if (!open || nextCard.hidden) return;
      if (video.paused && !video.ended) {
        kicker.textContent = '已暂停 · 恢复后继续连播';
        nextTimer = setTimeout(tick, 500);
        return;
      }
      kicker.textContent = `${left} 秒后播放下一集`;
      if (left-- <= 0) { playNext(); return; }
      nextTimer = setTimeout(tick, 1000);
    };
    tick();
  }

  function playPrev() {
    if (!info?.prev) return;
    cancelNextCard();
    void save(false);
    onControl();
    void openItem(info.prev.id);
  }

  function playNext() {
    if (!info?.next) return;
    cancelNextCard();
    void save(nativeMode ? false : video.ended);
    onControl();
    void openItem(info.next.id);
  }

  function close() {
    if (!open) return;
    if (nativeMode) { window.webkit.messageHandlers.hkShell.postMessage({ cinema: { action: 'close' } }); return; }
    void save(video.ended);
    finishClose();
  }

  function finishClose() {
    if (!open) return;
    cancelNextCard();
    clearTimeout(holdTimer);
    holdActive = false; holdFired = false; holdPill.hidden = true;
    skipFloatBtn.hidden = true;
    inspector.hidden = true;
    inspectorBtn.classList.remove('is-on');
    epDrawerBtn.classList.remove('is-on');
    clearDanmakuDom();
    dmEnabled = false; dmLayer.hidden = true; danmakuBtn.classList.remove('is-on');
    nativeMode = false;
    switchingDV = false;
    retrySwitch = null;
    isWaiting = false;
    scrubbing = false;
    seq++;
    webSubs.reset();
    open = false;
    if (document.fullscreenElement === root) document.exitFullscreen().catch(() => {});
    if (document.pictureInPictureElement === video) document.exitPictureInPicture().catch(() => {});
    video.pause();
    video.removeAttribute('src');
    video.replaceChildren();
    video.load();
    root.hidden = true;
    document.documentElement.classList.remove('is-cin-playing');
    if ('mediaSession' in navigator) { try { navigator.mediaSession.playbackState = 'none'; } catch { /* ignore */ } }
    const was = info;
    info = null;
    sound.close();
    onClose(was);
  }

  function key(e) {
    if (!open || nativeMode || e.metaKey || e.ctrlKey || e.altKey) return false;
    if (e.isComposing || e.keyCode === 229) return false;
    const tag = String(e.target?.tagName || '').toUpperCase();
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || e.target?.isContentEditable) return false;
    const k = e.key;
    // 空格在按钮上是按下按钮，不是播放器全局快捷键。
    if (k === ' ' && e.target?.closest?.('button')) return false;
    const take = () => { e.preventDefault(); e.stopImmediatePropagation(); poke(); return true; };
    if (!inspector.hidden && e.target?.matches?.('.sp-cin-drawer-tab')) {
      if (stepCinemaInspectorTab(e.target, k)) return take();
      if (k === 'ArrowUp' || k === 'ArrowDown') return false;
    }
    if (k === ' ' || k === 'k' || k === 'K') { toggle(); return take(); }
    if (k === 'ArrowLeft') { jump(e.shiftKey ? -30 : -10); return take(); }
    if (k === 'ArrowRight') {
      if (e.shiftKey) { jump(30); return take(); }
      if (!e.repeat && !holdActive) {
        holdActive = true; holdFired = false;
        clearTimeout(holdTimer);
        holdTimer = setTimeout(() => {
          if (!holdActive) return;
          holdFired = true;
          speedBeforeHold = speed;
          video.playbackRate = 2.0;
          holdPill.hidden = false;
        }, 260);
      }
      return take();
    }
    if (k === 'ArrowUp') {
      video.muted = false;
      video.volume = Math.min(1, video.volume + 0.05);
      try { localStorage.setItem('hk.cinema.vol', String(video.volume)); } catch {}
      paintVol();
      pulseCenter('volume', `${Math.round(video.volume * 100)}%`);
      return take();
    }
    if (k === 'ArrowDown') {
      video.volume = Math.max(0, video.volume - 0.05);
      try { localStorage.setItem('hk.cinema.vol', String(video.volume)); } catch {}
      paintVol();
      pulseCenter(video.volume <= 0.005 ? 'volumeOff' : 'volume', `${Math.round(video.volume * 100)}%`);
      return take();
    }
    if (k === '[') { setSpeed(speed - 0.25); return take(); }
    if (k === ']') { setSpeed(speed + 0.25); return take(); }
    if (k === ',' || k === '，') { adjustSubOffset(-0.5); return take(); }
    if (k === '.' || k === '。') { adjustSubOffset(0.5); return take(); }
    if (k === '<' || k === '《') { adjustSubOffset(-5); return take(); }
    if (k === '>' || k === '》') { adjustSubOffset(5); return take(); }
    if (k === 'Backspace') { setSpeed(1.0); return take(); }
    if (k === 's' || k === 'S') { skipIntro(); return take(); }
    if (k === 'd' || k === 'D') { if (e.shiftKey) askNijikaCurrentLine(); else toggleDanmaku(); return take(); }
    if (k === 'e' || k === 'E') { if (info?.episodes?.length > 1) openInspector('episodes'); return take(); }
    if (k === 'f' || k === 'F') { fullscreen(); return take(); }
    if (k === 'm' || k === 'M') { toggleMute(); return take(); }
    if (k === 'c' || k === 'C') { cycleSub(); return take(); }
    if (k === 'n' || k === 'N') { playNext(); return take(); }
    if (k === 'p' || k === 'P') { playPrev(); return take(); }
    if (k === 'v' || k === 'V') {
      aspectFill = !aspectFill; video.classList.toggle('is-fill', aspectFill);
      showHud(aspectFill ? '画面：裁黑边撑满' : '画面：原始比例');
      if (!inspector.hidden && activeTab === 'picture') rebuildInspector();
      return take();
    }
    if (k === 'i' || k === 'I') { statsHud.hidden = !statsHud.hidden; if (!statsHud.hidden) paintStats(); return take(); }
    if (k === 'r' || k === 'R') { e.preventDefault(); e.stopImmediatePropagation(); return true; }
    if (/^[0-9]$/.test(k)) return take();
    return false;
  }

  const resetHoldSpeed = () => {
    if (!holdActive) return;
    holdActive = false;
    clearTimeout(holdTimer);
    if (holdFired) {
      holdFired = false;
      video.playbackRate = speedBeforeHold;
      holdPill.hidden = true;
    }
  };
  const onKeyUp = (e) => {
    if (!open || nativeMode) return;
    if (e.key === 'ArrowRight' && holdActive) {
      const fired = holdFired;
      resetHoldSpeed();
      if (!fired) jump(10);
      poke();
      return;
    }
  };
  document.addEventListener('keyup', onKeyUp, true);
  window.addEventListener('blur', resetHoldSpeed);

  document.body.append(root);

  function dismissOverlay() {
    if (nativeMode) return false;
    if (!inspector.hidden) { closeInspector(); return true; }
    if (!statsHud.hidden) { statsHud.hidden = true; return true; }
    return false;
  }

  return {
    open: openItem,
    close,
    dismissOverlay,
    isOpen: () => open,
    toggle,
    pause,
    resume,
    seek: seekAbs,
    prev: playPrev,
    next: playNext,
    cycleSub,
    cycleAudio,
    state: () => ({
      id: info?.id || '',
      title: info?.label || '',
      position: curPos(),
      duration: curDur(),
      paused: nativeMode ? Boolean(nat.paused) : Boolean(video.paused),
    }),
    key,
    dispose() {
      if (open && nativeMode) void save(false, true);
      close();
      document.removeEventListener('keyup', onKeyUp, true);
      document.removeEventListener('fullscreenchange', onFsChange);
      window.removeEventListener('blur', resetHoldSpeed);
      window.removeEventListener('nijika-music-change', onMusic);
      window.removeEventListener('pagehide', onHide);
      if (window.__hkCinemaEvent === handleNativeEvent) window.__hkCinemaEvent = null;
      root.remove();
    },
  };
}
