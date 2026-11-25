// 听歌曲绘 v2：用户在播放页点「曲绘」才画（2026-11-16 需求说明：「曲绘感觉还是手动点击触发吧 不设上限」）。
// 服务端已改为异步画桌串行队列（支持分镜工具联网查歌与网络/封面参考图），这里只负责：
// 1. 点一下画（或取缓存）、再点收起、切歌/离开听歌页/开 MV 时自动淡回原背景；
// 2. 支持 GET /status 轮询 + SSE 事件提前唤醒；
// 3. 支持「重画这一张」与切换设置时平滑切换显示中的曲绘变体。

// 2026-11-16 用户点选（年轮 ）：画什么加四种、画风加「轮换」「限定范围」、跟着此刻走、一首歌多张可切换、收藏的歌自动画；
// 同日「曲绘可以暂时改变所有壁纸」：曲绘盖上后离开听歌页也留着，换歌或再点「曲绘」才淡回原壁纸。
export const SUBJECTS = [['song', '这首歌'], ['nijika', '助手形象'], ['character', '歌中人物'], ['example_band', '乐队群像'],
  ['scenery', '风景'], ['nijika_cast', '助手同框']];
export const STYLES = [['auto', '按歌挑'], ['preset', '固定一种'], ['rotate', '轮换'], ['limited', '限定范围']];
export const STYLE_CATALOG = [['film', '胶片水彩'], ['hechima', '暖色赛璐珞'], ['xilmo', '厚涂笔触'], ['rella', '逆光光影'], ['mignon', '柔焦手绘'],
  ['pencil', '彩铅水粉绘本'], ['pastel', '色粉笔手绘'], ['marker', '马克笔速写'],
  ['tv', 'TV 动画'], ['movie', '动画电影'], ['citypop', 'City Pop'], ['watercolor', '透明水彩'], ['editorial', '杂志编辑风'],
  ['popmanga', '波普漫画'], ['gouache', '水粉手绘'], ['riso', '孔版印刷']];
export const AUTO_AFTER_SECONDS = 10;   // 自动画默认要先听满 10 秒，免得快速切歌白画；设置面板里可调（0 是一放就画）
export const AUTO_AFTER_MAX = 600;
const prefs = { albumReuse: false, subject: 'song', style: 'auto', stylePool: STYLE_CATALOG.map(([k]) => k), moment: false, autoFav: true, autoAll: false, everywhere: true, keep: false, styleFixed: 'film', autoAfter: AUTO_AFTER_SECONDS };
// 固定一种画风时，每种画风各存一张（固定胶片还叫 xxx-preset，和以前画的接得上）
const variantNow = () => (prefs.style === 'preset' && prefs.styleFixed !== 'film'
  ? `${prefs.subject}-preset.${prefs.styleFixed}` : `${prefs.subject}-${prefs.style}`);
const prefListeners = new Set();
const stateListeners = new Set();
let active = null;   // 空间页里那一个曲绘控制器；播放页的按钮经它去画

export function songArtPrefs() {
  return { albumReuse: prefs.albumReuse, subject: prefs.subject, style: prefs.style, stylePool: [...prefs.stylePool],
    moment: prefs.moment, autoFav: prefs.autoFav, autoAll: prefs.autoAll, everywhere: prefs.everywhere, keep: prefs.keep, styleFixed: prefs.styleFixed, autoAfter: prefs.autoAfter };
}

export function applySongArtPrefs(patch = {}) {
  if (typeof patch.albumReuse === 'boolean') prefs.albumReuse = patch.albumReuse;
  if (SUBJECTS.some(([id]) => id === patch.subject)) prefs.subject = patch.subject;
  if (STYLES.some(([id]) => id === patch.style)) prefs.style = patch.style;
  if (Array.isArray(patch.stylePool)) {
    const pool = STYLE_CATALOG.map(([k]) => k).filter((k) => patch.stylePool.includes(k));
    if (pool.length) prefs.stylePool = pool;
  }
  if (typeof patch.moment === 'boolean') prefs.moment = patch.moment;
  if (typeof patch.autoFav === 'boolean') prefs.autoFav = patch.autoFav;
  if (typeof patch.autoAll === 'boolean') prefs.autoAll = patch.autoAll;
  if (typeof patch.everywhere === 'boolean') prefs.everywhere = patch.everywhere;
  if (STYLE_CATALOG.some(([id]) => id === patch.styleFixed)) prefs.styleFixed = patch.styleFixed;
  if (Number.isInteger(patch.autoAfter) && patch.autoAfter >= 0 && patch.autoAfter <= AUTO_AFTER_MAX) prefs.autoAfter = patch.autoAfter;
  if (typeof patch.keep === 'boolean') { prefs.keep = patch.keep; active?.keepChanged?.(); }
  const now = songArtPrefs();
  for (const fn of prefListeners) fn(now);
  emit();   // 换了设置，按钮要看盖着的是不是这一种
  return now;
}

