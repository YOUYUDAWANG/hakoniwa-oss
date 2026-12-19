// 画室听歌 · 沉浸舞台控制器（2026-12-11）：
// 1. 静息隐退 + 边缘热区显露（遵循 ref：指针进入顶/底热区才唤醒对应栏，在画作中央移动不打扰画面）；
// 2. 静息态无框唱片落款（Editorial Colophon，自动避让歌词侧）与贴底 2px 进度丝；
// 3. 画风匹配字体（绘画材质 → 衬线体，胶片/动画 → 无衬线体）并严格区分中日文衬线栈（中文优先宋体，绝不混日文字体导致忽大忽小）；
// 4. 宽屏三档舞台版式（侧栏 / 连续滑动逐字纵排诗笺 / 暗房展廊纯赏）与 60fps 逐字扫光同步。

import { el } from '../lib.js';
import { getBinding, formatChord } from './space-shortcuts.js';
import { splitWord, lyricPhrases, wrapLyricParts, wordMotion, interludeState, lineEndMs } from './music-lyric-model.js';
import { applyArtToneMetrics } from './stage-fx.js';

const LAYOUT_KEY = 'hk.space.music.stageLayout';
const HIDE_SUB_KEY = 'hk.space.music.hideSub';
const IDLE_MS = 3500;
const EDGE_LEAVE_MS = 240;
const BROWSE_HOLD_MS = 3500;
const TOP_ZONE_PX = 76;
const BOTTOM_ZONE_PX = 128;
const KANA_RE = /[\u3040-\u309f\u30a0-\u30ff]/;

export const STAGE_LAYOUTS = [
  ['side', '侧栏'],
  ['vertical', '纵排诗笺'],
  ['gallery', '展廊纯赏'],
];

const LAYOUT_IDS = new Set(STAGE_LAYOUTS.map(([id]) => id));

// 油彩、版画、绘本、色粉等绘画材质曲绘配衬线体；胶片、赛璐珞、现代插画配无衬线体
export const SERIF_ART_STYLES = new Set([
  'oil', 'impasto', 'pissarro', 'bonnard', 'pastel', 'oilpastel',
  'pencil', 'signac', 'shinhanga', 'monotype',
  'nihonga', 'watercolor', 'gouache', 'aquatint', 'mineral',
  'cyanotype', 'fechin', 'croquis', 'papercut',
]);

export function hasKana(text = '') {
  return KANA_RE.test(String(text || ''));
}

export function detectLyricsLang(items = [], song = null) {
  if (Array.isArray(items) && items.length) {
    for (let i = 0; i < items.length; i++) {
      const it = items[i];
      if (it?.kind === 'line' && hasKana(it.text)) return 'ja';
    }
    return 'zh';
  }
  if (hasKana(song?.title) || hasKana(song?.artist)) return 'ja';
  return 'zh';
}

export function resolveArtFont(styleKey = '', variant = '') {
  const key = String(styleKey || '').trim().toLowerCase();
  if (key && SERIF_ART_STYLES.has(key)) return 'serif';
  if (key) return 'sans';
  const raw = String(variant || '').trim().toLowerCase();
  if (raw) {
    const segs = raw.split(/[.:_-]+/);
    for (let i = segs.length - 1; i >= 0; i--) {
      if (SERIF_ART_STYLES.has(segs[i])) return 'serif';
    }
  }
  return 'sans';
}

