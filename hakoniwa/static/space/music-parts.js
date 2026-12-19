// 新空间听歌页的共用部件（2026-11-12）：清爽界面的唱机舱和曲库的播放条用同一套播控；歌词、右栏（歌词 / 接下来 / 虹夏）、
// 每首歌的菜单两种待法共用。都只读写全桌面唯一的播放内核（musicPlayer / musicAuto），自己不存播放状态。
// 虹夏说的话一律来自她（musicAuto 的提议、歌上带的 why），这里不替她写句子。

import { el, api, post, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import {
  captureFocusReturn,
  computeFixedPopoverPosition,
  getFixedContainingBlockOffset,
  isAnchorClippedByAncestor,
  registerDismissableLayer,
  watchFixedPopover,
} from './overlay-primitives.js';
import { musicPlayer, musicSegment, musicAuto, musicRadio, coverUrl, mmss } from '../views/os-music.js';
import { songTalkContext } from './space-stay.js';
import {
  buildItems,
  activeIndex,
  activeIndices,
  lineEndMs,
  splitWord, lyricPhrases, wrapLyricParts,
  getPosYSpringPolicy,
  computeStaggerDelays,
  wordMotion,
  interludeState,
  isCreditLine,
  isPureMusicLine,
} from './music-lyric-model.js';
import { reduced as reduceMotion, run, slideIndicator, enter, leave, collapse, createSpringPool } from './motion.js';

export const FALLBACK_COVER = '/static/assets/os-icons/vinyl.webp';
export const cleanName = (n) => String(n || '').replace(/^🟠\s*/, '');

export const iconBtn = (name, label, onclick, cls = '') => el('button', {
  type: 'button', class: `sp-icon-btn ${cls}`.trim(), 'aria-label': label, title: label, onclick,
}, spIcon(name));

export async function setSongMoment(song, kind) {
  if (!song?.id) return false;
  try {
    await post('/api/music/moment', { song_id: song.id, title: song.title || '', artist: song.artist || '', kind });
  } catch {
    toast('没记下', 'error');
    return false;
  }
  const line = kind === 'cool' ? '先放一放' : kind === 'more' ? '接下来多靠一点' : '好';
  toast(line, 'ok', kind && kind !== 'off' ? { action: { label: '撤销', run: () => setSongMoment(song, 'off') } } : undefined);
  try {
    if (musicRadio.state().active) await musicRadio.refreshUpcoming();
  } catch { /* 下一轮续播仍会读到 */ }
  return true;
}

export const chip = (label, name, onclick, cls = '') => el('button', {
  type: 'button', class: `sp-chip-btn ${cls}`.trim(), 'aria-label': label, title: label, onclick,
}, name ? spIcon(name) : null, el('span', {}, label));

export function coverImg(target, size = 300, cls = '', alt = '') {
  const img = el('img', {
    class: cls || null,
    src: target ? coverUrl(target, size) : FALLBACK_COVER,
    alt,
    loading: 'lazy',
    decoding: 'async',
    fetchpriority: size <= 160 ? 'low' : null,
  });
  img._songTarget = target && typeof target === 'object' ? target : null;
  img.addEventListener('error', () => {
    const t = img._songTarget;
    const onlineSrc = t?.onlineCover && t.onlineCover !== t.coverArt ? coverUrl(t.onlineCover, size) : '';
    if (onlineSrc && !img.dataset.onlineFallback && !img.src.includes(encodeURIComponent(t.onlineCover))) {
      img.dataset.onlineFallback = '1';
      img.src = onlineSrc;
      return;
    }
    if (!img.src.endsWith(FALLBACK_COVER)) img.src = FALLBACK_COVER;
  });
  return img;
}

const ARTIST_SPLIT_RE = /\s*(?:、|，|,|\/|／|&|＆|;|×|\bfeat\.?|\bft\.?)\s*/i;
export const splitArtistNames = (raw) => [...new Set(String(raw || '').split(ARTIST_SPLIT_RE).map((x) => x.trim()).filter(Boolean))];
export const hasSongAlbum = (song) => Boolean(song && (song.albumId || song.onlineAlbumId));

export function goSongAlbum(song, navigate, opts = { user: true }) {
  if (!song || !navigate) return false;
  if (song.albumId) { navigate('album', song.albumId, opts); return true; }
  if (song.onlineAlbumId) {
    navigate('cloud-album', {
      id: song.onlineAlbumId,
      provider: song.provider,
      title: song.album,
      subtitle: song.artist,
      imageId: song.onlineCover || song.coverArt,
    }, opts);
    return true;
  }
  return false;
}

export function artistLinkNodes(song, navigate) {
  const names = splitArtistNames(song?.artist);
  if (!names.length) return [];
  if (!navigate) return [names.join('、')];
  const isOnline = String(song?.id || '').startsWith('online:');
  return names.flatMap((n, i) => [
    i ? '、' : null,
    el('button', {
      type: 'button',
      class: 'spm-artist-link',
      title: `去「${n}」的歌手页`,
      onclick: (e) => {
        e.stopPropagation();
        if (names.length === 1 && song?.artistId && !isOnline) navigate('artist', song.artistId, { user: true });
        else navigate('artist-name', n, { user: true });
      },
    }, n),
  ]).filter(Boolean);
}

export function albumLinkNode(song, navigate, text = song?.album) {
  if (!text) return null;
  if (!navigate || !hasSongAlbum(song)) return text;
  return el('button', {
    type: 'button',
    class: 'spm-artist-link',
    title: `去专辑「${text}」`,
    onclick: (e) => { e.stopPropagation(); goSongAlbum(song, navigate); },
  }, text);
}

import { isKaraokeOrInstTrack, isNonSongTrack, filterPlayableList } from './music-library-list.js';
export { isKaraokeOrInstTrack, isNonSongTrack, filterPlayableList };

/** 喜欢 / 取消喜欢。成功后队列里的同一首也跟着变。返回最新的状态。 */
export async function toggleStar(song) {
  const on = !song.starred;
  try {
    // 带上时长：网上的歌服务端要判曲库里有没有同一首（歌手名写法不同时靠时长认），有就点在曲库那首上，不再入库一份
    const r = await post(`/api/music/star/${encodeURIComponent(song.id)}`, { on, title: song.title || '', artist: song.artist || '', duration: song.duration || null });
    song.starred = on;
    musicPlayer.updateSong(song.id, { starred: on });
    if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function') {
      window.dispatchEvent(new CustomEvent('hk-music-star-change', { detail: { id: song.id, starred: on } }));
    }
    // 在线的歌点了红心会自动入库：说一声，免得他再去点「加入曲库」
    const ing = r?.ingest?.state;
    if (on && ing === 'submitted') toast('已收藏，正在送进曲库');
    else if (on && ing === 'in_library') toast('已收藏，曲库里那首也点了红心');
    else if (on && ing === 'failed') toast('已收藏；入库没送成，可以在「加入曲库」里再试', 'error');
    return on;
  } catch (e) {
    // 服务端说了为什么不行（比如这个音源的歌要先加入曲库）就照实说，别只报「没改成」
    toast(e?.status === 409 && e?.message ? e.message : '没改成，稍后再试', 'error');
    return !on;
  }
}

const paint = (range, pct) => range.style.setProperty('--spm-pct', `${Math.max(0, Math.min(100, pct))}%`);

/** 从封面取一个主色给进度条和当前歌词用；封面接近黑白灰就返回 null（用默认强调色）。 */
export function coverTint(url) {
  return new Promise((resolve) => {
    if (typeof Image === 'undefined' || !url) { resolve(null); return; }
    const im = new Image();
    im.onload = () => {
      try {
        const cv = document.createElement('canvas');
        cv.width = cv.height = 24;
        const g = cv.getContext('2d', { willReadFrequently: true });
        g.drawImage(im, 0, 0, 24, 24);
        const d = g.getImageData(0, 0, 24, 24).data;
        let r = 0, gr = 0, b = 0, w = 0, satSum = 0;
        for (let i = 0; i < d.length; i += 4) {
          const mx = Math.max(d[i], d[i + 1], d[i + 2]), mn = Math.min(d[i], d[i + 1], d[i + 2]);
          const sat = mx ? (mx - mn) / mx : 0, wt = sat * sat + 0.02;      // 越鲜艳的像素说话越响
          r += d[i] * wt; gr += d[i + 1] * wt; b += d[i + 2] * wt; w += wt; satSum += sat;
        }
        if (satSum / (d.length / 4) < 0.08) { resolve(null); return; }
        r /= w * 255; gr /= w * 255; b /= w * 255;
        const mx = Math.max(r, gr, b), mn = Math.min(r, gr, b), dl = mx - mn;
        let h = 0;
        if (dl) h = mx === r ? ((gr - b) / dl) % 6 : mx === gr ? (b - r) / dl + 2 : (r - gr) / dl + 4;
        h = Math.round(h * 60 + 360) % 360;
        const l = (mx + mn) / 2, s = dl ? dl / (1 - Math.abs(2 * l - 1)) : 0;
        resolve(`hsl(${h} ${Math.round(Math.max(0.5, Math.min(0.85, s)) * 100)}% 74%)`);   // 提到能在深色透明玻璃上当字色的亮度
      } catch { resolve(null); }
    };
    im.onerror = () => resolve(null);
    im.src = url;
  });
}

let unmuteTo = 0.8;      // 静音前的音量，两套播控共用

