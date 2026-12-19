// 听歌页的 MV（2026-11-16）。
// 需求：「mv 可以youtube嵌入 我有会员 声音用你说的做法」；同日看过第一版后：「我想要一个点击后直接就是嵌入在右边的无边框视频
// 现在的很割裂 而且点进去也加载很久 我想要有个无缝体验」。所以第二版：
// - 视频就在清爽界面右边那块画上，没有框，左边缘和上下淡进画里；歌词和唱机舱留在左边不动。
// - 不切页：唱机舱的「MV」是开关，播放键、进度条、空格、左右键在 MV 开着时管 MV，歌词按比例跟着 MV 走。
// - 按需：仅在点开 MV 后连接 YouTube；连不上时允许重新打开。
// - 声音（第一版定的做法不变）：曲库的音频淡出暂停，MV 从这首歌放到的同一个比例开始、声音淡入；关掉 MV 时反过来，
//   音频从 MV 放到的比例接着放；MV 放完算这首放完，接着放下一首。两路声音不同时响：别处让音频响起来（顶栏、媒体键、换歌），MV 就收起。
// - 看了多少秒记到这首歌这一次播放上（musicPlayer.credit），播放记录照常。
// 找 MV、换一个、放不了换下一个都在服务端（hakoniwa/music_mv.py）。淡入淡出的时长、从同一比例开始放是 agent 定的。

import { el, api } from '../lib.js';
import { musicPlayer } from '../views/os-music.js';
import { chip, lyricOffset } from './music-parts.js';
import { reduced } from './motion.js';

const END_SHARE = 0.92;          // 看过这么多就当看完了：关掉 MV 时直接放下一首
// MV 的样式和参数（用户 2026-11-16：「我感觉这个mv的模式 还有参数还是要可以调的比较好 硬的窗口 也可以有」）。
// 有哪几项、范围和默认值是 agent 定的：样式（融进画里 / 窗口）、大小、边缘（淡出宽度或圆角）、位置、从哪开始放。记在这台浏览器里。
// 同日用户又说：「这个面板好像没法拖动，位置能不能自己拖 我感觉还可以加上给它缩放的功能」：
// 按住视频拖到哪就停在哪（free：左上角占这一页的百分比）；角上的手柄拖着缩放，触控板捏合（Ctrl+滚轮）也能缩放。
// 点「偏上 / 居中 / 偏下」或「恢复默认」回到贴着右边停靠。
const PREFS_KEY = 'hk.space.music.mv';
// 同日又加了三项（需求：「底下的控件也可以选择是否变化 mv也可以选择分辨率」「视频自带的字幕没法关掉」）：
// 画质（YouTube 不让网页直接指定，只能改它看到的播放器尺寸，让它自己挑到那一档）、字幕（默认关）、下面的控件（让开 / 不动）。
// 又加两项（需求：「也可以做一个收起歌词的选项 还有直接把这个mv的字幕 当做歌词来加载 这样就不怕没对齐了」）：
// 歌词（显示 / 收起）、歌词来源（MV 字幕优先 / 曲库歌词）。MV 有上传者做的字幕时，默认用它当歌词，跟着 MV 的时间走。
const DEFAULTS = { style: 'soft', size: 58, edge: 22, radius: 14, pos: 'center', start: 'follow', free: null, quality: 'max', cc: 'off', pod: 'yield',
  lyrics: 'show', lyricSrc: 'mv' };
// 画质 → 播放器在 YouTube 眼里有多宽（物理像素）。YouTube 按这个宽度挑清晰度。
const QUALITY_PX = { max: 3840, 1080: 1920, 720: 1280, 480: 854 };
const SIZE_MIN = 20, SIZE_MAX = 100;
function readPrefs() {
  try {
    const v = JSON.parse(localStorage.getItem(PREFS_KEY) || '{}');
    const num = (x, lo, hi, d) => (Number.isFinite(Number(x)) ? Math.max(lo, Math.min(hi, Number(x))) : d);
    return {
      style: v.style === 'window' ? 'window' : 'soft',
      size: num(v.size, SIZE_MIN, SIZE_MAX, DEFAULTS.size),
      edge: num(v.edge, 0, 40, DEFAULTS.edge),
      radius: num(v.radius, 0, 28, DEFAULTS.radius),
      pos: ['top', 'center', 'bottom'].includes(v.pos) ? v.pos : 'center',
      start: v.start === 'beginning' ? 'beginning' : 'follow',
      quality: Object.hasOwn(QUALITY_PX, v.quality) ? v.quality : 'max',
      cc: v.cc === 'on' ? 'on' : 'off',
      pod: v.pod === 'stay' ? 'stay' : 'yield',
      lyrics: v.lyrics === 'hide' ? 'hide' : 'show',
      lyricSrc: v.lyricSrc === 'lib' ? 'lib' : 'mv',
      free: v.free && Number.isFinite(Number(v.free.x)) && Number.isFinite(Number(v.free.y))
        ? { x: num(v.free.x, -50, 100, 0), y: num(v.free.y, -50, 100, 0) } : null,
    };
  } catch { return { ...DEFAULTS }; }
}
const FADE_MS = 380;
const YT_API_TIMEOUT_MS = 12_000;
const YT_API_TIMEOUT_MESSAGE = 'YouTube 连接超时';
const YT_PLAYER_TIMEOUT_MS = 10_000;
const YT_PLAYER_TIMEOUT_MESSAGE = 'MV 播放器连接超时';
let ytReady = null;