export function resolveColophonVariant(songId = '', imageId = 0, artFont = 'sans') {
  if (artFont === 'serif') return 'mincho';
  const seed = `${songId}|${imageId || 0}`;
  let h = 0;
  for (let i = 0; i < seed.length; i++) h = ((h * 31) + seed.charCodeAt(i)) >>> 0;
  return h % 3 === 0 ? 'swiss' : 'mincho';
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

function applyWordStates(spans, states) {
  if (!spans || !states) return;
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

function resetWordStates(spans) {
  if (!spans) return;
  for (let k = 0; k < spans.length; k++) {
    const span = spans[k];
    if (!span || !span.dataset.m) continue;
    delete span.dataset.m;
    span.style.removeProperty('--p');
    span.style.removeProperty('--lift');
    span.style.removeProperty('--g');
  }
}

function readStoredLayout() {
  try {
    const v = localStorage.getItem(LAYOUT_KEY);
    return LAYOUT_IDS.has(v) ? v : 'side';
  } catch {
    return 'side';
  }
}

function saveStoredLayout(next) {
  try { localStorage.setItem(LAYOUT_KEY, next); } catch { /* ignore */ }
}

function readStoredHideSub() {
  try { return localStorage.getItem(HIDE_SUB_KEY) === '1'; } catch { return false; }
}

function saveStoredHideSub(hide) {
  try {
    if (hide) localStorage.setItem(HIDE_SUB_KEY, '1');
    else localStorage.removeItem(HIDE_SUB_KEY);
  } catch { /* ignore */ }
}

function layoutLabel(id) {
  return STAGE_LAYOUTS.find(([k]) => k === id)?.[1] || '侧栏';
}

export function createMusicImmersion({
  getSpaceRoot,
  getStageRoot,
  getVinylPod,
  isAllowed,
  isPlaying,
  getSong,
  getArtMeta,
  onLayoutChange = null,
} = {}) {
  let layout = readStoredLayout();
  let hideSub = readStoredHideSub();
  let zenMode = 'auto';        // 'auto' | 'immersed' | 'pinned'
  let immersed = false;
  let revealTop = false;
  let revealBottom = false;
  let active = false;
  let disposed = false;
  let idleTimer = 0;
  let topLeaveTimer = 0;
  let bottomLeaveTimer = 0;
  let browseTimer = 0;
  let poemRaf = 0;
  let poemInstantRaf = 0;
  let scrubbing = false;
  let lyricsLang = 'zh';
  let lastColophonSongId = '';
  let lastArtLockKey = '';
  let lastPoemTrackSig = '';
  let lastPoemIdx = -1;
  let browseIdx = -1;
  let wheelAccum = 0;
  let lastPoemSub = '';
  let poemColNodes = [];
  let poemWordEls = [];
  let poemBgEls = [];
  let poemActiveSet = new Set();
  let poemSeekCb = null;
  let lastGalleryLyricKey = '';
  let galLyricIdx = -1;
  let galWordEls = [];
  let lastLyricState = null;
  let lastLyricFrame = null;
  const manualSides = new Map();

  const hoverMql = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia('(hover: hover)')
    : null;
  const wideMql = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia('(min-width: 861px)')
    : null;

  const isWideDesktop = () => Boolean((wideMql ? wideMql.matches : (window.innerWidth || 0) >= 861));
  const hasHover = () => Boolean(!hoverMql || hoverMql.matches);
  const canOperate = () => Boolean(active && !disposed && isWideDesktop() && isAllowed?.());

  // ---------- 1. 静息唱片落款（Editorial Colophon） ----------
  const coloMeta = el('span', { class: 'spm-colophon-meta' });
  const coloTitle = el('strong', { class: 'spm-colophon-title' });
  const coloRule = el('span', { class: 'spm-colophon-rule', 'aria-hidden': 'true' });
  const colophonEl = el('aside', { class: 'spm-colophon', 'aria-hidden': 'true', 'data-variant': 'mincho' },
    coloMeta, coloTitle, coloRule);

  // ---------- 2. 静息贴底 2px 微光进度丝 ----------
  const hairlineFill = el('span', { class: 'spm-immersed-bar-fill' });
  const hairlineEl = el('div', { class: 'spm-immersed-bar', 'aria-hidden': 'true' }, hairlineFill);

  // ---------- 3. 连续滑动逐字纵排诗笺舞台（Vertical Poem Ribbon） ----------
  const poemTrack = el('div', { class: 'spm-poem-track', role: 'list', 'aria-label': '纵排歌词' });
  const poemViewport = el('div', { class: 'spm-poem-viewport' }, poemTrack);
  const poemSub = el('p', { class: 'spm-poem-sub', lang: 'zh-Hans', hidden: true });
  const poemEl = el('section', { class: 'spm-poem-stage', 'aria-label': '纵排诗笺', 'data-empty': '' }, poemViewport, poemSub);

  // ---------- 4. 展廊纯赏铭牌与单句逐字轻字幕（Gallery Mat Placard） ----------
  const galTitle = el('strong', { class: 'spm-gal-title' });
  const galSub = el('span', { class: 'spm-gal-sub' });
  const galStyle = el('span', { class: 'spm-gal-style', lang: 'zh-Hans', hidden: true });
  const galLyricMain = el('span', { class: 'spm-gal-lyric-main' });
  const galLyricSub = el('span', { class: 'spm-gal-lyric-sub', lang: 'zh-Hans', hidden: true });
  const galLyricWrap = el('div', { class: 'spm-gal-lyric', hidden: true }, galLyricMain, galLyricSub);
  const galleryEl = el('section', { class: 'spm-gallery-placard', 'aria-label': '展廊铭牌' },
    el('div', { class: 'spm-gal-credit' },
      el('div', { class: 'spm-gal-title-row' }, galTitle, galStyle),
      galSub),
    galLyricWrap);

  function clearTimers() {
    clearTimeout(idleTimer); idleTimer = 0;
    clearTimeout(topLeaveTimer); topLeaveTimer = 0;
    clearTimeout(bottomLeaveTimer); bottomLeaveTimer = 0;
    clearTimeout(browseTimer); browseTimer = 0;
    if (poemRaf) { cancelAnimationFrame(poemRaf); poemRaf = 0; }
    if (poemInstantRaf) { cancelAnimationFrame(poemInstantRaf); poemInstantRaf = 0; }
  }

  function endPoemBrowse({ reposition = true } = {}) {
    clearTimeout(browseTimer); browseTimer = 0;
    wheelAccum = 0;
    if (browseIdx < 0) return;
    browseIdx = -1;
    poemEl.classList.remove('is-browsing');
    if (reposition && lastPoemIdx >= 0) {
      applyPoemDistances(lastPoemIdx);
      positionPoemTrack(lastPoemIdx, { instant: false });
    }
  }

  function applySpaceAttrs() {
    const sr = getSpaceRoot?.();
    if (!sr) return;
    if (!active || disposed) {
      sr.removeAttribute('data-music-immersed');
      sr.removeAttribute('data-reveal-top');
      sr.removeAttribute('data-reveal-bottom');
      sr.removeAttribute('data-stage-layout');
      sr.removeAttribute('data-art-font');
      sr.removeAttribute('data-lyric-lang');
      sr.removeAttribute('data-music-playing');
      sr.removeAttribute('data-music-sub');
      sr.removeAttribute('data-art-side-lock');
      return;
    }
    sr.setAttribute('data-stage-layout', layout);
    const art = getArtMeta?.();
    sr.setAttribute('data-art-font', resolveArtFont(art?.styleKey, art?.variant));
    sr.setAttribute('data-lyric-lang', lyricsLang);
    if (hideSub) sr.setAttribute('data-music-sub', 'hide');
    else sr.removeAttribute('data-music-sub');
    const cleanAllowed = Boolean(isAllowed?.());
    const playingNow = Boolean(cleanAllowed && isPlaying?.());
    sr.toggleAttribute('data-music-playing', playingNow);
    const allow = canOperate() && hasHover();
    if (!allow) {
      immersed = false;
      revealTop = false;
      revealBottom = false;
    }
    sr.toggleAttribute('data-music-immersed', Boolean(allow && immersed));
    sr.toggleAttribute('data-reveal-top', Boolean(allow && immersed && revealTop));
    sr.toggleAttribute('data-reveal-bottom', Boolean(allow && immersed && revealBottom));
  }

  function scheduleIdleIfReady() {
    clearTimeout(idleTimer);
    idleTimer = 0;
    if (!canOperate() || !hasHover() || scrubbing) return;
    if (zenMode !== 'auto') return;
    if (!isPlaying?.()) return;
    if (immersed || revealTop || revealBottom) return;
    idleTimer = setTimeout(() => {
      idleTimer = 0;
      if (!canOperate() || !hasHover() || scrubbing || zenMode !== 'auto' || !isPlaying?.()) return;
      if (revealTop || revealBottom) return;
      immersed = true;
      applySpaceAttrs();
    }, IDLE_MS);
  }

  function syncChrome({ resetTimer = false } = {}) {
    if (!canOperate() || !hasHover()) {
      clearTimers();
      immersed = false;
      revealTop = false;
      revealBottom = false;
      applySpaceAttrs();
      return;
    }
    if (zenMode === 'immersed') {
      clearTimeout(idleTimer); idleTimer = 0;
      immersed = true;
      applySpaceAttrs();
      return;
    }
    if (zenMode === 'pinned') {
      clearTimeout(idleTimer); idleTimer = 0;
      immersed = false;
      revealTop = false;
      revealBottom = false;
      applySpaceAttrs();
      return;
    }
    if (!isPlaying?.()) {
      clearTimeout(idleTimer); idleTimer = 0;
      immersed = false;
      revealTop = false;
      revealBottom = false;
      applySpaceAttrs();
      return;
    }
    if (resetTimer && !immersed) scheduleIdleIfReady();
    else if (!immersed && !idleTimer) scheduleIdleIfReady();
    applySpaceAttrs();
  }

  function syncMeta() {
    const song = getSong?.();
    const art = getArtMeta?.();
    const title = String(song?.title || '').trim();
    const artistAlbum = [song?.artist, song?.album && song?.album !== song?.title ? song.album : '']
      .map((s) => String(s || '').trim())
      .filter((label, i, all) => label && all.indexOf(label) === i)
      .join(' · ');

    const artFont = resolveArtFont(art?.styleKey, art?.variant);
    const titleLang = hasKana(title) ? 'ja' : 'zh-Hans';
    const metaLang = hasKana(artistAlbum) ? 'ja' : 'zh-Hans';
    const nextSongId = String(song?.id || '');
    const songSwitched = Boolean(nextSongId && lastColophonSongId && nextSongId !== lastColophonSongId);
    lastColophonSongId = nextSongId;

    const formLabel = art?.shown && art?.formLabel ? String(art.formLabel).trim() : '';
    const styleLabel = art?.shown && art?.styleLabel ? String(art.styleLabel).trim() : '';
    const artTag = [formLabel, styleLabel].filter(Boolean).join(' · ');
    const coloMetaText = [artistAlbum, artTag].filter(Boolean).join(' · ');

    coloTitle.textContent = title;
    coloTitle.lang = titleLang;
    coloMeta.textContent = coloMetaText;
    coloMeta.lang = metaLang;
    colophonEl.hidden = !title;
    colophonEl.dataset.variant = resolveColophonVariant(nextSongId, art?.imageId || 0, artFont);
    if (songSwitched && immersed) {
      colophonEl.classList.remove('is-swap');
      void colophonEl.offsetWidth;
      colophonEl.classList.add('is-swap');
    }

    galTitle.textContent = title || '未在播放';
    galTitle.lang = titleLang;
    galSub.textContent = artistAlbum;
    galSub.lang = metaLang;
    galStyle.textContent = artTag;
    galStyle.hidden = !artTag;

    if (!lastLyricState?.items?.length) {
      lyricsLang = detectLyricsLang([], song);
    }
    const sr = getSpaceRoot?.();
    if (sr && active) {
      const artKey = `${nextSongId}|${art?.imageId || 0}`;
      if (artKey !== lastArtLockKey) {
        lastArtLockKey = artKey;
        const savedSide = manualSides.get(artKey);
        if (savedSide) sr.setAttribute('data-art-side-lock', savedSide);
        else sr.removeAttribute('data-art-side-lock');
        if (sr.__hkArtTone) {
          applyArtToneMetrics(sr, sr.__hkArtTone.eff, sr.__hkArtTone.tints, sr.__hkArtTone.meta);
        }
      }
      sr.setAttribute('data-art-font', artFont);
      sr.setAttribute('data-lyric-lang', lyricsLang);
      if (layout === 'vertical' && lastPoemIdx >= 0) {
        const focus = browseIdx >= 0 ? browseIdx : lastPoemIdx;
        schedulePoemPosition(focus, { instant: true });
      }
    }
  }

  function syncProgress(pct) {
    const clamped = Math.max(0, Math.min(100, Number(pct) || 0));
    hairlineEl.style.setProperty('--spm-pct', `${clamped.toFixed(2)}%`);
  }

  function positionPoemTrack(targetIdx, { instant = false } = {}) {
    if (layout !== 'vertical' || targetIdx < 0) return;
    const col = poemColNodes[targetIdx];
    const vw = poemViewport.clientWidth;
    if (!col || !vw) return;
    const side = getSpaceRoot?.()?.getAttribute('data-art-side') === 'right' ? 'right' : 'left';
    const anchorX = vw * (side === 'right' ? 0.56 : 0.46);
    const cx = col.offsetLeft + col.offsetWidth / 2;
    const tx = Math.round(anchorX - cx);
    if (instant) {
      if (poemInstantRaf) { cancelAnimationFrame(poemInstantRaf); poemInstantRaf = 0; }
      poemTrack.classList.add('is-instant');
      poemTrack.style.setProperty('--poem-x', `${tx}px`);
      void poemTrack.offsetWidth;
      poemInstantRaf = requestAnimationFrame(() => {
        poemInstantRaf = 0;
        poemTrack.classList.remove('is-instant');
      });
    } else {
      poemTrack.classList.remove('is-instant');
      poemTrack.style.setProperty('--poem-x', `${tx}px`);
    }
  }

  function schedulePoemPosition(targetIdx, { instant = false } = {}) {
    if (poemRaf) { cancelAnimationFrame(poemRaf); poemRaf = 0; }
    poemRaf = requestAnimationFrame(() => {
      poemRaf = 0;
      positionPoemTrack(targetIdx, { instant });
    });
  }

  function applyPoemDistances(centerIdx) {
    for (let i = 0; i < poemColNodes.length; i++) {
      const node = poemColNodes[i];
      const d = i - centerIdx;
      const isCur = i === lastPoemIdx;
      node.classList.toggle('is-current', isCur);
      node.classList.toggle('is-prev', d === -1);
      node.classList.toggle('is-next', d === 1);
      if (Math.abs(d) <= 3) node.dataset.d = String(d);
      else node.dataset.d = d < 0 ? '-far' : 'far';
      if (isCur) node.setAttribute('aria-current', 'true');
      else node.removeAttribute('aria-current');
    }
  }

  function updatePoemSubtitle(text, { instant = false } = {}) {
    const next = String(text || '').trim();
    if (next === lastPoemSub && !instant) return;
    lastPoemSub = next;
    if (!next) {
      poemSub.textContent = '';
      poemSub.hidden = true;
      poemSub.classList.remove('is-swap');
      return;
    }
    poemSub.hidden = false;
    poemSub.textContent = next;
    poemSub.classList.remove('is-swap');
    if (!instant) {
      void poemSub.offsetWidth;
      poemSub.classList.add('is-swap');
    }
  }

  function renderPoem(state, { forceReposition = false } = {}) {
    if (!state || state.noLyrics || state.hidden || state.instrumental || !Array.isArray(state.items) || !state.items.length) {
      if (lastPoemTrackSig !== '__empty__') {
        lastPoemTrackSig = '__empty__';
        lastPoemIdx = -1;
        endPoemBrowse({ reposition: false });
        poemColNodes = [];
        poemWordEls = [];
        poemBgEls = [];
        poemActiveSet = new Set();
        poemTrack.replaceChildren();
        updatePoemSubtitle('', { instant: true });
        poemEl.setAttribute('data-empty', '');
      }
      return;
    }
    poemEl.removeAttribute('data-empty');
    const items = state.items;
    poemSeekCb = state.seekTo || null;
    const hasWordsFlag = items.some((it) => Boolean(it?.words?.length)) ? '1' : '0';
    const hasBgFlag = items.some((it) => Boolean(it?.bg?.length)) ? '1' : '0';
    const sig = `${state.song?.id || ''}|${items.length}|${hasWordsFlag}|${hasBgFlag}|${items[0]?.text || ''}|${items[items.length - 1]?.text || ''}|${lyricsLang}`;
    let rebuilt = false;
    if (sig !== lastPoemTrackSig) {
      lastPoemTrackSig = sig;
      lastPoemIdx = -1;
      endPoemBrowse({ reposition: false });
      poemWordEls = [];
      poemBgEls = [];
      poemActiveSet = new Set();
      rebuilt = true;
      // 同曲固定译文基线。短歌收拢空白，长句、和声沿用完整可用高度。
      const longest = items.reduce((max, it) => Math.max(max, (it.text || '').length), 0);
      poemEl.style.setProperty('--poem-block', longest > 17 || hasBgFlag === '1'
        ? '100%' : `calc(${Math.max(10, longest)} * clamp(27px, 2.4vw, 35px) + 76px)`);
      poemColNodes = items.map((item, idx) => {
        if (item.kind === 'gap') {
          poemWordEls[idx] = null;
          poemBgEls[idx] = null;
          return el('div', { class: 'spm-poem-col spm-poem-gap', role: 'listitem', 'data-idx': String(idx), 'aria-hidden': 'true' },
            el('i'), el('i'), el('i'));
        }
        const colLang = hasKana(item.text) ? 'ja' : (lyricsLang === 'ja' ? 'ja' : 'zh-Hans');
        const hasWords = Array.isArray(item.words) && item.words.length > 0;
        const hasBg = Array.isArray(item.bg) && item.bg.length > 0;
        let mainChildren;
        if (hasWords) {
          const { parts, spans } = buildWordParts(item.words);
          poemWordEls[idx] = spans;
          mainChildren = parts;
        } else {
          poemWordEls[idx] = null;
          mainChildren = lyricPhrases(item.text || '').map(t => t.length > 1 && t.length <= 7 ? el('span', { class: 'sp-lyric-phrase' }, t) : t);
        }
        let bgNode = null;
        if (hasBg) {
          const entries = [];
          const bgLineNodes = item.bg.map((b) => {
            const bLang = hasKana(b.text) ? 'ja' : (lyricsLang === 'ja' ? 'ja' : 'zh-Hans');
            let bSpans = [];
            let lineEl;
            if (Array.isArray(b.words) && b.words.length) {
              const built = buildWordParts(b.words);
              bSpans = built.spans;
              lineEl = el('span', { class: 'spm-poem-bg-line has-words', lang: bLang }, ...built.parts);
            } else {
              lineEl = el('span', { class: 'spm-poem-bg-line', lang: bLang }, b.text || '');
            }
            entries.push({ lineEl, wordEls: bSpans });
            return lineEl;
          });
          poemBgEls[idx] = entries;
          bgNode = el('span', { class: 'spm-poem-bg-group' }, ...bgLineNodes);
        } else {
          poemBgEls[idx] = null;
        }
        const mainNode = el('span', { class: hasWords ? 'spm-poem-main has-words' : 'spm-poem-main', lang: colLang }, ...mainChildren);
        const cls = ['spm-poem-col', hasWords ? 'has-words' : '', hasBg ? 'has-bg' : ''].filter(Boolean).join(' ');
        return el('button', {
          type: 'button',
          role: 'listitem',
          class: cls,
          lang: colLang,
          'data-idx': String(idx),
          onclick: (e) => { if (e.detail > 0) e.currentTarget?.blur?.(); endPoemBrowse({ reposition: false }); poemSeekCb?.(idx); },
        }, mainNode, bgNode);
      });
      poemTrack.replaceChildren(...poemColNodes);
    }

    const rawIdx = state.synced ? state.active : 0;
    let curIdx = rawIdx >= 0 && rawIdx < items.length ? rawIdx : items.findIndex((it) => it?.kind === 'line');
    if (curIdx < 0) curIdx = 0;

    if (!rebuilt && curIdx === lastPoemIdx && !forceReposition) return;
    const instant = rebuilt || lastPoemIdx < 0 || forceReposition;
    const prevIdx = lastPoemIdx;
    lastPoemIdx = curIdx;
    if (prevIdx >= 0 && prevIdx !== curIdx && !poemActiveSet.has(prevIdx)) {
      resetWordStates(poemWordEls[prevIdx]);
    }

    const center = browseIdx >= 0 ? browseIdx : curIdx;
    applyPoemDistances(center);
    const cur = items[curIdx];
    updatePoemSubtitle(cur?.kind === 'line' ? (cur.sub || '') : '', { instant });
    if (browseIdx < 0 || forceReposition) {
      positionPoemTrack(center, { instant });
      if (instant && layout === 'vertical') schedulePoemPosition(center, { instant: true });
    }
  }

  function renderGalleryLyric(state) {
    if (!state || state.noLyrics || state.hidden || state.instrumental || !Array.isArray(state.items) || !state.items.length) {
      if (lastGalleryLyricKey !== '__empty__') {
        lastGalleryLyricKey = '__empty__';
        galLyricIdx = -1;
        galWordEls = [];
        galLyricMain.classList.remove('has-words');
        galLyricMain.replaceChildren();
        galLyricSub.textContent = '';
        galLyricSub.hidden = true;
        galLyricWrap.hidden = true;
      }
      return;
    }
    const items = state.items;
    const idx = state.synced ? state.active : 0;
    const cur = idx >= 0 ? items[idx] : null;
    if (!cur || cur.kind === 'gap' || !cur.text) {
      if (lastGalleryLyricKey !== '__gap__') {
        lastGalleryLyricKey = '__gap__';
        galLyricIdx = -1;
        galWordEls = [];
        galLyricMain.classList.remove('has-words');
        galLyricMain.replaceChildren();
        galLyricSub.textContent = '';
        galLyricSub.hidden = true;
        galLyricWrap.hidden = true;
      }
      return;
    }
    const hasWords = Array.isArray(cur.words) && cur.words.length > 0;
    const key = `${state.song?.id || ''}|${idx}|${hasWords ? 'w' : 'l'}|${cur.text}`;
    if (key === lastGalleryLyricKey) return;
    lastGalleryLyricKey = key;
    galLyricIdx = idx;
    galLyricWrap.hidden = false;
    galLyricMain.lang = hasKana(cur.text) ? 'ja' : (lyricsLang === 'ja' ? 'ja' : 'zh-Hans');
    if (hasWords) {
      const { parts, spans } = buildWordParts(cur.words);
      galWordEls = spans;
      galLyricMain.classList.add('has-words');
      galLyricMain.replaceChildren(...parts);
    } else {
      galWordEls = [];
      galLyricMain.classList.remove('has-words');
      galLyricMain.textContent = cur.text;
    }
    galLyricWrap.classList.remove('is-swap');
    void galLyricWrap.offsetWidth;
    galLyricWrap.classList.add('is-swap');
    if (cur.sub) {
      galLyricSub.textContent = cur.sub;
      galLyricSub.hidden = false;
    } else {
      galLyricSub.textContent = '';
      galLyricSub.hidden = true;
    }
  }

  function syncLyricsState(state) {
    lastLyricState = state;
    const nextLang = detectLyricsLang(state?.items, state?.song || getSong?.());
    if (nextLang !== lyricsLang) {
      lyricsLang = nextLang;
      const sr = getSpaceRoot?.();
      if (sr && active) sr.setAttribute('data-lyric-lang', lyricsLang);
    }
    renderPoem(state);
    renderGalleryLyric(state);
  }

  function syncLyricsFrame(frame) {
    lastLyricFrame = frame;
    if (!active || disposed || !frame) return;
    const { ms, wordMs, active: primaryIdx, activeSet, items } = frame;
    if (!Array.isArray(items) || !items.length) return;

    if (layout === 'vertical' && poemColNodes.length === items.length) {
      const nextSet = activeSet instanceof Set ? activeSet : new Set(activeSet || []);
      for (const oldIdx of poemActiveSet) {
        if (!nextSet.has(oldIdx)) {
          const oldNode = poemColNodes[oldIdx];
          oldNode?.classList.remove('is-overlap', 'is-leaving');
          resetWordStates(poemWordEls[oldIdx]);
          const oldBgs = poemBgEls[oldIdx];
          if (oldBgs) {
            for (const entry of oldBgs) {
              entry.lineEl?.classList.remove('is-bg-active');
              resetWordStates(entry.wordEls);
            }
          }
          if (items[oldIdx]?.kind === 'gap' && oldNode) {
            oldNode.style.removeProperty('--dots-scale');
            oldNode.style.removeProperty('--dots-op');
          }
        }
      }
      poemActiveSet = new Set(nextSet);
      for (const rowIdx of nextSet) {
        const it = items[rowIdx];
        const node = poemColNodes[rowIdx];
        if (!it || !node) continue;
        node.classList.toggle('is-overlap', rowIdx !== primaryIdx);
        if (it.kind === 'gap') {
          const st = interludeState(it, ms);
          node.style.setProperty('--dots-scale', String(st.scale));
          node.style.setProperty('--dots-op', String(st.containerOpacity));
          const dots = node.querySelectorAll('i');
          dots.forEach((d, n) => {
            const op = String(st.dotOpacities[n] ?? 0.25);
            if (d.style.opacity !== op) d.style.opacity = op;
          });
          node.classList.toggle('is-leaving', st.leaving);
        } else {
          if (it.words && poemWordEls[rowIdx]) {
            applyWordStates(poemWordEls[rowIdx], wordMotion(it, wordMs));
          }
          if (Array.isArray(it.bg) && poemBgEls[rowIdx]) {
            for (let b = 0; b < it.bg.length; b++) {
              const bgItem = it.bg[b];
              const entry = poemBgEls[rowIdx][b];
              if (!entry) continue;
              const bEnd = lineEndMs({ kind: 'line', t: bgItem.t, d: bgItem.d, words: bgItem.words });
              const bgOn = bgItem.t == null
                || (wordMs >= bgItem.t - 80 && (bEnd == null || ms <= bEnd + 260));
              entry.lineEl?.classList.toggle('is-bg-active', bgOn);
              if (bgItem.words) {
                applyWordStates(entry.wordEls, wordMotion(bgItem, wordMs));
              }
            }
          }
        }
      }
      return;
    }

    if (layout === 'gallery' && galLyricIdx >= 0 && galWordEls.length) {
      const it = items[galLyricIdx];
      if (it?.words) {
        applyWordStates(galWordEls, wordMotion(it, wordMs));
      }
    }
  }

  function layoutButtonTip() {
    const chord = formatChord(getBinding('music.stage_layout'));
    const cur = layoutLabel(layout);
    return chord && chord !== '未设置' ? `版式：${cur}（${chord} 切换）` : `版式：${cur}`;
  }

  function setLayout(next) {
    if (!LAYOUT_IDS.has(next)) return;
    layout = next;
    saveStoredLayout(layout);
    if (layout !== 'vertical') endPoemBrowse({ reposition: false });
    applySpaceAttrs();
    if (lastLyricState) {
      renderPoem(lastLyricState, { forceReposition: layout === 'vertical' });
      renderGalleryLyric(lastLyricState);
    } else if (layout === 'vertical' && lastPoemIdx >= 0) {
      schedulePoemPosition(lastPoemIdx, { instant: true });
    }
    if (lastLyricFrame) syncLyricsFrame(lastLyricFrame);
    onLayoutChange?.(layout, layoutLabel(layout));
  }

  function cycleLayout() {
    const idx = STAGE_LAYOUTS.findIndex(([id]) => id === layout);
    const next = STAGE_LAYOUTS[(idx + 1) % STAGE_LAYOUTS.length][0];
    setLayout(next);
    return { id: next, label: layoutLabel(next) };
  }

  function toggleZen() {
    if (!canOperate() || !hasHover()) return false;
    clearTimers();
    if (immersed) {
      zenMode = 'pinned';
      immersed = false;
      revealTop = false;
      revealBottom = false;
    } else {
      zenMode = 'immersed';
      immersed = true;
      revealTop = false;
      revealBottom = false;
    }
    applySpaceAttrs();
    return immersed;
  }

  function flipLyricSide() {
    const sr = getSpaceRoot?.();
    if (!sr || !canOperate()) return '';
    const cur = sr.getAttribute('data-art-side') === 'right' ? 'right' : 'left';
    const next = cur === 'right' ? 'left' : 'right';
    const song = getSong?.();
    const art = getArtMeta?.();
    const artKey = `${song?.id || ''}|${art?.imageId || 0}`;
    lastArtLockKey = artKey;
    if (manualSides.size >= 48 && !manualSides.has(artKey)) {
      manualSides.delete(manualSides.keys().next().value);
    }
    manualSides.set(artKey, next);
    sr.setAttribute('data-art-side-lock', next);
    if (sr.__hkArtTone) {
      applyArtToneMetrics(sr, sr.__hkArtTone.eff, sr.__hkArtTone.tints, sr.__hkArtTone.meta);
    } else {
      sr.setAttribute('data-art-side', next);
    }
    if (layout === 'vertical' && lastPoemIdx >= 0) {
      schedulePoemPosition(browseIdx >= 0 ? browseIdx : lastPoemIdx, { instant: false });
    }
    return next;
  }

  function toggleSubtitle() {
    if (!active || disposed) return !hideSub;
    hideSub = !hideSub;
    saveStoredHideSub(hideSub);
    applySpaceAttrs();
    return !hideSub;
  }

  const hasKbFocus = (box) => {
    const ae = document.activeElement;
    if (!box || !ae || !box.contains(ae)) return false;
    try { return ae.matches(':focus-visible'); } catch { return true; }
  };

  // ---------- 纵排诗卷滚轮浏览（不抢播放进度，松手 3.5s 自动回当前句） ----------
  function onPoemWheel(e) {
    if (!canOperate() || layout !== 'vertical' || poemColNodes.length <= 1) return;
    const raw = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? -e.deltaX : e.deltaY;
    if (!raw) return;
    e.preventDefault();
    wheelAccum += raw;
    if (Math.abs(wheelAccum) < 36) return;
    const step = wheelAccum > 0 ? 1 : -1;
    wheelAccum = 0;
    const baseIdx = browseIdx >= 0 ? browseIdx : Math.max(0, lastPoemIdx);
    const nextIdx = Math.max(0, Math.min(poemColNodes.length - 1, baseIdx + step));
    browseIdx = nextIdx;
    poemEl.classList.add('is-browsing');
    applyPoemDistances(browseIdx);
    positionPoemTrack(browseIdx, { instant: false });
    clearTimeout(browseTimer);
    browseTimer = setTimeout(() => {
      browseTimer = 0;
      endPoemBrowse({ reposition: true });
    }, BROWSE_HOLD_MS);
  }

  // ---------- 指针边缘热区与焦点显隐 ----------
  function onPointerMove(e) {
    if (!canOperate() || !hasHover()) {
      if (immersed) syncChrome();
      return;
    }
    if (e.pointerType === 'touch') return;
    const sr = getSpaceRoot?.();
    const topBar = sr?.querySelector?.('.sp-topbar');
    const pod = getVinylPod?.();
    const y = Number(e.clientY);
    const h = window.innerHeight || 900;
    const inTop = y <= TOP_ZONE_PX || Boolean(topBar?.contains?.(e.target));
    const inBottom = y >= (h - BOTTOM_ZONE_PX) || Boolean(pod?.contains?.(e.target));

    if (immersed) {
      if (inTop) {
        clearTimeout(topLeaveTimer); topLeaveTimer = 0;
        if (!revealTop) { revealTop = true; applySpaceAttrs(); }
      } else if (revealTop && !hasKbFocus(topBar)) {
        if (!topLeaveTimer) {
          topLeaveTimer = setTimeout(() => {
            topLeaveTimer = 0;
            revealTop = false;
            applySpaceAttrs();
          }, EDGE_LEAVE_MS);
        }
      }
      if (inBottom || scrubbing) {
        clearTimeout(bottomLeaveTimer); bottomLeaveTimer = 0;
        if (!revealBottom) { revealBottom = true; applySpaceAttrs(); }
      } else if (revealBottom && !hasKbFocus(pod)) {
        if (!bottomLeaveTimer) {
          bottomLeaveTimer = setTimeout(() => {
            bottomLeaveTimer = 0;
            revealBottom = false;
            applySpaceAttrs();
          }, EDGE_LEAVE_MS);
        }
      }
      return;
    }

    if (inTop || inBottom || scrubbing) {
      clearTimeout(idleTimer); idleTimer = 0;
    } else if (zenMode === 'auto' && isPlaying?.() && !idleTimer) {
      scheduleIdleIfReady();
    }
  }

  function onPointerDown(e) {
    const pod = getVinylPod?.();
    if (pod?.contains?.(e.target) && e.target?.matches?.('input[type="range"]')) {
      scrubbing = true;
      clearTimeout(idleTimer); idleTimer = 0;
      clearTimeout(bottomLeaveTimer); bottomLeaveTimer = 0;
    }
  }

  function onPointerUp() {
    if (!scrubbing) return;
    scrubbing = false;
    if (zenMode === 'auto') scheduleIdleIfReady();
  }

  function onFocusIn(e) {
    if (!canOperate() || !immersed) return;
    const sr = getSpaceRoot?.();
    const topBar = sr?.querySelector?.('.sp-topbar');
    const pod = getVinylPod?.();
    const t = e.target;
    let kb = true;
    try { kb = Boolean(t?.matches?.(':focus-visible')); } catch { kb = true; }
    if (!kb) return;
    if (topBar?.contains?.(t)) {
      clearTimeout(topLeaveTimer); topLeaveTimer = 0;
      revealTop = true;
      applySpaceAttrs();
    } else if (pod?.contains?.(t)) {
      clearTimeout(bottomLeaveTimer); bottomLeaveTimer = 0;
      revealBottom = true;
      applySpaceAttrs();
    }
  }

  function onFocusOut() {
    if (!canOperate() || !immersed) return;
    queueMicrotask(() => {
      if (!canOperate() || !immersed) return;
      const sr = getSpaceRoot?.();
      const topBar = sr?.querySelector?.('.sp-topbar');
      const pod = getVinylPod?.();
      if (revealTop && !hasKbFocus(topBar) && !topBar?.matches?.(':hover')) {
        revealTop = false;
      }
      if (revealBottom && !hasKbFocus(pod) && !pod?.matches?.(':hover') && !scrubbing) {
        revealBottom = false;
      }
      applySpaceAttrs();
    });
  }

  function onDblClick(e) {
    if (!canOperate() || !hasHover()) return;
    const stage = getStageRoot?.();
    if (!stage?.contains?.(e.target)) return;
    if (e.target?.closest?.('button, a, input, select, textarea, [role="button"], .sp-vinyl-pod, .sp-lyric-text-btn, .spm-poem-col, .spm-offer-host-clean, .spm-lyric-tools')) return;
    if (immersed) {
      zenMode = 'auto';
      immersed = false;
      revealTop = false;
      revealBottom = false;
      applySpaceAttrs();
      scheduleIdleIfReady();
    } else {
      zenMode = 'immersed';
      immersed = true;
      revealTop = false;
      revealBottom = false;
      clearTimers();
      applySpaceAttrs();
    }
  }

  function onViewportChange() {
    syncChrome();
    if (layout === 'vertical' && lastPoemIdx >= 0) {
      schedulePoemPosition(browseIdx >= 0 ? browseIdx : lastPoemIdx, { instant: true });
    }
  }

  const poemRo = typeof ResizeObserver === 'function'
    ? new ResizeObserver(() => {
      if (active && layout === 'vertical' && lastPoemIdx >= 0) {
        positionPoemTrack(browseIdx >= 0 ? browseIdx : lastPoemIdx, { instant: true });
      }
    })
    : null;

  let listenersOn = false;
  function bindListeners() {
    if (listenersOn || typeof window === 'undefined') return;
    listenersOn = true;
    window.addEventListener('pointermove', onPointerMove, { passive: true });
    window.addEventListener('pointerdown', onPointerDown, { passive: true });
    window.addEventListener('pointerup', onPointerUp, { passive: true });
    window.addEventListener('pointercancel', onPointerUp, { passive: true });
    document.addEventListener('focusin', onFocusIn);
    document.addEventListener('focusout', onFocusOut);
    document.addEventListener('dblclick', onDblClick);
    poemViewport.addEventListener('wheel', onPoemWheel, { passive: false });
    wideMql?.addEventListener?.('change', onViewportChange);
    hoverMql?.addEventListener?.('change', onViewportChange);
    poemRo?.observe(poemViewport);
  }

  function unbindListeners() {
    if (!listenersOn || typeof window === 'undefined') return;
    listenersOn = false;
    window.removeEventListener('pointermove', onPointerMove);
    window.removeEventListener('pointerdown', onPointerDown);
    window.removeEventListener('pointerup', onPointerUp);
    window.removeEventListener('pointercancel', onPointerUp);
    document.removeEventListener('focusin', onFocusIn);
    document.removeEventListener('focusout', onFocusOut);
    document.removeEventListener('dblclick', onDblClick);
    poemViewport.removeEventListener('wheel', onPoemWheel);
    wideMql?.removeEventListener?.('change', onViewportChange);
    hoverMql?.removeEventListener?.('change', onViewportChange);
    poemRo?.disconnect();
  }

  return {
    colophonEl,
    hairlineEl,
    poemEl,
    galleryEl,
    getLayout: () => layout,
    getLayoutLabel: () => layoutLabel(layout),
    layoutButtonTip,
    setLayout,
    cycleLayout,
    toggleZen,
    flipLyricSide,
    toggleSubtitle,
    isSubtitleHidden: () => Boolean(hideSub),
    isImmersed: () => Boolean(immersed),
    syncMeta,
    syncProgress,
    syncLyricsState,
    syncLyricsFrame,
    syncChrome,
    activate() {
      if (disposed) return;
      active = true;
      if (zenMode === 'pinned') zenMode = 'auto';
      bindListeners();
      syncMeta();
      syncChrome({ resetTimer: true });
      if (layout === 'vertical' && lastPoemIdx >= 0) {
        schedulePoemPosition(lastPoemIdx, { instant: true });
      }
      if (lastLyricFrame) syncLyricsFrame(lastLyricFrame);
    },
    deactivate() {
      active = false;
      clearTimers();
      endPoemBrowse({ reposition: false });
      unbindListeners();
      immersed = false;
      revealTop = false;
      revealBottom = false;
      scrubbing = false;
      if (zenMode === 'immersed') zenMode = 'auto';
      applySpaceAttrs();
    },
    dispose() {
      disposed = true;
      active = false;
      clearTimers();
      endPoemBrowse({ reposition: false });
      unbindListeners();
      applySpaceAttrs();
    },
  };
}
