// 云音乐多源聚合浏览与统一搜索：四音源聚合搜歌、同曲合并与切源、网易云/QQ/YT Music 登录、发现/电台/云端歌单。
import { el, api, post, toast, confirmDialog, sheet } from '../lib.js';
import { spIcon } from './space-icons.js';
import { isFullscreenEscape } from './space-back.js';
import { musicPlayer, musicRadio, mmss } from '../views/os-music.js';
import { iconBtn, chip, coverImg, toggleStar, openSongMenu, artistLinkNodes, albumLinkNode, isNonSongTrack, filterPlayableList, songRowKeyboard } from './music-parts.js';
import { ingestTrackAction, ingestAlbumAction } from './music-ingest.js';
import { groupTracks, searchView, sourceCounts, isThrottled, createSearchCache, appendLate } from './music-online-model.js';

export { groupTracks };

/** 轻量短 TTL 内存缓存（默认 90s，上限 40 条），用于高频只读子页返回秒开。 */
export function createTtlCache(ttlMs = 90_000, cap = 40) {
  const map = new Map();
  return {
    get(key) {
      const hit = map.get(key);
      if (!hit) return undefined;
      if (Date.now() - hit.at >= ttlMs) { map.delete(key); return undefined; }
      return hit.value;
    },
    set(key, value) {
      map.delete(key);
      map.set(key, { at: Date.now(), value });
      while (map.size > cap) map.delete(map.keys().next().value);
      return value;
    },
    invalidate(prefix = '') {
      if (!prefix) { map.clear(); return; }
      for (const k of [...map.keys()]) if (k.startsWith(prefix)) map.delete(k);
    },
  };
}

const cloudPageCache = createTtlCache(90_000, 40);
async function cachedApi(cacheKey, url, { cacheOk = (r) => Boolean(r) } = {}) {
  const hit = cloudPageCache.get(cacheKey);
  if (hit !== undefined) return hit;
  const r = await api(url);
  if (cacheOk(r)) cloudPageCache.set(cacheKey, r);
  return r;
}
export function invalidateCloudCache(prefix = '') { cloudPageCache.invalidate(prefix); }
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('hk-music-star-change', () => { cloudPageCache.invalidate(); });
}

export const SOURCE_SHORT = {
  local: '曲库',
  netease: '网易',
  qq: 'QQ',
  kuwo: '酷我',
  youtube: 'YT Music',
};

export const SOURCE_FILTERS = [
  ['all', '全部'],
  ['local', '仅曲库'],
  ['netease', '网易云'],
  ['qq', 'QQ'],
  ['kuwo', '酷我'],
  ['youtube', 'YT Music'],
];

const FM_MODES = [
  ['DEFAULT', '', '默认漫游'],
  ['FAMILIAR', '', '熟悉'],
  ['EXPLORE', '', '探索'],
  ['SCENE_RCMD', 'ACG', 'ACG'],
  ['SCENE_RCMD', 'JAPANESE', '日语'],
  ['SCENE_RCMD', 'FOCUS', '专注'],
  ['SCENE_RCMD', 'RELAX', '放松'],
  ['SCENE_RCMD', 'SLEEP_HELP', '助眠'],
  ['SCENE_RCMD', 'NIGHT_EMO', '夜听'],
  ['SCENE_RCMD', 'LIGHT', '轻音乐'],
];

export function openSourceSwitcher(anchor, variants, { targetId = '', navigate = null, onSubmitted = null } = {}) {
  document.querySelector('.spm-src-menu')?.remove();
  const pop = el('div', { class: 'spm-menu spm-src-menu', role: 'menu', 'aria-label': '选择音源版本' });
  const curId = musicPlayer.current()?.id || '';
  for (const v of variants) {
    const isLocal = !String(v.id || '').startsWith('online:');
    const isCurrent = Boolean(curId && v.id === curId);
    const label = `${SOURCE_SHORT[v.provider] || v.sourceLabel || '在线'} · ${mmss(v.duration || 0)}${isCurrent ? ' · 正在播' : ''}`;
    const row = el('div', { class: 'spm-src-row' },
      el('button', {
        type: 'button', role: 'menuitem',
        onclick: () => {
          pop.remove();
          void (targetId ? musicPlayer.replaceSong(targetId, v) : musicPlayer.playInsert(v));
        },
      }, spIcon('play'), el('span', {}, label)),
      !isLocal ? iconBtn('download', '入库这版', () => {
        pop.remove();
        void ingestTrackAction(v, { navigate, onSubmitted });
      }) : null);
    pop.append(row);
  }
  document.body.append(pop);
  const r = anchor.getBoundingClientRect();
  pop.style.left = `${Math.max(12, Math.min(window.innerWidth - pop.offsetWidth - 12, r.left))}px`;
  const preferBelow = r.bottom + 6 + pop.offsetHeight <= window.innerHeight - 12;
  const rawTop = preferBelow ? r.bottom + 6 : Math.max(12, r.top - pop.offsetHeight - 6);
  pop.style.top = `${Math.max(12, Math.min(window.innerHeight - pop.offsetHeight - 12, rawTop))}px`;
  const off = (e) => { if (!pop.contains(e.target) && !anchor.contains(e.target)) { pop.remove(); clean(); } };
  const esc = (e) => {
    if (e.key !== 'Escape') return;
    if (isFullscreenEscape(e)) e.preventDefault();
    pop.remove();
    clean();
  };
  const clean = () => { document.removeEventListener('pointerdown', off, true); document.removeEventListener('keydown', esc, true); };
  setTimeout(() => { document.addEventListener('pointerdown', off, true); document.addEventListener('keydown', esc, true); }, 0);
}

export function openCloudLoginModal(provider, { onChanged = () => {} } = {}) {
  const title = provider === 'qq' ? '连接 QQ 音乐' : '连接网易云音乐';
  let timer = null;
  let closed = false;
  const img = el('img', { class: 'spm-qr-img', alt: '登录二维码', hidden: true });
  const msg = el('p', { class: 'ui-note' }, '正在生成二维码…');
  const box = el('div', { class: 'spm-qr-box' }, img, msg);

  const start = async () => {
    msg.textContent = '正在生成二维码…';
    img.hidden = true;
    clearInterval(timer);
    try {
      const res = await post('/api/music/online/login', { provider, op: 'start' });
      if (closed) return;
      if (res.image) { img.src = res.image; img.hidden = false; }
      msg.textContent = provider === 'qq' ? '请用手机 QQ 扫码确认' : '请用网易云音乐 App 扫码确认';
      const challenge = res.challenge;
      timer = setInterval(async () => {
        if (closed) { clearInterval(timer); return; }
        try {
          const chk = await post('/api/music/online/login', { provider, op: 'check', challenge });
          if (chk.status === 'connected' || chk.loggedIn) {
            clearInterval(timer);
            toast(`${title}成功${chk.nickname ? `：${chk.nickname}` : ''}`);
            dlg.close();
            onChanged();
          } else if (chk.status === 'confirm') {
            msg.textContent = '已扫码，请在手机上点确认…';
          } else if (chk.status === 'expired' || chk.status === 'cancelled') {
            clearInterval(timer);
            msg.textContent = '二维码已过期，点下方重新生成。';
          }
        } catch { /* ignore polling hiccup */ }
      }, 2200);
    } catch (e) {
      msg.textContent = e?.message || '暂时生成不了二维码';
    }
  };

  const regen = el('button', { type: 'button', class: 'btn quiet', onclick: start }, '重新生成');
  const dlg = sheet(title, box, { actions: [regen], onClose: () => { closed = true; clearInterval(timer); } });
  void start();
}
export function trackMenuExtras(s, { navigate, refreshBadge } = {}) {
  const extra = [];
  if (String(s?.id || '').startsWith('online:') && !s.libraryId) {      // 曲库里已经有这首的不再给「加入曲库」
    extra.push(['download', '加入曲库', () => ingestTrackAction(s, { navigate, onSubmitted: refreshBadge })]);
    extra.push(['edit', '核对标签入库…', () => ingestTrackAction(s, { withEditor: true, navigate, onSubmitted: refreshBadge })]);
  }
  if (s?.title) extra.push(['radio', '从这首起电台', () => void musicRadio.startFromSong(s)]);
  if (s?._variants?.length > 1) {
    extra.push(['sliders', `切换音源（${s._variants.length}）`, () => {
      const row = document.querySelector(`.spm-tr[data-song-id="${CSS.escape(s.id)}"]`) || document.body;
      openSourceSwitcher(row, s._variants, { targetId: s.id, navigate, onSubmitted: refreshBadge });
    }]);
  }
  return extra;
}

