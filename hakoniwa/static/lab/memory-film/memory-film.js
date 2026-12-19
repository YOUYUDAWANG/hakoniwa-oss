import { getResolvedSpaceAppearance, toggleSpaceAppearance } from '../../space/space-appearance.js';
import { createDemoReel } from './demo-reel.js';
import { findListeningEcho } from './listening-echo.js';

const $ = (id) => document.getElementById(id);

const QUOTE_SOURCE_LABELS = {
  journal: '日记',
  words: '当日原话',
  song_note: '单曲笔记',
};

const MISSING_LABELS = {
  music: '音乐',
  places: '地点',
  photos: '照片',
  quotes: '原话',
};

const SEASON_BY_MONTH = {
  1: '隆冬', 2: '晚冬', 3: '初春', 4: '仲春', 5: '晚春', 6: '初夏',
  7: '盛夏', 8: '夏末', 9: '初秋', 10: '仲秋', 11: '晚秋', 12: '初冬',
};

const ICON_PLAY = '<svg class="mf-ico" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><path d="M6.5 4.8a.9.9 0 0 1 1.35-.78l8.1 4.95a.9.9 0 0 1 0 1.54l-8.1 4.95a.9.9 0 0 1-1.35-.78V4.8Z"/></svg>';
const ICON_PAUSE = '<svg class="mf-ico" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true"><rect x="5.5" y="4.5" width="3" height="11" rx="1"/><rect x="11.5" y="4.5" width="3" height="11" rx="1"/></svg>';
const ICON_SUN = '<circle cx="10" cy="10" r="3.6" stroke="currentColor" stroke-width="1.5"/><path d="M10 2.6v1.8M10 15.6v1.8M2.6 10h1.8M15.6 10h1.8M4.8 4.8l1.3 1.3M13.9 13.9l1.3 1.3M15.2 4.8l-1.3 1.3M6.1 13.9l-1.3 1.3" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>';
const ICON_MOON = '<path d="M15.4 12.6A5.9 5.9 0 0 1 7.4 4.6a6 6 0 1 0 8 8Z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>';

const state = {
  reel: null,
  isDemo: true,
  mode: 'night', // 'night' | 'song' | 'place'
  posture: 'film', // 'film' | 'table'
  nightIndex: 0,
  songKey: '',
  placeName: '',
  bgSlot: 0,
  currentBgUrl: '',
  audioIntent: 0,
  playingKey: '',
  playingTitle: '',
  playingUrl: '',
  liveTimer: 0,
  pendingAnchor: null,
  realAccess: 'unknown',
};

const dom = {
  bgLayers: [$('bg-layer-a'), $('bg-layer-b')],
  modeIndicator: $('mode-indicator'),
  modeTabs: [...document.querySelectorAll('.mf-mode-tab')],
  btnPosture: $('btn-posture'),
  postureLabel: $('posture-label'),
  btnAppearance: $('btn-appearance'),
  icoAppearance: $('ico-appearance'),
  sourceDot: $('source-dot'),
  sourceLabel: $('source-label'),
  btnShowDemo: $('btn-show-demo'),
  login: $('memory-login'),
  btnReloadReal: $('btn-reload-real'),
  btnToggleDemo: $('btn-toggle-demo'),
  liveMsg: $('live-msg'),
  audioPill: $('audio-pill'),
  audioPillToggle: $('audio-pill-toggle'),
  audioPillTitle: $('audio-pill-title'),
  audioPillFill: $('audio-pill-fill'),
  stage: $('stage'),
  viewNight: $('view-night'),
  viewSong: $('view-song'),
  viewPlace: $('view-place'),
  viewTable: $('view-table'),
  filmstrip: $('filmstrip'),
  btnPrev: $('btn-prev'),
  btnNext: $('btn-next'),
  btnDrawNight: $('btn-draw-night'),
  drawNightStatus: $('draw-night-status'),
  sprockets: $('sprockets'),
  stripTip: $('strip-tip'),
  stripCounter: $('strip-counter'),
  audio: $('audio'),
};

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') node.className = v;
    else if (k === 'text') node.textContent = String(v);
    else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2), v);
    else if (k === 'dataset' && typeof v === 'object') {
      for (const [dk, dv] of Object.entries(v)) {
        if (dv !== undefined && dv !== null) node.dataset[dk] = String(dv);
      }
    } else if (v === true) node.setAttribute(k, '');
    else node.setAttribute(k, String(v));
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(typeof child === 'string' || typeof child === 'number' ? document.createTextNode(String(child)) : child);
  }
  return node;
}

function parseDateParts(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || ''));
  if (!m) return { year: '', month: '', day: '', monthNum: 0, short: String(iso || ''), season: '' };
  const monthNum = Number(m[2]);
  return {
    year: m[1],
    month: m[2],
    day: m[3],
    monthNum,
    short: `${m[2]}.${m[3]}`,
    season: `${monthNum} 月 · ${SEASON_BY_MONTH[monthNum] || ''}`,
  };
}

function formatTimeSpan(firstAt, lastAt) {
  if (firstAt && lastAt && firstAt !== lastAt) return `${firstAt}–${lastAt}`;
  return firstAt || lastAt || '';
}

function showLiveMessage(text, durationMs = 4200) {
  window.clearTimeout(state.liveTimer);
  dom.liveMsg.textContent = text || '';
  if (text && durationMs > 0) {
    state.liveTimer = window.setTimeout(() => {
      if (dom.liveMsg.textContent === text) dom.liveMsg.textContent = '';
    }, durationMs);
  }
}

function syncUrl() {
  if (!state.reel?.nights?.length) return;
  const params = new URLSearchParams();
  if (new URLSearchParams(location.search).get('from') === 'ramble') params.set('from', 'ramble');
  if (state.posture === 'table') {
    params.set('view', 'table');
    const night = currentNight();
    if (night?.date) params.set('date', night.date);
  } else if (state.mode === 'song' && state.songKey) {
    params.set('song', state.songKey);
  } else if (state.mode === 'place' && state.placeName) {
    params.set('place', state.placeName);
  } else {
    const night = currentNight();
    if (night?.date) params.set('date', night.date);
  }
  const qs = params.toString();
  const nextUrl = `${window.location.pathname}${qs ? `?${qs}` : ''}`;
  try {
    window.history.replaceState(null, '', nextUrl);
  } catch { /* ignore */ }
}

