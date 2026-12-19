// 音乐人页（2026-11-18）：骨架照音栖的歌手页（大照片渐隐进页面、名字、播放和收藏；下面「歌曲 / 专辑」两栏，歌曲能按常听、热门、最新排），
// 内容是曲库加网易云、QQ、酷我、YouTube Music 四家去重后的全集（服务端 music_artist 合的，同一首只出一条，曲库有的用曲库那首）。
// 先画曲库，再补网易云和 QQ 的作品，最后补上酷我和 YT Music 搜出来的：不用干等最慢的那家。

import { el, api, post, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { isFullscreenEscape } from './space-back.js';
import { musicPlayer, mmss } from '../views/os-music.js';
import { chip, iconBtn, coverImg, toggleStar, openSongMenu, coverTint, FALLBACK_COVER, albumLinkNode, filterPlayableList, songRowKeyboard } from './music-parts.js';
import { SOURCE_SHORT, openSourceSwitcher, trackMenuExtras, createTtlCache } from './music-online.js';

const artistCache = createTtlCache(90_000, 30);
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('hk-music-star-change', () => { artistCache.invalidate(); });
}
const ARTIST_TRACK_BATCH = 120;
let artistViewCount = 0;

const SRC_ORDER = ['local', 'netease', 'qq', 'kuwo', 'youtube'];
const SRC_NAME = { local: '曲库', netease: '网易云', qq: 'QQ', kuwo: '酷我', youtube: 'YT Music' };
const LINKABLE = ['netease', 'qq'];
const SORTS = [['plays', '常听'], ['hot', '热门'], ['new', '最新']];
const KINDS = [['all', '全部'], ['local', '曲库里的'], ['专辑', '专辑'], ['EP', 'EP'], ['单曲', '单曲']];
// 演绎类型：同一首的几份里有哪种就归进哪一栏；在那一栏里点歌放的就是那一份（比如 MV 栏放上传的 MV）
const FORMS = [['all', '全部作品'], ['mv', 'MV'], ['cover', '翻唱'], ['live', '现场']];

const isOnline = (s) => String(s?.id || '').startsWith('online:');
const shortDate = (d) => (String(d || '').length > 7 ? String(d).slice(0, 7).replace('-', '.') : String(d || ''));
// 放进队列的是干净的歌：去掉页面自己用的字段，免得队列存一大串
const plain = (s) => { const { _variants, sources, plays, hot, inLibrary, forms, ...rest } = s; return rest; };
const formsOf = (s) => s.forms || [s.form || 'song'];

function sortSongs(list, how) {
  const date = (s) => String(s.releaseDate || '');
  const out = list.slice();
  if (how === 'hot') out.sort((a, b) => (a.hot ?? 1e4) - (b.hot ?? 1e4) || (b.plays || 0) - (a.plays || 0) || date(b).localeCompare(date(a)));
  else if (how === 'new') out.sort((a, b) => date(b).localeCompare(date(a)) || (a.hot ?? 1e4) - (b.hot ?? 1e4));
  else out.sort((a, b) => (b.plays || 0) - (a.plays || 0) || (a.hot ?? 1e4) - (b.hot ?? 1e4) || date(b).localeCompare(date(a)));
  return out;
}

/**
 * spec：{ library: 曲库歌手编号 } | { online: { provider, id, title } }（从网上点进来） | { name }（点歌手名进来）。
 * ctx：navigate、backBtn、menuContext、nowId()、refreshBadge。
 */