/** 一套播控的元素（封面、歌名、进度、上一首/播放/下一首、循环、打乱、喜欢、音量）。布局由调用的地方决定。 */
export function createControls({ onPlayEmpty = () => {}, onOpenRadio = null, navigate = null } = {}) {
  const cover = coverImg(null, 300, 'sp-vinyl-cover', '当前封面');
  const title = el('span', {}, '还没放歌');
  // 类名别用 spm-pick：那是「换一份歌词」面板的。2026-11-16 两处重名，面板被套上这颗标签的琥珀底和大圆角（一大块黄），标签被拉成一长条
  const pick = el('span', { class: 'spm-her-pick', hidden: true }, '推荐选曲');
  const radioPill = el('button', {
    type: 'button', class: 'spm-radio-pill', hidden: true, title: '正在收听无限流电台（点开驾驶舱）',
    onclick: (e) => { e.stopPropagation(); onOpenRadio?.(); },
  }, spIcon('radio'), el('span', {}, '电台'));
  const meta = el('span', {}, '');
  const cur = el('span', { class: 'num' }, '0:00');
  const dur = el('span', { class: 'num' }, '0:00');
  // 拖进度条：拖的时候只挪滑块和时间，松手才真的跳过去（原来每动一下就跳一次，声音会一卡一卡）
  let seekLoad = null;
  const previewingSeek = () => seekLoad !== null && seekLoad === musicPlayer.loadVersion();
  const seek = el('input', {
    type: 'range', class: 'spm-range', min: '0', max: '1000', value: '0', 'aria-label': '播放进度',
    oninput: () => {
      seekLoad ??= musicPlayer.loadVersion();
      if (!previewingSeek()) { syncProgress(musicPlayer.progress()); return; }
      paint(seek, Number(seek.value) / 10);
      cur.textContent = mmss((Number(seek.value) / 1000) * musicPlayer.duration());
    },
    onchange: () => {
      const shouldSeek = previewingSeek();
      seekLoad = null;
      // 上一首仍拖着时换歌，松手不改新歌进度。
      if (!shouldSeek) { syncProgress(musicPlayer.progress()); return; }
      const d = musicPlayer.duration();
      if (d > 0 && musicPlayer.has()) musicPlayer.command('seek', { seconds: (Number(seek.value) / 1000) * d });
    },
    onblur: () => { seekLoad = null; },
  });
  const prev = iconBtn('prev', '上一首', () => musicPlayer.prev());
  const next = iconBtn('next', '下一首', () => musicPlayer.next());
  const play = el('button', {
    type: 'button', class: 'sp-play-fab', 'aria-label': '播放',
    onclick: () => (musicPlayer.has() ? musicPlayer.toggle() : onPlayEmpty()),
  }, spIcon('play', 'sp-ico sp-ico-play'), spIcon('pause', 'sp-ico sp-ico-pause'));
  const repeat = iconBtn('repeat', '循环：关', () => {
    const now = musicPlayer.meta().repeat;
    musicPlayer.command('repeat', { mode: now === 'off' ? 'all' : now === 'all' ? 'one' : 'off' });
  });
  const shuffle = iconBtn('shuffle', '随机播放：关', async () => {
    const s = musicPlayer.meta();
    if (!s.queueLength) { toast('播放列表还是空的'); return; }
    await musicPlayer.command('shuffle');
    const on = musicPlayer.meta().shuffled;
    toast(on ? '已开启随机播放' : '已恢复顺序播放');
  });
  const heart = iconBtn('heart', '喜欢', async () => {
    const s = musicPlayer.current();
    if (s) await toggleStar(s);
  }, 'spm-heart');
  const dislike = iconBtn('ban', '不喜欢 · 跳过并减少此类推荐', async () => {
    const s = musicPlayer.current();
    if (s) await musicRadio.dislikeCurrent();
  }, 'spm-dislike');
  const sleep = iconBtn('moon', '睡眠定时', (e) => openSleepMenu(e.currentTarget));
  const volIcon = iconBtn('volume', '静音', () => {
    const v = musicPlayer.meta().volume ?? 1;
    if (v > 0) { unmuteTo = v; musicPlayer.command('volume', { value: 0 }); }
    else musicPlayer.command('volume', { value: unmuteTo > 0 ? unmuteTo : 0.8 });
  }, 'spm-vol-btn');
  const vol = el('input', {
    type: 'range', class: 'spm-range spm-vol', min: '0', max: '100', value: '100', 'aria-label': '音量',
    oninput: () => { paint(vol, Number(vol.value)); musicPlayer.command('volume', { value: Number(vol.value) / 100 }); },
  });
  let was = {};

  function swapCoverSmoothly(nextSrc, songObj = null) {
    cover._songTarget = songObj && typeof songObj === 'object' ? songObj : null;
    delete cover.dataset.onlineFallback;
    const prevSrc = cover.getAttribute('data-src') || cover.getAttribute('src') || '';
    if (prevSrc === nextSrc) return;
    cover.setAttribute('data-src', nextSrc);
    const wrap = cover.parentElement;
    if (!was.key || reduceMotion() || !wrap || !wrap.classList?.contains('sp-vinyl-disc-wrap')) {
      cover.src = nextSrc;
      if (was.key && !reduceMotion()) {
        run(cover, [{ opacity: 0.72, scale: '0.96' }, { opacity: 1, scale: '1' }], { spring: 'smooth', id: 'hk-cover' });
      }
      return;
    }
    wrap.querySelectorAll('.sp-vinyl-cover-ghost').forEach((g) => g.remove());
    const ghost = el('img', { class: 'sp-vinyl-cover-ghost', src: prevSrc || FALLBACK_COVER, alt: '', 'aria-hidden': 'true' });
    wrap.append(ghost);
    cover.src = nextSrc;
    run(cover, [{ scale: '1.04' }, { scale: '1' }], { ease: 'out', dur: 4, id: 'hk-cover' });
    leave(ghost, { to: 'fade' }).then(() => ghost.remove());
  }

  function sync(c) {
    const s = c.song;
    if (c.playing !== was.playing) {
      play.classList.toggle('is-playing', Boolean(c.playing));
      play.setAttribute('aria-label', c.playing ? '暂停' : '播放');
    }
    const rep = c.snap.repeat;
    if (rep !== was.rep) {
      repeat.replaceChildren(spIcon(rep === 'one' ? 'repeatOne' : 'repeat'));
      repeat.classList.toggle('is-active', rep !== 'off');
      const label = rep === 'one' ? '循环：单曲' : rep === 'all' ? '循环：列表' : '循环：关';
      repeat.setAttribute('aria-label', label); repeat.title = label;
    }
    const shuf = Boolean(c.snap.shuffled);
    if (shuf !== was.shuf) {
      shuffle.classList.toggle('is-active', shuf);
      shuffle.setAttribute('aria-pressed', String(shuf));
      const label = shuf ? '随机播放：开' : '随机播放：关';
      shuffle.setAttribute('aria-label', label); shuffle.title = label;
    }
    const key = s ? `${s.id}|${s.title}|${s.artist}|${s.artistId || ''}|${s.album}|${s.albumId || s.onlineAlbumId || ''}|${s.by || ''}` : '';
    if (key !== was.key) {
      title.textContent = s ? (s.title || '未知曲目') : '还没放歌';
      // 每位歌手、专辑各是一个入口（多位歌手时点谁去谁；没有专辑页的专辑只显示名字）
      const who = s ? artistLinkNodes(s, navigate) : [];
      const alb = s?.album ? albumLinkNode(s, navigate, s.album) : null;
      meta.replaceChildren(...(s ? [...who, who.length && alb ? ' · ' : '', alb || ''] : ['到曲库里挑一首']));
      pick.hidden = !(s && s.by === 'nijika');
      swapCoverSmoothly(s ? coverUrl(s, 300) : FALLBACK_COVER, s);
    }
    const starred = Boolean(s && s.starred);
    if (starred !== was.starred || key !== was.key) {
      const justLiked = starred && !was.starred && key === was.key;
      heart.classList.toggle('is-on', starred);
      const label = starred ? '取消喜欢' : '喜欢';
      heart.setAttribute('aria-label', label); heart.title = label;
      heart.disabled = !s;
      dislike.disabled = !s;
      if (justLiked) {
        run(heart, [{ scale: '0.82' }, { scale: '1.22', offset: 0.45 }, { scale: '1' }], { spring: 'bouncy', id: 'hk-heart' });
      }
    }
    const rs = musicRadio.state();
    const rText = rs.active ? (rs.station?.title || '电台') : '';
    if (rText !== was.rText) {
      radioPill.hidden = !rs.active;
      if (rText) radioPill.lastChild.textContent = rText;
    }
    dur.textContent = mmss(c.dur);
    if (!previewingSeek()) {
      cur.textContent = mmss(c.pos);
      const pct = c.dur > 0 ? Math.min(100, (c.pos / c.dur) * 100) : 0;
      seek.value = String(Math.round(pct * 10));
      paint(seek, pct);
    }
    const v = Math.round((c.snap.volume ?? 1) * 100);
    if (document.activeElement !== vol || Number(vol.value) !== v) {
      vol.value = String(v);
      paint(vol, v);
    }
    const muted = v === 0;
    if (muted !== was.muted) {
      volIcon.classList.toggle('is-muted', muted);
      volIcon.replaceChildren(spIcon(muted ? 'volumeOff' : 'volume'));
      const label = muted ? '取消静音' : '静音';
      volIcon.setAttribute('aria-label', label); volIcon.title = label;
    }
    const sl = c.snap.sleep;
    const slLabel = !sl ? '睡眠定时' : sl.afterSong ? '放完这首就停（点开可以取消）' : `${Math.max(1, Math.ceil((sl.at - Date.now()) / 60000))} 分钟后停（点开可以取消）`;
    if (slLabel !== was.slLabel) {
      sleep.classList.toggle('is-active', Boolean(sl));
      sleep.setAttribute('aria-label', slLabel); sleep.title = slLabel;
    }
    was = { playing: c.playing, rep, shuf, key, starred, slLabel, muted, rText };
  }

  function syncProgress(p) {
    const pos = Number(p?.time ?? p?.position) || 0;
    const d = Number(p?.duration) || 0;
    const dStr = mmss(d);
    if (dur.textContent !== dStr) dur.textContent = dStr;
    if (!previewingSeek()) {
      const cStr = mmss(pos);
      if (cur.textContent !== cStr) cur.textContent = cStr;
      const pct = d > 0 ? Math.min(100, (pos / d) * 100) : 0;
      const vStr = String(Math.round(pct * 10));
      if (seek.value !== vStr) seek.value = vStr;
      paint(seek, pct);
    }
  }

  return { cover, title, pick, radioPill, meta, cur, dur, seek, prev, next, play, repeat, shuffle, heart, dislike, sleep, volIcon, vol, sync, syncProgress };
}

// ---------- 歌词 ----------
const LYRICS_CACHE_TTL = 5 * 60 * 1000;
const LYRICS_CACHE_CAP = 100;
const lyricsCache = new Map();       // id -> { at, promise }
const lyricViews = new Set();

function lyricSig(data) {
  if (!data) return '';
  if (data.hidden) return 'hidden';
  return String(data.cid || '');
}

function putLyricsCache(id, promise) {
  lyricsCache.delete(id);
  const entry = { at: Date.now(), promise, sig: '' };
  promise.then((data) => { entry.sig = lyricSig(data); }).catch(() => {});
  lyricsCache.set(id, entry);
  while (lyricsCache.size > LYRICS_CACHE_CAP) {
    lyricsCache.delete(lyricsCache.keys().next().value);
  }
  return promise;
}

export function invalidateLyricsCache(id = '') {
  if (id) lyricsCache.delete(id);
  else lyricsCache.clear();
}

function handleLyricsInvalidate(id = '', incomingSig = '') {
  if (id && incomingSig && lyricsCache.get(id)?.sig === incomingSig) return;
  invalidateLyricsCache(id);
  void reloadLyrics(id);
}

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('hk-lyrics-invalidate', (e) => {
    handleLyricsInvalidate(String(e?.detail?.id || ''));
  });
  window.addEventListener('hakoniwa:resource-changed', (e) => {
    const d = e?.detail;
    if (d?.collection === 'music_star') {
      const starred = Boolean(d.starred);
      if (d.song_id) musicPlayer.updateSong(String(d.song_id), { starred });
      if (d.online_id) musicPlayer.updateSong(String(d.online_id), { starred });
      window.dispatchEvent(new CustomEvent('hk-music-star-change', {
        detail: { id: String(d.song_id || ''), onlineId: String(d.online_id || ''), starred },
      }));
      return;
    }
    if (d?.collection === 'music_lyrics_offset') {
      const sid = String(d.song_id || '');
      if (sid) {
        applyServerOffset(sid, {
          offset_ms: Number(d.offset_ms) || 0,
          offset_source: String(d.offset_source || ''),
          offset_confidence: Number(d.offset_confidence) || 0,
          cid: String(d.cid || ''),
        });
      }
      return;
    }
    if (d?.collection !== 'music_lyrics') return;
    const incomingSig = d.hidden === true ? 'hidden' : String(d.cid || '');
    handleLyricsInvalidate(String(d.song_id || ''), incomingSig);
  });
}

export function fetchLyrics(id, refresh = false) {
  const hit = !refresh ? lyricsCache.get(id) : null;
  if (hit && Date.now() - hit.at < LYRICS_CACHE_TTL) {
    return hit.promise;
  }
  const p = api(`/api/music/lyrics/${encodeURIComponent(id)}${refresh ? '?refresh=1' : ''}`).then((data) => {
    // 一次刷新或换词后，旧请求只能完成自身，不能改新版的校准值或缓存。
    if (lyricsCache.get(id)?.promise === p && data && typeof data === 'object') hydrateServerOffset(id, data);
    return data;
  }).catch(() => {
    if (lyricsCache.get(id)?.promise === p) lyricsCache.delete(id);
    return null;
  });
  return putLyricsCache(id, p);
}
/** 用户从候选里挑中一份：服务端记下来，两处歌词一起换。 */
async function chooseLyrics(id, candidateId) {
  const out = await post(`/api/music/lyrics/${encodeURIComponent(id)}/choose`, { id: candidateId });
  serverOffsets.delete(id);
  const local = loadOffsets();
  if (id in local) {
    delete local[id];
    try { localStorage.setItem(OFFSET_KEY, JSON.stringify(local)); } catch { /* ignore */ }
  }
  putLyricsCache(id, Promise.resolve(out));
  await reloadLyrics(id);
  return out;
}

/** 服务端说这首正在后台让 AI 核对歌词（checking）：隔一会儿再取一次，换了就重画；最多等两分钟左右。 */
const checkWatch = new Map();
function watchLyricsCheck(id, data) {
  if (!data?.checking || checkWatch.has(id)) return;
  const before = JSON.stringify(data.lines || []);
  let tries = 0;
  const tick = async () => {
    tries += 1;
    lyricsCache.delete(id);
    const next = await fetchLyrics(id);
    const changed = next && (JSON.stringify(next.lines || []) !== before || (next.note || '') !== (data.note || ''));
    if (changed) { checkWatch.delete(id); await reloadLyrics(id); return; }
    if (next?.checking && tries < 5) { checkWatch.set(id, setTimeout(tick, 20000)); return; }
    checkWatch.delete(id);
  };
  checkWatch.set(id, setTimeout(tick, 20000));
}

function reloadLyrics(id) {
  const loads = [...lyricViews].map(v => v.reload(id));
  window.dispatchEvent(new CustomEvent('hk-lyrics-change', { detail: { id } }));
  return Promise.all(loads);
}
async function setLyricsHidden(id, hidden) {
  await post(`/api/music/lyrics/${encodeURIComponent(id)}/visibility`, { hidden });
  // 替换 promise：隐藏前尚未返回的请求不能把错词塞回来。
  putLyricsCache(id, hidden ? Promise.resolve({ hidden: true, lines: [], synced: false }) : fetchLyrics(id, true));
  await reloadLyrics(id);
}

// 歌词提前 / 延后：正数 = 歌词出来得更早。
// - 单曲偏移：服务端统一持久化（用户手动校准优先，其次 Mac mini 音频人声自动对齐）；本机旧 localStorage 无缝兜底兼容。
// - 本机全局提前量：适配蓝牙耳机延迟或个人看词习惯，一次调整全曲库生效。
const OFFSET_KEY = 'hk.music.lyric.offsets';
const GLOBAL_OFFSET_KEY = 'hk.music.lyric.globalOffset';
const GLOBAL_OFFSET_LIMIT = 5000;
let offsets = null;
let globalOffsetCache = null;
const serverOffsets = new Map();       // song_id -> { ms, source, confidence, cid }
const offsetSaveTimers = new Map();

function loadOffsets() {
  if (offsets) return offsets;
  try { offsets = JSON.parse(localStorage.getItem(OFFSET_KEY) || '{}') || {}; } catch { offsets = {}; }
  return offsets;
}

export function globalLyricOffset() {
  if (globalOffsetCache !== null) return globalOffsetCache;
  try {
    const raw = Number(localStorage.getItem(GLOBAL_OFFSET_KEY) || 0);
    globalOffsetCache = Number.isFinite(raw) ? Math.max(-GLOBAL_OFFSET_LIMIT, Math.min(GLOBAL_OFFSET_LIMIT, Math.round(raw))) : 0;
  } catch {
    globalOffsetCache = 0;
  }
  return globalOffsetCache;
}

function notifyOffsetChanged(id = '') {
  for (const v2 of lyricViews) v2.resync();
  if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function') {
    window.dispatchEvent(new CustomEvent('hk-lyrics-offset-change', { detail: { id } }));
    window.dispatchEvent(new CustomEvent('nijika-music-change'));     // 暂停着也让界面跟着刷新一下
  }
}

export function setGlobalLyricOffset(ms) {
  const v = Math.max(-GLOBAL_OFFSET_LIMIT, Math.min(GLOBAL_OFFSET_LIMIT, Math.round(Number(ms) || 0)));
  globalOffsetCache = v;
  try {
    if (v) localStorage.setItem(GLOBAL_OFFSET_KEY, String(v));
    else localStorage.removeItem?.(GLOBAL_OFFSET_KEY);
  } catch { /* 存不了就只在这次有效 */ }
  notifyOffsetChanged('');
}

