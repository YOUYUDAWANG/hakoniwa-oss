// 虹夏在音乐这边能做的事（2026-11-10）。挑哪几首、说什么、给什么选项都是她（模型）定的，这里只管时机、执行和上报。
// 1. 接歌：接下来不到 lowWater 首时就去要 5 首（提前备好，不等到最后一首），只往最后加。
//    她想的那十来秒里用户暂停、切歌、调音量都不影响；只有整个队列被换掉或她排的被撤掉，这批才不加。
//    队列放完了她还没挑好：内核来问 more()，这里等她（最多 moreTimeout），挑好接着放，没挑成就照实说。
// 2. 开口：一首歌放了 20 秒（这周听了很多次 / 前前后后听了很多次 / 第一次放）、连切三首、用户点了「说说这首」时去问她要不要说一句。
//    值不值得说由服务端判断（时机、忽略三次停一周、别再提、十分钟一次），不值得就不调模型。
// 3. 选项：点了就执行，结果原地显示，能撤销的带撤销。她自己能对播放器做的只有 append_picks 和 undo_picks；
//    用户点了选项才会把歌接到正在放的这首后面、收藏这首。
// 同一时间只挂一条：位置被占着时，她主动想说的那句就不要了（不排队）；用户点的「说说这首」可以顶掉旧的。
// 每条提议后来怎么样（点了哪个、撤掉、没理）报给服务端，采纳率从那里算。
export function createMusicAuto({ engine, request, ask = async () => ({}), report = async () => {}, album = async () => ({ songs: [] }), star = async () => {},
  bring = null, pollEvery = 180000, loadSwitch = null, saveSwitch = async () => {}, notify = () => {}, hideAfter = 60000, retryAfter = 60000, listenFor = 20, lowWater = 2, moreTimeout = 15000, now = () => Date.now(), suspendContinue = null }) {
  let inflight = null, fetchOwner = null;
  let switchReady = !loadSwitch;
  let busy = false, acting = false, thinking = false, off = Boolean(loadSwitch), offer = null, result = '', undo = null, declined = null, blockedUntil = 0, timer = null;
  if (loadSwitch) {
    Promise.resolve().then(() => loadSwitch()).then((r) => {
      if (switchReady) return;
      off = r?.on === false;
      switchReady = true;
      notify();
      if (!off) check();
    }).catch(() => {
      if (!switchReady) { switchReady = true; off = true; notify(); }
    });
  }
  // 她从库外带歌：每天第一次听歌时叫她跑一轮（跑不跑由服务端定），之后隔几分钟看一眼有没有要说的
  let broughtIds = new Set(), bringOn = true, bringAvailable = false, bringDay = '', lastPoll = 0, polling = false;
  let pendingKey = '', pendingVal = 0, lastEmptyReason = '';
  const readMeta = () => (engine.meta ? engine.meta() : engine.snapshot());
  const pending = () => {
    const m = readMeta();
    if (m.queueVersion != null) {
      const k = `${m.queueVersion}|${m.index}`;
      if (k === pendingKey) return pendingVal;
      const q = engine.snapshot().queue;
      let count = 0;
      for (let i = Math.max(0, m.index + 1); i < q.length; i++) if (q[i]?.by === 'nijika') count++;
      pendingKey = k; pendingVal = count;
      return count;
    }
    const s = engine.snapshot();
    return s.queue.filter((x, i) => i > s.index && x.by === 'nijika').length;
  };
  const tell = (id, outcome, action = '', extra = {}) => { if (id) Promise.resolve().then(() => report(id, { outcome, action, ...extra })).catch(() => {}); };
  function show(next, text = '', undoFn = null) {
    offer = next; result = text; undo = undoFn;
    clearTimeout(timer);
    if (offer?.remark) { notify(); return; }      // 她只是说一句（第一次放的介绍、讲一件事）：不倒计时，换歌才收
    if (offer || result) {
      // 超时收起只清理 UI，不再上报伪造的 ignored 信号污染退避统计
      timer = setTimeout(() => { offer = null; result = ''; undo = null; notify(); }, hideAfter);
      timer.unref?.();
    }
    notify();
  }
  const settle = (outcome, action, extra) => { if (offer?.id && !offer.told) { offer.told = true; tell(offer.id, outcome, action, extra); } };
  function detachStaleFetch(epoch) {
    if (fetchOwner && fetchOwner.epoch !== epoch) {
      fetchOwner = null; inflight = null; busy = false; lastEmptyReason = '';
    }
  }
  function fetchPicks(opts) {
    const owner = { epoch: readMeta().epoch };
    fetchOwner = owner;
    const p = doFetch(opts, owner).finally(() => { if (inflight === p) inflight = null; });
    inflight = p;
    return p;
  }
  async function doFetch({ rejected = [], direction = '', next = false, explicit = false } = {}, owner) {
    const s = engine.snapshot(), epoch = s.epoch;
    const currentFetch = () => fetchOwner === owner && readMeta().epoch === epoch;
    busy = true;
    lastEmptyReason = '';
    try {
      const playing = s.song ? { id: s.song.id || '', title: s.song.title || '', artist: s.song.artist || '' } : null;
      const ahead = s.queue.slice(s.index + 1, s.index + 4).map(x => ({ title: x.title || '', artist: x.artist || '' }));     // 后面还排着什么：她接的时候好衔接
      // 队列不设上限了：只带最后 2000 首（服务端也只看 2000 个），刚放过的和后面排着的都在里头
      const r = await request({ queue: s.queue.slice(-2000).map(x => x.id), exclude: rejected.map(x => x.id), rejected: rejected.map(x => ({ title: x.title || '', artist: x.artist || '' })), now: playing, ahead, direction });
      if (!currentFetch()) return false;
      if (r.on === false) { off = true; return false; }
      // 200 + 空 songs + reason：挑失败不是「没歌」，照实说（backend-standard 规范 1）；
      // 但若后台静默预取时队列后面仍有待播歌曲，不提前挂出与当前播放互相矛盾的提示，留到真正播至队尾再准确说明。
      if (!r.songs?.length) {
        blockedUntil = now() + retryAfter;
        const reason = r.reason ? String(r.reason).slice(0, 80) : '';
        lastEmptyReason = reason;
        const cur = engine.snapshot();
        const hasUpcoming = cur.index < cur.queue.length - 1;
        const isSilentPrefetch = !direction && !rejected.length && !next && !explicit;
        if (reason && !(isSilentPrefetch && hasUpcoming)) show(null, reason);
        return false;
      }
      if (!direction && !rejected.length && suspendContinue?.()) return false;
      const done = await engine.command('append_picks', { songs: r.songs, next }, { expectedEpoch: epoch, by: 'nijika' });
      if (!currentFetch() || !done.added?.length) return false;            // 队列被换掉或撤掉属时序竞态，不算用户忽略
      // 2026-12-01 用户决定关闭听歌小提案：自动接歌静默完成，不弹出提案气泡
      show(null);
      return true;
    } catch (err) {
      if (!currentFetch()) return false;
      // 连不上 ≠ 没歌：网络/接口失败照实说（backend-standard 规范 1）
      blockedUntil = now() + retryAfter;
      show(null, String(err?.message || err || '这会儿没接上').slice(0, 80));
      return false;
    }
    finally { if (fetchOwner === owner) { fetchOwner = null; busy = false; } }
  }
  // 2026-12-01 用户决定关闭主动听歌小提案：仅保留用户主动点的「说说这首」（about）
  async function say(trigger) {
    if (trigger !== 'about') return false;
    const s = engine.snapshot();
    if (!s.song || thinking) return false;
    const songId = s.song.id;
    thinking = true; notify();
    try {
      const r = await ask({ trigger, song_id: songId });
      if (!r.offer?.line) {
        // 用户点「说说这首」：200+空+reason 照实说，不装成没反应
        if (r.reason) show(null, String(r.reason).slice(0, 80));
        return false;
      }
      if (engine.current()?.id !== songId) return false;   // 她想好的时候这首已经换掉了
      show({ ...r.offer, forSong: songId });
      return true;
    } catch {
      show(null, '这会儿没接上，再试一次');
      return false;
    }
    finally { thinking = false; notify(); }
  }
  async function pollBrought() {
    if (!bring || polling) return;
    polling = true; lastPoll = now();
    try {
      const r = await bring.status();
      broughtIds = new Set(r.ids || []); bringOn = r.on !== false; bringAvailable = Boolean(r.available);
      notify();
    } catch { /* 入库服务连不上：下次再看 */ }
    finally { polling = false; }
  }
  function checkBring(s) {
    if (!bring || s.status !== 'playing') return;
    const today = new Date(now()).toDateString();
    if (bringDay !== today) { bringDay = today; lastPoll = now(); Promise.resolve().then(() => bring.start()).catch(() => {}).finally(() => pollBrought()); return; }
    if (now() - lastPoll > pollEvery) pollBrought();
  }
  function checkProgress() {
    const s = readMeta();
    checkBring(s);
  }
  function check() {
    const s = readMeta();
    detachStaleFetch(s.epoch);
    checkBring(s);
    if (declined && declined !== s.song?.id) declined = null;
    if (offer?.remark && offer.forSong && offer.forSong !== s.song?.id) show(null);       // 说的是上一首：换歌了就收起来
    if (!switchReady || off || busy || acting || now() < blockedUntil || s.status !== 'playing' || s.repeat !== 'off' || !s.song || suspendContinue?.()) return;
    const qLen = s.queueLength ?? (Array.isArray(s.queue) ? s.queue.length : engine.snapshot().queue.length);
    if (qLen - 1 - s.index >= lowWater || declined === s.song.id) return;
    fetchPicks();
  }
  // 还没放歌时用户点了「让虹夏挑着放」：她挑一批直接开始放。播放是用户点的，歌带她的标记；不看「播完接着放」的开关。
  async function startRadio() {
    if (busy || acting) return false;
    busy = true;
    show(null, '正在选曲…');
    try {
      const r = await request({ queue: [], exclude: [], rejected: [], now: null, ahead: [], direction: '', start: true });
      if (!r.songs?.length) {
        show(null, r.reason ? String(r.reason).slice(0, 80) : '这会儿没挑出来，再试一次');
        return false;
      }
      const done = await engine.command('play', { songs: r.songs, mark: 'nijika' });
      show(null);
      return Boolean(done.ok);
    } catch { show(null, '这会儿没挑出来，再试一次'); return false; }
    finally { busy = false; notify(); }
  }
  // 内核问：队列放完了，还有没有要接的。返回 true 表示歌已经在队列里了。
  async function more() {
    const s = engine.snapshot();
    detachStaleFetch(s.epoch);
    if (!switchReady || off || !s.song || declined === s.song.id || suspendContinue?.()) return false;
    if (s.index < s.queue.length - 1) return true;
    const p = inflight || (acting ? null : fetchPicks({ explicit: true }));
    if (!p) return false;
    if (!offer) show(null, '正在选曲…');
    let t;
    const ok = await Promise.race([p, new Promise(r => { t = setTimeout(() => r(false), moreTimeout); })]);
    clearTimeout(t);
    const z = engine.snapshot();
    if (z.epoch !== s.epoch) return false;
    if (ok && z.index < z.queue.length - 1) return true;
    if (!offer) {
      if (lastEmptyReason) show(null, `队列已播完：${lastEmptyReason}`);
      else show(null, '这会儿没接上，再按一次下一首重试');
    }
    return false;
  }
  // 选项对应的动作。没登记的动作不执行。
  const actions = {
    'music.undo_picks': async () => {
      const r = await engine.command('undo_picks'), gone = r.removed || [];
      declined = engine.current()?.id || null;
      settle('rejected', 'music.undo_picks');
      show(null, gone.length ? `撤掉了 ${gone.length} 首` : '没有可撤的了', gone.length ? async () => { declined = null; await engine.command('append_picks', { songs: gone }, { by: 'nijika' }); } : null);
    },
    'music.repick': async () => {
      const r = await engine.command('undo_picks'), old = r.removed || [];
      settle('adopted', 'music.repick');
      if (await fetchPicks({ rejected: old })) return;
      if (old.length) await engine.command('append_picks', { songs: old }, { by: 'nijika' });   // 换不出来：原来那批放回去
      // fetchPicks 已用 200+reason 写过 result 时不要盖成「挑不出」
      if (!result) show(null, '这会儿挑不出别的了');
    },
    // 用户点了她给的方向：她排的、还没放到的先撤掉，按这个方向重新挑，接在正在放的这首后面
    'music.steer': async (arg) => {
      settle('adopted', 'music.steer', { arg });
      const r = await engine.command('undo_picks'), old = r.removed || [];
      if (await fetchPicks({ rejected: old, direction: String(arg || ''), next: true })) return;
      if (old.length) await engine.command('append_picks', { songs: old }, { by: 'nijika' });
      if (!result) show(null, '这会儿挑不出来');
    },
    'music.queue_album': async () => {
      const song = engine.current();
      settle('adopted', 'music.queue_album');
      const r = song?.albumId ? await album(song.albumId) : { songs: [] }, queued = new Set(engine.snapshot().queue.map(x => x.id));
      const done = await engine.command('append_picks', { songs: (r.songs || []).filter(x => !queued.has(x.id)), next: true }, { by: 'user' });
      const addedIds = new Set((done.added || []).map(x => x.id));
      const n = addedIds.size;
      show(null, n ? `接了同专辑的 ${n} 首` : '这张专辑没有别的歌可接了', n ? async () => {
        const snap = engine.snapshot();
        for (let i = snap.queue.length - 1; i > snap.index; i--) {
          if (addedIds.has(snap.queue[i].id)) await engine.command('remove', { index: i });
        }
      } : null);
    },
    // 她带来的歌：用户点选排入，标为 user，不被自动续播的撤回/重挑误删
    'music.queue_brought': async () => {
      const songs = offer?.songs || [];
      settle('adopted', 'music.queue_brought');
      const done = await engine.command('append_picks', { songs, next: true }, { by: 'user' });
      const addedIds = new Set((done.added || []).map(x => x.id));
      const n = addedIds.size;
      show(null, n ? `接上了 ${n} 首` : '已经在队列里了', n ? async () => {
        const snap = engine.snapshot();
        for (let i = snap.queue.length - 1; i > snap.index; i--) {
          if (addedIds.has(snap.queue[i].id)) await engine.command('remove', { index: i });
        }
      } : null);
    },
    // 她问「要我下这首吗」：同意才去下
    'music.bring_one': async (arg) => {
      settle('adopted', 'music.bring_one', { arg });
      const r = await bring.approve(Number(arg));
      show(null, r.ok ? '去下了，进了曲库再告诉你' : (r.message || '没下成'));
    },
    'music.bring_skip': async (arg) => {
      settle('rejected', 'music.bring_skip', { arg });
      await bring.skip(Number(arg));
      show(null, '好，不下');
    },
    'music.star': async () => {
      const song = engine.current(); if (!song) return;
      settle('adopted', 'music.star');
      await star(song.id, true); engine.updateSong(song.id, { starred: true });
      show(null, `收藏了《${song.title || '这首'}》`, async () => { await star(song.id, false); engine.updateSong(song.id, { starred: false }); });
    },
  };
  return {
    check,
    checkProgress,
    more,
    startRadio,
    can: action => Object.hasOwn(actions, action),
    async act(action, arg) {
      if (!Object.hasOwn(actions, action) || busy || acting) return false;
      acting = true;                                      // 动作中途队列会变，别让自动接歌插进来
      try { await actions[action](arg); } catch { show(null, '没做成，再试一次'); } finally { acting = false; }
      return true;
    },
    async restore() {                                     // 撤销刚才那一步
      if (!undo) return;
      const fn = undo; acting = true;
      try { await fn(); } finally { acting = false; }
      show(null);
    },
    say,
    hint() {},   // 2026-12-01 关闭听歌小提案：连切三首不再主动弹气泡
    mute() { settle('rejected', 'mute', { mute: true }); show(null, '好，这类不再提了'); },   // 别再提这个
    // 不要这首：只对她带来的歌有效。从曲库撤回，然后放下一首（这是用户自己点的）。
    async unwant() {
      const song = engine.current();
      if (!bring || !song || !broughtIds.has(song.id) || acting) return false;
      acting = true;
      try {
        const r = await bring.withdraw(song.id);
        broughtIds.delete(song.id);
        const at = engine.snapshot().index;
        await engine.command('next');
        await engine.command('remove', { index: at });
        show(null, `撤回了《${r.title || song.title || '这首'}》`);
      } catch { show(null, '没撤成，再试一次'); }
      finally { acting = false; }
      return true;
    },
    async setBring(on) { if (bring) { await bring.setSwitch(on); bringOn = on; notify(); } },
    pollBrought,
    async setOn(on) { await saveSwitch(on); switchReady = true; off = !on; if (on) { blockedUntil = 0; declined = null; check(); } notify(); },
    syncSwitch(on) { switchReady = true; off = !on; },
    state: () => ({ offer, result, canRestore: Boolean(undo), pending: pending(), on: !off, busy, thinking,
      brought: Boolean(engine.current() && broughtIds.has(engine.current().id)), bringOn, bringAvailable }),
  };
}

