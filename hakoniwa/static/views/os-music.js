// ★ 音栖 · 全站唯一播放内核门面（共享单例）：
// 导出 musicPlayer / musicAuto / musicSession / coverUrl / mmss，供新空间听歌页、顶栏迷你浮层与放映厅共用。
import { el, api, toast } from '../lib.js';
import { createMusicEngine } from './music-engine.js';
import { connectMusicSession } from './music-session.js';
import { createMusicAuto } from './music-auto.js';
import { createMusicRadio } from '../space/music-radio.js';
import { isNonSongTrack, filterPlayableList } from '../space/music-library-list.js';

const post = (path, body) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });

// 挂顶栏迷你浮层与共享歌词/滑杆样式表（打包态已并入 boot-*.css；仅独立脱离新空间挂载时补挂）
(() => {
  if (typeof document === 'undefined') return;
  if (document.getElementById('hk-dist-manifest')) return;
  if (document.querySelector('link[data-os-music-css], link[data-hk-css="/static/os-music.css"]')) return;
  const v = new URL(import.meta.url).search;
  document.head.append(el('link', { rel: 'stylesheet', href: `/static/os-music.css${v}`, 'data-os-music-css': '1', 'data-hk-css': '/static/os-music.css' }));
})();

export const coverUrl = (target, size = 300) => {
  const id = typeof target === 'object' && target
    ? (target.coverArt || target.imageId || (target.id && String(target.id).startsWith('online:') ? target.id : (target.albumId ? `al-${target.albumId}` : (target.id ? `mf-${target.id}` : ''))))
    : target;
  return id ? `/api/music/cover/${encodeURIComponent(id)}?size=${size}` : '/static/nijika/os_card_vinyl_deck.webp';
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
  let dbPromise = null, connection = null;
  const discard = (db) => {
    if (connection === db) { connection = null; dbPromise = null; }
    try { db.close(); } catch { /* already closed */ }
  };
  const openDb = () => {
    if (dbPromise) return dbPromise;
    const pending = new Promise((resolve, reject) => {
      let settled = false;
      const fail = (error) => {
        if (settled) return;
        settled = true; clearTimeout(timer); reject(error);
      };
      const timer = setTimeout(() => fail(new Error('idb open timed out')), 3000);
      try {
        const req = indexedDB.open(DB_NAME, 1);
        req.onupgradeneeded = () => {
          if (settled) { req.transaction?.abort(); return; }
          const db = req.result;
          if (!db.objectStoreNames.contains(STORE)) db.createObjectStore(STORE);
        };
        req.onsuccess = () => {
          const db = req.result;
          // A late success must not resurrect a timed-out connection.
          if (settled) { db.close(); return; }
          settled = true; clearTimeout(timer); connection = db;
          db.onclose = () => discard(db);
          db.onversionchange = () => discard(db);
          resolve(db);
        };
        req.onerror = () => fail(req.error || new Error('idb open failed'));
        req.onblocked = () => fail(new Error('idb open blocked'));
      } catch (error) { fail(error); }
    });
    dbPromise = pending;
    pending.catch(() => { if (dbPromise === pending) dbPromise = null; });
    return pending;
  };
  const transact = async (mode, operation) => {
    for (let attempt = 0; attempt < 2; attempt++) {
      let db;
      try {
        db = await openDb();
        return await new Promise((resolve, reject) => {
          let tx, result, settled = false;
          const finish = (error) => {
            if (settled) return;
            settled = true; clearTimeout(timer);
            if (error) reject(error); else resolve(result);
          };
          const timer = setTimeout(() => {
            finish(new Error('idb transaction timed out'));
            try { tx?.abort(); } catch { /* already finished */ }
          }, 10000);
          try {
            tx = db.transaction(STORE, mode);
            tx.oncomplete = () => finish();
            tx.onerror = () => finish(tx.error || new Error('idb transaction failed'));
            tx.onabort = () => finish(tx.error || new Error('idb transaction aborted'));
            const req = operation(tx.objectStore(STORE));
            req.onsuccess = () => { result = req.result; };
          } catch (error) { finish(error); }
        });
      } catch (error) {
        // Retry only a transient open failure or a connection that cannot
        // start a transaction. Neither can duplicate a committed write.
        const retryable = db ? error?.name === 'InvalidStateError' : ['UnknownError', 'AbortError'].includes(error?.name);
        if (attempt || !retryable) throw error;
        if (db) discard(db);
      }
    }
  };
  return {
    async load() { return (await transact('readonly', store => store.get(RECORD_KEY))) || null; },
    async save(value) { await transact('readwrite', store => store.put(value, RECORD_KEY)); },
  };
}

// ============================================================================
// 全站唯一播放内核 + 虹夏自动接歌 + 对话点歌租约
// ============================================================================
const _webmNeedAt = new Map();
const _prewarmedAt = new Map();
const _presentedSent = new Set();
const PREWARM_TTL_MS = 5 * 60_000;