function hydrateServerOffset(id, data) {
  if (!id || !data) return;
  const src = String(data.offset_source || '');
  if (src === 'user' || src === 'auto') {
    serverOffsets.set(id, {
      ms: Math.max(-30000, Math.min(30000, Math.round(Number(data.offset_ms) || 0))),
      source: src,
      confidence: Number(data.offset_confidence) || 0,
      cid: String(data.cid || ''),
    });
  } else {
    serverOffsets.delete(id);
  }
}

function applyServerOffset(id, data) {
  if (data.offset_source === 'auto' &&
      (lyricsCache.get(id)?.sig !== data.cid || serverOffsets.get(id)?.source === 'user')) return;
  hydrateServerOffset(id, data);
  notifyOffsetChanged(id);
}

export function lyricOffsetMeta(id) {
  if (!id) return { ms: 0, source: '', confidence: 0 };
  const srv = serverOffsets.get(id);
  if (srv && (srv.source === 'user' || srv.source === 'auto')) return srv;
  const localMs = Number(loadOffsets()[id]) || 0;
  return { ms: localMs, source: localMs ? 'local' : '', confidence: localMs ? 1 : 0 };
}

export const lyricOffset = (id) => lyricOffsetMeta(id).ms;
export const effectiveLyricOffset = (id) => lyricOffset(id) + globalLyricOffset();

const offsetRollbackBase = new Map();
const offsetSaveSeqById = new Map();
let offsetSaveSeq = 0;

export function setLyricOffset(id, ms, { syncServer = true, cid = '' } = {}) {
  if (!id) return;
  const all = loadOffsets();
  const hadLocal = Object.prototype.hasOwnProperty.call(all, id);
  const prevLocalVal = all[id];
  const prevSrvEntry = serverOffsets.has(id) ? { ...serverOffsets.get(id) } : null;
  if (syncServer && !offsetRollbackBase.has(id)) {
    offsetRollbackBase.set(id, { seq: 0, hadLocal, localVal: prevLocalVal, srvEntry: prevSrvEntry });
  }
  const v = Math.max(-30000, Math.min(30000, Math.round(ms)));
  if (v) all[id] = v; else delete all[id];
  const keys = Object.keys(all);
  if (keys.length > 300) for (const k of keys.slice(0, keys.length - 300)) delete all[k];   // 只留最近调过的
  try { localStorage.setItem(OFFSET_KEY, JSON.stringify(all)); } catch { /* 存不了就只在这次有效 */ }
  const isSongKey = !String(id).startsWith('mv:');
  if (isSongKey) {
    const prevCid = cid || prevSrvEntry?.cid || '';
    const committedSrv = { ms: v, source: 'user', confidence: 1, cid: prevCid };
    serverOffsets.set(id, committedSrv);
    const prevTimer = offsetSaveTimers.get(id);
    if (prevTimer) { clearTimeout(prevTimer); offsetSaveTimers.delete(id); }
    const mySeq = ++offsetSaveSeq;
    offsetSaveSeqById.set(id, mySeq);
    if (syncServer) {
      const timer = setTimeout(() => {
        offsetSaveTimers.delete(id);
        post(`/api/music/lyrics/${encodeURIComponent(id)}/offset`, { offset_ms: v, cid: prevCid })
          .then((r) => {
            if (r?.ok === false) throw new Error(r.error || 'failed');
            if (!offsetSaveTimers.has(id) && offsetSaveSeqById.get(id) === mySeq) {
              offsetRollbackBase.delete(id);
            } else {
              const curBase = offsetRollbackBase.get(id);
              if (curBase && mySeq > curBase.seq) {
                offsetRollbackBase.set(id, {
                  seq: mySeq,
                  hadLocal: Boolean(v),
                  localVal: v || undefined,
                  srvEntry: { ...committedSrv },
                });
              }
            }
          })
          .catch(() => {
            const snap = offsetRollbackBase.get(id);
            if (offsetSaveTimers.has(id) || offsetSaveSeqById.get(id) !== mySeq || !snap) return;
            offsetRollbackBase.delete(id);
            const curAll = loadOffsets();
            if (snap.hadLocal) curAll[id] = snap.localVal; else delete curAll[id];
            try { localStorage.setItem(OFFSET_KEY, JSON.stringify(curAll)); } catch { /* ignore */ }
            if (snap.srvEntry) serverOffsets.set(id, snap.srvEntry); else serverOffsets.delete(id);
            notifyOffsetChanged(id);
            toast('歌词时间轴偏移没存上，已恢复', 'error');
          });
      }, 320);
      timer.unref?.();
      offsetSaveTimers.set(id, timer);
    } else {
      offsetRollbackBase.delete(id);
    }
  } else {
    offsetRollbackBase.delete(id);
  }
  notifyOffsetChanged(id);
}

/** 跟唱歌词（定轨）。正在唱的那一句停在固定的高度上，别的行按离它多远变淡、变虚；有逐字时间的行一个字一个字亮起来；
 *  前奏、间奏画三个点。点一行跳到那一句；滚轮或手指翻的时候停 4 秒不抢，这时所有行都清楚。没词时换成这首歌的卡片。
 *  只用真实的时间：没有逐字时间的行整行亮，不伪造逐字。anchor = 正在唱的那一句停在多高（0 顶 1 底）。 */
const LINE_LEAD = 60;       // 仅保留约 3–4 帧弹簧起步余量，避免整行 LRC 与纵排切句明显早于人声开口
const WORD_LEAD = 0;        // 逐字扫光严格对齐真实毫秒（CSS --soft 柔边本身已提供前缘过渡，不再额外抢拍）
const NEAR_BEFORE = 4, NEAR_AFTER = 6;      // 只给正在唱的前后这几行算远近，再远的都一样淡
const INST_NOTE_RE = /纯音乐|純音樂|伴奏|器乐|器樂|\binstrumental\b|off[\s-]?vocal/i;