// single：搜索结果。单击一首插到当前播放位置立即放（不清空已有播放列表，也不把整页几十个同名版本塞进列表）。
// rest：分页取的长单子，播放时剩下的页接着取到队列里（见 musicPlayer.playList）；给的是一个「从现在起往后取」的工厂。
// playTracks：页面只展示前几首预览时，点单首播放仍把完整列表交进队列（不截断）
function onlineTrackRow(s, i, { playAt, thumbs, nowId, menuContext, navigate, refreshBadge, playSource }) {
  const isOnline = String(s.id || '').startsWith('online:');
  const srcText = SOURCE_SHORT[s.provider] || s.sourceLabel || (isOnline ? '云端' : '曲库');
  const multiCount = s._variants?.length > 1 ? s._variants.length : 0;
  const heart = iconBtn('heart', s.starred ? '取消喜欢' : '喜欢', async (e) => {
    e.stopPropagation();
    heart.classList.toggle('is-on', await toggleStar(s));
  }, `spm-heart${s.starred ? ' is-on' : ''}`);
  const extra = trackMenuExtras(s, { navigate, refreshBadge });
  const artistNodes = artistLinkNodes(s, navigate);
  const albumNode = s.album && s.album !== 'Single' ? albumLinkNode(s, navigate, s.album) : null;

  return el('div', {
    class: `spm-tr is-stack${s.id === nowId ? ' is-now' : ''}`,
    role: 'button',
    tabindex: '0',
    'data-song-id': s.id,
    title: '播放',
    onclick: () => playAt(i),
    ...songRowKeyboard(() => playAt(i)),
    oncontextmenu: (e) => { e.preventDefault(); openSongMenu({ x: e.clientX, y: e.clientY }, s, menuContext(extra)); },
  },
    thumbs ? coverImg(s, 80, 'spm-thumb') : el('span', { class: 'spm-n num' }, String(i + 1)),
    // 歌名自己占一整行；音源、已有、几个源这些标签和歌手排在第二行，不和歌名抢宽度
    el('span', { class: 'spm-tt' },
      el('span', { class: 'spm-t' }, el('span', { title: s.title || '' }, s.title || '未知曲目')),
      el('span', { class: 'spm-sub' },
        el('span', { class: `spm-src-pill${isOnline ? '' : ' is-ok'}` }, srcText),
        s.inLibrary || s.libraryId ? el('span', { class: 'spm-src-pill is-ok', title: '曲库已有同名曲目' }, '已有') : null,
        multiCount ? el('button', {
          type: 'button',
          class: 'spm-src-pill is-btn',
          title: '查看和切换其他音源版本（不清空当前播放列表）',
          onclick: (e) => { e.stopPropagation(); openSourceSwitcher(e.currentTarget, s._variants, { targetId: s.id, navigate, onSubmitted: refreshBadge }); },
        }, `${multiCount} 源`) : null,
        el('span', { class: 'spm-a' }, ...artistNodes, artistNodes.length && albumNode ? ' · ' : null, albumNode))),
    heart,
    el('span', { class: 'spm-d num' }, s.duration ? mmss(s.duration) : ''),   // YouTube Music 首页栏里的歌不带时长，空着比 0:00 好
    iconBtn('playNext', '下一首播放', async (e) => { e.stopPropagation(); await musicPlayer.playNext(s, playSource); toast(`下一首放《${s.title || '这首'}》`); }, 'spm-next-btn'),
    iconBtn('more', '更多操作', (e) => { e.stopPropagation(); openSongMenu(e.currentTarget, s, menuContext(extra)); }));
}

const TRACK_BATCH = 120;

export function onlineTracksList(songs, ctx, { thumbs = true, single = false, rest = null, playTracks = null, preserveOrder = false, source = 'online' } = {}) {
  const full = Array.isArray(playTracks) && playTracks.length ? playTracks : songs;
  const playAt = (i) => {
    if (single) return musicPlayer.playInsert(songs[i], source);
    const rawIdx = full === songs ? i : Math.max(0, full.findIndex((x) => x.id === songs[i]?.id));
    const { list, index } = filterPlayableList(full, rawIdx, { keepTalk: preserveOrder });
    return musicPlayer.playList(list, index, { rest: rest?.(), source });
  };
  if (!songs?.length) return el('p', { class: 'spm-note' }, '这里还没有歌。');
  const { nowId = '', menuContext, navigate, refreshBadge, trackObserver = null, scrollRoot = null } = ctx;
  const rowOpts = { playAt, thumbs, nowId, menuContext, navigate, refreshBadge, playSource: source };
  const box = el('div', { class: 'spm-tracks' },
    el('div', { class: 'spm-tr is-stack spm-thead' }, el('span', { class: 'spm-n' }, thumbs ? '' : '#'), el('span', {}, '歌名'), el('span'), el('span', { class: 'spm-d' }, '时长'), el('span'), el('span')));
  let rendered = 0;
  let sentinel = null;
  let io = null;
  const appendChunk = () => {
    if (rendered >= songs.length) return;
    const end = Math.min(songs.length, rendered + TRACK_BATCH);
    const frag = document.createDocumentFragment();
    for (let i = rendered; i < end; i++) frag.append(onlineTrackRow(songs[i], i, rowOpts));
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
      io = new IntersectionObserver((es) => {
        if (es.some((x) => x.isIntersecting)) {
          appendChunk();
          if (sentinel) sentinel.firstChild.lastChild.textContent = `显示更多（还有 ${songs.length - rendered} 首）`;
        }
      }, { root: scrollRoot || null, rootMargin: '400px' });
      io.observe(sentinel);
      trackObserver?.(io);
    }
  }
  return box;
}

function cardClick(c, ctx) {
  const { navigate } = ctx;
  if (c.local) {
    if (c.type === 'artist') return navigate('artist', c.id, { user: true });
    return navigate('album', c.id, { user: true });
  }
  if (c.type === 'playlist') return navigate('cloud-playlist', { id: c.id, title: c.title }, { user: true });
  if (c.type === 'artist') return navigate('cloud-artist', { id: c.id, provider: c.provider, title: c.title }, { user: true });
  return navigate('cloud-album', { id: c.id, provider: c.provider, title: c.title, subtitle: c.subtitle, imageId: c.imageId }, { user: true });
}

