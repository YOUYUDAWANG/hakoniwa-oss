// 新空间听歌页的共用部件（2026-11-12）：清爽界面的唱机舱和曲库的播放条用同一套播控；歌词、右栏（歌词 / 接下来 / 助手）、
// 每首歌的菜单两种待法共用。都只读写全桌面唯一的播放内核（musicPlayer / musicAuto），自己不存播放状态。
// 助手说的话一律来自她（musicAuto 的提议、歌上带的 why），这里不替她写句子。

import { el, api, post, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { musicPlayer, musicAuto, coverUrl, mmss } from '../views/os-music.js';
import { songTalkContext } from './space-stay.js';
import {
  buildItems,
  activeIndex,
  splitWord,
  getPosYSpringPolicy,
  computeStaggerDelays,
  wordMotion,
  interludeState,
} from './music-lyric-model.js';
import { reduced as reduceMotion, run, slideIndicator, enter, leave, collapse, createSpringPool } from './motion.js';

export const FALLBACK_COVER = '/static/assets/os-icons/vinyl.webp';
export const cleanName = (n) => String(n || '').replace(/^🟠\s*/, '');

export const iconBtn = (name, label, onclick, cls = '') => el('button', {
  type: 'button', class: `sp-icon-btn ${cls}`.trim(), 'aria-label': label, title: label, onclick,
}, spIcon(name));

export const chip = (label, name, onclick, cls = '') => el('button', {
  type: 'button', class: `sp-chip-btn ${cls}`.trim(), onclick,
}, name ? spIcon(name) : null, el('span', {}, label));

export function coverImg(target, size = 300, cls = '', alt = '') {
  const img = el('img', { class: cls || null, src: target ? coverUrl(target, size) : FALLBACK_COVER, alt, loading: 'lazy' });
  img.addEventListener('error', () => { if (!img.src.endsWith(FALLBACK_COVER)) img.src = FALLBACK_COVER; });
  return img;
}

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
export function createControls({ onPlayEmpty = () => {} } = {}) {
  const cover = coverImg(null, 300, 'sp-vinyl-cover', '当前封面');
  const title = el('span', {}, '还没放歌');
  // 类名别用 spm-pick：那是「换一份歌词」面板的。2026-11-16 两处重名，面板被套上这颗标签的琥珀底和大圆角（一大块黄），标签被拉成一长条
  const pick = el('span', { class: 'spm-her-pick', hidden: true }, '推荐选曲');
  const meta = el('span', {}, '');
  const cur = el('span', { class: 'num' }, '0:00');
  const dur = el('span', { class: 'num' }, '0:00');
  // 拖进度条：拖的时候只挪滑块和时间，松手才真的跳过去（原来每动一下就跳一次，声音会一卡一卡）
  let seeking = false;
  const seek = el('input', {
    type: 'range', class: 'spm-range', min: '0', max: '1000', value: '0', 'aria-label': '播放进度',
    oninput: () => {
      seeking = true;
      paint(seek, Number(seek.value) / 10);
      cur.textContent = mmss((Number(seek.value) / 1000) * musicPlayer.duration());
    },
    onchange: () => {
      const d = musicPlayer.duration();
      if (d > 0 && musicPlayer.has()) musicPlayer.command('seek', { seconds: (Number(seek.value) / 1000) * d });
      seeking = false;
    },
    onblur: () => { seeking = false; },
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
  const shuffle = iconBtn('shuffle', '把接下来的打乱一次', async () => {
    const s = musicPlayer.meta();
    if (s.queueLength - 1 - s.index < 2) { toast('接下来不到两首，没什么可打乱的'); return; }
    await musicPlayer.command('shuffle');
    toast('接下来的歌已打乱');
  });
  const heart = iconBtn('heart', '喜欢', async () => {
    const s = musicPlayer.current();
    if (s) await toggleStar(s);
  }, 'spm-heart');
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

  function swapCoverSmoothly(nextSrc) {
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
    const key = s ? `${s.id}|${s.title}|${s.artist}|${s.album}|${s.by || ''}` : '';
    if (key !== was.key) {
      title.textContent = s ? (s.title || '未知曲目') : '还没放歌';
      meta.textContent = s ? [s.artist, s.album].filter(Boolean).join(' · ') : '到曲库里挑一首';
      pick.hidden = !(s && s.by === 'nijika');
      swapCoverSmoothly(s ? coverUrl(s, 300) : FALLBACK_COVER);
    }
    const starred = Boolean(s && s.starred);
    if (starred !== was.starred || key !== was.key) {
      const justLiked = starred && !was.starred && key === was.key;
      heart.classList.toggle('is-on', starred);
      const label = starred ? '取消喜欢' : '喜欢';
      heart.setAttribute('aria-label', label); heart.title = label;
      heart.disabled = !s;
      if (justLiked) {
        run(heart, [{ scale: '0.82' }, { scale: '1.22', offset: 0.45 }, { scale: '1' }], { spring: 'bouncy', id: 'hk-heart' });
      }
    }
    dur.textContent = mmss(c.dur);
    if (!seeking) {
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
    was = { playing: c.playing, rep, key, starred, slLabel, muted };
  }

  function syncProgress(p) {
    const pos = Number(p?.time ?? p?.position) || 0;
    const d = Number(p?.duration) || 0;
    const dStr = mmss(d);
    if (dur.textContent !== dStr) dur.textContent = dStr;
    if (!seeking) {
      const cStr = mmss(pos);
      if (cur.textContent !== cStr) cur.textContent = cStr;
      const pct = d > 0 ? Math.min(100, (pos / d) * 100) : 0;
      const vStr = String(Math.round(pct * 10));
      if (seek.value !== vStr) seek.value = vStr;
      paint(seek, pct);
    }
  }

  return { cover, title, pick, meta, cur, dur, seek, prev, next, play, repeat, shuffle, heart, sleep, volIcon, vol, sync, syncProgress };
}

// ---------- 歌词 ----------
const LYRICS_CACHE_TTL = 5 * 60 * 1000;
const LYRICS_CACHE_CAP = 100;
const lyricsCache = new Map();       // id -> { at, promise }
const lyricViews = new Set();

function putLyricsCache(id, promise) {
  lyricsCache.delete(id);
  lyricsCache.set(id, { at: Date.now(), promise });
  while (lyricsCache.size > LYRICS_CACHE_CAP) {
    lyricsCache.delete(lyricsCache.keys().next().value);
  }
  return promise;
}

export function invalidateLyricsCache(id = '') {
  if (id) lyricsCache.delete(id);
  else lyricsCache.clear();
}

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('hk-lyrics-invalidate', (e) => {
    const id = e?.detail?.id || '';
    invalidateLyricsCache(id);
    if (id) void reloadLyrics(id);
  });
}

export function fetchLyrics(id, refresh = false) {
  const hit = !refresh ? lyricsCache.get(id) : null;
  if (hit && Date.now() - hit.at < LYRICS_CACHE_TTL) {
    return hit.promise;
  }
  const p = api(`/api/music/lyrics/${encodeURIComponent(id)}${refresh ? '?refresh=1' : ''}`).catch(() => {
    lyricsCache.delete(id);
    return null;
  });
  return putLyricsCache(id, p);
}
/** 用户从候选里挑中一份：服务端记下来，两处歌词一起换。 */
async function chooseLyrics(id, candidateId) {
  const out = await post(`/api/music/lyrics/${encodeURIComponent(id)}/choose`, { id: candidateId });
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

// 歌词提前 / 延后，按歌记在这台设备上。正数 = 歌词出来得更早。
const OFFSET_KEY = 'hk.music.lyric.offsets';
let offsets = null;
function loadOffsets() {
  if (offsets) return offsets;
  try { offsets = JSON.parse(localStorage.getItem(OFFSET_KEY) || '{}') || {}; } catch { offsets = {}; }
  return offsets;
}
export const lyricOffset = (id) => Number(loadOffsets()[id]) || 0;
export function setLyricOffset(id, ms) {
  const all = loadOffsets();
  const v = Math.max(-30000, Math.min(30000, Math.round(ms)));
  if (v) all[id] = v; else delete all[id];
  const keys = Object.keys(all);
  if (keys.length > 300) for (const k of keys.slice(0, keys.length - 300)) delete all[k];   // 只留最近调过的
  try { localStorage.setItem(OFFSET_KEY, JSON.stringify(all)); } catch { /* 存不了就只在这次有效 */ }
  for (const v2 of lyricViews) v2.resync();
  window.dispatchEvent(new CustomEvent('nijika-music-change'));     // 暂停着也让界面跟着刷新一下
}

/** 跟唱歌词（定轨）。正在唱的那一句停在固定的高度上，别的行按离它多远变淡、变虚；有逐字时间的行一个字一个字亮起来；
 *  前奏、间奏画三个点。点一行跳到那一句；滚轮或手指翻的时候停 4 秒不抢，这时所有行都清楚。没词时换成这首歌的卡片。
 *  只用真实的时间：没有逐字时间的行整行亮，不伪造逐字。anchor = 正在唱的那一句停在多高（0 顶 1 底）。 */
const LINE_LEAD = 180;      // 行提前这么多毫秒亮，眼睛先到
const WORD_LEAD = 40;
const NEAR_BEFORE = 4, NEAR_AFTER = 6;      // 只给正在唱的前后这几行算远近，再远的都一样淡

export function createLyrics({ anchor = 0.4 } = {}) {
  const scroller = el('div', { class: 'sp-lyrics-scroller' });
  let hidden = false, loading = false, editing = false, changing = false, generation = 0;
  const offsetLabel = el('span', { class: 'spm-offset-value', role: 'status' });
  const step = (ms, label) => el('button', { type: 'button', class: 'spm-link', onclick: () => {
    if (lastSong && synced) setLyricOffset(calKey(), lyricOffset(calKey()) + ms);
  } }, label);
  const reset = el('button', { type: 'button', class: 'spm-link', onclick: () => setLyricOffset(calKey(), 0) }, '复位');
  const offsetBar = el('div', { class: 'spm-offset', hidden: true, 'aria-label': '歌词校准' },
    offsetLabel,
    el('div', { class: 'spm-offset-steps' }, step(5000, '提前 5 秒'), step(500, '提前 0.5 秒'), step(-500, '延后 0.5 秒'), step(-5000, '延后 5 秒'), reset));
  const calibrate = el('button', { type: 'button', class: 'spm-link', 'aria-expanded': 'false', onclick: () => toggleCalibration() }, '校准');
  const options = el('button', { type: 'button', class: 'spm-link', 'aria-haspopup': 'menu', onclick: () => {
    const id = lastSong?.id;
    if (!id) return;
    const item = (label, run) => el('button', { type: 'button', role: 'menuitem', onclick: () => { closeSongMenu(); run(); } }, label);
    mountMenu(options, el('div', { class: 'spm-menu', role: 'menu', 'aria-label': '歌词选项' },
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
    const match = [c.title, c.artist].filter(Boolean).join(' · ');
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
      const out = await post(`/api/music/lyrics/${encodeURIComponent(st.id)}/candidates/check`, {});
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
      pickState = { id, list, waiting: list.length > 0, checked: false, reason: '', aiNote: '' };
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
    tools.hidden = !lastSong || loading || picking;
    calibrate.hidden = !synced || hidden || Boolean(override && !override.offsetKey);      // 用 MV 字幕时：校准、歌词选项是管曲库歌词的，收起来
    options.hidden = hidden || Boolean(override && !override.lib);
    restore.hidden = hiddenLabel.hidden = !hidden;
    restore.disabled = options.disabled = changing;
    calibrate.textContent = editing ? '完成校准' : '校准';
    calibrate.setAttribute('aria-expanded', String(editing));
    offsetBar.hidden = !editing || !synced || hidden;
    const ms = lastSong ? lyricOffset(calKey()) : 0;
    offsetLabel.textContent = ms ? `已${ms > 0 ? '提前' : '延后'} ${(Math.abs(ms) / 1000).toFixed(1)} 秒` : '原始时间';
    reset.disabled = !ms;
    if (root.isConnected) { measure(); if (synced && active >= 0) moveTo(active, true); }
  }
  function toggleCalibration(next = !editing) {
    editing = Boolean(next) && synced && !hidden;
    paintTools();
    if (!editing) calibrate.focus();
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
  // - 曲库歌词跟 MV：data 为空（照常取曲库歌词），时间一比一跟 MV 走，不按长度缩放（需求说明：「这个原歌词的时间轴不要跟着mv缩放
  //   不然永远时间轴都不对」）；差的那一点（MV 片头多几秒）用「校准」调，记在 offsetKey（每支 MV 一份），不动这首歌平时的校准。
  // 点一行都是跳 MV（seek），不去跳曲库的音频。null 时照常。
  let override = null;
  const calKey = () => override?.offsetKey || lastSong?.id;
  const offsetMs = () => (override ? (override.offsetKey ? lyricOffset(override.offsetKey) : 0) : lastSong ? lyricOffset(lastSong.id) : 0);
  let baseMs = 0, baseAt = 0, lastPos = 0, playing = false, raf = 0, lineTimer = 0, skipped = false, visibleHint = false, marked = [], box = 0;
  let wordEls = [];       // wordEls[i][k] = 第 i 条第 k 个字的那一块（没有字的是 null）
  let programmaticScrollAt = 0;
  let ro = null;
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

  const inactiveScaleOf = () => (scroller.closest?.('.spm-pane-lyrics') ? 97.5 : 96.5);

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
      const before = box;
      measure();
      if (box && box !== before && synced && active >= 0 && Date.now() > holdUntil) moveTo(active, true);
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

  function lineText(it, i) {
    if (!it.words) return el('span', { class: 'sp-lyric-jp' }, it.text);
    // 逐字：每个字自己一块，亮的那一层叠在上面（::after 取 data-t）；扫光柔边宽度按字长自适应
    const parts = [];
    wordEls[i] = it.words.map((w) => {
      const { lead, core, tail } = splitWord(w.text);
      let span = null;
      if (core) {
        span = el('span', { class: 'sp-lyric-w', 'data-t': core }, core);
        const charCount = Math.max(1, [...core].length);
        span.style.setProperty('--soft', `${Math.max(6, Math.min(22, Math.round(26 / charCount)))}%`);
      }
      if (lead) parts.push(lead);
      if (span) parts.push(span);
      if (tail) parts.push(tail);
      return span;
    });
    return el('span', { class: 'sp-lyric-jp has-words' }, ...parts);
  }

  function rowFor(it, i) {
    if (it.kind === 'gap') {
      return el('div', { class: 'sp-lyric-row is-gap', 'data-idx': String(i), 'aria-hidden': 'true' },
        el('span', { class: 'sp-lyric-dots' }, el('i'), el('i'), el('i')));
    }
    return el('div', { class: 'sp-lyric-row', 'data-idx': String(i) },
      el('button', {
        type: 'button', class: 'sp-lyric-text-btn',
        onclick: () => {
          if (!synced || it.t == null) return;
          const canOverride = Boolean(override?.seek);
          const canPlayer = !canOverride && Boolean(musicPlayer.has());
          if (!canOverride && !canPlayer) return;
          // 乐观即时响应：不等音频 seek 事件往返，点击当帧立即聚焦并启动丝绒弹簧归中（无阶梯错位）
          endBrowse(true);
          baseMs = it.t;
          baseAt = performance.now();
          setActive(i, false, true);
          if (canOverride) { override.seek(Math.max(0, (it.t - offsetMs()) / 1000)); return; }
          musicPlayer.command('seek', { seconds: Math.max(0, (it.t - lyricOffset(lastSong.id)) / 1000) });
        },
      }, lineText(it, i), it.sub ? el('small', { class: 'sp-lyric-zh' }, it.sub) : null));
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
    hidden = false; loading = Boolean(song);
    songKey = key; active = -2; items = []; rowEls = []; wordEls = []; marked = []; synced = false;
    scroller.classList.remove('is-synced', 'is-static', 'is-browsing');
    scroller.replaceChildren();
    paintTools();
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
      items = []; synced = false; paintTools();
      scroller.replaceChildren(songCard(song, '', {
        failed: true,
        onRetry: () => { lyricsCache.delete(song.id); songKey = ''; void setSong(song); },
      }));
      return;
    }
    hidden = Boolean(data?.hidden);
    if (hidden) { editing = false; paintTools(); return; }
    const lines = Array.isArray(data?.lines) ? data.lines : [];
    synced = Boolean(data?.synced) && lines.some((l) => l.t != null);
    items = buildItems(lines, synced);
    paintTools();
    if (!override?.data) watchLyricsCheck(song.id, data);
    if (!items.some((it) => it.kind === 'line')) { items = []; synced = false; scroller.replaceChildren(songCard(song, data?.note || '')); return; }
    // 歌词不是严格对上的（另一个版本、翻唱按原曲找的）时，服务端会给一句说明，照实写在最上面
    const noteEl = data?.note ? el('p', { class: 'spm-lyric-note' }, data.note) : null;
    rowEls = items.map(rowFor);
    scroller.classList.add(synced ? 'is-synced' : 'is-static');
    scroller.replaceChildren(...[noteEl, ...rowEls].filter(Boolean));
    measure();
    setScrollTop(0);
    if (synced) {
      paint(nowMs(), true);
      schedule();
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
      setScrollTop(clampedTarget);
      for (let i = 0; i < rowEls.length; i++) {
        const r = rowEls[i];
        r.style.setProperty('--row-delay', '0ms');
        springs.snapRow(r, offsets[i] - clampedTarget, i === idx, inactiveScale);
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
        springs.snapRow(r, restY, i === idx, inactiveScale);
        continue;
      }
      const delayMs = delays[i] || 0;
      r.style.setProperty('--row-delay', `${delayMs}ms`);
      springs.targetRow(r, restY, {
        fromY,
        isCurrent: i === idx,
        wasCurrent: i === prevIdx,
        forceFrom,
        inactiveScale,
        delayMs,
        posPolicy,
      });
    }
  }

  function setActive(idx, instant, isSeek = false) {
    const prev = active;
    const canScroll = Date.now() > holdUntil;

    // Phase 1：先集中更新 class / 属性（含间奏行 .is-gap 展开与收起），此时不读布局不触发回流
    active = idx;
    for (const r of marked) { r.removeAttribute('data-d'); r.classList.remove('is-current', 'is-leaving'); }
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
    if (prev >= 0 && prev !== idx) {
      if (wordEls[prev]) {
        for (const w of wordEls[prev]) if (w) {
          w.style.removeProperty('--p');
          w.style.removeProperty('--g');
          w.style.removeProperty('--lift');
          delete w.dataset.m;
        }
      }
      if (items[prev]?.kind === 'gap' && rowEls[prev]) {
        const dotsWrap = rowEls[prev].querySelector?.('.sp-lyric-dots');
        dotsWrap?.style.removeProperty('--dots-scale');
        dotsWrap?.style.removeProperty('--dots-op');
      }
    }
    // Phase 2：一次性集中读取最新布局几何（含间奏行最新高度），随后集中写滚动与合成层弹簧，零读写交错
    if (canScroll) {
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
  }

  function paint(ms, instant = false, isSeek = false) {
    if (!synced || !rowEls.length) return;
    const idx = activeIndex(items, ms + LINE_LEAD);
    if (idx !== active || instant) setActive(idx, instant, isSeek);
    const it = items[idx];
    if (!it) return;
    if (it.words) {
      const states = wordMotion(it, ms + WORD_LEAD);
      const spans = wordEls[idx] || [];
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
    } else if (it.kind === 'gap') {
      const st = interludeState(it, ms);
      const row = rowEls[idx];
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
    const it = items[active];
    const needsRaf = Boolean(it && (it.words || it.kind === 'gap'));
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
    /** 「换一份歌词」表单开着：别冲歌名/歌手草稿（） */
    isPicking: () => picking,
    holdingDraft: () => picking,
    /** 夹具：打开换歌词表单并填歌名（） */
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
export function closeSongMenu() {
  if (menuOff) menuOff();
  menuOff = null;
  const node = menuEl;
  menuEl = null;
  if (!node) return;
  node.style.pointerEvents = 'none';
  Promise.resolve(leave(node)).finally(() => node.remove());
}
export const songMenuOpen = () => Boolean(menuEl);

/** 点顶栏「说话」时别先 pointerdown 关菜单，交给外壳护稿（） */
function isSpeakSummonTarget(t) {
  return Boolean(t?.closest?.('.sp-chat-toggle'));
}

/** 歌单菜单/曲绘菜单里正在打字（新建歌单名、重画想法）：别关菜单冲草稿（） */
export function songMenuHoldingDraft() {
  const root = (menuEl?.isConnected ? menuEl : null) || document.querySelector('.spm-menu');
  if (!root) return false;
  const field = root.querySelector('input.spm-menu-input, input, textarea');
  if (!field) return false;
  const typed = String(field.value || field.getAttribute('value') || '').trim();
  return document.activeElement === field || Boolean(typed);
}

function placeMenu(anchor) {
  const w = menuEl.offsetWidth, h = menuEl.offsetHeight;
  if (anchor && typeof anchor.x === 'number' && typeof anchor.y === 'number') {
    const below = anchor.y + h + 8 <= window.innerHeight;
    menuEl.style.left = `${Math.max(8, Math.min(window.innerWidth - w - 8, anchor.x))}px`;
    menuEl.style.top = `${below ? Math.max(8, anchor.y) : Math.max(8, anchor.y - h)}px`;
    menuEl.style.transformOrigin = below ? 'left top' : 'left bottom';
    return;
  }
  const r = anchor.getBoundingClientRect();
  const below = r.bottom + h + 8 <= window.innerHeight;
  menuEl.style.left = `${Math.max(8, Math.min(window.innerWidth - w - 8, r.right - w))}px`;
  menuEl.style.top = `${below ? r.bottom + 6 : Math.max(8, r.top - h - 6)}px`;
  menuEl.style.transformOrigin = below ? 'right top' : 'right bottom';
}

function wireMenuRovingFocus(node) {
  node.addEventListener('keydown', (e) => {
    if (e.target?.matches?.('input, textarea')) return;
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return;
    const btns = [...node.querySelectorAll('button[role^="menuitem"]:not(:disabled)')];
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
  closeSongMenu();
  menuEl = node;
  wireMenuRovingFocus(menuEl);
  document.body.append(menuEl);
  placeMenu(anchor);
  enter(menuEl, { from: 'pop', spring: 'snappy' });
  const onDown = (e) => {
    if (!menuEl || menuEl.contains(e.target)) return;
    if (isSpeakSummonTarget(e.target)) return; // 
    closeSongMenu();
  };
  const timer = setTimeout(() => document.addEventListener('pointerdown', onDown, true), 0);
  menuOff = () => { clearTimeout(timer); document.removeEventListener('pointerdown', onDown, true); };
  menuEl.querySelector('button')?.focus();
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

// lists：{ items(): [{id, name}], add(id, song), create(name, song) }，给了就有「加入歌单…」；extra：这一页自己的项 [[图标, 文字, 做什么]]
// onRadioFrom(song)：从这首起让助手接；onAvoid(song)：以后少放这首
export function openSongMenu(anchor, song, { navigate = null, onAskNijika = null, lists = null, extra = [], onRadioFrom = null, onAvoid = null } = {}) {
  closeSongMenu();
  const isOnline = String(song?.id || '').startsWith('online:');
  const item = (name, label, fn) => el('button', { type: 'button', role: 'menuitem', onclick: () => { closeSongMenu(); fn(); } }, spIcon(name), label);
  const hr = () => el('hr');
  // 「加入歌单…」点开后菜单原地换成歌单列表；最后一项是新建
  const pickList = () => {
    const nameInput = el('input', { type: 'text', class: 'spm-menu-input', placeholder: '新歌单的名字', 'aria-label': '新歌单的名字', maxlength: '60' });
    const make = async () => {
      const name = nameInput.value.trim();
      if (!name) { nameInput.focus(); return; }
      closeSongMenu();
      await lists.create(name, song);
    };
    nameInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); make(); } e.stopPropagation(); });
    menuEl.replaceChildren(
      ...lists.items().map((p) => el('button', { type: 'button', role: 'menuitem', onclick: () => { closeSongMenu(); lists.add(p.id, song); } }, spIcon('list'), p.name)),
      ...(lists.items().length ? [hr()] : []),
      el('div', { class: 'spm-menu-new' }, nameInput, el('button', { type: 'button', class: 'spm-link', onclick: make }, '新建并加入')));
    placeMenu(anchor);
    (menuEl.querySelector('button[role="menuitem"]') || nameInput).focus();
  };
  menuEl = el('div', { class: 'spm-menu', role: 'menu', 'aria-label': `《${song.title || ''}》的操作` },
    item('playNext', '下一首播放', async () => { await musicPlayer.playNext(song); toast(`下一首放《${song.title || '这首'}》`); }),
    item('queue', '加到队列最后', async () => { await musicPlayer.command('enqueue', { song }); toast(`《${song.title || '这首'}》排上了`); }),
    ...extra.map(([name, label, fn]) => item(name, label, fn)),
    // 网上的歌也能直接加：曲库里没有的先入库，入完自动进那张歌单（lists.add 里处理）
    lists ? el('button', { type: 'button', role: 'menuitem', 'aria-haspopup': 'true', onclick: pickList }, spIcon('plus'), '加入歌单…') : null,
    item('heart', song.starred ? '取消喜欢' : '喜欢', () => toggleStar(song)),
    navigate && (song.albumId || song.artistId || song.artist) ? hr() : null,
    navigate && song.albumId ? item('disc', '去这张专辑', () => navigate('album', song.albumId)) : null,
    navigate && (song.artistId || song.artist) ? item('artist', '去这位歌手',
      // 曲库的歌有歌手编号就直接去；网上的歌按名字找（曲库里有同一位就去曲库那位，没有就开网上的歌手页）
      () => (song.artistId && !isOnline ? navigate('artist', song.artistId) : navigate('artist-name', song.artist))) : null,
    onAskNijika || onRadioFrom || onAvoid ? hr() : null,
    onRadioFrom ? item('sparkles', '从此首起自动续播', () => onRadioFrom(song)) : null,
    onAskNijika ? item('chat', '跟她聊这首', () => onAskNijika(songTalkContext(song))) : null,
    onAvoid ? item('ban', '以后少放这首', () => onAvoid(song)) : null,
  );
  wireMenuRovingFocus(menuEl);
  document.body.append(menuEl);
  placeMenu(anchor);
  enter(menuEl, { from: 'pop', spring: 'snappy' });
  const onDown = (e) => {
    if (!menuEl || menuEl.contains(e.target)) return;
    if (isSpeakSummonTarget(e.target)) return; // 
    closeSongMenu();
  };
  const timer = setTimeout(() => document.addEventListener('pointerdown', onDown, true), 0);
  menuOff = () => { clearTimeout(timer); document.removeEventListener('pointerdown', onDown, true); };
  menuEl.querySelector('button')?.focus();
}

// 曲绘的设置：画什么、画风、同专辑共用，以及重画 / 去画桌。点一项就存，菜单留着，两项可以一起改。
// groups: [{ label, options: [[id, 名字]], value, pick(id) }]；toggles: [{ label, on, flip() }]
// onRedraw(note)：可选一句话重画；workId / onOpenAtelier(workId)：在画桌里打开
export function openSongArtMenu(anchor, render) {
  closeSongMenu();
  menuEl = el('div', { class: 'spm-menu spm-art-menu', role: 'menu', 'aria-label': '曲绘设置' });
  const paint = () => {
    // 一块面板、一行一组：左边小字是这一组管什么，右边一排胶囊，选中的那颗亮起来。单选组点哪颗就是哪颗，多选组各自开关。
    const { sections = [], canRedraw = false, busy = false, onRedraw = null, workId = 0, onOpenAtelier = null,
      count = 0, index = 0, onCycle = null } = render();
    const rows = [];
    for (const sec of sections) {
      const chips = sec.multi
        ? sec.items.map((it) => el('button', {
          type: 'button', role: 'menuitemcheckbox', 'aria-checked': String(Boolean(it.on)),
          onclick: async () => { await it.flip(); paint(); },
        }, it.label))
        : sec.options.map(([id, name]) => el('button', {
          type: 'button', role: 'menuitemradio', 'aria-checked': String(sec.value === id),
          onclick: async () => { if (sec.value !== id) { await sec.pick(id); paint(); } },
        }, name));
      rows.push(el('div', { class: 'spm-art-row' },
        el('div', { class: 'spm-menu-label', role: 'presentation' }, sec.label),
        el('div', { class: 'spm-art-chips', role: 'group', 'aria-label': sec.label }, ...chips)));
    }
    if (onRedraw && canRedraw) {
      const noteInput = el('input', {
        type: 'text', class: 'spm-menu-input spm-art-note',
        placeholder: '想改点什么？（可空）', 'aria-label': '重画想法', maxlength: '180',
      });
      const goRedraw = () => {
        if (busy) return;
        const note = noteInput.value.trim();
        closeSongMenu();
        void onRedraw(note);
      };
      noteInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') { e.preventDefault(); goRedraw(); }
        e.stopPropagation();
      });
      rows.push(el('div', { class: 'spm-art-actions' }, noteInput,
        el('button', { type: 'button', role: 'menuitem', disabled: busy || null, onclick: goRedraw },
          spIcon('refresh'), busy ? '正在画…' : '重画这一张')));
    }
    const links = [];
    if (onCycle && count > 1) {
      links.push(el('button', {
        type: 'button', role: 'menuitem',
        onclick: async () => { await onCycle(); paint(); },
      }, spIcon('next'), `换一张（${index + 1} / ${count}）`));
    }
    if (workId && onOpenAtelier) {
      links.push(el('button', {
        type: 'button', role: 'menuitem',
        onclick: () => { closeSongMenu(); onOpenAtelier(workId); },
      }, spIcon('edit'), '在画桌里微调'));
    }
    if (links.length) rows.push(el('div', { class: 'spm-art-links' }, ...links));
    const focused = menuEl.contains(document.activeElement) ? [...menuEl.querySelectorAll('button')].indexOf(document.activeElement) : 0;
    menuEl.replaceChildren(...rows);
    menuEl.querySelectorAll('button')[Math.max(0, focused)]?.focus();
  };
  paint();
  wireMenuRovingFocus(menuEl);
  document.body.append(menuEl);
  placeMenu(anchor);
  enter(menuEl, { from: 'pop', spring: 'snappy' });
  const onDown = (e) => {
    if (!menuEl || menuEl.contains(e.target) || anchor.contains(e.target)) return;
    if (isSpeakSummonTarget(e.target)) return; // 
    closeSongMenu();
  };
  const timer = setTimeout(() => document.addEventListener('pointerdown', onDown, true), 0);
  menuOff = () => { clearTimeout(timer); document.removeEventListener('pointerdown', onDown, true); };
}

// ---------- 右栏：歌词 / 接下来 / 助手 ----------
const TABS = [['lyrics', '歌词'], ['queue', '接下来'], ['her', '推荐']];

export function createRightPane({ onAskNijika = null, navigate = null, onChange = () => {} } = {}) {
  let tab = 'lyrics', open = false, qKey = '', hKey = '', last = null;
  const lyrics = createLyrics({ anchor: 0.36 });
  const tabsEl = el('div', { class: 'spm-tabs', role: 'tablist' });
  const tabsGlider = el('span', { class: 'spm-tab-glider is-hidden', 'aria-hidden': 'true' });
  let inlineLyrics = false;
  const pLyrics = el('div', { class: 'spm-pane spm-pane-lyrics', role: 'tabpanel' }, lyrics.root);
  const pQueue = el('div', { class: 'spm-pane', role: 'tabpanel', hidden: true });
  const pHer = el('div', { class: 'spm-pane', role: 'tabpanel', hidden: true });
  const root = el('aside', { class: 'sp-glass-card spm-right', 'aria-label': '歌词、接下来和推荐', hidden: true }, tabsEl, pLyrics, pQueue, pHer);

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

  // 接下来的歌可以拖着调顺序（放过的不能拖）
  const dragProps = (index) => ({
    draggable: 'true',
    ondragstart: (e) => { e.dataTransfer.setData('text/plain', String(index)); e.dataTransfer.effectAllowed = 'move'; e.currentTarget.classList.add('is-dragging'); },
    ondragend: (e) => e.currentTarget.classList.remove('is-dragging'),
    ondragover: (e) => { e.preventDefault(); e.dataTransfer.dropEffect = 'move'; e.currentTarget.classList.add('is-over'); },
    ondragleave: (e) => e.currentTarget.classList.remove('is-over'),
    ondrop: (e) => {
      e.preventDefault(); e.currentTarget.classList.remove('is-over');
      const from = Number(e.dataTransfer.getData('text/plain'));
      if (Number.isInteger(from) && from !== index) musicPlayer.command('move', { from, to: index });
    },
  });
  const qRow = (song, index, old = false) => el('div', {
    class: `spm-q${old ? ' is-old' : ''}`, role: 'button', tabindex: '0', title: old ? '再放一遍' : '点一下跳到这首，拖着可以调顺序',
    onclick: () => musicPlayer.jump(index),
    onkeydown: (e) => { if (e.key === 'Enter') musicPlayer.jump(index); },
    oncontextmenu: (e) => {
      e.preventDefault();
      openSongMenu({ x: e.clientX, y: e.clientY }, song, {
        navigate, onAskNijika,
        extra: old ? [] : [['close', '从队列移除', () => musicPlayer.command('remove', { index })]],
      });
    },
    ...(old ? {} : dragProps(index)),
  },
    coverImg(song, 80),
    el('span', {},
      el('strong', {}, song.title || '未知曲目'),
      el('small', {}, song.artist || ''),
      !old && song.by === 'nijika' && song.why ? el('small', { class: 'spm-w' }, song.why) : null),
    el('span', { class: 'spm-qr' },
      el('span', { class: 'spm-qd num' }, mmss(song.duration || 0)),
      old ? null : iconBtn('close', '从队列移除', async (e) => {
        e.stopPropagation();
        const rowNode = e.currentTarget?.closest?.('.spm-q');
        if (rowNode) {
          rowNode.style.pointerEvents = 'none';
          await collapse(rowNode);
        }
        musicPlayer.command('remove', { index });
      })));

  const link = (label, fn, disabled = false) => el('button', { type: 'button', class: 'spm-link', disabled: disabled || null, onclick: fn }, label);
  const qHead = (label, ...actions) => el('div', { class: 'spm-qhead' }, el('span', {}, label), el('span', {}, ...actions));

  // 队列不设上限：一次只画前 qShow 首，底下「再显示」接着画，几千首也不卡；刚听过同样支持展开全部
  const Q_PAGE = 150;
  let qShow = Q_PAGE;
  let playedShow = 5;
  function renderQueue(c) {
    const { snap, auto } = c;
    const queue = Array.isArray(snap.queue) ? snap.queue : musicPlayer.snapshot().queue;
    const allUp = queue.slice(snap.index + 1).map((s, k) => [s, snap.index + 1 + k]);
    const up = allUp.slice(0, qShow);
    const moreUp = allUp.length - up.length;
    const firstHer = up.findIndex(([s]) => s.by === 'nijika');
    const split = firstHer < 0 || up.slice(firstHer).every(([s]) => s.by === 'nijika');   // 常见情况：你排的在前，她接的在后
    const hers = up.filter(([s]) => s.by === 'nijika');
    const herCount = allUp.filter(([s]) => s.by === 'nijika').length;
    const herActions = hers.length ? [
      link('换一批', () => musicAuto.act('music.repick'), auto.busy),
      link('全撤', () => musicAuto.act('music.undo_picks'), auto.busy),
    ] : [];
    const nodes = [el('div', { class: 'spm-switch' },
      el('div', {}, el('strong', {}, '自动续播'), el('small', {}, '手动队列播完后自动顺延推荐')),
      el('button', { type: 'button', class: 'spm-tog', 'aria-pressed': String(Boolean(auto.on)), 'aria-label': '自动续播', onclick: () => musicAuto.setOn(!auto.on) }))];
    if (!snap.song) {
      nodes.push(el('p', { class: 'spm-note' }, '还没放歌。'));
    } else if (split) {
      const mine = firstHer < 0 ? up : up.slice(0, firstHer);
      const mineCount = firstHer < 0 ? allUp.length : allUp.length - herCount;
      if (mine.length) nodes.push(qHead(`手动排队 · ${mineCount}`), ...mine.map(([s, i]) => qRow(s, i)));
      if (firstHer >= 0 || !moreUp) nodes.push(qHead(`自动续播 · ${herCount}`, ...herActions));
      if (hers.length) nodes.push(...hers.map(([s, i]) => qRow(s, i)));
      else if (firstHer >= 0 || !moreUp) nodes.push(el('p', { class: 'spm-note' }, !auto.on ? '自动续播已关闭。' : auto.busy ? '正在选曲…' : '快播完时会自动续播。'));
    } else {
      nodes.push(qHead(`接下来 · ${allUp.length}`, ...herActions), ...up.map(([s, i]) => qRow(s, i)));
    }
    if (moreUp > 0) {
      nodes.push(el('div', { class: 'spm-row', style: 'margin:8px 0 4px' },
        link(`再显示 ${Math.min(Q_PAGE, moreUp)} 首（后面还有 ${moreUp} 首）`, () => { qShow += Q_PAGE; renderQueue(last); })));
    }
    const totalPlayed = Math.max(0, snap.index);
    if (totalPlayed > 0) {
      const shownCount = Math.min(totalPlayed, playedShow);
      const start = totalPlayed - shownCount;
      const played = queue.slice(start, totalPlayed).map((s, k) => [s, start + k]).reverse();
      const morePlayed = totalPlayed - shownCount;
      const playedActs = [];
      if (morePlayed > 0) playedActs.push(link(`展开全部（${totalPlayed} 首）`, () => { playedShow = totalPlayed; renderQueue(last); }));
      else if (totalPlayed > 5 && playedShow > 5) playedActs.push(link('只看最近 5 首', () => { playedShow = 5; renderQueue(last); }));
      nodes.push(qHead(`刚听过 · ${totalPlayed}`, ...playedActs), ...played.map(([s, i]) => qRow(s, i, true)));
      if (morePlayed > 0) {
        nodes.push(el('div', { class: 'spm-row', style: 'margin:6px 0 4px' },
          link(`再显示 ${Math.min(50, morePlayed)} 首（还有 ${morePlayed} 首）`, () => { playedShow += 50; renderQueue(last); })));
      }
    }
    pQueue.replaceChildren(...nodes);
  }

  function renderHer(c) {
    const s = c.song, a = c.auto;
    if (!s) { pHer.replaceChildren(el('p', { class: 'spm-note' }, '放一首歌，这里会有她关于这首歌的话。')); return; }
    const hers = s.by === 'nijika';
    pHer.replaceChildren(el('div', { class: 'spm-her' },
      el('div', { class: 'spm-who' }, spIcon('sparkles'), hers ? (s.why ? '她排这首的理由' : '这首是她接的') : '这首是你自己点的'),
      hers && s.why ? el('div', { class: 'spm-bubble' }, s.why) : null,
      a.offer?.line ? el('div', { class: 'spm-who' }, spIcon('chat'), '她刚说的') : null,
      a.offer?.line ? el('div', { class: 'spm-bubble' }, a.offer.line) : null,
      el('div', { class: 'spm-row' },
        el('button', { type: 'button', class: 'sp-chip-btn', disabled: a.thinking || null, onclick: () => musicAuto.say('about') },
          spIcon('chat'), el('span', {}, a.thinking ? '她在想…' : '说说这首')),
        onAskNijika ? chip('跟她聊这首', 'send', () => onAskNijika(songTalkContext(s))) : null,
        s.albumId ? chip('排同专辑', 'disc', () => musicAuto.act('music.queue_album')) : null,
        a.brought ? chip('不要这首', 'ban', () => musicAuto.unwant()) : null),
      el('dl', { class: 'spm-fact' },
        el('dt', {}, '歌手'), el('dd', {}, s.artist || '未知'),
        s.album ? el('dt', {}, '专辑') : null, s.album ? el('dd', {}, s.album) : null,
        s.sourceLabel ? el('dt', {}, '音源') : null, s.sourceLabel ? el('dd', {}, s.sourceLabel) : null,
        el('dt', {}, '时长'), el('dd', { class: 'num' }, mmss(c.dur || s.duration || 0))),
      navigate && s.albumId ? el('div', { class: 'spm-row' }, chip('去这张专辑', 'disc', () => navigate('album', s.albumId))) : null));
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
    const q = `${c.snap.queueVersion}|${c.snap.index}|${c.auto.on}|${c.auto.busy}`;
    if (tab === 'queue' && (force || q !== qKey)) { qKey = q; renderQueue(c); }
    const h = `${c.song?.id || ''}|${c.song?.why || ''}|${c.auto.offer?.id || ''}|${c.auto.offer?.line || ''}|${c.auto.thinking}|${c.auto.brought}`;
    if (tab === 'her' && (force || h !== hKey)) { hKey = h; renderHer(c); }
  }

  function show(id) {
    const next = inlineLyrics && id === 'lyrics' ? 'queue' : TABS.some(([t]) => t === id) ? id : 'lyrics';
    const wasHidden = root.hidden;
    tab = next;
    open = true; root.hidden = false;
    renderTabs();
    if (wasHidden) enter(root, { from: 'pop', spring: 'snappy' });
    if (last) sync(last, true);
    setTimeout(() => { if (last && open && tab === 'lyrics') lyrics.sync(last.pos, true); }, 40);   // 刚显示出来才量得到高度
    onChange();
  }
  async function close() {
    open = false;
    lyrics.pause();
    onChange();
    if (await leave(root)) root.hidden = true;
  }

  renderTabs();
  return {
    root, sync, syncProgress, show, close,
    setInlineLyrics(value) { inlineLyrics = value; if (value && open && tab === 'lyrics') close(); renderTabs(); },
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