export function createLyrics({ anchor = 0.4, onStateChange = null, onFrame = null } = {}) {
  const scroller = el('div', { class: 'sp-lyrics-scroller' });
  let hidden = false, loading = false, editing = false, changing = false, noLyrics = false, instrumental = false, generation = 0;
  const offsetLabel = el('span', { class: 'spm-offset-value', role: 'status' });
  const step = (ms, label) => el('button', { type: 'button', class: 'spm-link', onclick: () => {
    if (lastSong && synced) setLyricOffset(calKey(), lyricOffset(calKey()) + ms, { cid: shownCid });
  } }, label);
  const reset = el('button', { type: 'button', class: 'spm-link', onclick: () => setLyricOffset(calKey(), 0, { cid: shownCid }) }, '复位');
  const globalLabel = el('span', { class: 'spm-offset-value' });
  const gStep = (ms, label) => el('button', { type: 'button', class: 'spm-link', onclick: () => setGlobalLyricOffset(globalLyricOffset() + ms) }, label);
  const gReset = el('button', { type: 'button', class: 'spm-link', onclick: () => setGlobalLyricOffset(0) }, '归零');
  const globalRow = el('div', { class: 'spm-offset-global' },
    globalLabel, gStep(100, '全局提前 0.1 秒'), gStep(-100, '全局延后 0.1 秒'), gReset);
  const offsetBar = el('div', { class: 'spm-offset', hidden: true, 'aria-label': '歌词校准' },
    offsetLabel,
    el('div', { class: 'spm-offset-steps' },
      step(5000, '提前 5 秒'), step(500, '提前 0.5 秒'), step(100, '提前 0.1 秒'),
      step(-100, '延后 0.1 秒'), step(-500, '延后 0.5 秒'), step(-5000, '延后 5 秒'), reset),
    globalRow);
  const calibrate = el('button', { type: 'button', class: 'spm-link', 'aria-expanded': 'false', onclick: () => toggleCalibration() }, '校准');
  const compactTools = () => matchMedia('(max-width: 720px)').matches && root.closest?.('.sp-lyrics-stage') && !options.hidden;
  const options = el('button', { type: 'button', class: 'spm-link', 'aria-haspopup': 'menu', onclick: () => {
    const id = lastSong?.id;
    if (!id) return;
    const item = (label, run) => el('button', { type: 'button', role: 'menuitem', onclick: () => { closeSongMenu(); run(); } }, label);
    mountMenu(options, el('div', { class: 'spm-menu', role: 'menu', 'aria-label': '歌词选项' },
      ...(!calibrate.hidden && !editing && compactTools()
        ? [item('校准歌词', () => toggleCalibration(true))] : []),
      item('歌词不对，暂不显示', () => changeVisibility(true, id)),
      item('换一份歌词', () => openPicker())));
  } }, '歌词选项');
  const restore = el('button', { type: 'button', class: 'spm-link', hidden: true, onclick: () => changeVisibility(false) }, '恢复歌词');

  // 「换一份歌词」：现在就去各个来源全部找一遍，每一份都列出来，用户自己挑。歌名、歌手可以改了再找（翻唱可以换成原唱）。
  // 「正在用」只标这一页现在显示的那一份：歌词接口给的编号（cid）和候选的编号是同一个算法，对得上才标。
  // 原来标的是服务端缓存里那份，曲库自带了词时显示的常常不是它（2026-11-17：「正在用」标在了没显示的那份上）。
  let picking = false, pickGen = 0, shownCid = '', pickState = null, reloading = false;
  const AI_WAIT = ' · AI 在看哪份是这首歌的…';
  const pickTitle = el('input', { class: 'spm-pick-input', type: 'search', 'aria-label': '按哪个歌名找', placeholder: '歌名', enterkeyhint: 'search' });
  const pickArtist = el('input', { class: 'spm-pick-input', type: 'search', 'aria-label': '按哪个歌手找', placeholder: '歌手（翻唱可以填原唱）', enterkeyhint: 'search' });
  const pickGo = el('button', { type: 'button', class: 'spm-link', onclick: () => searchCandidates() }, '找');
  const pickStatus = el('p', { class: 'spm-pick-status', role: 'status' });
  const pickList = el('div', { class: 'spm-pick-list', role: 'list' });
  const pickClose = el('button', { type: 'button', class: 'spm-link', onclick: () => closePicker() }, '不换了');
  const picker = el('div', { class: 'spm-pick', hidden: true, role: 'region', 'aria-label': '换一份歌词' },
    el('div', { class: 'spm-pick-head' }, el('strong', {}, '换一份歌词'), pickClose),
    el('form', { class: 'spm-pick-search', onsubmit: (e) => { e.preventDefault(); searchCandidates(); } }, pickTitle, pickArtist, pickGo),
    pickStatus, pickList);
  for (const input of [pickTitle, pickArtist]) input.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.stopPropagation(); closePicker(); } });

  function openPicker() {
    if (!lastSong) return;
    toggleCalibration(false);
    picking = true;
    pickTitle.value = lastSong.title || '';
    pickArtist.value = lastSong.artist || '';
    picker.hidden = false; scroller.hidden = true;
    paintTools();
    searchCandidates();
  }
  function closePicker(focus = true) {
    if (!picking) return;
    picking = false; pickGen++; pickState = null;
    picker.hidden = true; scroller.hidden = false;
    pickList.replaceChildren(); pickStatus.textContent = '';
    paintTools();
    if (focus && !options.hidden) options.focus();
  }
  const describe = (c) => [c.source_name, c.synced ? (c.words ? '逐字跟唱' : '跟唱') : '不跟唱', c.sub ? '有译文' : '', `${c.lines} 行`]
    .filter(Boolean).join(' · ');
  function candidateRow(c, id) {
    const pick = async (btn) => {
      if (c.current) { closePicker(); return; }
      btn.disabled = true; pickStatus.textContent = '在换…';
      try {
        await chooseLyrics(id, c.id);
        if (lastSong?.id === id) closePicker();
        toast(c.synced ? '换好了，歌词会跟着唱' : '换好了');
      } catch (err) {
        btn.disabled = false;
        pickStatus.textContent = err?.message || '没换成，再试一次';
      }
    };
    const match = [c.title, c.artist, c.album && c.album !== c.title ? c.album : ''].filter(Boolean).join(' · ');
    const ai = c.ai;      // AI 的判断（只是建议，换哪份还是他点）
    const doubt = ai && ['other_song', 'translation', 'romaji'].includes(ai.verdict);
    return el('button', { type: 'button', role: 'listitem', class: `spm-pick-row${c.current ? ' is-current' : ''}${doubt ? ' is-doubt' : ''}`,
      onclick: (e) => pick(e.currentTarget) },
      el('span', { class: 'spm-pick-meta' }, describe(c), c.current ? el('em', {}, '正在用') : null, c.aiPick ? el('em', {}, 'AI 推荐') : null),
      match ? el('small', { class: 'spm-pick-match' }, match) : null,
      c.note ? el('small', { class: 'spm-pick-match' }, c.note) : null,
      ai && ai.verdict !== 'unsure' ? el('small', { class: 'spm-pick-ai' }, `AI：${ai.name}${ai.why ? ` · ${ai.why}` : ''}`) : null,
      el('span', { class: 'spm-pick-preview' }, ...c.preview.slice(0, 2).map((t) => el('span', {}, t))));
  }
  /** 把候选画出来。歌词在面板开着时换了（AI 核对完自动换、他点了一份），再画一遍，「正在用」跟着眼前这份走。 */
  function paintPick() {
    const st = pickState;
    if (!st || !picking) return;
    // 这一页没在显示歌词（没词、读不到）时才用服务端标的那份
    for (const c of st.list) c.current = shownCid ? c.id === shownCid : Boolean(c.shown);
    // AI 看过以后：推荐的排到「正在用」后面第一位，判成别的歌的沉底。只是建议，不替他换。
    const rank = (c) => (c.current ? 0 : !st.checked || c.aiPick ? 1 : !c.ai || c.ai.verdict === 'this_song' ? 2 : c.ai.verdict === 'unsure' ? 3 : 4);
    const sorted = st.list.map((c, i) => [c, i]).sort((a, b) => rank(a[0]) - rank(b[0]) || a[1] - b[1]).map(([c]) => c);
    pickList.replaceChildren(...sorted.map((c) => candidateRow(c, st.id)));
    const others = st.list.filter((c) => !c.current).length;
    if (st.checked) {
      const picked = st.list.find((c) => c.aiPick);
      pickStatus.textContent = [others ? `找到 ${others} 份，点一份就换上` : '没找到别的',
        picked ? (picked.current ? 'AI 也觉得现在这份对' : 'AI 推荐的排在前面') : (st.aiNote || 'AI 没找到它有把握的一份')].join(' · ');
    } else if (st.reason) {
      pickStatus.textContent = st.reason;      // 200 + checked:false + reason（如「文字模型没开」）：照实说
    } else {
      pickStatus.textContent = (others ? `找到 ${others} 份，点一份就换上` : '没找到别的。可以改一下歌名或歌手（翻唱填原唱）再找') + (st.waiting ? AI_WAIT : '');
    }
  }
  // 列出来以后再问 AI 哪份是这首歌的：标在每份上。
  async function checkCandidates(st, gen) {
    if (!st.list.length) return;
    try {
      const qs = st.query ? `?${st.query}` : '';
      const out = await post(`/api/music/lyrics/${encodeURIComponent(st.id)}/candidates/check${qs}`, {});
      if (gen !== pickGen) return;
      st.waiting = false;
      if (out?.checked) {
        for (const c of st.list) { c.ai = out.verdicts?.[c.id] || null; c.aiPick = Boolean(out.pick) && out.pick === c.id; }
        st.checked = true; st.aiNote = out.note || '';
      } else if (out?.reason) st.reason = String(out.reason).slice(0, 80);
    } catch (err) {
      if (gen !== pickGen) return;
      st.waiting = false;
      st.reason = err?.message ? `AI 核对没连上：${err.message}` : 'AI 核对暂时没连上，下面仍可手动挑';
    }
    paintPick();
  }
  async function searchCandidates() {
    const id = lastSong?.id;
    if (!id) return;
    const gen = ++pickGen;
    pickState = null;
    pickGo.disabled = true;
    pickStatus.textContent = '在各个来源里找，要十几秒…';
    pickList.replaceChildren();
    const q = new URLSearchParams();
    if (pickTitle.value.trim() && pickTitle.value.trim() !== (lastSong.title || '')) q.set('title', pickTitle.value.trim());
    if (pickArtist.value.trim() && pickArtist.value.trim() !== (lastSong.artist || '')) q.set('artist', pickArtist.value.trim());
    try {
      const out = await api(`/api/music/lyrics/${encodeURIComponent(id)}/candidates${q.size ? `?${q}` : ''}`);
      if (gen !== pickGen) return;
      const list = Array.isArray(out?.candidates) ? out.candidates : [];
      for (const c of list) c.shown = Boolean(c.current);
      // 服务端现在交的那份和这一页显示的不是同一份（后台刚让 AI 换过，这一页还没取到）：先让这一页跟上，再标「正在用」
      const serverShown = list.find((c) => c.shown)?.id || '';
      if (serverShown !== shownCid && !override?.data) {
        lyricsCache.delete(id);
        await reloadLyrics(id);
        if (gen !== pickGen) return;
      }
      pickState = { id, query: q.toString(), list, waiting: list.length > 0, checked: false, reason: '', aiNote: '' };
      paintPick();
      checkCandidates(pickState, gen);
    } catch (err) {
      if (gen === pickGen) pickStatus.textContent = err?.message || '没找成，再试一次';
    } finally {
      if (gen === pickGen) pickGo.disabled = false;
    }
  }
  const hiddenLabel = el('span', { hidden: true }, '已隐藏这首歌词');
  const tools = el('div', { class: 'spm-lyric-tools', hidden: true }, calibrate, options, hiddenLabel, restore);
  const followPill = el('button', {
    type: 'button',
    class: 'sp-lyrics-follow-pill',
    hidden: true,
    onclick: () => endBrowse(),
  }, spIcon('undo'), el('span', {}, '回到当前句'));
  const root = el('div', { class: 'spm-lyrics-view' }, scroller, followPill, picker, offsetBar, tools);
  root.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && editing) { e.stopPropagation(); toggleCalibration(false); }
  });

  function paintTools() {
    root.toggleAttribute('data-empty', Boolean(noLyrics && !picking));
    tools.hidden = !lastSong || loading || picking || (noLyrics && instrumental);
    calibrate.hidden = !synced || hidden || Boolean(override && !override.offsetKey);      // 用 MV 字幕时：校准、歌词选项是管曲库歌词的，收起来
    options.hidden = hidden || Boolean(override && !override.lib);
    restore.hidden = hiddenLabel.hidden = !hidden;
    restore.disabled = options.disabled = changing;
    calibrate.textContent = editing ? '完成校准' : '校准';
    calibrate.setAttribute('aria-expanded', String(editing));
    offsetBar.hidden = !editing || !synced || hidden;
    const meta = lastSong ? lyricOffsetMeta(calKey()) : { ms: 0, source: '' };
    const ms = meta.ms;
    const autoPrefix = meta.source === 'auto' ? '自动校准：' : '已';
    offsetLabel.textContent = ms ? `${autoPrefix}${ms > 0 ? '提前' : '延后'} ${(Math.abs(ms) / 1000).toFixed(1)} 秒` : '原始时间';
    reset.disabled = !ms;
    const gms = globalLyricOffset();
    globalRow.hidden = Boolean(override?.offsetKey);
    globalLabel.textContent = gms ? `本机全局：${gms > 0 ? '提前' : '延后'} ${(Math.abs(gms) / 1000).toFixed(1)} 秒` : '本机全局：原始';
    gReset.disabled = !gms;
    if (root.isConnected) { measure(); if (synced && active >= 0) moveTo(active, true); }
  }
  function toggleCalibration(next = !editing) {
    editing = Boolean(next) && synced && !hidden;
    paintTools();
    if (!editing) (compactTools() ? options : calibrate).focus();
  }
  async function changeVisibility(next, id = lastSong?.id) {
    if (!id || changing) return;
    changing = true; paintTools();
    try {
      await setLyricsHidden(id, next);
      changing = false; paintTools();
      if (lastSong?.id === id) (next ? restore : options).focus();
    } catch { toast('没能保存，请再试一次', 'error'); }
    finally { changing = false; paintTools(); }
  }
  let holdUntil = 0, holdTimer = 0, songKey = '__unset__', items = [], rowEls = [], synced = false, active = -2, lastSong = null;
  // 换一套歌词来显示，或换一条时间轴（2026-11-16，MV 开着时）：{key, data, seek(秒), offsetKey, lib}。
  // - MV 字幕当歌词：data 是字幕，时间就是 MV 的时间，不套校准偏移。
  // - 曲库歌词跟 MV：data 为空（照常取曲库歌词），时间一比一跟 MV 走，不按长度缩放（需求：「这个原歌词的时间轴不要跟着mv缩放
  //   不然永远时间轴都不对」）；差的那一点（MV 片头多几秒）用「校准」调，记在 offsetKey（每支 MV 一份），不动这首歌平时的校准。
  // 点一行都是跳 MV（seek），不去跳曲库的音频。null 时照常。
  let override = null;
  const calKey = () => override?.offsetKey || lastSong?.id;
  const offsetMs = () => (override ? (override.offsetKey ? lyricOffset(override.offsetKey) : 0) : lastSong ? effectiveLyricOffset(lastSong.id) : 0);
  let baseMs = 0, baseAt = 0, lastPos = 0, playing = false, raf = 0, lineTimer = 0, skipped = false, visibleHint = false, marked = [], box = 0;
  let wordEls = [];       // wordEls[i][k] = 第 i 条第 k 个字的那一块（没有字的是 null）
  let bgEls = [];         // bgEls[i][b] = { lineEl, wordEls }（第 i 条第 b 段背景和声）
  let activeSet = new Set(); // 当前所有活跃行索引（主焦点 active + 仍在演唱尾音的重叠并发行）
  let programmaticScrollAt = 0;
  let ro = null;
  let resizeFrame = null;
  const springs = createSpringPool();

  function refreshVisibility() {
    visibleHint = !skipped && scroller.isConnected && (box > 0 || scroller.offsetParent !== null);
  }

  function setScrollTop(val) {
    programmaticScrollAt = Date.now();
    scroller.scrollTop = val;
  }

  function stopTick() {
    if (raf) { cancelAnimationFrame(raf); raf = 0; }
    if (lineTimer) { clearTimeout(lineTimer); lineTimer = 0; }
  }

  scroller.addEventListener?.('contentvisibilityautostatechange', (ev) => {
    skipped = Boolean(ev?.skipped);
    refreshVisibility();
    if (skipped) stopTick();
    else if (playing && synced) schedule();
  });

  function syncFollowPill() {
    const show = synced && !picking && !hidden && scroller.classList.contains('is-browsing');
    if (show && followPill.hidden) {
      followPill.hidden = false;
      enter(followPill, { from: 'rise', dist: 6, spring: 'snappy' });
    } else if (!show && !followPill.hidden) {
      leave(followPill, { to: 'fade' }).then((ok) => {
        if (ok && !scroller.classList.contains('is-browsing')) followPill.hidden = true;
      });
    }
  }

  const inactiveScaleOf = () => (scroller.closest?.('.spm-pane-lyrics') ? 95.5 : 90);

  function clearRowDelays() {
    for (const r of rowEls) r.style?.setProperty('--row-delay', '0ms');
  }

  function browse() {
    if (!synced || picking) return;
    holdUntil = Date.now() + 4000;
    const added = !scroller.classList.contains('is-browsing');
    scroller.classList.add('is-browsing');
    if (added) {
      springs.cancelAll();
      clearRowDelays();
      syncFollowPill();
    }
    clearTimeout(holdTimer);
    holdTimer = setTimeout(endBrowse, 4050);
  }
  function endBrowse(immediate = false) {
    clearTimeout(holdTimer);
    holdUntil = 0;
    const wasBrowsing = scroller.classList.contains('is-browsing');
    scroller.classList.remove('is-browsing');
    if (immediate) followPill.hidden = true;
    else syncFollowPill();
    if (wasBrowsing && !immediate && active >= 0 && rowEls[active]) {
      moveTo(active, { instant: false, isSeek: true, prevIdx: active });
    }
  }
  scroller.addEventListener('wheel', browse, { passive: true });
  scroller.addEventListener('touchmove', browse, { passive: true });
  // 触控板惯性滑行（momentum coast）未停时不提前抢回控制权
  scroller.addEventListener('scroll', () => {
    if (scroller.classList.contains('is-browsing') && Date.now() - programmaticScrollAt > 80) {
      holdUntil = Date.now() + 3600;
      clearTimeout(holdTimer);
      holdTimer = setTimeout(endBrowse, 3650);
    }
  }, { passive: true });

  // 正在唱的那一句要能停在 anchor 的高度上，所以上下各垫一段空白；容器尚未挂入可见布局时不把垫高覆写成 0px
  function measure() {
    const rawH = root.clientHeight || 0;
    if (!rawH) { box = 0; visibleHint = false; return; }
    box = Math.max(0, rawH - (offsetBar.hidden ? 0 : offsetBar.offsetHeight || 0) - (tools.hidden ? 0 : tools.offsetHeight || 0));
    if (box > 0) {
      visibleHint = !skipped && scroller.isConnected;
      scroller.style.setProperty('--lyr-top', `${Math.round(box * anchor)}px`);
      scroller.style.setProperty('--lyr-bottom', `${Math.round(box * (1 - anchor))}px`);
    }
  }
  if (typeof ResizeObserver === 'function') {
    ro = new ResizeObserver(() => {
      // The padding can resize the observed scroller itself. Write next frame,
      // not inside the observer's current layout delivery.
      if (resizeFrame != null) return;
      resizeFrame = requestAnimationFrame(() => {
        resizeFrame = null;
        const before = box;
        measure();
        if (box && box !== before && synced && active >= 0 && Date.now() > holdUntil) moveTo(active, true);
      });
    });
    ro.observe(scroller);
  }

  const idle = (main, sub) => el('div', { class: 'sp-lyrics-idle' },
    el('p', { class: 'sp-lyrics-idle-main' }, main), sub ? el('p', { class: 'sp-lyrics-idle-sub' }, sub) : null);

  // 读不到 ≠ 没找到（backend-standard 规范 1）：接口失败时照实说，空结果才说「没找到」
  function songCard(song, note = '', { failed = false, onRetry = null } = {}) {
    return el('div', { class: 'sp-lyrics-idle spm-songcard' },
      coverImg(song, 300, '', ''),
      el('p', { class: 'sp-lyrics-idle-main' }, `《${song.title || '未知曲目'}》`),
      el('p', { class: 'sp-lyrics-idle-sub' }, [song.artist, song.album].filter(Boolean).join(' · ')),
      song.by === 'nijika' && song.why ? el('p', { class: 'sp-lyrics-idle-sub' }, `推荐语：${song.why}`) : null,
      note ? el('p', { class: 'sp-lyrics-idle-sub' }, note) : null,
      failed
        ? el('small', {}, '歌词这会儿读不到 · ',
          el('button', { type: 'button', class: 'spm-link spm-refind', onclick: () => onRetry?.() }, '再试一次'))
        : el('small', {}, '没找到这首的歌词 · ',
          el('button', { type: 'button', class: 'spm-link spm-refind', onclick: () => openPicker() }, '自己找一份')));
  }

  function buildWordParts(words) {
    const parts = [];
    const spans = words.map((w) => {
      const { lead, core, tail } = splitWord(w.text);
      let span = null;
      if (core) {
        span = el('span', { class: 'sp-lyric-w', 'data-t': core }, core);
        const charCount = Math.max(1, [...core].length);
        span.style.setProperty('--soft', `${Math.max(20, Math.min(38, Math.round(42 / Math.sqrt(charCount))))}%`);
      }
      if (lead) parts.push(lead);
      if (span) parts.push(span);
      if (tail) parts.push(tail);
      return span;
    });
    return { parts: wrapLyricParts(parts, chunk => el('span', { class: 'sp-lyric-phrase' }, ...chunk)), spans };
  }

  function lineText(it, i) {
    if (!it.words) {
      const groups = lyricPhrases(it.text);
      const parts = groups.length < 2 ? groups : groups.map(t =>
        t.length > 1 && t.length <= 7 ? el('span', { class: 'sp-lyric-phrase' }, t) : t);
      return el('span', { class: 'sp-lyric-jp' }, ...parts);
    }
    // 逐字：每个字自己一块，亮的那一层叠在上面（::after 取 data-t）；扫光柔边宽度按字长自适应
    const { parts, spans } = buildWordParts(it.words);
    wordEls[i] = spans;
    return el('span', { class: 'sp-lyric-jp has-words' }, ...parts);
  }

  function bgGroupFor(it, i) {
    if (!Array.isArray(it.bg) || !it.bg.length) return null;
    const entries = [];
    const nodes = it.bg.map((b) => {
      let spans = [];
      let mainEl;
      if (b.words) {
        const built = buildWordParts(b.words);
        spans = built.spans;
        mainEl = el('span', { class: 'sp-lyric-bg-text has-words' }, ...built.parts);
      } else {
        mainEl = el('span', { class: 'sp-lyric-bg-text' }, b.text);
      }
      const lineEl = el('span', { class: 'sp-lyric-bg-line' },
        mainEl,
        b.sub ? el('small', { class: 'sp-lyric-bg-zh', lang: 'zh-Hans' }, b.sub) : null);
      entries.push({ lineEl, wordEls: spans });
      return lineEl;
    });
    bgEls[i] = entries;
    return el('span', { class: 'sp-lyric-bg-group' }, ...nodes);
  }

  function seekToRow(i) {
    const it = items[i];
    if (!synced || !it || it.t == null) return;
    const canOverride = Boolean(override?.seek);
    const canPlayer = !canOverride && Boolean(musicPlayer.has());
    if (!canOverride && !canPlayer) return;
    // 乐观即时响应：不等音频 seek 事件往返，点击当帧立即聚焦并启动丝绒弹簧归中（无阶梯错位）
    endBrowse(true);
    baseMs = it.t;
    baseAt = performance.now();
    setActive(i, false, true, [i]);
    if (canOverride) { override.seek(Math.max(0, (it.t - offsetMs()) / 1000)); return; }
    musicPlayer.command('seek', { seconds: Math.max(0, (it.t - offsetMs()) / 1000) });
  }

  function emitState() {
    if (typeof onStateChange !== 'function') return;
    try {
      onStateChange({
        song: lastSong,
        items,
        active,
        activeSet: [...activeSet],
        synced,
        noLyrics,
        hidden,
        instrumental,
        loading,
        seekTo: seekToRow,
      });
    } catch { /* ignore */ }
  }

  function rowFor(it, i) {
    if (it.kind === 'gap') {
      return el('div', { class: 'sp-lyric-row is-gap', 'data-idx': String(i), 'aria-hidden': 'true' },
        el('span', { class: 'sp-lyric-dots' }, el('i'), el('i'), el('i')));
    }
    const rowCls = it.duet ? 'sp-lyric-row is-duet' : 'sp-lyric-row';
    return el('div', { class: rowCls, 'data-idx': String(i) },
      el('button', {
        type: 'button', class: 'sp-lyric-text-btn',
        onclick: () => seekToRow(i),
      }, lineText(it, i), it.sub ? el('small', { class: 'sp-lyric-zh', lang: 'zh-Hans' }, it.sub) : null, bgGroupFor(it, i)));
  }

  async function setSong(song) {
    const key = song ? `${song.id}|${song.why || ''}|${override?.key || ''}` : '';
    lastSong = song;
    const sameSongReload = reloading;      // 同一首歌重新取词（AI 核对完换了一份、他点了一份）：面板留着，只把「正在用」挪过去
    reloading = false;
    if (key === songKey) return;
    const token = ++generation;
    if (songKey.split('|')[0] !== String(song?.id || '')) {
      editing = false;
      if (!sameSongReload) { closePicker(false); shownCid = ''; }
    }
    stopTick(); springs.cancelAll(); endBrowse(true);
    hidden = false; loading = Boolean(song); noLyrics = false; instrumental = false;
    songKey = key; active = -2; items = []; rowEls = []; wordEls = []; bgEls = []; activeSet = new Set(); marked = []; synced = false;
    scroller.classList.remove('is-synced', 'is-static', 'is-browsing', 'has-duet');
    scroller.replaceChildren();
    paintTools();
    emitState();
    if (!song) {
      scroller.replaceChildren(idle('还没放歌', '放一首，歌词会印在这里'));
      return;
    }
    const data = override?.data ? override.data : await fetchLyrics(song.id);
    if (songKey !== key || token !== generation) return;
    loading = false;
    shownCid = (!override?.data && data?.cid) || '';
    paintPick();
    // fetchLyrics 失败会 resolve null：别写成「没找到」
    if (data == null && !override?.data) {
      items = []; synced = false; paintTools(); emitState();
      scroller.replaceChildren(songCard(song, '', {
        failed: true,
        onRetry: () => { lyricsCache.delete(song.id); songKey = ''; void setSong(song); },
      }));
      return;
    }
    hidden = Boolean(data?.hidden);
    if (hidden) { noLyrics = true; editing = false; paintTools(); emitState(); return; }
    const lines = Array.isArray(data?.lines) ? data.lines : [];
    synced = Boolean(data?.synced) && lines.some((l) => l.t != null);
    items = buildItems(lines, synced);
    if (!override?.data) watchLyricsCheck(song.id, data);
    // 没歌词与纯音乐直接不显示歌词区（2026-11-28 用户明确要求）：不放歌曲卡、不说「没找到」，画面留给壁纸和曲绘
    const lineItems = items.filter((it) => it.kind === 'line');
    const hasPurePlaceholder = lineItems.some((it) => isPureMusicLine(it.text));
    const onlyPureMusic = hasPurePlaceholder && lineItems.every((it) => isPureMusicLine(it.text) || isCreditLine(it.text));
    if (!lineItems.length || onlyPureMusic) {
      items = [];
      synced = false;
      noLyrics = true;
      instrumental = Boolean(onlyPureMusic || INST_NOTE_RE.test(data?.note || '') || isKaraokeOrInstTrack(song));
      scroller.replaceChildren();
      paintTools();
      emitState();
      return;
    }
    paintTools();
    // 歌词不是严格对上的（另一个版本、翻唱按原曲找的）时，服务端会给一句说明，照实写在最上面
    const noteEl = data?.note ? el('p', { class: 'spm-lyric-note' }, data.note) : null;
    rowEls = items.map(rowFor);
    scroller.classList.toggle('has-duet', items.some((it) => Boolean(it.duet)));
    scroller.classList.add(synced ? 'is-synced' : 'is-static');
    scroller.replaceChildren(...[noteEl, ...rowEls].filter(Boolean));
    measure();
    setScrollTop(0);
    if (synced) {
      const elapsedSec = playing && baseAt > 0 ? (performance.now() - baseAt) / 1000 : 0;
      baseMs = (lastPos + elapsedSec) * 1000 + offsetMs();
      baseAt = performance.now();
      paint(nowMs(), true);
      schedule();
    } else {
      emitState();
    }
  }

  const nowMs = () => baseMs + (playing ? performance.now() - baseAt : 0);
  const anchorTopOf = (offTop, rowH) => Math.max(0, (offTop || 0) - box * anchor + (rowH || 0) / 2);

  function readLayoutMetrics() {
    const scrollTop = scroller.scrollTop || 0;
    const maxScroll = Math.max(0, (scroller.scrollHeight || 0) - (scroller.clientHeight || box || 0));
    const offsets = new Array(rowEls.length);
    const heights = new Array(rowEls.length);
    for (let i = 0; i < rowEls.length; i++) {
      offsets[i] = rowEls[i].offsetTop || 0;
      heights[i] = rowEls[i].offsetHeight || rowEls[i].clientHeight || 0;
    }
    return { scrollTop, maxScroll, offsets, heights };
  }

  /**
   * 把第 idx 条滑入定轨锚点（Apple Music / AMLL 屏幕坐标解析弹簧 + 视口顶起 50ms 波浪级联 + 焦点缩放联动）。
   * 既支持布尔简写 moveTo(idx, true)，也支持配置对象 { instant, isSeek, prevIdx, layout }。
   * 所有布局读集中在写样式之前完成，避免切行时双重强制同步回流。
   */
  function moveTo(idx, opts = false) {
    const row = rowEls[idx];
    if (!row) return;
    if (!box) measure();
    if (!box) return;
    const cfg = typeof opts === 'boolean' ? { instant: opts } : (opts || {});
    const instant = Boolean(cfg.instant);
    const isSeek = Boolean(cfg.isSeek);
    const prevIdx = cfg.prevIdx ?? active;
    const layout = cfg.layout || readLayoutMetrics();
    const { scrollTop: rawFrom, maxScroll, offsets, heights } = layout;
    const inactiveScale = inactiveScaleOf();
    const target = anchorTopOf(offsets[idx], heights[idx]);
    const clampedTarget = maxScroll > 0 ? Math.max(0, Math.min(maxScroll, target)) : Math.max(0, target);

    if (instant || reduceMotion()) {
      scroller.classList.add('is-instant');
      setScrollTop(clampedTarget);
      for (let i = 0; i < rowEls.length; i++) {
        const r = rowEls[i];
        r.style.setProperty('--row-delay', '0ms');
        springs.snapRow(r, offsets[i] - clampedTarget, i === idx || activeSet.has(i), inactiveScale);
      }
      if (typeof requestAnimationFrame === 'function') {
        requestAnimationFrame(() => scroller.classList.remove('is-instant'));
      } else {
        scroller.classList.remove('is-instant');
      }
      return;
    }

    const rawTravel = clampedTarget - rawFrom;
    const maxSpan = box * 1.55;
    const clampedFrom = Math.abs(rawTravel) > maxSpan
      ? clampedTarget - Math.sign(rawTravel) * (box * 0.92)
      : rawFrom;
    const forceFrom = clampedFrom !== rawFrom;

    setScrollTop(clampedTarget);
    const rowsMeta = new Array(rowEls.length);
    for (let i = 0; i < rowEls.length; i++) {
      rowsMeta[i] = { restY: offsets[i] - clampedTarget, height: heights[i] };
    }

    const sequential = !isSeek && !forceFrom && prevIdx >= 0 && idx === prevIdx + 1;
    const prevT = sequential ? items[prevIdx]?.t : null;
    const curT = sequential ? items[idx]?.t : null;
    const intervalMs = prevT != null && curT != null ? curT - prevT : null;
    const posPolicy = getPosYSpringPolicy({
      isSeeking: isSeek || forceFrom,
      isInterlude: items[idx]?.kind === 'gap',
      intervalMs,
    });
    const delays = computeStaggerDelays(rowsMeta, idx, isSeek || forceFrom);
    const overscan = 280;

    for (let i = 0; i < rowEls.length; i++) {
      const r = rowEls[i];
      const { restY, height } = rowsMeta[i];
      const h = height || 36;
      const fromY = offsets[i] - clampedFrom;
      const inBand = (restY + h >= -overscan && restY <= box + overscan)
        || (fromY + h >= -overscan && fromY <= box + overscan)
        || (i >= idx - NEAR_BEFORE && i <= idx + NEAR_AFTER);
      if (!inBand) {
        r.style.setProperty('--row-delay', '0ms');
        springs.snapRow(r, restY, i === idx || activeSet.has(i), inactiveScale);
        continue;
      }
      const delayMs = delays[i] || 0;
      r.style.setProperty('--row-delay', `${delayMs}ms`);
      springs.targetRow(r, restY, {
        fromY,
        isCurrent: i === idx || activeSet.has(i),
        wasCurrent: i === prevIdx,
        forceFrom,
        inactiveScale,
        delayMs,
        posPolicy,
      });
    }
  }

  function resetRowMotion(rowIdx) {
    if (wordEls[rowIdx]) {
      for (const w of wordEls[rowIdx]) if (w) {
        w.style.removeProperty('--p');
        w.style.removeProperty('--g');
        w.style.removeProperty('--lift');
        delete w.dataset.m;
      }
    }
    if (bgEls[rowIdx]) {
      for (const entry of bgEls[rowIdx]) {
        entry.lineEl?.classList.remove('is-bg-active');
        for (const w of entry.wordEls || []) if (w) {
          w.style.removeProperty('--p');
          w.style.removeProperty('--g');
          w.style.removeProperty('--lift');
          delete w.dataset.m;
        }
      }
    }
    if (items[rowIdx]?.kind === 'gap' && rowEls[rowIdx]) {
      const dotsWrap = rowEls[rowIdx].querySelector?.('.sp-lyric-dots');
      dotsWrap?.style.removeProperty('--dots-scale');
      dotsWrap?.style.removeProperty('--dots-op');
    }
  }

  function applyWordStates(spans, states) {
    for (let k = 0; k < states.length; k++) {
      const span = spans[k];
      if (!span) continue;
      const { p, lift, glow } = states[k];
      const pv = p.toFixed(4);
      const lv = lift.toFixed(3);
      const gv = glow.toFixed(3);
      const key = `${pv}|${lv}|${gv}`;
      if (span.dataset.m === key) continue;
      span.dataset.m = key;
      span.style.setProperty('--p', pv);
      span.style.setProperty('--lift', lv);
      span.style.setProperty('--g', gv);
    }
  }

  function sameActiveList(set, list) {
    if (set.size !== list.length) return false;
    for (const v of list) if (!set.has(v)) return false;
    return true;
  }

  function setActive(idx, instant, isSeek = false, activeList = null) {
    const prev = active;
    const prevSet = activeSet;
    const nextList = Array.isArray(activeList) ? activeList : (idx >= 0 ? [idx] : []);
    const nextSet = new Set(nextList);
    const primaryChanged = idx !== prev || instant;
    const canScroll = Date.now() > holdUntil;

    // Phase 1：先集中更新 class / 属性（含并发重叠行 .is-overlap 与间奏行 .is-gap），此时不读布局不触发回流
    active = idx;
    activeSet = nextSet;
    if (primaryChanged) {
      for (const r of marked) { r.removeAttribute('data-d'); r.classList.remove('is-current', 'is-overlap', 'is-leaving'); }
      marked = [];
      const centre = Math.max(idx, -1);
      for (let i = Math.max(0, centre - NEAR_BEFORE); i <= Math.min(rowEls.length - 1, centre + NEAR_AFTER); i++) {
        rowEls[i].setAttribute('data-d', String(i - centre));
        marked.push(rowEls[i]);
      }
      if (idx >= 0 && rowEls[idx]) rowEls[idx].classList.add('is-current');
      // 已经唱过的行另有一个标记（右栏里用得上）；只改变了的那一段
      const lo = Math.max(0, Math.min(prev < 0 ? 0 : prev, idx < 0 ? 0 : idx) - 1), hi = Math.min(rowEls.length - 1, Math.max(prev, idx, 0) + 1);
      for (let i = instant ? 0 : lo; i <= (instant ? rowEls.length - 1 : hi); i++) rowEls[i].classList.toggle('is-past', idx >= 0 && i < idx);
    }

    for (const k of prevSet) {
      if (!nextSet.has(k)) {
        rowEls[k]?.classList.remove('is-overlap');
        resetRowMotion(k);
        // 并发尾音自然结束时主焦点未变：让该行文本按钮交还 CSS 平滑回落至未激活缩放
        if (!primaryChanged) {
          const btn = rowEls[k]?.querySelector?.('.sp-lyric-text-btn');
          if (btn) btn.style.scale = '';
        }
      }
    }
    for (const k of nextSet) {
      if (k !== idx && rowEls[k]) {
        rowEls[k].classList.add('is-overlap');
        if (!marked.includes(rowEls[k])) marked.push(rowEls[k]);
      }
    }

    // Phase 2：仅当主焦点切换或 instant 时才读布局并驱动整屏弹簧滚动，避免并发尾音退场造成画面微颤
    if (primaryChanged && canScroll) {
      if (!box && (idx >= 0 || instant)) measure();
      const layout = box > 0 && (idx >= 0 || instant) ? readLayoutMetrics() : null;
      if (idx >= 0) moveTo(idx, { instant, isSeek, prevIdx: prev, layout });
      else if (instant && layout) {
        setScrollTop(0);
        const inactiveScale = inactiveScaleOf();
        for (let i = 0; i < rowEls.length; i++) {
          rowEls[i].style.setProperty('--row-delay', '0ms');
          springs.snapRow(rowEls[i], layout.offsets[i], false, inactiveScale);
        }
      }
    }
    if (primaryChanged) emitState();
  }

  function paintRowWords(rowIdx, ms) {
    const it = items[rowIdx];
    if (!it) return;
    if (it.words) {
      applyWordStates(wordEls[rowIdx] || [], wordMotion(it, ms + WORD_LEAD));
    }
    if (Array.isArray(it.bg) && bgEls[rowIdx]) {
      for (let b = 0; b < it.bg.length; b++) {
        const bgItem = it.bg[b];
        const entry = bgEls[rowIdx][b];
        if (!entry) continue;
        const bEnd = lineEndMs({ kind: 'line', t: bgItem.t, d: bgItem.d, words: bgItem.words });
        const bgOn = bgItem.t == null
          || (ms + WORD_LEAD >= bgItem.t - 80 && (bEnd == null || ms <= bEnd + 260));
        entry.lineEl?.classList.toggle('is-bg-active', bgOn);
        if (bgItem.words) {
          applyWordStates(entry.wordEls, wordMotion(bgItem, ms + WORD_LEAD));
        }
      }
    }
  }

  function paint(ms, instant = false, isSeek = false) {
    if (!synced || !rowEls.length) return;
    const { primary: idx, active: actList } = activeIndices(items, ms, LINE_LEAD);
    if (idx !== active || instant || !sameActiveList(activeSet, actList)) {
      setActive(idx, instant, isSeek, actList);
    }
    if (idx < 0) {
      if (typeof onFrame === 'function') {
        try { onFrame({ ms, wordMs: ms + WORD_LEAD, active: idx, activeSet, items }); } catch { /* ignore */ }
      }
      return;
    }
    for (const rowIdx of activeSet) {
      const it = items[rowIdx];
      if (!it) continue;
      if (it.kind === 'gap') {
        const st = interludeState(it, ms);
        const row = rowEls[rowIdx];
        const dotsWrap = row.querySelector?.('.sp-lyric-dots');
        if (dotsWrap) {
          dotsWrap.style.setProperty('--dots-scale', String(st.scale));
          dotsWrap.style.setProperty('--dots-op', String(st.containerOpacity));
        }
        const dots = row.querySelectorAll('.sp-lyric-dots i');
        dots.forEach((d, n) => {
          const op = String(st.dotOpacities[n] ?? 0.25);
          if (d.style.opacity !== op) d.style.opacity = op;
        });
        row.classList.toggle('is-leaving', st.leaving);
      } else {
        paintRowWords(rowIdx, ms);
      }
    }
    if (typeof onFrame === 'function') {
      try { onFrame({ ms, wordMs: ms + WORD_LEAD, active: idx, activeSet, items }); } catch { /* ignore */ }
    }
  }

  function nextBoundaryDelayMs(ms) {
    for (let j = Math.max(0, active + 1); j < items.length; j++) {
      const t = items[j]?.t;
      if (t != null) return Math.max(16, Math.min(4000, t - LINE_LEAD - ms + 4));
    }
    return 0;
  }

  function isVisible() {
    // 逐字 60fps 帧内只读缓存可见态，不再每帧写完 CSS 变量后读 offsetParent 触发布局检查
    return playing && synced && !skipped && visibleHint && scroller.isConnected;
  }

  function onLineTimer() {
    lineTimer = 0;
    if (!isVisible()) return;
    paint(nowMs());
    schedule();
  }

  function frame() {
    raf = 0;
    if (!isVisible()) return;
    paint(nowMs());
    schedule();
  }

  function schedule() {
    if (!isVisible()) {
      stopTick();
      return;
    }
    let needsRaf = false;
    for (const rowIdx of activeSet) {
      const it = items[rowIdx];
      if (it && (it.words || it.bg?.length || it.kind === 'gap')) { needsRaf = true; break; }
    }
    if (needsRaf) {
      if (lineTimer) { clearTimeout(lineTimer); lineTimer = 0; }
      if (!raf && typeof requestAnimationFrame === 'function') raf = requestAnimationFrame(frame);
      return;
    }
    if (raf) { cancelAnimationFrame(raf); raf = 0; }
    if (!lineTimer) {
      const wait = nextBoundaryDelayMs(nowMs());
      if (wait > 0) lineTimer = setTimeout(onLineTimer, wait);
    }
  }

  /** 播放位置来了（一秒几次）；有逐字或间奏时按帧推进，普通 LRC 整行歌词只在切行边界定时唤醒，平时零 rAF。 */
  function sync(posSeconds, instant = false, isPlaying = playing) {
    const nextMs = posSeconds * 1000 + offsetMs();
    const expectedMs = baseAt > 0 ? nowMs() : nextMs;
    const isSeek = !instant && baseAt > 0 && Math.abs(nextMs - expectedMs) > 750;
    lastPos = posSeconds;
    baseMs = nextMs;
    baseAt = performance.now();
    playing = Boolean(isPlaying);
    refreshVisibility();
    if (lineTimer) { clearTimeout(lineTimer); lineTimer = 0; }
    paint(baseMs, instant, isSeek);
    schedule();
  }

  const view = {
    root, setSong, sync,
    /** 换一套歌词（{key, data, seek}）或换回曲库的（null）。下一次 setSong 时生效。 */
    useData(next) { if ((next?.key || '') !== (override?.key || '')) override = next || null; },
    toggleCalibration,
    isCalibrating: () => editing,
    closeCalibration: () => toggleCalibration(false),
    /** 「换一份歌词」表单开着：别冲歌名/歌手草稿（ref） */
    isPicking: () => picking,
    holdingDraft: () => picking,
    /** 夹具：打开换歌词表单并填歌名（ref） */
    forcePickForTest(title = '夹具歌名', artist = '夹具歌手') {
      lastSong = lastSong || { id: 'fixture-lyric-pick', title: String(title || '夹具歌名'), artist: String(artist || '夹具歌手') };
      picking = true;
      pickTitle.value = String(title || '夹具歌名');
      pickArtist.value = String(artist || '夹具歌手');
      picker.hidden = false;
      scroller.hidden = true;
      paintTools();
      pickTitle.focus();
      pickTitle.select?.();
    },
    pickTitleForTest: () => pickTitle.value || '',
    closePickForTest: () => closePicker(false),
    pause() { stopTick(); springs.cancelAll(); },
    dispose() {
      generation++;
      pickGen++;
      stopTick();
      clearTimeout(holdTimer);
      holdTimer = 0;
      springs.cancelAll();
      ro?.disconnect();
      if (resizeFrame != null) cancelAnimationFrame(resizeFrame);
      ro = null;
      lyricViews.delete(view);
    },
    reload(id) { if (id && id !== lastSong?.id) return; reloading = true; songKey = '__unset__'; return setSong(lastSong); },
    resync() { sync(lastPos + (playing ? (performance.now() - baseAt) / 1000 : 0), true); paintTools(); },
    isSynced: () => synced && rowEls.length > 0,
  };
  lyricViews.add(view);
  return view;
}