export function onlineCard(c, ctx) {
  const round = c.type === 'artist';
  return el('button', {
    type: 'button',
    class: `spm-card${round ? ' is-round' : ''}`,
    title: c.title || '',
    'data-search-card': JSON.stringify([c.type, c.local ? 'local' : c.provider, c.id]),
    onclick: () => cardClick(c, ctx),
  },
    el('span', { class: 'spm-cover' }, coverImg(c, 300, '', c.title || '封面')),
    el('strong', {}, c.title || '未命名'),
    el('small', {}, [c.subtitle || c.sourceLabel, c.releaseDate ? c.releaseDate.slice(0, 7) : ''].filter(Boolean).join(' · ')));
}

const ONE_ROW_CAP = 10;

/** more：一行货架放不下时，标题右边给一个「全部」去看完整的。单行货架只渲染前 10 张，避免 grid-auto-rows:0 隐藏卡片仍发封面请求。 */
export function onlineShelf(title, items, ctx, oneRow = true, more = null) {
  if (!items?.length) return null;
  const shown = oneRow ? items.slice(0, ONE_ROW_CAP) : items;
  return el('section', { class: 'spm-sect' },
    title ? el('h2', {}, title,
      more ? el('button', { type: 'button', class: 'spm-link spm-all', onclick: more }, `全部 ${items.length}${more.hasNext ? '+' : ''}`) : null) : null,
    el('div', { class: `spm-shelf${oneRow ? ' is-one-row' : ''}` }, ...shown.map((it) => onlineCard(it, ctx))));
}

function accountButtons(accounts = {}, onChanged = () => {}) {
  const mk = (prov, label) => {
    const acc = accounts[prov] || {};
    if (acc.loggedIn) {
      return chip(`${label} · ${acc.nickname || '已连接'}`, 'cloud', async () => {
        const out = await confirmDialog(`退出${label}连接？`, { detail: '退出后不再读这个账号的歌单。', confirm: '退出', destructive: true });
        if (!out) return;
        await post('/api/music/online/login', { provider: prov, op: 'logout' });
        toast(`已断开${label}`);
        onChanged();
      }, 'is-active');
    }
    return chip(`连接${label}`, 'cloud', () => openCloudLoginModal(prov, { onChanged }));
  };
  const ytm = accounts.ytmusic || {};
  const ytmChip = ytm.loggedIn
    ? chip(`YouTube Music · ${ytm.nickname || '已连接'}`, 'cloud', async () => {
      const out = await confirmDialog('断开 YouTube Music？', { detail: '断开后 YouTube Music 来源回到普通音质，「为你混合」和电台不再可用。', confirm: '断开', destructive: true });
      if (!out) return;
      await post('/api/music/online/login', { provider: 'ytmusic', op: 'logout' });
      toast('已断开 YouTube Music');
      onChanged();
    }, 'is-active')
    : chip('连接 YouTube Music', 'cloud', () => openYtmConnectSheet({ onChanged }));
  return [mk('netease', '网易云'), mk('qq', 'QQ'), ytmChip];
}

/** YouTube Music 没有扫码登录：在网关那台机器的专用登录浏览器里登录，登好后在这里同步。 */
export function openYtmConnectSheet({ onChanged = () => {} } = {}) {
  const msg = el('p', { class: 'ui-note' }, 'YouTube Music 要在网关那台机器的专用登录浏览器里登录（平时是关着的，要登录时让 agent 打开登录页）。登录好之后点下面的「同步登录」。');
  const sync = el('button', { type: 'button', class: 'btn', onclick: async () => {
    sync.disabled = true;
    msg.textContent = '正在同步登录信息…';
    try {
      const res = await post('/api/music/online/login', { provider: 'ytmusic', op: 'sync' });
      if (res.loggedIn) {
        toast(`已连接 YouTube Music${res.nickname ? `：${res.nickname}` : ''}`);
        dlg.close();
        onChanged();
        return;
      }
      msg.textContent = res.error || '还没有读到登录信息，请先在登录浏览器里登录。';
    } catch (e) {
      msg.textContent = e?.message || '同步没成功，稍后再试。';
    }
    sync.disabled = false;
  } }, '同步登录');
  const dlg = sheet('连接 YouTube Music', el('div', { class: 'spm-qr-box' }, msg), { actions: [sync] });
}

/** 一首歌的 YouTube Music 电台：优先认 prefer_library 保留的 onlineId，再认 id；曲库和别的音源按「歌名 歌手」去找。 */
export function radioQuery(s) {
  const onlineId = String(s?.onlineId || '');
  const id = String(s?.id || '');
  const ytRef = onlineId.startsWith('online:youtube:') ? onlineId : (id.startsWith('online:youtube:') ? id : '');
  if (ytRef) return `kind=ytm-radio&id=${encodeURIComponent(ytRef.split(':')[2] || '')}`;
  return `kind=ytm-radio&q=${encodeURIComponent([s?.title, String(s?.artist || '').split(/[、/,&]/)[0]].filter(Boolean).join(' '))}`;
}

/** 云端发现页里 YouTube Music 的推荐栏：与 online/home 并行拉取，到了就画。 */
function paintYtmHome(host, r, ctx) {
  const sections = r?.sections || [];
  if (!sections.length) { host.replaceChildren(); return; }
  host.replaceChildren(...sections.map((sec) => {
    if (!sec.tracks?.length) return onlineShelf(sec.title, sec.items, ctx, true);
    const listHost = el('div');
    const allBtn = sec.tracks.length > 6 ? el('button', { type: 'button', class: 'spm-link spm-all' }, `全部 ${sec.tracks.length}`) : null;
    const show = (all) => listHost.replaceChildren(onlineTracksList(all ? sec.tracks : sec.tracks.slice(0, 6), ctx, { playTracks: sec.tracks }));
    if (allBtn) allBtn.onclick = () => { show(true); allBtn.remove(); };
    show(false);
    return el('section', { class: 'spm-sect' },
      el('h2', {}, sec.title, chip('播放全部', 'play', () => musicPlayer.play(filterPlayableList(sec.tracks).list, 0, 'online')), allBtn),
      listHost);
  }).filter(Boolean));
}

