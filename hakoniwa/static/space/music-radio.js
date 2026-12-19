// 全站唯一无限流电台控制器（2026-11-27）：
// 接管主私人电台、自动聚类主题电台、任意单曲起电台、一句话自然语言定调、无限续流与「不喜欢即刻转向」。
import { api, toast } from '../lib.js';

const post = (path, body, options = {}) => api(path, {
  ...options,
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body || {}),
});

const briefOf = (s) => (s ? {
  id: s.id || '',
  title: s.title || '',
  artist: s.artist || '',
  album: s.album || '',
} : null);

const STORAGE_KEY = 'hakoniwa.music.radio.v1';

const normText = (s) => String(s || '')
  .normalize('NFKC')
  .toLowerCase()
  .replace(/[\(（\[【][^\)）\]】]{1,40}[\)）\]】]/g, ' ')
  .replace(/[\s\p{P}\p{S}]+/gu, '');

const songSig = (s) => {
  if (!s) return '';
  const t = normText(s.title);
  const a = normText(s.artist);
  return t ? `${t}|${a}` : '';
};

export function createMusicRadio({ engine, storage = (typeof localStorage !== 'undefined' ? localStorage : null), notify = () => {}, prewarm = () => {}, request = post, get = api, showToast = toast }) {
  let active = false;
  let radioEpoch = -1;
  let station = { id: 'personal', title: '私人电台', kind: 'primary', tag: '无限漫游', covers: [] };
  let style; // 恢复队列时，未同步的风格由服务端读取，避免把界面默认值传成用户选择。
  let seed = null;
  let promptSpec = null;
  let sessionLiked = [];
  let sessionSkipped = [];
  let busy = false;
  let refilling = false;
  let refillPromise = null;
  let refillOwner = null;
  let selectionRevision = 0;
  let feedbackOwner = null;
  let styleRevision = 0, stylePending = false, styleReorderAbort = null;
  let styleWork = Promise.resolve();
  let refillBlockedUntil = 0;
  let stationsCache = null;
  let stationsAt = 0;
  let emitting = false;

  const emit = () => {
    if (emitting) return;
    emitting = true;
    try { notify(); } catch { /* ignore */ } finally { emitting = false; }
  };

  // Queue ownership survives pause/seek, while a pending station start must
  // also respect newer explicit transport commands. Volume/queue edits are quiet.
  const controlVersion = () => engine.controlVersion?.() ?? engine.meta().revision;
  const ownsQueue = (epoch) => engine.meta().epoch === epoch;
  const ownsSelection = (epoch, selection) => ownsQueue(epoch) && selectionRevision === selection;
  function clearRefill() {
    refillOwner = null; refilling = false; refillPromise = null;
    refillBlockedUntil = 0;
  }
  function beginSelection() {
    clearRefill();
    return ++selectionRevision;
  }
  const currentQueueIds = () => engine.snapshot().queue.map((x) => x.id).filter(Boolean);
  const currentQueueBriefs = (limit = 160) => engine.snapshot().queue.slice(-limit).map((x) => ({
    id: x.id || '',
    title: x.title || '',
    artist: x.artist || '',
  })).filter((x) => x.id || x.title);

  function saveState() {
    if (!storage) return;
    try {
      if (!active) {
        storage.removeItem?.(STORAGE_KEY);
        return;
      }
      storage.setItem?.(STORAGE_KEY, JSON.stringify({
        active: true,
        station,
        style,
        seed,
        promptSpec,
        savedAt: Date.now(),
      }));
    } catch { /* ignore */ }
  }

  function ensureLinearRepeat() {
    if (engine.meta().repeat && engine.meta().repeat !== 'off') {
      void engine.command('repeat', { mode: 'off' });
    }
  }

  function restoreFromQueue() {
    if (active) return true;
    const snap = engine.snapshot();
    const cur = snap.queue?.[snap.index];
    const tagged = cur?.radioStation || snap.queue?.find((x) => x?.radioStation)?.radioStation || '';
    // Older ordinary continuations were marked "auto". They never own a station.
    if (!tagged || tagged === 'auto') return false;
    try {
      const saved = storage ? JSON.parse(storage.getItem?.(STORAGE_KEY) || 'null') : null;
      if (saved?.station && (!saved.station.id || saved.station.id === tagged)) {
        station = saved.station;
        if (saved.promptSpec && saved.style) style = saved.style;
        seed = saved.seed || null;
        promptSpec = saved.promptSpec || null;
      } else {
        station = { id: tagged, title: tagged === 'personal' ? '私人电台' : '电台', kind: tagged === 'personal' ? 'primary' : 'theme', tag: '无限漫游', covers: [] };
      }
    } catch {
      station = { id: tagged, title: tagged === 'personal' ? '私人电台' : '电台', kind: 'primary', tag: '无限漫游', covers: [] };
    }
    radioEpoch = engine.meta().epoch;
    active = true;
    ensureLinearRepeat();
    emit();
    return true;
  }

  const stationSongs = (songs, stationId = station.id) => (Array.isArray(songs) ? songs : [])
    .filter(s => s?.id).map(s => ({ ...s, radioStation: stationId }));

  function filterFresh(songs) {
    const q = engine.snapshot().queue || [];
    const seenIds = new Set(q.map((x) => x?.id).filter(Boolean));
    const seenSigs = new Set(q.map(songSig).filter(Boolean));
    const out = [];
    for (const s of songs || []) {
      if (!s?.id || seenIds.has(s.id)) continue;
      const sig = songSig(s);
      if (sig && seenSigs.has(sig)) continue;
      seenIds.add(s.id);
      if (sig) seenSigs.add(sig);
      out.push(s);
    }
    return out;
  }

  function syncEpoch() {
    if (!active) {
      restoreFromQueue();
      return;
    }
    const ep = engine.meta().epoch;
    if (radioEpoch >= 0 && ep !== radioEpoch) {
      active = false;
      radioEpoch = -1;
      saveState();
      emit();
    }
  }

  async function loadStations(force = false) {
    if (stationsCache && !force && Date.now() - stationsAt < 180_000) return stationsCache;
    try {
      const r = await get('/api/music/radio/stations');
      if (r) {
        stationsCache = r;
        stationsAt = Date.now();
        if (r.style) style = r.style;
      }
      return stationsCache;
    } catch {
      return stationsCache;
    }
  }

  async function replaceUpcoming(songs, epoch, selection) {
    if (!songs?.length || !ownsSelection(epoch, selection)) return false;
    clearRefill(); // A selection response supersedes any interim background refill.
    const snap = engine.snapshot();
    if (!snap.queue.length || snap.index < 0) return false;
    // Only replace this station's generated entries. A manual copy is its own
    // queue entry; follow identity if playback/order changes between removals.
    const oldUpcoming = snap.queue.slice(snap.index + 1).filter(s => s.radioStation === station.id);
    for (const entry of oldUpcoming.reverse()) {
      if (!ownsSelection(epoch, selection)) return false;
      const current = engine.snapshot();
      const index = current.queue.indexOf(entry);
      if (index > current.index) await engine.command('remove', { index }, { expectedEpoch: epoch });
    }
    if (!ownsSelection(epoch, selection)) return false;
    const fresh = filterFresh(stationSongs(songs));
    if (fresh.length) {
      await engine.command('extend', { songs: fresh }, { expectedEpoch: epoch });
      prewarm(fresh[0]);
    }
    return fresh.length > 0;
  }

  async function start(stationId = 'personal', opts = {}) {
    if (busy) return false;
    const control = controlVersion();
    const isCurrent = () => controlVersion() === control;
    busy = true;
    emit();
    try {
      const targetStyle = opts.style || style;
      const body = {
        station: stationId,
        style: opts.style || undefined,
        seed: briefOf(opts.seed),
        prompt_spec: opts.promptSpec || undefined,
        now: briefOf(engine.current()),
        exclude: opts.refresh ? currentQueueIds().slice(-120) : [],
        exclude_songs: opts.refresh ? currentQueueBriefs(80) : [],
        session_liked: sessionLiked.slice(-8),
        session_skipped: sessionSkipped.slice(-16),
        count: 15,
        refresh: Boolean(opts.refresh),
      };
      const r = await request('/api/music/radio/next', body);
      if (!isCurrent()) return false;
      const list = stationSongs(r?.songs, r?.station?.id || stationId);
      if (!list.length) {
        showToast('这会儿没取到合适的歌，稍后再试', 'error');
        return false;
      }
      const done = await engine.command('play', { songs: list, index: 0 });
      if (done?.reason === 'superseded') return false;
      station = r.station || { id: stationId, title: opts.title || '私人电台', kind: 'primary', tag: '' };
      style = r.style || targetStyle;
      seed = opts.seed ? briefOf(opts.seed) : null;
      promptSpec = opts.promptSpec || null;
      sessionLiked = [];
      sessionSkipped = [];
      refillBlockedUntil = 0;
      ensureLinearRepeat();
      radioEpoch = engine.meta().epoch;
      active = true;
      saveState();
      if (list[1]) prewarm(list[1]);
      showToast(`${station.title} · 已开播`);
      return true;
    } catch (e) {
      if (!isCurrent()) return false;
      showToast(e?.message || '电台这会儿连不上', 'error');
      return false;
    } finally {
      busy = false;
      emit();
    }
  }

  async function startFromSong(song) {
    if (!song?.id || !song?.title) return false;
    if (busy) return false;
    let epoch = null;
    busy = true;
    emit();
    try {
      const sBrief = briefOf(song);
      station = { id: `song:${song.id}`, title: `《${song.title}》电台`, kind: 'song', tag: song.artist || '单曲电台', covers: [] };
      seed = sBrief;
      promptSpec = null;
      sessionLiked = [sBrief];
      sessionSkipped = [];
      // 先立刻开播这首歌，再并行拉后续同频电台流，体感零等待
      const done = await engine.command('play', { songs: [{ ...song, radioStation: station.id }], index: 0 });
      if (done?.reason === 'superseded') return false;
      ensureLinearRepeat();
      radioEpoch = engine.meta().epoch;
      active = true;
      refillBlockedUntil = 0;
      saveState();
      emit();
      epoch = radioEpoch;
      const r = await request('/api/music/radio/next', {
        station: station.id,
        seed: sBrief,
        now: sBrief,
        exclude: [song.id],
        exclude_songs: [sBrief],
        session_liked: [sBrief],
        count: 15,
      });
      if (!active || !ownsQueue(epoch) || radioEpoch !== epoch) return false;
      const list = filterFresh(stationSongs(r?.songs));
      if (list.length && ownsQueue(epoch)) {
        await engine.command('extend', { songs: list }, { expectedEpoch: epoch });
        if (list[0]) prewarm(list[0]);
      }
      showToast(`已开启《${song.title}》无限电台`);
      return true;
    } catch (e) {
      if (epoch !== null && !ownsQueue(epoch)) return false;
      showToast(e?.message || '单曲电台没启动成功', 'error');
      return false;
    } finally {
      busy = false;
      emit();
    }
  }

  async function tune(promptText) {
    const clean = String(promptText || '').trim();
    if (!clean || busy) return false;
    const control = controlVersion();
    const isCurrent = () => controlVersion() === control;
    busy = true;
    emit();
    try {
      const r = await request('/api/music/radio/tune', { prompt: clean });
      if (!isCurrent()) return false;
      const list = stationSongs(r?.songs, r?.station?.id || `prompt:${clean.slice(0, 40)}`);
      if (!list.length) {
        showToast('按这个描述没找到合适的歌，换个说法试试', 'error');
        return false;
      }
      const done = await engine.command('play', { songs: list, index: 0 });
      if (done?.reason === 'superseded') return false;
      station = r.station || { id: `prompt:${clean.slice(0, 40)}`, title: r.prompt_spec?.title || '定制电台', kind: 'prompt', tag: clean };
      style = r.style || r.prompt_spec?.style || style;
      seed = null;
      promptSpec = r.prompt_spec || { prompt: clean, title: station.title, style, queries: [clean] };
      sessionLiked = [];
      sessionSkipped = [];
      ensureLinearRepeat();
      radioEpoch = engine.meta().epoch;
      active = true;
      refillBlockedUntil = 0;
      saveState();
      if (list[1]) prewarm(list[1]);
      showToast(`${station.title} · 已开播`);
      return true;
    } catch (e) {
      if (!isCurrent()) return false;
      showToast(e?.message || '定调没成功，再试一次', 'error');
      return false;
    } finally {
      busy = false;
      emit();
    }
  }

  async function setStyle(nextStyle) {
    if (!nextStyle || (nextStyle === style && !stylePending)) return true;
    const version = ++styleRevision;
    const epoch = engine.meta().epoch;
    const selection = beginSelection();
    stylePending = true;
    // Do not cancel preference writes: the server could still commit them.
    // Only obsolete song selection is cancellable; writes remain ordered.
    styleReorderAbort?.abort();
    const run = styleWork.then(async () => {
      if (version !== styleRevision) return false;
      try {
        await request('/api/music/rec-style', { style: nextStyle });
        if (version !== styleRevision) return false;
        style = nextStyle;
        if (stationsCache) stationsCache.style = nextStyle;
        saveState();
        emit();
        if (active && ownsSelection(epoch, selection) && epoch === radioEpoch && !busy) {
          busy = true;
          const controller = new AbortController();
          styleReorderAbort = controller;
          emit();
          try {
            const r = await request('/api/music/radio/next', {
              station: station.id,
              style,
              seed,
              prompt_spec: promptSpec,
              now: briefOf(engine.current()),
              exclude: currentQueueIds().slice(0, engine.meta().index + 1),
              session_liked: sessionLiked.slice(-8),
              session_skipped: sessionSkipped.slice(-16),
              count: 12,
              refresh: true,
            }, { signal: controller.signal });
            await replaceUpcoming(r?.songs || [], epoch, selection);
          } finally {
            if (styleReorderAbort === controller) styleReorderAbort = null;
            busy = false;
            emit();
          }
        }
        return true;
      } catch {
        if (version === styleRevision) showToast('推荐风格没改成，稍后再试', 'error');
        return false;
      } finally {
        if (version === styleRevision) stylePending = false;
      }
    });
    styleWork = run;
    return run;
  }

  async function refill(force = false) {
    syncEpoch();
    if (refillOwner && !ownsQueue(refillOwner.epoch)) {
      refillOwner = null; refilling = false; refillPromise = null;
    }
    if (!active || busy || (feedbackOwner && ownsSelection(feedbackOwner.epoch, feedbackOwner.selection))) return false;
    if (refilling || refillPromise) return force && refillPromise ? refillPromise : false;
    if (!force && Date.now() < refillBlockedUntil) return false;
    const m = engine.meta();
    if (m.epoch !== radioEpoch) { active = false; saveState(); emit(); return false; }
    const remaining = m.queueLength - 1 - m.index;
    if (!force && remaining > 4) return false;
    const owner = { epoch: m.epoch, selection: selectionRevision };
    refillOwner = owner;
    const isCurrent = () => refillOwner === owner && active
      && ownsSelection(owner.epoch, owner.selection) && radioEpoch === owner.epoch;
    refilling = true;
    const run = (async () => {
      try {
        const r = await request('/api/music/radio/next', {
          station: station.id,
          style,
          seed,
          prompt_spec: promptSpec,
          now: briefOf(engine.current()),
          exclude: currentQueueIds().slice(-600),
          exclude_songs: currentQueueBriefs(160),
          session_liked: sessionLiked.slice(-8),
          session_skipped: sessionSkipped.slice(-16),
          count: 10,
          refresh: false,
          bypass_cache: Boolean(force),
        });
        if (!isCurrent()) return false;
        if (!style && r?.style) style = r.style;
        const list = filterFresh(stationSongs(r?.songs));
        if (!list.length) {
          refillBlockedUntil = Date.now() + 30_000;
          return false;
        }
        const done = await engine.command('extend', { songs: list }, { expectedEpoch: owner.epoch });
        if (!done?.ok) refillBlockedUntil = Date.now() + 15_000;
        if (list[0]) prewarm(list[0]);
        return Boolean(done?.ok);
      } catch {
        if (!isCurrent()) return false;
        refillBlockedUntil = Date.now() + 15_000;
        return false;
      } finally {
        if (refillOwner === owner) {
          refillOwner = null; refilling = false; refillPromise = null;
          emit();
        }
      }
    })();
    refillPromise = run;
    emit();
    return run;
  }

  async function refreshUpcoming() {
    if (!active) return start(station.id, { style, seed, promptSpec, refresh: true });
    if (busy) return false;
    const epoch = engine.meta().epoch;
    const selection = beginSelection();
    busy = true;
    emit();
    try {
      const r = await request('/api/music/radio/next', {
        station: station.id,
        style,
        seed,
        prompt_spec: promptSpec,
        now: briefOf(engine.current()),
          exclude: currentQueueIds().slice(-600),
          exclude_songs: currentQueueBriefs(160),
          session_liked: sessionLiked.slice(-8),
          session_skipped: sessionSkipped.slice(-16),
          count: 12,
          refresh: true,
        });
        const ok = await replaceUpcoming(r?.songs || [], epoch, selection);
      if (ok) showToast('已换一批接下来的电台曲目');
      return ok;
    } catch (e) {
      if (!ownsSelection(epoch, selection)) return false;
      showToast(e?.message || '换一批失败，稍后再试', 'error');
      return false;
    } finally {
      busy = false;
      emit();
    }
  }

  function noteSkipped(song) {
    if (!song?.id) return;
    if (!sessionSkipped.some((x) => x.id === song.id)) {
      sessionSkipped = [...sessionSkipped.slice(-19), briefOf(song)];
    }
  }

  async function dislikeCurrent() {
    const cur = engine.current();
    if (!cur?.id) return false;
    const sBrief = briefOf(cur);
    noteSkipped(cur);
    const wasRadio = active && engine.meta().epoch === radioEpoch;
    const snapBefore = engine.snapshot();
    const selection = beginSelection();
    const owner = { epoch: snapBefore.epoch, selection };
    feedbackOwner = owner;
    try {
      return await applyDislike(sBrief, wasRadio, snapBefore, selection);
    } finally {
      if (feedbackOwner === owner) feedbackOwner = null;
      emit();
    }
  }

  async function applyDislike(cur, wasRadio, snapBefore, selection) {
    const { index: curIdx, epoch } = snapBefore;
    const dislikedEntry = snapBefore.queue[curIdx];
    const skipped = new Set(sessionSkipped.map(s => s.id));
    const anchor = snapBefore.queue.slice(0, curIdx).reverse()
      .find(s => s.id.startsWith('online:youtube:') && !skipped.has(s.id));

    // 先发出反馈，再切歌。换队只让旧回复失效，不丢掉这次点击。
    const feedback = request('/api/music/radio/feedback', {
      action: 'dislike',
      song: cur,
      feedback_only: !wasRadio,
      anchor: wasRadio ? briefOf(anchor) : null,
      station: wasRadio ? station.id : 'personal',
      style,
      seed: wasRadio ? seed : null,
      prompt_spec: wasRadio ? promptSpec : null,
      exclude: currentQueueIds().slice(-600).filter(id => id !== cur.id),
      exclude_songs: currentQueueBriefs(160),
      session_liked: sessionLiked.slice(-8),
      session_skipped: sessionSkipped.slice(-20),
    }).catch(() => null);

    // 有下一首就立即播。已经到队尾则先停住，避免拿被否的歌续播。
    if (curIdx + 1 < snapBefore.queue.length) {
      await engine.command('next');
      if (!ownsQueue(epoch)) return false;
      const removeIndex = engine.snapshot().queue.indexOf(dislikedEntry);
      if (removeIndex >= 0) await engine.command('remove', { index: removeIndex }, { expectedEpoch: epoch });
    } else {
      await engine.command('pause');
      if (!wasRadio) {
        const control = controlVersion();
        await feedback;
        if (!ownsSelection(epoch, selection) || controlVersion() !== control) return false;
        await engine.command('next');
      }
    }

    showToast(`已跳过《${cur.title || '这首'}》，减少此类推荐`, 'ok', {
      action: {
        label: '撤销',
        run: async () => {
          try {
            await request('/api/music/avoid', { song_id: cur.id, title: cur.title || '', artist: cur.artist || '', on: false });
            sessionSkipped = sessionSkipped.filter((x) => x.id !== cur.id);
            showToast('已撤销');
          } catch { /* ignore */ }
        },
      },
    });

    const control = controlVersion();
    // 只让最新一次反馈重排它自己的电台。
    try {
      const r = await feedback;
      if (wasRadio && active && ownsSelection(epoch, selection) && radioEpoch === epoch && Array.isArray(r?.songs) && r.songs.length) {
        if (curIdx + 1 >= snapBefore.queue.length) {
          // 刚巧是最后一首：直接切到新队列第一首
          clearRefill();
          const fresh = filterFresh(stationSongs(r.songs));
          if (fresh.length) {
            await engine.command('extend', { songs: fresh }, { expectedEpoch: epoch });
            if (ownsSelection(epoch, selection) && controlVersion() === control) await engine.command('next');
          }
        } else {
          await replaceUpcoming(r.songs, epoch, selection);
        }
      }
    } catch { /* 网络失败也不影响已经切歌 */ }
    return true;
  }

  function noteLiked(song) {
    if (!song?.id) return;
    if (!sessionLiked.some((x) => x.id === song.id)) {
      sessionLiked = [...sessionLiked.slice(-11), briefOf(song)];
    }
  }

  function currentStation() {
    const cur = engine.current();
    return active && cur?.radioStation === station.id && cur.radioTag
      ? { ...station, tag: cur.radioTag } : station;
  }

  function sync() {
    syncEpoch();
    if (active && engine.meta().status === 'playing') {
      void refill(false);
    }
  }

  return {
    loadStations,
    restoreFromQueue,
    start,
    startFromSong,
    tune,
    setStyle,
    refill,
    refreshUpcoming,
    dislikeCurrent,
    noteLiked,
    noteSkipped,
    sync,
    state: () => ({
      active,
      station: currentStation(),
      style: style || 'balanced',
      seed,
      promptSpec,
      busy,
      refilling,
      stations: stationsCache?.stations || [],
      styles: stationsCache?.styles || [],
    }),
  };
}