// ---------- 每首歌的菜单 ----------
let menuEl = null;
let menuOff = null;
let menuRestoreFocus = null;
export function closeSongMenu({ instant = false } = {}) {
  if (menuOff) menuOff();
  menuOff = null;
  const restoreFocus = menuRestoreFocus;
  menuRestoreFocus = null;
  const node = menuEl;
  menuEl = null;
  if (!node) return;
  node.inert = true;
  restoreFocus?.({ closedContainer: node });
  if (instant) node.remove();
  else Promise.resolve(leave(node)).finally(() => node.remove());
}
export const songMenuOpen = () => Boolean(menuEl);

/** 统一托管浮层菜单/画匣生命周期（LIFO Esc 关闭、安全焦点归还、点击外部收起与视口碰撞跟随）。 */
export function mountManagedMenu(node, anchor, { placeFn = null, onCleanup = null, onEscape = null, imeTracker = null, autoFocus = false, entryMotion = 'snappy' } = {}) {
  closeSongMenu();
  menuRestoreFocus = captureFocusReturn({ fallbackEl: anchor instanceof Element ? anchor : null });
  menuEl = node;
  wireMenuRovingFocus(menuEl);
  const hostDialog = anchor instanceof Element ? anchor.closest('dialog[open]') : null;
  (hostDialog || document.body).append(menuEl);
  const place = () => {
    if (!menuEl || !menuEl.isConnected) return;
    if (placeFn) placeFn(); else placeMenu(anchor);
  };
  const stopWatch = watchFixedPopover(menuEl, anchor instanceof Element ? anchor : null, place);
  enter(menuEl, { from: 'pop', spring: entryMotion });
  const unregisterLayer = registerDismissableLayer({
    element: menuEl,
    onDismiss: closeSongMenu,
    onEscape,
    imeTracker,
  });
  const onDown = (e) => {
    if (!menuEl || menuEl.contains(e.target) || (anchor?.contains?.(e.target))) return;
    if (isSpeakSummonTarget(e.target)) return; // ref
    closeSongMenu();
  };
  const timer = setTimeout(() => document.addEventListener('pointerdown', onDown, true), 0);
  menuOff = () => {
    clearTimeout(timer);
    document.removeEventListener('pointerdown', onDown, true);
    unregisterLayer();
    stopWatch();
    onCleanup?.();
  };
  if (autoFocus) menuEl.querySelector('button')?.focus();
}