export async function cloudHomePage(ctx) {
  // 并行启动 online/home 与 ytm-home（消除串行瀑布流），命中 90s 缓存则瞬间返回
  const homeP = cachedApi('cloud:home', '/api/music/online/home', { cacheOk: (x) => Boolean(x?.available) });
  const ytmP = cachedApi('cloud:ytm-home', '/api/music/online/browse?kind=ytm-home', { cacheOk: (x) => Boolean(x?.sections?.length) }).catch(() => null);
  const r = await homeP;
  if (!r.available) {
    return [el('div', { class: 'spm-head' }, el('div', {}, el('h1', {}, '云端发现'))), el('p', { class: 'spm-note' }, '在线音乐这会儿连不上，恢复后自动可用。')];
  }
  const onChanged = () => { invalidateCloudCache('cloud:'); ctx.rerender(); };
  const dailyTracks = r.daily?.tracks || [];
  const needNe = r.daily?.requiresLogin === 'netease';
  const myPls = r.myPlaylists?.items || [];

  const ytmOn = Boolean(r.accounts?.ytmusic?.loggedIn);
  const ytmHost = el('div');
  if (ytmOn) {
    const ytmHit = cloudPageCache.get('cloud:ytm-home');
    if (ytmHit) {
      paintYtmHome(ytmHost, ytmHit, ctx);
    } else {
      ytmHost.replaceChildren(el('p', { class: 'spm-note spm-searching', role: 'status' }, el('span', { class: 'spm-spin', 'aria-hidden': 'true' }), '正在取 YouTube Music 的推荐…'));
      void ytmP.then((yr) => { paintYtmHome(ytmHost, yr, ctx); });
    }
  }
  const cur = musicPlayer.current();

  return [
    el('div', { class: 'spm-head' },
      el('div', {}, el('h1', {}, '云端发现'), el('p', {}, 'YouTube Music 按你口味给的推荐在前，网易云的日推和歌单在后；喜欢的歌点「⋯」可随时入库')),
      el('div', { class: 'spm-row' }, ...accountButtons(r.accounts, onChanged))),
    ytmOn ? el('div', { class: 'spm-radio' },
      el('span', { class: 'spm-eyebrow' }, spIcon('radio'), el('span', {}, 'YouTube Music · 为你混合')),
      el('div', { class: 'spm-row' },
        // 放了就是 YTM 自己那条电台，一直往下接（不再是放完 50 首就停的一张单子）
        chip('播放', 'play', () => void musicRadio.start('personal'), 'spm-chip-primary'),
        cur?.title ? chip('从正在放的这首起电台', 'radio', () => void musicRadio.startFromSong(cur)) : null,
        chip('看全曲列表', null, () => ctx.navigate('cloud-playlist', { kind: 'ytm-mix', title: 'YouTube Music · 为你混合' }, { user: true })))) : null,
    ytmHost,
    dailyTracks.length ? el('div', { class: 'spm-radio' },
      el('span', { class: 'spm-eyebrow' }, spIcon('sparkles'), el('span', {}, `每日推荐 · ${dailyTracks.length} 首`)),
      el('div', { class: 'spm-row' },
        chip('播放日推', 'play', () => musicPlayer.play(filterPlayableList(dailyTracks).list, 0, 'online'), 'spm-chip-primary'),
        chip('去电台', 'radio', () => ctx.navigate('cloud-fm', null, { user: true })),
        chip('看全曲列表', null, () => ctx.navigate('cloud-daily', null, { user: true }))))
      : (needNe ? el('div', { class: 'spm-radio' },
        el('span', { class: 'spm-eyebrow' }, spIcon('cloud'), el('span', {}, '扫码连上网易云，看每日推荐、私人漫游和红心歌单')),
        el('div', { class: 'spm-row' }, chip('连接网易云', 'cloud', () => openCloudLoginModal('netease', { onChanged }), 'spm-chip-primary'))) : null),
    dailyTracks.length ? el('section', { class: 'spm-sect' },
      el('h2', {}, '今日推荐精选'),
      onlineTracksList(dailyTracks.slice(0, 8), ctx, { playTracks: dailyTracks })) : null,
    myPls.length ? onlineShelf('我的云端歌单', myPls, ctx, true, shelfMore(ctx, '我的云端歌单', 'kind=my-playlists', r.myPlaylists)) : null,
    onlineShelf('精选歌单', r.playlists?.items, ctx, true, shelfMore(ctx, '精选歌单', 'kind=playlists&category=%E6%8E%A8%E8%8D%90', r.playlists)),
    onlineShelf('新碟上架', r.newAlbums?.items, ctx, true, shelfMore(ctx, '新碟上架', 'kind=new-albums&area=JP', r.newAlbums)),
    r.newSongs?.tracks?.length ? el('section', { class: 'spm-sect' },
      el('h2', {}, '新歌速递', el('small', {}, `${r.newSongs.tracks.length} 首`), chip('播放全部', 'play', () => musicPlayer.play(filterPlayableList(r.newSongs.tracks).list, 0, 'online'))),
      onlineTracksList(r.newSongs.tracks, ctx)) : null,
  ];
}

function shelfMore(ctx, title, query, pageData) {
  const go = () => ctx.navigate('cloud-shelf', { title, query }, { user: true });
  go.hasNext = pageData?.nextOffset != null;
  return go;
}

/** 一整页的货架：首页一行放不下的歌单、新碟在这里看全，还有下一页就接着取。 */
export async function cloudShelfPage(spec, ctx) {
  const items = [];
  const seen = new Set();
  let nextOffset = 0;
  let loading = false;
  const grid = el('div', { class: 'spm-shelf' });
  const moreBtn = chip('再往下', null, () => void loadMore());
  const issue = el('span', { class: 'spm-note', role: 'status' });
  const moreHost = el('div', { class: 'spm-row spm-more' }, moreBtn, issue);
  const count = el('p', {}, '');
  async function loadMore() {
    if (loading || nextOffset == null) return;
    const off = nextOffset;
    loading = true;
    moreBtn.setAttribute('aria-disabled', 'true');
    moreBtn.setAttribute('aria-busy', 'true');
    issue.textContent = '';
    try {
      const r = await api(`/api/music/online/browse?${spec?.query || 'kind=playlists'}&offset=${off}`);
      const got = (r.items?.length ? r.items : r.albums) || [];
      if (off > 0 && r.error && !got.length) throw new Error('货架分页暂时不可用');
      const fresh = got.filter((x) => {
        const key = `${x.type}:${x.id}`;
        if (seen.has(key)) return false;
        seen.add(key);
        return true;
      });
      items.push(...fresh);
      nextOffset = fresh.length && r.nextOffset !== off ? (r.nextOffset ?? null) : null;
      grid.append(...fresh.map((it) => onlineCard(it, ctx)));
      count.textContent = `${items.length} 个`;
      if (nextOffset == null) moreHost.replaceChildren();
    } catch (err) {
      if (off === 0) throw err; // The library already owns the first-load error view.
      issue.textContent = '没加载完，重试这一页';
    } finally {
      loading = false;
      moreBtn.removeAttribute('aria-disabled');
      moreBtn.removeAttribute('aria-busy');
    }
  }
  await loadMore();
  return [
    ctx.backBtn(),
    el('div', { class: 'spm-head' }, el('div', {}, el('h1', {}, spec?.title || '云端'), count)),
    items.length ? grid : el('p', { class: 'spm-note' }, '这里还没有内容。'),
    moreHost,
  ];
}