export async function artistPage(spec, ctx) {
  const { navigate } = ctx;
  let libId = spec.library || '';
  let online = spec.online || null;
  const askedName = spec.name || online?.title || online?.name || '';
  if (!libId && askedName) {
    // 曲库里有同一位就按曲库那位开（网上点进来的也是），曲库没有才只看网上的
    const lkKey = `lookup:${askedName}`;
    let r = artistCache.get(lkKey);
    if (r === undefined) {
      r = await api(`/api/music/artist-lookup?name=${encodeURIComponent(askedName)}`).catch(() => null);
      if (r) artistCache.set(lkKey, r);
    }
    if (r?.library) libId = r.library.id;
    else if (!online && r?.online) online = { provider: r.online.provider, id: r.online.id, title: r.online.name };
  }
  if (!libId && !online) {
    return [ctx.backBtn(), el('div', { class: 'spm-head' }, el('div', {}, el('h1', {}, askedName || '歌手'), el('p', {}, '曲库和网易云、QQ、酷我、YouTube Music 上都没找到这位歌手。')))];
  }
  let lib = null;
  if (libId) {
    const libKey = `lib:${libId}`;
    lib = artistCache.get(libKey);
    if (lib === undefined) {
      lib = await api(`/api/music/artist-page/${encodeURIComponent(libId)}`);
      if (lib) artistCache.set(libKey, lib);
    }
  }

  const st = {
    name: lib?.artist?.name || askedName || '歌手',
    starred: Boolean(lib?.artist?.starred),
    songs: lib?.songs || [],
    albums: lib?.albums || [],
    stats: lib?.stats || null,
    bio: lib?.bio || '',
    photo: lib?.photo || '',
    links: lib?.links || {},
    latest: null,
    phase: 'library',            // library → catalog（网易云、QQ 到了）→ all（四家都到了）；failed：网上这会儿取不到
    loadingMore: false,
    failedStage: '',
    tab: 'songs',
    sort: (lib?.songs || []).some((s) => s.plays) ? 'plays' : 'hot',
    src: 'all',
    form: 'all',
    kind: 'all',
  };

  // ---------- 头部：照片、名字、播放 ----------
  const photo = el('div', { class: 'spa-photo', 'aria-hidden': 'true' });
  const avatar = el('span', { class: 'spa-avatar', hidden: true });
  const title = el('h1', {}, st.name);
  const meta = el('p', { class: 'spa-meta' });
  const sourceStatus = el('span', { role: 'status', class: 'spa-source-copy' });
  const retrySources = el('button', { type: 'button', class: 'spm-link spa-source-retry', hidden: true,
    onclick: () => { if (st.failedStage) void loadOnline(true, st.failedStage === 'all'); },
  }, '重试来源');
  const sourceStrip = el('div', { class: 'spa-source-strip' }, sourceStatus, retrySources);
  const heart = libId ? iconBtn('heart', '收藏歌手', () => void toggleArtist(), `spa-heart${st.starred ? ' is-on' : ''}`) : null;
  if (heart) heart.title = st.starred ? '取消收藏歌手' : '收藏歌手';
  heart?.setAttribute('aria-pressed', String(st.starred));
  heart?.setAttribute('aria-disabled', 'false');
  let savingStar = false;
  const more = iconBtn('more', '对应的网上歌手', (e) => openLinks(e.currentTarget));
  const actions = el('div', { class: 'spm-row' },
    chip('播放', 'play', () => playList(false), 'spm-chip-primary'),
    chip('随机', 'shuffle', () => playList(true)),
    heart, more);
  const back = ctx.backBtn();
  const root = el('div', { class: 'spa-page' },
    el('header', { class: 'spa-hero' }, photo,
      back ? el('div', { class: 'spa-back' }, back) : null,
      el('div', { class: 'spa-id' }, avatar, el('div', { class: 'spa-name' }, title, meta, sourceStrip, actions))));
  const tabsEl = el('nav', { class: 'spa-tabs', role: 'tablist', 'aria-label': '歌手页' });
  const panelId = `spa-works-${++artistViewCount}`;
  const body = el('div', { class: 'spa-body', id: panelId, role: 'tabpanel' });
  root.append(tabsEl, body);

  let photoNow = '';
  const failedPhotos = new Set();
  let albumFailures = 0;
  function setPhoto(cover, { blur = false } = {}) {
    const key = `${blur ? 'album' : 'portrait'}:${cover}`;
    if (!cover || failedPhotos.has(key)) return false;
    if (key === photoNow) return true;
    photoNow = key;
    root.style.removeProperty('--spa-tint');
    // 模糊底图后续要做 blur(42px)，降为 size=120 体积缩百倍观感一致
    const img = coverImg({ coverArt: cover }, blur ? 120 : 1200, '', '');
    img.loading = 'eager';
    img.addEventListener('error', () => {
      if (photoNow !== key) return;
      failedPhotos.add(key);
      if (blur) albumFailures++;
      photoNow = '';
      photo.replaceChildren();
      root.classList.remove('has-photo');
      fallbackPhoto();
    }, { once: true });
    img.addEventListener('load', () => {
      if (img.src.endsWith(FALLBACK_COVER)) return;
      coverTint(img.src).then((c) => { if (c && photoNow === key) root.style.setProperty('--spa-tint', c); });
    }, { once: true });
    photo.classList.toggle('is-blur', blur);
    root.classList.toggle('has-photo', !blur);
    photo.replaceChildren(img);
    return true;
  }
  // 歌手照片读不到时，优先用曲库专辑底图；坏图同页不重试，
  // 并限制候选次数，别为了装饰背景顺着整张专辑表发请求。
  function fallbackPhoto() {
    if (libId) {
      avatar.hidden = false;
      if (!avatar.firstChild) avatar.append(coverImg({ coverArt: `ar-${libId}` }, 300, '', st.name));
    }
    if (photoNow.startsWith('album:') || albumFailures >= 3) return;
    const coverOf = (album) => album.coverArt || album.imageId;
    const available = (album) => coverOf(album) && !failedPhotos.has(`album:${coverOf(album)}`);
    const a = st.albums.find((x) => x.inLibrary && available(x)) || st.albums.find(available);
    if (a) setPhoto(coverOf(a), { blur: true });
  }
  const choosePhoto = () => {
    if (st.photo && setPhoto(st.photo)) avatar.hidden = true;
    else if (st.photo || st.phase !== 'library' || !libId) fallbackPhoto();
  };

  function paintMeta() {
    const s = st.stats || { songs: st.songs.length, inLibrary: st.songs.filter((x) => x.inLibrary).length, plays: 0, albums: st.albums.length };
    const merged = st.phase === 'catalog' || st.phase === 'all';
    const bits = [
      merged ? `已汇总 ${s.songs} 首` : (libId ? `曲库里 ${s.inLibrary} 首` : `${s.songs} 首`),
      merged && s.inLibrary ? `曲库里有 ${s.inLibrary} 首` : '',
      `${s.albums} 张专辑`,
      s.plays ? `听过 ${s.plays} 次` : '',
    ].filter(Boolean);
    const busy = !st.failedStage && (st.phase === 'library' || st.phase === 'catalog')
      ? el('span', { class: 'spa-busy' }, el('span', { class: 'spm-spin', 'aria-hidden': 'true' }), st.phase === 'library' ? '正在汇总四家的作品' : '还在补酷我和 YT Music')
      : null;
    const partial = st.phase === 'all' && st.partial && !st.failedStage ? el('span', { class: 'spa-busy' }, '部分网上来源未补齐，可稍后再打开') : null;
    const failed = st.failedStage
      ? el('span', { class: 'spa-busy' }, st.phase === 'catalog' || st.phase === 'all' ? '部分网上来源未补齐' : '网上作品暂时取不到')
      : null;
    meta.textContent = bits.join(' · ');
    // Reserve one shared slot so a late failure or recovery cannot move the
    // artist name, playback buttons, or works tabs beneath someone's pointer.
    sourceStatus.replaceChildren(...[busy, partial, failed].filter(Boolean));
    // While retrying, keep a focused button in place. Move only if the user
    // still has focus there when the missing sources actually arrive.
    const retrying = retrySources.getAttribute('aria-disabled') === 'true';
    retrySources.hidden = !st.failedStage && !retrying;
    if (retrying) retrySources.textContent = '正在重试…';
    else retrySources.textContent = '重试来源';
  }

  // ---------- 两栏 ----------
  const tabModels = [['songs', '歌曲', () => st.songs.length], ['albums', '专辑', () => st.albums.length], ['about', '简介', null]];
  const tabNodes = new Map(tabModels.map(([id, label, count]) => {
    const number = count && el('small', { class: 'num' });
    const button = el('button', {
      type: 'button', id: `${panelId}-${id}`, role: 'tab', class: 'spa-tab', 'aria-controls': panelId,
      onclick: () => activateTab(id),
    }, label, number);
    return [id, { button, number, count }];
  }));
  function activateTab(id) {
    if (st.tab !== id) { st.tab = id; paintTabs(); paintBody(); }
  }
  function paintTabs() {
    for (const [id, {button, number, count}] of tabNodes) {
      if (id === 'about' && !st.bio) continue;
      if (!button.parentNode) tabsEl.append(button);
      const selected = st.tab === id;
      button.classList.toggle('is-on', selected);
      button.setAttribute('aria-selected', String(selected));
      button.tabIndex = selected ? 0 : -1;
      if (number) number.textContent = String(count());
      if (selected) body.setAttribute('aria-labelledby', button.id);
    }
  }
  tabsEl.addEventListener('keydown', (event) => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const tabs = [...tabsEl.children];
    const i = tabs.indexOf(event.target);
    if (i < 0) return;
    const j = ({
      ArrowLeft: (i + tabs.length - 1) % tabs.length,
      ArrowRight: (i + 1) % tabs.length,
      Home: 0,
      End: tabs.length - 1,
    })[event.key];
    if (j == null) return;
    event.preventDefault();
    event.stopPropagation();
    tabs[j].focus();
    tabs[j].click();
  });

  const counts = () => {
    const n = { all: st.songs.length };
    for (const s of st.songs) for (const p of s.sources || [isOnline(s) ? s.provider : 'local']) n[p] = (n[p] || 0) + 1;
    return n;
  };
  // 选了某种演绎时，这一条换成那一份（歌名、封面、音源都用它的），别的几份照样留着能切
  const asForm = (s) => {
    if (st.form === 'all' || (s.form || 'song') === st.form) return s;
    const v = (s._variants || []).find((x) => x.form === st.form);
    return v ? { ...s, ...plain(v), inLibrary: !isOnline(v), _variants: s._variants, sources: s.sources, forms: s.forms } : s;
  };
  const formCounts = () => {
    const n = {};
    for (const s of st.songs) for (const f of formsOf(s)) n[f] = (n[f] || 0) + 1;
    return n;
  };
  const visibleSongs = () => sortSongs(st.songs
    .filter((s) => (st.src === 'all' || (s.sources || []).includes(st.src)) && (st.form === 'all' || formsOf(s).includes(st.form)))
    .map(asForm), st.sort);

  function seg(items, cur, pick, label) {
    return el('div', { class: 'spm-src-tabs', role: 'tablist', 'aria-label': label },
      ...items.map(([id, name, n]) => el('button', {
        type: 'button', role: 'tab', class: `spm-src-tab${cur === id ? ' is-active' : ''}`, 'aria-selected': String(cur === id),
        'data-artist-filter': `${label}:${id}`, onclick: () => pick(id),
      }, name, n != null ? el('span', { class: 'num' }, String(n)) : null)));
  }

  function latestRow() {
    const a = st.latest;
    if (!a) return null;
    return el('button', { type: 'button', class: 'spa-latest', onclick: () => openAlbum(a) },
      coverImg(a, 120, '', ''),
      el('span', {}, el('small', {}, ['最新发行', a.releaseDate, a.kind].filter(Boolean).join(' · ')), el('strong', {}, a.name || a.title || '')),
      spIcon('chevronRight'));
  }

  function songRow(s, i, list) {
    const play = () => {
      const { list: cleanList, index } = filterPlayableList(list, i, { dedupeCuts: true });
      musicPlayer.play(cleanList.map(plain), index);
    };
    const heartBtn = iconBtn('heart', s.starred ? '取消喜欢' : '喜欢', async (e) => {
      e.stopPropagation();
      heartBtn.classList.toggle('is-on', await toggleStar(s));
    }, `spm-heart${s.starred ? ' is-on' : ''}`);
    const others = (s.sources || []).filter((p) => p !== 'local');
    const vers = s._variants?.length > 1 ? s._variants.length : 0;
    const albNode = s.album && s.album !== 'Single' ? albumLinkNode(s, navigate, s.album) : null;
    const subTail = [shortDate(s.releaseDate), s.plays ? `听过 ${s.plays} 次` : ''].filter(Boolean).join(' · ');
    return el('div', {
      class: `spm-tr is-stack${s.id === ctx.nowId() ? ' is-now' : ''}`, role: 'button', tabindex: '0', 'data-song-id': s.id, title: '播放',
      onclick: play,
      ...songRowKeyboard(play),
      oncontextmenu: (e) => { e.preventDefault(); openSongMenu({ x: e.clientX, y: e.clientY }, plain(s), ctx.menuContext(trackMenuExtras(s, { navigate, refreshBadge: ctx.refreshBadge }))); },
    },
      coverImg(s, 80, 'spm-thumb'),
      el('span', { class: 'spm-tt' },
        el('span', { class: 'spm-t' }, el('span', { title: s.title || '' }, s.title || '未知曲目')),
        el('span', { class: 'spm-sub' },
          s.inLibrary ? null : el('span', { class: 'spm-src-pill', title: '曲库里还没有' }, others.map((p) => SOURCE_SHORT[p] || p).join(' · ') || '网上'),
          vers ? el('button', {
            type: 'button', class: 'spm-src-pill is-btn', title: '各家、各份都在这里，点了换着放（不清空播放列表）',
            onclick: (e) => {
              e.stopPropagation();
              openSourceSwitcher(e.currentTarget, s._variants.map((v) => ({ ...plain(v), provider: isOnline(v) ? v.provider : 'local' })), { targetId: s.id, navigate, onSubmitted: ctx.refreshBadge });
            },
          }, `${vers} 份`) : null,
          el('span', { class: 'spm-a' }, albNode, albNode && subTail ? ` · ${subTail}` : subTail))),
      heartBtn,
      el('span', { class: 'spm-d num' }, s.duration ? mmss(s.duration) : ''),
      iconBtn('playNext', '下一首播放', async (e) => { e.stopPropagation(); await musicPlayer.playNext(plain(s)); toast(`下一首放《${s.title || '这首'}》`); }, 'spm-next-btn'),
      iconBtn('more', '更多操作', (e) => { e.stopPropagation(); openSongMenu(e.currentTarget, plain(s), ctx.menuContext(trackMenuExtras(s, { navigate, refreshBadge: ctx.refreshBadge }))); }));
  }

  function renderSongList(list) {
    const box = el('div', { class: 'spm-tracks' });
    let rendered = 0;
    let sentinel = null;
    let io = null;
    const appendChunk = () => {
      if (rendered >= list.length) return;
      const end = Math.min(list.length, rendered + ARTIST_TRACK_BATCH);
      const frag = document.createDocumentFragment();
      for (let i = rendered; i < end; i++) frag.append(songRow(list[i], i, list));
      rendered = end;
      if (sentinel) {
        box.insertBefore(frag, sentinel);
        if (rendered >= list.length) { io?.disconnect(); sentinel.remove(); sentinel = null; }
      } else {
        box.append(frag);
      }
    };
    appendChunk();
    if (rendered < list.length) {
      sentinel = el('div', { class: 'spm-row spm-more' },
        chip(`显示更多（还有 ${list.length - rendered} 首）`, null, () => {
          appendChunk();
          if (sentinel) sentinel.firstChild.lastChild.textContent = `显示更多（还有 ${list.length - rendered} 首）`;
        }));
      box.append(sentinel);
      if (typeof IntersectionObserver !== 'undefined') {
        io = new IntersectionObserver((es) => {
          if (es.some((x) => x.isIntersecting)) {
            appendChunk();
            if (sentinel) sentinel.firstChild.lastChild.textContent = `显示更多（还有 ${list.length - rendered} 首）`;
          }
        }, { root: ctx.scrollRoot || null, rootMargin: '400px' });
        io.observe(sentinel);
        ctx.trackObserver?.(io);
      }
    }
    return box;
  }

  const sortsNow = () => SORTS.filter(([id]) => id !== 'hot' || st.songs.some((s) => s.hot != null));
  function songsTab() {
    if (!sortsNow().some(([id]) => id === st.sort)) st.sort = 'plays';
    const n = counts();
    const list = visibleSongs();
    const srcs = SRC_ORDER.filter((p) => n[p]).map((p) => [p, SRC_NAME[p], n[p]]);
    const fn = formCounts();
    const forms = FORMS.filter(([id]) => id === 'all' || fn[id]).map(([id, name]) => [id, name, id === 'all' ? null : fn[id]]);
    if (!forms.some(([id]) => id === st.form)) st.form = 'all';
    return [
      st.src === 'all' && st.form === 'all' ? latestRow() : null,
      el('div', { class: 'spa-bar' },
        seg(sortsNow(), st.sort, (id) => { st.sort = id; paintBody(); }, '排序'),
        srcs.length > 1 ? seg([['all', '全部', null], ...srcs], st.src, (id) => { st.src = id; paintBody(); }, '按来源看') : null),
      forms.length > 1 ? el('div', { class: 'spa-bar' }, seg(forms, st.form, (id) => { st.form = id; paintBody(); }, '按演绎看')) : null,
      list.length ? renderSongList(list)
        : el('p', { class: 'spm-note' }, st.phase === 'library' ? '正在把四家的作品汇总过来…' : st.phase === 'failed' ? '还没有可显示的作品。' : '这里还没有歌。'),
      st.more?.length && st.phase === 'all' ? el('div', { class: 'spm-row spm-more' },
        st.loadingMore
          ? el('span', { class: 'spm-note spm-searching' }, el('span', { class: 'spm-spin', 'aria-hidden': 'true' }), '正在继续加载更早的作品…')
          : chip(`继续加载更多（${st.more.join('、')}）`, 'refresh', () => void loadMoreOnline())) : null,
    ];
  }

  function openAlbum(a) {
    if (a.inLibrary) navigate('album', a.id, { user: true });
    else navigate('cloud-album', { id: a.id, provider: a.provider, title: a.title || a.name, subtitle: st.name, imageId: a.imageId }, { user: true });
  }
  function albumCard(a) {
    const nm = a.name || a.title || '未命名专辑';
    return el('button', { type: 'button', class: 'spm-card', title: nm, onclick: () => openAlbum(a) },
      el('span', { class: 'spm-cover' }, coverImg(a, 300, '', nm), a.inLibrary ? el('span', { class: 'spa-own' }, '曲库') : null),
      el('strong', {}, nm),
      el('small', {}, [shortDate(a.releaseDate), a.kind, a.inLibrary ? (a.songCount ? `${a.songCount} 首` : '') : (a.sources || []).map((p) => SRC_NAME[p] || p).join(' · ')].filter(Boolean).join(' · ')));
  }
  function albumsTab() {
    const list = st.albums.filter((a) => st.kind === 'all' || (st.kind === 'local' ? a.inLibrary : a.kind === st.kind));
    const has = (k) => st.albums.some((a) => (k === 'local' ? a.inLibrary : a.kind === k));
    return [
      el('div', { class: 'spa-bar' }, seg(KINDS.filter(([id]) => id === 'all' || has(id)), st.kind, (id) => { st.kind = id; paintBody(); }, '专辑类型')),
      list.length ? el('div', { class: 'spm-shelf' }, ...list.map(albumCard)) : el('p', { class: 'spm-note' }, '这一类还没有。'),
    ];
  }
  function aboutTab() {
    return [el('div', { class: 'spa-bio' }, ...String(st.bio).split(/\n+/).filter(Boolean).map((p) => el('p', {}, p)))];
  }

  function paintBody() {
    const pg = body.closest('.spm-page');
    const y = pg?.scrollTop;
    const focused = document.activeElement;
    const inBody = body.contains(focused);
    const oldRow = inBody ? focused.closest('[data-song-id]') : null;
    const control = oldRow && focused !== oldRow
      ? ['.spm-heart', '.spm-src-pill.is-btn', '.spm-artist-link', '.spm-next-btn', '[aria-label="更多操作"]']
        .find((selector) => focused.matches(selector))
      : null;
    const filter = inBody ? focused.dataset.artistFilter : null;
    body.replaceChildren(...(st.tab === 'albums' ? albumsTab() : st.tab === 'about' ? aboutTab() : songsTab()).filter(Boolean));
    if (pg && y != null) pg.scrollTop = y;
    if (oldRow || filter) {
      const row = oldRow && body.querySelector(`[data-song-id="${CSS.escape(oldRow.dataset.songId)}"]`);
      const target = filter ? body.querySelector(`[data-artist-filter="${CSS.escape(filter)}"]`)
        : control ? row?.querySelector(control) || row : row;
      (target || tabNodes.get(st.tab).button).focus({ preventScroll: true });
    }
  }
  function paintAll() { title.textContent = st.name; paintMeta(); paintTabs(); paintBody(); }

  // ---------- 动作 ----------
  function playList(shuffle) {
    const raw = st.tab === 'songs' ? visibleSongs() : sortSongs(st.songs, st.sort);
    const { list } = filterPlayableList(raw, -1, { dedupeCuts: true });
    if (!list.length) { toast('还没有能放的歌'); return; }
    if (shuffle) musicPlayer.shuffle(list.map(plain)); else musicPlayer.play(list.map(plain), 0);
  }
  const onLiveStar = (e) => {
    if (!root.isConnected) { window.removeEventListener('hk-music-star-change', onLiveStar); return; }
    const d = e?.detail;
    if (!d) return;
    const ids = new Set([d.id, d.onlineId].filter(Boolean));
    for (const s of st.songs) {
      if (ids.has(s.id) || (s._variants || []).some((v) => ids.has(v.id))) {
        s.starred = Boolean(d.starred);
        const rowHeart = root.querySelector(`.spm-tr[data-song-id="${CSS.escape(s.id)}"] .spm-heart`);
        if (rowHeart) rowHeart.classList.toggle('is-on', s.starred);
      }
    }
  };
  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('hk-music-star-change', onLiveStar);
  }
  async function toggleArtist() {
    if (savingStar) return;
    const on = !st.starred;
    savingStar = true;
    heart.setAttribute('aria-disabled', 'true');
    try {
      const receipt = await post(`/api/music/star/${encodeURIComponent(libId)}`, { on, kind: 'artist' });
      if (receipt?.ok !== true || receipt.starred !== on) throw new Error('收藏状态未确认');
      artistCache.invalidate(`lib:${libId}`);
      st.starred = on;
      heart.classList.toggle('is-on', on);
      heart.setAttribute('aria-pressed', String(on));
      heart.title = on ? '取消收藏歌手' : '收藏歌手';
      if (root.isConnected) toast(on ? `收藏了${st.name}` : `不再收藏${st.name}`);
    } catch {
      if (root.isConnected) toast('没改成，稍后再试', 'error');
    } finally {
      savingStar = false;
      heart.setAttribute('aria-disabled', 'false');
    }
  }

  // 「⋯」：网易云、QQ 上对应的是哪一位（自动按名字对上的），能换一位、能这一家不关联
  function openLinks(anchor) {
    document.querySelector('.spa-links')?.remove();
    const pop = el('div', { class: 'spm-menu spa-links', role: 'menu', 'aria-label': '对应的网上歌手' });
    const close = () => { pop.remove(); document.removeEventListener('pointerdown', off, true); document.removeEventListener('keydown', esc, true); };
    const off = (e) => { if (!pop.contains(e.target) && !anchor.contains(e.target)) close(); };
    const esc = (e) => {
      if (e.key !== 'Escape') return;
      if (isFullscreenEscape(e)) e.preventDefault();
      close();
    };
    const rows = () => LINKABLE.map((p) => {
      const l = st.links?.[p];
      return el('div', { class: 'spa-link-row' },
        el('span', {}, el('b', {}, SRC_NAME[p]), el('small', {}, l ? `${l.name || '已对上'}${l.by === 'auto' ? ' · 自动对上的' : ''}` : '没有对上')),
        libId ? el('button', { type: 'button', class: 'spm-link', onclick: () => void pickFor(p) }, l ? '换一位' : '找一位') : null);
    });
    async function pickFor(p) {
      pop.replaceChildren(el('p', { class: 'spm-note' }, `在${SRC_NAME[p]}上找「${st.name}」…`));
      // 直接问这一家：网关忙（限流）时会报错，和「真没有同名的」分得开
      let found = [], failed = false;
      try {
        const r = await api(`/api/music/online/browse?kind=artists&provider=${p}&q=${encodeURIComponent(st.name)}`);
        found = (r?.artists || []).slice(0, 8);
      } catch { failed = true; }
      const choose = async (body2, msg) => {
        close();
        try { await post('/api/music/artist-link', { library: libId, provider: p, name: st.name, ...body2 }); } catch { toast('没改成，稍后再试', 'error'); return; }
        artistCache.invalidate(`lib:${libId}`);
        artistCache.invalidate(`online:${onlineBaseQuery()}`);
        toast(msg);
        void loadOnline(true);
      };
      pop.replaceChildren(
        el('h6', {}, `${SRC_NAME[p]}上的「${st.name}」`),
        ...(found.length ? found.map((a) => el('button', { type: 'button', role: 'menuitem', class: 'spa-pick', onclick: () => void choose({ id: a.id, online_name: a.title || a.name }, `${SRC_NAME[p]}换成了「${a.title || a.name}」`) },
          coverImg(a, 80, '', ''), el('span', {}, a.title || a.name, a.count ? el('small', {}, `${a.count} 张专辑`) : null)))
          : [el('p', { class: 'spm-note' }, failed ? '网上这会儿没答上来（可能在限流），过一会儿再点。' : '没搜到同名的。')]),
        el('hr'),
        el('button', { type: 'button', role: 'menuitem', onclick: () => void choose({ auto: true }, '按名字重新找') }, spIcon('refresh'), '按名字重新找'),
        el('button', { type: 'button', role: 'menuitem', onclick: () => void choose({ off: true }, `${SRC_NAME[p]}不再关联`) }, spIcon('ban'), `${SRC_NAME[p]}不关联`));
    }
    pop.append(el('h6', {}, '对应的网上歌手'), ...rows(),
      el('p', { class: 'spm-note' }, '酷我和 YT Music 没有歌手页，按名字搜了再挑出这位唱的。'));
    document.body.append(pop);
    const r = anchor.getBoundingClientRect();
    pop.style.left = `${Math.max(12, Math.min(window.innerWidth - pop.offsetWidth - 12, r.right - pop.offsetWidth))}px`;
    pop.style.top = `${Math.min(window.innerHeight - pop.offsetHeight - 12, r.bottom + 6)}px`;
    setTimeout(() => { document.addEventListener('pointerdown', off, true); document.addEventListener('keydown', esc, true); }, 0);
  }

  // ---------- 网上那一侧：先网易云和 QQ，再全部；支持继续加载更多翻页 ----------
  let loadSeq = 0;
  const onlineBaseQuery = () => (libId ? `library=${encodeURIComponent(libId)}`
    : `provider=${encodeURIComponent(online.provider || 'netease')}&id=${encodeURIComponent(online.id || '')}&name=${encodeURIComponent(askedName)}`);

  function applyOnlinePayload(r, phase) {
    st.phase = phase;
    st.partial = Boolean(r.partial);
    st.more = Object.entries(r.sources || {}).filter(([, v]) => v?.more).map(([p]) => SRC_NAME[p] || p);
    st.songs = r.songs || st.songs;
    st.albums = r.albums || st.albums;
    st.stats = r.stats || st.stats;
    st.latest = r.latest || st.latest;
    st.links = { ...(st.links || {}), ...(r.links || {}) };
    st.bio = st.bio || r.bio || '';
    if (!libId && r.name) st.name = r.name;
    if (!st.photo && r.photo) st.photo = r.photo;
    if (st.sort === 'plays' && !st.songs.some((s) => s.plays)) st.sort = 'hot';
    choosePhoto();
    paintAll();
  }

  async function loadMoreOnline() {
    if (st.loadingMore) return;
    const mine = loadSeq;
    st.loadingMore = true;
    paintBody();
    try {
      const r = await api(`/api/music/artist-online?${onlineBaseQuery()}&sources=netease,qq,kuwo,youtube&more=1`).catch(() => null);
      if (mine !== loadSeq || !root.isConnected) return;
      if (r?.available) {
        st.loadingMore = false;
        applyOnlinePayload(r, 'all');
      } else toast('暂时没能加载更多，稍后再试', 'error');
    } finally {
      if (mine === loadSeq && st.loadingMore) {
        st.loadingMore = false;
        if (root.isConnected) paintBody();
      }
    }
  }

  async function loadOnline(force = false, onlyMissing = false) {
    const fromRetry = !retrySources.hidden && Boolean(st.failedStage);
    if (fromRetry) retrySources.setAttribute('aria-disabled', 'true');
    st.failedStage = '';
    if (force && !onlyMissing) st.phase = 'library';
    if (force) paintMeta();
    const mine = ++loadSeq;
    st.loadingMore = false; // 重读来源使旧分页失效，它的 finally 不会再结束新列表的 loading。
    const base = onlineBaseQuery();
    const fullKey = `online:${base}:all`;
    if (!force) {
      const cachedFull = artistCache.get(fullKey);
      if (cachedFull?.available) {
        applyOnlinePayload(cachedFull, 'all');
        return;
      }
    }
    const isSearchOnly = !libId && !online?.id && (online?.provider === 'kuwo' || online?.provider === 'youtube');
    const steps = isSearchOnly || onlyMissing
      ? [['netease,qq,kuwo,youtube', 'all']]
      : [['netease,qq&deep=0', 'catalog'], ['netease,qq,kuwo,youtube', 'all']];
    for (const [sources, phase] of steps) {
      const r = await api(`/api/music/artist-online?${base}&sources=${sources}`).catch(() => null);
      if (mine !== loadSeq || !root.isConnected) return;
      if (!r?.available) {
        st.failedStage = phase;
        if (st.phase === 'library') {
          st.phase = 'failed';
          if (!st.songs.length && st.tab === 'songs') paintBody();
        }
        retrySources.removeAttribute('aria-disabled');
        paintMeta();
        choosePhoto();
        return;
      }
      if (phase === 'all') {
        if (r.partial) st.failedStage = 'all';
        else {
          artistCache.set(fullKey, r);
          if (document.activeElement === retrySources) tabNodes.get(st.tab).button.focus({ preventScroll: true });
        }
        retrySources.removeAttribute('aria-disabled');
      }
      applyOnlinePayload(r, phase);
    }
  }

  choosePhoto();
  paintAll();
  // 页面拿到节点以后才放进去：下一轮再取（取回来时页面已经不在了就不画）
  setTimeout(() => void loadOnline(), 0);
  return [root];
}