function setAtmosphere(url) {
  const clean = String(url || '').trim();
  if (clean === state.currentBgUrl) return;
  state.currentBgUrl = clean;
  const nextSlot = state.bgSlot ^ 1;
  const nextLayer = dom.bgLayers[nextSlot];
  const prevLayer = dom.bgLayers[state.bgSlot];
  if (!clean) {
    nextLayer.style.backgroundImage = '';
    nextLayer.classList.remove('is-active');
    prevLayer.classList.remove('is-active');
    state.bgSlot = nextSlot;
    return;
  }
  const safeUrl = clean.replace(/"/g, '%22');
  const probe = new Image();
  probe.onload = () => {
    if (state.currentBgUrl !== clean) return;
    nextLayer.style.backgroundImage = `url("${safeUrl}")`;
    nextLayer.classList.add('is-active');
    prevLayer.classList.remove('is-active');
    state.bgSlot = nextSlot;
  };
  probe.onerror = () => {
    if (state.currentBgUrl !== clean) return;
    prevLayer.classList.remove('is-active');
  };
  probe.src = clean;
}

function syncAppearance() {
  const resolved = getResolvedSpaceAppearance();
  const isLight = resolved === 'light';
  document.documentElement.dataset.appearance = resolved;
  document.documentElement.dataset.spaceAppearance = resolved;
  dom.btnAppearance.setAttribute('aria-pressed', String(isLight));
  dom.btnAppearance.setAttribute('aria-label', isLight ? '切换到暗房灯箱' : '切换到暖纸相纸');
  dom.icoAppearance.innerHTML = isLight ? ICON_MOON : ICON_SUN;
}

/* ---------- 手动音频试听（严格只放合法 /api/music/stream/，绝不自动播放） ---------- */
function stopAudio({ clearUi = true } = {}) {
  state.audioIntent++;
  dom.audio.pause();
  dom.audio.removeAttribute('src');
  dom.audio.load();
  state.playingKey = '';
  state.playingTitle = '';
  state.playingUrl = '';
  dom.audioPillFill.style.width = '0%';
  if (clearUi) {
    dom.audioPill.hidden = true;
    syncPlayButtons();
  }
}

function isSongPlaying(songKey) {
  return Boolean(songKey && state.playingKey === songKey && !dom.audio.paused);
}

function syncPlayButtons() {
  for (const btn of document.querySelectorAll('.mf-play-btn[data-song-key]')) {
    const active = isSongPlaying(btn.dataset.songKey);
    btn.classList.toggle('is-playing', active);
    btn.setAttribute('aria-pressed', String(active));
    btn.setAttribute('aria-label', `${active ? '暂停' : '轻放'} ${btn.dataset.songTitle || ''}`);
    const label = btn.querySelector('.mf-play-label');
    const iconBox = btn.querySelector('.mf-play-ico');
    if (label) label.textContent = active ? '暂停' : '轻放这首';
    if (iconBox) iconBox.innerHTML = active ? ICON_PAUSE : ICON_PLAY;
  }
  const hasActive = Boolean(state.playingKey && !dom.audio.paused);
  dom.audioPill.hidden = !hasActive;
  if (hasActive) {
    dom.audioPillTitle.textContent = state.playingTitle;
    dom.audioPillToggle.innerHTML = ICON_PAUSE;
    dom.audioPillToggle.setAttribute('aria-label', `暂停 ${state.playingTitle}`);
  }
}

function nudgeButton(btn) {
  if (!btn) return;
  btn.classList.remove('is-shake');
  void btn.offsetWidth;
  btn.classList.add('is-shake');
}

function handleManualPlay(song, btnEl) {
  const key = song?.song_key || song?.title || '';
  if (isSongPlaying(key)) {
    state.audioIntent++;
    dom.audio.pause();
    syncPlayButtons();
    return;
  }
  const streamUrl = String(song?.stream_url || '');
  if (state.isDemo || !streamUrl.startsWith('/api/music/stream/')) {
    nudgeButton(btnEl);
    showLiveMessage(
      state.isDemo
        ? '演示底片无真实音频，登录后可手动轻放曲库原曲'
        : '这首曲目暂时没有可试听的曲库音频流',
    );
    return;
  }
  const intent = ++state.audioIntent;
  if (state.playingUrl !== streamUrl) {
    dom.audio.src = streamUrl;
    state.playingUrl = streamUrl;
  }
  state.playingKey = key;
  state.playingTitle = song.title || '正在试听';
  const playPromise = dom.audio.play();
  if (playPromise && typeof playPromise.then === 'function') {
    playPromise
      .then(() => {
        if (intent !== state.audioIntent) return;
        showLiveMessage('');
        syncPlayButtons();
      })
      .catch(() => {
        if (intent !== state.audioIntent) return;
        stopAudio();
        showLiveMessage('这首暂时未能开始播放，请稍后重试');
      });
  } else {
    syncPlayButtons();
  }
}

function createPlayButton(song) {
  const key = song?.song_key || song?.title || '';
  const active = isSongPlaying(key);
  const ico = el('span', { class: 'mf-play-ico', 'aria-hidden': 'true' });
  ico.innerHTML = active ? ICON_PAUSE : ICON_PLAY;
  const btn = el(
    'button',
    {
      type: 'button',
      class: `mf-play-btn${active ? ' is-playing' : ''}`,
      'aria-pressed': String(active),
      'aria-label': `${active ? '暂停' : '轻放'} ${song?.title || ''}`,
      dataset: { songKey: key, songTitle: song?.title || '' },
      onclick: (ev) => {
        ev.stopPropagation();
        handleManualPlay(song, btn);
      },
    },
    ico,
    el('span', { class: 'mf-play-label', text: active ? '暂停' : '轻放这首' }),
  );
  return btn;
}

/* ---------- 抽象矢量轨迹弧（零经纬度、零地图控件） ---------- */
function createRouteArcSvg(arcPoints, { width = 320, height = 132, pad = 16, mini = false } = {}) {
  if (!Array.isArray(arcPoints) || arcPoints.length < 2) return null;
  const pts = arcPoints
    .filter((p) => Array.isArray(p) && p.length >= 2 && Number.isFinite(Number(p[0])) && Number.isFinite(Number(p[1])))
    .map(([x, y]) => [
      pad + Math.max(0, Math.min(1, Number(x))) * (width - pad * 2),
      pad + Math.max(0, Math.min(1, Number(y))) * (height - pad * 2),
    ]);
  if (pts.length < 2) return null;

  let d = `M ${pts[0][0].toFixed(1)} ${pts[0][1].toFixed(1)}`;
  if (pts.length === 2) {
    d += ` L ${pts[1][0].toFixed(1)} ${pts[1][1].toFixed(1)}`;
  } else {
    for (let i = 1; i < pts.length - 1; i++) {
      const mx = (pts[i][0] + pts[i + 1][0]) / 2;
      const my = (pts[i][1] + pts[i + 1][1]) / 2;
      d += ` Q ${pts[i][0].toFixed(1)} ${pts[i][1].toFixed(1)} ${mx.toFixed(1)} ${my.toFixed(1)}`;
    }
    const last = pts[pts.length - 1];
    d += ` L ${last[0].toFixed(1)} ${last[1].toFixed(1)}`;
  }

  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
  svg.setAttribute('class', mini ? 'mf-arc-svg is-mini' : 'mf-arc-svg');
  svg.setAttribute('aria-hidden', 'true');

  const mk = (tag, attrs) => {
    const node = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
    return node;
  };

  if (!mini) svg.append(mk('path', { d, class: 'mf-arc-glow' }));
  svg.append(mk('path', { d, class: 'mf-arc-line', ...(mini ? { 'stroke-width': 1.5 } : {}) }));

  const first = pts[0];
  const last = pts[pts.length - 1];
  svg.append(mk('circle', { cx: first[0].toFixed(1), cy: first[1].toFixed(1), r: mini ? 2.1 : 3.2, class: 'mf-arc-start' }));
  if (!mini) svg.append(mk('circle', { cx: last[0].toFixed(1), cy: last[1].toFixed(1), r: 7.5, class: 'mf-arc-end-halo' }));
  svg.append(mk('circle', { cx: last[0].toFixed(1), cy: last[1].toFixed(1), r: mini ? 2.5 : 3.6, class: 'mf-arc-end' }));

  return svg;
}

/* ---------- 数据索引辅助 ---------- */
function currentNight() {
  const nights = state.reel?.nights || [];
  if (!nights.length) return null;
  const idx = Math.max(0, Math.min(state.nightIndex, nights.length - 1));
  return nights[idx];
}

function nightByDate(iso) {
  return (state.reel?.nights || []).find((n) => n.date === iso) || null;
}

function findSongThread(query) {
  const q = String(query || '').trim().toLowerCase();
  if (!q) return null;
  const list = state.reel?.song_threads || [];
  return (
    list.find((s) => s.song_key.toLowerCase() === q)
    || list.find((s) => s.song_id && s.song_id.toLowerCase() === q)
    || list.find((s) => s.title.toLowerCase() === q)
    || list.find((s) => s.title.toLowerCase().includes(q))
    || null
  );
}

function findPlaceThread(query) {
  const q = String(query || '').trim().toLowerCase();
  if (!q) return null;
  const list = state.reel?.place_threads || [];
  return (
    list.find((p) => p.name.toLowerCase() === q)
    || list.find((p) => p.name.toLowerCase().includes(q))
    || null
  );
}

function songNightCount(songKey) {
  const th = (state.reel?.song_threads || []).find((s) => s.song_key === songKey);
  return th ? th.dates.length : 1;
}

function placeNightCount(placeName) {
  const th = (state.reel?.place_threads || []).find((p) => p.name === placeName);
  return th ? th.dates.length : 1;
}

/* ---------- 视角跳转动作 ---------- */
function diveToNight(dateIso) {
  const nights = state.reel?.nights || [];
  const idx = nights.findIndex((n) => n.date === dateIso);
  if (idx >= 0) state.nightIndex = idx;
  state.mode = 'night';
  state.posture = 'film';
  render();
  dom.stage.scrollIntoView?.({ block: 'start', behavior: 'instant' });
}

function driftToSong(songOrKey) {
  const key = typeof songOrKey === 'string' ? songOrKey : (songOrKey?.song_key || songOrKey?.title || '');
  const th = findSongThread(key);
  if (th) state.songKey = th.song_key;
  state.mode = 'song';
  state.posture = 'film';
  render();
}

function driftToPlace(placeName) {
  const th = findPlaceThread(placeName);
  if (th) state.placeName = th.name;
  state.mode = 'place';
  state.posture = 'film';
  render();
}

function listeningEcho(night) {
  const echo = findListeningEcho(night, state.reel.nights);
  if (!echo) return null;
  const place = (date, places) => el('div', {},
    el('dt', { class: 'num', text: date }),
    el('dd', { text: places.join(' · ') }));
  return el('details', { class: 'mf-listening-echo' },
    el('summary', { text: '同一首歌，两个地方' }),
    el('p', { class: 'mf-quiet-empty', text: '两晚都听了：' + echo.shared.map((title) => '《' + title + '》').join('、') }),
    el('dl', { class: 'mf-echo-places' }, place(night.date, echo.here), place(echo.date, echo.there)),
    el('button', {
      type: 'button', class: 'mf-inline-btn',
      text: '翻到 ' + parseDateParts(echo.date).short,
      onclick: () => {
        diveToNight(echo.date);
        dom.stage.focus({ preventScroll: true });
      },
    }));
}

/* ---------- 视角 1：某一晚 · 单幅底片沉浸态 ---------- */
function renderNightView() {
  const night = currentNight();
  if (!night) {
    dom.viewNight.replaceChildren(el('p', { class: 'mf-quiet-empty', text: '眼下没有可展开的记忆底片。' }));
    return;
  }
  const parts = parseDateParts(night.date);
  const leadSong = night.songs?.[0] || null;
  const band = leadSong?.band || '';
  setAtmosphere(night.accent_art_url || leadSong?.art_url || leadSong?.cover_url || '');

  const dateHead = el(
    'div',
    { class: 'mf-date-head' },
    el('h2', { class: 'mf-date-big num', text: parts.short }),
    el(
      'div',
      { class: 'mf-date-meta' },
      el('span', { class: 'num', text: `${parts.year} · ${night.weekday || ''}` }),
      band ? el('span', { class: 'mf-date-band', text: band }) : null,
      night.places?.length
        ? el('span', { text: night.places.map((p) => p.name).slice(0, 3).join(' · ') })
        : null,
    ),
  );

  const visualChildren = [];
  const swipeTip = el('span', { class: 'mf-touch-tip', 'aria-hidden': 'true', text: '左右滑动，换一晚' });
  const artUrl = night.accent_art_url || leadSong?.art_url || leadSong?.cover_url || '';
  if (artUrl) {
    const img = el('img', { src: artUrl, alt: leadSong ? `${leadSong.title} 视觉底片` : `${night.date} 底片氛围` });
    const plate = el(
      'figure',
      { class: 'mf-art-plate' },
      img,
      leadSong ? el('figcaption', { class: 'mf-art-caption', text: `${leadSong.title}${leadSong.artist ? ` · ${leadSong.artist}` : ''}` }) : null,
    );
    img.addEventListener('error', () => {
      plate.hidden = true;
      const visibleCount = visualChildren.filter((c) => !c.hidden).length;
      visualPair.hidden = visibleCount === 0;
      swipeTip.hidden = visibleCount === 0;
      visualPair.classList.toggle('is-single', visibleCount === 1);
    });
    visualChildren.push(plate);
  }

  const arcSvg = createRouteArcSvg(night.route_arc, { width: 320, height: 132, pad: 18 });
  if (arcSvg) {
    const placeLine = (night.places || []).map((p) => p.name).filter(Boolean).join(' → ');
    const span = formatTimeSpan(night.places?.[0]?.first_at, night.places?.[night.places.length - 1]?.last_at);
    visualChildren.push(
      el(
        'div',
        { class: 'mf-arc-plate' },
        arcSvg,
        el(
          'div',
          { class: 'mf-arc-label' },
          el('span', { class: 'mf-arc-route', text: placeLine || '当晚行走轨迹' }),
          span ? el('span', { class: 'num', text: span }) : null,
        ),
      ),
    );
  }

  const visualPair = el(
    'div',
    { class: `mf-visual-pair${visualChildren.length === 1 ? ' is-single' : ''}`,
      ...(visualChildren.length && state.reel.nights.length > 1 ? { dataset: { filmSwipe: '' } } : {}) },
    ...visualChildren,
  );

  if (visualPair.hasAttribute('data-film-swipe')) dateHead.lastElementChild.append(swipeTip);

  const quotes = Array.isArray(night.quotes) ? night.quotes.slice(0, 4) : [];
  const quotesSec = el(
    'div',
    { class: 'mf-group' },
    el('p', { class: 'mf-section-label', text: '当晚留下的原话' }),
    quotes.length
      ? el(
          'div',
          { class: 'mf-quotes-list' },
          ...quotes.map((q) => {
            const srcLabel = QUOTE_SOURCE_LABELS[q.source] || '原件';
            return el(
              'blockquote',
              { class: 'mf-quote-item' },
              el('p', { class: 'mf-quote-text', text: q.text }),
              el(
                'footer',
                { class: 'mf-quote-meta' },
                el('span', { class: 'mf-quote-src', text: srcLabel }),
                q.at ? el('span', { class: 'num', text: q.at }) : null,
              ),
            );
          }),
        )
      : el('p', { class: 'mf-quiet-empty', text: '这晚未留下日记或原话。' }),
  );

  // 右侧：歌曲（点歌名跨月漂移）
  const songs = Array.isArray(night.songs) ? night.songs : [];
  const songsSec = el(
    'div',
    { class: 'mf-group' },
    el('p', { class: 'mf-section-label', text: '那晚在听 · 点歌名看跨月丝线' }),
    songs.length
      ? el(
          'div',
          { class: 'mf-song-list' },
          ...songs.map((s) => {
            const thumbSrc = s.cover_url || s.art_url || '';
            const thumb = el('div', { class: 'mf-song-thumb' });
            if (thumbSrc) {
              const im = el('img', { src: thumbSrc, alt: '' });
              im.addEventListener('error', () => thumb.replaceChildren(el('span', { class: 'mf-song-thumb-dot' })));
              thumb.append(im);
            } else {
              thumb.append(el('span', { class: 'mf-song-thumb-dot' }));
            }
            const crossCount = songNightCount(s.song_key);
            const subParts = [s.artist, `${s.plays || 1} 遍`, s.band].filter(Boolean);
            return el(
              'div',
              { class: 'mf-song-row' },
              thumb,
              el(
                'div',
                { class: 'mf-song-body' },
                el(
                  'button',
                  {
                    type: 'button',
                    class: 'mf-drift-link',
                    onclick: () => driftToSong(s),
                  },
                  el('span', { class: 'mf-drift-link-text', text: s.title }),
                  crossCount > 1 ? el('span', { class: 'mf-drift-count num', text: `跨 ${crossCount} 晚` }) : null,
                ),
                el('span', { class: 'mf-song-sub num', text: subParts.join(' · ') }),
              ),
              createPlayButton(s),
            );
          }),
        )
      : el('p', { class: 'mf-quiet-empty', text: '这晚未留下听歌记录。' }),
  );

  // 右侧：地点（点地名季节横切）
  const places = Array.isArray(night.places) ? night.places : [];
  const placesSec = el(
    'div',
    { class: 'mf-group' },
    el('p', { class: 'mf-section-label', text: '走过的地方 · 点地名看季节横切' }),
    places.length
      ? el(
          'div',
          { class: 'mf-place-list' },
          ...places.map((pl) => {
            const span = formatTimeSpan(pl.first_at, pl.last_at);
            const cnt = placeNightCount(pl.name);
            const meta = [span, cnt > 1 ? `${cnt} 晚` : ''].filter(Boolean).join(' · ');
            return el(
              'button',
              {
                type: 'button',
                class: 'mf-place-item',
                onclick: () => driftToPlace(pl.name),
              },
              el('span', { class: 'mf-place-name', text: pl.name }),
              meta ? el('span', { class: 'mf-place-meta num', text: meta }) : null,
            );
          }),
        )
      : el('p', { class: 'mf-quiet-empty', text: '这晚未留下地点记录。' }),
  );

  // 右侧：照片实据
  const ph = night.photos || { count: 0, favorites: 0, places: [], first_at: '', last_at: '' };
  const phSpan = formatTimeSpan(ph.first_at, ph.last_at);
  const phPlaces = Array.isArray(ph.places) ? ph.places.filter(Boolean) : [];
  const photoSec = el(
    'div',
    { class: 'mf-group' },
    el('p', { class: 'mf-section-label', text: '留下的照片' }),
    ph.count > 0
      ? el(
          'div',
          { class: 'mf-photo-line' },
          el('span', { class: 'mf-photo-count num', text: `${ph.count} 张` }),
          ph.favorites > 0 ? el('span', { class: 'num', text: `收藏 ${ph.favorites}` }) : null,
          phSpan ? el('span', { class: 'num', text: phSpan }) : null,
          ...phPlaces.map((pn) =>
            el('button', { type: 'button', class: 'mf-mini-drift', text: pn, onclick: () => driftToPlace(pn) }),
          ),
        )
      : el('p', { class: 'mf-quiet-empty', text: '这晚未拍照片。' }),
  );

  // 底部：直达当天事项脉络 + 诚实缺口注记
  const missingList = (Array.isArray(night.missing) ? night.missing : [])
    .map((m) => MISSING_LABELS[m])
    .filter(Boolean);
  const foot = el(
    'div',
    { class: 'mf-night-foot' },
    el('a', {
      class: 'mf-matter-link',
      href: `/#/space?date=${encodeURIComponent(night.date)}`,
      text: '看这天事项脉络',
    }),
    missingList.length
      ? el('p', { class: 'mf-missing-note', text: `当晚无原件：${missingList.join(' · ')}` })
      : null,
  );

  const leftCol = el(
    'div',
    { class: 'mf-night-left' },
    dateHead,
    visualChildren.length ? visualPair : null,
    quotesSec,
  );
  const rightCol = el('div', { class: 'mf-night-right' }, songsSec, listeningEcho(night), placesSec, photoSec, foot);
  dom.viewNight.replaceChildren(el('div', { class: 'mf-night-grid' }, leftCol, rightCol));
}

/* ---------- 视角 2：一首歌 · 跨月丝线 ---------- */
function renderSongView() {
  const threads = state.reel?.song_threads || [];
  if (!threads.length) {
    dom.viewSong.replaceChildren(el('p', { class: 'mf-quiet-empty', text: '近期底片里尚无可串联的曲目。' }));
    return;
  }
  const active = threads.find((s) => s.song_key === state.songKey) || threads[0];
  state.songKey = active.song_key;
  setAtmosphere(active.art_url || active.cover_url || '');

  const titleCounts = new Map();
  for (const song of threads) titleCounts.set(song.title, (titleCounts.get(song.title) || 0) + 1);
  const picker = el(
    'div',
    { class: 'mf-thread-picker', role: 'tablist', 'aria-label': '选择一首歌' },
    ...threads.map((s) =>
      el(
        'button',
        {
          type: 'button',
          role: 'tab',
          class: `mf-picker-pill${s.song_key === active.song_key ? ' is-active' : ''}`,
          'aria-selected': String(s.song_key === active.song_key),
          onclick: () => {
            state.songKey = s.song_key;
            render();
          },
        },
        el('span', { class: 'mf-picker-pill-name', text: titleCounts.get(s.title) > 1 && s.artist ? `${s.title} · ${s.artist}` : s.title }),
        el('span', { class: 'mf-picker-pill-num num', text: `${s.dates.length} 晚` }),
      ),
    ),
  );

  const coverUrl = active.cover_url || active.art_url || '';
  const coverBox = coverUrl ? el('div', { class: 'mf-thread-cover' }) : null;
  if (coverBox) {
    const im = el('img', { src: coverUrl, alt: '' });
    im.addEventListener('error', () => { coverBox.hidden = true; });
    coverBox.append(im);
  }

  const head = el(
    'div',
    { class: 'mf-thread-head' },
    el(
      'div',
      { class: 'mf-thread-lead' },
      coverBox,
      el(
        'div',
        { class: 'mf-thread-titles' },
        el('h2', { class: 'mf-thread-h2', text: active.title }),
        el(
          'p',
          { class: 'mf-thread-sub num' },
          active.artist ? el('span', { text: active.artist }) : null,
          el('span', { text: `跨 ${active.dates.length} 个夜晚 · 共听 ${active.total_plays || active.dates.length} 遍` }),
        ),
      ),
    ),
    createPlayButton(active),
  );

  const notesBlock = active.notes?.length
    ? el(
        'div',
        { class: 'mf-thread-notes' },
        ...active.notes.map((n) =>
          el(
            'blockquote',
            { class: 'mf-quote-item' },
            el('p', { class: 'mf-quote-text', text: n }),
            el('footer', { class: 'mf-quote-meta' }, el('span', { class: 'mf-quote-src', text: '单曲笔记' })),
          ),
        ),
      )
    : null;

  const slices = active.dates
    .map((d) => nightByDate(d))
    .filter(Boolean)
    .map((night) => {
      const parts = parseDateParts(night.date);
      const songInNight = (night.songs || []).find((s) => s.song_key === active.song_key);
      const playStat = songInNight
        ? `${songInNight.plays || 1} 遍${songInNight.band ? ` · ${songInNight.band}` : ''}`
        : '';
      const arc = createRouteArcSvg(night.route_arc, { width: 220, height: 54, pad: 8, mini: true });
      const quote = (night.quotes || []).find((q) => q.source !== 'song_note') || night.quotes?.[0] || null;
      return el(
        'article',
        { class: 'mf-slice' },
        el(
          'div',
          { class: 'mf-slice-top' },
          el(
            'button',
            { type: 'button', class: 'mf-slice-date-btn', onclick: () => diveToNight(night.date) },
            el('span', { class: 'mf-slice-date num', text: parts.short }),
            el('span', { class: 'mf-slice-season num', text: `${parts.year} · ${parts.season}` }),
          ),
          playStat ? el('span', { class: 'mf-slice-stat num', text: playStat }) : null,
        ),
        arc ? el('div', { class: 'mf-slice-arc' }, arc) : null,
        night.places?.length
          ? el(
              'div',
              { class: 'mf-slice-tags' },
              ...night.places.slice(0, 3).map((pl) =>
                el('button', { type: 'button', class: 'mf-mini-drift', text: pl.name, onclick: () => driftToPlace(pl.name) }),
              ),
            )
          : el('p', { class: 'mf-quiet-empty', text: '当晚未留地点' }),
        quote
          ? el(
              'blockquote',
              { class: 'mf-slice-quote' },
              quote.text,
              el('span', { class: 'mf-slice-quote-src', text: QUOTE_SOURCE_LABELS[quote.source] || '原件' }),
            )
          : null,
        el(
          'div',
          { class: 'mf-slice-foot' },
          el('button', { type: 'button', class: 'mf-dive-btn', text: '潜入这晚底片 →', onclick: () => diveToNight(night.date) }),
          night.photos?.count > 0 ? el('span', { class: 'num', text: `${night.photos.count} 张照` }) : null,
        ),
      );
    });

  dom.viewSong.replaceChildren(
    picker,
    head,
    notesBlock,
    slices.length
      ? el('div', { class: 'mf-slice-grid' }, ...slices)
      : el('p', { class: 'mf-quiet-empty', text: '这首歌在当前底片窗口里没有可并置的切片。' }),
  );
}

/* ---------- 视角 3：一个地方 · 季节横切 ---------- */
function renderPlaceView() {
  const threads = state.reel?.place_threads || [];
  if (!threads.length) {
    dom.viewPlace.replaceChildren(el('p', { class: 'mf-quiet-empty', text: '近期底片里尚无可横切的地点记录。' }));
    return;
  }
  const active = threads.find((p) => p.name === state.placeName) || threads[0];
  state.placeName = active.name;

  const firstNight = active.dates.map(nightByDate).find(Boolean) || null;
  setAtmosphere(firstNight?.accent_art_url || firstNight?.songs?.[0]?.art_url || '');

  const picker = el(
    'div',
    { class: 'mf-thread-picker', role: 'tablist', 'aria-label': '选择一个地方' },
    ...threads.map((p) =>
      el(
        'button',
        {
          type: 'button',
          role: 'tab',
          class: `mf-picker-pill${p.name === active.name ? ' is-active' : ''}`,
          'aria-selected': String(p.name === active.name),
          onclick: () => {
            state.placeName = p.name;
            render();
          },
        },
        el('span', { class: 'mf-picker-pill-name', text: p.name }),
        el('span', { class: 'mf-picker-pill-num num', text: `${p.dates.length} 晚` }),
      ),
    ),
  );

  const frequentSongs = (active.songs || []).filter(Boolean);
  const head = el(
    'div',
    { class: 'mf-thread-head' },
    el(
      'div',
      { class: 'mf-thread-titles' },
      el('h2', { class: 'mf-thread-h2', text: active.name }),
      el('p', { class: 'mf-thread-sub num', text: `跨 ${active.dates.length} 个夜晚的季节横切` }),
      frequentSongs.length
        ? el(
            'div',
            { class: 'mf-thread-songs-bar' },
            el('span', { text: '常在这里听：' }),
            ...frequentSongs.map((title) =>
              el('button', { type: 'button', class: 'mf-mini-drift', text: title, onclick: () => driftToSong(title) }),
            ),
          )
        : null,
    ),
  );

  const slices = active.dates
    .map((d) => nightByDate(d))
    .filter(Boolean)
    .map((night) => {
      const parts = parseDateParts(night.date);
      const placeEntry = (night.places || []).find((p) => p.name === active.name);
      const span = formatTimeSpan(placeEntry?.first_at, placeEntry?.last_at);
      const arc = createRouteArcSvg(night.route_arc, { width: 220, height: 54, pad: 8, mini: true });
      const quote = night.quotes?.[0] || null;
      const leadSong = night.songs?.[0] || null;

      return el(
        'article',
        { class: 'mf-slice' },
        el(
          'div',
          { class: 'mf-slice-top' },
          el(
            'button',
            { type: 'button', class: 'mf-slice-date-btn', onclick: () => diveToNight(night.date) },
            el('span', { class: 'mf-slice-date num', text: parts.short }),
            el('span', { class: 'mf-slice-season num', text: `${parts.year} · ${parts.season}` }),
          ),
          span ? el('span', { class: 'mf-slice-stat num', text: span }) : null,
        ),
        arc ? el('div', { class: 'mf-slice-arc' }, arc) : null,
        night.songs?.length
          ? el(
              'div',
              { class: 'mf-slice-tags' },
              ...night.songs.slice(0, 3).map((s) =>
                el('button', { type: 'button', class: 'mf-mini-drift', text: s.title, onclick: () => driftToSong(s) }),
              ),
            )
          : el('p', { class: 'mf-quiet-empty', text: '当晚未留听歌记录' }),
        quote
          ? el(
              'blockquote',
              { class: 'mf-slice-quote' },
              quote.text,
              el('span', { class: 'mf-slice-quote-src', text: QUOTE_SOURCE_LABELS[quote.source] || '原件' }),
            )
          : null,
        el(
          'div',
          { class: 'mf-slice-foot' },
          el('button', { type: 'button', class: 'mf-dive-btn', text: '潜入这晚底片 →', onclick: () => diveToNight(night.date) }),
          leadSong ? createPlayButton(leadSong) : null,
        ),
      );
    });

  dom.viewPlace.replaceChildren(
    picker,
    head,
    slices.length
      ? el('div', { class: 'mf-slice-grid' }, ...slices)
      : el('p', { class: 'mf-quiet-empty', text: '这个地点在当前窗口里尚无夜晚切片。' }),
  );
}

/* ---------- 姿态 2：灯箱铺面态（PinPix 风格无边框多列网格） ---------- */
function renderTableView() {
  const nights = state.reel?.nights || [];
  if (!nights.length) {
    dom.viewTable.replaceChildren(el('p', { class: 'mf-quiet-empty', text: '没有可铺开的记忆底片。' }));
    return;
  }
  const focused = currentNight();
  setAtmosphere(focused?.accent_art_url || focused?.songs?.[0]?.art_url || '');

  const head = el(
    'div',
    { class: 'mf-table-head' },
    el('p', { class: 'mf-section-label', text: `灯箱铺面 · ${nights.length} 晚底片缩影` }),
    el('p', { class: 'mf-table-hint', text: '点击任意一晚或按空格潜入 · 方向键移动焦点' }),
  );

  const tiles = nights.map((night, idx) => {
    const parts = parseDateParts(night.date);
    const leadSong = night.songs?.[0] || null;
    const artUrl = night.accent_art_url || leadSong?.art_url || leadSong?.cover_url || '';
    const arc = createRouteArcSvg(night.route_arc, { width: 44, height: 32, pad: 4, mini: true });
    const quote = night.quotes?.[0]?.text || '';
    const placesText = (night.places || []).map((p) => p.name).slice(0, 2).join(' · ');

    let bgNode = null;
    if (artUrl) {
      bgNode = el('img', { class: 'mf-tile-bg', src: artUrl, alt: '', loading: 'lazy' });
      bgNode.addEventListener('error', () => { bgNode.hidden = true; });
    }

    return el(
      'button',
      {
        type: 'button',
        class: `mf-tile${idx === state.nightIndex ? ' is-current' : ''}`,
        dataset: { index: idx, date: night.date },
        'aria-label': `${night.date} ${leadSong?.title || ''} ${placesText}`,
        onclick: () => {
          state.nightIndex = idx;
          state.mode = 'night';
          state.posture = 'film';
          render();
        },
        onmouseenter: () => {
          if (artUrl) setAtmosphere(artUrl);
        },
      },
      bgNode,
      el('span', { class: 'mf-tile-scrim', 'aria-hidden': 'true' }),
      el(
        'div',
        { class: 'mf-tile-top' },
        el(
          'div',
          {},
          el('span', { class: 'mf-tile-date num', text: parts.short }),
          el('span', { class: 'mf-tile-day-sub num', text: `${parts.year} · ${night.weekday || ''}` }),
        ),
        arc ? el('div', { class: 'mf-tile-arc' }, arc) : null,
      ),
      el(
        'div',
        { class: 'mf-tile-bottom' },
        leadSong ? el('span', { class: 'mf-tile-song', text: leadSong.title }) : null,
        quote ? el('p', { class: 'mf-tile-quote', text: quote }) : null,
        placesText ? el('span', { class: 'mf-tile-places', text: placesText }) : null,
      ),
    );
  });

  dom.viewTable.replaceChildren(head, el('div', { class: 'mf-table-grid' }, ...tiles));
  dom.viewTable.querySelector('.mf-tile.is-current')?.scrollIntoView?.({ block: 'nearest' });
}

/* ---------- 底部底片齿孔索引（共享平滑悬浮提示） ---------- */
let filmstripNights = null;
function renderFilmstrip() {
  const nights = state.reel?.nights || [];
  const showStrip = state.posture === 'film' && state.mode === 'night' && nights.length > 0;
  dom.filmstrip.hidden = !showStrip;
  if (!showStrip) return;

  dom.btnDrawNight.hidden = nights.length < 2;
  dom.btnPrev.disabled = state.nightIndex <= 0;
  dom.btnNext.disabled = state.nightIndex >= nights.length - 1;
  dom.stripCounter.textContent = `${String(state.nightIndex + 1).padStart(2, '0')} / ${String(nights.length).padStart(2, '0')}`;

  if (filmstripNights !== nights) {
    const buttons = nights.map((night, idx) => {
      const parts = parseDateParts(night.date);
      const tipParts = [parts.short, night.places?.[0]?.name, night.songs?.[0]?.title].filter(Boolean);
      const tipText = tipParts.join(' · ');
      return el('button', {
        type: 'button',
        role: 'tab',
        class: idx === state.nightIndex ? 'mf-sprocket is-current' : 'mf-sprocket',
        'aria-selected': String(idx === state.nightIndex),
        tabindex: idx === state.nightIndex ? 0 : -1,
        'aria-label': tipText || night.date,
        dataset: { index: idx, tip: tipText },
        onclick: () => {
          state.nightIndex = idx;
          render();
        },
        onmouseenter: (ev) => showStripTip(ev.currentTarget),
        onfocus: (ev) => showStripTip(ev.currentTarget),
      });
    });

    dom.sprockets.replaceChildren(...buttons);
    filmstripNights = nights;
  }
  Array.from(dom.sprockets.children).forEach((button, idx) => {
    const current = idx === state.nightIndex;
    const selected = String(current);
    if (button.getAttribute('aria-selected') !== selected) {
      button.setAttribute('aria-selected', selected);
      button.classList.toggle('is-current', current);
      button.tabIndex = current ? 0 : -1;
    }
  });
  const activeBtn = dom.sprockets.children[state.nightIndex];
  activeBtn?.scrollIntoView?.({ inline: 'nearest', block: 'nearest' });
}

function showStripTip(btn) {
  if (!btn?.dataset?.tip) return;
  const wrapRect = dom.sprockets.parentElement.getBoundingClientRect();
  const btnRect = btn.getBoundingClientRect();
  const center = btnRect.left - wrapRect.left + btnRect.width / 2;
  const clamped = Math.max(48, Math.min(wrapRect.width - 48, center));
  dom.stripTip.textContent = btn.dataset.tip;
  dom.stripTip.style.left = `${clamped}px`;
  dom.stripTip.classList.add('is-visible');
}

function hideStripTip() {
  dom.stripTip.classList.remove('is-visible');
}

/* ---------- 顶栏状态与滑块同步 ---------- */
function syncModeIndicator() {
  const activeTab = dom.modeTabs.find((b) => b.dataset.mode === state.mode);
  if (!activeTab || state.posture === 'table') {
    dom.modeIndicator.style.opacity = '0';
    return;
  }
  dom.modeIndicator.style.opacity = '1';
  dom.modeIndicator.style.width = `${activeTab.offsetWidth}px`;
  dom.modeIndicator.style.transform = `translateX(${activeTab.offsetLeft - 3}px)`;
}

function syncSourceChrome() {
  const focused = document.activeElement;
  const nightsCount = state.reel?.nights?.length || 0;
  dom.sourceDot.classList.toggle('is-real', !state.isDemo);
  dom.btnShowDemo.hidden = true;
  dom.login.hidden = !state.isDemo || state.realAccess !== 'signed-out';
  if (state.isDemo) {
    dom.sourceLabel.textContent = state.realAccess === 'forbidden'
      ? '演示底片（虚构示例） · 当前账号不能读取真实底片'
      : '演示底片（虚构示例）';
    dom.btnReloadReal.hidden = false;
    dom.btnToggleDemo.hidden = true;
  } else {
    const days = state.reel?.window_days || 120;
    dom.sourceLabel.textContent = `真实记忆底片 · 近 ${days} 天原件（${nightsCount} 晚）`;
    dom.btnReloadReal.hidden = true;
    dom.btnToggleDemo.hidden = false;
  }
  // Each source replaces its switch, not the reader's place in the tab order.
  if (focused?.hidden && [dom.btnShowDemo, dom.btnReloadReal, dom.btnToggleDemo].includes(focused)) {
    (state.isDemo ? dom.btnReloadReal : dom.btnToggleDemo).focus({ preventScroll: true });
  }
}

function render({ updateUrl = true } = {}) {
  if (!state.reel) return;
  syncSourceChrome();
  const isTable = state.posture === 'table';
  for (const tab of dom.modeTabs) {
    const current = tab.dataset.mode === state.mode;
    tab.setAttribute('aria-selected', String(current && !isTable));
    tab.tabIndex = current ? 0 : -1;
  }
  dom.btnPosture.setAttribute('aria-pressed', String(isTable));
  dom.postureLabel.textContent = isTable ? '单幅沉浸' : '灯箱铺面';

  dom.viewTable.hidden = !isTable;
  dom.viewNight.hidden = isTable || state.mode !== 'night';
  dom.viewSong.hidden = isTable || state.mode !== 'song';
  dom.viewPlace.hidden = isTable || state.mode !== 'place';

  if (isTable) renderTableView();
  else if (state.mode === 'night') renderNightView();
  else if (state.mode === 'song') renderSongView();
  else if (state.mode === 'place') renderPlaceView();

  renderFilmstrip();
  syncPlayButtons();
  requestAnimationFrame(syncModeIndicator);
  if (updateUrl && (!state.isDemo || !state.pendingAnchor)) syncUrl();
}

/* ---------- 真实接口读取与 URL 锚点落位 ---------- */
function applyUrlAnchor(params) {
  const dateParam = (params.get('date') || '').trim();
  const songParam = (params.get('song') || '').trim();
  const placeParam = (params.get('place') || '').trim();
  const viewParam = (params.get('view') || '').trim();

  const isTable = viewParam === 'table';
  if (isTable) state.posture = 'table';
  if (!isTable && songParam) {
    const th = findSongThread(songParam);
    if (th) {
      state.mode = 'song';
      state.posture = 'film';
      state.songKey = th.song_key;
      return true;
    }
  }
  if (!isTable && placeParam) {
    const th = findPlaceThread(placeParam);
    if (th) {
      state.mode = 'place';
      state.posture = 'film';
      state.placeName = th.name;
      return true;
    }
  }
  if (dateParam) {
    const idx = (state.reel?.nights || []).findIndex((n) => n.date === dateParam);
    if (idx >= 0) {
      state.nightIndex = idx;
      state.mode = 'night';
      state.posture = isTable ? 'table' : 'film';
      return true;
    }
  }
  const missed = !isTable && songParam ? '歌曲' : !isTable && placeParam ? '地点' : dateParam ? '日期' : '';
  if (!missed) return true;
  if (!state.isDemo) showLiveMessage(`没有找到链接指定的${missed}底片，先显示最近一晚。`, 8000);
  // Keep the old link intact until someone chooses a different view or frame.
  return false;
}

async function fetchRealReel({ focusDate = '', interactive = false } = {}) {
  dom.btnReloadReal.setAttribute('aria-disabled', 'true');
  if (interactive) showLiveMessage('正在重新读取近 120 天真实记忆底片…', 0);
  try {
    const qs = new URLSearchParams({ days: '120' });
    if (/^\d{4}-\d{2}-\d{2}$/.test(focusDate)) qs.set('date', focusDate);
    const res = await fetch(`/api/space/memory-film?${qs.toString()}`, {
      credentials: 'same-origin',
      cache: 'no-store',
    });
    if (res.status === 401 || res.status === 403) {
      state.realAccess = res.status === 401 ? 'signed-out' : 'forbidden';
      if (interactive) showLiveMessage(res.status === 401
        ? '登录箱庭后可重新读取真实底片。'
        : '当前账号不能读取真实底片，仍可看演示。');
      return null;
    }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    state.realAccess = 'allowed';
    if (data?.has_real_memories && Array.isArray(data.nights) && data.nights.length > 0) {
      if (interactive) showLiveMessage('已载入你的真实记忆底片');
      return data;
    }
    if (interactive) showLiveMessage('近 120 天尚无足够多模态交叉记录，继续展示演示底片');
    return null;
  } catch {
    state.realAccess = 'unavailable';
    if (interactive) showLiveMessage('暂时连不上箱庭接口，先保留演示底片');
    return null;
  } finally {
    dom.btnReloadReal.removeAttribute('aria-disabled');
  }
}

function stepNight(delta) {
  const total = state.reel?.nights?.length || 0;
  if (!total) return;
  const next = Math.max(0, Math.min(total - 1, state.nightIndex + delta));
  if (next === state.nightIndex) return;
  state.nightIndex = next;
  render();
}

// The draw is scoped to the currently visible reel; nothing is stored or refetched.
const drawnByReel = new WeakMap();
function drawNight() {
  const nights = state.reel?.nights;
  if (!nights || nights.length < 2 || dom.filmstrip.hidden) return;
  let seen = drawnByReel.get(nights);
  if (!seen) {
    seen = new Set();
    drawnByReel.set(nights, seen);
  }
  seen.add(state.nightIndex);
  const remaining = [];
  for (let i = 0; i < nights.length; i++) if (!seen.has(i)) remaining.push(i);
  if (!remaining.length) {
    seen.clear();
    seen.add(state.nightIndex);
    for (let i = 0; i < nights.length; i++) if (i !== state.nightIndex) remaining.push(i);
  }
  const next = remaining[Math.floor(Math.random() * remaining.length)];
  state.nightIndex = next;
  seen.add(next);
  render();
  dom.drawNightStatus.textContent = '抽到了 ' + parseDateParts(nights[next].date).short + ' 的底片';
}

function wireEvents() {
  const showMode = (tab) => {
    state.mode = tab.dataset.mode;
    state.posture = 'film';
    render();
  };
  dom.modeIndicator.parentElement.addEventListener('keydown', (ev) => {
    const index = dom.modeTabs.indexOf(ev.target);
    if (index < 0 || ev.isComposing || ev.keyCode === 229 || ev.metaKey || ev.ctrlKey || ev.altKey) return;
    const length = dom.modeTabs.length;
    const next = ev.key === 'Home' ? 0 : ev.key === 'End' ? length - 1
      : ev.key === 'ArrowRight' ? (index + 1) % length
      : ev.key === 'ArrowLeft' ? (index + length - 1) % length : -1;
    if (next < 0) return;
    ev.preventDefault();
    ev.stopPropagation();
    const tab = dom.modeTabs[next];
    showMode(tab);
    tab.focus({ preventScroll: true });
  });
  for (const tab of dom.modeTabs) {
    tab.addEventListener('click', () => showMode(tab));
  }

  dom.btnPosture.addEventListener('click', () => {
    state.posture = state.posture === 'table' ? 'film' : 'table';
    render();
  });

  dom.btnAppearance.addEventListener('click', () => {
    toggleSpaceAppearance();
    syncAppearance();
  });

  const stepByArrow = (event, delta) => {
    const arrow = event.currentTarget;
    const hadFocus = document.activeElement === arrow;
    stepNight(delta);
    if (hadFocus && arrow.disabled) {
      dom.sprockets.children[state.nightIndex]?.focus({ preventScroll: true });
    }
  };
  dom.btnPrev.addEventListener('click', (event) => stepByArrow(event, -1));
  dom.btnNext.addEventListener('click', (event) => stepByArrow(event, 1));
  dom.btnDrawNight.addEventListener('click', drawNight);
  let swipe = null;
  // Only the plate accepts a horizontal page flip; native vertical pan and zoom keep control.
  window.addEventListener('pointerdown', (event) => {
    if (event.pointerType !== 'touch') return;
    if (!event.isPrimary) { swipe = null; return; }
    const plate = event.target.closest?.('[data-film-swipe]');
    const interactive = event.target.closest?.('button, a, input, select, textarea, summary, [contenteditable]');
    swipe = plate && !interactive && state.mode === 'night' && state.posture === 'film' ? {
      id: event.pointerId, plate, x: event.clientX, y: event.clientY, start: performance.now(),
    } : null;
  });
  window.addEventListener('pointercancel', (event) => {
    if (event.pointerId === swipe?.id) swipe = null;
  });
  window.addEventListener('pointerup', (event) => {
    if (event.pointerId !== swipe?.id) return;
    const { plate, x, y, start } = swipe;
    swipe = null;
    if (!plate.isConnected || dom.viewNight.hidden || performance.now() - start > 650) return;
    const dx = event.clientX - x, dy = event.clientY - y;
    if (Math.abs(dx) >= 56 && Math.abs(dx) > Math.abs(dy) * 1.5) stepNight(dx < 0 ? 1 : -1);
  });

  dom.sprockets.addEventListener('mouseleave', hideStripTip);
  dom.sprockets.addEventListener('focusout', hideStripTip);
  dom.sprockets.addEventListener('keydown', (ev) => {
    if (!ev.target?.matches?.('.mf-sprocket') || ev.isComposing || ev.keyCode === 229
        || ev.metaKey || ev.ctrlKey || ev.altKey) return;
    const total = filmstripNights?.length || 0;
    const delta = ev.key === 'ArrowLeft' ? -1 : ev.key === 'ArrowRight' ? 1
      : ev.key === 'Home' ? -state.nightIndex : ev.key === 'End' ? total - 1 - state.nightIndex : null;
    if (delta === null || !total) return;
    ev.preventDefault();
    ev.stopPropagation();
    stepNight(delta);
    dom.sprockets.children[state.nightIndex]?.focus({ preventScroll: true });
  });

  dom.btnShowDemo.addEventListener('click', () => {
    state.reel = createDemoReel();
    render({ updateUrl: false });
  });

  dom.btnReloadReal.addEventListener('click', async () => {
    if (dom.btnReloadReal.getAttribute('aria-disabled') === 'true') return;
    stopAudio();
    const params = state.pendingAnchor || new URLSearchParams();
    const realData = await fetchRealReel({ focusDate: params.get('date') || '', interactive: true });
    if (realData) {
      state.pendingAnchor = null;
      state.reel = realData;
      state.isDemo = false;
      state.nightIndex = 0;
      state.mode = 'night';
      state.posture = 'film';
      render({ updateUrl: applyUrlAnchor(params) });
    } else {
      syncSourceChrome();
    }
  });

  dom.btnToggleDemo.addEventListener('click', () => {
    stopAudio();
    // The sample is a detour; only a fresh real read can show this location again.
    state.pendingAnchor = new URLSearchParams(window.location.search);
    state.reel = createDemoReel();
    state.isDemo = true;
    state.mode = 'night';
    state.posture = 'film';
    state.nightIndex = 0;
    state.songKey = '';
    state.placeName = '';
    showLiveMessage('已切换为演示底片（虚构示例）');
    render();
  });

  dom.audioPillToggle.addEventListener('click', () => {
    const moveFocus = document.activeElement === dom.audioPillToggle;
    if (!dom.audio.paused) { state.audioIntent++; dom.audio.pause(); }
    syncPlayButtons();
    if (moveFocus && dom.audioPill.hidden) {
      const resume = [...document.querySelectorAll('.mf-play-btn[data-song-key]')]
        .find((button) => button.dataset.songKey === state.playingKey && button.getClientRects().length);
      const lens = state.posture === 'table' ? dom.btnPosture : dom.modeTabs.find((tab) => tab.dataset.mode === state.mode);
      (resume || lens)?.focus({ preventScroll: true });
    }
  });

  dom.audio.addEventListener('timeupdate', () => {
    const dur = dom.audio.duration;
    if (Number.isFinite(dur) && dur > 0) {
      dom.audioPillFill.style.width = `${Math.min(100, (dom.audio.currentTime / dur) * 100).toFixed(1)}%`;
    }
  });
  dom.audio.addEventListener('ended', () => stopAudio());
  dom.audio.addEventListener('pause', () => syncPlayButtons());
  dom.audio.addEventListener('play', () => syncPlayButtons());

  window.addEventListener('keydown', (ev) => {
    if (ev.defaultPrevented || ev.isComposing || ev.keyCode === 229 || ev.metaKey || ev.ctrlKey || ev.altKey) return;
    const tag = ev.target?.tagName;
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || ev.target?.isContentEditable
        || ev.target?.closest?.('summary')) return;

    if (ev.key === 'ArrowLeft') {
      if (state.posture === 'table' || state.mode === 'night') {
        ev.preventDefault();
        stepNight(-1);
      }
    } else if (ev.key === 'ArrowRight') {
      if (state.posture === 'table' || state.mode === 'night') {
        ev.preventDefault();
        stepNight(1);
      }
    } else if (ev.key === ' ' && tag !== 'BUTTON' && tag !== 'A') {
      ev.preventDefault();
      state.posture = state.posture === 'table' ? 'film' : 'table';
      if (state.posture === 'film') state.mode = 'night';
      render();
    } else if (ev.key === 'Enter' && state.posture === 'table' && tag !== 'BUTTON' && tag !== 'A') {
      ev.preventDefault();
      state.mode = 'night';
      state.posture = 'film';
      render();
    } else if (ev.key === 'Escape' && state.posture === 'table') {
      ev.preventDefault();
      state.posture = 'film';
      render();
    }
  });

  window.addEventListener('resize', () => requestAnimationFrame(syncModeIndicator));
  window.addEventListener('storage', syncAppearance);
  window.addEventListener('hk-space-appearance-change', syncAppearance);
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', syncAppearance);
}

async function bootstrap() {
  syncAppearance();
  wireEvents();
  const params = new URLSearchParams(window.location.search);
  if (['date', 'song', 'place', 'view'].some((key) => params.get(key))) state.pendingAnchor = params;
  const realData = await fetchRealReel({ focusDate: (params.get('date') || '').trim() });
  if (state.reel) {
    // Choosing the sample is an explicit intent. A late automatic response
    // must not replace that picture, and the original link stays retryable.
    syncSourceChrome();
    return;
  }
  if (realData) {
    state.pendingAnchor = null;
    state.reel = realData;
    state.isDemo = false;
  } else {
    state.reel = createDemoReel();
  }
  render({ updateUrl: applyUrlAnchor(params) && !state.pendingAnchor });
}

void bootstrap();