export async function cloudFmPage(ctx) {
  let mode = 'DEFAULT', submode = '', fmRequest = 0;
  const ytmHost = el('div');
  const neHost = el('div');

  // 上半：YouTube Music 电台。正在放歌就按这首起，没在放就给「为你混合」。
  async function loadYtm(seed) {
    const head = (sub, ...chips) => el('div', { class: 'spm-head' },
      el('div', {}, el('h1', {}, '电台'), el('p', {}, sub)), el('div', { class: 'spm-row' }, ...chips.filter(Boolean)));
    ytmHost.replaceChildren(head('YouTube Music'), el('p', { class: 'spm-note spm-searching', role: 'status' }, el('span', { class: 'spm-spin', 'aria-hidden': 'true' }), '正在取电台…'));
    let r = {};
    try { r = await api(`/api/music/online/browse?${seed ? radioQuery(seed) : 'kind=ytm-mix'}`); } catch (e) { r = { error: e?.message || 'YouTube Music 这会儿连不上' }; }
    if (r.requiresLogin) {
      ytmHost.replaceChildren(head('YouTube Music 还没连接，下面是网易云的私人漫游'),
        el('div', { class: 'spm-radio' }, el('span', { class: 'spm-eyebrow' }, spIcon('radio'), el('span', {}, '连接 YouTube Music 后，电台按你在那边的口味给歌')),
          el('div', { class: 'spm-row' }, chip('连接 YouTube Music', 'cloud', () => openYtmConnectSheet({ onChanged: () => loadYtm(seed) }), 'spm-chip-primary'))));
      return;
    }
    const tracks = r.tracks || [];
    const cur = musicPlayer.current();
    const what = seed ? `从「${seed.title}」起的电台 · YouTube Music` : '为你混合 · YouTube Music';
    const ytmNodes = [head(tracks.length ? `${what} · ${tracks.length} 首` : (r.error || '这会儿没取到歌'),
      tracks.length ? chip('开始听', 'play', () => void (seed ? musicRadio.startFromSong(seed) : musicRadio.start('personal')), 'spm-chip-primary') : null,
      cur?.title && cur.id !== seed?.id ? chip('从正在放的这首起', 'radio', () => void loadYtm(cur)) : null,
      seed ? chip('为你混合', 'sparkles', () => void loadYtm(null)) : null)];
    if (tracks.length) ytmNodes.push(onlineTracksList(tracks, ctx));
    ytmHost.replaceChildren(...ytmNodes);
  }

  // 下半：网易云私人漫游，原样保留。
  async function loadFm(wantedMode = mode, wantedSubmode = submode) {
    const request = ++fmRequest;
    const q = `kind=fm&mode=${encodeURIComponent(wantedMode)}${wantedSubmode ? `&submode=${encodeURIComponent(wantedSubmode)}` : ''}`;
    const title = el('h2', {}, '网易云 · 私人漫游');
    let r;
    try {
      r = await api(`/api/music/online/browse?${q}`);
      if (r.error && !r.requiresLogin && !r.tracks?.length) throw new Error('FM unavailable');
    } catch {
      if (request !== fmRequest) return;
      if (!neHost.firstChild) neHost.replaceChildren(el('section', {class: 'spm-sect'}, title,
        chip('重试私人漫游', 'refresh', () => void loadFm(wantedMode, wantedSubmode))));
      toast('私人漫游没加载，请重试', 'warn');
      return;
    }
    if (request !== fmRequest) return;
    mode = wantedMode;
    submode = wantedSubmode;
    if (r.requiresLogin) {
      neHost.replaceChildren(el('section', { class: 'spm-sect' }, title,
        el('div', { class: 'spm-row' }, chip('连接网易云', 'cloud', () => openCloudLoginModal('netease', { onChanged: () => loadFm() })))));
      return;
    }
    const tracks = r.tracks || [];
    if (tracks.length) title.append(chip('开始漫游', 'play', () => musicPlayer.play(filterPlayableList(tracks).list, 0, 'online')), chip('换一批', 'refresh', () => void loadFm()));
    const modesEl = el('div', { class: 'spm-row', style: 'margin:10px 0 16px' },
      ...FM_MODES.map(([m, sm, label]) => {
        const selected = mode === m && submode === sm;
        const button = chip(label, null, () => void loadFm(m, sm), selected ? 'is-active' : '');
        button.setAttribute('aria-pressed', String(selected));
        return button;
      }));
    neHost.replaceChildren(el('section', { class: 'spm-sect' }, title, modesEl, onlineTracksList(tracks, ctx)));
  }

  const cur = musicPlayer.current();
  void loadFm().catch(() => {});
  await loadYtm(cur?.title ? cur : null);
  return [ytmHost, neHost];
}
export async function cloudDailyPage(ctx) {
  const r = await cachedApi('cloud:daily', '/api/music/online/browse?kind=daily', { cacheOk: (x) => Boolean(x?.tracks?.length) });
  const tracks = r.tracks || [];
  return [
    ctx.backBtn(),
    el('div', { class: 'spm-head' },
      el('div', {}, el('h1', {}, '每日推荐'), el('p', {}, `${tracks.length} 首`)),
      el('div', { class: 'spm-row' },
        tracks.length ? chip('播放全部', 'play', () => musicPlayer.play(filterPlayableList(tracks).list, 0, 'online'), 'spm-chip-primary') : null,
        tracks.length ? chip('随机', 'shuffle', () => musicPlayer.shuffle(tracks, 'online')) : null)),
    onlineTracksList(tracks, ctx),
  ];
}

export async function cloudPlaylistsPage(ctx) {
  const onChanged = () => { invalidateCloudCache('cloud:'); ctx.rerender(); };
  const [st, mine, pub, liked] = await Promise.all([
    cachedApi('cloud:status', '/api/music/online/status').catch(() => ({ accounts: {} })),
    cachedApi('cloud:my-playlists', '/api/music/online/browse?kind=my-playlists').catch(() => ({ items: [] })),
    cachedApi('cloud:playlists:rcmd', '/api/music/online/browse?kind=playlists&category=%E6%8E%A8%E8%8D%90').catch(() => ({ items: [] })),
    cachedApi('cloud:liked:0', '/api/music/online/browse?kind=liked&offset=0', { cacheOk: (x) => Boolean(x?.tracks?.length) }).catch((e) => ({ tracks: [], error: e?.message || '红心歌单暂时没取到' })),
  ]);
  const likedTracks = liked.tracks || [];
  const likedRest = () => {
    let off = liked.nextOffset ?? null;
    const seen = new Set(likedTracks.map((s) => s.id));
    return async () => {
      while (off != null) {
        const r = await api(`/api/music/online/browse?kind=liked&offset=${off}`);
        const fresh = (r.tracks || []).filter((s) => !seen.has(s.id));
        fresh.forEach((s) => seen.add(s.id));
        off = fresh.length ? (r.nextOffset ?? null) : null;
        const playable = fresh.filter((s) => !isNonSongTrack(s));
        if (playable.length) return playable;
        if (!fresh.length) break;
      }
      return [];
    };
  };
  const neteaseIdOf = (s) => {
    const raw = String(s?.onlineId || s?.id || '');
    return raw.startsWith('online:netease:') ? (raw.split(':')[2] || '') : '';
  };
  const startHeart = async () => {
    const pool = likedTracks.filter((s) => Boolean(neteaseIdOf(s)) && !isNonSongTrack(s));
    const seed = pool[Math.floor(Math.random() * pool.length)];
    if (!seed) { toast('红心歌单里没有可用于心动模式的网易云曲目'); return; }
    const neId = neteaseIdOf(seed);
    const h = await api(`/api/music/online/browse?kind=heart&id=${encodeURIComponent(neId)}`);
    const mix = filterPlayableList([seed, ...(h.tracks || [])], 0).list;
    if (mix.length) await musicPlayer.play(mix, 0, 'online');
    toast(`心动模式已开启 · ${mix.length} 首`);
  };
  return [
    el('div', { class: 'spm-head' },
      el('div', {}, el('h1', {}, '云端歌单'), el('p', {}, '网易云红心歌单、个人歌单与精选推荐')),
      el('div', { class: 'spm-row' }, ...accountButtons(st.accounts, onChanged))),
    likedTracks.length ? el('div', { class: 'spm-radio' },
      el('span', { class: 'spm-eyebrow' }, spIcon('heartFill'), el('span', {}, `我喜欢的音乐 · ${liked.total > 0 ? `${liked.total} 首` : `${likedTracks.length} 首`}`)),
      el('div', { class: 'spm-row' },
        chip('播放红心歌单', 'play', () => musicPlayer.playList(filterPlayableList(likedTracks).list, 0, { rest: likedRest(), source: 'online' }), 'spm-chip-primary'),
        chip('心动模式', 'sparkles', () => void startHeart()),
        chip('打开歌单', null, () => ctx.navigate('cloud-playlist', { kind: 'liked', title: '我喜欢的音乐' }, { user: true }))))
      : (liked.requiresLogin && !st.accounts?.netease?.loggedIn ? el('div', { class: 'spm-radio' },
        el('span', { class: 'spm-eyebrow' }, spIcon('cloud'), el('span', {}, '连接网易云后可查看你的红心歌单与自建歌单')),
        el('div', { class: 'spm-row' }, chip('连接网易云', 'cloud', () => openCloudLoginModal('netease', { onChanged }), 'spm-chip-primary')))
        : (liked.error ? el('p', { class: 'spm-note' }, liked.error) : null)),
    onlineShelf('我收藏与创建的歌单', mine.items, ctx, false),
    onlineShelf('精选歌单', pub.items, ctx, false),
  ];
}

