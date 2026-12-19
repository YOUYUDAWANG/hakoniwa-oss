import { el, api, toast } from '../lib.js';
import { musicPlayer as player, musicAuto as auto, coverUrl, mmss } from './os-music.js';
import { buildOffer } from './nijika-offer.js';
import { openSongChat } from './music-auto.js';
import { createLyricsView } from './music-lyrics.js';
import { fetchLyrics } from '../space/music-parts.js';

const SHARED_ICONS = {
  play: '<path d="m9 5 11 7-11 7z" fill="currentColor" stroke="none"/>',
  pause: '<path d="M8 5v14M16 5v14" stroke-width="4"/>',
  prev: '<path d="m18 5-10 7 10 7z" fill="currentColor"/><path d="M5 5v14"/>',
  next: '<path d="m6 5 10 7-10 7z" fill="currentColor"/><path d="M19 5v14"/>',
  shuffle: '<path d="M3 6h3c5 0 7 12 12 12h3m-4-4 4 4-4 4M3 18h3c2 0 3-2 5-5m3-5c1-1 2-2 4-2h3m-4-4 4 4-4 4"/>',
  repeat: '<path d="m17 3 4 4-4 4"/><path d="M3 11V9a2 2 0 0 1 2-2h16"/><path d="m7 21-4-4 4-4"/><path d="M21 13v2a2 2 0 0 1-2 2H3"/>',
  repeatOne: '<path d="m17 3 4 4-4 4"/><path d="M3 11V9a2 2 0 0 1 2-2h16"/><path d="m7 21-4-4 4-4"/><path d="M21 13v2a2 2 0 0 1-2 2H3"/><path d="M12 10v4" stroke-width="2.1"/>',
  heart: '<path d="M19 14c1.5-1.5 3-3.2 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.8 0-3 .5-4.5 2-1.5-1.5-2.7-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4 3 5.5l7 7Z"/>',
  heartFill: '<path d="M19 14c1.5-1.5 3-3.2 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.8 0-3 .5-4.5 2-1.5-1.5-2.7-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4 3 5.5l7 7Z" fill="currentColor"/>',
  volume: '<path d="m11 5-6 5H2v4h3l6 5zM15 8a6 6 0 0 1 0 8"/>',
  close: '<path d="m6 6 12 12M6 18 18 6"/>',
  chat: '<path d="M3.5 5.5A2.5 2.5 0 0 1 6 3h6.5A2.5 2.5 0 0 1 15 5.5v3A2.5 2.5 0 0 1 12.5 11H9l-3 2.5V11A2.5 2.5 0 0 1 3.5 8.5z"/><path d="M10 14.5h4.5l3 2.5v-2.5A2.5 2.5 0 0 0 20 12V9.5"/>',
};
const svgIcon = (name) => el('span', { 'aria-hidden': 'true', html: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">${SHARED_ICONS[name]}</svg>` });

// 顶栏音乐胶囊的原地玻璃迷你浮层（切歌、看滚动歌词、看完整队列）
export function buildMusicPopover({ openLibrary, onChat = null }) {
  let tab = 'lyrics';
  let disposed = false;
  let songId = '';
  let lyricsDirty = false;
  let queueKey = '';
  let artRetryTimer = null;
  let windowBefore = 10;
  let windowAfter = 60;
  const WINDOW_STEP = 80;

  const btn = (label, name, onclick, cls = '') => el('button', { type: 'button', class: `omp-icon-btn ${cls}`.trim(), 'aria-label': label, title: label, onclick }, svgIcon(name));
  const art = el('img', { class: 'omp-art', alt: '', width: 48, height: 48, fetchpriority: 'low' });
  art.addEventListener('error', () => {
    const cur = player.current();
    const onlineFallback = cur?.onlineCover && cur.onlineCover !== cur.coverArt ? coverUrl(cur.onlineCover, 160) : '';
    if (onlineFallback && !art.dataset.onlineFallback) {
      art.dataset.onlineFallback = '1';
      art.src = onlineFallback;
      return;
    }
    if (!disposed && !root.hidden && cur && cur.id === songId && !art.dataset.retried) {
      art.dataset.retried = '1';
      clearTimeout(artRetryTimer);
      artRetryTimer = setTimeout(() => {
        if (!disposed && !root.hidden && player.current()?.id === songId) art.src = `${coverUrl(cur, 160)}&retry=1`;
      }, 2200);
      return;
    }
    if (!art.dataset.fallback) { art.dataset.fallback = '1'; art.src = coverUrl(null); }
  });
  const titleEl = el('strong', { class: 'omp-title' }, '还没有正在播放的歌');
  const artistEl = el('span', { class: 'omp-artist' }, '点下方打开音乐库选一首');
  const heartBtn = btn('喜欢', 'heart', async () => {
    const cur = player.current();
    if (!cur) return;
    const on = !cur.starred;
    heartBtn.disabled = true;
    try {
      const payload = { on, title: cur.title || '', artist: cur.artist || '', duration: cur.duration || 0 };
      const res = await api(`/api/music/star/${encodeURIComponent(cur.id)}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      player.updateSong(cur.id, { starred: on });
      if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function') {
        window.dispatchEvent(new CustomEvent('hk-music-star-change', { detail: { id: cur.id, starred: on } }));
      }
      if (res?.ingest?.state === 'queued') toast('已喜欢，并送去入库');
    } catch (err) {
      toast(err?.message || '收藏没保存下来，再试一次', 'error');
    } finally {
      heartBtn.disabled = false;
    }
  }, 'omp-heart');
  const chatBtn = btn('聊这首', 'chat', () => { const cur = player.current(); if (openSongChat(cur)) close(); });
  const unwantBtn = el('button', { type: 'button', class: 'omp-unwant', hidden: true, onclick: () => auto.unwant() }, '虹夏带来的 · 不要这首');

  const offer = buildOffer({
    can: auto.can,
    act: auto.act,
    restore: auto.restore,
    mute: auto.mute,
    onChat: onChat ? (o) => { close(); onChat(o, player.current()); } : null,
  });

  const seek = el('input', {
    type: 'range',
    class: 'om-slider',
    min: 0,
    max: 1,
    step: 1,
    value: 0,
    'aria-label': '迷你播放器进度',
    onchange: (e) => player.command('seek', { seconds: Number(e.target.value) }),
  });
  const curTimeEl = el('span', {}, '0:00');
  const durTimeEl = el('span', {}, '0:00');

  const shuffleBtn = btn('随机播放：关', 'shuffle', () => player.command('shuffle'));
  const prevBtn = btn('上一首', 'prev', () => player.prev());
  const playBtn = btn('播放', 'play', () => (player.has() ? player.toggle() : (close(), openLibrary())), 'is-play');
  const nextBtn = btn('下一首', 'next', () => player.next());
  const repeatBtn = btn('顺序播放', 'repeat', () => {
    const cur = player.meta().repeat;
    player.command('repeat', { mode: cur === 'off' ? 'all' : cur === 'all' ? 'one' : 'off' });
  });

  const lyricsTabBtn = el('button', { type: 'button', 'aria-selected': 'true', onclick: () => switchTab('lyrics') }, '歌词');
  const queueTabBtn = el('button', { type: 'button', 'aria-selected': 'false', onclick: () => switchTab('queue') }, '播放列表');
  const tabsBar = el('div', { class: 'ui-segmented omp-tabs', role: 'tablist', 'aria-label': '迷你播放器视图' }, lyricsTabBtn, queueTabBtn);

  const lyricsView = createLyricsView({
    fetchLyrics: (id) => fetchLyrics(id),
    onSeek: (seconds) => player.command('seek', { seconds }),
    getPosition: () => player.time(),
    variant: 'popover',
  });
  const queueBox = el('div', { class: 'omp-queue', hidden: true });
  const pane = el('div', { class: 'omp-body' }, lyricsView.root, queueBox);

  const volInput = el('input', {
    type: 'range',
    class: 'om-slider omp-vol-slider',
    min: 0,
    max: 1,
    step: 0.02,
    value: 1,
    'aria-label': '迷你播放器音量',
    oninput: (e) => player.command('volume', { value: Number(e.target.value) }),
  });
  const openLibBtn = el('button', {
    type: 'button',
    class: 'omp-open-lib',
    onclick: () => { close(); openLibrary(); },
  }, '打开音乐库…');

  const root = el(
    'aside',
    { class: 'os-music-popover', hidden: true, 'aria-label': '迷你音乐播放器', onclick: (e) => e.stopPropagation() },
    el('div', { class: 'omp-head' }, art, el('div', { class: 'omp-meta' }, titleEl, artistEl), heartBtn, chatBtn),
    unwantBtn,
    offer.root,
    el('div', { class: 'omp-progress' }, seek, el('div', { class: 'omp-time num' }, curTimeEl, durTimeEl)),
    el('div', { class: 'omp-controls' }, shuffleBtn, prevBtn, playBtn, nextBtn, repeatBtn),
    tabsBar,
    pane,
    el('div', { class: 'omp-foot' }, el('div', { class: 'omp-vol' }, svgIcon('volume'), volInput), openLibBtn),
  );

  function switchTab(nextTab) {
    tab = nextTab;
    lyricsTabBtn.setAttribute('aria-selected', String(tab === 'lyrics'));
    queueTabBtn.setAttribute('aria-selected', String(tab === 'queue'));
    lyricsView.root.hidden = tab !== 'lyrics';
    queueBox.hidden = tab !== 'queue';
    queueKey = '';
    if (tab === 'lyrics') {
      const force = lyricsDirty;
      lyricsDirty = false;
      lyricsView.load(player.current(), { force }).then(() => lyricsView.reveal());
    }
    else renderQueue();
  }

  function renderQueue() {
    const s = player.snapshot();
    const a = auto.state();
    // 队列缓存键剔除 revision：拖动音量、暂停、seek 零队列 DOM 重建
    const key = `${s.index}|${a.pending}|${s.queueVersion}|${s.epoch}|${s.queue.length}|${windowBefore}|${windowAfter}`;
    if (key === queueKey) return;
    queueKey = key;
    const curIdx = Math.max(0, s.index);
    const from = Math.max(0, curIdx - windowBefore);
    const to = Math.min(s.queue.length, curIdx + windowAfter + 1);
    const beforeCount = from;
    const afterCount = s.queue.length - to;
    queueBox.replaceChildren(
      (a.pending || s.queue.length) ? el('div', { class: 'omp-queue-tools' },
        a.pending ? el('button', { type: 'button', class: 'omp-pill-btn', onclick: () => auto.act('music.undo_picks') }, `撤推荐 ${a.pending} 首`) : null,
        s.queue.length ? el('button', {
          type: 'button',
          class: 'omp-pill-btn',
          onclick: () => {
            player.command('clear');
            toast('已清空播放列表', 'ok', { action: { label: '撤销', run: () => player.command('undo') } });
          },
        }, '清空') : null,
      ) : '',
      beforeCount > 0
        ? el('button', {
            type: 'button',
            class: 'omp-pill-btn omp-queue-more',
            onclick: () => { windowBefore += WINDOW_STEP; queueKey = ''; renderQueue(); },
          }, `显示前面更多（还有 ${beforeCount} 首）`)
        : '',
      ...(s.queue.length
        ? s.queue.slice(from, to).map((song, k) => {
            const i = from + k;
            return el(
              'div',
              { class: 'omp-queue-row' + (i === s.index ? ' is-now' : '') },
              el(
                'button',
                { type: 'button', class: 'omp-queue-jump', 'aria-current': i === s.index ? 'true' : null, onclick: () => player.jump(i) },
                el('span', { class: 'num omp-queue-no' }, i === s.index ? '♪' : String(i + 1)),
                el('span', { class: 'omp-queue-main' }, el('strong', {}, song.title || '未知歌曲'), el('small', {}, song.by === 'nijika' && song.why ? `${song.artist} · ${song.why}` : (song.artist || ''))),
                song.by === 'nijika' && i > s.index ? el('i', { class: 'omw-pick', role: 'img', 'aria-label': '虹夏排的' }) : null,
              ),
              btn(`移除 ${song.title}`, 'close', () => player.command('remove', { index: i }), 'omp-queue-rm'),
            );
          })
        : [el('p', { class: 'om-lyrics-empty' }, '队列还是空的')]),
      afterCount > 0
        ? el('button', {
            type: 'button',
            class: 'omp-pill-btn omp-queue-more',
            onclick: () => { windowAfter += WINDOW_STEP; queueKey = ''; renderQueue(); },
          }, `显示后面更多（还有 ${afterCount} 首）`)
        : '',
    );
  }

  function syncProgress(e) {
    if (disposed || root.hidden) return;
    const p = e?.detail || player.progress();
    const durStr = String(p.duration || 1);
    if (seek.max !== durStr) seek.max = durStr;
    if (document.activeElement !== seek) seek.value = String(p.time || 0);
    const curText = mmss(p.time);
    const durText = mmss(p.duration);
    if (curTimeEl.textContent !== curText) curTimeEl.textContent = curText;
    if (durTimeEl.textContent !== durText) durTimeEl.textContent = durText;
    if (tab === 'lyrics') lyricsView.sync(p.time);
  }

  function sync() {
    if (disposed || root.hidden) return;
    const s = player.meta();
    const song = s.song;
    if (songId !== (song?.id || '')) {
      songId = song?.id || '';
      windowBefore = 10;
      windowAfter = 60;
      clearTimeout(artRetryTimer);
      art.dataset.retried = '';
      art.dataset.onlineFallback = '';
      art.dataset.fallback = '';
      art.src = coverUrl(song, 160);
      titleEl.textContent = song?.title || '还没有正在播放的歌';
      if (tab === 'lyrics') lyricsView.load(song);
    }
    const note = s.error || (s.status === 'loading' ? '正在缓冲…' : '');
    artistEl.textContent = note || (song ? [song.artist, song.album].filter(Boolean).join(' · ') : '点下方打开音乐库选一首');
    const playing = s.status === 'playing';
    const pLabel = playing ? '暂停' : '播放';
    if (playBtn.title !== pLabel) {
      playBtn.title = pLabel;
      playBtn.setAttribute('aria-label', pLabel);
      playBtn.replaceChildren(svgIcon(playing ? 'pause' : 'play'));
    }
    const starred = Boolean(song?.starred);
    const hLabel = starred ? '取消喜欢' : '喜欢';
    heartBtn.hidden = !song;
    if (heartBtn.title !== hLabel) {
      heartBtn.title = hLabel;
      heartBtn.setAttribute('aria-label', hLabel);
      heartBtn.classList.toggle('is-on', starred);
      heartBtn.replaceChildren(svgIcon(starred ? 'heartFill' : 'heart'));
    }
    const repLabel = ({ off: '顺序播放', all: '列表循环', one: '单曲循环' })[s.repeat] || '顺序播放';
    if (repeatBtn.dataset.mode !== s.repeat) {
      repeatBtn.dataset.mode = s.repeat;
      repeatBtn.title = repLabel;
      repeatBtn.setAttribute('aria-label', repLabel);
      repeatBtn.setAttribute('aria-pressed', String(s.repeat !== 'off'));
      repeatBtn.replaceChildren(svgIcon(s.repeat === 'one' ? 'repeatOne' : 'repeat'));
    }
    const shuf = Boolean(s.shuffled);
    const shufLabel = shuf ? '随机播放：开' : '随机播放：关';
    if (shuffleBtn.title !== shufLabel) {
      shuffleBtn.title = shufLabel;
      shuffleBtn.setAttribute('aria-label', shufLabel);
      shuffleBtn.setAttribute('aria-pressed', String(shuf));
      shuffleBtn.classList.toggle('is-on', shuf);
    }
    shuffleBtn.disabled = !song;
    prevBtn.disabled = !song;
    nextBtn.disabled = !song;
    repeatBtn.disabled = !song;
    chatBtn.disabled = !song;
    seek.disabled = !song;
    seek.max = String(s.duration || 1);
    if (document.activeElement !== seek) seek.value = String(s.position || 0);
    if (document.activeElement !== volInput) volInput.value = String(s.volume ?? 1);
    curTimeEl.textContent = mmss(s.position);
    durTimeEl.textContent = mmss(s.duration);
    queueTabBtn.textContent = s.queueLength ? `播放列表 · ${s.queueLength}` : '播放列表';
    unwantBtn.hidden = !auto.state().brought;
    offer.update(auto.state());
    if (tab === 'lyrics') lyricsView.sync(s.position);
    else renderQueue();
  }

  function onLyricsChange(e) {
    if (disposed) return;
    const changedId = String(e?.detail?.id || '');
    const cur = player.current();
    if (!cur || (changedId && cur.id !== changedId)) return;
    if (!root.hidden && tab === 'lyrics') {
      lyricsDirty = false;
      lyricsView.load(cur, { force: true }).then(() => lyricsView.reveal());
    } else {
      lyricsDirty = true;
    }
  }

  function open() {
    root.hidden = false;
    songId = '';
    queueKey = '';
    windowBefore = 10;
    windowAfter = 60;
    sync();
    if (tab === 'lyrics') {
      const force = lyricsDirty;
      lyricsDirty = false;
      lyricsView.load(player.current(), { force }).then(() => lyricsView.reveal());
    }
  }

  function close() {
    root.hidden = true;
  }

  function toggle() {
    if (root.hidden) open();
    else close();
    return !root.hidden;
  }

  window.addEventListener('nijika-music-change', sync);
  window.addEventListener('nijika-music-progress', syncProgress);
  window.addEventListener('hk-lyrics-change', onLyricsChange);
  return {
    root,
    isOpen: () => !root.hidden,
    open,
    close,
    toggle,
    dispose() {
      disposed = true;
      clearTimeout(artRetryTimer);
      lyricsView.dispose();
      window.removeEventListener('nijika-music-change', sync);
      window.removeEventListener('nijika-music-progress', syncProgress);
      window.removeEventListener('hk-lyrics-change', onLyricsChange);
    },
  };
}