/** YouTube 的嵌入播放器脚本，只加载一次。 */
export function loadYouTube() {
  if (window.YT?.Player) return Promise.resolve(window.YT);
  if (ytReady) return ytReady;
  ytReady = new Promise((resolve, reject) => {
    const prev = window.onYouTubeIframeAPIReady;
    const s = document.createElement('script');
    let settled = false;
    const finish = (error) => {
      if (settled) return;
      settled = true;
      clearTimeout(timeout);
      if (window.onYouTubeIframeAPIReady === onReady) window.onYouTubeIframeAPIReady = prev;
      s.onerror = null;
      if (error) {
        s.remove();
        ytReady = null;
        reject(new Error(error));
      } else {
        try { prev?.(); } catch { /* 别人的回调出错不管 */ }
        resolve(window.YT);
      }
    };
    const onReady = () => finish(window.YT?.Player ? '' : 'YouTube 连不上');
    const timeout = setTimeout(() => finish(YT_API_TIMEOUT_MESSAGE), YT_API_TIMEOUT_MS);
    window.onYouTubeIframeAPIReady = onReady;
    s.src = 'https://www.youtube.com/iframe_api';
    s.async = true;
    s.onerror = () => finish('YouTube 连不上');
    document.head.append(s);
  });
  return ytReady;
}

const post = (path, body) => fetch(path, {
  method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
}).then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))));

/** 一段数值在 ms 毫秒里从 a 走到 b。返回 Promise，结束时 resolve。 */
function ramp(a, b, ms, set) {
  return new Promise((resolve) => {
    if (reduced() || ms <= 0) { set(b); resolve(); return; }   // 减弱动态统一走 motion.js 判断
    const t0 = performance.now();
    const step = (t) => {
      const k = Math.max(0, Math.min(1, (t - t0) / ms));      // 帧的时间戳可能比开始时还早一点
      set(a + (b - a) * k);
      if (k < 1) requestAnimationFrame(step); else resolve();
    };
    requestAnimationFrame(step);
  });
}

const MV_CACHE_CAP = 100;
function lruSet(map, key, val) {
  map.delete(key);
  map.set(key, val);
  while (map.size > MV_CACHE_CAP) map.delete(map.keys().next().value);
}
function lruAdd(set, key) {
  set.delete(key);
  set.add(key);
  while (set.size > MV_CACHE_CAP) set.delete(set.values().next().value);
}