export async function cloudPlaylistDetailPage(spec, ctx) {
  const kind = ['liked', 'ytm-mix', 'ytm-liked'].includes(spec?.kind) ? spec.kind : 'playlist';
  const pid = spec?.id || '';
  const songs = [];
  let nextOffset = 0;
  let title = spec?.title || '云端歌单';
  let desc = '';
  const subEl = el('p', {}, '');
  const listHost = el('div');
  const moreIssue = el('span', { class: 'spm-note', role: 'status' });
  const moreBtn = chip('再往下', null, () => {
    if (moreBtn.hasAttribute('aria-busy')) return;
    moreBtn.setAttribute('aria-disabled', 'true');
    moreBtn.setAttribute('aria-busy', 'true');
    moreIssue.textContent = '';
    void loadMore().catch(() => { moreIssue.textContent = '歌单没加载完，可以重试'; }).finally(() => {
      moreBtn.removeAttribute('aria-disabled');
      moreBtn.removeAttribute('aria-busy');
    });
  });
  const moreHost = el('div', { class: 'spm-row spm-more' }, moreBtn, moreIssue);
  let tracksBox = null;

  const pageQuery = (offset) => (kind === 'liked' ? `kind=liked&offset=${offset}` : kind.startsWith('ytm-') ? `kind=${kind}` : `kind=playlist&id=${encodeURIComponent(pid)}&offset=${offset}`);
  // 点播放时页面上只取到了前几页：从这一页往后接着取，取到的接进队列，直到整张歌单取完（不设上限）
  const rest = () => {
    let off = nextOffset;
    const seen = new Set(songs.map((s) => s.id));
    return async () => {
      while (off != null) {
        const r = await api(`/api/music/online/browse?${pageQuery(off)}`);
        const fresh = (r.tracks || []).filter((s) => !seen.has(s.id));
        fresh.forEach((s) => seen.add(s.id));
        off = fresh.length ? (r.nextOffset ?? null) : null;
        const playable = fresh.filter((s) => !isNonSongTrack(s));
        if (playable.length) return playable;
        if (!fresh.length) break;
      }
      return [];
    };
  };
  const playAt = (i) => {
    const { list, index } = filterPlayableList(songs, i);
    return musicPlayer.playList(list, index, { rest: rest(), source: 'online' });
  };
  const rowOpts = { playAt, thumbs: true, nowId: ctx.nowId || '', menuContext: ctx.menuContext, navigate: ctx.navigate, refreshBadge: ctx.refreshBadge };
  async function loadMore() {
    if (nextOffset == null) return;
    const off = nextOffset;
    const q = pageQuery(off);
    const r = off === 0
      ? await cachedApi(`cloud:pl:${q}`, `/api/music/online/browse?${q}`, { cacheOk: (x) => Boolean(x?.tracks?.length) })
      : await api(`/api/music/online/browse?${q}`);
    if (off > 0 && r.error && !r.tracks?.length) throw new Error('歌单分页暂时不可用');
    title = kind.startsWith('ytm-') ? title : (r.title || title);
    desc = r.description || desc;
    const startIdx = songs.length;
    const added = r.tracks || [];
    songs.push(...added);
    nextOffset = r.nextOffset ?? null;
    subEl.textContent = desc || `${songs.length} 首`;
    if (!tracksBox) {
      if (!songs.length) {
        listHost.replaceChildren(el('p', { class: 'spm-note' }, '这里还没有歌。'));
      } else {
        tracksBox = el('div', { class: 'spm-tracks' },
          el('div', { class: 'spm-tr is-stack spm-thead' }, el('span', { class: 'spm-n' }, ''), el('span', {}, '歌名'), el('span'), el('span', { class: 'spm-d' }, '时长'), el('span'), el('span')));
        const frag = document.createDocumentFragment();
        for (let i = 0; i < added.length; i++) frag.append(onlineTrackRow(added[i], startIdx + i, rowOpts));
        tracksBox.append(frag);
        listHost.replaceChildren(tracksBox);
      }
    } else if (added.length) {
      // 翻页增量追加新行，不销毁前面已渲染的 DOM
      const frag = document.createDocumentFragment();
      for (let i = 0; i < added.length; i++) frag.append(onlineTrackRow(added[i], startIdx + i, rowOpts));
      tracksBox.append(frag);
    }
    if (nextOffset == null) moreHost.replaceChildren();
  }
  await loadMore();
  return [
    ctx.backBtn(),
    el('div', { class: 'spm-head' },
      el('div', {}, el('h1', {}, title), subEl),
      el('div', { class: 'spm-row' },
        songs.length ? chip('播放', 'play', () => musicPlayer.playList(filterPlayableList(songs).list, 0, { rest: rest(), source: 'online' }), 'spm-chip-primary') : null,
        songs.length ? chip('随机', 'shuffle', () => musicPlayer.playList(songs, 0, { rest: rest(), shuffle: true, source: 'online' })) : null)),
    listHost,
    moreHost,
  ];
}

export async function cloudAlbumDetailPage(spec, ctx) {
  const rawId = String(spec?.id || '');
  const prov = spec?.provider || (rawId.startsWith('qq:') ? 'qq' : (rawId.startsWith('ytm:') ? 'youtube' : 'netease'));
  const cleanId = rawId.replace(/^qq:/, '');
  const url = `/api/music/online/browse?kind=album&provider=${encodeURIComponent(prov)}&id=${encodeURIComponent(cleanId)}`;
  const r = await cachedApi(`cloud:album:${prov}:${cleanId}`, url, { cacheOk: (x) => Boolean(x?.tracks?.length) });
  const tracks = r.tracks || [];
  const albumTitle = r.title || spec?.title || '云端专辑';
  const albumObj = { id: cleanId, provider: prov, title: albumTitle, subtitle: spec?.subtitle || tracks[0]?.artist || '', imageId: spec?.imageId || tracks[0]?.coverArt };
  return [
    ctx.backBtn(),
    el('div', { class: 'spm-hero' },
      el('span', { class: 'spm-cover' }, coverImg(albumObj, 600, '', albumTitle)),
      el('div', {},
        el('span', { class: 'spm-kicker' }, `${SOURCE_SHORT[prov] || prov}专辑`),
        el('h1', {}, albumTitle),
        el('p', { class: 'spm-meta' }, [albumObj.subtitle, `${tracks.length} 首`].filter(Boolean).join(' · ')),
        el('div', { class: 'spm-row' },
          tracks.length ? chip('播放', 'play', () => musicPlayer.play(filterPlayableList(tracks, -1, { keepTalk: true }).list, 0, 'online'), 'spm-chip-primary') : null,
          tracks.length ? chip('随机', 'shuffle', () => musicPlayer.shuffle(tracks, 'online')) : null,
          (prov === 'netease' || prov === 'qq' || prov === 'youtube') && tracks.length ? chip('整张入库', 'download', () => ingestAlbumAction(albumObj, { navigate: ctx.navigate, onSubmitted: ctx.refreshBadge })) : null))),
    onlineTracksList(tracks, ctx, { thumbs: false, preserveOrder: true }),
  ];
}

