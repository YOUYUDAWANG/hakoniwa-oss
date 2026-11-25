// ★ 音栖 · 全站唯一播放内核门面（共享单例）：
// 导出 musicPlayer / musicAuto / musicSession / coverUrl / mmss，供新空间听歌页、顶栏迷你浮层与放映厅共用。
import { el, api, toast } from '../lib.js';
import { createMusicEngine } from './music-engine.js';
import { connectMusicSession } from './music-session.js';
import { createMusicAuto } from './music-auto.js';

const post = (path, body) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });

// 挂顶栏迷你浮层与共享歌词/滑杆样式表（跟随本模块版本号 ?v=）
(() => {
  if (typeof document === 'undefined' || document.querySelector('link[data-os-music-css]')) return;
  const v = new URL(import.meta.url).search;
  document.head.append(el('link', { rel: 'stylesheet', href: `/static/os-music.css${v}`, 'data-os-music-css': '1' }));
})();

export const coverUrl = (target, size = 300) => {
  const id = typeof target === 'object' && target
    ? (target.coverArt || target.imageId || (target.id && String(target.id).startsWith('online:') ? target.id : (target.albumId ? `al-${target.albumId}` : (target.id ? `mf-${target.id}` : ''))))
    : target;
  return id ? `/api/music/cover/${encodeURIComponent(id)}?size=${size}` : '/static/assets/os-icons/vinyl.webp';
};

export const mmss = (sec) => {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
};

// 长队列持久化到 IndexedDB（无 5MB QuotaExceededError 风险），自动兼容读取旧 localStorage 并平滑降级
function createIndexedDbQueueStore() {
  if (typeof indexedDB === 'undefined') return null;
  const DB_NAME = 'hakoniwa.music.idb';
  const STORE = 'kv';
  const RECORD_KEY = 'queue.v1';
  let dbPromise = null;
  const openDb = () => {
    if (dbPromise) return dbPromise;
    dbPromise = new Promise((resolve, reject) => {
      try {
        const req = indexedDB.open(DB_NAME, 1);
        req.onupgradeneeded = () => {
          const db = req.result;
          if (!db.objectStoreNames.contains(STORE)) db.createObjectStore(STORE);
        };
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error || new Error('idb open failed'));
      } catch (err) {
        reject(err);
      }
    });
    return dbPromise;
  };
  return {
    async load() {
      const db = await openDb();
      return await new Promise((resolve, reject) => {
        const tx = db.transaction(STORE, 'readonly');
        const req = tx.objectStore(STORE).get(RECORD_KEY);
        req.onsuccess = () => resolve(req.result || null);
        req.onerror = () => reject(req.error);
      });
    },
    async save(value) {
      const db = await openDb();
      return await new Promise((resolve, reject) => {
        const tx = db.transaction(STORE, 'readwrite');
        tx.objectStore(STORE).put(value, RECORD_KEY);
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
      });
    },
  };
}

// ============================================================================
// 全站唯一播放内核 + 助手自动接歌 + 对话点歌租约
// ============================================================================
const _webmNeedAt = new Map();
const engine = createMusicEngine({
  audio: new Audio(),
  storage: {
    getItem: (k) => localStorage.getItem(k),
    setItem: (k, v) => localStorage.setItem(k, v),
    removeItem: (k) => localStorage.removeItem(k),
  },
  queueStore: createIndexedDbQueueStore(),
  emit: () => window.dispatchEvent(new CustomEvent('nijika-music-change')),
  onProgress: (p) => window.dispatchEvent(new CustomEvent('nijika-music-progress', { detail: p })),
  scrobble: (id) => post(`/api/music/scrobble/${encodeURIComponent(id)}`).catch(() => {}),
  more: () => musicAuto.more(),
  prewarm: (song) => { fetch(`/api/music/online/prewarm/${encodeURIComponent(song.id)}`, { credentials: 'same-origin' }).catch(() => {}); },
  onSkipped: (song) => { try { toast(`《${song.title || '这首'}》这个音源放不了，跳到下一首`, 'error'); } catch { /* ignore */ } },
  report: (play) => fetch('/api/music/plays', {
    method: 'POST',
    credentials: 'same-origin',
    keepalive: true,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(play),
  }).then((r) => r.json()).then((j) => { if (j.hint) musicAuto.hint(j.hint); }).catch(() => {}),
  onSuspectDuration: (song) => {
    const id = song?.id;
    if (!id || String(id).startsWith('online:')) return;
    const t = Date.now();
    if ((_webmNeedAt.get(id) || 0) + 60_000 > t) return;
    _webmNeedAt.set(id, t);
    fetch(`/api/music/webm/need/${encodeURIComponent(id)}`, { method: 'POST', credentials: 'same-origin', keepalive: true }).catch(() => {});
  },
});
window.addEventListener('pagehide', () => engine.flush());
window.addEventListener('beforeunload', () => engine.flushSave());

