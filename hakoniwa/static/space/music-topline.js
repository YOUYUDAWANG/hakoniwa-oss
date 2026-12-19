// 顶栏左上角的一小条歌词（2026-11-12）。设计约定：「歌词还有歌名 可以利用左上角的空间做一个小的顶栏歌词 感觉会比较好看」。
// 封面 + 两行：上面小字是歌名和歌手，下面是正在唱的那一句（有逐字时间的按真实进度从左到右亮起来）。
// 前奏、间奏、没词、词没有时间轴的时候只剩歌名那一行。点一下弹出悬浮音乐小组件（2026-11-14），不直接跳进听歌页。
// 以下是 agent 定的：听歌页的清爽界面里不出现（整页歌词就印在画上）；窗口窄的时候不出现。

import { el } from '../lib.js';
import { musicPlayer, coverUrl } from '../views/os-music.js';
import { fetchLyrics, effectiveLyricOffset, FALLBACK_COVER } from './music-parts.js';
import { buildItems, activeIndex, wordProgress, splitWord, topLyricLines } from './music-lyric-model.js';
import { enter } from './motion.js';

const LINE_LEAD = 60;
const WORD_LEAD = 0;

/** 这一行唱到了百分之多少：按每个字的字数加权。没有逐字时间的行算整行都亮。 */
export function lineSung(item, ms) {
  if (!item?.words) return 1;
  const ps = wordProgress(item, ms);
  let done = 0, all = 0;
  item.words.forEach((w, k) => {
    const n = splitWord(w.text).core.length;
    all += n; done += n * ps[k];
  });
  return all ? done / all : 1;
}

export function createTopLyric({ onOpen = () => {} } = {}) {
  const cover = el('img', { alt: '', src: FALLBACK_COVER, width: 30, height: 30 });
  cover.addEventListener('error', () => { if (!cover.src.endsWith(FALLBACK_COVER)) cover.src = FALLBACK_COVER; });      // 这首没有封面：用唱机那张
  const title = el('span', { class: 'spm-tl-title' });
  const line = el('span', { class: 'spm-tl-line' });
  // 不用原生 title，也跳过顶栏悬停文字提示（歌名与歌词已直接呈现在条内，避免弹冗长黑条挡住下方按钮）
  const root = el('button', { type: 'button', class: 'spm-topline', 'data-no-tip': '1', hidden: true, onclick: onOpen },
    cover, el('span', { class: 'spm-tl-text' }, title, line));
  let songId = '', items = [], shown = null, lastP = '', swapRaf = 0, generation = 0;

  async function load(song) {
    const token = ++generation;
    songId = song.id; items = []; shown = null; lastP = '';
    line.textContent = ''; root.classList.remove('has-line');
    const data = await fetchLyrics(song.id);
    if (songId !== song.id || token !== generation) return;
    const lines = Array.isArray(data?.lines) ? data.lines : [];
    const synced = Boolean(data?.synced) && lines.some((l) => l.t != null);
    // 开头的歌名行、「词：」「曲：」署名行不进这一条：这里只放正在唱的那句
    items = synced ? buildItems(topLyricLines(lines, song), true) : [];
    sync();
  }

  let songTitle = '';

  function syncLine(posSec) {
    if (!songId || !items.length) return;
    const ms = (posSec || 0) * 1000 + effectiveLyricOffset(songId);
    const it = items[activeIndex(items, ms + LINE_LEAD)];
    const cur = it?.kind === 'line' ? it : null;
    root.classList.toggle('has-line', Boolean(cur));
    const label = cur ? `打开音乐小组件。正在放《${songTitle}》：${cur.text}` : `打开音乐小组件。正在放《${songTitle}》`;
    if (root.getAttribute('aria-label') !== label) root.setAttribute('aria-label', label);
    if (!cur) { shown = null; lastP = ''; return; }
    const p = cur.words ? lineSung(cur, ms + WORD_LEAD).toFixed(2) : '1';
    if (cur !== shown) {
      shown = cur;
      line.textContent = cur.text;
      line.setAttribute('data-t', cur.text);
      cancelAnimationFrame(swapRaf);
      if (cur.words) {
        line.classList.add('is-swap');
        line.style.setProperty('--p', '0');
        lastP = '0';
        swapRaf = requestAnimationFrame(() => {
          line.classList.remove('is-swap');
          if (p !== lastP) { lastP = p; line.style.setProperty('--p', p); }
        });
      } else {
        line.classList.remove('is-swap');
        if (lastP !== '1') { lastP = '1'; line.style.setProperty('--p', '1'); }
      }
      if (root.getClientRects().length > 0) enter(line, { from: 'rise', dist: 6, spring: 'smooth' });
      return;
    }
    if (p !== lastP) {
      lastP = p;
      line.style.setProperty('--p', p);
    }
  }

  function sync() {
    const s = musicPlayer.meta();
    const song = s.song;
    root.hidden = !song;
    if (!song) { songId = ''; songTitle = ''; items = []; shown = null; lastP = ''; return; }
    songTitle = song.title || '';
    if (song.id !== songId) load(song);
    const name = [song.title || '未知曲目', song.artist].filter(Boolean).join(' · ');
    if (title.textContent !== name) title.textContent = name;
    const src = coverUrl(song, 80);
    if (cover.getAttribute('data-src') !== src) { cover.setAttribute('data-src', src); cover.src = src; }
    if (!items.length) {
      root.classList.remove('has-line');
      const label = `打开音乐小组件。正在放《${songTitle}》`;
      if (root.getAttribute('aria-label') !== label) root.setAttribute('aria-label', label);
      return;
    }
    syncLine(s.position);
  }

  const onProgress = (e) => {
    if (root.hidden || !songId || !items.length) return;
    syncLine(e?.detail?.time ?? musicPlayer.time());
  };

  const reload = (e) => { const song = musicPlayer.current(); if (song && (!e.detail?.id || song.id === e.detail?.id)) load(song); };
  const onOffset = () => { if (!root.hidden && songId && items.length) syncLine(musicPlayer.time()); };
  window.addEventListener('hk-lyrics-change', reload);
  window.addEventListener('hk-lyrics-offset-change', onOffset);
  window.addEventListener('nijika-music-change', sync);
  window.addEventListener('nijika-music-progress', onProgress);
  sync();
  return {
    root,
    dispose() {
      cancelAnimationFrame(swapRaf);
      window.removeEventListener('nijika-music-change', sync);
      window.removeEventListener('nijika-music-progress', onProgress);
      window.removeEventListener('hk-lyrics-change', reload);
      window.removeEventListener('hk-lyrics-offset-change', onOffset);
    },
  };
}