/** 点顶栏「说话」时别先 pointerdown 关菜单，交给外壳护稿（ref） */
function isSpeakSummonTarget(t) {
  return Boolean(t?.closest?.('.sp-chat-toggle'));
}

/** 歌单菜单/曲绘菜单里正在打字（新建歌单名、重画想法、底牌链接/自选图）：别关菜单冲草稿（ref） */
export function songMenuHoldingDraft() {
  const root = (menuEl?.isConnected ? menuEl : null) || document.querySelector('.spm-menu:not([inert])');
  if (!root) return false;
  if (root.querySelector('.spm-deck-cand.is-picked img[alt="自选图"]')) return true;
  const fields = root.querySelectorAll('input.spm-menu-input, input[type="text"], input[type="url"], input[type="search"], textarea');
  for (const field of fields) {
    const typed = String(field.value || field.getAttribute('value') || '').trim();
    if (document.activeElement === field || Boolean(typed)) return true;
  }
  return false;
}

function placeMenu(anchor) {
  if (!menuEl) return;
  const isPoint = Boolean(anchor && typeof anchor.x === 'number' && typeof anchor.y === 'number');
  if (!isPoint && isAnchorClippedByAncestor(anchor)) {
    menuEl.style.visibility = 'hidden';
    return;
  }
  menuEl.style.visibility = '';
  const anchorRect = isPoint
    ? { left: anchor.x, right: anchor.x, top: anchor.y, bottom: anchor.y, width: 0, height: 0 }
    : anchor.getBoundingClientRect();
  const contentH = menuEl.scrollHeight || menuEl.offsetHeight || 220;
  const pos = computeFixedPopoverPosition({
    anchorRect,
    popWidth: menuEl.offsetWidth || 190,
    popHeight: contentH,
    preferredSide: 'bottom',
    align: isPoint ? 'start' : 'end',
    offset: isPoint ? 0 : 6,
    edgePad: 8,
    maxHeight: 480,
    containingBlockOffset: getFixedContainingBlockOffset(menuEl),
  });
  menuEl.style.left = `${pos.left}px`;
  menuEl.style.top = `${pos.top}px`;
  menuEl.style.maxHeight = `${pos.maxHeight}px`;
  menuEl.style.overflowY = contentH > pos.maxHeight + 1 ? 'auto' : '';
  menuEl.style.transformOrigin = pos.transformOrigin;
}

