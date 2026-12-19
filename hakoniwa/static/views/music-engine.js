// UI and agent commands share this player. No character or model dependency.
// 听歌历史（2026-11-10）：一次播放结束时（放完、换歌、关页面）用 report 报一条，听完还是切掉由服务端按秒数判。
// 队列里的歌带 by:'nijika' 表示是虹夏排的；command 的 by 选项说明这次操作是谁做的（user / nijika / auto）。
// 队列的样子：不设首数上限，切到队列里别的歌也不剪掉前面放过的（2026-11-18 起；原来放过的只留最近 20 首、最多 2000 首）。
// 用户「加到最后」的歌排在队尾她自动接的那一段前面，所以她接的总是最后才轮到。
// 存到本地：队列变了才写整条（换歌、排歌、撤销这些操作），放的时候每 2 秒只写进度，长队列也不卡。用户点了她给的选项（排同专辑、换方向、听听她带来的）时，那几首接在正在放的后面，这是用户自己要的。
// more：队列放完又没开循环时问一声外面还有没有要接的（返回 true 表示已经加进队列了），等的时候 snapshot().extending 是 true。
// epoch：整个队列被换掉、清空、撤销，或她排的被撤掉时加一；她挑好的那批用 expectedEpoch 对一下，对不上就不加。暂停、切歌、拖进度、调音量不动它。
// 在线歌曲（id 以 online: 开头）：取播放地址要过远端网关，慢的时候十几秒，所以单独给一个更长的超时（onlineTimeout）；
// 放不了就自动跳到下一首并用 onSkipped 告诉外面，连续跳了 maxSkips 首还不行就停下。曲库里的歌不走这条，行为照旧。
// prewarm：一首歌真正出声后，把队列里下一首在线歌交给外面预先取播放地址，切歌时就不用再等。
export function createMusicEngine({ audio, storage, queueStore = null, emit = () => {}, onProgress = () => {}, scrobble = () => {}, report = () => {}, playTimeout = 12000,
  uid = () => crypto.randomUUID(), more = null, now = () => Date.now(), saveDebounceMs = 400,
  onSuspectDuration = null, onlineTimeout = 25000, maxSkips = 3, onSkipped = null, prewarm = null,
  shouldExcludeOnShuffle = null, sourceDurationFor = null, onPersistenceError = null }) {
  const key = 'hakoniwa.music.v1', posKey = 'hakoniwa.music.v1.pos';
  let queue = Object.freeze([]), idx = -1, revision = 0, queueVersion = 0, generation = 0, epoch = 0, extending = false, status = 'idle', error = '';
  let sleep = null;      // 睡眠定时：{at: 到点的时间戳} 或 {afterSong: true}（放完这首就停）；不跨刷新
  let repeat = 'off', shuffled = false, unshuffledQueue = null, undo = null, restoreTime = null, lastSaved = 0, listened = 0, lastTime = 0, reported = false, play = null, cause = 'user';
  let measuredDuration = null; // Verified for this load only, never reused from a queue snapshot.
  let durationProbe = null;
  let suspectedId = '';      // 这首已经催过 WebM，换歌再清
  let controlRevision = 0; // Explicit transport intent, separate from automatic advancement.
  let playAttempt = 0; // Playback lifetime is independent of queue/settings revisions.
  let loadSeq = 0, skippedSeq = -1, skipStreak = 0, warmedSeq = -1;
  let hydrated = false, restoring = false, hydrating = Boolean(queueStore);
  let saveTimer = null, saveDirty = false;
  let persistSeq = 0, pendingPersist = null, saveWarning = false;
  const setQueue = (next) => { queue = Object.freeze(next); queueVersion++; };
  const durationTol = (cat) => Math.max(2, cat * 0.02);
  const isOnline = (s) => Boolean(s && typeof s.id === 'string' && s.id.startsWith('online:'));
  /** 正在放的在线歌放不了：跳到下一首。返回 true 表示已经在跳了；同一次加载只跳一次（play() 失败和 error 事件可能都来）。 */
  function skipBroken(seq) {
    const s = current();
    if (!isOnline(s) || seq !== loadSeq || skippedSeq === seq) return false;
    if (idx + 1 >= queue.length) return false;
    if (skipStreak >= maxSkips) {
      skipStreak = 0; skippedSeq = seq; pausePlayback();
      status = 'error'; error = `连续 ${maxSkips} 首在线歌曲都放不了，先停在这里`; change();
      return true;
    }
    skippedSeq = seq; skipStreak++;
    try { onSkipped?.({...s}, skipStreak); } catch { /* ignore */ }
    cause = 'auto'; idx++;
    void load();
    return true;
  }
  const current = () => queue[idx] || null;
  const herTail = () => { let i = queue.length; while (i - 1 > idx && queue[i - 1].by === 'nijika') i--; return i; };   // 队尾她接的那一段从哪开始
  // who 不传：保留已有的标记（从本地恢复队列时）；传了：这批歌是谁排的就标成谁
  // recBatch / recSurface：这一首是她哪一批、从哪个入口推来的（服务端写在歌上的）
  // playSource：这一次是从哪儿点开的。页面点开的由页面标（曲库、歌单、搜索…）；推荐推来的歌没标时按它的来处算（电台、今日精选、新发现）
  const clean = (s, who) => s && typeof s.id === 'string' && !/\.\./.test(s.id)
    && /^(?:[\w.-]{1,96}|online:[a-z0-9_-]{2,24}:[A-Za-z0-9_\-.|=]{1,120})$/.test(s.id)
    ? {...Object.fromEntries(['id','title','artist','artistId','album','albumId','onlineAlbumId','coverArt','onlineCover','suffix','duration','starred','provider','sourceLabel','online','reasonTag','radioStation'].filter(k => s[k] !== undefined).map(k => [k,s[k]])),
       ...Object.fromEntries(['recBatch','recSurface','playSource','radioTag'].filter(k => typeof s[k] === 'string' && s[k]).map(k => [k,s[k].slice(0, 64)])),
       ...(typeof s.playSource !== 'string' && typeof s.recSurface === 'string' && s.recSurface
          ? {playSource: s.recSurface === 'pick' ? 'nijika' : s.recSurface} : {}),   // 她排进来接着放的（对话里让她排的、快放完时她续的）都算她排的
       coverArt: s.coverArt || (s.id.startsWith('online:') ? s.id : (s.albumId ? `al-${s.albumId}` : `mf-${s.id}`)),
       ...((who ?? s.by) === 'nijika' ? {by:'nijika', ...(typeof s.why === 'string' && s.why ? {why: s.why.slice(0,80)} : {})} : {})} : null;   // why：她排这首的理由
  // Safari/WKWebView 放未换好的 Ogg 时常估错时长（ref/ref）：曲库秒数可信时，和 audio.duration 差太多就用曲库的，并通知外面催 WebM
  function resolvedDuration(song, audioDur) {
    const catalog = Number(song?.duration);
    const a = Number(audioDur);
    const reference = measuredDuration ?? catalog;
    const hasCat = Number.isFinite(reference) && reference > 0;
    const hasA = Number.isFinite(a) && a > 0;
    const estimated = isOnline(song) || !song?.suffix || ['ogg','oga','opus'].includes(song.suffix.toLowerCase());
    if (estimated && hasCat && hasA && Math.abs(a - reference) > durationTol(reference)) {
      if (onSuspectDuration && song?.id && suspectedId !== song.id) {
        suspectedId = song.id;
        try { onSuspectDuration(song, a, reference); } catch { /* ignore */ }
      }
      return reference;
    }
    if (measuredDuration !== null) return measuredDuration;
    if (hasA) return a;
    return hasCat ? reference : 0;
  }
  function begin(position = 0) {
    const song = current();
    play = song ? {id: uid(), song, startedBy: cause, started: false, startedAt: 0, resumed: position > 5} : null;
  }
  function finish(reason) {
    const p = play; play = null;
    if (!p || !p.started) return;
    // 音频已经停在结尾就是放完了，不管是谁触发的收尾（2026-11-10 线上有一条放完的被记成了换歌）
    if (reason === 'changed' && audio.ended) reason = 'ended';
    if (p.mvEnded) reason = 'ended';      // MV 看完了：这首算放完（credit），不管后来是换歌还是关页面收的尾
    const duration = resolvedDuration(p.song, audio.duration);
    try { report({play_id: p.id, song: Object.fromEntries(['id','title','artist','album','albumId','duration'].map(k => [k,p.song[k]])),
      listened: Math.round(listened*10)/10, position: p.mvEnded ? duration : audio.currentTime || 0, duration, reason,
      resumed: p.resumed, queued_by: p.song.by === 'nijika' ? 'nijika' : 'user', started_by: p.startedBy, started_ms: p.startedAt,
      play_source: typeof p.song.playSource === 'string' ? p.song.playSource : '', rec_batch: typeof p.song.recBatch === 'string' ? p.song.recBatch : ''}); } catch {}   // 这一听是从哪儿来的、属于她哪一批
  }
  // Some media implementations can report a late clock tick beyond the
  // actual duration. Bound user-facing timeline/lyrics, not playback statistics.
  const timelinePosition = (duration) => {
    const raw = Number(restoreTime ?? audio.currentTime);
    const time = Number.isFinite(raw) ? Math.max(0, raw) : 0;
    return duration > 0 ? Math.min(time, duration) : time;
  };
  const progress = () => {
    const s = current();
    const duration = resolvedDuration(s, audio.duration);
    const time = timelinePosition(duration);
    return {
      time, position: time, duration, playing: status === 'playing', status,
      songId: s?.id || '', index: idx, listened: Math.round(listened * 10) / 10,
    };
  };
  const meta = () => {
    const s = current();
    const duration = resolvedDuration(s, audio.duration);
    return {
      index: idx, song: s, revision, queueVersion, queueLength: queue.length, status, error,
      position: timelinePosition(duration), duration,
      volume: audio.volume, repeat, shuffled, canUndo: Boolean(undo), extending, epoch,
      sleep: sleep ? { ...sleep } : null, listened: Math.round(listened * 10) / 10,
    };
  };
  // 共享浅冻结队列引用，不再每次深拷贝数千首歌
  const snapshot = () => ({ queue, ...meta() });
  const playbackPosition = () => restoreTime ?? (Number.isFinite(audio.currentTime) ? Math.max(0, audio.currentTime) : 0);
  const where = () => ({ index: idx, id: current()?.id || '', position: playbackPosition(), savedAt: now() });
  function seekTo(seconds) {
    if (audio.readyState === 0) {
      // The catalogue duration is a display fallback, not a confirmed seek bound.
      restoreTime = Math.max(0, seconds);
      endedSeq = -1;
      return;
    }
    const duration = resolvedDuration(current(), audio.duration);
    const target = Math.max(0, duration > 0 ? Math.min(duration, seconds) : seconds);
    // A pending seek is an explicit value, including zero. Every seek replaces
    // restoration, so late metadata cannot undo the user's latest intent.
    restoreTime = target;
    if (duration <= 0 || target < duration) endedSeq = -1;
    try {
      audio.currentTime = target;
      if (audio.readyState !== 0) restoreTime = null;
    } catch { /* metadata will retry the pending seek */ }
    lastTime = target;
  }
  function writeLocalSnapshot(payload) {
    if (!storage?.setItem) return false;
    try { storage.setItem(key, JSON.stringify(payload)); saveWarning = false; return true; }
    catch { return false; }
  }
  function warnSaveFailure() {
    if (saveWarning) return;
    saveWarning = true;
    try { onPersistenceError?.(); } catch { /* notification must not interrupt playback */ }
  }
  function writePersist() {
    saveDirty = false;
    if (saveTimer) { clearTimeout(saveTimer); saveTimer = null; }
    const payload = {
      ...snapshot(),
      unshuffledQueue: shuffled && Array.isArray(unshuffledQueue) ? unshuffledQueue : null,
      position: playbackPosition(),
      savedAt: now(),
    };
    const token = ++persistSeq;
    const localSaved = (!queueStore || payload.queue.length <= 200) && writeLocalSnapshot(payload);
    if (queueStore) {
      pendingPersist = { token, payload };
      const failed = () => {
        if (token !== persistSeq) return;
        pendingPersist = null;
        if (!writeLocalSnapshot(payload)) warnSaveFailure();
      };
      try {
        Promise.resolve(queueStore.save(payload)).then(() => {
          if (token !== persistSeq) return;
          pendingPersist = null;
          saveWarning = false;
          // An older acknowledgement must never erase a newer local fallback.
          if (payload.queue.length > 200) { try { storage?.removeItem?.(key); } catch {} }
        }, failed);
      } catch { failed(); }
    } else if (!localSaved) warnSaveFailure();
    try { storage?.setItem(posKey, JSON.stringify(where())); } catch {}
  }

  function save(immediate = false) {
    if (immediate || !(saveDebounceMs > 0)) { writePersist(); return; }
    saveDirty = true;
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = setTimeout(writePersist, saveDebounceMs);
    saveTimer.unref?.();
  }
  function flushSave() {
    if (saveDirty) writePersist();
    // pagehide/beforeunload cannot wait for an IndexedDB transaction to commit.
    if (pendingPersist && !writeLocalSnapshot({ ...pendingPersist.payload,
      position: playbackPosition(), savedAt: now() })) warnSaveFailure();
    savePosition();
  }
  function savePosition() { if(hydrating && revision===0)return; try { storage?.setItem(posKey, JSON.stringify(where())); } catch {} }
  // Hydration reads state; late metadata must not write the older local copy
  // over IndexedDB before it has finished loading. A user command wins at once.
  function change() { if(!restoring && (!hydrating || revision>0))save(); emit(snapshot()); }
  function takeControl() { revision++; generation++; error = ''; }
  function pausePlayback() { playAttempt++; audio.pause(); }
  async function start() {
    const token = ++playAttempt, seq = loadSeq;
    endedSeq = -1;
    status = 'loading'; change();
    let timer;
    const limit = isOnline(current()) ? Math.max(playTimeout, onlineTimeout) : playTimeout;
    try { await Promise.race([audio.play(),new Promise((_,reject)=>{timer=setTimeout(()=>reject(new Error('timeout')),limit);})]); if (token !== playAttempt || seq !== loadSeq) return; status = audio.paused ? 'paused' : 'playing'; }
    catch (e) {
      if (token !== playAttempt || seq !== loadSeq) return;
      pausePlayback();
      if (e.name !== 'NotAllowedError' && skipBroken(seq)) return;
      status = e.name === 'NotAllowedError' ? 'blocked' : 'error'; error = status === 'blocked' ? '点击播放以开始收听' : '播放失败，请重试';
    }
    finally {clearTimeout(timer);}
    change();
  }
  async function load(autoplay = true, position = 0, keep = false) {   // keep：同一首重试，不算一次新的播放
    if (!keep) { finish('changed'); suspectedId = ''; }
    pausePlayback(); if (!keep) { reported = false; listened = 0; } lastTime = 0; restoreTime = Number.isFinite(position) && position > 0 ? position : null;
    if (!keep || !play) begin(position);
    durationProbe?.abort(); durationProbe = null;
    measuredDuration = null;
    const seq = ++loadSeq;
    const song = current();
    if (!song) { restoreTime = null; audio.removeAttribute('src'); audio.load(); status = 'idle'; change(); return; }
    const format = String(song.suffix || '').toLowerCase().replace(/^\./, '');
    if (sourceDurationFor && !isOnline(song) && ['', 'flac', 'opus', 'oga', 'ogg'].includes(format)) {
      const probe = new AbortController(); durationProbe = probe;
      Promise.resolve().then(() => probe.signal.aborted ? null : sourceDurationFor(song, { signal: probe.signal })).then((result) => {
        if (seq !== loadSeq || current()?.id !== song.id || result?.source !== 'audio_stream') return;
        const seconds = result.seconds;
        if (!Number.isFinite(seconds) || seconds <= 0 || seconds > 86400) return;
        measuredDuration = seconds;
        change();
        onProgress(progress());
      }).catch(() => {}).finally(() => { if (durationProbe === probe) durationProbe = null; });
    }
    audio.src = `/api/music/stream/${encodeURIComponent(song.id)}`;
    status = autoplay ? 'loading' : 'paused'; change();
    if (autoplay) await start();
  }
  // The native media element keeps a terminal source error until it is loaded
  // again. All normal play entry points share retry, preserving this listen.
  const resumePlayback = () => {
    // A corrected stream ending may precede the native element's ended flag.
    // Replay starts at the beginning unless the user has explicitly sought back.
    if (endedSeq === loadSeq) seekTo(0);
    return status === 'error' || audio.error ? load(true, playbackPosition(), true) : start();
  };
  async function command(action, args = {}, { expectedRevision, expectedEpoch, by } = {}) {
    if (expectedRevision != null && expectedRevision !== revision) return {ok:false, reason:'superseded', state:snapshot()};
    const allowed = ['play','play_now','replace_song','pause','resume','toggle','next','previous','seek','volume','enqueue','play_next','remove','clear','jump','repeat','shuffle','undo','retry','append_picks','undo_picks','move','sleep','extend'];
    if (!allowed.includes(action)) return {ok:false, reason:'unsupported',state:snapshot()};
    if (action === 'play' && !(Array.isArray(args.songs) ? args.songs : []).some(s => clean(s))) return {ok:false,reason:'empty',state:snapshot()};
    if (['enqueue','play_next','play_now','replace_song'].includes(action) && !clean(args.song)) return {ok:false,reason:'invalid_song',state:snapshot()};
    if (action === 'append_picks' && !(Array.isArray(args.songs) ? args.songs : []).some(s => clean(s))) return {ok:false,reason:'empty',state:snapshot()};
    if (action === 'extend' && (idx < 0 || !(Array.isArray(args.songs) ? args.songs : []).some(s => clean(s)))) return {ok:false,reason:'empty',state:snapshot()};
    let extra = {};
    // Settings and edits that retain the current entry do not cancel a pending
    // play/continuation. Explicit transport actions still take control.
    const quiet = ['append_picks','sleep','extend','volume','repeat','shuffle','enqueue','play_next','move','undo_picks'].includes(action)
      || (action === 'remove' && Number(args.index) !== idx);
    if (quiet) { if (expectedEpoch != null && expectedEpoch !== epoch) return {ok:false, reason:'superseded', state:snapshot()}; revision++; }
    else { if (by !== 'auto') controlRevision++; takeControl(); }
    const who = by === 'nijika' ? 'nijika' : 'user', myCause = by === 'auto' ? 'auto' : who;
    if (!quiet && action !== 'undo_picks') cause = myCause;      // 「这一次是怎么开始放的」只由会换歌的操作决定
    const commandGeneration=generation;
    switch(action) {
      case 'play': {
        undo = { queue, idx, position: playbackPosition(), shuffled, unshuffledQueue }; epoch++;
        const markWho = args.mark === 'nijika' ? 'nijika' : who;
        setQueue(args.songs.map(s => clean(s, markWho)).filter(Boolean));     // mark：用户点了「让虹夏挑着放」，歌是她挑的、播放是用户点的
        shuffled = Boolean(args.shuffled);
        unshuffledQueue = shuffled && Array.isArray(args.unshuffledSongs)
          ? args.unshuffledSongs.map(s => clean(s, markWho)).filter(Boolean)
          : (shuffled ? queue.filter(s => s.by !== 'nijika') : null);
        idx = Math.max(0,Math.min(Math.trunc(Number(args.index))||0,queue.length-1)); await load(); break;
      }
      case 'play_now': {
        const song = clean(args.song, who); if (!song) return {ok:false,reason:'invalid_song',state:snapshot()};
        if (!queue.length || idx < 0) {
          undo = { queue, idx, position: playbackPosition(), shuffled, unshuffledQueue }; epoch++;
          setQueue([song]); idx = 0; await load(); break;
        }
        if (current()?.id === song.id) {
          if (audio.paused || status === 'error' || audio.error) await resumePlayback(); else { seekTo(0); }
          break;
        }
        const existingIdx = queue.findIndex(q => q.id === song.id);
        if (existingIdx >= 0) { idx = existingIdx; await load(); break; }
        const at = idx + 1;
        setQueue([...queue.slice(0, at), song, ...queue.slice(at)]);
        if (unshuffledQueue && who !== 'nijika') unshuffledQueue = [...unshuffledQueue, song];
        idx = at; await load(); break;
      }
      case 'replace_song': {
        const song = clean(args.song, who); if (!song) return {ok:false,reason:'invalid_song',state:snapshot()};
        const tid = String(args.targetId || '');
        const pos = tid && current()?.id === tid ? idx : (tid ? queue.findIndex(q => q.id === tid) : -1);
        if (pos >= 0) {
          // 换的是同一首歌的另一个音源：它从哪儿来、是她哪一批推的，照旧算在这首歌头上
          for (const k of ['recBatch','recSurface','playSource']) if (song[k] === undefined && queue[pos][k] !== undefined) song[k] = queue[pos][k];
          const next = queue.slice(); next[pos] = song; setQueue(next);
          if (unshuffledQueue) {
            const upos = unshuffledQueue.findIndex(q => q.id === tid);
            if (upos >= 0) { const u = unshuffledQueue.slice(); u[upos] = song; unshuffledQueue = u; }
          }
          idx = pos; await load();
        } else if (!queue.length || idx < 0) {
          undo = { queue, idx, position: playbackPosition(), shuffled, unshuffledQueue }; epoch++;
          setQueue([song]); idx = 0; await load();
        } else {
          const existingIdx = queue.findIndex(q => q.id === song.id);
          if (existingIdx >= 0) { idx = existingIdx; await load(); }
          else {
            const at = idx + 1;
            setQueue([...queue.slice(0, at), song, ...queue.slice(at)]);
            if (unshuffledQueue && who !== 'nijika') unshuffledQueue = [...unshuffledQueue, song];
            idx = at; await load();
          }
        }
        break;
      }
      case 'pause': pausePlayback(); status=current()?'paused':'idle'; break;
      case 'toggle': if(status!=='error' && !audio.error && (status==='loading'||!audio.paused)) { pausePlayback(); status='paused'; break; } // fall through
      case 'resume': if(current()) await resumePlayback(); break;
      case 'retry': if(current()) await load(true,playbackPosition(),true); break;
      case 'next': if(idx+1<queue.length) {idx++;await load();} else if(repeat==='all' && queue.length) {idx=0;await load();}
        else {
          pausePlayback();status=current()?'paused':'idle';
          if(more&&current()){            // 放完了：等外面接歌，接上了就接着放；等的时候用户又动了就听用户的
            extending=true;change();let ok=false;
            try{ok=await more();}catch{}
            extending=false;
            if(commandGeneration!==generation){emit(snapshot());break;}      // 让界面收起「在挑」
            if(ok&&idx+1<queue.length){cause=myCause;idx++;await load();}
          }
        } break;
      case 'previous': if(idx>0){idx--;await load();} else if(current()) seekTo(0); break;
      case 'seek': if(current() && Number.isFinite(Number(args.seconds))) seekTo(Number(args.seconds)); break;
      case 'volume': if(Number.isFinite(Number(args.value))) audio.volume=Math.max(0,Math.min(1,Number(args.value))); break;
      case 'enqueue': case 'play_next': {
        const song=clean(args.song, who); if(!song) return {ok:false,reason:'invalid_song',state:snapshot()};
        delete song.radioStation; // Explicitly queued copies belong to the user, not a refreshable radio batch.
        delete song.radioTag;
        const at = action==='play_next'?Math.max(0,idx+1):who==='nijika'?queue.length:herTail();
        setQueue([...queue.slice(0, at), song, ...queue.slice(at)]);     // 用户加到最后：排在队尾她接的那一段前面
        if (unshuffledQueue && who !== 'nijika') {
          const anchor = action === 'play_next' ? current() : null;
          let pos = anchor ? unshuffledQueue.indexOf(anchor) : -1;
          if (anchor && pos < 0) {
            // Reload and album shuffle may have made separate copies. Only use a unique ID as an anchor.
            const first = unshuffledQueue.findIndex(entry => entry.id === anchor.id);
            if (first >= 0 && !unshuffledQueue.slice(first + 1).some(entry => entry.id === anchor.id)) pos = first;
          }
          const insert = pos >= 0 ? pos + 1 : unshuffledQueue.length;
          unshuffledQueue = [...unshuffledQueue.slice(0, insert), song, ...unshuffledQueue.slice(insert)];
        }
        if(idx<0){idx=0;await load(false);} break;
      }
      case 'remove': {const n=Number(args.index); if(Number.isInteger(n)&&n>=0&&n<queue.length){const rmId=queue[n]?.id;setQueue([...queue.slice(0,n),...queue.slice(n+1)]);if(unshuffledQueue&&rmId){const ui=unshuffledQueue.findIndex(q=>q.id===rmId);if(ui>=0)unshuffledQueue=[...unshuffledQueue.slice(0,ui),...unshuffledQueue.slice(ui+1)];}if(n<idx)idx--;else if(n===idx){idx=Math.min(idx,queue.length-1);await load(false);}} break;}
      // 播放列表里拖拽调顺序：保持正在播放的曲目索引跟随不打断播放
      case 'sleep': {const m=Number(args.minutes);sleep=args.afterSong?{afterSong:true}:(Number.isFinite(m)&&m>0?{at:now()+Math.min(m,600)*60000}:null);break;}
      case 'move': {const f=Number(args.from),t=Number(args.to);if(Number.isInteger(f)&&Number.isInteger(t)&&f!==t&&f>=0&&t>=0&&f<queue.length&&t<queue.length){const next=queue.slice();const [s]=next.splice(f,1);next.splice(t,0,s);if(f===idx)idx=t;else if(f<idx&&t>=idx)idx--;else if(f>idx&&t<=idx)idx++;setQueue(next);}break;}
      case 'clear': undo={queue,idx,position:playbackPosition(),shuffled,unshuffledQueue};epoch++;shuffled=false;unshuffledQueue=null;setQueue([]);idx=-1;await load(false);break;
      case 'jump': if(Number.isInteger(args.index)&&args.index>=0&&args.index<queue.length){idx=args.index;await load();} break;
      case 'repeat': repeat=['off','all','one'].includes(args.mode)?args.mode:'off';break;
      case 'shuffle': {
        const excluded = (s) => typeof shouldExcludeOnShuffle === 'function' && Boolean(shouldExcludeOnShuffle(s));
        if (!shuffled) {
          const end = herTail();
          unshuffledQueue = queue.slice(0, end);
          const from = Math.max(0, idx + 1);
          const rawTail = queue.slice(from, end);
          const filtered = rawTail.filter((s) => !excluded(s));
          const tail = filtered.length || !rawTail.length ? filtered : rawTail.slice();
          for (let i = tail.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [tail[i], tail[j]] = [tail[j], tail[i]]; }
          setQueue([...queue.slice(0, from), ...tail, ...queue.slice(end)]);
          shuffled = true;
        } else {
          const curSong = current();
          if (unshuffledQueue?.length) {
            const end = herTail();
            const pool = new Map();
            for (const q of queue.slice(0, end)) { const arr = pool.get(q.id) || []; arr.push(q); pool.set(q.id, arr); }
            const restored = [];
            for (const u of unshuffledQueue) {
              const arr = pool.get(u.id);
              if (arr?.length) restored.push(arr.shift());
              else if (excluded(u)) restored.push(u);
            }
            for (const arr of pool.values()) restored.push(...arr);
            const nextQueue = [...restored, ...queue.slice(end)];
            // Repeated songs are distinct queue entries; retain the actual playing occurrence.
            const nextIdx = curSong ? nextQueue.indexOf(curSong) : -1;
            setQueue(nextQueue);
            if (nextIdx >= 0) idx = nextIdx;
          }
          shuffled = false;
          unshuffledQueue = null;
        }
        break;
      }
      // 虹夏接着排歌：只能加到队列最后，不动正在放的和用户自己排的，也不会开始播放；撤掉只撤她排的、还没放到的
      case 'extend': {      // 接在用户排的最后（她接的那一段前面）；scatter：批量拼接 + 局部随机化，避免大数组循环 splice
        const rawAdded = args.songs.map(s=>clean(s,who)).filter(Boolean);
        const end = herTail();
        if (unshuffledQueue && who !== 'nijika') unshuffledQueue = [...unshuffledQueue, ...rawAdded];
        const scatter = Boolean(args.scatter || shuffled);
        const added = scatter && typeof shouldExcludeOnShuffle === 'function'
          ? rawAdded.filter((s) => !shouldExcludeOnShuffle(s))
          : rawAdded;
        if (scatter) {
          const pool=[...queue.slice(idx+1,end),...added];
          for(let i=pool.length-1;i>0;i--){const j=Math.floor(Math.random()*(i+1));[pool[i],pool[j]]=[pool[j],pool[i]];}
          setQueue([...queue.slice(0,idx+1),...pool,...queue.slice(end)]);
        } else setQueue([...queue.slice(0,end),...added,...queue.slice(end)]);
        extra={added:added.length};break;}
      case 'append_picks': {
        const existing = new Set(queue.map(q => q.id));
        const added = args.songs.map(s => clean(s, who)).filter(Boolean).filter(s => { if (existing.has(s.id)) return false; existing.add(s.id); return true; });
        if (idx < 0) {
          setQueue([...queue, ...added]);
          if (queue.length) { idx = 0; await load(false); }
        } else {
          const at = args.next ? idx + 1 : (who === 'nijika' ? queue.length : herTail());
          setQueue([...queue.slice(0, at), ...added, ...queue.slice(at)]);
        }
        if (unshuffledQueue && who !== 'nijika' && added.length) unshuffledQueue = [...unshuffledQueue, ...added];
        extra = { added };
        break;
      }
      case 'undo_picks': {const removed=queue.filter((s,i)=>i>idx&&s.by==='nijika');setQueue(queue.filter((s,i)=>!(i>idx&&s.by==='nijika')));epoch++;extra={removed};break;}
      case 'undo': if(undo){epoch++;shuffled=Boolean(undo.shuffled);unshuffledQueue=undo.unshuffledQueue||null;setQueue(Array.isArray(undo.queue)?[...undo.queue]:[]);idx=undo.idx;const t=undo.position;undo=null;await load(false,t);}break;
    }
    if(commandGeneration!==generation)return {ok:false,reason:'superseded',state:snapshot()};
    change(); return {ok: !['blocked','error'].includes(status),state:snapshot(),...extra};
  }
  audio.addEventListener('durationchange',()=>{if(current() && audio.readyState>0 && audio.paused)onProgress(progress());});
  audio.addEventListener('loadedmetadata',()=>{if(audio.readyState===0)return;if(restoreTime !== null) seekTo(restoreTime);change();});
  audio.addEventListener('playing',()=>{
    if(audio.paused || audio.readyState < 3 || !current()) return; // Queued events must still describe the current media state.
    if(!play&&current()){listened=0;reported=false;begin(audio.currentTime||0);}   // 放完最后一首后又点了播放
    if(play&&!play.started){play.started=true;play.startedAt=Date.now();play.resumed=(audio.currentTime||0)>5;}   // 从哪开始放的以真正出声时为准
    skipStreak=0;
    if(prewarm&&warmedSeq!==loadSeq){warmedSeq=loadSeq;const nx=queue[idx+1];if(isOnline(nx)){try{prewarm({...nx});}catch{}}}
    status='playing';error='';change();});
  audio.addEventListener('pause',()=>{if(!audio.paused)return;playAttempt++;if(status==='playing')status='paused';change();});
  audio.addEventListener('waiting',()=>{if(audio.paused || audio.readyState>=3)return;if(endByCatalog(true))return;status='loading';emit(snapshot());});
  audio.addEventListener('error',()=>{if(!current() || audio.error===null)return;if(status==='loading'&&skipBroken(loadSeq))return;if(skippedSeq===loadSeq)return;status='error';error='这首暂时无法播放，请重试';change();});
  function onEnded(){if(sleep?.afterSong){finish('ended');sleep=null;pausePlayback();status='paused';change();return;}finish('ended');if(repeat==='one'){generation++;cause='auto';load(true);}else command('next',{}, {by:'auto'});}
  audio.addEventListener('ended',()=>{if(!current() || audio.ended===false || endedSeq===loadSeq)return;endedSeq=loadSeq;onEnded();});
  // 有些音频流（WKWebView 里放视频网站的 m4a）浏览器把总时长估成两倍：歌实际放完了，它还以为只放到一半，ended 永远不来，就卡在那不切歌。
  // 曲目自带的时长可信时按它收尾：时长正好估成两倍的，放到自带时长就算放完；别的估长了的，要等流真的断了（waiting / stalled）且已到末尾才算。
  let endedSeq=-1;
  function endByCatalog(ranDry){
    const s=current();if(!isOnline(s)||audio.paused||endedSeq===loadSeq)return false;
    const cat=Number(s.duration),a=Number(audio.duration),t=audio.currentTime||0;
    if(!(cat>0)||!(a>0)||!Number.isFinite(a))return false;
    const doubled=a>cat*1.9&&a<cat*2.1, longer=a-cat>durationTol(cat);
    if(!((doubled&&t>=cat-0.25)||(ranDry&&longer&&t>=cat-1.5)))return false;
    endedSeq=loadSeq;onEnded();return true;
  }
  audio.addEventListener('stalled',()=>{endByCatalog(true);});
  audio.addEventListener('timeupdate',()=>{
    const t=audio.currentTime||0, delta=t-lastTime;lastTime=t;
    if(!audio.paused && delta>0 && delta<2)listened+=delta;
    const s=current();
    const dur=resolvedDuration(s, audio.duration);
    if(s&&!reported&&listened>Math.min(dur/2,240)){reported=true;scrobble(s);}
    if(sleep?.at&&now()>=sleep.at){sleep=null;pausePlayback();status='paused';change();return;}      // 定时到了：停下
    if(endByCatalog(false))return;
    if(Date.now()-lastSaved>2000){lastSaved=Date.now();savePosition();}
    onProgress(progress());
  });
  function applyRestored(s) {
    if (!s || !Array.isArray(s.queue)) return false;
    setQueue(s.queue.map(q => clean(q)).filter(Boolean));
    idx = Math.max(-1, Math.min(Math.trunc(Number(s.index)) || 0, queue.length - 1));
    repeat = ['off', 'all', 'one'].includes(s.repeat) ? s.repeat : 'off';
    shuffled = Boolean(s.shuffled);
    unshuffledQueue = shuffled && Array.isArray(s.unshuffledQueue) ? s.unshuffledQueue.map(q => clean(q)).filter(Boolean) : null;
    audio.volume = Number.isFinite(s.volume) ? Math.max(0, Math.min(1, s.volume)) : 1;
    let pos = Number(s.position) || 0;
    try {
      const w = JSON.parse(storage?.getItem(posKey) || 'null');
      if (w && w.index === idx && w.id === current()?.id && Number.isFinite(w.position) && w.position >= 0
          && (!Number.isFinite(w.savedAt) || w.savedAt >= (Number(s.savedAt) || 0))) pos = w.position;
    } catch {}
    restoring = true;
    try { load(false, pos); } finally { restoring = false; }
    return true;
  }
  let syncSavedAt = 0;
  try {
    const s = JSON.parse(storage?.getItem(key) || 'null');
    if (s) {
      syncSavedAt = Number(s.savedAt) || 0;
      hydrated = applyRestored(s);
    }
  } catch {}
  if (queueStore) {
    Promise.resolve(queueStore.load()).then((s) => {
      if (!s || revision > 0 || !Array.isArray(s.queue)) return;
      const asyncSavedAt = Number(s.savedAt) || 0;
      if (!hydrated || asyncSavedAt > syncSavedAt) {
        hydrated = applyRestored(s);
        emit(snapshot());
      }
    }).catch(() => {}).finally(() => { hydrating = false; });
  }
  // 看 MV（2026-11-16）：音频暂停、改放 MV 自带的声音时，看了多少秒记到这首歌这一次播放上；看完了 ended=true，换歌时记成放完。
  function credit(seconds, ended = false) {
    if (!current()) return;
    if (!play) begin(audio.currentTime || 0);
    if (!play.started) { play.started = true; play.startedAt = Date.now(); }
    listened += Math.max(0, Math.min(Number(seconds) || 0, 3600));
    if (ended) play.mvEnded = true;
    if (!reported && listened > Math.min(resolvedDuration(current(), audio.duration) / 2, 240)) { reported = true; scrobble(current()); }
  }
  return {audio,current,progress,meta,snapshot,command,credit,loadVersion:()=>loadSeq,controlVersion:()=>controlRevision,flushSave,flush(){flushSave();finish('closed');},invalidate(){controlRevision++;takeControl();change();},updateSong(id,patch){if(!queue.some(s=>s.id===id))return;setQueue(queue.map(s=>s.id===id?{...s,...patch}:s));if(unshuffledQueue)unshuffledQueue=unshuffledQueue.map(s=>s.id===id?{...s,...patch}:s);change();}};
}