const searchCache = createSearchCache();
let searchAbort = null;
let lateTimer = 0;

/** 离开搜索页时立即中止在途搜索与慢源补拉定时器。 */
export function abortActiveSearch() {
  if (lateTimer) { clearTimeout(lateTimer); lateTimer = 0; }
  searchAbort?.abort();
  searchAbort = null;
}
const localCard = (a, type) => (a.online ? a : (type === 'album'
  ? { ...a, title: a.name, subtitle: a.artist, type: 'album', provider: 'local', local: true }
  : { ...a, title: a.name, subtitle: `${a.albumCount || 0} 张专辑`, type: 'artist', provider: 'local', local: true }));

/** 取一页搜索结果，同一个词同一页只取一次；被限流、没取到的不进缓存。 */
async function fetchSearch(q, part, offset, signal) {
  const key = `${part}|${offset}|${q}`;
  const hit = searchCache.get(key);
  if (hit) return hit;
  const query = part === 'local'
    ? `q=${encodeURIComponent(q)}&type=all&sources=local`
    : `q=${encodeURIComponent(q)}&type=${offset > 0 ? 'song' : 'all'}&sources=all&offset=${offset}&local=0`;
  const r = await api(`/api/music/online/search?${query}`, { signal });
  // 还有音源没回来的结果不进缓存：等它们补齐后由搜索页自己存一份完整的
  const failed = part === 'online' && (isThrottled(r.online?.warnings) || r.online?.available === false || (r.online?.pending || []).length > 0);
  if (!failed && !r.local?.error) searchCache.set(key, r);
  return r;
}

/**
 * 统一搜索页。马上返回：曲库的结果先到先画，全网的结果到了再补上，中间有「正在搜」。
 * 全网只按「全部音源」取一次，切音源、开关合并都在已取到的结果里筛，不再发请求。
 */