function wireMenuRovingFocus(node) {
  node.addEventListener('keydown', (e) => {
    if (e.target?.matches?.('input, textarea')) return;
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return;
    const btns = [...node.querySelectorAll('button[role^="menuitem"]:not(:disabled)')]
      .filter((b) => !b.hidden && !b.closest('[hidden]') && b.getClientRects().length > 0);
    if (!btns.length) return;
    e.preventDefault();
    const cur = btns.indexOf(document.activeElement);
    let next = 0;
    if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = btns.length - 1;
    else if (e.key === 'ArrowDown') next = cur < 0 ? 0 : (cur + 1) % btns.length;
    else next = cur <= 0 ? btns.length - 1 : cur - 1;
    btns[next]?.focus();
  });
}

function mountMenu(anchor, node) {
  mountManagedMenu(node, anchor, {
    autoFocus: true,
    onEscape: () => {
      const nameInput = node.querySelector('input.spm-menu-input');
      if (nameInput && nameInput.value.trim() && !playlistDraftArmed) {
        playlistDraftArmed = true;
        if (document.activeElement === nameInput) nameInput.blur();
        else nameInput.focus({ preventScroll: true });
        return true;
      }
      return false;
    },
  });
}

/** Song rows act like buttons, but their nested controls are independent. */
export function songRowKeyboard(play) {
  let spaceDown = false;
  const ownKey = (e) => e.target === e.currentTarget && !e.isComposing && e.keyCode !== 229
    && !e.metaKey && !e.ctrlKey && !e.altKey;
  const consume = (e) => { e.preventDefault(); e.stopPropagation(); };
  return {
    onkeydown(e) {
      if (!ownKey(e)) return;
      if (e.key === 'Enter') { consume(e); if (!e.repeat) play(); }
      else if (e.key === ' ') { consume(e); if (!e.repeat) spaceDown = true; }
    },
    onkeyup(e) {
      if (e.key !== ' ' || !ownKey(e)) return;
      consume(e);
      if (!spaceDown) return;
      spaceDown = false;
      play();
    },
    onblur() { spaceDown = false; },
  };
}

/** 睡眠定时：过一会儿停，或放完这首停。定时记在播放内核里，刷新页面就没了。 */
export function openSleepMenu(anchor) {
  const now = musicPlayer.meta().sleep;
  const item = (label, args) => el('button', { type: 'button', role: 'menuitem', onclick: () => {
    closeSongMenu();
    musicPlayer.command('sleep', args);
    toast(args.afterSong ? '放完这首就停' : args.minutes ? `${args.minutes} 分钟后停` : '定时取消了');
  } }, label);
  mountMenu(anchor, el('div', { class: 'spm-menu', role: 'menu', 'aria-label': '睡眠定时' },
    item('15 分钟后停', { minutes: 15 }), item('30 分钟后停', { minutes: 30 }), item('60 分钟后停', { minutes: 60 }),
    item('放完这首就停', { afterSong: true }),
    now ? el('hr') : null, now ? item('取消定时', {}) : null));
}

function openSegmentMenu(anchor) {
  const name = (t) => `${mmss(Math.floor(t))}.${Math.floor(t * 10) % 10}`;
  const status = el('p', { class: 'spm-note', 'aria-live': 'polite' });
  const trackVersion = musicPlayer.loadVersion();
  let ready = false, loading = false;
  const live = () => root.isConnected && !root.inert;
  const onThisTrack = () => musicPlayer.loadVersion() === trackVersion;
  const retry = el('button', { type: 'button', role: 'menuitem', onclick: prepare }, '重试载入片段循环');
  const blockedBySleep = () => {
    if (!musicPlayer.meta().sleep?.afterSong) return false;
    status.textContent = '已设「放完这首就停」，取消定时后可循环';
    return true;
  };
  const a = el('button', { type: 'button', role: 'menuitem', onclick: () => {
    if (onThisTrack() && !blockedBySleep() && !musicSegment.markA()) status.textContent = '先等这首歌载入';
  } }, '在这里设 A（起点）');
  const b = el('button', { type: 'button', role: 'menuitem', onclick: () => {
    if (onThisTrack() && !blockedBySleep() && !musicSegment.markB()) status.textContent = 'B 要比 A 晚至少半秒，并避开片尾';
  } }, '在这里设 B（终点）');
  const clear = el('button', { type: 'button', role: 'menuitem', onclick: () => musicSegment.clear() }, '清除片段循环');
  const sync = () => {
    const state = musicSegment.state;
    const usable = ready && onThisTrack();
    a.disabled = !usable;
    b.disabled = !usable || !state;
    clear.disabled = !usable || !state;
    if (!ready) return;
    if (!usable) { status.textContent = '歌已换了，从当前歌曲的菜单重新打开'; return; }
    status.textContent = !state ? '边听边标记：先设起点，再设终点'
      : state.b === null ? `起点 ${name(state.a)}，继续放到想循环的终点`
        : `正在循环 ${name(state.a)}–${name(state.b)} · 拖出这段或换歌会退出`;
  };
  function prepare() {
    if (loading) return;
    loading = true;
    const mayFocus = () => document.activeElement === anchor || document.activeElement === retry;
    retry.setAttribute('aria-disabled', 'true');
    status.textContent = '正在打开片段循环…';
    void musicSegment.load().then(() => {
      if (!live()) return;
      const focus = mayFocus();
      retry.remove();
      ready = true;
      sync();
      if (focus && !a.disabled) a.focus({ preventScroll: true });
    }).catch(() => {
      if (!live()) return;
      const focus = mayFocus();
      status.textContent = '片段循环暂时没加载出来';
      if (!retry.isConnected) root.insertBefore(retry, status);
      if (focus) retry.focus({ preventScroll: true });
    }).finally(() => { loading = false; retry.removeAttribute('aria-disabled'); });
  }
  sync();
  const root = el('div', { class: 'spm-menu', role: 'menu', 'aria-label': '片段循环' }, a, b, clear, status);
  window.addEventListener('hk-music-segment-change', sync);
  window.addEventListener('nijika-music-change', sync);
  mountManagedMenu(root, anchor, {
    autoFocus: true,
    onCleanup: () => {
      window.removeEventListener('hk-music-segment-change', sync);
      window.removeEventListener('nijika-music-change', sync);
    },
  });
  prepare();
}

// lists：{ items(): [{id, name}], add(id, song), create(name, song) }，给了就有「加入歌单…」；extra：这一页自己的项 [[图标, 文字, 做什么]]
// onRadioFrom(song)：从这首起让虹夏接；onAvoid(song)：以后少放这首
export function openSongMenu(anchor, song, { navigate = null, onAskNijika = null, lists = null, extra = [], onRadioFrom = null, onAvoid = null, showSegment = false } = {}) {
  closeSongMenu();
  const isOnline = String(song?.id || '').startsWith('online:');
  const item = (name, label, fn, cls = '') => el('button', { type: 'button', role: 'menuitem', class: cls, onclick: () => { closeSongMenu(); fn(); } }, spIcon(name), label);
  const hr = () => el('hr');
  let playlistDraftArmed = false;
  // 「加入歌单…」点开后菜单原地换成歌单列表；最后一项是新建
  const pickList = () => {
    const nameInput = el('input', { type: 'text', class: 'spm-menu-input', placeholder: '新歌单的名字', 'aria-label': '新歌单的名字', maxlength: '60' });
    nameInput.addEventListener('input', () => { playlistDraftArmed = false; });
    const make = async () => {
      const name = nameInput.value.trim();
      if (!name) { nameInput.focus(); return; }
      closeSongMenu();
      await lists.create(name, song);
    };
    nameInput.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); make(); } e.stopPropagation(); });
    menuEl.replaceChildren(
      ...lists.items().map((p) => el('button', { type: 'button', role: 'menuitem', onclick: () => { closeSongMenu(); lists.add(p.id, song); } }, spIcon('list'), p.name)),
      ...(lists.items().length ? [hr()] : []),
      el('div', { class: 'spm-menu-new' }, nameInput, el('button', { type: 'button', class: 'spm-link', onclick: make }, '新建并加入')));
    placeMenu(anchor);
    (menuEl.querySelector('button[role="menuitem"]') || nameInput).focus();
  };
  const artistNames = splitArtistNames(song?.artist);
  const artistMenuItems = !navigate ? [] : (
    artistNames.length > 1
      ? artistNames.slice(0, 4).map((n) => item('artist', `去「${n}」的歌手页`, () => navigate('artist-name', n, { user: true })))
      : (song.artistId || song.artist ? [item('artist', '去这位歌手',
        () => (song.artistId && !isOnline ? navigate('artist', song.artistId, { user: true }) : navigate('artist-name', song.artist, { user: true })))] : [])
  );
  const node = el('div', { class: 'spm-menu', role: 'menu', 'aria-label': `《${song.title || ''}》的操作` },
    item('playNext', '下一首播放', async () => { await musicPlayer.playNext(song); toast(`下一首放《${song.title || '这首'}》`); }),
    item('queue', '加到队列最后', async () => { await musicPlayer.command('enqueue', { song }); toast(`《${song.title || '这首'}》排上了`); }),
    showSegment ? item('repeat', musicSegment.state?.b != null ? '片段循环（已开启）' : '片段循环', () => openSegmentMenu(anchor)) : null,
    ...extra.map(([name, label, fn]) => item(name, label, fn)),
    // 网上的歌也能直接加：曲库里没有的先入库，入完自动进那张歌单（lists.add 里处理）
    lists ? el('button', { type: 'button', role: 'menuitem', 'aria-haspopup': 'true', onclick: pickList }, spIcon('plus'), '加入歌单…') : null,
    item('heart', song.starred ? '取消喜欢' : '喜欢', () => toggleStar(song)),
    song?.id ? item('moon', '暂时听腻了', () => { void setSongMoment(song, 'cool'); }, 'spm-moment') : null,
    song?.id ? item('sparkles', '还想继续听', () => { void setSongMoment(song, 'more'); }, 'spm-moment') : null,
    navigate && (hasSongAlbum(song) || artistMenuItems.length) ? hr() : null,
    navigate && hasSongAlbum(song) ? item('disc', '去这张专辑', () => goSongAlbum(song, navigate)) : null,
    ...artistMenuItems,
    onAskNijika || onRadioFrom || onAvoid ? hr() : null,
    onRadioFrom ? item('sparkles', '从此首起自动续播', () => onRadioFrom(song)) : null,
    onAskNijika ? item('chat', '跟她聊这首', () => onAskNijika(songTalkContext(song))) : null,
    onAvoid ? item('ban', '以后少放这首', () => onAvoid(song)) : null,
  );
  mountManagedMenu(node, anchor, {
    autoFocus: true,
    onEscape: () => {
      const nameInput = node.querySelector('input.spm-menu-input');
      if (nameInput && nameInput.value.trim() && !playlistDraftArmed) {
        playlistDraftArmed = true;
        if (document.activeElement === nameInput) nameInput.blur();
        else nameInput.focus({ preventScroll: true });
        return true;
      }
      return false;
    },
  });
}

// ---------- 右栏：歌词 / 播放列表 / 伴听 ----------
const TABS = [['lyrics', '歌词'], ['queue', '播放列表'], ['her', '伴听']];