// 「聊这首」（2026-11-11，第三版第 5 块）：音乐 App、顶栏弹层、主页音乐卡三处共用同一个入口。
// 这里不碰对话界面：派发 `hakoniwa:chat-song`，由桌面壳（os.js）接住后打开和她的对话、光标落在输入框。
// 事件 detail：{ song: {id, title, artist, album}, target: {area, title, context}, handled }。
// 壳接住时把 detail.handled 设成 true，并用 target 当回复对象（见 os.js 里 bridge.reply(target)）；没人接住就返回 false。
// 她知不知道在放什么不靠这里：服务端在对话提示里自动带正在放的这首（不看「虹夏配合」开关）。
export function songChatTarget(song) {
  const title = String(song?.title || '').trim();
  if (!title) return null;
  const artist = String(song?.artist || '').trim();
  return {
    area: '音乐',
    title: `聊聊《${title}》`,
    context: `我正在听《${title}》${artist ? `（${artist}）` : ''}，想跟你聊聊这首歌。`,
  };
}

export function openSongChat(song) {
  const target = songChatTarget(song);
  if (!target || typeof window === 'undefined') return false;
  const detail = {
    song: { id: song.id || '', title: song.title, artist: song.artist || '', album: song.album || '' },
    target,
    handled: false,
  };
  window.dispatchEvent(new CustomEvent('hakoniwa:chat-song', { detail }));
  return detail.handled;
}
