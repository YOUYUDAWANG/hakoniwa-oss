// UI and agent commands share this player. No character or model dependency.
// 听歌历史（2026-11-10）：一次播放结束时（放完、换歌、关页面）用 report 报一条，听完还是切掉由服务端按秒数判。
// 队列里的歌带 by:'nijika' 表示是助手排的；command 的 by 选项说明这次操作是谁做的（user / nijika / auto）。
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
  onSuspectDuration = null, onlineTimeout = 25000, maxSkips = 3, onSkipped = null, prewarm = null }) {
  const key = 'hakoniwa.music.v1', posKey = 'hakoniwa.music.v1.pos';
  let queue = Object.freeze([]), idx = -1, revision = 0, queueVersion = 0, generation = 0, epoch = 0, extending = false, status = 'idle', error = '';
  let sleep = null;      // 睡眠定时：{at: 到点的时间戳} 或 {afterSong: true}（放完这首就停）；不跨刷新
  let repeat = 'off', undo = null, restoreTime = 0, lastSaved = 0, listened = 0, lastTime = 0, reported = false, play = null, cause = 'user';
  let suspectedId = '';      // 这首已经催过 WebM，换歌再清
  let loadSeq = 0, skippedSeq = -1, skipStreak = 0, warmedSeq = -1;
  let hydrated = false;
  let saveTimer = null, saveDirty = false;
  const setQueue = (next) => { queue = Object.freeze(next); queueVersion++; };
  const durationTol = (cat) => Math.max(2, cat * 0.02);
  const isOnline = (s) => Boolean(s && typeof s.id === 'string' && s.id.startsWith('online:'));
  /** 正在放的在线歌放不了：跳到下一首。返回 true 表示已经在跳了；同一次加载只跳一次（play() 失败和 error 事件可能都来）。 */
  function skipBroken(seq) {
    const s = current();
    if (!isOnline(s) || seq !== loadSeq || skippedSeq === seq) return false;
    if (idx + 1 >= queue.length) return false;
    if (skipStreak >= maxSkips) {
      skipStreak = 0; skippedSeq = seq; audio.pause();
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
  const clean = (s, who) => s && typeof s.id === 'string' && !/\.\./.test(s.id)
    && /^(?:[\w.-]{1,96}|online:[a-z0-9_-]{2,24}:[A-Za-z0-9_\-.|=]{1,120})$/.test(s.id)
    ? {...Object.fromEntries(['id','title','artist','album','albumId','coverArt','duration','starred','provider','sourceLabel','online'].filter(k => s[k] !== undefined).map(k => [k,s[k]])),
       coverArt: s.coverArt || (s.id.startsWith('online:') ? s.id : (s.albumId ? `al-${s.albumId}` : `mf-${s.id}`)),
       ...((who ?? s.by) === 'nijika' ? {by:'nijika', ...(typeof s.why === 'string' && s.why ? {why: s.why.slice(0,80)} : {})} : {})} : null;   // why：她排这首的理由
  // Safari/WKWebView 放未换好的 Ogg 时常估错时长（/）：曲库秒数可信时，和 audio.duration 差太多就用曲库的，并通知外面催 WebM
  function resolvedDuration(song, audioDur) {
    const catalog = Number(song?.duration);
    const a = Number(audioDur);
    const hasCat = Number.isFinite(catalog) && catalog > 0;
    const hasA = Number.isFinite(a) && a > 0;
    if (hasCat && hasA && Math.abs(a - catalog) > durationTol(catalog)) {
      if (onSuspectDuration && song?.id && suspectedId !== song.id) {
        suspectedId = song.id;
        try { onSuspectDuration(song, a, catalog); } catch { /* ignore */ }
      }
      return catalog;
    }
    if (hasA) return a;
    return hasCat ? catalog : 0;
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
      listened: Math.round(listened*10)/10, position: reason === 'ended' ? duration : audio.currentTime || 0, duration, reason,
      resumed: p.resumed, queued_by: p.song.by === 'nijika' ? 'nijika' : 'user', started_by: p.startedBy, started_ms: p.startedAt}); } catch {}
  }
  const progress = () => {
    const s = current();
    const time = audio.currentTime || 0;
    const duration = resolvedDuration(s, audio.duration);
    return {
      time, position: time, duration, playing: status === 'playing', status,
      songId: s?.id || '', index: idx, listened: Math.round(listened * 10) / 10,
    };
  };
  const meta = () => {
    const s = current();
    return {
      index: idx, song: s, revision, queueVersion, queueLength: queue.length, status, error,
      position: audio.currentTime || 0, duration: resolvedDuration(s, audio.duration),
      volume: audio.volume, repeat, canUndo: Boolean(undo), extending, epoch,
      sleep: sleep ? { ...sleep } : null, listened: Math.round(listened * 10) / 10,
    };
  };
  // 共享浅冻结队列引用，不再每次深拷贝数千首歌
  const snapshot = () => ({ queue, ...meta() });
  const where = () => ({ index: idx, id: current()?.id || '', position: restoreTime || audio.currentTime || 0 });
  function writePersist() {
    saveDirty = false;
    if (saveTimer) { clearTimeout(saveTimer); saveTimer = null; }
    const payload = { ...snapshot(), position: restoreTime || audio.currentTime || 0, savedAt: now() };
    if (queueStore) {
      try { Promise.resolve(queueStore.save(payload)).catch(() => {}); } catch {}
    }
    try {
      if (!queueStore || payload.queue.length <= 200) storage?.setItem(key, JSON.stringify(payload));
      else storage?.removeItem?.(key);
      storage?.setItem(posKey, JSON.stringify(where()));
    } catch {}
  }
  function save(immediate = false) {
    if (immediate || !(saveDebounceMs > 0)) { writePersist(); return; }
    saveDirty = true;
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = setTimeout(writePersist, saveDebounceMs);
    saveTimer.unref?.();
  }
  function flushSave() { if (saveDirty) writePersist(); }
  function savePosition() { try { storage?.setItem(posKey, JSON.stringify(where())); } catch {} }
  function change() { save(); emit(snapshot()); }
  function takeControl() { revision++; generation++; error = ''; }
  async function start() {
    const token = generation, seq = loadSeq;
    status = 'loading'; change();
    let timer;
    const limit = isOnline(current()) ? Math.max(playTimeout, onlineTimeout) : playTimeout;
    try { await Promise.race([audio.play(),new Promise((_,reject)=>{timer=setTimeout(()=>reject(new Error('timeout')),limit);})]); if (token !== generation) return; status = audio.paused ? 'paused' : 'playing'; }
    catch (e) {
      if (token !== generation) return;
      if (seq !== loadSeq) return;      // error 事件已经先一步跳到下一首了
      audio.pause();
      if (e.name !== 'NotAllowedError' && skipBroken(seq)) return;
      status = e.name === 'NotAllowedError' ? 'blocked' : 'error'; error = status === 'blocked' ? '点击播放以开始收听' : '播放失败，请重试';
    }
    finally {clearTimeout(timer);}
    change();
  }
  async function load(autoplay = true, position = 0, keep = false) {   // keep：同一首重试，不算一次新的播放
    if (!keep) { finish('changed'); suspectedId = ''; }
    audio.pause(); if (!keep) { reported = false; listened = 0; } lastTime = 0; restoreTime = position;
    if (!keep || !play) begin(position);
    if (!current()) { audio.removeAttribute('src'); audio.load(); status = 'idle'; change(); return; }
    loadSeq++;
    audio.src = `/api/music/stream/${encodeURIComponent(current().id)}`;
    status = autoplay ? 'loading' : 'paused'; change();
    if (autoplay) await start();
  }
  async function command(action, args = {}, { expectedRevision, expectedEpoch, by } = {}) {
    if (expectedRevision != null && expectedRevision !== revision) return {ok:false, reason:'superseded', state:snapshot()};
    const allowed = ['play','pause','resume','toggle','next','previous','seek','volume','enqueue','play_next','remove','clear','jump','repeat','shuffle','undo','retry','append_picks','undo_picks','move','sleep','extend'];
    if (!allowed.includes(action)) return {ok:false, reason:'unsupported',state:snapshot()};
    if (action === 'play' && !(Array.isArray(args.songs) ? args.songs : []).some(s => clean(s))) return {ok:false,reason:'empty',state:snapshot()};
    if (['enqueue','play_next'].includes(action) && !clean(args.song)) return {ok:false,reason:'invalid_song',state:snapshot()};
    if (action === 'append_picks' && !(Array.isArray(args.songs) ? args.songs : []).some(s => clean(s))) return {ok:false,reason:'empty',state:snapshot()};
    if (action === 'extend' && (idx < 0 || !(Array.isArray(args.songs) ? args.songs : []).some(s => clean(s)))) return {ok:false,reason:'empty',state:snapshot()};
    let extra = {};
    // 只是往后加歌、设定时：不打断正在进行的播放操作。extend：长单子分页取，后面的页取到了接上来（不设首数上限）
    const quiet = action === 'append_picks' || action === 'sleep' || action === 'extend';
    if (quiet) { if (expectedEpoch != null && expectedEpoch !== epoch) return {ok:false, reason:'superseded', state:snapshot()}; revision++; }
    else takeControl();
    const who = by === 'nijika' ? 'nijika' : 'user', myCause = by === 'auto' ? 'auto' : who;
    if (!quiet && action !== 'undo_picks') cause = myCause;      // 「这一次是怎么开始放的」只由会换歌的操作决定
    const commandGeneration=generation;
    switch(action) {
      case 'play':
        undo = { queue, idx, position: audio.currentTime || 0 }; epoch++;
        setQueue(args.songs.map(s => clean(s, args.mark === 'nijika' ? 'nijika' : who)).filter(Boolean));     // mark：用户点了「让助手挑着放」，歌是她挑的、播放是用户点的
        idx = Math.max(0,Math.min(Math.trunc(Number(args.index))||0,queue.length-1)); await load(); break;
      case 'pause': audio.pause(); status=current()?'paused':'idle'; break;
      case 'toggle': if(!audio.paused) { audio.pause(); status='paused'; break; } // fall through
      case 'resume': if(current()) await start(); break;
      case 'retry': if(current()) await load(true,audio.currentTime||0,true); break;
      case 'next': if(idx+1<queue.length) {idx++;await load();} else if(repeat==='all' && queue.length) {idx=0;await load();}
        else {
          audio.pause();status=current()?'paused':'idle';
          if(more&&current()){            // 放完了：等外面接歌，接上了就接着放；等的时候用户又动了就听用户的
            extending=true;change();let ok=false;
            try{ok=await more();}catch{}
            extending=false;
            if(commandGeneration!==generation){emit(snapshot());break;}      // 让界面收起「在挑」
            if(ok&&idx+1<queue.length){cause=myCause;idx++;await load();}
          }
        } break;
      case 'previous': if(audio.currentTime>3 || idx===0) audio.currentTime=0; else if(idx>0){idx--;await load();} break;
      case 'seek': if(current() && Number.isFinite(Number(args.seconds))) audio.currentTime=Math.max(0,Math.min(resolvedDuration(current(), audio.duration),Number(args.seconds))); break;
      case 'volume': if(Number.isFinite(Number(args.value))) audio.volume=Math.max(0,Math.min(1,Number(args.value))); break;
      case 'enqueue': case 'play_next': {
        const song=clean(args.song, who); if(!song) return {ok:false,reason:'invalid_song',state:snapshot()};
        const at = action==='play_next'?Math.max(0,idx+1):who==='nijika'?queue.length:herTail();
        setQueue([...queue.slice(0, at), song, ...queue.slice(at)]);     // 用户加到最后：排在队尾她接的那一段前面
        if(idx<0){idx=0;await load(false);} break;
      }
      case 'remove': {const n=Number(args.index); if(Number.isInteger(n)&&n>=0&&n<queue.length){setQueue([...queue.slice(0,n),...queue.slice(n+1)]);if(n<idx)idx--;else if(n===idx){idx=Math.min(idx,queue.length-1);await load(false);}} break;}
      // 把接下来的某一首挪到另一个位置（只动还没放的；谁排的标记跟着歌走）
      case 'sleep': {const m=Number(args.minutes);sleep=args.afterSong?{afterSong:true}:(Number.isFinite(m)&&m>0?{at:now()+Math.min(m,600)*60000}:null);break;}
      case 'move': {const f=Number(args.from),t=Number(args.to);if(Number.isInteger(f)&&Number.isInteger(t)&&f!==t&&f>idx&&t>idx&&f<queue.length&&t<queue.length){const next=queue.slice();const [s]=next.splice(f,1);next.splice(t,0,s);setQueue(next);}break;}
      case 'clear': undo={queue,idx,position:audio.currentTime||0};epoch++;setQueue([]);idx=-1;await load(false);break;
      case 'jump': if(Number.isInteger(args.index)&&args.index>=0&&args.index<queue.length){idx=args.index;await load();} break;
      case 'repeat': repeat=['off','all','one'].includes(args.mode)?args.mode:'off';break;
      case 'shuffle': {const tail=queue.slice(idx+1); for(let i=tail.length-1;i>0;i--){const j=Math.floor(Math.random()*(i+1));[tail[i],tail[j]]=[tail[j],tail[i]];}setQueue([...queue.slice(0,idx+1),...tail]);break;}
      // 助手接着排歌：只能加到队列最后，不动正在放的和用户自己排的，也不会开始播放；撤掉只撤她排的、还没放到的
      case 'extend': {      // 接在用户排的最后（她接的那一段前面）；scatter：批量拼接 + 局部随机化，避免大数组循环 splice
        const added=args.songs.map(s=>clean(s,who)).filter(Boolean);
        const end=herTail();
        if(args.scatter){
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
        extra = { added };
        break;
      }
      case 'undo_picks': {const removed=queue.filter((s,i)=>i>idx&&s.by==='nijika');setQueue(queue.filter((s,i)=>!(i>idx&&s.by==='nijika')));epoch++;extra={removed};break;}
      case 'undo': if(undo){epoch++;setQueue(Array.isArray(undo.queue)?[...undo.queue]:[]);idx=undo.idx;const t=undo.position;undo=null;await load(false,t);}break;
    }
    if(commandGeneration!==generation)return {ok:false,reason:'superseded',state:snapshot()};
    change(); return {ok: !['blocked','error'].includes(status),state:snapshot(),...extra};
  }
  audio.addEventListener('loadedmetadata',()=>{if(restoreTime){audio.currentTime=Math.min(restoreTime, resolvedDuration(current(), audio.duration));restoreTime=0;}change();});
  audio.addEventListener('playing',()=>{
    if(!play&&current()){listened=0;reported=false;begin(audio.currentTime||0);}   // 放完最后一首后又点了播放
    if(play&&!play.started){play.started=true;play.startedAt=Date.now();play.resumed=(audio.currentTime||0)>5;}   // 从哪开始放的以真正出声时为准
    skipStreak=0;
    if(prewarm&&warmedSeq!==loadSeq){warmedSeq=loadSeq;const nx=queue[idx+1];if(isOnline(nx)){try{prewarm({...nx});}catch{}}}
    status='playing';error='';change();});
  audio.addEventListener('pause',()=>{if(status==='playing')status='paused';change();});
  audio.addEventListener('waiting',()=>{if(endByCatalog(true))return;if(!audio.paused){status='loading';emit(snapshot());}});
  audio.addEventListener('error',()=>{if(!current())return;if(status==='loading'&&skipBroken(loadSeq))return;if(skippedSeq===loadSeq)return;status='error';error='这首暂时无法播放，请重试';change();});
  function onEnded(){if(sleep?.afterSong){finish('ended');sleep=null;status='paused';change();return;}finish('ended');if(repeat==='one'){generation++;cause='auto';load(true);}else command('next',{}, {by:'auto'});}
  audio.addEventListener('ended',()=>{endedSeq=loadSeq;onEnded();});
  // 有些音频流（WKWebView 里放视频网站的 m4a）浏览器把总时长估成两倍：歌实际放完了，它还以为只放到一半，ended 永远不来，就卡在那不切歌。
  // 曲目自带的时长可信时按它收尾：时长正好估成两倍的，放到自带时长就算放完；别的估长了的，要等流真的断了（waiting / stalled）且已到末尾才算。
  let endedSeq=-1;
  function endByCatalog(ranDry){
    const s=current();if(!s||audio.paused||endedSeq===loadSeq)return false;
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
    if(s&&!reported&&listened>Math.min(dur/2,240)){reported=true;scrobble(s.id);}
    if(sleep?.at&&now()>=sleep.at){sleep=null;audio.pause();status='paused';change();return;}      // 定时到了：停下
    if(endByCatalog(false))return;
    if(Date.now()-lastSaved>2000){lastSaved=Date.now();savePosition();}
    onProgress(progress());
  });
  function applyRestored(s) {
    if (!s || !Array.isArray(s.queue) || !s.queue.length) return false;
    setQueue(s.queue.map(q => clean(q)).filter(Boolean));
    idx = Math.max(-1, Math.min(Math.trunc(Number(s.index)) || 0, queue.length - 1));
    repeat = ['off', 'all', 'one'].includes(s.repeat) ? s.repeat : 'off';
    audio.volume = Number.isFinite(s.volume) ? Math.max(0, Math.min(1, s.volume)) : 1;
    let pos = Number(s.position) || 0;
    try {
      const w = JSON.parse(storage?.getItem(posKey) || 'null');
      if (w && w.index === idx && w.id === current()?.id) pos = Number(w.position) || pos;
    } catch {}
    if (current()) load(false, pos);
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
      if (!s || revision > 0 || !Array.isArray(s.queue) || !s.queue.length) return;
      const asyncSavedAt = Number(s.savedAt) || 0;
      if (!hydrated || asyncSavedAt > syncSavedAt || s.queue.length > queue.length) {
        hydrated = applyRestored(s);
        emit(snapshot());
      }
    }).catch(() => {});
  }
  // 看 MV（2026-11-16）：音频暂停、改放 MV 自带的声音时，看了多少秒记到这首歌这一次播放上；看完了 ended=true，换歌时记成放完。
  function credit(seconds, ended = false) {
    if (!current()) return;
    if (!play) begin(audio.currentTime || 0);
    if (!play.started) { play.started = true; play.startedAt = Date.now(); }
    listened += Math.max(0, Math.min(Number(seconds) || 0, 3600));
    if (ended) play.mvEnded = true;
    if (!reported && listened > Math.min(resolvedDuration(current(), audio.duration) / 2, 240)) { reported = true; scrobble(current().id); }
  }
  return {audio,current,progress,meta,snapshot,command,credit,flushSave,flush(){flushSave();finish('closed');},invalidate(){takeControl();change();},updateSong(id,patch){setQueue(queue.map(s=>s.id===id?{...s,...patch}:s));change();}};
}