export function subscribeSongArt(fn) {
  prefListeners.add(fn);
  return () => prefListeners.delete(fn);
}

/** 按钮要的状态：idle 没盖着；busy 正在画；shown 当前这首的曲绘盖着。 */
export function songArtState() {
  return active ? active.state() : 'idle';
}

export function songArtMeta() {
  return active ? active.meta() : { shown: false, workId: 0, stage: '', variant: variantNow(), count: 0, index: 0 };
}

/** 「一首歌多张可切换」：换到这首的下一张曲绘（各种设置、每次重画画过的都算），记住这首选的是哪张。 */
export function cycleSongArt() {
  return active ? active.cycle() : Promise.resolve({ ok: false, error: '播放页还没准备好' });
}

export function subscribeSongArtState(fn) {
  stateListeners.add(fn);
  return () => stateListeners.delete(fn);
}

/** 播放页「曲绘」按钮：没盖着就画（或取已画好的）这首；盖着就淡回原来的背景。 */
export function toggleSongArt() {
  return active ? active.toggle() : Promise.resolve({ ok: false, error: '播放页还没准备好' });
}

/** 在「曲绘设置」里点「重画这一张」：强制重跑分镜与生图并替换当前显示。 */
export function redrawSongArt(note = '') {
  return active ? active.redraw(note) : Promise.resolve({ ok: false, error: '播放页还没准备好' });
}

/** 如果现在正盖着曲绘且刚换了设置，直接切到新设置的变体。 */
export function switchSongArtVariant() {
  return active ? active.switchVariant() : Promise.resolve({ ok: true });
}

/** 离开听歌页或打开嵌入式 MV 时暂收曲绘，回到原壁纸。 */
export function suspendSongArt() {
  active?.suspend?.();
}

/** 「曲绘也盖住其他页面」关着时：离开听歌页先把曲绘收到幕后（回到原壁纸，记着是哪张），回来再盖上。 */
export function parkSongArt() {
  active?.park?.();
}

export function unparkSongArt() {
  active?.unpark?.();
}

/** 外部（如切换光学卡带、手动换壁纸）把背景换掉时同步本地状态。 */
export function syncSongArtCleared(opts = {}) {
  active?.syncCleared?.(opts);
}

function emit() {
  const s = songArtState();
  for (const fn of stateListeners) fn(s);
}