export function createMv({ onOpenChange = () => {}, onAvailable = () => {}, onTick = () => {} } = {}) {
  const cache = new Map();         // 歌曲编号 → 服务端回的 {video, candidates}（LRU 上限 100）
  let songId = '', info = null, open = false, handing = false;     // handing：自己正在把音频淡出、暂停，这段时间音频还在响不算别处放起来
  let player = null, ready = false, cuedId = '', creating = null, playerGen = 0, openGen = 0;
  let cancelPlayerStart = null;
  let watched = 0, lastT = 0, tick = 0, msgTimer = 0, seekTimer = 0;
  let prefs = readPrefs();

  const openChip = chip('MV', 'video', () => (open ? hide() : show()), 'spm-mv-chip');
  openChip.hidden = true;
  openChip.title = '在右边放这首的 MV（声音换成 MV 的）';
  const msg = el('span', { class: 'spm-mv-msg', 'aria-live': 'polite' });
  const slot = el('span', { class: 'spm-mv-slot' }, openChip, msg);
  const say = (text) => { msg.textContent = text; clearTimeout(msgTimer); msgTimer = setTimeout(() => { msg.textContent = ''; }, 6000); };

  const listNode = el('div', { class: 'spm-mv-list', role: 'menu', hidden: true });
  const swapChip = chip('换一个', 'refresh', () => { tuneNode.hidden = true; toggleList(); }, 'spm-mv-swapbtn');
  const tuneNode = el('div', { class: 'spm-mv-list spm-mv-tune', role: 'dialog', 'aria-label': '调整 MV', hidden: true });
  const tuneChip = chip('调整', 'settings', () => { listNode.hidden = true; tuneNode.hidden = !tuneNode.hidden; if (!tuneNode.hidden) paintTune(); }, 'spm-mv-tunebtn');
  const host = el('div', { class: 'spm-mv-player' });
  const layer = el('section', { class: 'spm-mv', 'aria-label': 'MV', 'aria-hidden': 'true' },
    el('div', { class: 'spm-mv-frame', onclick: (e) => { if (dragged) { dragged = false; return; } if (open && !e.target.closest('.spm-mv-swap, .spm-mv-grip')) toggle(); } },
      host,
      el('div', { class: 'spm-mv-grip', 'data-corner': 'bl', title: '拖着缩放', 'aria-hidden': 'true' }),
      el('div', { class: 'spm-mv-grip', 'data-corner': 'br', title: '拖着缩放', 'aria-hidden': 'true' }),
      el('div', { class: 'spm-mv-swap' }, tuneChip, swapChip, listNode, tuneNode)));
  const frame = layer.querySelector('.spm-mv-frame');
  let dragged = false;

  // ---------- 样式和参数：改了马上生效，记在这台浏览器里 ----------
  function applyPrefs() {
    layer.dataset.style = prefs.style;
    layer.dataset.pos = prefs.pos;
    layer.toggleAttribute('data-free', Boolean(prefs.free));
    layer.parentElement?.toggleAttribute('data-mv-free', Boolean(prefs.free));      // 拖走了：左边的歌词和唱机舱不用再让位
    layer.parentElement?.setAttribute('data-mv-pod', prefs.pod);                     // 下面的控件：让开 / 不动
    layer.parentElement?.setAttribute('data-mv-lyrics', prefs.lyrics);               // 歌词：显示 / 收起
    captions();
    if (prefs.free) { layer.style.setProperty('--mv-x', String(prefs.free.x)); layer.style.setProperty('--mv-y', String(prefs.free.y)); }
    const target = layer.parentElement || layer;            // 歌词那一栏也要按视频的宽度让开，所以变量放在听歌页的根上
    target.style.setProperty('--mv-w', String(prefs.size));
    target.style.setProperty('--mv-edge', String(prefs.edge));
    target.style.setProperty('--mv-radius', String(prefs.radius));
    requestAnimationFrame(fit);
  }
  function setPref(k, v) {
    prefs = { ...prefs, [k]: v };
    try { localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); } catch { /* 存不了就只管这一次 */ }
    applyPrefs();
    paintTune();
  }
  const seg = (k, options) => el('div', { class: 'spm-mv-seg', role: 'radiogroup' },
    ...options.map(([v, label]) => el('button', { type: 'button', role: 'radio', 'data-k': k, 'data-v': v,
      onclick: () => { if (k === 'pos') prefs = { ...prefs, free: null }; setPref(k, v); } }, label)));      // 点位置：回到贴边停靠
  const slider = (k, lo, hi) => el('input', { type: 'range', class: 'spm-range', min: String(lo), max: String(hi), step: '1', 'data-k': k,
    oninput: (e) => setPref(k, Number(e.target.value)) });
  const edgeLabel = el('span', {}, '');
  const qualityNow = el('small', { class: 'spm-mv-qnow' }, '');
  const subsNow = el('small', { class: 'spm-mv-qnow' }, '');
  // ---------- MV 的字幕当歌词 ----------
  const subsCache = new Map();          // 视频编号 → 服务端回的 {lang, sub_lang, lines}
  const subsAsked = new Set();
  const LANG_NAMES = { ja: '日文', ko: '韩文', en: '英文', zh: '中文' };
  async function loadSubs(vid) {
    if (!vid || subsCache.has(vid)) return subsCache.get(vid);
    const r = await api(`/api/music/mv-subs/${encodeURIComponent(vid)}?song=${encodeURIComponent(songId)}`).catch(() => null);
    if (r && !r.error) lruSet(subsCache, vid, r);
    if (cuedId === vid) { paintSubs(); onTick(); }
    return r;
  }
  function paintSubs() {
    const r = subsCache.get(cuedId);
    const name = (l) => LANG_NAMES[String(l || '').split('-')[0]] || l;
    subsNow.textContent = !r ? '' : r.lines?.length ? `这支 MV 有${name(r.lang)}字幕${r.sub_lang ? `和${name(r.sub_lang)}译文` : ''}` : '这支 MV 没有上传者做的字幕，用曲库歌词';
  }
  /** MV 开着、选了「MV 字幕优先」、这支视频有字幕时：给歌词区的那一套歌词；否则 null（照常用曲库的）。 */
  function lyricsOverride() {
    const r = subsCache.get(cuedId);
    if (open && !r && cuedId && !subsAsked.has(cuedId)) { lruAdd(subsAsked, cuedId); loadSubs(cuedId); }      // 换了一支 MV：去取它的字幕
    if (!open) return null;
    const seek = (sec) => { try { player.seekTo(sec, true); } catch { /* 没建好 */ } onTick(); };
    if (prefs.lyricSrc === 'mv' && r?.lines?.length) return { key: `mv:${cuedId}`, data: { synced: true, lines: r.lines, note: '' }, seek };
    // 用曲库歌词：时间一比一跟 MV，差的用「校准」调，每支 MV 记一份
    return { key: `mvlib:${cuedId}`, data: null, lib: true, offsetKey: `mv:${cuedId}`, seek };
  }
  const QUALITY_NAMES = { hd2160: '2160p', hd1440: '1440p', hd1080: '1080p', hd720: '720p', large: '480p', medium: '360p', small: '240p', tiny: '144p' };
  function paintQuality() {
    let q = '';
    try { q = player?.getPlaybackQuality?.() || ''; } catch { /* 没建好 */ }
    qualityNow.textContent = q && q !== 'unknown' ? `YouTube 现在给的是 ${QUALITY_NAMES[q] || q}` : '';
  }
  /** 视频自带的字幕：关着时把 YouTube 的字幕模块卸掉（它按账号的偏好自动打开）。 */
  function captions() {
    if (!player || !ready) return;
    try { if (prefs.cc === 'off') { player.unloadModule('captions'); player.unloadModule('cc'); } else { player.loadModule('captions'); } } catch { /* 播放器出错由 onError 接 */ }
  }
  const edgeSoft = slider('edge', 0, 40), edgeHard = slider('radius', 0, 28);
  tuneNode.append(
    el('div', { class: 'spm-mv-row' }, el('span', {}, '样式'), seg('style', [['soft', '融进画里'], ['window', '窗口']])),
    el('div', { class: 'spm-mv-row' }, el('span', {}, '大小'), slider('size', SIZE_MIN, SIZE_MAX)),
    el('div', { class: 'spm-mv-row' }, edgeLabel, edgeSoft, edgeHard),
    el('div', { class: 'spm-mv-row' }, el('span', {}, '位置'), seg('pos', [['top', '偏上'], ['center', '居中'], ['bottom', '偏下']])),
    el('div', { class: 'spm-mv-row' }, el('span', {}, '开始'), seg('start', [['follow', '接着歌'], ['beginning', '从头']])),
    el('div', { class: 'spm-mv-row' }, el('span', {}, '画质'), seg('quality', [['max', '最高'], ['1080', '1080p'], ['720', '720p'], ['480', '480p']])),
    el('div', { class: 'spm-mv-row spm-mv-row-note' }, el('span', {}, ''), qualityNow),
    el('div', { class: 'spm-mv-row' }, el('span', {}, '字幕'), seg('cc', [['off', '关'], ['on', '开']])),
    el('div', { class: 'spm-mv-row' }, el('span', {}, '下面的控件'), seg('pod', [['yield', '让开'], ['stay', '不动']])),
    el('div', { class: 'spm-mv-row' }, el('span', {}, '歌词'), seg('lyrics', [['show', '显示'], ['hide', '收起']])),
    el('div', { class: 'spm-mv-row' }, el('span', {}, '歌词来源'), seg('lyricSrc', [['mv', 'MV 字幕优先'], ['lib', '曲库歌词']])),
    el('div', { class: 'spm-mv-row spm-mv-row-note' }, el('span', {}, ''), subsNow),
    el('button', { type: 'button', class: 'spm-mv-none', onclick: () => { prefs = { ...DEFAULTS }; setPref('style', DEFAULTS.style); } }, el('span', {}, '恢复默认')),
  );
  function paintTune() {
    for (const b of tuneNode.querySelectorAll('button[data-k]')) {
      const on = String(prefs[b.dataset.k]) === b.dataset.v && !(b.dataset.k === 'pos' && prefs.free);     // 拖过就不算哪一档
      b.classList.toggle('is-on', on); b.setAttribute('aria-checked', String(on));
    }
    for (const r of tuneNode.querySelectorAll('input[data-k]')) if (document.activeElement !== r) r.value = String(prefs[r.dataset.k]);
    const soft = prefs.style === 'soft';
    paintQuality();
    paintSubs();
    edgeLabel.textContent = soft ? '边缘淡出' : '圆角';
    edgeSoft.hidden = !soft; edgeHard.hidden = soft;
  }

  // ---------- 拖动、缩放 ----------
  const rootBox = () => (layer.offsetParent || layer.parentElement)?.getBoundingClientRect?.();
  /** 拖动或缩放的过程中只改样式变量，松手才存。 */
  function place(x, y, size) {
    // 不让视频跑出窗口：左右、下边不出窗口，上边不压住顶栏（56px）
    const root = rootBox();
    if (root) {
      const w = (size / 100) * root.width, h = w * 9 / 16;
      const left = Math.max(-root.left, Math.min(innerWidth - root.left - w, (x / 100) * root.width));
      const top = Math.max(56 - root.top, Math.min(innerHeight - root.top - h, (y / 100) * root.height));
      x = (left / root.width) * 100; y = (top / root.height) * 100;
    }
    prefs = { ...prefs, free: { x, y }, size };
    layer.setAttribute('data-free', '');
    layer.parentElement?.setAttribute('data-mv-free', '');
    layer.style.setProperty('--mv-x', String(x));
    layer.style.setProperty('--mv-y', String(y));
    (layer.parentElement || layer).style.setProperty('--mv-w', String(size));
  }
  function save() {
    try { localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); } catch { /* 存不了就只管这一次 */ }
    paintTune(); fit();
  }
  const pct = (v, total) => (v / total) * 100;
  const clampSize = (w, root) => Math.max(SIZE_MIN, Math.min(SIZE_MAX, pct(w, root.width)));

  let drag = null;
  frame.addEventListener('pointerdown', (e) => {
    if (!open || e.button !== 0 || e.target.closest('.spm-mv-swap')) return;
    const root = rootBox(); if (!root) return;
    const grip = e.target.closest('.spm-mv-grip');
    drag = { id: e.pointerId, x0: e.clientX, y0: e.clientY, rect: frame.getBoundingClientRect(), root, corner: grip?.dataset.corner || '', moved: false };
    frame.setPointerCapture(e.pointerId);
    if (grip) e.preventDefault();
  });
  frame.addEventListener('pointermove', (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const dx = e.clientX - drag.x0, dy = e.clientY - drag.y0;
    if (!drag.moved && Math.hypot(dx, dy) < 5) return;
    drag.moved = true;
    layer.classList.add('is-dragging');
    const { rect, root } = drag;
    if (!drag.corner) {                                    // 拖整个视频
      place(pct(rect.left + dx - root.left, root.width), pct(rect.top + dy - root.top, root.height), pct(rect.width, root.width));
      return;
    }
    const w = (clampSize(drag.corner === 'br' ? rect.width + dx : rect.width - dx, root) / 100) * root.width;   // 拖角缩放，16:9 跟着走
    const left = drag.corner === 'br' ? rect.left : rect.right - w;     // 拖左下角：右边不动；拖右下角：左边不动
    place(pct(left - root.left, root.width), pct(rect.top - root.top, root.height), pct(w, root.width));
  });
  const endDrag = (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    if (drag.moved) { dragged = true; save(); setTimeout(() => { dragged = false; }, 0); }
    layer.classList.remove('is-dragging');
    drag = null;
  };
  frame.addEventListener('pointerup', endDrag);
  frame.addEventListener('pointercancel', endDrag);
  // 触控板捏合（浏览器给的是带 Ctrl 的滚轮）：以手指所在的点为中心缩放
  let wheelSave = 0;
  frame.addEventListener('wheel', (e) => {
    if (!open || !e.ctrlKey) return;
    e.preventDefault();
    const root = rootBox(); if (!root) return;
    const rect = frame.getBoundingClientRect();
    const w = (clampSize(rect.width * Math.exp(-e.deltaY * 0.01), root) / 100) * root.width, k = w / rect.width;
    const left = e.clientX - (e.clientX - rect.left) * k, top = e.clientY - (e.clientY - rect.top) * k;
    place(pct(left - root.left, root.width), pct(top - root.top, root.height), pct(w, root.width));
    clearTimeout(wheelSave); wheelSave = setTimeout(save, 250);
  }, { passive: false });

  /** 视频要贴到窗口右边：量一下这一页离窗口右边还有多远（外壳有留白）。 */
  function fit() {
    if (!open && !player) return;
    const box = layer.offsetParent?.getBoundingClientRect?.();
    if (box) layer.style.setProperty('--spm-mv-bleed', `${Math.max(0, Math.round(innerWidth - box.right))}px`);
    // 播放器在页面上按「画质」对应的宽度摆着，再缩到这块画面的宽（见 space-music.css 画质那段）
    const pw = Math.round(QUALITY_PX[prefs.quality] / (devicePixelRatio || 1));
    host.style.setProperty('--spm-mv-pw', `${pw}px`);
    const w = host.getBoundingClientRect().width;
    if (w > 0) host.style.setProperty('--spm-mv-s', String(w / pw));
  }
  window.addEventListener('resize', fit);
  let ro = null;
  try { ro = new ResizeObserver(() => fit()); ro.observe(host); } catch { /* 老浏览器：靠 resize */ }

  function paintChip() {
    openChip.hidden = !info?.video;
    openChip.classList.toggle('is-active', open);
    openChip.setAttribute('aria-pressed', String(open));
    onAvailable(Boolean(info?.video));
  }

  async function lookup(id) {
    if (cache.has(id)) return cache.get(id);
    const r = await api(`/api/music/mv/${encodeURIComponent(id)}`).catch(() => null);
    if (r && (r.available || r.video)) lruSet(cache, id, r);       // 入库服务连不上时不记，下次再问
    return r;
  }

  // ---------- 播放器：彻底懒加载，仅在用户真正点开 MV 时按需加载 YouTube API 与创建 iframe，关闭时销毁回收 ----------
  function destroyPlayer() {
    playerGen++;
    cancelPlayerStart?.();
    clearInterval(tick); tick = 0;
    clearTimeout(seekTimer); seekTimer = 0;
    const p = player;
    player = null;
    ready = false;
    cuedId = '';
    creating = null;
    try { p?.pauseVideo?.(); } catch { /* ignore */ }
    try { p?.destroy?.(); } catch { /* 已经没了 */ }
    host.replaceChildren();
  }

  function ensurePlayer(videoId) {
    if (creating) return creating;
    if (player && ready) return Promise.resolve(player);
    const gen = ++playerGen;
    const pending = loadYouTube().then((YT) => new Promise((resolve, reject) => {
      if (gen !== playerGen || !open) { reject(new Error('cancelled')); return; }
      const node = el('div');
      host.replaceChildren(node);
      fit();
      cuedId = videoId;
      let inst, settled = false;
      const finish = (err = null) => {
        if (settled) return false;
        settled = true;
        clearTimeout(timer);
        if (cancelPlayerStart === cancel) cancelPlayerStart = null;
        if (err) reject(err); else resolve(inst);
        return true;
      };
      const cancel = () => finish(new Error('cancelled'));
      const timer = setTimeout(() => {
        if (finish(new Error(YT_PLAYER_TIMEOUT_MESSAGE)) && gen === playerGen) destroyPlayer();
      }, YT_PLAYER_TIMEOUT_MS);
      cancelPlayerStart = cancel;
      try {
        inst = new YT.Player(node, {
          videoId,
          width: '100%', height: '100%',
          playerVars: { autoplay: 1, vq: 'hd2160', controls: 0, disablekb: 1, fs: 0, iv_load_policy: 3, playsinline: 1, rel: 0, modestbranding: 1, origin: location.origin },
          events: {
            onReady: () => queueMicrotask(() => {
              if (gen !== playerGen || !open) { cancel(); return; }
              if (finish()) ready = true;
            }),
            onStateChange: (e) => {
              if (gen !== playerGen) return;
              if (e.data === 0 && open) finished();
              if (e.data === 1) { captions(); setTimeout(paintQuality, 1500); }
              onTick();
            },
            onPlaybackQualityChange: () => { if (gen === playerGen) paintQuality(); },
            onError: (e) => { if (gen === playerGen) broken(cuedId, e.data); },
          },
        });
        player = inst;
      } catch (err) {
        finish(err);
      }
    })).finally(() => { if (creating === pending) creating = null; });
    creating = pending;
    return pending;
  }

  /** 换歌了：MV 开着就收起并销毁播放器，再去轻量查这首有没有 MV（仅用于亮起 MV 按钮，不建 iframe）。 */
  function setSong(song) {
    const id = song?.id || '';
    if (id === songId) return;
    if (open) hide({ resume: false });
    else if (player) destroyPlayer();
    songId = id; info = cache.get(id) || null;
    paintChip();
    if (info || !id) return;
    lookup(id).then((r) => { if (songId === id) { info = r; paintChip(); } });
  }

  const now = () => { try { return player.getCurrentTime() || 0; } catch { return 0; } };
  const length = () => { try { return player.getDuration() || 0; } catch { return 0; } };
  const playing = () => { try { return player.getPlayerState() === 1; } catch { return false; } };

  function measure() {
    if (!player || !ready) return;
    const t = now(), d = t - lastT; lastT = t;
    if (playing() && d > 0 && d < 3) watched += d;
  }

  function share() { const d = length(); return d > 0 ? Math.min(1, now() / d) : 0; }

  /** 这首歌有多长：浏览器报的时长和曲库里差超容差（max(2s, 2%)，与播放内核统一）时用曲库的。 */
  function songLength() {
    const lib = Number(musicPlayer.current()?.duration) || 0, got = musicPlayer.duration();
    if (lib > 0 && got > 0 && Math.abs(got - lib) > Math.max(2, lib * 0.02)) return lib;
    return got > 0 ? got : lib;
  }

  /** 唱机舱要显示的：MV 开着时，进度条就是 MV 自己的时间和时长（需求：「进入mv了 这个进度条就可以变成mv的时长了」）。
   *  歌词一律跟 MV 的时间一比一走，不按长度缩放；曲库歌词差的那一点由歌词组件按这支 MV 的校准值补。 */
  function state() {
    const t = now(), d = length();
    return { playing: playing(), pos: t, dur: d || songLength(), lyricPos: t };
  }
  /** 这支 MV 的校准（秒）：歌的时间 = MV 的时间 + 它。开 MV 时从哪开始、关 MV 时歌接着放到哪，都按它换算，不按长度缩放。 */
  const mvShift = (vid = cuedId) => lyricOffset(`mv:${vid}`) / 1000;

  async function show() {
    if (!info?.video || open || !musicPlayer.has()) return;
    // MV 起来：先收起说话栏，别压在视频上（ref）
    try { window.dispatchEvent(new CustomEvent('hakoniwa:dismiss-speak-bar')); } catch { /* ignore */ }
    open = true;
    const opening = ++openGen;
    watched = 0; lastT = 0;
    msg.textContent = '';
    const vid = info.video.id;
    const audio = musicPlayer.audio;
    const snap = musicPlayer.meta();
    const startAt = snap.position > 5 ? Math.max(0, snap.position - mvShift(vid)) : 0;     // 接着歌：MV 从同一时刻开始（减去这支 MV 的校准）
    lastPos = snap.position;
    loadSubs(info.video.id);
    const vol = snap.volume ?? 1;
    applyPrefs();
    fit();
    layer.classList.add('is-on');
    layer.setAttribute('aria-hidden', 'false');
    paintChip();
    onOpenChange(true);
    // 曲库的音频淡出，然后暂停（音量还原，暂停着不出声）
    handing = true;
    const fadeOut = (snap.status === 'playing'
      ? ramp(vol, 0, FADE_MS, (v) => { audio.volume = Math.max(0, Math.min(1, v)); }).then(() => musicPlayer.command('pause')).then(() => { audio.volume = vol; })
      : musicPlayer.command('pause')).finally(() => { handing = false; });
    let p;
    try { p = await ensurePlayer(vid); } catch (err) {
      await fadeOut;
      if (opening === openGen && err?.message !== 'cancelled') {
        hide({ resume: snap.status === 'playing', watchedOnly: true });
        const timeout = [YT_API_TIMEOUT_MESSAGE, YT_PLAYER_TIMEOUT_MESSAGE].includes(err?.message);
        say(timeout ? err.message : 'YouTube 连不上');
      }
      return;
    }
    if (opening !== openGen) return;
    try {
      p.setVolume(0);
      if (cuedId !== vid) { cuedId = vid; p.loadVideoById(vid); } else p.playVideo();
      if (prefs.start === 'follow' && startAt > 2) {          // 从这首歌放到的同一时刻开始（参数里可改成从头）
        let tries = 0;
        const seekWhenReady = () => {
          if (!open || !player) return;
          const d = length();
          if (d > 0) { if (startAt < d * 0.9) p.seekTo(startAt, true); }
          else if (++tries < 40) seekTimer = setTimeout(seekWhenReady, 120);
        };
        seekWhenReady();
      }
    } catch { /* 播放器出错由 onError 接 */ }
    await fadeOut;
    if (opening !== openGen) return;
    ramp(0, Math.round(vol * 100), FADE_MS, (v) => { try { p.setVolume(v); } catch { /* 已经关了 */ } });
    clearInterval(tick);
    tick = setInterval(() => { measure(); onTick(); }, 250);
  }

  function close() {
    openGen++;
    open = false;
    listNode.hidden = true;
    tuneNode.hidden = true;
    layer.classList.remove('is-on');
    layer.setAttribute('aria-hidden', 'true');
    paintChip();
    onOpenChange(false);
  }

  /** 关掉 MV。resume：音频从 MV 放到的比例接着放（看到最后就放下一首）；false 时只把看了的秒数记上，音频不动。 */
  function hide({ resume = true, watchedOnly = false } = {}) {
    if (!open) return;
    measure();
    const secs = watched, part = watchedOnly ? 0 : share(), mvAt = watchedOnly ? 0 : now();
    const p = player;
    let from = 100;
    try { from = p?.getVolume?.() ?? 100; } catch { /* 没建好 */ }
    clearInterval(tick); tick = 0;
    clearTimeout(seekTimer); seekTimer = 0;
    close();
    ramp(from, 0, FADE_MS, (v) => { try { p?.setVolume(v); } catch { /* 已经没了 */ } }).then(() => { if (!open) destroyPlayer(); });
    if (secs > 0) musicPlayer.credit(secs, part >= END_SHARE);
    if (!resume) return;
    if (part >= END_SHARE) { musicPlayer.command('next', {}, { by: 'auto' }); return; }
    const dur = songLength(), at = mvAt + mvShift();      // 歌接着放到 MV 的同一时刻（加上这支 MV 的校准），不按长度缩放
    if (mvAt > 0 && dur > 0) musicPlayer.command('seek', { seconds: Math.max(0, Math.min(dur - 2, at)) });
    const audio = musicPlayer.audio, vol = musicPlayer.meta().volume ?? 1;
    audio.volume = 0;
    musicPlayer.command('resume');
    ramp(0, vol, FADE_MS, (v) => { audio.volume = Math.max(0, Math.min(1, v)); });
  }

  /** 看完了：这一次播放记成放完，接着放下一首。 */
  function finished() {
    measure();
    const secs = watched;
    close();
    destroyPlayer();
    musicPlayer.credit(secs, true);
    musicPlayer.command('next', {}, { by: 'auto' });
  }

  /** 视频放不了（不让嵌入、被删、地址不对）：告诉服务端，换下一个；没有了就收起。 */
  async function broken(videoId, code) {
    if (!songId || !videoId) return;
    const r = await post(`/api/music/mv/${encodeURIComponent(songId)}`, { broken: videoId }).catch(() => null);
    if (r) { info = { ...info, ...r }; lruSet(cache, songId, info); }
    if (r?.video) {
      cuedId = r.video.id;
      try { if (open && player) player.loadVideoById(r.video.id); } catch { /* 下次再说 */ }
      if (open) say('上一个放不了，换了一个');
      return;
    }
    if (open) { hide({ resume: true, watchedOnly: true }); say(`这首的 MV 在 YouTube 上放不了（${code}）`); }
    paintChip();
  }

  /** 「重新找」：让服务端现在按最新的规则再搜一次。 */
  async function research() {
    listNode.hidden = true;
    say('在重新找…');
    // 不用通用 post：失败时要读 detail，不能把 409 说成「没找到 MV」
    let r = null;
    try {
      const res = await fetch(`/api/music/mv/${encodeURIComponent(songId)}`, {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ research: true }),
      });
      r = await res.json().catch(() => ({}));
      if (!res.ok) {
        say(String(r.detail || r.error || '没找成，入库服务可能没连上').slice(0, 80));
        return;
      }
    } catch {
      say('没找成，入库服务可能没连上');
      return;
    }
    if (r.error) { say(String(r.error).slice(0, 80)); return; }
    info = { ...info, ...r }; lruSet(cache, songId, info);
    say(r.video ? `找到 ${(r.candidates || []).length} 个` : '没找到 MV');
    if (r.video && r.video.id !== cuedId && open && player) { cuedId = r.video.id; try { player.loadVideoById(r.video.id); } catch { /* 下次再说 */ } }
    if (!r.video && open) hide();
    paintChip();
  }

  function toggleList() {
    if (!listNode.hidden) { listNode.hidden = true; return; }
    const cur = info?.video?.id;
    const pick = (vid) => async () => {
      listNode.hidden = true;
      const r = await post(`/api/music/mv/${encodeURIComponent(songId)}`, { video_id: vid }).catch(() => null);
      if (!r) { say('没换成'); return; }
      info = { ...info, ...r }; lruSet(cache, songId, info);
      if (r.video) { cuedId = r.video.id; try { if (open && player) player.loadVideoById(r.video.id); } catch { /* 播放器出错由 onError 接 */ } }
      else { hide(); paintChip(); }
    };
    listNode.replaceChildren(
      ...(info?.candidates || []).map((c) => el('button', {
        type: 'button', role: 'menuitemradio', 'aria-checked': String(c.id === cur), class: c.id === cur ? 'is-on' : '', onclick: pick(c.id),
      }, el('span', {}, c.title), el('small', { class: 'num' }, c.duration ? `${Math.floor(c.duration / 60)}:${String(c.duration % 60).padStart(2, '0')}` : ''))),
      el('button', { type: 'button', role: 'menuitem', class: 'spm-mv-none', onclick: research }, el('span', {}, '重新找')),
      el('button', { type: 'button', role: 'menuitem', class: 'spm-mv-none', onclick: pick(null) }, el('span', {}, '这首没有 MV')),
    );
    listNode.hidden = false;
  }

  // 别处让音频放起来了、或换歌了：MV 收起来，两路声音不同时响
  // MV 开着时音频是停着的，它的位置只会因为「跳转」而变：点歌词、拖唱机舱的进度条、键盘。跳了就按同样的比例让 MV 跟着跳
  // （用户 2026-11-16：「然后点歌词也没法跳转了」）。
  let lastPos = -1;
  const onMusic = () => {
    const snap = musicPlayer.meta();
    if (!open || handing) { lastPos = snap.position; return; }
    if (snap.song?.id !== songId) hide({ resume: false });
    else if (snap.status === 'playing' || snap.status === 'loading') hide({ resume: false });
    else {
      const len = songLength();
      if (lastPos >= 0 && Math.abs(snap.position - lastPos) > 1.5 && len > 0) seekShare(snap.position / len);
      lastPos = snap.position;
    }
  };
  window.addEventListener('nijika-music-change', onMusic);

  /** MV 开着时唱机舱、键盘的操作改管 MV。 */
  function toggle() { if (!player || !ready) return; try { if (playing()) player.pauseVideo(); else player.playVideo(); } catch { /* 播放器出错由 onError 接 */ } onTick(); }
  function seekShare(k) { const d = length(); if (d > 0) { try { player.seekTo(Math.max(0, Math.min(1, k)) * d, true); } catch { /* 同上 */ } } onTick(); }
  function nudge(sec) { try { player.seekTo(Math.max(0, now() + sec), true); } catch { /* 同上 */ } onTick(); }

  function key(e, action) {
    if (!open || !player || !ready) return false;
    if (action === 'toggle') toggle();
    else if (action === 'fwd') nudge(5);
    else if (action === 'back') nudge(-5);
    else return false;
    e.preventDefault();
    return true;
  }

  // 彻底懒加载：初始化绝不注入 youtube.com/iframe_api，用户点开 MV 时才加载
  queueMicrotask(applyPrefs);         // 挂进听歌页以后再套参数（要找到根节点）

  return {
    chip: slot,
    layer,
    setSong,
    show,
    hide,
    key,
    toggle,
    seekShare,
    state,
    isOpen: () => open,
    lyricsOverride,
    has: () => Boolean(info?.video),
    dispose() {
      if (open) hide({ resume: false });
      clearTimeout(msgTimer); msgTimer = 0;
      clearTimeout(wheelSave); wheelSave = 0;
      ro?.disconnect(); ro = null;
      window.removeEventListener('nijika-music-change', onMusic);
      window.removeEventListener('resize', fit);
      destroyPlayer();
    },
  };
}
