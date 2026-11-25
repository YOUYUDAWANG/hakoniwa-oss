// 放映厅（#/space/cinema，2026-11-16）：箱庭里看自己的影视库（cloud_server 上的 Emby）。
// 需求说明：「往箱庭里面加入播放器 可以播放我的影视库资源」「开始做吧 主要在mac浏览器」。下面的样子是 agent 定的：
// - 样子：2026-11-16 用户嫌第一版「有点割裂感」，在三个设计方向里选了 B「影院」（照 Apple TV / Infuse）：
//   背景就是焦点那部片的剧照，左边 Logo、简介、播放键，下面「继续观看」一排、各库海报一排；点进一部剧，背景是这部剧，剧集带剧照横排。
//   设计稿和具体数值是 agent 定的。
// - 视频由浏览器直接从 115 CDN 拉（hakoniwa/cinema.py 的 stream 接口 302 过去）；放不了的交给 IINA / Infuse。
// - 和音乐只响一路：开片时曲库在放就暂停，关掉片子再接着放；看片时别处让音乐响了，片子就暂停。
// - 进度每 15 秒、暂停、关掉时写回 Emby，电视和 Infuse 上接着看是同一份。

import { el, api, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { musicPlayer } from '../views/os-music.js';

const SORTS = [['added', '最近入库'], ['name', '名字'], ['year', '年份'], ['rating', '评分']];
const SAVE_EVERY = 15;        // 秒
const DONE_SHARE = 0.92;      // 看到这里算看完
const NEXT_COUNTDOWN = 8;     // 片尾自动放下一集前等几秒
const IDLE_MS = 2600;         // 不动鼠标多久藏起控制条
const WATCH_MIN = 30;         // 这一次看满几秒才记进观看记录（服务端另按满 1 分钟才算「看过」给助手）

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
  if (!p?.duration || !p.position) return '';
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

export function createCinemaView({ onPresenceChange = () => {}, onPlayingChange = () => {}, onRevision = null } = {}) {
  let home = null, live = false, mode = 'home', shelfId = '', sort = 'added';
  let focus = null, focusTimer = 0;
  let homeScroll = 0;           // 点进详情前海报墙滚到哪了，回来还在那
  let lib = { items: [], total: 0, loading: false, view: '', name: '' };
  let detail = null, detailSeason = null, prevMode = 'home';
  let searchTimer = 0, searchSeq = 0;
  let bringQ = '', bringSeq = 0, bringPoll = 0, bringBusy = false;
  // 搜片名输入框正打字时她 open/play：先记着，离开搜框后再做，别抢焦点冲掉正在打的字（）
  let pendingCommand = null;
  // 助手操纵用的状态版本：开播/暂停/切集/关都会加一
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

  const page = el('div', { class: 'sp-cin-page' });
  const scroller = el('div', { class: 'sp-cin-scroll' }, page);
  const root = el('section', { class: 'sp-cin-posture', 'aria-label': '放映厅', 'data-mode': 'home' }, stage, scroller);
  const player = createPlayer({
    onClose: () => {
      bump();
      onPlayingChange(false);
      onPresenceChange({ label: detail ? detail.name : '放映厅' });
      // 回来时刷新进度（看到哪儿、看完没）
      if (mode === 'detail' && detail) void openDetail(detail.id, { keep: true });
      else if (mode === 'home') void loadHome();
    },
    onStart: (info) => {
      bump();
      onPlayingChange(true);
      onPresenceChange({ label: `《${info.label}》` });
    },
    onControl: () => bump(),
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
    const go = () => { clearTimeout(focusTimer); focusTimer = setTimeout(() => setFocus(it), FOCUS_DWELL); };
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
    card.addEventListener('contextmenu', (e) => { e.preventDefault(); openCardMenu(e.clientX, e.clientY, menu(it)); });
    longPress(card, (x, y) => openCardMenu(x, y, menu(it)));
    const more = el('button', {
      type: 'button', class: 'sp-cin-more-btn', 'aria-label': `「${itemName(it)}」的更多操作`, title: '更多',
      onclick: (e) => { e.stopPropagation(); const r = e.currentTarget.getBoundingClientRect(); openCardMenu(r.right - 180, r.bottom + 6, menu(it)); },
    }, spIcon('more'));
    return el('div', { class: 'sp-cin-still-wrap' }, card, more);
  }

  const itemName = (it) => (it.type === 'Episode' ? `${it.series || ''} ${epShort(it)}`.trim() : it.name || '这一部');

  // —— 卡片上的小菜单：放在 body 上（横排会裁掉溢出的部分），Esc、点别处都收起 ——
  let cardMenu = null;
  function closeCardMenu() {
    if (!cardMenu) return;
    cardMenu.remove();
    cardMenu = null;
    document.removeEventListener('pointerdown', onMenuOutside, true);
    document.removeEventListener('keydown', onMenuKey, true);
  }
  function onMenuOutside(e) { if (cardMenu && !cardMenu.contains(e.target)) closeCardMenu(); }
  function onMenuKey(e) {
    if (!cardMenu) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopImmediatePropagation();     // 只收菜单，不顺带退回上一层
      closeCardMenu();
      return;
    }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      const btns = [...cardMenu.querySelectorAll('button[role="menuitem"]:not(:disabled)')];
      if (!btns.length) return;
      e.preventDefault();
      const cur = btns.indexOf(document.activeElement);
      const next = e.key === 'ArrowDown' ? (cur + 1) % btns.length : (cur <= 0 ? btns.length - 1 : cur - 1);
      btns[next]?.focus();
    }
  }
  function openCardMenu(x, y, items) {
    closeCardMenu();
    cardMenu = el('div', { class: 'sp-cin-menu is-pop', role: 'menu' },
      ...items.map(([label, run]) => el('button', { type: 'button', role: 'menuitem', onclick: () => { closeCardMenu(); void run(); } }, label)));
    document.body.append(cardMenu);
    const r = cardMenu.getBoundingClientRect();
    cardMenu.style.left = `${Math.round(Math.min(Math.max(8, x), window.innerWidth - r.width - 8))}px`;
    cardMenu.style.top = `${Math.round(Math.min(Math.max(8, y), window.innerHeight - r.height - 8))}px`;
    setTimeout(() => { if (cardMenu) document.addEventListener('pointerdown', onMenuOutside, true); }, 0);
    document.addEventListener('keydown', onMenuKey, true);
    cardMenu.querySelector('button')?.focus();
  }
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
  async function markPlayed(it, played, after = () => loadHome()) {
    const r = await post('/api/cinema/played', { id: it.id, played }).catch(() => null);
    if (!r?.ok) { toast('没标上，稍后再试', 'error'); return false; }
    toast(`「${itemName(it)}」${played ? '标成看过了' : '标成没看过了'}`, 'ok', {
      action: { label: '撤销', run: async () => { await post('/api/cinema/played', { id: it.id, played: !played }).catch(() => null); await after(); } },
    });
    await after();
    return true;
  }
  async function hideFromContinue(it, wrap) {
    const r = await post('/api/cinema/continue/hide', { id: it.id, hide: true }).catch(() => null);
    if (!r?.ok) { toast('没拿掉，稍后再试', 'error'); return; }
    if (home?.continue) home.continue = home.continue.filter((x) => x.id !== it.id);
    if (home?.continue?.length && wrap?.isConnected) wrap.remove(); else if (mode === 'home') renderHome();
    toast(`「${itemName(it)}」从继续观看拿掉了，进度还留着`, 'ok', {
      action: { label: '撤销', run: async () => { await post('/api/cinema/continue/hide', { id: it.id, hide: false }).catch(() => null); await loadHome(); } },
    });
  }
  const continueMenu = (it) => [
    [it.progress?.played ? '标成没看过' : '标成看过', () => markPlayed(it, !it.progress?.played)],
    ['从继续观看拿掉', () => hideFromContinue(it, document.querySelector(`.sp-cin-still-wrap[data-id="${CSS.escape(it.id)}"]`))],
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
        el('small', { class: 'num' }, it.type === 'Episode' ? epLabel(it) : (it.year || ''))) : null), it);
  }

  function openItem(it) {
    // 他自己点开：丢掉她寄存的操纵（）
    clearPendingCommand();
    if (it.type === 'Episode') { play(it.id); return; }
    void openDetail(it.id);
  }

  // —— 左边那一块：焦点这部片的 Logo、简介、按钮 ——
  const hero = el('section', { class: 'sp-cin-hero' });

  function setFocus(it) {
    if (!it || mode !== 'home') return;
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
        el('span', { class: 'sp-cin-aside num' }, [remainText(p), it.score].filter(Boolean).join(' · '))));
  }

  // —— 首页：上面是焦点这部片的大剧照和 Logo、简介、播放键（鼠标停在哪张上就换成哪部），
  // 下面是海报墙：一排页签（继续观看 + 各个库），选中的那一栏整面铺开、往下滚接着取。
  // 2026-11-16 起是「影院」样式（大剧照 + 横排）；2026-11-18 横排换成海报墙（横着滑不顺手），大剧照和悬停换背景留着。 ——
  const CONTINUE = '@continue';
  const catsNode = el('div', { class: 'sp-cin-cats is-wallhead', role: 'tablist', 'aria-label': '影视库' });
  const wallHost = el('div', { class: 'sp-cin-wall' });
  const contGrid = el('div', { class: 'sp-cin-grid is-stills' });
  const searchInput = el('input', { type: 'search', class: 'sp-cin-search', placeholder: '搜片名', 'aria-label': '搜影视库', enterkeyhint: 'search' });
  const searchBox = el('label', { class: 'sp-cin-searchbox' }, spIcon('search'), searchInput);

  /** 页签：有没看完的就多一栏「继续观看」，排最前 */
  function tabs() {
    const cont = home?.continue || [];
    return [...(cont.length ? [{ id: CONTINUE, name: '继续观看' }] : []), ...(home?.shelves || [])];
  }

  async function loadHome() {
    try {
      home = await api('/api/cinema');
    } catch (e) {
      if (mode === 'home') page.replaceChildren(el('p', { class: 'sp-cin-note' }, `影视库读不到：${e.message}`));
      return;
    }
    if (mode === 'home') renderHome();
  }

  function renderCats() {
    const inLibrary = shelfId !== CONTINUE;
    catsNode.replaceChildren(...[
      ...tabs().map((s) => el('button', {
        type: 'button', role: 'tab', class: `sp-cin-cat${s.id === shelfId ? ' is-active' : ''}`, 'aria-selected': String(s.id === shelfId),
        onclick: () => {
          if (shelfId !== s.id) { shelfId = s.id; renderCats(); renderWall(); }
          scroller.scrollTop = 0;
        },
      }, s.name)),
      inLibrary ? countNote : null,
      el('span', { class: 'sp-cin-gap' }),
      inLibrary ? sortNode : null,
      searchBox,
    ].filter(Boolean));
  }

  /** 选中的那一栏铺成墙：继续观看是剧照，各个库是海报 */
  function renderWall() {
    if (shelfId === CONTINUE) {
      lib = { items: [], total: 0, loading: false, view: '', name: '继续观看' };
      const cont = home?.continue || [];
      contGrid.replaceChildren(...cont.map((it) => { const w = still(it, { menu: continueMenu }); w.dataset.id = it.id; return w; }));
      wallHost.replaceChildren(contGrid);
      if (cont[0]) setFocus(cont[0]);
      onPresenceChange({ label: '放映厅' });
      return;
    }
    const s = (home?.shelves || []).find((x) => x.id === shelfId);
    lib = { items: [], total: 0, loading: false, view: shelfId, name: s?.name || '' };
    countNote.textContent = '';
    renderSorts();
    wallHost.replaceChildren(grid, more);
    onPresenceChange({ label: s ? `放映厅 · ${s.name}` : '放映厅' });
    void loadLibrary(true);
  }

  function renderHome() {
    setMode('home');
    if (!home) { page.replaceChildren(el('p', { class: 'sp-cin-note sp-cin-loading' }, '正在读影视库…')); return; }
    if (!home.connected) { page.replaceChildren(el('p', { class: 'sp-cin-note sp-cin-loading' }, home.detail || '还没接上影视库')); return; }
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
  const more = el('div', { class: 'sp-cin-more', 'aria-hidden': 'true' });
  const countNote = el('span', { class: 'sp-cin-count num' });
  const sortNode = el('div', { class: 'sp-cin-sorts', role: 'group', 'aria-label': '排序' });
  const io = new IntersectionObserver((entries) => {
    if (entries.some((e) => e.isIntersecting) && mode === 'home' && shelfId !== CONTINUE) void loadLibrary(false);
  }, { root: scroller, rootMargin: '600px 0px' });
  io.observe(more);

  function backLink(label, fn) {
    return el('button', { type: 'button', class: 'sp-cin-back', onclick: fn }, spIcon('chevronLeft'), label);
  }

  function renderSorts() {
    sortNode.replaceChildren(...SORTS.map(([id, name]) => el('button', {
      type: 'button', class: `sp-cin-cat is-small${sort === id ? ' is-active' : ''}`, 'aria-pressed': String(sort === id),
      onclick: () => { if (sort !== id) { sort = id; renderSorts(); void loadLibrary(true); } },
    }, name)));
  }

  async function loadLibrary(reset) {
    if (!lib.view) return;
    if (reset) { lib.items = []; lib.total = 0; lib.loading = false; grid.replaceChildren(); }
    if (lib.loading || (lib.items.length && lib.items.length >= lib.total)) return;
    lib.loading = true;
    const want = lib;
    try {
      const r = await api(`/api/cinema/library/${encodeURIComponent(want.view)}?sort=${sort}&offset=${want.items.length}&size=60`);
      if (want !== lib || mode !== 'home') return;
      if (!want.items.length && r.items[0]) setFocus(r.items[0]);   // 换到这个库：大剧照先落在第一部上
      want.items.push(...r.items);
      want.total = r.total;
      grid.append(...r.items.map((it) => poster(it, { caption: true })));
      countNote.textContent = `${want.total} 部`;
    } catch (e) {
      if (want === lib) countNote.textContent = `读不到：${e.message}`;
    } finally {
      if (want === lib) lib.loading = false;
    }
  }

  // —— 搜索 / 库外一键去下 ——
  searchInput.addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(runSearch, 320); });
  searchInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { clearTimeout(searchTimer); runSearch(); }
    if (e.key === 'Escape' && searchInput.value) {
      e.stopPropagation();
      searchInput.value = '';
      // 合上搜词：带上她寄存的 open/play（）
      leaveSearch({ flush: true });
    }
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

  /** 离开搜片名：flush 则补做她寄存的 open/play；说话栏 hush 传 flush:false（） */
  function leaveSearch({ flush = true } = {}) {
    clearTimeout(searchTimer);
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
      el('p', { class: 'sp-cin-empty-note' }, '去网上找源，转存后回来就能播。'),
      el('div', { class: 'sp-cin-acts' },
        el('button', { type: 'button', class: 'sp-cin-play', onclick: () => void openBring(q) },
          spIcon('download'), '去下载')));
  }

  async function runSearch() {
    const q = searchInput.value.trim();
    if (!q) { if (mode === 'search' || mode === 'bring') backHome(); return; }
    stopBringPoll();
    const seq = ++searchSeq;
    const needShell = mode !== 'search' || !page.contains(grid) || !page.querySelector('.sp-cin-libhead');
    setMode('search');
    if (needShell) {
      page.replaceChildren(searchHead(), grid);
      searchInput.focus();
    }
    grid.replaceChildren(el('p', { class: 'sp-cin-note' }, '在找…'));
    try {
      const r = await api(`/api/cinema/search?q=${encodeURIComponent(q)}`);
      if (seq !== searchSeq || mode !== 'search') return;
      if (!r.items.length) {
        grid.replaceChildren(emptyInLibrary(q));
        return;
      }
      const more = el('p', { class: 'sp-cin-empty-foot' },
        el('button', { type: 'button', class: 'sp-cin-textbtn', onclick: () => void openBring(q) }, '没找到想看的？去下载'));
      grid.replaceChildren(...r.items.map((it) => poster(it, { caption: true })), more);
      const first = r.items[0];
      if (first) setBackdrop(first.backdrop || first.poster, { poster: !first.backdrop });
    } catch (e) {
      if (seq === searchSeq && mode === 'search') {
        grid.replaceChildren(el('p', { class: 'sp-cin-note' }, `搜不了：${e.message}`));
      }
    }
  }

  function candidateRow(c, title) {
    const meta = [c.kind, c.size, c.date, c.channel].filter(Boolean).join(' · ');
    return el('div', { class: 'sp-cin-src' },
      el('div', { class: 'sp-cin-src-main' },
        el('b', {}, c.title || title),
        meta ? el('small', {}, meta) : null),
      el('button', {
        type: 'button', class: 'sp-cin-ghost', disabled: bringBusy ? '' : null,
        onclick: () => void saveBring(title, Number(c.pick) || 1, c.title || title),
      }, '下这份'));
  }

  function jobLine(j) {
    const st = j.status || '';
    const label = st === 'submitted' ? '已转存' : st === 'in_library' ? '已入库' : st === 'offline' ? '离线中' : st === 'duplicate' ? '已有' : st === 'failed' ? '失败' : st;
    return el('div', { class: 'sp-cin-job' },
      el('b', {}, j.title || ''),
      el('small', {}, [label, j.message, j.kind].filter(Boolean).join(' · ')));
  }

  async function openBring(q) {
    const title = (q || searchInput.value || '').trim();
    if (!title) return;
    bringQ = title;
    stopBringPoll();
    const seq = ++bringSeq;
    setMode('bring');
    searchInput.value = title;
    const body = el('div', { class: 'sp-cin-bring' });
    page.replaceChildren(
      el('header', { class: 'sp-cin-libhead' },
        backLink('搜索', () => { stopBringPoll(); setMode('search'); page.replaceChildren(searchHead(), grid); void runSearch(); }),
        el('h2', { class: 'sp-cin-libtitle' }, '去下载'), searchBox),
      body);
    body.replaceChildren(el('p', { class: 'sp-cin-note' }, `正在找「${title}」的源…`));
    try {
      const r = await api(`/api/cinema/media/sources?q=${encodeURIComponent(title)}`);
      if (seq !== bringSeq || mode !== 'bring') return;
      if (!r.ok) {
        body.replaceChildren(el('p', { class: 'sp-cin-note' }, r.error || '找不到源'));
        return;
      }
      const list = el('div', { class: 'sp-cin-srcs' });
      const jobsHost = el('div', { class: 'sp-cin-jobs', 'aria-live': 'polite' });
      if (!(r.candidates || []).length) {
        list.append(el('p', { class: 'sp-cin-note' }, '网上也没有合适的源'));
      } else {
        list.append(...r.candidates.map((c) => candidateRow(c, title)));
      }
      body.replaceChildren(
        el('p', { class: 'sp-cin-empty-note' }, r.hint || '挑一份转存，整理好后回来搜就能播。'),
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
      void refreshBringJobs(host).finally(() => scheduleBringPoll(host));
    }, 8000);
  }

  async function refreshBringJobs(host, { once = false } = {}) {
    if (!host?.isConnected) return;
    try {
      const r = await api(`/api/cinema/media/jobs?refresh=${once ? '0' : '1'}&limit=8`);
      if (!host.isConnected) return;
      const jobs = r.jobs || [];
      const offline = r.offline_tasks || [];
      if (!jobs.length && !offline.length) {
        if (once) host.replaceChildren();
        return;
      }
      const kids = [];
      if (jobs.length) {
        kids.push(el('p', { class: 'sp-cin-jobs-label' }, '最近任务'));
        kids.push(...jobs.slice(0, 6).map(jobLine));
      }
      if (offline.length) {
        kids.push(el('p', { class: 'sp-cin-jobs-label' }, '115 离线'));
        kids.push(...offline.slice(0, 4).map((t) => el('div', { class: 'sp-cin-job' },
          el('b', {}, t.name || ''),
          el('small', {}, [t.status, t.percent != null ? `${t.percent}%` : '', t.size].filter(Boolean).join(' · ')))));
      }
      if (r.offline_error) kids.push(el('p', { class: 'sp-cin-note' }, `离线队列读不到：${r.offline_error}`));
      host.replaceChildren(...kids);
    } catch (e) {
      if (once && host.isConnected) host.replaceChildren(el('p', { class: 'sp-cin-note' }, `任务读不到：${e.message}`));
    }
  }

  async function saveBring(title, pick, label) {
    if (bringBusy) return;
    bringBusy = true;
    page.querySelectorAll('.sp-cin-src .sp-cin-ghost').forEach((b) => { b.disabled = true; });
    try {
      const r = await api('/api/cinema/media/save', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title, pick }),
      });
      toast(r.ok ? `已提交「${label || title}」` : (r.error || r.message || '提交失败'), r.ok ? 'ok' : 'error');
      const host = page.querySelector('.sp-cin-jobs');
      if (host) void refreshBringJobs(host, { once: true });
    } catch (e) {
      toast(`提交失败：${e.message}`, 'error');
    } finally {
      bringBusy = false;
      page.querySelectorAll('.sp-cin-src .sp-cin-ghost').forEach((b) => { b.disabled = false; });
    }
  }

  function backHome({ fromSearchLeave = false } = {}) {
    stopBringPoll();
    // 从搜/下页回到首页且不是 leaveSearch 已处理时：也带上她寄存的操纵（）
    if (!fromSearchLeave && (mode === 'search' || mode === 'bring')) {
      flushPendingCommand();
    }
    if (!home) { renderHome(); void loadHome(); return; }
    renderHome();
    onPresenceChange({ label: '放映厅' });
  }

  // —— 一部剧 / 一部电影：背景就是它，下面剧集带剧照横排 ——
  async function openDetail(id, { keep = false } = {}) {
    // 他自己点详情：丢掉她寄存的操纵（）
    if (!keep) clearPendingCommand();
    if (!keep) {
      if (mode === 'home') homeScroll = scroller.scrollTop;
      prevMode = mode === 'detail' ? prevMode : mode;
      setMode('detail');
      page.replaceChildren(el('p', { class: 'sp-cin-note sp-cin-loading' }, '正在读…'));
    }
    let d;
    try {
      d = await api(`/api/cinema/item/${encodeURIComponent(id)}`);
    } catch (e) {
      if (mode === 'detail') page.replaceChildren(backLink('返回', () => closeDetail()), el('p', { class: 'sp-cin-note' }, `读不到：${e.message}`));
      return;
    }
    if (mode !== 'detail') return;
    const top = keep ? scroller.scrollTop : 0;
    detail = d;
    detailSeason = d.season_id || null;
    setBackdrop(d.backdrop || d.poster, { poster: !d.backdrop });
    renderDetail();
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
      if (shelfId === CONTINUE) renderWall();
      if (keep) setFocus(keep);      // 背景从详情那部换回点进去之前的那部
      scroller.scrollTop = homeScroll;
      syncDeep();
      onPresenceChange({ label: lib.name && shelfId !== CONTINUE ? `放映厅 · ${lib.name}` : '放映厅' });
    } else if (prevMode === 'search' || prevMode === 'bring') {
      setMode('search');
      page.replaceChildren(searchHead(), grid);
      if (searchInput.value.trim()) void runSearch();
    } else {
      backHome();
    }
    return true;
  }

  function renderDetail() {
    const d = detail;
    const count = d.type === 'Series' && d.child_count ? `${d.child_count} 季` : '';
    const meta = [d.year, d.score || (d.rating ? `★ ${Number(d.rating).toFixed(1)}` : ''), ...(d.genres || []).slice(0, 3),
      d.runtime ? `${Math.round(d.runtime / 60)} 分钟` : '', count].filter(Boolean).join(' · ');
    const acts = el('div', { class: 'sp-cin-acts' });
    if (d.type === 'Series') {
      const nxt = d.next;
      if (nxt) acts.append(el('button', { type: 'button', class: 'sp-cin-play', onclick: () => play(nxt.id) }, spIcon('play'),
        `${nxt.progress?.position ? '继续' : '播放'} ${epShort(nxt)}`));
      else if (d.episodes?.[0]) acts.append(el('button', { type: 'button', class: 'sp-cin-play', onclick: () => play(d.episodes[0].id) }, spIcon('play'), '从第一集看'));
      if (nxt && d.episodes?.[0] && d.episodes[0].id !== nxt.id) acts.append(el('button', { type: 'button', class: 'sp-cin-ghost', onclick: () => play(d.episodes[0].id) }, '从头看'));
    } else {
      acts.append(el('button', { type: 'button', class: 'sp-cin-play', onclick: () => play(d.id) }, spIcon('play'),
        d.progress?.position && !d.progress.played ? `继续 ${fmtTime(d.progress.position)}` : '播放'));
      if (d.progress?.position && !d.progress.played) acts.append(el('button', { type: 'button', class: 'sp-cin-ghost', onclick: () => play(d.id, { fromStart: true }) }, '从头放'));
      if (!hasNative() && d.playable === false) acts.append(el('span', { class: 'sp-cin-aside' }, `${d.why}，会交给 IINA`));
      else if (!hasNative() && d.image_subs_only) acts.append(el('span', { class: 'sp-cin-aside' }, '字幕是图片字幕，浏览器里显示不了'));
    }
    // 自己标看过 / 没看过（整部剧标的话每一集一起标），不用回 Emby 或 Infuse 去标
    const watched = Boolean(d.progress?.played);
    acts.append(el('button', { type: 'button', class: 'sp-cin-ghost', onclick: () => markPlayed(d, !watched, () => openDetail(d.id, { keep: true })) },
      d.type === 'Series' ? (watched ? '整部标成没看过' : '整部标成看过') : (watched ? '标成没看过' : '标成看过')));
    const parts = [
      backLink(prevMode === 'search' ? '搜索' : (prevMode === 'home' && lib.name ? lib.name : '放映厅'), () => closeDetail()),
      el('section', { class: 'sp-cin-hero is-detail' },
        d.logo ? el('img', { class: 'sp-cin-logo', src: d.logo, alt: d.name }) : el('h2', { class: 'sp-cin-title' }, d.name),
        d.original && d.original !== d.name ? el('p', { class: 'sp-cin-orig' }, d.original) : null,
        meta ? el('p', { class: 'sp-cin-kicker is-meta num' }, meta) : null,
        d.overview ? el('p', { class: 'sp-cin-ov is-long' }, d.overview) : null,
        acts,
        d.people?.length ? el('p', { class: 'sp-cin-people' }, d.people.join('、')) : null),
    ];
    if (d.type === 'Series') {
      parts.push(el('section', { class: 'sp-cin-rows is-detail' },
        (d.seasons || []).length > 1 || (d.seasons || [])[0]
          ? el('div', { class: 'sp-cin-cats', role: 'tablist', 'aria-label': '季' }, (d.seasons || []).map((s) => el('button', {
            type: 'button', role: 'tab', class: `sp-cin-cat${detailSeason === s.id ? ' is-active' : ''}`, 'aria-selected': String(detailSeason === s.id),
            onclick: () => pickSeason(s.id),
          }, s.name)))
          : null,
        el('div', { class: 'sp-cin-grid is-stills' }, (d.episodes || []).map(episodeCard))));
    }
    fill(page, parts);
    // 集数多的时候把下一集（或正在看的）滚到眼前
    const cur = page.querySelector('.sp-cin-ep.is-next');
    if (cur) requestAnimationFrame(() => cur.scrollIntoView({ block: 'nearest' }));
  }

  async function pickSeason(id) {
    if (!detail || detailSeason === id) return;
    detailSeason = id;
    try {
      const r = await api(`/api/cinema/episodes/${encodeURIComponent(detail.id)}/${encodeURIComponent(id)}`);
      if (!detail) return;
      detail.episodes = r.episodes;
      renderDetail();
    } catch (e) { toast(`这一季读不到：${e.message}`, 'warn'); }
  }

  function episodeCard(ep) {
    const p = ep.progress || {};
    const isNext = detail?.next?.id === ep.id;
    return el('button', { type: 'button', class: `sp-cin-ep${p.played ? ' is-played' : ''}${isNext ? ' is-next' : ''}`, onclick: () => play(ep.id) },
      el('span', { class: 'sp-cin-still-art' }, img(ep.still, 'sp-cin-img'), p.played ? null : bar(p.percent),
        p.played ? el('span', { class: 'sp-cin-badge is-done', title: '看过了' }, spIcon('check')) : null),
      el('span', { class: 'sp-cin-cap' },
        el('b', {}, `${Number.isInteger(ep.episode) ? `${ep.episode}. ` : ''}${ep.name}`),
        el('small', { class: 'num' }, [ep.runtime ? `${Math.round(ep.runtime / 60)} 分钟` : '', p.played ? '看过了' : remainText(p),
          !hasNative() && ep.playable === false ? ep.why : ''].filter(Boolean).join(' · '))));
  }

  function play(id, opts = {}) {
    // 他自己点播放：丢掉她寄存的操纵（）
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
    if (player.isOpen()) { player.close(); return true; }
    if (mode === 'detail') return closeDetail();
    if (mode === 'bring') {
      stopBringPoll();
      setMode('search');
      page.replaceChildren(searchHead(), grid);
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
      // 搜片名正打字：她 open/play 先寄存，别抢焦点冲掉正在打的字（）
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

  return {
    root,
    snapshot,
    command,
    invalidate() { bump(); },
    reveal() {
      live = true;
      if (!home) { renderHome(); void loadHome(); }
      onPresenceChange({ label: detail ? detail.name : '放映厅' });
    },
    conceal() { live = false; stopBringPoll(); clearPendingCommand(); },
    key,
    /** 按 /（本页速查）：和听歌搜歌、看图搜图一样，落到搜片名的框（docs/ux-ledger.md U07） */
    focusSearch() {
      if (player.isOpen()) player.close();
      if (mode !== 'home' && mode !== 'search') backHome();
      if (!page.contains(searchInput) && !root.contains(searchInput)) return false;
      try { searchBox.scrollIntoView({ block: 'center', behavior: 'smooth' }); } catch { /* ignore */ }
      searchInput.focus({ preventScroll: true });
      return true;
    },
    hasBackLayer: () => player.isOpen() || mode !== 'home',
    dismissBackLayer,
    isPlaying: () => player.isOpen(),
    /** 唤起说话栏时先关掉播放器（）；搜框有焦点时只丢掉 pending 不关搜框（，说话栏应被挡住） */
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
    dispose() { stopBringPoll(); clearPendingCommand(); io.disconnect(); player.dispose(); },
  };
}

// —————————————— 播放器 ——————————————

function createPlayer({ onClose, onStart, onControl = () => {} }) {
  let info = null, open = false, idleTimer = 0, lastSaved = 0, musicWas = false, nextTimer = 0, seq = 0;
  // 这一次实际看了多久（拖动跳过的不算），记进箱庭的观看记录；满 WATCH_MIN 秒才算看过
  let watchId = '', watched = 0, lastT = 0;
  // 在箱庭 Mac 应用里：交给外壳的原生播放器（mpv）放，这里只收它报来的进度（2026-11-16 用户选了「内置 mpv」）
  let nativeMode = false, nat = { pos: 0, dur: 0, paused: false };
  const curPos = () => (nativeMode ? nat.pos : video.currentTime) || 0;
  const curDur = () => (nativeMode ? nat.dur : video.duration) || info?.duration || 0;
  const video = el('video', { class: 'sp-cin-video', playsinline: true, preload: 'auto' });
  const title = el('p', { class: 'sp-cin-ptitle' });
  const top = el('div', { class: 'sp-cin-ptop' },
    el('button', { type: 'button', class: 'sp-cin-pbtn', 'aria-label': '关掉', onclick: () => close() }, spIcon('back')),
    title);
  const playBtn = el('button', { type: 'button', class: 'sp-cin-pplay', 'aria-label': '播放', onclick: () => toggle() }, spIcon('play'));
  const timeNow = el('span', { class: 'sp-cin-ptime num' }, '0:00');
  const timeAll = el('span', { class: 'sp-cin-ptime num' }, '0:00');
  const played = el('i', { class: 'is-played' });
  const buffered = el('i', { class: 'is-buffered' });
  const seek = el('input', { type: 'range', min: '0', max: '1000', step: '1', value: '0', class: 'sp-cin-seek', 'aria-label': '进度' });
  const track = el('div', { class: 'sp-cin-track' }, buffered, played, seek);
  const nextBtn = el('button', { type: 'button', class: 'sp-cin-pbtn', 'aria-label': '下一集', title: '下一集', hidden: true, onclick: () => playNext() }, spIcon('next'));
  const subsBtn = el('button', { type: 'button', class: 'sp-cin-pbtn', 'aria-label': '字幕', title: '字幕', onclick: () => toggleSubsMenu() }, spIcon('captions'));
  const subsMenu = el('div', { class: 'sp-cin-menu', role: 'menu', hidden: true });
  const pipBtn = el('button', { type: 'button', class: 'sp-cin-pbtn', 'aria-label': '画中画', title: '画中画', onclick: () => pip() }, spIcon('pip'));
  const fullBtn = el('button', { type: 'button', class: 'sp-cin-pbtn', 'aria-label': '全屏', title: '全屏（F）', onclick: () => fullscreen() }, spIcon('expand'));
  const bottom = el('div', { class: 'sp-cin-pbottom' },
    track,
    el('div', { class: 'sp-cin-prow' },
      playBtn,
      el('button', { type: 'button', class: 'sp-cin-pbtn', 'aria-label': '退 10 秒', title: '退 10 秒（←）', onclick: () => jump(-10) }, spIcon('rewind')),
      el('button', { type: 'button', class: 'sp-cin-pbtn', 'aria-label': '进 10 秒', title: '进 10 秒（→）', onclick: () => jump(10) }, spIcon('forward')),
      nextBtn,
      el('span', { class: 'sp-cin-ptimes' }, timeNow, el('span', { 'aria-hidden': 'true' }, ' / '), timeAll),
      el('span', { class: 'sp-cin-pspacer' }),
      el('span', { class: 'sp-cin-psubs' }, subsBtn, subsMenu),
      pipBtn, fullBtn));
  const notice = el('div', { class: 'sp-cin-notice', hidden: true, 'aria-live': 'polite' });
  const panel = el('div', { class: 'sp-cin-panel', hidden: true });
  const backdrop = el('img', { class: 'sp-cin-pbackdrop', alt: '', hidden: true });
  const root = el('div', { class: 'sp-cin-player', hidden: true, role: 'dialog', 'aria-modal': 'true', 'aria-label': '播放器' },
    backdrop, video, top, bottom, notice, panel);

  // —— 控制条显隐：动鼠标就出来，播着不动就藏 ——
  function poke() {
    root.classList.remove('is-idle');
    clearTimeout(idleTimer);
    if (!video.paused && subsMenu.hidden) idleTimer = setTimeout(() => root.classList.add('is-idle'), IDLE_MS);
  }
  // 点画面藏起控制条以后，手一抖不算：移动超过 6 像素才叫回来；点画面本身由下面的 click 管
  let hidAt = null;
  root.addEventListener('pointermove', (e) => {
    if (hidAt && Math.hypot(e.clientX - hidAt.x, e.clientY - hidAt.y) <= 6) return;
    hidAt = null;
    poke();
  });
  root.addEventListener('pointerdown', (e) => { if (e.target !== video) poke(); });
  // 2026-11-16 需求说明：「点击是隐藏和显示控件  空格是播放和再开」。点画面显示 / 藏起控制条，空格暂停 / 接着放
  video.addEventListener('click', () => {
    if (root.classList.contains('is-idle')) { poke(); return; }
    clearTimeout(idleTimer);
    root.classList.add('is-idle');
  });
  video.addEventListener('pointerdown', (e) => { if (!root.classList.contains('is-idle')) hidAt = { x: e.clientX, y: e.clientY }; });
  video.addEventListener('dblclick', () => fullscreen());

  function paint() {
    // 原生 mpv：进度/暂停以外壳回报的 nat 为准，不要读空的 <video>
    const d = curDur();
    const t = curPos();
    const paused = nativeMode ? Boolean(nat.paused) : video.paused;
    timeNow.textContent = fmtTime(t);
    timeAll.textContent = d ? fmtTime(d) : '–:––';
    if (!seek.matches(':active')) seek.value = d ? String(Math.round((t / d) * 1000)) : '0';
    played.style.width = d ? `${(t / d) * 100}%` : '0';
    let b = 0;
    if (!nativeMode) {
      for (let i = 0; i < video.buffered.length; i++) if (video.buffered.start(i) <= t + 1) b = Math.max(b, video.buffered.end(i));
    }
    buffered.style.width = d ? `${Math.min(100, (b / d) * 100)}%` : '0';
    playBtn.replaceChildren(spIcon(paused ? 'play' : 'pause'));
    playBtn.setAttribute('aria-label', paused ? '播放' : '暂停');
    root.classList.toggle('is-paused', paused);
  }
  for (const ev of ['timeupdate', 'progress', 'durationchange', 'play', 'pause', 'seeked']) video.addEventListener(ev, paint);
  video.addEventListener('waiting', () => root.classList.add('is-waiting'));
  for (const ev of ['playing', 'canplay', 'pause']) video.addEventListener(ev, () => root.classList.remove('is-waiting'));
  seek.addEventListener('input', () => {
    const d = curDur();
    if (d) {
      const t = (Number(seek.value) / 1000) * d;
      if (nativeMode) seekAbs(t);
      else { video.currentTime = t; paint(); }
    }
  });

  video.addEventListener('play', () => { poke(); if (musicPlayer.playing()) { musicWas = true; musicPlayer.command('pause'); } });
  video.addEventListener('pause', () => { poke(); void save(); });
  video.addEventListener('timeupdate', () => {
    const ct = video.currentTime || 0;
    const dt = ct - lastT;
    lastT = ct;
    if (!video.paused && dt > 0 && dt < 3) watched += dt;
    if (!video.paused && Math.abs(ct - lastSaved) >= SAVE_EVERY) void save();
  });
  video.addEventListener('seeked', () => { lastT = video.currentTime || 0; });
  video.addEventListener('ended', () => { void save(true); showNext(); });
  video.addEventListener('error', () => {
    if (!open) return;
    const code = video.error?.code;
    fail(code === 4 ? '浏览器放不了这个文件的格式' : code === 2 ? '网络断了，片子没拉下来' : '片子放不了');
  });

  // 看片时别处让音乐响了（顶栏胶囊、媒体键、助手放歌）：片子停下，关掉时也不再替它接着放
  const onMusic = () => {
    if (!open || video.paused) return;
    if (musicPlayer.playing()) { musicWas = false; video.pause(); }
  };
  window.addEventListener('nijika-music-change', onMusic);
  // 关网页、刷新：记下看到哪儿（keepalive 让请求在页面关掉后也发得出去）
  const onHide = () => { if (open && info) void save(false, true); };
  window.addEventListener('pagehide', onHide);

  function say(text, ms = 5000) {
    notice.replaceChildren(...[text].flat());
    notice.hidden = false;
    clearTimeout(say.t);
    if (ms) say.t = setTimeout(() => { notice.hidden = true; }, ms);
  }

  async function save(ended = false, keepalive = false) {
    if (!info || !open) return;
    const d = curDur();
    const t = curPos();
    if (t < 5 && !ended) return;              // 刚开头就关掉：不动原来的进度
    lastSaved = t;
    const finished = ended || (d > 0 && t / d >= DONE_SHARE);
    try {
      const body = { id: info.id, seconds: Math.round(t * 10) / 10, finished };
      if (watchId && (watched >= WATCH_MIN || finished)) Object.assign(body, { watch: watchId, watched: Math.round(watched) });
      await post('/api/cinema/progress', body, keepalive);
    } catch { /* 没写上：下一次再写 */ }
  }

  async function openItem(id, { fromStart = false } = {}) {
    const my = ++seq;
    clearTimeout(nextTimer);
    // 播放器起来：先收起说话栏；她操纵播放也同口径（）
    try { window.dispatchEvent(new CustomEvent('hakoniwa:dismiss-speak-bar')); } catch { /* ignore */ }
    if (!open) {
      open = true;
      root.hidden = false;
      document.documentElement.classList.add('is-cin-playing');
    }
    panel.hidden = true;
    notice.hidden = true;
    subsMenu.hidden = true;
    title.textContent = '正在准备…';
    video.removeAttribute('src');
    video.replaceChildren();
    video.load();
    root.classList.add('is-waiting');
    try {
      info = await api(`/api/cinema/play/${encodeURIComponent(id)}`);
    } catch (e) {
      if (my !== seq) return;
      info = null;
      fail(`读不到这一集：${e.message}`);
      return;
    }
    if (my !== seq) return;
    if (fromStart) info = { ...info, start: 0 };     // 详情页点「从头放」：不接着上次的位置
    title.textContent = info.label;
    nextBtn.hidden = !info.next;
    backdrop.hidden = !info.backdrop;
    if (info.backdrop) backdrop.src = info.backdrop;
    // 杜比视界 Profile 5 没有 HDR10 兼容层，Mac 应用里的 mpv 颜色会偏（IINA 一样），建议交给 Infuse（2026-11-16 做 HDR 时查出）
    if (hasNative() && info.external && info.dv_profile === 5) { dvPanel(my); return; }
    if (hasNative() && info.external) { void nativeStart(my); return; }
    if (info.playable === false) { fail(info.why, { canTry: true }); return; }
    start();
  }

  function dvPanel(my) {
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

  /** 交给 Mac 应用的 mpv：外挂字幕（.ass / .srt）先取来文字一起交过去；内嵌字幕、音轨 mpv 自己读。 */
  async function nativeStart(my) {
    nativeMode = true;
    root.hidden = true;
    video.removeAttribute('src');
    video.load();
    const startAt = info.start && (!info.duration || info.start < info.duration - 30) ? info.start : 0;
    lastSaved = startAt; watchId = newWatchId(); watched = 0; lastT = startAt;
    nat = { pos: startAt, dur: info.duration || 0, paused: false };
    const subs = [];
    for (const s of (info.subtitles || []).filter((x) => x.external)) {
      const ext = ['ass', 'ssa'].includes(s.codec) ? 'ass' : 'srt';
      try {
        const r = await fetch(`/api/cinema/sub/${encodeURIComponent(info.id)}/${encodeURIComponent(info.source)}/${s.index}.${ext}`, { credentials: 'same-origin' });
        if (r.ok) subs.push({ label: s.label, lang: s.lang, ext, text: await r.text() });
      } catch { /* 这一条字幕取不到：其余照放 */ }
    }
    if (my !== seq || !info) return;
    if (musicPlayer.playing()) { musicWas = true; musicPlayer.command('pause'); }
    window.webkit.messageHandlers.hkShell.postMessage({ cinema: {
      action: 'play', id: info.id, url: info.external, title: info.label, start: startAt, hasNext: Boolean(info.next), subtitles: subs,
    } });
    onStart(info);
  }

  /** 原生播放器报来的：time（每秒）/ ended / next / closed / error。进度照旧写回 Emby、记观看。 */
  window.__hkCinemaEvent = (e) => {
    if (!nativeMode || !open || !info || !e) return;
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
      if (info.next) void openItem(info.next.id);
      else window.webkit.messageHandlers.hkShell.postMessage({ cinema: { action: 'close' } });
    } else if (e.type === 'next') {
      playNext();
    } else if (e.type === 'closed') {
      void save(Boolean(e.ended));
      finishClose();
    } else if (e.type === 'error') {
      nativeMode = false;
      root.hidden = false;
      fail(e.message || e.error || '内置播放器打不开这个片子');
    }
  };

  function start() {
    panel.hidden = true;
    lastSaved = info.start || 0;
    watchId = newWatchId();
    watched = 0;
    lastT = info.start || 0;
    video.replaceChildren(...(info.subtitles || []).map((s, i) => el('track', {
      kind: 'subtitles', label: s.label, srclang: s.lang || 'und',
      src: `/api/cinema/sub/${encodeURIComponent(info.id)}/${encodeURIComponent(info.source)}/${s.index}.vtt`,
      default: i === 0 ? true : null,
    })));
    video.src = `/api/cinema/stream/${encodeURIComponent(info.id)}/${encodeURIComponent(info.source)}?c=${encodeURIComponent(info.container)}`;
    const startAt = info.start && (!info.duration || info.start < info.duration - 30) ? info.start : 0;
    if (startAt) video.currentTime = startAt;
    video.play().catch(() => { root.classList.remove('is-waiting'); paint(); });
    onStart(info);
    const hints = [];
    if (startAt) hints.push(el('span', {}, `从 ${fmtTime(startAt)} 接着放`), el('button', { type: 'button', class: 'sp-cin-link', onclick: () => { video.currentTime = 0; notice.hidden = true; } }, '从头放'));
    if (info.why) hints.push(el('span', {}, info.why));
    if (info.image_subs_only) hints.push(el('span', {}, '这个片子只有图片字幕，浏览器显示不了'), el('button', { type: 'button', class: 'sp-cin-link', onclick: () => handOff('iina') }, '用 IINA 看'));
    if (hints.length) say(hints, 7000);
    setTimeout(() => applySubs(info.subtitles?.length ? 0 : -1), 0);
    poke();
  }

  /** 放不了：写原因，交给 IINA / Infuse；格式不确定的还可以在浏览器里硬试。 */
  function fail(why, { canTry = false } = {}) {
    root.classList.remove('is-waiting');
    video.pause();
    const ext = info?.external || '';
    panel.replaceChildren(...[
      el('p', { class: 'sp-cin-panel-why' }, why || '浏览器放不了'),
      el('div', { class: 'sp-cin-acts' },
        ext ? el('button', { type: 'button', class: 'sp-cin-play', onclick: () => { handOff('iina'); void save(); } }, spIcon('play'), '用 IINA 播放') : null,
        ext ? el('button', { type: 'button', class: 'sp-cin-ghost', onclick: () => handOff('infuse') }, '用 Infuse') : null,
        canTry ? el('button', { type: 'button', class: 'sp-cin-ghost', onclick: () => start() }, '还是在这里试试') : null,
        el('button', { type: 'button', class: 'sp-cin-ghost', onclick: () => close() }, '关掉')),
      ext ? null : el('p', { class: 'sp-cin-panel-note' }, '这一项没有能交给外部播放器的地址'),
    ].filter(Boolean));   // replaceChildren 不跳过 null，会把它写成字
    panel.hidden = false;
    root.classList.remove('is-idle');
  }

  /** 交给 IINA / Infuse：打开它，再在箱庭记一笔「交给外部放了」（看了多久那边不告诉我们）。 */
  function handOff(app) {
    if (!info?.external) { openExternal(app, ''); return; }
    openExternal(app, info.external);
    post('/api/cinema/opened', { id: info.id, watch: newWatchId(), player: app }).catch(() => {});
  }

  function applySubs(index) {
    const tracks = [...video.textTracks];
    tracks.forEach((t, i) => { t.mode = i === index ? 'showing' : 'disabled'; });
    subsBtn.classList.toggle('is-on', index >= 0);
    subsBtn.hidden = !tracks.length;
  }

  function toggleSubsMenu() {
    if (!subsMenu.hidden) { subsMenu.hidden = true; poke(); return; }
    const tracks = [...video.textTracks];
    const cur = tracks.findIndex((t) => t.mode === 'showing');
    const item = (label, i) => el('button', {
      type: 'button', role: 'menuitemradio', 'aria-checked': String(cur === i), class: cur === i ? 'is-on' : '',
      onclick: () => { applySubs(i); subsMenu.hidden = true; poke(); },
    }, label);
    subsMenu.replaceChildren(item('关', -1), ...tracks.map((t, i) => item(t.label || `字幕 ${i + 1}`, i)));
    subsMenu.hidden = false;
    clearTimeout(idleTimer);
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
    if (video.paused) video.play().catch(() => {}); else video.pause();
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
    if (video.paused) { video.play().catch(() => {}); onControl(); }
  }

  function seekAbs(sec) {
    if (!info) return;
    const d = curDur();
    const t = Math.max(0, Math.min(d ? d - 1 : Infinity, Number(sec) || 0));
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
  }

  /** 切字幕 / 音轨：网页用 textTracks；原生交给外壳 mpv（A/C 同款）。 */
  function cycleSub() {
    if (!info) return;
    if (nativeMode) {
      window.webkit.messageHandlers.hkShell.postMessage({ cinema: { action: 'cycle_sub' } });
      onControl();
      return;
    }
    const n = video.textTracks.length;
    if (!n) { say('没有字幕', 1200); return; }
    const cur = [...video.textTracks].findIndex((t) => t.mode === 'showing');
    applySubs(cur + 1 >= n ? -1 : cur + 1);
    onControl();
  }

  function cycleAudio() {
    if (!info) return;
    if (nativeMode) {
      window.webkit.messageHandlers.hkShell.postMessage({ cinema: { action: 'cycle_audio' } });
      onControl();
      return;
    }
    say('浏览器里切不了音轨，Mac 应用里可以', 2500);
  }

  function fullscreen() {
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    else root.requestFullscreen?.().catch(() => {});
  }
  document.addEventListener('fullscreenchange', () => {
    fullBtn.replaceChildren(spIcon(document.fullscreenElement ? 'shrink' : 'expand'));
  });

  function pip() {
    if (document.pictureInPictureElement) document.exitPictureInPicture().catch(() => {});
    else video.requestPictureInPicture?.().catch(() => toast('这个片子开不了画中画', 'warn'));
  }

  function showNext() {
    if (!info?.next) { close(); return; }
    let left = NEXT_COUNTDOWN;
    const nxt = info.next;
    const tick = () => {
      say([el('span', {}, `${left} 秒后放 ${nxt.label}`),
        el('button', { type: 'button', class: 'sp-cin-link', onclick: () => playNext() }, '现在放'),
        el('button', { type: 'button', class: 'sp-cin-link', onclick: () => { clearTimeout(nextTimer); notice.hidden = true; } }, '不了')], 0);
      if (left-- <= 0) { playNext(); return; }
      nextTimer = setTimeout(tick, 1000);
    };
    tick();
  }

  function playNext() {
    if (!info?.next) return;
    clearTimeout(nextTimer);
    void save(nativeMode ? false : video.ended);
    onControl();
    void openItem(info.next.id);
  }

  function close() {
    if (!open) return;
    // 原生播放器在放：请它关，它关好以后报 closed，再由 finishClose 收尾
    if (nativeMode) { window.webkit.messageHandlers.hkShell.postMessage({ cinema: { action: 'close' } }); return; }
    void save(video.ended);
    finishClose();
  }

  function finishClose() {
    if (!open) return;
    clearTimeout(nextTimer);
    nativeMode = false;
    seq++;
    open = false;
    if (document.fullscreenElement === root) document.exitFullscreen().catch(() => {});
    if (document.pictureInPictureElement === video) document.exitPictureInPicture().catch(() => {});
    video.pause();
    video.removeAttribute('src');
    video.replaceChildren();
    video.load();
    root.hidden = true;
    document.documentElement.classList.remove('is-cin-playing');
    const was = info;
    info = null;
    if (musicWas) { musicWas = false; musicPlayer.command('resume'); }
    onClose(was);
  }

  /** 播放器的键：空格/K 暂停，←→ 退进 10 秒，F 全屏，M 静音，C 字幕，N 下一集。用掉了返回 true。 */
  function key(e) {
    if (!open || nativeMode || e.metaKey || e.ctrlKey || e.altKey) return false;
    const k = e.key;
    const take = () => { e.preventDefault(); e.stopImmediatePropagation(); poke(); return true; };
    if (k === ' ' || k === 'k' || k === 'K') { toggle(); return take(); }
    if (k === 'ArrowLeft') { jump(e.shiftKey ? -30 : -10); return take(); }
    if (k === 'ArrowRight') { jump(e.shiftKey ? 30 : 10); return take(); }
    if (k === 'ArrowUp') { video.volume = Math.min(1, video.volume + 0.1); say(`音量 ${Math.round(video.volume * 100)}%`, 1200); return take(); }
    if (k === 'ArrowDown') { video.volume = Math.max(0, video.volume - 0.1); say(`音量 ${Math.round(video.volume * 100)}%`, 1200); return take(); }
    if (k === 'f' || k === 'F') { fullscreen(); return take(); }
    if (k === 'm' || k === 'M') { video.muted = !video.muted; say(video.muted ? '静音' : '有声音了', 1200); return take(); }
    if (k === 'c' || k === 'C') { const n = video.textTracks.length; if (n) { const cur = [...video.textTracks].findIndex((t) => t.mode === 'showing'); applySubs(cur + 1 >= n ? -1 : cur + 1); } return take(); }
    if (k === 'n' || k === 'N') { playNext(); return take(); }
    if (/^[0-9]$/.test(k)) return take();       // 数字键在播放器里不切页
    return false;
  }

  // 焦点在播放键上时：keydown 已当作播放/暂停，浏览器还会在 keyup 时再点一次按钮，状态被抵消（听歌页同修）
  const onKeyUp = (e) => {
    if (!open || e.key !== ' ') return;
    const t = e.target;
    if ((t?.tagName || '').toLowerCase() === 'button' && root.contains(t)) e.preventDefault();
  };
  document.addEventListener('keyup', onKeyUp, true);

  document.body.append(root);

  return {
    open: openItem,
    close,
    isOpen: () => open,
    toggle,
    pause,
    resume,
    seek: seekAbs,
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
      close();
      document.removeEventListener('keyup', onKeyUp, true);
      window.removeEventListener('nijika-music-change', onMusic);
      window.removeEventListener('pagehide', onHide);
      root.remove();
    },
  };
}