/** 仅在推荐曲目行真实渲染出来或曲目实际开始加载/播放时幂等上报呈现（绝不在生成阶段或4封面入口卡片调用）。 */
export function reportRecPresented(songs) {
  const list = Array.isArray(songs) ? songs : (songs ? [songs] : []);
  const items = [];
  for (const s of list) {
    const batch = typeof s?.recBatch === 'string' ? s.recBatch.trim() : '';
    const sid = typeof s?.id === 'string' ? s.id.trim() : '';
    if (!batch || !sid) continue;
    const key = `${batch}\t${sid}`;
    if (_presentedSent.has(key)) continue;
    if (_presentedSent.size >= 512) _presentedSent.delete(_presentedSent.values().next().value);
    _presentedSent.add(key);
    items.push({ batch, song_id: sid });
    if (items.length >= 50) break;
  }
  if (!items.length || typeof fetch !== 'function') return;
  fetch('/api/music/recs/presented', {
    method: 'POST',
    credentials: 'same-origin',
    keepalive: true,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ items }),
  }).catch(() => {});
}
function triggerOnlinePrewarm(song) {
  const id = song?.id;
  if (!id || !String(id).startsWith('online:')) return;
  const nowMs = Date.now();
  if ((_prewarmedAt.get(id) || 0) + PREWARM_TTL_MS > nowMs) return;
  if (_prewarmedAt.size >= 128) _prewarmedAt.delete(_prewarmedAt.keys().next().value);
  _prewarmedAt.set(id, nowMs);
  fetch(`/api/music/online/prewarm/${encodeURIComponent(id)}`, { credentials: 'same-origin' })
    .then((r) => (r.ok ? r.json() : null))
    .then((j) => {
      if (!j?.ok) _prewarmedAt.delete(id);
    })
    .catch(() => {
      _prewarmedAt.delete(id);
    });
}
function prewarmQueueLookahead(eng) {
  try {
    const snap = eng.snapshot();
    const q = snap.queue || [];
    const idx = snap.index;
    if (idx < 0 || !q.length) return;
    // 暂停恢复态提前预热当前首（点播放零等待）；播放/切歌态顺带预热后两首在线歌
    if (snap.status === 'paused') triggerOnlinePrewarm(q[idx]);
    for (let step = 1; step <= 2; step++) {
      const cand = q[idx + step];
      if (cand) triggerOnlinePrewarm(cand);
    }
  } catch { /* ignore */ }
}
const engine = createMusicEngine({
  audio: new Audio(),
  storage: {
    getItem: (k) => localStorage.getItem(k),
    setItem: (k, v) => localStorage.setItem(k, v),
    removeItem: (k) => localStorage.removeItem(k),
  },
  queueStore: createIndexedDbQueueStore(),
  onPersistenceError: () => toast('播放列表暂时保存不了，刷新后可能会丢失', 'error'),
  emit: () => window.dispatchEvent(new CustomEvent('nijika-music-change')),
  onProgress: (p) => window.dispatchEvent(new CustomEvent('nijika-music-progress', { detail: p })),
  scrobble: (s) => post(`/api/music/scrobble/${encodeURIComponent(s.id)}`, { title: s.title || '', artist: s.artist || '', duration: s.duration || null }).catch(() => {}),
  more: () => (musicRadio.state().active ? musicRadio.refill(true) : musicAuto.more()),
  prewarm: (song) => triggerOnlinePrewarm(song),
  shouldExcludeOnShuffle: isNonSongTrack,
  onSkipped: (song) => { try { toast(`《${song.title || '这首'}》这个音源放不了，跳到下一首`, 'error'); } catch { /* ignore */ } },
  report: (play) => fetch('/api/music/plays', {
    method: 'POST',
    credentials: 'same-origin',
    keepalive: true,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(play),
  }).then((r) => r.json()).then((j) => {
    if (j?.outcome === 'skipped' && play?.song?.id) musicRadio.noteSkipped(play.song);
  }).catch(() => {}),
  sourceDurationFor: async (song, { signal } = {}) => {
    const r = await fetch(`/api/music/song/${encodeURIComponent(song.id)}/source-duration`, { credentials: 'same-origin', signal });
    return r.ok ? r.json() : null;
  },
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

let isRadioBusy = () => false;

export const musicAuto = createMusicAuto({
  engine,
  suspendContinue: () => isRadioBusy(),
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
export const musicRadio = createMusicRadio({
  engine,
  notify: () => window.dispatchEvent(new CustomEvent('nijika-music-change')),
  prewarm: (song) => triggerOnlinePrewarm(song),
});
musicRadio.restoreFromQueue();
isRadioBusy = () => {
  const rs = musicRadio.state();
  return Boolean(rs.active || rs.busy);
};
window.addEventListener('hk-music-star-change', (e) => {
  const d = e?.detail;
  if (d?.starred) {
    const cur = engine.current();
    if (cur && (cur.id === d.id || cur.id === d.onlineId)) musicRadio.noteLiked(cur);
  }
});
window.addEventListener('nijika-music-change', () => {
  musicRadio.sync();
  musicAuto.check();
  prewarmQueueLookahead(engine);
  const snap = engine.meta();
  if (snap.song?.recBatch && (snap.status === 'playing' || snap.status === 'loading')) {
    reportRecPresented([snap.song]);
  }
});
setTimeout(() => prewarmQueueLookahead(engine), 300);
window.addEventListener('nijika-music-progress', () => musicAuto.checkProgress?.());

export const musicSession = connectMusicSession(
  engine,
  post,
  () => window.dispatchEvent(new CustomEvent('nijika-open-music')),
  () => window.dispatchEvent(new CustomEvent('nijika-music-change')),
);

// 这几首是从哪儿点开的（search 自己搜的 / library 曲库 / playlist 歌单 / album 专辑 / online 在线音乐）。
// 记在歌上，放完一首报上去，听歌记录才分得清「他自己挑的」和「推荐推给他的」。没说是哪儿的不标；
// 歌上已经标了来处的（推荐推来的）不动它，由引擎按它自己的来处算。
const fromSource = (songs, source) => (typeof source === 'string' && source
  ? songs.map((s) => (s && typeof s === 'object' && !s.playSource ? { ...s, playSource: source } : s)) : songs);

const segmentModuleUrl = new URL('../space/music-segment-controller.js', import.meta.url);
const segmentRevision = new URL(import.meta.url).searchParams.get('v');
if (segmentRevision) segmentModuleUrl.searchParams.set('v', segmentRevision);
let segmentController = null, segmentLoad = null, segmentFailures = 0;
export const musicSegment = {
  get state() { return segmentController?.state ?? null; },
  markA: () => segmentController?.markA() ?? false,
  markB: () => segmentController?.markB() ?? false,
  clear: () => segmentController?.clear(),
  load() {
    if (segmentController) return Promise.resolve();
    if (!segmentLoad) {
      const bundled = typeof document !== 'undefined' && Boolean(document.getElementById('hk-dist-manifest'));
      const url = new URL(segmentModuleUrl);
      if (segmentFailures) url.searchParams.set('retry', String(segmentFailures));
      segmentLoad = (bundled ? import('../space/music-segment-controller.js') : import(url.href)).then(({ createSegmentController }) => {
        segmentController = createSegmentController({
          audio: engine.audio,
          revision: () => engine.current() ? engine.loadVersion() : 0,
          duration: () => engine.progress().duration,
          onChange: () => window.dispatchEvent(new Event('hk-music-segment-change')),
        });
      }).catch(error => {
        segmentFailures++;
        throw error;
      }).finally(() => { segmentLoad = null; });
    }
    return segmentLoad;
  },
};

window.addEventListener('nijika-music-change', () => {
  if (engine.meta().sleep?.afterSong && musicSegment.state?.b != null) musicSegment.clear();
});

export const musicPlayer = {
  ...engine,
  queue: () => engine.snapshot().queue,
  index: () => engine.meta().index,
  playing: () => engine.meta().status === 'playing',
  has: () => Boolean(engine.current()),
  time: () => engine.progress().time,
  duration: () => engine.progress().duration,
  play: (songs, index = 0, source) => engine.command('play', { songs: fromSource(songs, source), index }),
  playInsert: (song, source) => engine.command('play_now', { song: fromSource([song], source)[0] }),
  replaceSong: (targetId, song, source) => engine.command('replace_song', { targetId, song: fromSource([song], source)[0] }),
  playNext: (song, source) => engine.command('play_next', { song: fromSource([song], source)[0] }),
  toggle: () => engine.command('toggle'),
  next: () => engine.command('next'),
  prev: () => engine.command('previous'),
  seek: (fraction) => engine.command('seek', { seconds: fraction * engine.progress().duration }),
  jump: (index) => engine.command('jump', { index }),
  shuffle: (songs, source) => {
    const raw = fromSource(Array.isArray(songs) ? songs : [], source);
    const playable = filterPlayableList(raw).list;
    const shuffled = [...playable];
    for (let i = shuffled.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [shuffled[i], shuffled[j]] = [shuffled[j], shuffled[i]];
    }
    return engine.command('play', { songs: shuffled, shuffled: true, unshuffledSongs: raw });
  },
  playList: (songs, index = 0, { rest = null, shuffle = false, source } = {}) => {
    const before = engine.meta().epoch;
    const started = shuffle ? musicPlayer.shuffle(songs, source) : musicPlayer.play(songs, index, source);
    const epoch = engine.meta().epoch;
    if (!rest || epoch === before) return started;
    void (async () => {
      for (let fails = 0; fails < 3;) {
        let more;
        try { more = await rest(); fails = 0; } catch { fails++; await new Promise((ok) => setTimeout(ok, 1500 * fails)); continue; }
        if (!more?.length || engine.meta().epoch !== epoch) return;
        const done = await engine.command('extend', { songs: fromSource(more, source), scatter: shuffle || engine.meta().shuffled }, { expectedEpoch: epoch });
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