export const musicAuto = createMusicAuto({
  engine,
  request: (body) => post('/api/music/continue', body),
  ask: (body) => post('/api/music/say', body),
  report: (id, body) => fetch(`/api/offers/${id}`, {
    method: 'POST',
    credentials: 'same-origin',
    keepalive: true,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }),
  album: (id) => api(`/api/music/album/${encodeURIComponent(id)}`),
  star: async (id, on) => {
    const r = await post(`/api/music/star/${encodeURIComponent(id)}`, { on });
    if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function') {
      window.dispatchEvent(new CustomEvent('hk-music-star-change', { detail: { id, starred: on } }));
    }
    return r;
  },
  bring: {
    start: () => post('/api/music/bring'),
    status: () => api('/api/music/brought'),
    announce: () => post('/api/music/brought/announce'),
    withdraw: (id) => post('/api/music/brought/withdraw', { song_id: id }),
    approve: (id) => post('/api/music/brought/approve', { id }),
    skip: (id) => post('/api/music/brought/skip', { id }),
    setSwitch: (on) => post('/api/music/bring/switch', { on }),
  },
  loadSwitch: () => api('/api/music/autocontinue'),
  saveSwitch: (on) => post('/api/music/autocontinue', { on }),
  notify: () => window.dispatchEvent(new CustomEvent('nijika-music-change')),
});
window.addEventListener('nijika-music-change', () => musicAuto.check());
window.addEventListener('nijika-music-progress', () => musicAuto.checkProgress?.());

export const musicSession = connectMusicSession(
  engine,
  post,
  () => window.dispatchEvent(new CustomEvent('nijika-open-music')),
  () => window.dispatchEvent(new CustomEvent('nijika-music-change')),
);

export const musicPlayer = {
  ...engine,
  queue: () => engine.snapshot().queue,
  index: () => engine.meta().index,
  playing: () => engine.meta().status === 'playing',
  has: () => Boolean(engine.current()),
  time: () => engine.progress().time,
  duration: () => engine.progress().duration,
  play: (songs, index = 0) => engine.command('play', { songs, index }),
  playNext: (song) => engine.command('play_next', { song }),
  toggle: () => engine.command('toggle'),
  next: () => engine.command('next'),
  prev: () => engine.command('previous'),
  seek: (fraction) => engine.command('seek', { seconds: fraction * engine.progress().duration }),
  jump: (index) => engine.command('jump', { index }),
  shuffle: (songs) => {
    const shuffled = [...songs];
    for (let i = shuffled.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [shuffled[i], shuffled[j]] = [shuffled[j], shuffled[i]];
    }
    return engine.command('play', { songs: shuffled });
  },
  playList: (songs, index = 0, { rest = null, shuffle = false } = {}) => {
    const before = engine.meta().epoch;
    const started = shuffle ? musicPlayer.shuffle(songs) : musicPlayer.play(songs, index);
    const epoch = engine.meta().epoch;
    if (!rest || epoch === before) return started;
    void (async () => {
      for (let fails = 0; fails < 3;) {
        let more;
        try { more = await rest(); fails = 0; } catch { fails++; await new Promise((ok) => setTimeout(ok, 1500 * fails)); continue; }
        if (!more?.length || engine.meta().epoch !== epoch) return;
        const done = await engine.command('extend', { songs: more, scatter: shuffle }, { expectedEpoch: epoch });
        if (!done?.ok) return;
      }
    })();
    return started;
  },
};

if ('mediaSession' in navigator) {
  for (const [name, action] of Object.entries({ play: 'resume', pause: 'pause', nexttrack: 'next', previoustrack: 'previous' })) {
    try { navigator.mediaSession.setActionHandler(name, () => engine.command(action)); } catch { /* ignore */ }
  }
  try { navigator.mediaSession.setActionHandler('seekto', (d) => engine.command('seek', { seconds: d.seekTime })); } catch { /* ignore */ }
  let lastMetaKey = '';
  let lastPlaybackState = '';
  window.addEventListener('nijika-music-change', () => {
    const s = engine.current();
    if (!s) return;
    try {
      const art = coverUrl(s, 512);
      const metaKey = `${s.id}|${s.title || ''}|${s.artist || ''}|${s.album || ''}|${art}`;
      if (metaKey !== lastMetaKey) {
        lastMetaKey = metaKey;
        navigator.mediaSession.metadata = new MediaMetadata({
          title: s.title,
          artist: s.artist,
          album: s.album,
          artwork: [{ src: art }],
        });
      }
      const nextState = musicPlayer.playing() ? 'playing' : 'paused';
      if (nextState !== lastPlaybackState) {
        lastPlaybackState = nextState;
        navigator.mediaSession.playbackState = nextState;
      }
    } catch { /* ignore */ }
  });
}