export function createRightPane({ onAskNijika = null, navigate = null, onChange = () => {} } = {}) {
  let tab = 'lyrics', open = false, qKey = '', hKey = '', last = null, lastQueueIdx = -2, lastQueueEpoch = -1;
  const lyrics = createLyrics({ anchor: 0.36 });
  const tabsEl = el('div', { class: 'spm-tabs', role: 'tablist' });
  const tabsGlider = el('span', { class: 'spm-tab-glider is-hidden', 'aria-hidden': 'true' });
  let inlineLyrics = false;
  const pLyrics = el('div', { class: 'spm-pane spm-pane-lyrics', role: 'tabpanel' }, lyrics.root);
  const pQueue = el('div', { class: 'spm-pane', role: 'tabpanel', hidden: true });
  const pHer = el('div', { class: 'spm-pane', role: 'tabpanel', hidden: true });
  const root = el('aside', { class: 'sp-glass-card spm-right', 'aria-label': '歌词、播放列表和伴听', hidden: true }, tabsEl, pLyrics, pQueue, pHer);

  function renderTabs() {
    const from = tabsGlider.isConnected ? tabsGlider.getBoundingClientRect() : null;
    if (tabsGlider.isConnected) tabsGlider.remove();
    tabsEl.replaceChildren(
      tabsGlider,
      ...TABS.filter(([id]) => !inlineLyrics || id !== 'lyrics').map(([id, label]) => el('button', { type: 'button', role: 'tab', 'aria-selected': String(tab === id), onclick: () => show(id) }, label)),
      iconBtn('close', '收起', () => close()),
    );
    pLyrics.hidden = tab !== 'lyrics'; pQueue.hidden = tab !== 'queue'; pHer.hidden = tab !== 'her';
    requestAnimationFrame(() => {
      const active = tabsEl.querySelector('button[role="tab"][aria-selected="true"]');
      if (active) {
        tabsGlider.classList.remove('is-hidden');
        slideIndicator(tabsGlider, active, { from });
      } else {
        tabsGlider.classList.add('is-hidden');
      }
    });
  }

  // 播放列表保持完整原序（播完/跳过不踢出列表），任意行可点击切歌或拖拽调序
  const queueDragType = 'application/x-hakoniwa-queue-row';
  let queueDrag = null;
  const ownsQueueDrag = (transfer) => queueDrag && Array.from(transfer?.types || []).includes(queueDragType);
  const dragProps = (index) => ({
    draggable: 'true',
    ondragstart: (e) => {
      if (!e.dataTransfer) return;
      queueDrag = { index, queue: musicPlayer.queue() };
      e.dataTransfer.setData(queueDragType, 'row');
      e.dataTransfer.effectAllowed = 'move';
      e.currentTarget.classList.add('is-dragging');
    },
    ondragend: (e) => { queueDrag = null; e.currentTarget.classList.remove('is-dragging'); },
    ondragover: (e) => {
      if (!ownsQueueDrag(e.dataTransfer) || queueDrag.queue !== musicPlayer.queue()) return;
      e.preventDefault(); e.dataTransfer.dropEffect = 'move'; e.currentTarget.classList.add('is-over');
    },
    ondragleave: (e) => e.currentTarget.classList.remove('is-over'),
    ondrop: (e) => {
      e.currentTarget.classList.remove('is-over');
      if (!ownsQueueDrag(e.dataTransfer)) return;
      e.preventDefault();
      const { index: from, queue } = queueDrag;
      queueDrag = null;
      if (queue !== musicPlayer.queue()) { toast('播放列表变了，请重新拖动'); return; }
      if (from !== index) musicPlayer.command('move', { from, to: index });
    },
  });
  const removeQueueSong = (song) => {
    // A list refresh or reorder can run while the old row is animating out.
    const currentIndex = musicPlayer.queue().indexOf(song);
    if (currentIndex >= 0) return musicPlayer.command('remove', { index: currentIndex });
  };
  const qRow = (song, index, { isNow = false, isPlayed = false } = {}) => el('div', {
    class: `spm-q${isNow ? ' is-now' : ''}${isPlayed ? ' is-played' : ''}`,
    role: 'button',
    tabindex: '0',
    'aria-current': isNow ? 'true' : null,
    title: isNow ? '正在播放（拖着可调顺序）' : '点一下播放这首，拖着可以调顺序',
    onclick: () => { if (isNow) { if (!musicPlayer.playing()) musicPlayer.toggle(); } else musicPlayer.jump(index); },
    ...songRowKeyboard(() => { if (isNow) musicPlayer.toggle(); else musicPlayer.jump(index); }),
    oncontextmenu: (e) => {
      e.preventDefault();
      openSongMenu({ x: e.clientX, y: e.clientY }, song, {
        navigate, onAskNijika,
        extra: [['close', '从播放列表移除', () => removeQueueSong(song)]],
      });
    },
    ...dragProps(index),
  },
    coverImg(song, 80),
    el('span', {},
      el('strong', {}, isNow ? el('span', { class: 'spm-q-now-mark', 'aria-hidden': 'true' }, '♪ ') : null, song.title || '未知曲目'),
      el('small', {}, song.artist || '', song.by === 'nijika' ? ' · 推荐' : ''),
      song.by === 'nijika' && song.why ? el('small', { class: 'spm-w' }, song.why) : null),
    el('span', { class: 'spm-qr' },
      el('span', { class: 'spm-qd num' }, mmss(song.duration || 0)),
      iconBtn('close', '从播放列表移除', async (e) => {
        e.stopPropagation();
        const rowNode = e.currentTarget?.closest?.('.spm-q');
        if (rowNode) {
          rowNode.style.pointerEvents = 'none';
          await collapse(rowNode);
        }
        removeQueueSong(song);
      })));

  const link = (label, fn, disabled = false) => el('button', { type: 'button', class: 'spm-link', disabled: disabled || null, onclick: fn }, label);
  const qHead = (label, ...actions) => el('div', { class: 'spm-qhead' }, el('span', {}, label), el('span', {}, ...actions));

  // 超长列表按当前曲目前后滑窗渲染，普通列表（<=220 首）原序全量直出，播完/跳过的歌留在原位
  const Q_STEP = 150;
  let winBefore = 80;
  let winAfter = 140;
  let queueRows = [];
  function scrollNowIntoView() {
    requestAnimationFrame(() => {
      const nowEl = pQueue.querySelector('.spm-q.is-now');
      if (!nowEl || !(pQueue.clientHeight > 0) || pQueue.contains(document.activeElement)) return;
      const top = nowEl.offsetTop - pQueue.offsetTop;
      const h = nowEl.offsetHeight || 44;
      const st = pQueue.scrollTop;
      const ch = pQueue.clientHeight;
      if (top < st + 20 || top + h > st + ch - 20) {
        pQueue.scrollTop = Math.max(0, top - Math.round(ch * 0.28));
      }
    });
  }
  function renderQueue(c, { scrollNow = false, reveal = null } = {}) {
    const { snap, auto } = c;
    const queue = Array.isArray(snap.queue) ? snap.queue : musicPlayer.snapshot().queue;
    const active = document.activeElement;
    const focused = pQueue.contains(active);
    const previous = focused ? queueRows.find(({ node }) => node.contains(active)) : null;
    const wasRemove = previous && active !== previous.node;
    const topBefore = previous?.node.getBoundingClientRect().top;
    const sameQueue = snap.epoch === lastQueueEpoch;
    if (!sameQueue) {
      lastQueueEpoch = snap.epoch;
      winBefore = 80;
      winAfter = 140;
    }
    const autoToggle = el('button', { type: 'button', class: 'spm-tog', 'aria-pressed': String(Boolean(auto.on)), 'aria-label': '自动续播', onclick: () => musicAuto.setOn(!auto.on) });
    const nodes = [el('div', { class: 'spm-switch' },
      el('div', {}, el('strong', {}, '自动续播'), el('small', {}, '列表播完后自动顺延推荐')), autoToggle)];
    queueRows = [];
    const restoreFocus = (rows = []) => {
      if (!focused && reveal === null) return;
      const same = previous && rows.find(({ song }) => song === previous.song);
      const fallback = previous && sameQueue && rows.length
        ? rows[Math.max(0, Math.min(rows.length - 1, previous.index - rows[0].index))] : null;
      const row = reveal === null ? same || fallback : rows.find(({ index }) => index === reveal);
      const sameAction = !previous && active.matches('button.spm-link')
        ? Array.from(pQueue.querySelectorAll('button.spm-link')).find(b => b.textContent === active.textContent && !b.disabled)
        : null;
      const target = row?.node || sameAction || autoToggle;
      target.focus({ preventScroll: true });
      if (same && wasRemove) same.node.querySelector('button')?.focus({ preventScroll: true });
      if (row && previous && sameQueue) pQueue.scrollTop += row.node.getBoundingClientRect().top - topBefore;
      // A removed row focuses its nearest surviving row, never its Remove button.
      if (!same || reveal !== null) target.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    };
    if (!queue.length) {
      nodes.push(el('p', { class: 'spm-note' }, '播放列表还是空的。'));
      pQueue.replaceChildren(...nodes);
      restoreFocus();
      return;
    }
    const curIdx = Math.max(0, snap.index);
    const from = queue.length <= 220 ? 0 : Math.max(0, curIdx - winBefore);
    const to = queue.length <= 220 ? queue.length : Math.min(queue.length, curIdx + winAfter + 1);
    const moreBefore = from;
    const moreAfter = queue.length - to;
    let herCount = 0;
    for (let i = Math.max(0, snap.index + 1); i < queue.length; i++) {
      if (queue[i]?.by === 'nijika') herCount++;
    }
    const actions = [
      ...(herCount ? [
        link('换一批', () => musicAuto.act('music.repick'), auto.busy),
        link('撤推荐', () => musicAuto.act('music.undo_picks'), auto.busy),
      ] : []),
      link('清空', () => {
        musicPlayer.command('clear');
        toast('已清空播放列表', 'ok', { action: { label: '撤销', run: () => musicPlayer.command('undo') } });
      }),
    ];
    const countText = snap.index >= 0 ? `${snap.index + 1} / ${queue.length}` : `${queue.length} 首`;
    nodes.push(qHead(`播放列表 · ${countText}${herCount ? `（推荐 ${herCount}）` : ''}`, ...actions));
    if (moreBefore > 0) {
      nodes.push(el('div', { class: 'spm-row', style: 'margin:4px 0 6px' },
        link(`显示前面 ${Math.min(Q_STEP, moreBefore)} 首（前面还有 ${moreBefore} 首）`, () => { winBefore += Q_STEP; renderQueue(last, { reveal: from - 1 }); })));
    }
    for (let i = from; i < to; i++) {
      const node = qRow(queue[i], i, { isNow: i === snap.index, isPlayed: snap.index >= 0 && i < snap.index });
      queueRows.push({ node, song: queue[i], index: i });
      nodes.push(node);
    }
    if (moreAfter > 0) {
      nodes.push(el('div', { class: 'spm-row', style: 'margin:8px 0 4px' },
        link(`显示后面 ${Math.min(Q_STEP, moreAfter)} 首（后面还有 ${moreAfter} 首）`, () => { winAfter += Q_STEP; renderQueue(last, { reveal: to }); })));
    }
    if (!herCount && auto.on && auto.busy) {
      nodes.push(el('p', { class: 'spm-note', style: 'margin-top:8px' }, '正在准备后续推荐…'));
    }
    pQueue.replaceChildren(...nodes);
    restoreFocus(queueRows);
    if (scrollNow || snap.index !== lastQueueIdx) {
      lastQueueIdx = snap.index;
      scrollNowIntoView();
    }
  }

  function renderHer(c) {
    const s = c.song, a = c.auto;
    if (!s) { pHer.replaceChildren(el('p', { class: 'spm-note' }, '放一首歌，这里会有关于这首歌的伴听信息。')); return; }
    const hers = s.by === 'nijika';
    const artistNodes = artistLinkNodes(s, navigate);
    pHer.replaceChildren(el('div', { class: 'spm-her' },
      el('div', { class: 'spm-who' }, spIcon('sparkles'), hers ? (s.why ? '推荐这首的理由' : '自动续播选曲') : '这首是你自己点的'),
      hers && s.why ? el('div', { class: 'spm-bubble' }, s.why) : null,
      a.offer?.line ? el('div', { class: 'spm-who' }, spIcon('chat'), '刚说的') : null,
      a.offer?.line ? el('div', { class: 'spm-bubble' }, a.offer.line) : null,
      el('div', { class: 'spm-row' },
        el('button', { type: 'button', class: 'sp-chip-btn', disabled: a.thinking || null, onclick: () => musicAuto.say('about') },
          spIcon('chat'), el('span', {}, a.thinking ? '在想…' : '说说这首')),
        onAskNijika ? chip('聊这首', 'send', () => onAskNijika(songTalkContext(s))) : null,
        s.albumId ? chip('排同专辑', 'disc', () => musicAuto.act('music.queue_album')) : null,
        a.brought ? chip('不要这首', 'ban', () => musicAuto.unwant()) : null),
      el('dl', { class: 'spm-fact' },
        el('dt', {}, '歌手'), el('dd', {}, ...(artistNodes.length ? artistNodes : ['未知'])),
        s.album ? el('dt', {}, '专辑') : null, s.album ? el('dd', {}, albumLinkNode(s, navigate, s.album)) : null,
        s.sourceLabel ? el('dt', {}, '音源') : null, s.sourceLabel ? el('dd', {}, s.sourceLabel) : null,
        el('dt', {}, '时长'), el('dd', { class: 'num' }, mmss(c.dur || s.duration || 0))),
      navigate && hasSongAlbum(s) ? el('div', { class: 'spm-row' }, chip('去这张专辑', 'disc', () => goSongAlbum(s, navigate))) : null));
  }

  function syncProgress(p) {
    if (!open || tab !== 'lyrics') return;
    lyrics.sync(Number(p?.time ?? p?.position) || 0, false, Boolean(p?.playing));
  }

  function sync(c, force = false) {
    last = c;
    if (!open) {
      lyrics.pause();
      return;
    }
    lyrics.setSong(c.song);
    if (tab === 'lyrics') {
      lyrics.sync(c.pos, force, c.playing);
    } else {
      lyrics.pause();
    }
    // 缓存键使用 queueVersion + index（彻底剔除 revision）：调音量、暂停、seek 零队列 DOM 重建
    const q = `${c.snap.queueVersion}|${c.snap.index}|${c.auto.on}|${c.auto.busy}|${winBefore}|${winAfter}`;
    if (tab === 'queue' && (force || q !== qKey)) { qKey = q; renderQueue(c, { scrollNow: force }); }
    const h = `${c.song?.id || ''}|${c.song?.why || ''}|${c.auto.offer?.id || ''}|${c.auto.offer?.line || ''}|${c.auto.thinking}|${c.auto.brought}`;
    if (tab === 'her' && (force || h !== hKey)) { hKey = h; renderHer(c); }
  }

  function show(id, { layout = false } = {}) {
    const next = inlineLyrics && id === 'lyrics' ? 'queue' : TABS.some(([t]) => t === id) ? id : 'lyrics';
    const wasHidden = root.hidden;
    tab = next;
    open = true; root.hidden = false;
    renderTabs();
    if (wasHidden) enter(root, { from: 'pop', spring: 'snappy' });
    if (last) sync(last, true);
    setTimeout(() => { if (last && open && tab === 'lyrics') lyrics.sync(last.pos, true); }, 40);   // 刚显示出来才量得到高度
    onChange({ layout });
  }
  async function close({ layout = false } = {}) {
    open = false;
    lyrics.pause();
    onChange({ layout });
    if (await leave(root)) root.hidden = true;
  }

  renderTabs();
  return {
    root, sync, syncProgress, show, close,
    setInlineLyrics(value) { inlineLyrics = value; if (value && open && tab === 'lyrics') close({ layout: true }); renderTabs(); },
    closeCalibration() { if (!lyrics.isCalibrating()) return false; lyrics.closeCalibration(); return true; },
    isCalibrating: () => lyrics.isCalibrating(),
    isPicking: () => Boolean(lyrics.isPicking?.()),
    holdingDraft: () => Boolean(lyrics.holdingDraft?.()),
    pause: () => lyrics.pause(),
    dispose: () => lyrics.dispose(),
    toggle(id) { if (open && tab === id) close(); else show(id); },
    isOpen: () => open,
    tab: () => tab,
  };
}