export async function unifiedSearchPage(q, ctx) {
  let src = ctx.searchState?.src || 'all';
  let merge = ctx.searchState?.merge ?? true;
  const total = el('p');
  const sourceBar = el('div', { class: 'spm-src-tabs', role: 'tablist', 'aria-label': '按音源筛选' });
  const results = el('div');
  const sourceSlot = el('div', { class: 'spm-search-sources' }, sourceBar);
  const root = el('div', { class: 'spm-search-page' },
    el('div', { class: 'spm-head' }, el('div', {}, el('h1', {}, `搜「${q}」`), total)), sourceSlot, results);
  const sourceButtons = new Map();
  const pick = (id) => { src = id; if (ctx.searchState) ctx.searchState.src = id; paint(); };
  const mergeButton = el('button', {
    type: 'button', class: 'spm-src-tab spm-merge', title: '同名同歌手的并成一条',
    onclick: () => { merge = !merge; if (ctx.searchState) ctx.searchState.merge = merge; paint(); },
  }, spIcon('layers'), '合并同曲');
  sourceBar.append(mergeButton);
  abortActiveSearch();
  const ctrl = new AbortController();
  searchAbort = ctrl;

  const st = {
    local: null,            // { songs, albums, artists }；null 表示还没回来
    localProblem: false,
    online: [],             // 已取到的在线歌曲（各页累加）
    cards: { albums: [], artists: [], playlists: [] },
    nextOffset: null,
    pending: true,          // 第一页全网结果还在路上
    more: false,            // 正在取下一页
    problem: '',            // 全网没取到的原因
    throttled: false,
    notes: [],
    late: [],               // 还在搜的慢音源（B 站常要四五秒），到了自动补上
    incomplete: [],
  };

  function paint() {
    // Preserve the user's current target when a slower source fills in results.
    const focused = document.activeElement;
    const focusedRow = root.contains(focused) ? focused.closest('.spm-tr[data-song-id]') : null;
    const controlLabel = focusedRow && focused !== focusedRow ? focused.getAttribute('aria-label') : '';
    const focusedCard = root.contains(focused) && focused.dataset.searchCard;
    const onHeart = focusedRow && focused.matches('.spm-heart');
    const localSongs = st.local?.songs || [];
    const counts = sourceCounts(localSongs, st.online);
    // 音源逐个到齐；只更新数字、追加新筛选，不能撤掉正在操作的按钮。
    const tabs = SOURCE_FILTERS.filter(([id]) => id === 'all' || counts[id]);
    const active = tabs.length > 2 && counts[src] ? src : 'all';
    const list = searchView({ localSongs, onlineSongs: st.online, src: active, merge });
    sourceBar.hidden = tabs.length <= 2;
    let before = mergeButton;
    for (const [id, label] of tabs.slice().reverse()) {
      let tab = sourceButtons.get(id);
      if (!tab) {
        const count = id === 'all' ? null : el('span', { class: 'num' });
        const button = el('button', { type: 'button', role: 'tab', class: 'spm-src-tab',
          onclick: () => pick(id),
        }, SOURCE_SHORT[id] || label, count);
        tab = { button, count };
        sourceButtons.set(id, tab);
        sourceBar.insertBefore(button, before);
      }
      if (tab.count) tab.count.textContent = String(counts[id]);
      tab.button.classList.toggle('is-active', active === id);
      tab.button.setAttribute('aria-selected', String(active === id));
      before = tab.button;
    }
    mergeButton.hidden = active !== 'all';
    mergeButton.classList.toggle('is-active', merge);
    mergeButton.setAttribute('aria-pressed', String(merge));

    const status = st.pending
      ? el('p', { class: 'spm-note spm-searching', role: 'status' }, el('span', { class: 'spm-spin', 'aria-hidden': 'true' }), '正在搜全网音源…')
      : (st.problem ? el('div', { class: 'spm-row spm-search-problem', role: 'status' },
        el('span', { class: 'spm-note' }, st.throttled ? '搜得太勤，稍等一下再搜。' : `全网结果没取到：${st.problem}`),
        chip('重试', 'refresh', () => void loadOnline(st.online.length && st.nextOffset != null ? st.nextOffset : 0))) : null);
    const notes = !st.pending && !st.problem && st.notes.length ? el('p', { class: 'spm-note' }, st.notes.join('；')) : null;
    const late = !st.pending && !st.problem && st.late.length ? el('p', { class: 'spm-note spm-searching', role: 'status' },
      el('span', { class: 'spm-spin', 'aria-hidden': 'true' }), `${st.late.map((id) => SOURCE_SHORT[id] || id).join('、')} 还在搜，到了自动补上`) : null;

    const localStatus = st.localProblem ? el('div', { class: 'spm-row spm-search-problem' },
      el('span', { class: 'spm-note', role: 'status' }, '曲库结果没取到，在线结果仍可使用。'),
      chip('重试曲库', 'refresh', () => void loadLocal())) : null;
    const incomplete = st.incomplete.length ? el('p', { class: 'spm-note', role: 'status' },
      `${st.incomplete.map((id) => SOURCE_SHORT[id] || id).join('、')} 暂未返回结果。`) : null;
    const empty = !list.length && !st.pending && st.local && !st.problem && !st.late.length && !st.incomplete.length
      ? el('p', { class: 'spm-note' }, '没有找到匹配的曲目。') : null;
    const moreBtn = st.nextOffset != null && active !== 'local' ? el('div', { class: 'spm-row spm-more' },
      st.more ? el('span', { class: 'spm-note spm-searching' }, el('span', { class: 'spm-spin', 'aria-hidden': 'true' }), '正在取…')
        : chip('加载更多在线结果', null, () => void loadOnline(st.nextOffset))) : null;

    const dedupeCards = (arr, keyFn) => {
      const seen = new Set();
      return arr.filter((c) => {
        const k = keyFn(c);
        if (!k || seen.has(k)) return false;
        seen.add(k);
        return true;
      });
    };
    const normKey = (s) => String(s || '').trim().toLowerCase().replace(/\s+/g, '');
    const rawAlbums = [
      ...(st.local?.albums || []).map((a) => localCard(a, 'album')),
      ...(active === 'local' ? [] : st.cards.albums),
    ];
    const rawArtists = [
      ...(st.local?.artists || []).map((a) => localCard(a, 'artist')),
      ...(active === 'local' ? [] : st.cards.artists),
    ];
    const albums = dedupeCards(rawAlbums, (a) => `${normKey(a.title)}|${normKey(a.subtitle)}`);
    const artists = dedupeCards(rawArtists, (a) => normKey(a.title));
    const allSources = active === 'all' || active === 'local';
    total.textContent = st.pending && !st.local ? '正在搜…' : `${list.length} 首${st.pending ? '，全网的还在搜' : ''}`;
    // 维持音源栏高度。迟到的专辑、歌手和状态不能把已能点击的歌曲推下去。
    if (sourceSlot.lastElementChild !== sourceBar) sourceSlot.lastElementChild.remove();
    if (st.pending && sourceBar.hidden && status) sourceSlot.append(status);
    results.replaceChildren(...[
      list.length ? el('section', { class: 'spm-sect', style: 'margin-top:0' },
        onlineTracksList(list, ctx, { single: true, source: 'search' })) : empty,
      moreBtn,
      !st.pending ? status : null, notes, late, localStatus, incomplete,
      artists.length ? onlineShelf('歌手', artists, ctx, allSources) : null,
      albums.length ? onlineShelf('专辑', albums, ctx, allSources) : null,
      active !== 'local' && st.cards.playlists.length ? onlineShelf('云端歌单', st.cards.playlists, ctx, false) : null,
    ].filter(Boolean));
    if (focusedRow) {
      const row = root.querySelector(`[data-song-id="${CSS.escape(focusedRow.dataset.songId)}"]`);
      const target = focusedRow === focused ? row
        : onHeart ? row?.querySelector('.spm-heart')
        : controlLabel ? row?.querySelector(`button[aria-label="${CSS.escape(controlLabel)}"]`) : null;
      target?.focus({ preventScroll: true });
    } else if (focusedCard) {
      const card = root.querySelector(`[data-search-card="${CSS.escape(focusedCard)}"]`);
      if (card?.getClientRects().length) card.focus({ preventScroll: true });
    }
  }

  async function loadOnline(offset) {
    if (ctrl.signal.aborted || (offset > 0 && st.more)) return;
    if (offset > 0) st.more = true; else st.pending = true;
    st.problem = ''; st.throttled = false;
    paint();
    try {
      const r = await fetchSearch(q, 'online', offset, ctrl.signal);
      if (ctrl.signal.aborted) return;
      const o = r.online || {};
      const warnings = o.warnings || [];
      if (isThrottled(warnings) && !(o.tracks || []).length) {
        st.throttled = true; st.problem = warnings.join('；');
      } else if (o.available === false) {
        st.problem = warnings.join('；') || '在线音乐服务未连接';
      } else {
        const seen = new Set(st.online.map((x) => x.id));
        st.online.push(...(o.tracks || []).filter((x) => !seen.has(x.id)));
        st.nextOffset = o.nextOffset ?? null;
        st.notes = warnings;
        if (offset === 0) {
          st.cards = { albums: o.albums || [], artists: o.artists || [], playlists: o.playlists || [] };
          st.late = o.pending || [];
          st.incomplete = [];
          if (st.late.length) void loadLate(r, 1, new Set((o.tracks || []).map((x) => x.id)));
        }
      }
    } catch (e) {
      if (ctrl.signal.aborted || e?.name === 'AbortError') return;
      st.problem = e?.message || '网关这会儿连不上';
      st.throttled = isThrottled([st.problem]);
    }
    if (offset > 0) st.more = false; else st.pending = false;
    paint();
  }

  /** 第一页回来时还有音源没搜完：隔一会儿用同一个词再取（网关那边已经搜好放着了），最多三次。 */
  async function loadLate(first, round, firstIds) {
    await new Promise((done) => {
      if (lateTimer) clearTimeout(lateTimer);
      const onAbort = () => { clearTimeout(lateTimer); lateTimer = 0; done(); };
      ctrl.signal.addEventListener('abort', onAbort, { once: true });
      lateTimer = setTimeout(() => { lateTimer = 0; ctrl.signal.removeEventListener('abort', onAbort); done(); }, round === 1 ? 1500 : 2500);
    });
    if (ctrl.signal.aborted) return;
    let o = null;
    try {
      const r = await api(`/api/music/online/search?q=${encodeURIComponent(q)}&type=song&sources=all&offset=0&local=0`, { signal: ctrl.signal });
      o = r.online || {};
    } catch { /* 这一轮没取到就算了，下一轮再试 */ }
    if (ctrl.signal.aborted) return;
    if (o && o.available !== false && !isThrottled(o.warnings)) {
      const tracks = o.tracks || [];
      appendLate(st.online, tracks);
      tracks.forEach((x) => firstIds.add(x.id));
      st.late = o.pending || [];
    }
    if (st.late.length && round < 3) { paint(); return void loadLate(first, round + 1, firstIds); }
    st.incomplete = st.late;
    st.late = [];
    // Only cache a complete first page. Reopening an incomplete search must try again.
    if (!st.incomplete.length) {
      searchCache.set(`online|0|${q}`, { ...first, online: { ...first.online, tracks: st.online.filter((x) => firstIds.has(x.id)), pending: [] } });
    }
    paint();
  }

  async function loadLocal() {
    if (ctrl.signal.aborted) return;
    st.localProblem = false;
    paint();
    try {
      const r = await fetchSearch(q, 'local', 0, ctrl.signal);
      if (!ctrl.signal.aborted) { st.local = r.local || { songs: [], albums: [], artists: [] }; st.localProblem = Boolean(st.local.error); }
    } catch {
      if (!ctrl.signal.aborted) st.localProblem = true;
    }
    if (!ctrl.signal.aborted) paint();
  }
  void loadLocal();
  if (ctx.searchState?.typing) {
    const timer = setTimeout(() => void loadOnline(0), 280);
    ctrl.signal.addEventListener('abort', () => clearTimeout(timer), { once: true });
  } else void loadOnline(0);
  return [root];
}