export function createSongArt({
  getSnap,
  post,
  get = null,
  showArt,
  restore,
  loadSettings = null,
  target = globalThis,
  sleep = (ms) => new Promise((r) => setTimeout(r, ms)),
  waitTries = 90,
} = {}) {
  let shownFor = '';   // 正盖着曲绘的那首
  let shownVariant = '';
  let shownWorkId = 0;
  let shownUrl = '';
  let images = [];     // 这首画过的所有曲绘（新的在前），换一张用
  let busyFor = '';    // 正在画的那首
  const dismissed = new Set();   // 这次播放里用户自己收起过的：收藏自动画不再盖上去
  const autoTried = new Set();   // 这次播放里已经自动请求过的
  let lastSongId = '';
  let parked = false;   // 「曲绘也盖住其他页面」关着、人又不在听歌页：曲绘收在幕后
  let busyStage = '';
  let gen = 0;         // 切歌或收回时加一，晚到的图不再盖上去
  let disposed = false;
  let wakeWait = null;

  const currentSong = () => {
    const snap = getSnap() || {};
    return snap.song && snap.song.id ? snap.song : null;
  };

  function wake() {
    const fn = wakeWait;
    wakeWait = null;
    fn?.();
  }

  function clear() {
    gen += 1;
    busyFor = '';
    busyStage = '';
    wake();
    const hadShown = Boolean(shownFor);
    shownFor = '';
    shownVariant = '';
    shownWorkId = 0;
    shownUrl = '';
    images = [];
    if (hadShown && !parked) restore();
    if (hadShown) pin('');
    emit();
  }

  // 「曲绘留作桌面」开着时，把盖着的是哪张记到服务端（刷新、换设备打开还是它）；url 传空是清掉。记不上不影响显示
  function pin(url) {
    if (!prefs.keep || !post) return;
    Promise.resolve(post('/api/music/song-art/pin', url ? { song_id: shownFor, variant: shownVariant, url } : { url: '' })).catch(() => {});
  }

  // 收在幕后时只记着，不往背景上画；回到听歌页再盖上
  function paint(url) {
    if (!parked) showArt(url);
    pin(url);
  }

  // 盖着的这张在列表里是第几张：刚画好或缓存的地址是 /song-art/…/image，列表里是画桌的图地址，对不上时按设置认
  // （那张就是这种设置最新的一张）。2026-11-16 线上：认不出时第一次「换一张」换到的还是同一张。
  function shownIndex() {
    let at = images.findIndex((im) => im.url === shownUrl);
    if (at < 0) at = images.findIndex((im) => im.variant === shownVariant);
    return at;
  }

  const pickKey = (id) => `hk.songart.pick.${id}`;
  function rememberPick(id, imageId) {
    try { localStorage.setItem(pickKey(id), String(imageId)); } catch { /* 记不住就算了 */ }
  }
  function rememberedPick(id) {
    try { return localStorage.getItem(pickKey(id)) || ''; } catch { return ''; }
  }

  async function loadImages(id) {
    if (!get) return [];
    try {
      const out = await get(`/api/music/song-art/${encodeURIComponent(id)}/images`);
      return Array.isArray(out?.images) ? out.images : [];
    } catch { return []; }
  }

  /** 盖上之后取这首的全部曲绘；不是刚画出来的，就换成上次在这首选的那张。 */
  async function afterShown(id, my, fresh) {
    const list = await loadImages(id);
    if (disposed || my !== gen || shownFor !== id) return;
    images = list;
    if (!fresh) {
      const want = rememberedPick(id);
      const hit = want && list.find((im) => String(im.image_id) === want);
      if (hit && hit.url !== shownUrl) { shownUrl = hit.url; paint(hit.url); }
    }
    emit();
  }

  // 背景被换掉了。「留作桌面」开着、又不是用户自己换的（主题切换、启动时套壁纸）：把曲绘盖回去；用户自己换壁纸才算取消
  function syncCleared({ byUser = false } = {}) {
    if (!shownFor) return;
    if (prefs.keep && !byUser && shownUrl && !parked) {
      const url = shownUrl;
      Promise.resolve().then(() => { if (!disposed && shownUrl === url && !parked) showArt(url); });
      return;
    }
    pin('');
    shownFor = '';
    shownVariant = '';
    shownWorkId = 0;
    shownUrl = '';
    images = [];
    emit();
  }

  function onMusic() {
    if (disposed) return;
    const snap = getSnap() || {};
    const song = snap.song && snap.song.id ? snap.song : null;
    const id = song ? String(song.id) : '';
    if (id !== lastSongId) {            // 换了一首：这首重新算一次播放
      lastSongId = id;
      dismissed.delete(id);
      autoTried.delete(id);
    }
    // 「留作桌面」开着：换歌、放完都不收，留到下一张盖上；只取消别的歌还在画的那张
    if (prefs.keep) {
      if (busyFor && busyFor !== id) { gen += 1; busyFor = ''; busyStage = ''; wake(); emit(); }
    } else if ((shownFor && shownFor !== id) || (busyFor && busyFor !== id)) clear();
    // 自动画：开了「自动曲绘」每首都画，否则只画收藏的歌。
    // 听满设置的秒数、这次没收起过、还没盖着也没在画才画；画过的直接盖上
    const wantAuto = prefs.autoAll || (prefs.autoFav && song?.starred);
    if (song && wantAuto && shownFor !== id && !busyFor && !dismissed.has(id) && !autoTried.has(id)
        && (Number(snap.listened) || 0) >= prefs.autoAfter) {
      autoTried.add(id);
      void draw(song, { auto: prefs.autoAll ? 'all' : true });
    }
  }

  function onProgress(ev) {
    if (disposed || busyFor || (!prefs.autoAll && !prefs.autoFav)) return;
    const p = ev?.detail;
    const id = p?.songId || lastSongId;
    if (!id || shownFor === id || dismissed.has(id) || autoTried.has(id)) return;
    const listened = Number(p?.listened);
    if (Number.isFinite(listened) && listened < prefs.autoAfter) return;
    onMusic();
  }

  function onResourceChanged(ev) {
    if (disposed || !busyFor) return;
    const col = ev?.detail?.collection;
    if (!col || col === 'song_art' || col === 'atelier') wake();
  }

  function waitNext(ms) {
    return new Promise((resolve) => {
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        if (wakeWait === finish) wakeWait = null;
        resolve();
      };
      wakeWait = finish;
      Promise.resolve(sleep(ms)).then(finish, finish);
    });
  }

  async function draw(song, { redraw = false, note = '', auto = false } = {}) {
    const id = String(song.id);
    const my = ++gen;
    busyFor = id;
    busyStage = 'storyboarding';
    emit();
    const body = {
      song_id: id,
      title: song.title || '',
      artist: song.artist || '',
      album: song.album || '',
      album_id: song.albumId || '',
      ...(song.coverArt ? { cover_id: String(song.coverArt) } : {}),
      ...(redraw ? { redraw: true, note: String(note || '') } : {}),
      ...(auto ? { auto } : {}),
    };
    const wantVariant = variantNow();
    try {
      let response = await post('/api/music/song-art', body);
      for (let tries = 0; ; tries += 1) {
        if (disposed || my !== gen) return { ok: false, stale: true };
        if (response && response.mode === 'wait' && tries < waitTries) {
          if (response.stage) {
            busyStage = String(response.stage);
            emit();
          }
          await waitNext(2500);
          if (disposed || my !== gen) return { ok: false, stale: true };
          const v = response.variant || wantVariant;
          response = get
            ? await get(`/api/music/song-art/${encodeURIComponent(id)}/status?v=${encodeURIComponent(v)}`)
            : await post('/api/music/song-art', {
                song_id: id, title: body.title, artist: body.artist, album: body.album, album_id: body.album_id,
              });
          continue;
        }
        busyFor = '';
        busyStage = '';
        if (response && response.ok !== false && response.mode === 'art' && response.url) {
          if (auto && dismissed.has(id)) { emit(); return { ok: true, mode: 'skipped' }; }
          shownFor = id;
          shownVariant = response.variant || wantVariant;
          shownWorkId = Number(response.atelier_work_id) || 0;
          shownUrl = response.url;
          paint(response.url);
          emit();
          void afterShown(id, my, Boolean(response.generated) || redraw);
          return response;
        }
        if (response && response.mode === 'off') { emit(); return { ok: true, mode: 'off' }; }
        emit();
        if (response && response.mode === 'hold') return { ok: false, error: '壁纸锁定着，没换' };
        if (response && response.mode === 'wait') return { ok: false, error: '这首还在画，过一会再点' };
        return { ok: false, error: (response && response.error) || '没画成，再点一次试试' };
      }
    } catch (err) {
      if (!disposed && my === gen) {
        busyFor = '';
        busyStage = '';
        emit();
      }
      return { ok: false, error: err?.message || '没画成，再点一次试试' };
    }
  }

  const apiObj = {
    state() {
      const song = currentSong();
      const id = song ? String(song.id) : '';
      if (busyFor && busyFor === id) return 'busy';
      if (shownFor && shownFor === id && shownVariant === variantNow()) return 'shown';
      return 'idle';
    },
    meta() {
      const song = currentSong();
      const id = song ? String(song.id) : '';
      const mine = Boolean(shownFor && shownFor === id);
      const at = mine ? shownIndex() : -1;
      return {
        shown: mine,
        workId: mine ? shownWorkId : 0,
        stage: busyFor && busyFor === id ? busyStage : '',
        variant: variantNow(),
        count: mine ? images.length : 0,
        index: at >= 0 ? at : 0,
      };
    },
    async cycle() {
      if (disposed) return { ok: false };
      const song = currentSong();
      if (!song) return { ok: false, error: '先放一首歌' };
      const id = String(song.id);
      if (shownFor !== id) return { ok: false, error: '先点「曲绘」盖上一张' };
      if (!images.length) images = await loadImages(id);
      if (images.length < 2) return { ok: false, error: '这首只画过一张，点「重画这一张」再画一张' };
      const at = shownIndex();
      const next = images[(at + 1) % images.length];
      shownUrl = next.url;
      paint(next.url);
      rememberPick(id, next.image_id);
      emit();
      return { ok: true, image: next };
    },
    async toggle() {
      if (disposed) return { ok: false };
      const song = currentSong();
      if (!song) return { ok: false, error: '先放一首歌' };
      const id = String(song.id);
      if (busyFor === id) return { ok: false, busy: true };
      if (shownFor === id && shownVariant === variantNow()) { dismissed.add(id); clear(); return { ok: true, mode: 'restore' }; }
      dismissed.delete(id);
      return draw(song);
    },
    async redraw(note = '') {
      if (disposed) return { ok: false };
      const song = currentSong();
      if (!song) return { ok: false, error: '先放一首歌' };
      const id = String(song.id);
      if (busyFor === id) return { ok: false, busy: true };
      return draw(song, { redraw: true, note });
    },
    async switchVariant() {
      if (disposed) return { ok: false };
      const song = currentSong();
      if (!song) return { ok: true };
      const id = String(song.id);
      if (shownFor !== id || shownVariant === variantNow() || busyFor === id) return { ok: true };
      return draw(song);
    },
    suspend() {
      if (shownFor || busyFor) clear();
    },
    park() {
      if (parked) return;
      parked = true;
      if (shownFor) restore();
    },
    unpark() {
      if (!parked) return;
      parked = false;
      const song = currentSong();
      if (shownFor && shownUrl && (prefs.keep || (song && String(song.id) === shownFor))) showArt(shownUrl);
    },
    keepChanged() {
      if (prefs.keep) { if (shownFor && shownUrl) pin(shownUrl); return; }
      const song = currentSong();          // 关掉「留作桌面」：盖着的不是正在放的这首，就收回去
      if (shownFor && (!song || String(song.id) !== shownFor)) clear();
    },
    syncCleared,
    poke: onMusic,
    dispose() {
      disposed = true;
      gen += 1;
      wake();
      target.removeEventListener?.('nijika-music-change', onMusic);
      target.removeEventListener?.('nijika-music-progress', onProgress);
      target.removeEventListener?.('hakoniwa:resource-changed', onResourceChanged);
      if (active === apiObj) active = null;
      emit();
    },
  };

  target.addEventListener?.('nijika-music-change', onMusic);
  target.addEventListener?.('nijika-music-progress', onProgress);
  target.addEventListener?.('hakoniwa:resource-changed', onResourceChanged);
  active = apiObj;

  void (async () => {
    if (!loadSettings) return;
    try {
      const saved = await loadSettings();
      if (disposed || !saved) return;
      applySongArtPrefs({ albumReuse: Boolean(saved.album_reuse), subject: saved.subject, style: saved.style,
        stylePool: saved.style_pool, moment: Boolean(saved.moment), autoFav: saved.auto_favorites !== false,
        autoAll: Boolean(saved.auto_all), everywhere: saved.everywhere !== false, keep: Boolean(saved.keep), styleFixed: saved.style_fixed, autoAfter: saved.auto_after });
      // 「留作桌面」：上次留着的那张接着当桌面
      const p = saved.keep && saved.pinned && saved.pinned.url ? saved.pinned : null;
      if (p && !shownFor && !busyFor) {
        shownFor = String(p.song_id || '');
        shownVariant = String(p.variant || '');
        shownUrl = String(p.url);
        if (!parked) showArt(shownUrl);
        emit();
      }
    } catch { /* 读不到就按默认：不共用 */ }
  })();

  return apiObj;
}
