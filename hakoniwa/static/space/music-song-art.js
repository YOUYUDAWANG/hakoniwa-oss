// 听歌曲绘 v2：用户在播放页点「曲绘」才画（2026-11-16 需求：「曲绘感觉还是手动点击触发吧 不设上限」）。
// 服务端已改为异步画桌串行队列（支持分镜工具联网查歌与网络/封面参考图），这里只负责：
// 1. 点一下画（或取缓存）、再点收起、切歌/离开听歌页/开 MV 时自动淡回原背景；
// 2. 支持 GET /status 轮询 + SSE 事件提前唤醒；
// 3. 支持「重画这一张」与切换设置时平滑切换显示中的曲绘变体。

// 2026-11-16 用户点选（年轮 ref）：画什么加四种、画风加「轮换」「限定范围」、跟着此刻走、一首歌多张可切换、收藏的歌自动画；
// 同日「曲绘可以暂时改变所有壁纸」：曲绘盖上后离开听歌页也留着，换歌或再点「曲绘」才淡回原壁纸。
export const SUBJECT_MODES = [
  ['song', '按歌自由'], ['character', '原作角色'], ['scenery', '纯风景'], ['nijika_cast', '虹夏同框'], ['mix', '角色混搭'],
];
export const CAST_COUNTS = [
  ['auto', '看团大小'], ['all', '全员'], ['pick', '按歌挑'], ['few', '一两人'],
];
const STYLES = [['auto', '按歌挑'], ['preset', '固定一种'], ['rotate', '轮换'], ['limited', '限定范围']];
export const STYLE_CATALOG = [
  ['film', '胶片水彩'],
  ['bonnard', '色粉斑驳点彩'],
  ['oil', '柔润古典油彩'],
  ['pencil', '彩铅水粉绘本'],
  ['pastel', '炭笔色粉速写'],
  ['cel90s', '90年代赛璐珞'],
  ['monotype', '单版滚墨画'],
  ['oilpastel', '油画棒刮画'],
  ['signac', '水彩点彩手稿'],
  ['shinhanga', '新版画木刻'],
  ['xilmo', '夕末厚涂画布'],
  ['impasto', '印象阔笔油画'],
  ['pissarro', '干笔散点写生'],
];
export const DEFAULT_FAVORITE_STYLES = ['film', 'bonnard', 'pencil', 'cel90s'];
export const STYLE_FAMILIES = [
  { id: 'cinema', label: '胶片与动画', keys: ['film', 'cel90s', 'xilmo'] },
  { id: 'paper', label: '纸本与绘本', keys: ['pencil', 'oilpastel', 'signac'] },
  { id: 'print', label: '版画与东方', keys: ['monotype', 'shinhanga'] },
  { id: 'sketch', label: '油彩与色粉', keys: ['bonnard', 'oil', 'pastel', 'impasto', 'pissarro'] },
];
export const HIGHLIGHT_DIRECTOR_CHIPS = [
  ['frame_in_frame', '画中画窗景'],
  ['wide', '大远景留白'],
  ['closeup', '近景特写'],
  ['sunset', '黄昏橘调'],
  ['rain_night', '雨夜霓虹'],
  ['stage', '演出舞台'],
];
export const LEGACY_STYLE_KEYS = [
  'movie', 'nihonga', 'editorial', 'mineral', 'genga', 'fechin', 'croquis',
  'aquatint', 'papercut', 'cyanotype', 'riso', 'hechima', 'rella', 'mignon', 'marker', 'tv', 'citypop', 'watercolor', 'popmanga', 'gouache',
];
export const LEGACY_STYLE_LABELS = {
  movie: '清透剧场美术', nihonga: '岩彩烧银箔', editorial: '杂志编辑风',
  mineral: '麻纸枯墨散点', genga: '粗铅原画草图',
  fechin: '炭条刮刀速写', croquis: '枯笔错位淡彩',
  aquatint: '铜版蚀刻淡彩', papercut: '和纸叠层影箱',
  cyanotype: '蓝晒金泥手稿', riso: '复古丝网画报',
  hechima: 'へちま', rella: 'Rella', mignon: 'mignon', marker: '马克笔速写', tv: 'TV 动画',
  citypop: 'City Pop', watercolor: '透明水彩', popmanga: '波普漫画', gouache: '水粉手绘',
};
const ALL_STYLE_ORDER = [...STYLE_CATALOG.map(([k]) => k), ...LEGACY_STYLE_KEYS];
const LEGACY_DEFAULT_POOL_SIG = ['film', 'hechima', 'xilmo', 'rella', 'mignon', 'pencil', 'pastel', 'marker',
  'tv', 'movie', 'citypop', 'watercolor', 'editorial', 'popmanga', 'gouache', 'riso'].sort().join(',');
const PREV_14_DEFAULT_POOL_SIG = ['film', 'pencil', 'pastel', 'signac', 'bonnard', 'pissarro', 'mineral',
  'impasto', 'genga', 'fechin', 'croquis', 'xilmo', 'movie', 'riso'].sort().join(',');
const PREV_19_DEFAULT_POOL_KEYS = [
  'film', 'bonnard', 'editorial', 'pastel', 'shinhanga', 'nihonga', 'pencil', 'cel90s', 'monotype',
  'oilpastel', 'signac', 'pissarro', 'mineral', 'impasto', 'genga', 'fechin', 'croquis', 'xilmo', 'movie',
];
const PREV_18_DEFAULT_POOL_SIG = PREV_19_DEFAULT_POOL_KEYS.filter((k) => k !== 'xilmo').sort().join(',');
const PREV_19_DEFAULT_POOL_SIG = [...PREV_19_DEFAULT_POOL_KEYS].sort().join(',');
const PREV_20_DEFAULT_POOL_SIG = [...PREV_19_DEFAULT_POOL_KEYS.filter((k) => k !== 'editorial'), 'aquatint', 'papercut'].sort().join(',');
const PREV_22_DEFAULT_POOL_SIG = [...PREV_19_DEFAULT_POOL_KEYS.filter((k) => k !== 'editorial'), 'aquatint', 'papercut', 'cyanotype', 'riso'].sort().join(',');
const PREV_11_DEFAULT_POOL_SIG = [
  'film', 'bonnard', 'oil', 'pencil', 'cel90s', 'movie',
  'monotype', 'oilpastel', 'nihonga', 'pastel', 'editorial',
].sort().join(',');
export const AUTO_AFTER_SECONDS = 10;   // 自动画默认要先听满 10 秒，免得快速切歌白画；设置面板里可调（0 是一放就画）
export const AUTO_AFTER_MAX = 600;
export const BATCH_MAX_TOTAL = 9;
const prefs = {
  albumReuse: false, subject: 'song', cast: {}, castCount: 'auto', castFavorites: [], castCatalog: null, castLoading: true,
  style: 'auto', stylePool: STYLE_CATALOG.map(([k]) => k),
  favoriteStyles: [...DEFAULT_FAVORITE_STYLES],
  artForm: 'classic', formRotation: null, moment: false, autoFav: true, autoAll: false, everywhere: true, keep: false, styleFixed: 'film', autoAfter: AUTO_AFTER_SECONDS, drawCount: 1,
};
// 固定一种画风时，每种画风各存一张（固定胶片还叫 xxx-preset，和以前画的接得上）
function variantNow(serverVariant = '') {
  let subject = prefs.subject;
  if (subject === 'cast') {
    const picks = Object.entries(prefs.cast);
    if (picks.length !== 1) return serverVariant;
    const [[key, names]] = picks;
    const unit = prefs.castCatalog?.flatMap((work) => work.units).find((t) => t.key === key);
    subject = names?.length === 1
      ? unit?.members.find((role) => role.name === names[0])?.solo_variant || key
      : key;
  }
  const style = prefs.style === 'preset' && prefs.styleFixed !== 'film' ? `preset.${prefs.styleFixed}` : prefs.style;
  return `${subject}-${style}`;
}
const prefListeners = new Set();
const stateListeners = new Set();
let active = null;   // 空间页里那一个曲绘控制器；播放页的按钮经它去画

export function songArtPrefs() {
  return {
    albumReuse: prefs.albumReuse, subject: prefs.subject, cast: { ...prefs.cast },
    castCount: prefs.castCount, castFavorites: [...prefs.castFavorites],
    castCatalog: prefs.castCatalog, castLoading: prefs.castLoading,
    style: prefs.style, stylePool: [...prefs.stylePool],
    favoriteStyles: [...prefs.favoriteStyles],
    artForm: prefs.artForm, formRotation: structuredClone(prefs.formRotation), moment: prefs.moment, autoFav: prefs.autoFav, autoAll: prefs.autoAll, everywhere: prefs.everywhere,
    keep: prefs.keep, styleFixed: prefs.styleFixed, autoAfter: prefs.autoAfter, drawCount: prefs.drawCount,
  };
}

const prefEpoch = new Map();
function prefsEpochKey(key) {
  return ({ cast: 'subject', styleFixed: 'style', everywhere: 'keep', autoFav: 'autoAll' })[key] || key;
}

function untouchedPrefs(patch, started) {
  return Object.fromEntries(Object.entries(patch).filter(([key]) => {
    const group = prefsEpochKey(key);
    return prefEpoch.get(group) === started.get(group);
  }));
}

export function applySongArtPrefs(patch = {}) {
  for (const group of new Set(Object.keys(patch).map(prefsEpochKey))) prefEpoch.set(group, (prefEpoch.get(group) || 0) + 1);
  if (typeof patch.albumReuse === 'boolean') prefs.albumReuse = patch.albumReuse;
  if (Array.isArray(patch.castCatalog)) prefs.castCatalog = patch.castCatalog;
  if (typeof patch.castLoading === 'boolean') prefs.castLoading = patch.castLoading;
  if (patch.subject === 'cast' || SUBJECT_MODES.some(([id]) => id === patch.subject)) prefs.subject = patch.subject;
  if (prefs.subject !== 'cast' && prefs.subject !== 'mix') prefs.cast = {};
  else if (patch.cast) {
    prefs.cast = { ...patch.cast };
    if (!Object.keys(prefs.cast).length && prefs.subject === 'cast') prefs.subject = 'song';
  }
  if (CAST_COUNTS.some(([id]) => id === patch.castCount)) prefs.castCount = patch.castCount;
  if (Array.isArray(patch.castFavorites)) prefs.castFavorites = [...patch.castFavorites];
  if (STYLES.some(([id]) => id === patch.style)) prefs.style = patch.style;
  if (Array.isArray(patch.stylePool)) {
    const rawSet = new Set(patch.stylePool.map((x) => String(x || '').trim()).filter(Boolean));
    const sig = [...rawSet].sort().join(',');
    if (sig === LEGACY_DEFAULT_POOL_SIG || sig === PREV_14_DEFAULT_POOL_SIG || sig === PREV_18_DEFAULT_POOL_SIG || sig === PREV_19_DEFAULT_POOL_SIG || sig === PREV_20_DEFAULT_POOL_SIG || sig === PREV_22_DEFAULT_POOL_SIG || sig === PREV_11_DEFAULT_POOL_SIG) {
      prefs.stylePool = STYLE_CATALOG.map(([k]) => k);
    } else {
      const pool = ALL_STYLE_ORDER.filter((k) => rawSet.has(k));
      if (pool.length) prefs.stylePool = pool;
    }
  }
  if (Array.isArray(patch.favoriteStyles)) {
    const curatedSet = new Set(STYLE_CATALOG.map(([k]) => k));
    const favs = patch.favoriteStyles.map((x) => String(x || '').trim()).filter((k) => curatedSet.has(k));
    for (const d of DEFAULT_FAVORITE_STYLES) {
      if (favs.length >= 4) break;
      if (curatedSet.has(d) && !favs.includes(d)) favs.push(d);
    }
    if (favs.length) prefs.favoriteStyles = favs.slice(0, 4);
  }
  if (patch.formRotation !== undefined) prefs.formRotation = structuredClone(patch.formRotation);
  if (typeof patch.artForm === 'string') prefs.artForm = patch.artForm;
  if (typeof patch.moment === 'boolean') prefs.moment = patch.moment;
  if (typeof patch.autoFav === 'boolean') prefs.autoFav = patch.autoFav;
  if (typeof patch.autoAll === 'boolean') prefs.autoAll = patch.autoAll;
  if (typeof patch.everywhere === 'boolean') prefs.everywhere = patch.everywhere;
  if (ALL_STYLE_ORDER.includes(patch.styleFixed)) prefs.styleFixed = patch.styleFixed;
  if (Number.isInteger(patch.autoAfter) && patch.autoAfter >= 0 && patch.autoAfter <= AUTO_AFTER_MAX) prefs.autoAfter = patch.autoAfter;
  if (Number.isInteger(patch.drawCount) && patch.drawCount >= 1 && patch.drawCount <= BATCH_MAX_TOTAL) prefs.drawCount = patch.drawCount;
  if (typeof patch.keep === 'boolean' && prefs.keep !== patch.keep) {
    prefs.keep = patch.keep; active?.keepChanged?.();
  }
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
  return active ? active.meta() : {
    shown: false, shownSongId: '', carryingPrevSong: false, workId: 0, imageId: 0, starred: false, isCover: false, coverImageId: 0, archivedCount: 0,
    tasteTags: [], defectTags: [],
    stage: '', variant: variantNow(), count: 0, cachedCount: 0, index: 0, pendingCount: 0, queueCount: 0,
  };
}

export function songArtImages() {
  return active ? active.images() : [];
}

export function songArtQueue(songId = '') {
  return active ? active.queue(songId) : [];
}

export function cancelSongArtQueueItem(itemId, songId = '') {
  return active ? active.cancelQueueItem(itemId, songId) : Promise.resolve({ ok: false, error: '播放页还没准备好' });
}

/** 「一首歌多张可切换」：换到这首的下一张（或 step=-1 上一张）曲绘，记住这首选的是哪张。 */
export function cycleSongArt(step = 1) {
  return active ? active.cycle(step) : Promise.resolve({ ok: false, error: '播放页还没准备好' });
}

/** 直接把这首歌的某一张曲绘切到播放页背景上。 */
export function selectSongArt(imageId, songId = '') {
  return active ? active.selectImage(imageId, songId) : Promise.resolve({ ok: false, error: '播放页还没准备好' });
}

/** 钦定或清除当前歌曲的默认主封面（传入 0 / null 清除）。 */
export function setSongArtCover(imageId, songId = '') {
  return active ? active.setCover(imageId, songId) : Promise.resolve({ ok: false, error: '播放页还没准备好' });
}

/** 把画桌里的任意成图直接绑为当前在放（或指定）歌曲的曲绘并设为主封面。 */
export function bindAtelierSongArt(imageId, opts = {}) {
  if (active) return active.bindAtelierImage(imageId, opts);
  const iid = Number(imageId) || 0;
  if (!iid) return Promise.resolve({ ok: false, error: '图片编号不对' });
  return fetch('/api/music/song-art/bind', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ image_id: iid, ...(opts.songId ? { song_id: String(opts.songId) } : {}) }),
  }).then((r) => r.json()).catch((err) => ({ ok: false, error: err?.message || '没设上曲绘' }));
}

/** 归档隐藏或恢复某一张曲绘成图（不真删）。 */
export function archiveSongArtImage(imageId, archived = true, songId = '') {
  return active ? active.archiveImage(imageId, archived, songId) : Promise.resolve({ ok: false, error: '播放页还没准备好' });
}

/** 局部无痕修补快捷芯片：[实际发给模型的精准修补指令, 按钮短文案] */
export const REPAIR_QUICK_CHIPS = [
  ['删掉多余的手或手臂，只留正常两只手', '多余手/臂'],
  ['修补手指数量和姿态，保持五指自然清晰', '手指畸形'],
  ['修补手臂或裙腿与家具栏杆的穿模遮挡', '穿模遮挡'],
  ['把头颈朝向和五官修自然，不硬拧脖子', '脖子/五官'],
  ['头画大了，把人物改回约 6 头身精致小脸的正常比例', '头大/比例'],
];

/** 曲绘正负向快标与高频畸形快标（与后端 music_art_taste.py / music_song_art_v2.py 白名单保持一致） */
export const POSITIVE_TASTE_TAGS = [
  '画风绝', '穿搭可爱', '鞋袜戳', '脚好看', '关系性好', '情绪到位', '光影氛围佳',
];
export const NEGATIVE_TASTE_TAGS = [
  '头显大', '不够可爱', '画风油腻', '不像角色', '太腻太贴', '鞋袜违和',
];
export const DEFECT_QUICK_TAGS = [
  '手/多指', '肢体错位', '道具穿模', '透视崩坏',
];

/** 一键保存某张曲绘的正负向快标与畸形标（服务私人美学 DNA 闭环）。 */
export function saveSongArtTasteTags(imageId, opts = {}) {
  if (active && typeof active.saveTasteTags === 'function') return active.saveTasteTags(imageId, opts);
  const iid = Number(imageId) || 0;
  if (!iid) return Promise.resolve({ ok: false, error: '图片编号不对' });
  const body = {};
  if (Array.isArray(opts.tasteTags)) body.taste_tags = opts.tasteTags;
  if (Array.isArray(opts.defectTags)) body.defect_tags = opts.defectTags;
  if (Number.isInteger(opts.rating)) body.rating = opts.rating;
  if (opts.songId) body.song_id = String(opts.songId);
  return fetch(`/api/music/song-art/images/${iid}/taste`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }).then((r) => r.json()).catch((err) => ({ ok: false, error: err?.message || '快标保存失败' }));
}

export function fetchSongArtTasteDna() {
  return fetch('/api/music/song-art/taste-dna', { credentials: 'same-origin' })
    .then((r) => r.json())
    .catch((err) => ({ ok: false, error: err?.message || '读取美学 DNA 失败' }));
}

export function saveSongArtTasteDna(patch = {}) {
  return fetch('/api/music/song-art/taste-dna', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch || {}),
  }).then((r) => r.json()).catch((err) => ({ ok: false, error: err?.message || '保存美学 DNA 失败' }));
}

export function analyzeSongArtTasteDna() {
  return fetch('/api/music/song-art/taste-dna/analyze', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: '{}',
  }).then((r) => r.json()).catch((err) => ({ ok: false, error: err?.message || '视觉分析失败' }));
}

export function fetchSongArtPresets() {
  return fetch('/api/music/song-art/presets', { credentials: 'same-origin' })
    .then((r) => r.json())
    .catch((err) => ({ ok: false, error: err?.message || '读取画面预设失败' }));
}

export function mutateSongArtPresets(payload = {}) {
  return fetch('/api/music/song-art/presets', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload || {}),
  }).then((r) => r.json()).catch((err) => ({ ok: false, error: err?.message || '保存画面预设失败' }));
}

/** 彻底删除某一张曲绘成图（永久移除，不可恢复）。 */
export function deleteSongArtImage(imageId, songId = '') {
  return active ? active.deleteImage(imageId, songId) : Promise.resolve({ ok: false, error: '播放页还没准备好' });
}

/** 按一句话修改单张曲绘（约 35 秒出新图，接管封面，原图归档隐藏）。 */
export function repairSongArtImage(imageId, note = '', songId = '') {
  if (active) return active.repairImage(imageId, note, songId);
  const iid = Number(imageId) || 0;
  const cleanNote = String(note || '').trim();
  if (!iid) return Promise.resolve({ ok: false, error: '图片编号不对' });
  if (!cleanNote) return Promise.resolve({ ok: false, error: '请先写一句要修补哪一处' });
  return fetch(`/api/music/song-art/images/${iid}/repair`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ note: cleanNote, ...(songId ? { song_id: String(songId) } : {}) }),
  }).then((r) => r.json()).catch((err) => ({ ok: false, error: err?.message || '局部修补提交失败' }));
}

/** 读取、保存或搜索当前歌曲的角色底牌。 */
export function loadSongArtDeck(song = null) {
  return active ? active.fetchDeck(song) : Promise.resolve({ ok: false });
}

export function saveSongArtDeck(payload = {}) {
  return active ? active.saveDeck(payload) : Promise.resolve({ ok: false, error: '播放页还没准备好' });
}

export function searchSongArtDeck(query = '', song = null) {
  return active ? active.searchDeck(query, song) : Promise.resolve({ ok: false, error: '播放页还没准备好' });
}

/** 拉取当前歌曲（或指定 songId）的曲绘清单，可选包含已归档隐藏图（供选片灯箱）。 */
export function loadSongArtImages(opts = {}) {
  return active ? active.fetchImages(opts) : Promise.resolve({ ok: false, images: [], coverImageId: 0, archivedCount: 0, activeJobs: 0 });
}

/** 给盖着的这张曲绘打分：1 不好、2 普通、3 好；再点同一档撤掉。 */
export function rateSongArt(rating) {
  return active ? active.rate(rating) : Promise.resolve({ ok: false, error: '播放页还没准备好' });
}

/** 点赞收藏 / 取消收藏曲绘（同步写画桌 atelier_images.starred_at；knownStarred 可传调用方已知当前收藏态以支持非当前铺底图）。 */
export function toggleSongArtStar(imageId = 0, knownStarred = null) {
  return active ? active.toggleStar(imageId, knownStarred) : Promise.resolve({ ok: false, error: '播放页还没准备好' });
}

export function subscribeSongArtState(fn) {
  stateListeners.add(fn);
  return () => stateListeners.delete(fn);
}

/** 播放页「曲绘」按钮：没盖着就画（或取已画好的）这首；盖着就淡回原来的背景。 */
export function toggleSongArt(opts = {}) {
  return active ? active.toggle(opts) : Promise.resolve({ ok: false, error: '播放页还没准备好' });
}

export function hideSongArt() {
  return active ? active.hide() : { ok: true };
}

/** 在「曲绘设置」里点「重画这一张」：强制重跑分镜与生图并替换当前显示。 */
export function redrawSongArt(note = '', opts = {}) {
  return active ? active.redraw(note, opts) : Promise.resolve({ ok: false, error: '播放页还没准备好' });
}

/** 一次并行画多个版本组合（多主体 × 多画风）或同画风连抽多张（不同脑洞 / 同画面抽卡）。 */
export function batchDrawSongArt(opts = {}) {
  return active ? active.batchDraw(opts) : Promise.resolve({ ok: false, error: '播放页还没准备好' });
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

/** 连续故事播放器借用舞台背景铺帧，不改写单图 pin 状态。 */
export function enterSongArtStoryFrame(url) {
  active?.enterStoryFrame?.(url);
}

export function leaveSongArtStoryFrame() {
  active?.leaveStoryFrame?.();
}

function emit() {
  const s = songArtState();
  for (const fn of stateListeners) fn(s);
}

/** 判断单张曲绘成图属于横屏（landscape）还是竖屏（portrait）。 */
export function songArtItemOrientation(im) {
  if (im?.orientation === 'portrait' || im?.orientation === 'landscape') return im.orientation;
  const w = Number(im?.width) || 0;
  const h = Number(im?.height) || 0;
  return (w > 0 && h > w) ? 'portrait' : 'landscape';
}

/**
 * 统一判断当前运行环境的听歌曲绘朝向：
 * - 箱庭 Mac 壳与一切桌面端浏览器（含 Mac 窄窗口）始终保持 landscape，彻底隔离竖屏曲绘；
 * - 仅真实移动/触控竖屏设备在竖握（innerHeight > innerWidth）时返回 portrait。
 */
function encodeArtIntent(intent) {
  return {
    art_form: intent.artForm, form_rotation: intent.formRotation || undefined, subject: intent.subject, cast: intent.cast, cast_count: intent.castCount,
    style: intent.style, style_fixed: intent.styleFixed, style_pool: intent.stylePool, moment: intent.moment,
  };
}

export function songArtDrawSize(target = globalThis) {
  return resolveSongArtOrientation(target) === 'portrait' ? '852x1846' : '1536x1024';
}

export function resolveSongArtOrientation(win = globalThis) {
  const doc = win?.document || (win === globalThis ? globalThis?.document : null);
  if (win?.__hkShell || win?.__hkShellState || doc?.documentElement?.classList?.contains?.('hk-shell')) {
    return 'landscape';
  }
  const w = Number(win?.innerWidth || 0);
  const h = Number(win?.innerHeight || 0);
  if (!(w > 0 && h > 0 && h > w)) return 'landscape';
  const nav = win?.navigator;
  const ua = String(nav?.userAgent || '');
  const isMobileUA = /Android|iPhone|iPod|Mobile/i.test(ua);
  const coarseTouch = Boolean(
    win?.matchMedia?.('(pointer: coarse) and (hover: none)')?.matches
    && Number(nav?.maxTouchPoints || 0) > 0,
  );
  return (isMobileUA || coarseTouch) ? 'portrait' : 'landscape';
}

export function createSongArt({
  getSnap,
  post,
  get = null,
  showArt,
  restore,
  loadSettings = null,
  onArtSide = null,
  onQueueError = null,
  preloadCachedCount = false,
  target = globalThis,
  sleep = (ms) => new Promise((r) => setTimeout(r, ms)),
  waitTries = 270,
} = {}) {
  let shownFor = '';   // 正盖着曲绘的那首
  let shownTitle = '';
  let shownArtist = '';
  let shownVariant = '';
  let shownWorkId = 0;
  let shownImageId = 0;
  let shownStarred = false;
  let shownUrl = '';
  let images = [];     // 当前铺在舞台上的那组曲绘（主封面在前，其余新的在前），换一张用
  let imagesFor = '';
  const cachedCounts = new Map();
  // 图片地址 → 歌词贴哪边（服务端看成图判的 left / right，没判过是空串）；盖着的那张变了就告诉界面
  const sides = new Map();
  let sideSent = null, sideSrcSent = '';
  const lyricSideFor = (url) => sides.get(url) || '';
  function syncArtSide() {
    const next = lyricSideFor(shownUrl);
    if (next === sideSent && shownUrl === sideSrcSent) return;
    sideSent = next;
    sideSrcSent = shownUrl;
    onArtSide?.(next, shownUrl);
  }
  const songStateCache = new Map();
  const inflightLoads = new Map();
  const tasteWrites = new Map();
  const imageReadFences = new Map();
  const queuesBySong = new Map();
  const activeJobsBySong = new Map();
  const recentErrorsBySong = new Map();
  const lastNotifiedErrorBySong = new Map();
  const watchingSongs = new Set();
  const canceledOptIds = new Set();

  function notifySongArtError(songId, message) {
    const sid = String(songId || '');
    const msg = String(message || '').trim();
    if (!msg) return;
    const now = Date.now();
    const prev = lastNotifiedErrorBySong.get(sid);
    if (prev && prev.msg === msg && now - prev.at < 5000) return;
    lastNotifiedErrorBySong.set(sid, { msg, at: now });
    onQueueError?.(msg);
  }
  let coverImageId = 0;
  let archivedCount = 0;
  let starBusy = false;
  let busyFor = '';    // 正在单张画的那首
  let busyVariant = '';
  let batchFor = '';   // 正在队列绘制的那首
  let batchPending = 0;
  let batchGen = 0;
  const dismissed = new Set();   // 这次播放里用户自己收起过的：收藏自动画不再盖上去
  const autoTried = new Set();   // 这次播放里已经自动请求过的
  let lastSongId = '';
  let parked = false;   // 「曲绘也盖住其他页面」关着、人又不在听歌页：曲绘收在幕后
  let storyActive = false;
  let busyStage = '';
  let gen = 0;         // 切歌或收回时加一，晚到的图不再盖上去
  let disposed = false;
  let wakeWait = null;
  let wakeBatch = null;

  const currentSong = () => {
    const snap = getSnap() || {};
    return snap.song && snap.song.id ? snap.song : null;
  };

  function wake() {
    const fn = wakeWait;
    wakeWait = null;
    fn?.();
    const bfn = wakeBatch;
    wakeBatch = null;
    bfn?.();
  }

  function clear() {
    gen += 1;
    batchGen += 1;
    busyFor = '';
    busyVariant = '';
    busyStage = '';
    batchFor = '';
    batchPending = 0;
    wake();
    const hadShown = Boolean(shownFor);
    shownFor = '';
    shownTitle = '';
    shownArtist = '';
    shownVariant = '';
    shownWorkId = 0;
    shownImageId = 0;
    shownStarred = false;
    shownUrl = '';
    syncArtSide();
    images = [];
    imagesFor = '';
    coverImageId = 0;
    archivedCount = 0;
    if (hadShown && !parked) restore();
    if (hadShown) pin('');
    emit();
  }

  // 「曲绘留作桌面」开着时，把盖着的是哪张记到服务端（刷新、换设备打开还是它）；失败时回滚乐观锁定状态并弹出错误提示
  let lastPinned = { url: '', songId: '', variant: '' };
  let pinSeq = 0;
  function pin(url, { fromKeepToggle = false } = {}) {
    if (!prefs.keep || !post) return;
    const myPin = ++pinSeq;
    const targetUrl = String(url || '');
    const payload = targetUrl ? { song_id: shownFor, variant: shownVariant, url: targetUrl } : { url: '' };
    Promise.resolve(post('/api/music/song-art/pin', payload))
      .then((res) => {
        if (res && res.ok === false) {
          const err = new Error(res.error || '默认曲绘锁定没存上');
          err.serverMsg = res.error;
          throw err;
        }
        if (myPin === pinSeq) {
          lastPinned = { url: targetUrl, songId: shownFor, variant: shownVariant };
        }
      })
      .catch((err) => {
        if (disposed || myPin !== pinSeq) return;
        if (fromKeepToggle) {
          prefs.keep = false;
          const now = songArtPrefs();
          for (const fn of prefListeners) fn(now);
          const song = currentSong();
          if (shownFor && (!song || String(song.id) !== shownFor)) clear();
          else emit();
        } else if (lastPinned.url && shownUrl !== lastPinned.url && shownFor === lastPinned.songId) {
          shownUrl = lastPinned.url;
          if (lastPinned.variant) shownVariant = lastPinned.variant;
          if (!parked) showArt(shownUrl);
          syncArtSide();
          emit();
        }
        onQueueError?.(err?.serverMsg || '默认曲绘没存上，已恢复');
      });
  }

  // 收在幕后时只记着，不往背景上画；回到听歌页再盖上
  function paint(url) {
    if (!parked && !storyActive) showArt(url);
    pin(url);
    syncArtSide();
  }

  // 盖着的这张在列表里是第几张：优先按精确 image_id 对齐（防多张同为 auto/rotate 时永远跳回第 1 张），再按 url 或变体兜底
  function shownIndex() {
    if (imagesFor && shownFor && imagesFor !== shownFor) return -1;
    if (shownImageId) {
      const byId = images.findIndex((im) => Number(im.image_id) === Number(shownImageId));
      if (byId >= 0) return byId;
    }
    let at = images.findIndex((im) => im.url === shownUrl);
    if (at < 0 && !shownImageId && shownVariant) at = images.findIndex((im) => im.variant === shownVariant);
    return at;
  }

  let activeOrientation = resolveSongArtOrientation(target);

  function viewportOrientation() {
    activeOrientation = resolveSongArtOrientation(target);
    return activeOrientation;
  }

  function preferredDrawSize() {
    return viewportOrientation() === 'portrait' ? '852x1846' : '1536x1024';
  }

  const pickKey = (id) => `hk.songart.pick.${viewportOrientation()}.${id}`;
  function rememberPick(id, imageId) {
    try { localStorage.setItem(pickKey(id), String(imageId)); } catch { /* 记不住就算了 */ }
  }
  function rememberedPick(id) {
    try { return localStorage.getItem(pickKey(id)) || ''; } catch { return ''; }
  }

  function pickPreferredFromList(id, list, covId, fallbackUrl = '', fallbackVar = '') {
    if (!Array.isArray(list) || !list.length) return null;
    const coverHit = covId ? list.find((im) => Number(im.image_id) === Number(covId)) : null;
    if (coverHit) return coverHit;
    const want = rememberedPick(id);
    if (want) {
      const localHit = list.find((im) => String(im.image_id) === want);
      if (localHit) return localHit;
    }
    if (fallbackUrl) {
      const urlHit = list.find((im) => im.url === fallbackUrl);
      if (urlHit) return urlHit;
    }
    if (fallbackVar) {
      const varHit = list.find((im) => im.variant === fallbackVar);
      if (varHit) return varHit;
    }
    return list[0];
  }

  async function loadImagesState(id, { includeArchived = false, force = false } = {}) {
    const sid = String(id || '');
    if (!get || !sid) return { images: [], coverImageId: 0, archivedCount: 0, queue: [], activeJobs: 0 };
    if (!includeArchived && !force && songStateCache.has(sid)) {
      return songStateCache.get(sid);
    }
    if (!includeArchived && !force && inflightLoads.has(sid)) {
      return inflightLoads.get(sid);
    }
    let fence = imageReadFences.get(sid);
    if (!fence) { fence = { revision: 0, pending: 0 }; imageReadFences.set(sid, fence); }
    const started = fence.revision;
    fence.pending++;
    const runner = (async () => {
      try {
        const orient = viewportOrientation();
        const params = new URLSearchParams();
        if (includeArchived) params.set('include_archived', '1');
        params.set('orientation', orient);
        const qs = `?${params.toString()}`;
        const out = await get(`/api/music/song-art/${encodeURIComponent(sid)}/images${qs}`);
        // A read started before an acknowledged cancel no longer represents
        // this song. Re-read the same view, including the archived filter.
        if (!disposed && fence.revision !== started) return loadImagesState(sid, { includeArchived, force: true });
        const rawList = Array.isArray(out?.images) ? out.images : [];
        const list = rawList.filter((im) => songArtItemOrientation(im) === orient);
        const activeLen = includeArchived ? list.filter((im) => !im.archived).length : list.length;
        cachedCounts.set(sid, activeLen);
        for (const im of list) if (im.url) sides.set(im.url, im.lyric_side || '');
        syncArtSide();
        const rawSrvQueue = Array.isArray(out?.queue) ? out.queue : [];
        const srvQueue = rawSrvQueue.filter((q) => !(q?.client_token && canceledOptIds.has(String(q.client_token))));
        const activeJobs = Math.max(0, (Number(out?.active_jobs) || 0) - (rawSrvQueue.length - srvQueue.length));
        const recentError = activeJobs > 0 ? '' : String(out?.recent_error || '').trim();
        if (recentError) recentErrorsBySong.set(sid, recentError);
        else recentErrorsBySong.delete(sid);
        const prevQ = queuesBySong.get(sid) || [];
        const nowTs = Date.now();
        const srvTokens = new Set(srvQueue.map((q) => String(q?.client_token || '')).filter(Boolean));
        const hasNewImgs = (q) => Number.isFinite(q._baseCount) && activeLen > q._baseCount;
        const keptOpt = (recentError || srvQueue.length > 0)
          ? []
          : prevQ.filter((q) => (
            q._optimistic
            && !canceledOptIds.has(q.id)
            && !srvTokens.has(String(q.client_token || q.id))
            && !hasNewImgs(q)
            && !q._seenServerActive
            && nowTs - q._at < 4000
          ));
        const mergedQueue = [...srvQueue, ...keptOpt];
        queuesBySong.set(sid, mergedQueue);
        const optCount = keptOpt.reduce((acc, q) => acc + Math.max(1, Number(q.count) || 1), 0);
        const effActive = Math.max(activeJobs + optCount, mergedQueue.reduce((acc, q) => acc + Math.max(1, Number(q.count) || 1), 0));
        activeJobsBySong.set(sid, effActive);
        const res = {
          images: list,
          coverImageId: Number(out?.cover_image_id) || 0,
          archivedCount: Number(out?.archived_count) || 0,
          queue: mergedQueue,
          activeJobs: effActive,
          serverActiveJobs: activeJobs,
          recentError,
          fetchFailed: false,
        };
        if (!includeArchived) {
          songStateCache.set(sid, { ...res, images: list.filter((im) => !im.archived) });
        }
        return res;
      } catch (err) {
        // A denied archive read must never be filled from prior images.
        if (includeArchived && (err?.status === 401 || err?.status === 403)) {
          return { images: [], coverImageId: 0, archivedCount: 0, queue: [], activeJobs: 0, fetchFailed: true, accessDenied: true };
        }
        const cached = songStateCache.get(sid);
        const prevQ = queuesBySong.get(sid) || [];
        const prevActive = Math.max(activeJobsBySong.get(sid) || 0, prevQ.reduce((acc, q) => acc + Math.max(1, Number(q.count) || 1), 0));
        return {
          images: cached ? cached.images : (imagesFor === sid ? images : []),
          coverImageId: cached ? cached.coverImageId : (shownFor === sid ? coverImageId : 0),
          archivedCount: cached ? cached.archivedCount : (shownFor === sid ? archivedCount : 0),
          queue: prevQ,
          activeJobs: prevActive,
          recentError: recentErrorsBySong.get(sid) || '',
          fetchFailed: true,
        };
      } finally {
        if (!includeArchived && !force) inflightLoads.delete(sid);
        if (--fence.pending === 0) imageReadFences.delete(sid);
      }
    })();
    if (!includeArchived && !force) inflightLoads.set(sid, runner);
    return runner;
  }

  async function loadImages(id, opts = {}) {
    const cached = songStateCache.get(String(id || ''));
    const needFresh = Boolean(opts.force || (shownFor === String(id || '') && (!cached || cached.images.length === 0)));
    const state = await loadImagesState(id, { ...opts, force: needFresh });
    if (id === shownFor || (!shownFor && id === lastSongId)) {
      coverImageId = state.coverImageId;
      archivedCount = state.archivedCount;
    }
    return state.images;
  }

  function applyStageFromState(id, st, fallbackUrl = '', fallbackVar = '', songMeta = null) {
    const activeList = st.images.filter((im) => !im.archived);
    if (!activeList.length) return false;
    const hit = pickPreferredFromList(id, activeList, st.coverImageId, fallbackUrl, fallbackVar);
    if (!hit) return false;
    const sid = String(id);
    const curS = currentSong();
    shownFor = sid;
    shownTitle = String(songMeta?.title || (curS && String(curS.id) === sid ? curS.title : '') || hit.song_title || shownTitle || '');
    shownArtist = String(songMeta?.artist || (curS && String(curS.id) === sid ? curS.artist : '') || hit.song_artist || shownArtist || '');
    images = activeList;
    imagesFor = sid;
    coverImageId = st.coverImageId;
    archivedCount = st.archivedCount;
    shownUrl = hit.url;
    shownImageId = Number(hit.image_id) || 0;
    shownWorkId = Number(hit.work_id) || shownWorkId;
    if (hit.variant) shownVariant = hit.variant;
    shownStarred = Boolean(hit.starred);
    paint(hit.url);
    return true;
  }

  function syncShownFromImages() {
    const at = shownIndex();
    const cur = at >= 0 ? images[at] : null;
    if (!cur) return;
    shownImageId = Number(cur.image_id) || shownImageId;
    if (cur.work_id) shownWorkId = Number(cur.work_id) || shownWorkId;
    if (!shownTitle && cur.song_title) shownTitle = String(cur.song_title);
    if (!shownArtist && cur.song_artist) shownArtist = String(cur.song_artist);
    shownStarred = Boolean(cur.starred);
  }

  /** 刚画出来新图之后刷新这首的曲绘清单。 */
  async function afterShown(id, my, fresh) {
    const state = await loadImagesState(id, { force: Boolean(fresh) });
    if (disposed || my !== gen || shownFor !== id) return;
    const list = state.images;
    images = list;
    imagesFor = String(id);
    coverImageId = state.coverImageId;
    archivedCount = state.archivedCount;
    if (!list.length && shownUrl.includes('/api/atelier/images/')) {
      clear();
      return;
    }
    const curMissingFromList = Boolean(
      list.length && shownUrl.includes('/api/atelier/images/')
      && !list.some((im) => (shownImageId && Number(im.image_id) === Number(shownImageId)) || im.url === shownUrl),
    );
    if ((!fresh || curMissingFromList) && list.length) {
      const hit = pickPreferredFromList(id, list, coverImageId, shownUrl, shownVariant);
      if (hit && hit.url !== shownUrl) {
        shownUrl = hit.url;
        shownImageId = Number(hit.image_id) || 0;
        shownWorkId = Number(hit.work_id) || shownWorkId;
        if (hit.variant) shownVariant = hit.variant;
        paint(hit.url);
      }
    }
    syncShownFromImages();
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
    shownTitle = '';
    shownArtist = '';
    shownVariant = '';
    shownWorkId = 0;
    shownImageId = 0;
    shownStarred = false;
    shownUrl = '';
    syncArtSide();
    images = [];
    imagesFor = '';
    emit();
  }

  function transitionSongOnSwitch(nextId) {
    if (!nextId) {
      if (!prefs.keep && (shownFor || busyFor)) clear();
      return;
    }
    if (busyFor && busyFor !== nextId) {
      const prevBusy = busyFor;
      gen += 1;
      busyFor = '';
      busyVariant = '';
      busyStage = '';
      songStateCache.delete(prevBusy);
      wake();
      if (preloadCachedCount && get) {
        void watchSongQueue(prevBusy, { addedTotal: 1, fromEnqueue: false });
      }
    }
    // 开启曲绘听歌期间切到下一首：若新歌已有现成曲绘则无缝换上新歌；若新歌暂无现成曲绘则保留上一首曲绘并继续允许左右切图
    if (shownFor && shownFor !== nextId && get) {
      const cached = songStateCache.get(nextId);
      if (cached && cached.images.length > 0) {
        applyStageFromState(nextId, cached);
        emit();
        return;
      }
      void loadImagesState(nextId).then((st) => {
        if (disposed || lastSongId !== nextId) return;
        if (shownFor && shownFor !== nextId && st.images.length > 0 && !dismissed.has(nextId)) {
          applyStageFromState(nextId, st);
        }
        if ((st.queue?.length || 0) > 0 || st.activeJobs > 0) {
          void watchSongQueue(nextId);
        }
        emit();
      });
      return;
    }
    if (preloadCachedCount && get && !songStateCache.has(nextId)) {
      cachedCounts.set(nextId, 0);
      void loadImagesState(nextId).then((st) => {
        if (disposed || lastSongId !== nextId) return;
        if ((st.queue?.length || 0) > 0 || st.activeJobs > 0) {
          void watchSongQueue(nextId);
        }
        emit();
      });
    }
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
      transitionSongOnSwitch(id);
      emit();
    } else if (!id && !prefs.keep && (shownFor || busyFor)) {
      clear();
    }
    // 自动画：开了「自动曲绘」每首都画，否则只画收藏的歌。
    // 听满设置的秒数、这次没收起过、还没盖上本曲也没在画才画；画过的直接盖上
    const wantAuto = prefs.autoAll || (prefs.autoFav && song?.starred);
    const songBusy = busyFor === id || watchingSongs.has(id) || (activeJobsBySong.get(id) || 0) > 0;
    if (song && wantAuto && shownFor !== id && !songBusy && !dismissed.has(id) && !autoTried.has(id)
        && (Number(snap.listened) || 0) >= prefs.autoAfter) {
      autoTried.add(id);
      // 舞台正暂留着上一首曲绘时，若开启了真实队列模式（preloadCachedCount），走后台静默排队：
      // 期间不锁胶囊、不断左右切图，等新歌画好第一张再平滑换上
      if (shownFor && shownFor !== id && preloadCachedCount && get) {
        const autoFlag = prefs.autoAll ? 'all' : true;
        void loadImagesState(id).then((st) => {
          if (disposed || lastSongId !== id || dismissed.has(id) || shownFor === id) return;
          if (st.images.length > 0) {
            applyStageFromState(id, st, '', '', song);
            emit();
            return;
          }
          void apiObj.batchDraw({ count: 1, song, auto: autoFlag, label: '自动配画' });
        });
      } else {
        void draw(song, { auto: prefs.autoAll ? 'all' : true });
      }
    }
  }

  function onProgress(ev) {
    if (disposed || (!prefs.autoAll && !prefs.autoFav)) return;
    const p = ev?.detail;
    const id = p?.songId || lastSongId;
    if (!id || shownFor === id || busyFor === id || watchingSongs.has(id) || dismissed.has(id) || autoTried.has(id)) return;
    const listened = Number(p?.listened);
    if (Number.isFinite(listened) && listened < prefs.autoAfter) return;
    onMusic();
  }

  function onResourceChanged(ev) {
    if (disposed) return;
    const { collection: col, song_id: songId, error, client_token: clientToken } = ev?.detail || {};
    if (col === 'song_art' && error) {
      if (songId) recentErrorsBySong.set(String(songId), String(error));
      if (songId === String(currentSong()?.id || '') || watchingSongs.has(songId)
        || queuesBySong.get(songId)?.some((item) => item.client_token === clientToken)) {
        notifySongArtError(songId, error);
      }
    }
    if (!col || col === 'song_art' || col === 'atelier') {
      songStateCache.clear();
      if (busyFor || batchFor || watchingSongs.size > 0) wake();
      const targets = new Set([shownFor, lastSongId].filter(Boolean));
      for (const sid of targets) {
        if (watchingSongs.has(sid) || busyFor === sid || starBusy) continue;
        const my = gen;
        const hadTracked = (activeJobsBySong.get(sid) || 0) > 0 || (queuesBySong.get(sid)?.length || 0) > 0 || batchFor === sid;
        void loadImagesState(sid, { force: true }).then((st) => {
          if (disposed || st.fetchFailed) return;
          if (sid === shownFor && my === gen) {
            images = st.images;
            imagesFor = sid;
            coverImageId = st.coverImageId;
            archivedCount = st.archivedCount;
            syncShownFromImages();
          }
          if ((st.queue?.length || 0) > 0 || st.activeJobs > 0) {
            void watchSongQueue(sid, { fromEnqueue: false });
          } else {
            if (batchFor === sid) {
              batchFor = '';
              batchPending = 0;
            }
            if (hadTracked && st.recentError && sid === String(currentSong()?.id || '')) {
              notifySongArtError(sid, st.recentError);
            }
          }
          emit();
        });
      }
    }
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

  function waitBatchNext(ms) {
    return new Promise((resolve) => {
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        if (wakeBatch === finish) wakeBatch = null;
        resolve();
      };
      wakeBatch = finish;
      Promise.resolve(sleep(ms)).then(finish, finish);
    });
  }

  const watchMeta = new Map();

  async function watchSongQueue(id, { seenIds = null, addedTotal = 1, songSnap = null, fromEnqueue = false, variant = '' } = {}) {
    const sid = String(id || '');
    if (!sid) return;
    let wm = watchMeta.get(sid);
    if (!wm) {
      const baseList = (shownFor === sid && imagesFor === sid && images.length) ? images : (songStateCache.get(sid)?.images || []);
      wm = {
        seenIds: seenIds ? new Set(seenIds) : new Set(baseList.map((im) => Number(im.image_id))),
        wantTotal: fromEnqueue ? Math.max(1, Number(addedTotal) || 1) : 1,
        paintedFirst: false,
        freshItems: [],
        songSnap: songSnap || { id: sid },
        variant,
      };
      watchMeta.set(sid, wm);
    } else {
      if (fromEnqueue) wm.wantTotal += Math.max(1, Number(addedTotal) || 1);
      if (variant) wm.variant = variant;
      if (songSnap) wm.songSnap = songSnap;
      if (seenIds) for (const x of seenIds) wm.seenIds.add(Number(x));
    }
    if (watchingSongs.has(sid)) {
      batchFor = sid;
      batchPending = Math.max(batchPending, activeJobsBySong.get(sid) || wm.wantTotal);
      emit();
      wake();
      return;
    }

    watchingSongs.add(sid);
    const myBatch = ++batchGen;
    batchFor = sid;
    batchPending = Math.max(1, activeJobsBySong.get(sid) || wm.wantTotal);
    emit();
    let lastRemaining = batchPending;
    let lastRecentError = '';
    let confirmedFinished = false;
    let sawServerActive = false;
    let consecutiveEmpty = 0;
    let consecutiveNetFails = 0;
    let stagnantTries = 0;
    try {
      while (consecutiveNetFails < waitTries) {
        const pollMs = stagnantTries >= 20 ? 6000 : 2200;
        await waitBatchNext(pollMs);
        if (disposed || (myBatch !== batchGen && !watchingSongs.has(sid))) return;
        const st = await loadImagesState(sid, { force: true });
        if (disposed) return;
        if (st.fetchFailed) {
          // 瞬时网络/休眠切回波动不把在途任务判成已结束，保留现状继续等待对账
          consecutiveNetFails += 1;
          stagnantTries += 1;
          emit();
          continue;
        }
        consecutiveNetFails = 0;
        const list = st.images.filter((im) => !im.archived);
        let madeProgress = false;
        if (list.length) {
          const newlyDone = list.filter((im) => !wm.seenIds.has(Number(im.image_id)));
          if (shownFor === sid) {
            images = list;
            imagesFor = sid;
          }
          if (newlyDone.length) {
            madeProgress = true;
            for (const im of newlyDone) {
              wm.seenIds.add(Number(im.image_id));
              wm.freshItems.push(im);
            }
            const curNow = currentSong();
            const isCurrentSong = !curNow || String(curNow.id) === sid;
            // 用户在连抽中途主动点过「收起」则只静默入库，绝不强行把后续第 2/3 张重新盖回桌面
            const shouldAutoApply = isCurrentSong && !dismissed.has(sid) && (!shownFor || shownFor !== sid || !wm.paintedFirst);
            if (shouldAutoApply) {
              const fresh = newlyDone[0];
              wm.paintedFirst = true;
              shownFor = sid;
              shownTitle = String(wm.songSnap?.title || curNow?.title || fresh.song_title || shownTitle || '');
              shownArtist = String(wm.songSnap?.artist || curNow?.artist || fresh.song_artist || shownArtist || '');
              images = list;
              imagesFor = sid;
              coverImageId = st.coverImageId;
              archivedCount = st.archivedCount;
              shownVariant = fresh.variant || shownVariant || variantNow();
              shownWorkId = Number(fresh.work_id) || shownWorkId;
              shownImageId = Number(fresh.image_id) || 0;
              shownStarred = Boolean(fresh.starred);
              shownUrl = fresh.url;
              paint(fresh.url);
              rememberPick(sid, fresh.image_id);
            } else if (shownFor === sid) {
              syncShownFromImages();
            }
          } else if (shownFor === sid) {
            syncShownFromImages();
          }
        }
        const queueSum = (st.queue || []).reduce((acc, q) => acc + Math.max(1, Number(q.count) || 1), 0);
        const remaining = Math.max(0, Number(st.activeJobs) || 0, queueSum);
        if (remaining !== lastRemaining) madeProgress = true;
        lastRemaining = remaining;
        lastRecentError = String(st.recentError || '').trim();
        activeJobsBySong.set(sid, remaining);
        if (batchFor === sid) batchPending = remaining;
        emit();
        if (remaining > 0) {
          if ((st.serverActiveJobs || 0) > 0) sawServerActive = true;
          consecutiveEmpty = 0;
          stagnantTries = madeProgress ? 0 : stagnantTries + 1;
          if ((st.serverActiveJobs || 0) > 0) {
            for (const q of queuesBySong.get(sid) || []) {
              if (q._optimistic) q._seenServerActive = true;
            }
          }
        } else {
          consecutiveEmpty += 1;
          stagnantTries += 1;
          if (wm.freshItems.length > 0 || lastRecentError || sawServerActive || consecutiveEmpty >= 3) {
            confirmedFinished = true;
            break;
          }
        }
      }
      if (!disposed && confirmedFinished && wm.freshItems.length === 0 && lastRecentError) {
        notifySongArtError(sid, lastRecentError);
      }
    } finally {
      watchingSongs.delete(sid);
      watchMeta.delete(sid);
      if (!disposed && !confirmedFinished && consecutiveNetFails >= waitTries) {
        queuesBySong.set(sid, []);
        activeJobsBySong.set(sid, 0);
        const netErr = lastRecentError || '连不上，没对上这轮生成结果';
        recentErrorsBySong.set(sid, netErr);
        notifySongArtError(sid, netErr);
      }
      if (!disposed && myBatch === batchGen && batchFor === sid) {
        batchFor = '';
        batchPending = 0;
      }
      if (!disposed) emit();
    }
  }

  async function draw(song, { redraw = false, note = '', chips = null, auto = false, intent = null, size = null, ready = null } = {}) {
    const id = String(song.id);
    // 预热缓存已命中的日常手动开启（非重画、非按此刻、非专辑复用）：0ms 一步到位直接铺上，零 POST 往返、零二次下载
    if (!redraw && !auto && preloadCachedCount && get && !(intent?.moment ?? prefs.moment) && !prefs.albumReuse) {
      const cached = songStateCache.get(id);
      if (cached && cached.images.length > 0) {
        applyStageFromState(id, cached);
        emit();
        return { ok: true, mode: 'art', url: shownUrl, image_id: shownImageId, atelier_work_id: shownWorkId, generated: false, reason: 'cached' };
      }
    }
    if (ready && !await ready) return { ok: false, error: '曲绘设置没存上，没有画错一张' };
    if (disposed || (intent && String(currentSong()?.id || '') !== id)) return { ok: false, stale: true };
    if (ready && busyFor === id) return { ok: false, busy: true };
    const wantVariant = variantNow();
    const my = ++gen;
    recentErrorsBySong.delete(id);
    busyFor = id;
    busyVariant = wantVariant;
    busyStage = 'storyboarding';
    emit();
    const cleanChips = Array.isArray(chips) ? chips.filter(Boolean) : [];
    const body = {
      song_id: id,
      title: song.title || '',
      artist: song.artist || '',
      album: song.album || '',
      album_id: song.albumId || '',
      size: size || preferredDrawSize(),
      ...(intent ? { intent: encodeArtIntent(intent) } : {}),
      ...(song.coverArt ? { cover_id: String(song.coverArt) } : {}),
      ...(redraw ? { redraw: true, note: String(note || '') } : {}),
      ...(cleanChips.length ? { chips: cleanChips } : {}),
      ...(auto ? { auto } : {}),
    };
    try {
      let response = await post('/api/music/song-art', body);
      let pollNetFails = 0;
      for (let tries = 0; ; tries += 1) {
        if (disposed || my !== gen) return { ok: false, stale: true };
        if (response && response.mode === 'wait' && tries < waitTries) {
          busyVariant = response.variant || busyVariant;
          if (response.stage) busyStage = String(response.stage);
          emit();
          await waitNext(2500);
          if (disposed || my !== gen) return { ok: false, stale: true };
          const v = busyVariant;
          const orient = viewportOrientation();
          try {
            response = get
              ? await get(`/api/music/song-art/${encodeURIComponent(id)}/status?v=${encodeURIComponent(v)}&orientation=${encodeURIComponent(orient)}`)
              : await post('/api/music/song-art', {
                  song_id: id, title: body.title, artist: body.artist, album: body.album, album_id: body.album_id, size: preferredDrawSize(),
                });
            pollNetFails = 0;
          } catch (pollErr) {
            pollNetFails += 1;
            if (pollNetFails >= 3) throw pollErr;
            continue;
          }
          continue;
        }
        busyFor = '';
        busyVariant = '';
        busyStage = '';
        if (response && response.ok !== false && response.mode === 'art' && response.url) {
          if (auto && dismissed.has(id)) { emit(); return { ok: true, mode: 'skipped' }; }
          const orient = viewportOrientation();
          if (response.orientation && response.orientation !== orient) {
            emit();
            return { ok: true, mode: 'none' };
          }
          const isFresh = Boolean(response.generated) || redraw;
          // 非刚画出的缓存图：先对齐主封面/历史手选并只赋一次画桌地址，根绝同一张 3MB 原图下载两遍
          if (!isFresh && get) {
            const cached = songStateCache.get(id);
            const st = (cached && cached.images.length > 0) ? cached : await loadImagesState(id, { force: true });
            if (disposed || my !== gen) return { ok: false, stale: true };
            if (st.images.length > 0 && applyStageFromState(id, st, response.url, response.variant || wantVariant, song)) {
              if (!shownWorkId && response.atelier_work_id) shownWorkId = Number(response.atelier_work_id) || 0;
              emit();
              return response;
            }
            if (st.images.length === 0 && String(response.url).includes('/api/atelier/images/') && response.orientation !== orient) {
              emit();
              return { ok: true, mode: 'none' };
            }
          }
          if (shownFor !== id) {
            images = [];
            imagesFor = id;
          }
          shownFor = id;
          shownTitle = String(song.title || '');
          shownArtist = String(song.artist || '');
          shownVariant = response.variant || wantVariant;
          shownWorkId = Number(response.atelier_work_id) || 0;
          shownImageId = Number(response.image_id) || 0;
          shownStarred = Boolean(response.starred);
          shownUrl = response.url;
          paint(response.url);
          emit();
          if (get) void afterShown(id, my, isFresh);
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
        busyVariant = '';
        busyStage = '';
        emit();
      }
      return { ok: false, error: err?.message || '没画成，再点一次试试' };
    }
  }

  const stateSig = () => `${shownImageId}:${shownStarred ? 1 : 0}:${coverImageId}:${archivedCount}:${images.map((im) => `${im.image_id}:${im.starred ? 1 : 0}:${im.is_cover ? 1 : 0}`).join(',')}`;

  const apiObj = {
    lyricSideFor,
    state() {
      const song = currentSong();
      const id = song ? String(song.id) : '';
      if (busyFor && busyFor === id) return 'busy';
      if (shownFor && shownFor === id) return 'shown';
      return 'idle';
    },
    meta() {
      const song = currentSong();
      const id = song ? String(song.id) : '';
      const stageActive = Boolean(shownFor && shownUrl);
      const carryingPrevSong = Boolean(stageActive && id && shownFor !== id);
      const at = stageActive ? shownIndex() : -1;
      const curImg = at >= 0 ? images[at] : null;
      const imageId = stageActive ? (Number(curImg?.image_id) || shownImageId || 0) : 0;
      const starred = stageActive ? (curImg ? Boolean(curImg.starred) : shownStarred) : false;
      const qList = id ? (queuesBySong.get(id) || []) : [];
      const qJobs = qList.reduce((acc, q) => acc + Math.max(1, Number(q.count) || 1), 0);
      const activeN = id ? Math.max(qJobs, activeJobsBySong.get(id) || 0, batchFor === id ? batchPending : 0, busyFor === id ? 1 : 0) : 0;
      return {
        shown: stageActive,
        shownSongId: shownFor || '',
        shownTitle: stageActive ? (shownTitle || (curImg?.song_title || '')) : '',
        shownArtist: stageActive ? (shownArtist || (curImg?.song_artist || '')) : '',
        carryingPrevSong,
        workId: stageActive ? (Number(curImg?.work_id) || shownWorkId) : 0,
        imageId,
        starred,
        styleKey: stageActive ? String(curImg?.style_key || '') : '',
        styleLabel: stageActive ? String(curImg?.style_label || '') : '',
        formLabel: stageActive ? String(curImg?.form_label || '') : '',
        rating: Number(curImg?.rating) || 0,
        tasteTags: Array.isArray(curImg?.taste_tags) ? [...curImg.taste_tags] : [],
        defectTags: Array.isArray(curImg?.defect_tags) ? [...curImg.defect_tags] : [],
        isCover: Boolean(stageActive && !carryingPrevSong && imageId && coverImageId && imageId === coverImageId),
        coverImageId: stageActive && !carryingPrevSong ? coverImageId : 0,
        archivedCount: stageActive && !carryingPrevSong ? archivedCount : 0,
        stage: busyFor && busyFor === id ? busyStage : '',
        variant: variantNow((busyFor === id && busyVariant) || watchMeta.get(id)?.variant || (shownFor === id ? shownVariant : '')),
        count: stageActive ? (imagesFor === shownFor ? images.length : 0) : 0,
        cachedCount: shownFor === id && imagesFor === id ? images.length : (id ? (cachedCounts.get(id) || 0) : 0),
        index: at >= 0 ? at : 0,
        pendingCount: activeN,
        queueCount: activeN,
        recentError: id && activeN <= 0 ? (recentErrorsBySong.get(id) || '') : '',
      };
    },
    images() {
      return [...images];
    },
    queue(targetSongId = '') {
      const sid = String(targetSongId || currentSong()?.id || shownFor || '');
      return sid ? [...(queuesBySong.get(sid) || [])] : [];
    },
    async cancelQueueItem(itemId, targetSongId = '') {
      if (disposed || !post) return { ok: false };
      const rawId = String(itemId || '').trim();
      if (!rawId) return { ok: false, error: '缺少队列编号' };
      const sid = String(targetSongId || currentSong()?.id || shownFor || '');
      try {
        const out = await post('/api/music/song-art/queue/cancel', { id: rawId });
        if (!out?.ok) return { ok: false, error: out?.error || '取消失败，再试一次' };
        if (rawId.startsWith('opt-')) canceledOptIds.add(rawId);
        if (sid) {
          queuesBySong.set(sid, (queuesBySong.get(sid) || []).filter((q) => q.id !== rawId && q.client_token !== rawId));
        }
        const realSid = String(out?.song_id || sid || '');
        for (const affected of new Set([sid, realSid].filter(Boolean))) {
          const pendingRead = imageReadFences.get(affected);
          if (pendingRead) pendingRead.revision++;
          songStateCache.delete(affected);
        }
        if (realSid) await loadImagesState(realSid, { force: true });
        emit();
        return out || { ok: true, canceled: rawId };
      } catch (err) {
        return { ok: false, error: err?.message || '取消失败，再试一次' };
      }
    },
    async fetchImages({ songId = '', includeArchived = false, force = false } = {}) {
      const targetId = String(songId || shownFor || currentSong()?.id || '');
      if (!targetId) return { ok: false, images: [], coverImageId: 0, archivedCount: 0, queue: [], activeJobs: 0 };
      const st = await loadImagesState(targetId, { includeArchived, force });
      if (includeArchived && st.fetchFailed) return { ok: false, ...st };
      if (!disposed && targetId === shownFor) {
        const prevSig = stateSig();
        coverImageId = st.coverImageId;
        archivedCount = st.archivedCount;
        images = includeArchived ? st.images.filter((im) => !im.archived) : st.images;
        imagesFor = targetId;
        syncShownFromImages();
        if (stateSig() !== prevSig) emit();
      }
      // 速览读图可接上已有任务，但不能唤醒正在计时的对账。
      // 否则轮询广播 → 速览重读 → 唤醒轮询，反复重建图片和按钮。
      if (!disposed && !watchingSongs.has(targetId) && ((st.queue?.length || 0) > 0 || st.activeJobs > 0)) {
        void watchSongQueue(targetId, { fromEnqueue: false });
      }
      return { ok: true, ...st };
    },
    async toggleStar(targetImageId = 0, knownStarred = null) {
      if (disposed || starBusy) return { ok: false };
      let id = Number(targetImageId) || 0;
      if (!id) {
        if (!shownFor && !shownUrl) return { ok: false, error: '先点「曲绘」盖上一张' };
        id = shownImageId;
        if (!id && shownFor) {
          if (!images.length) images = await loadImages(shownFor);
          syncShownFromImages();
          id = shownImageId;
        }
        if (!id && shownUrl) {
          const m = shownUrl.match(/\/api\/atelier\/images\/(\d+)\/image/);
          if (m) id = Number(m[1]);
        }
      }
      if (!id) return { ok: false, error: '这张曲绘还没关联画桌编号，暂时收藏不了' };
      const hit = images.find((im) => Number(im.image_id) === id);
      const prev = hit ? Boolean(hit.starred)
        : (typeof knownStarred === 'boolean' ? knownStarred : (id === shownImageId ? shownStarred : false));
      const next = !prev;
      starBusy = true;
      if (id === shownImageId || (!shownImageId && (shownFor || shownUrl))) {
        shownImageId = id;
        shownStarred = next;
      }
      for (const im of images) if (Number(im.image_id) === id) im.starred = next;
      emit();
      try {
        const out = await post(`/api/atelier/images/${id}/star`, { on: next });
        const finalStar = Boolean(out?.starred ?? next);
        if (id === shownImageId) shownStarred = finalStar;
        for (const im of images) if (Number(im.image_id) === id) im.starred = finalStar;
        emit();
        return { ok: true, image_id: id, starred: finalStar };
      } catch (err) {
        if (id === shownImageId) shownStarred = prev;
        for (const im of images) if (Number(im.image_id) === id) im.starred = prev;
        emit();
        return { ok: false, error: err?.message || '没存上，再点一次试试' };
      } finally {
        starBusy = false;
      }
    },
    async rate(rating) {
      const id = Number(shownImageId) || 0;
      if (disposed || !id) return { ok: false, error: '这张曲绘暂时打不了分' };
      const copies = [...images, ...[...songStateCache.values()].flatMap((st) => st.images)].filter((im) => Number(im.image_id) === id);
      const prev = Number(copies[0]?.rating) || 0;
      const next = prev === rating ? 0 : rating;
      const put = (v) => { for (const im of copies) im.rating = v; emit(); };
      put(next);
      try {
        await post(`/api/music/song-art/images/${id}/rate`, { rating: next });
        return { ok: true, image_id: id, rating: next };
      } catch (err) {
        put(prev);
        return { ok: false, error: err?.message || '没存上，再点一次试试' };
      }
    },
    async saveTasteTags(imageId, { tasteTags = null, defectTags = null, rating = null, songId = '', baseline = null } = {}) {
      const id = Number(imageId) || Number(shownImageId) || 0;
      if (disposed || !id) return { ok: false, error: '这张曲绘暂时标不了' };
      const copies = () => new Set([...images, ...[...songStateCache.values()].flatMap((st) => st.images)]
        .filter((im) => Number(im.image_id) === id));
      const apply = (tags) => {
        for (const im of copies()) {
          im.taste_tags = [...tags.taste_tags];
          im.defect_tags = [...tags.defect_tags];
        }
        if (!disposed) emit();
      };
      let entry = tasteWrites.get(id);
      if (!entry) {
        const initial = baseline || copies().values().next().value;
        const committed = {
          taste_tags: Array.isArray(initial?.taste_tags) ? [...initial.taste_tags] : [],
          defect_tags: Array.isArray(initial?.defect_tags) ? [...initial.defect_tags] : [],
        };
        entry = { committed, desired: committed, tail: Promise.resolve() };
        tasteWrites.set(id, entry);
      }
      const body = {};
      if (Array.isArray(tasteTags)) body.taste_tags = [...tasteTags];
      if (Array.isArray(defectTags)) body.defect_tags = [...defectTags];
      if (Number.isInteger(rating)) body.rating = rating;
      if (songId) body.song_id = String(songId);
      entry.desired = {
        taste_tags: body.taste_tags ?? entry.desired.taste_tags,
        defect_tags: body.defect_tags ?? entry.desired.defect_tags,
      };
      // These endpoints replace tag lists. Write in click order so an older request
      // cannot commit last, and do not roll the UI back over a queued newer intent.
      const task = entry.tail.then(async () => {
        let out;
        try {
          out = await post(`/api/music/song-art/images/${id}/taste`, body);
        } catch (err) {
          out = { ok: false, error: err?.message || '快标保存失败' };
        }
        if (out?.ok !== false) {
          entry.committed = {
            taste_tags: Array.isArray(out?.taste_tags) ? out.taste_tags : (body.taste_tags ?? entry.committed.taste_tags),
            defect_tags: Array.isArray(out?.defect_tags) ? out.defect_tags : (body.defect_tags ?? entry.committed.defect_tags),
          };
        }
        if (entry.tail === task) {
          tasteWrites.delete(id);
          apply(entry.committed);
        }
        return { ok: true, image_id: id, ...out, ...entry.committed };
      });
      entry.tail = task;
      apply(entry.desired);
      return task;
    },
    async selectImage(imageId, targetSongId = '') {
      if (disposed) return { ok: false };
      const song = currentSong();
      const id = String(targetSongId || shownFor || song?.id || '');
      if (!id) return { ok: false, error: '先放一首歌' };
      let list = (id === shownFor && imagesFor === id && images.length) ? images : null;
      if (!list) {
        const st = await loadImagesState(id);
        if (disposed) return { ok: false };
        list = st.images;
        coverImageId = st.coverImageId;
        archivedCount = st.archivedCount;
      }
      const curId = String(currentSong()?.id || '');
      // 若选的是舞台正暂留展示的上一首曲绘（id === shownFor），即便没开「留到下一张」也允许顺畅点选切换
      if (!prefs.keep && curId && curId !== id && shownFor !== id) return { ok: false, error: '已切到别的歌' };
      const hit = list.find((im) => Number(im.image_id) === Number(imageId));
      if (!hit) return { ok: false, error: '找不到这张曲绘' };
      images = list;
      imagesFor = id;
      dismissed.delete(id);
      shownFor = id;
      if (hit.song_title) shownTitle = String(hit.song_title);
      if (hit.song_artist) shownArtist = String(hit.song_artist);
      shownUrl = hit.url;
      shownImageId = Number(hit.image_id) || 0;
      shownWorkId = Number(hit.work_id) || shownWorkId;
      if (hit.variant) shownVariant = hit.variant;
      shownStarred = Boolean(hit.starred);
      paint(hit.url);
      rememberPick(id, hit.image_id);
      emit();
      return { ok: true, image: hit };
    },
    async setCover(imageId, targetSongId = '') {
      if (disposed) return { ok: false };
      const song = currentSong();
      const id = String(targetSongId || shownFor || song?.id || '');
      if (!id) return { ok: false, error: '先放一首歌' };
      const nextId = Number(imageId) || 0;
      try {
        const out = await post(`/api/music/song-art/${encodeURIComponent(id)}/cover`, {
          image_id: nextId || null,
          orientation: viewportOrientation(),
        });
        if (!out || out.ok === false) return { ok: false, error: (out && out.error) || '主封面没存上' };
        const savedCover = Number(out.cover_image_id) || 0;
        songStateCache.delete(id);
        const fresh = await loadImagesState(id, { force: true });
        const curId = String(currentSong()?.id || '');
        if (!disposed && (id === shownFor || (!shownFor && id === curId))) {
          coverImageId = savedCover;
          images = fresh.images;
          imagesFor = id;
          archivedCount = fresh.archivedCount;
          if (coverImageId && (id === shownFor || (id === curId && !prefs.keep))) {
            const hit = images.find((im) => Number(im.image_id) === coverImageId);
            if (hit && id === shownFor) {
              shownUrl = hit.url;
              shownImageId = Number(hit.image_id) || 0;
              shownWorkId = Number(hit.work_id) || shownWorkId;
              if (hit.variant) shownVariant = hit.variant;
              shownStarred = Boolean(hit.starred);
              paint(hit.url);
              rememberPick(id, hit.image_id);
            }
          }
          emit();
        }
        return { ok: true, cover_image_id: savedCover };
      } catch (err) {
        return { ok: false, error: err?.message || '主封面没存上，再试一次' };
      }
    },
    async bindAtelierImage(imageId, opts = {}) {
      if (disposed) return { ok: false };
      const iid = Number(imageId) || 0;
      if (!iid) return { ok: false, error: '图片编号不对' };
      const liveSong = currentSong();
      const targetId = String(opts.songId || liveSong?.id || '');
      const body = {
        image_id: iid,
        ...(targetId ? { song_id: targetId } : {}),
        ...(opts.title || liveSong?.title ? { title: String(opts.title || liveSong?.title || '') } : {}),
        ...(opts.artist || liveSong?.artist ? { artist: String(opts.artist || liveSong?.artist || '') } : {}),
        ...(opts.album || liveSong?.album ? { album: String(opts.album || liveSong?.album || '') } : {}),
        ...(opts.albumId || liveSong?.albumId ? { album_id: String(opts.albumId || liveSong?.albumId || '') } : {}),
      };
      try {
        const out = await post('/api/music/song-art/bind', body);
        if (!out || out.ok === false) return { ok: false, error: (out && out.error) || '没设上曲绘' };
        const sid = String(out.song_id || targetId || '');
        const savedCover = Number(out.cover_image_id) || iid;
        const orient = viewportOrientation();
        if (out.orientation && out.orientation !== orient) {
          if (sid) songStateCache.delete(sid);
          emit();
          return { ...out, isolated: true };
        }
        if (sid) {
          dismissed.delete(sid);
          songStateCache.delete(sid);
          rememberPick(sid, savedCover);
        }
        const fresh = sid ? await loadImagesState(sid, { force: true }) : { images: [], coverImageId: savedCover, archivedCount: 0 };
        const curId = String(currentSong()?.id || '');
        if (!disposed && sid && (sid === curId || sid === shownFor || (!curId && !shownFor))) {
          const hitInFresh = fresh.images.find((im) => Number(im.image_id) === savedCover);
          if (!hitInFresh && get && fresh.images.length === 0 && out.orientation !== orient) {
            emit();
            return { ...out, isolated: true };
          }
          const hit = hitInFresh || {
            image_id: savedCover,
            work_id: Number(out.work_id) || 0,
            url: out.url || `/api/atelier/images/${savedCover}/image`,
            variant: out.variant || `bound.${savedCover}`,
            starred: false,
          };
          shownFor = sid;
          shownTitle = String(out.title || liveSong?.title || hit.song_title || shownTitle || '');
          shownArtist = String(out.artist || liveSong?.artist || hit.song_artist || shownArtist || '');
          coverImageId = savedCover;
          images = fresh.images.length ? fresh.images : [hit];
          imagesFor = sid;
          archivedCount = fresh.archivedCount;
          shownUrl = hit.url;
          shownImageId = Number(hit.image_id) || savedCover;
          shownWorkId = Number(hit.work_id) || 0;
          shownVariant = String(hit.variant || out.variant || '');
          shownStarred = Boolean(hit.starred);
          paint(hit.url);
          emit();
        }
        return out;
      } catch (err) {
        return { ok: false, error: err?.message || '没设上曲绘，再试一次' };
      }
    },
    async archiveImage(imageId, archived = true, targetSongId = '') {
      if (disposed) return { ok: false };
      const iid = Number(imageId) || 0;
      if (!iid) return { ok: false, error: '图片编号不对' };
      try {
        const out = await post(`/api/music/song-art/images/${iid}/archive`, {
          archived: Boolean(archived),
          ...(targetSongId ? { song_id: String(targetSongId) } : {}),
        });
        if (!out || out.ok === false) return { ok: false, error: (out && out.error) || '归档失败' };
        const targetSong = String(out.song_id || targetSongId || '');
        if (targetSong) songStateCache.delete(targetSong);
        if (!disposed && ((targetSong && targetSong === shownFor) || shownImageId === iid)) {
          const syncId = shownFor || targetSong;
          const fresh = syncId ? await loadImagesState(syncId, { force: true }) : { images: [], coverImageId: 0, archivedCount: 0 };
          if (!disposed && syncId === shownFor) {
            images = fresh.images;
            imagesFor = syncId;
            coverImageId = fresh.coverImageId;
            archivedCount = fresh.archivedCount;
            if (archived && shownImageId === iid) {
              if (images.length) {
                const next = images[0];
                shownUrl = next.url;
                shownImageId = Number(next.image_id) || 0;
                shownWorkId = Number(next.work_id) || 0;
                if (next.variant) shownVariant = next.variant;
                shownStarred = Boolean(next.starred);
                paint(next.url);
                rememberPick(syncId, next.image_id);
              } else {
                clear();
                return { ok: true, image_id: iid, song_id: targetSong, archived: true };
              }
            }
            emit();
          }
        }
        return { ok: true, image_id: iid, song_id: targetSong, archived: Boolean(archived) };
      } catch (err) {
        return { ok: false, error: err?.message || '归档失败，再试一次' };
      }
    },
    async deleteImage(imageId, targetSongId = '') {
      if (disposed) return { ok: false };
      const iid = Number(imageId) || 0;
      if (!iid) return { ok: false, error: '图片编号不对' };
      try {
        const out = await post(`/api/music/song-art/images/${iid}/delete`, targetSongId ? { song_id: String(targetSongId) } : {});
        if (!out || out.ok === false) return { ok: false, error: (out && out.error) || '删除失败' };
        const targetSong = String(out.song_id || targetSongId || '');
        if (targetSong) songStateCache.delete(targetSong);
        if (!disposed && ((targetSong && targetSong === shownFor) || shownImageId === iid)) {
          const syncId = shownFor || targetSong;
          const fresh = syncId ? await loadImagesState(syncId, { force: true }) : { images: [], coverImageId: 0, archivedCount: 0 };
          if (!disposed && syncId === shownFor) {
            images = fresh.images;
            imagesFor = syncId;
            coverImageId = fresh.coverImageId;
            archivedCount = fresh.archivedCount;
            if (shownImageId === iid) {
              if (images.length) {
                const next = images[0];
                shownUrl = next.url;
                shownImageId = Number(next.image_id) || 0;
                shownWorkId = Number(next.work_id) || 0;
                if (next.variant) shownVariant = next.variant;
                shownStarred = Boolean(next.starred);
                paint(next.url);
                rememberPick(syncId, next.image_id);
              } else {
                clear();
                return { ok: true, image_id: iid, song_id: targetSong, deleted: true };
              }
            }
            emit();
          }
        }
        return { ok: true, image_id: iid, song_id: targetSong, deleted: true };
      } catch (err) {
        return { ok: false, error: err?.message || '删除失败，再试一次' };
      }
    },
    async repairImage(imageId, note = '', targetSongId = '') {
      if (disposed) return { ok: false };
      const iid = Number(imageId) || 0;
      const cleanNote = String(note || '').trim();
      if (!iid) return { ok: false, error: '图片编号不对' };
      if (!cleanNote) return { ok: false, error: '请先写一句要修补哪一处' };
      const song = currentSong();
      const hintSid = String(targetSongId || shownFor || song?.id || '');
      try {
        const out = await post(`/api/music/song-art/images/${iid}/repair`, {
          note: cleanNote,
          ...(hintSid ? { song_id: hintSid } : {}),
        });
        if (!out || out.ok === false) return { ok: false, error: (out && out.error) || '局部修补提交失败' };
        const sid = String(out.song_id || hintSid || '');
        if (sid) {
          dismissed.delete(sid);
          songStateCache.delete(sid);
          const existing = shownFor === sid && imagesFor === sid && images.length
            ? images
            : await loadImages(sid, { force: true });
          if (!disposed) {
            const seenIds = new Set(existing.map((im) => Number(im.image_id)));
            const isCur = song?.id && String(song.id) === sid;
            const songSnap = {
              id: sid,
              title: (isCur ? song.title : shownTitle) || '',
              artist: (isCur ? song.artist : shownArtist) || '',
              album: (isCur ? song.album : '') || '',
              albumId: (isCur ? song.albumId : '') || '',
            };
            void watchSongQueue(sid, {
              seenIds,
              addedTotal: 1,
              songSnap,
              fromEnqueue: true,
              variant: out.variant || '',
            });
          }
        }
        return out;
      } catch (err) {
        return { ok: false, error: err?.message || '局部修补提交失败，再试一次' };
      }
    },
    async fetchDeck(songOverride = null) {
      const s = songOverride || currentSong();
      if (!s?.id || !get) return { ok: false };
      const qs = new URLSearchParams({
        title: s.title || '',
        artist: s.artist || '',
        album: s.album || '',
      }).toString();
      try {
        return await get(`/api/music/song-art/${encodeURIComponent(String(s.id))}/deck?${qs}`);
      } catch (err) {
        return { ok: false, error: err?.message || '读取角色底牌失败' };
      }
    },
    async saveDeck(payload = {}) {
      const s = payload.song || currentSong();
      if (!s?.id) return { ok: false, error: '先放一首歌' };
      try {
        return await post(`/api/music/song-art/${encodeURIComponent(String(s.id))}/deck`, {
          title: s.title || '',
          artist: s.artist || '',
          album: s.album || '',
          scope: payload.scope || 'song',
          character_name: payload.character_name || '',
          image_ids: payload.image_ids || [],
          image_urls: payload.image_urls || [],
          data_url: payload.data_url || '',
          clear_artist: Boolean(payload.clear_artist),
        });
      } catch (err) {
        return { ok: false, error: err?.message || '保存角色底牌失败' };
      }
    },
    async searchDeck(query = '', songOverride = null) {
      const s = songOverride || currentSong();
      if (!s?.id) return { ok: false, error: '先放一首歌' };
      try {
        return await post(`/api/music/song-art/${encodeURIComponent(String(s.id))}/deck/search`, {
          title: s.title || '',
          artist: s.artist || '',
          album: s.album || '',
          query: String(query || ''),
        });
      } catch (err) {
        return { ok: false, error: err?.message || '搜索候选立绘失败' };
      }
    },
    async cycle(step = 1) {
      if (disposed) return { ok: false };
      // 只要舞台当前铺着曲绘（无论是当前歌自己的、还是切到暂无曲绘的新歌后暂留的上一首曲绘），都允许顺畅左右切换，绝不卡死
      const targetId = shownFor || String(currentSong()?.id || '');
      if (!targetId || !shownFor) return { ok: false, error: '先点「曲绘」盖上一张' };
      if (imagesFor !== targetId || !images.length || (shownImageId && !images.some((im) => Number(im.image_id) === Number(shownImageId)))) {
        images = await loadImages(targetId, { force: imagesFor !== targetId });
        imagesFor = targetId;
      }
      if (images.length < 2) return { ok: false, error: '这组只有一张曲绘，再画一张就能切换' };
      const at = shownIndex();
      const delta = Number(step) < 0 ? -1 : 1;
      const base = at >= 0 ? at : 0;
      const next = images[(base + delta + images.length) % images.length];
      shownUrl = next.url;
      shownImageId = Number(next.image_id) || 0;
      shownWorkId = Number(next.work_id) || shownWorkId;
      if (next.song_title) shownTitle = String(next.song_title);
      if (next.song_artist) shownArtist = String(next.song_artist);
      if (next.variant) shownVariant = next.variant;
      shownStarred = Boolean(next.starred);
      paint(next.url);
      rememberPick(targetId, next.image_id);
      emit();
      // 低优先级预取相邻原图，不与当前可见大图抢占 HTTP/2 带宽
      if (typeof Image === 'function') {
        for (const d of [delta, -delta]) {
          const pre = new Image();
          pre.fetchPriority = 'low';
          pre.src = images[(base + delta + d + images.length * 2) % images.length].url;
        }
      }
      return { ok: true, image: next };
    },
    async toggle(opts = {}) {
      if (disposed) return { ok: false };
      const song = currentSong();
      if (!song) {
        if (shownFor) { clear(); return { ok: true, mode: 'restore' }; }
        return { ok: false, error: '先放一首歌' };
      }
      const id = String(song.id);
      if (busyFor === id) return { ok: false, busy: true };
      if (shownFor === id) { dismissed.add(id); clear(); return { ok: true, mode: 'restore' }; }
      dismissed.delete(id);
      return draw(song, opts);
    },
    hide() {
      const song = currentSong();
      if (song?.id) dismissed.add(String(song.id));
      if (shownFor) dismissed.add(String(shownFor));
      if (shownFor || busyFor) clear();
      return { ok: true, mode: 'restore' };
    },
    async redraw(note = '', { count = 1, mode = 'diff', chips = null, song: targetSong = null } = {}) {
      if (disposed) return { ok: false };
      const song = (targetSong && targetSong.id) ? targetSong : currentSong();
      if (!song) return { ok: false, error: '先放一首歌' };
      if (Number(count) > 1 || watchingSongs.has(String(song.id))) {
        return apiObj.batchDraw({ count, mode, note, chips, song });
      }
      const cur = currentSong();
      if (targetSong && cur?.id && String(cur.id) !== String(song.id) && !prefs.keep) {
        return { ok: false, error: '歌曲已切换，请重新打开曲绘面板再画' };
      }
      const id = String(song.id);
      dismissed.delete(id);
      if (busyFor === id) {
        return apiObj.batchDraw({ count: 1, mode, note, chips, song });
      }
      return draw(song, { redraw: true, note, chips });
    },
    async batchDraw({ subjects = null, ideaCast = null, styles = null, intent = null, lookSnapshot = null, size = null, count = 1, mode = 'diff', note = '', chips = null, song: targetSong = null, label = '', auto = false, blind = false } = {}) {
      if (disposed) return { ok: false };
      const song = (targetSong && targetSong.id) ? targetSong : currentSong();
      if (!song) return { ok: false, error: '先放一首歌' };
      const cur = currentSong();
      if (targetSong && String(cur?.id || '') !== String(song.id) && (intent || ideaCast || (cur?.id && !prefs.keep))) {
        return { ok: false, error: '歌曲已切换，请重新打开曲绘面板再画' };
      }
      const id = String(song.id);
      const cleanChips = Array.isArray(chips) ? chips.filter(Boolean) : [];
      const effCount = Math.max(1, Math.min(Number(count) || 1, BATCH_MAX_TOTAL));
      const optId = `opt-${blind ? (ideaCast ? 'blind-idea-' : 'blind-') : ''}${crypto.getRandomValues(new Uint32Array(4)).join('-')}`;
      const body = {
        song_id: id,
        title: song.title || '',
        artist: song.artist || '',
        album: song.album || '',
        album_id: song.albumId || '',
        client_token: optId,
        size: size === '852x1846' || size === '1536x1024' ? size : preferredDrawSize(),
        ...(song.coverArt ? { cover_id: String(song.coverArt) } : {}),
        ...(subjects && Object.keys(subjects).length ? { subjects } : {}),
        ...(ideaCast ? { idea_cast: ideaCast } : {}),
        ...(intent ? { intent: encodeArtIntent(intent) } : {}),
        ...(lookSnapshot ? { look_snapshot: lookSnapshot } : {}),
        ...(Array.isArray(styles) && styles.length ? { styles } : {}),
        ...(auto ? { auto } : {}),
        count: effCount,
        mode: mode === 'same' ? 'same' : 'diff',
        note: String(note || ''),
        ...(cleanChips.length ? { chips: cleanChips } : {}),
      };
      const baseImgCount = (shownFor === id && imagesFor === id)
        ? images.length
        : (songStateCache.get(id)?.images?.length ?? (cachedCounts.get(id) || 0));
      const optItem = {
        id: optId,
        client_token: optId,
        kind: 'storyboarding',
        song_id: id,
        label: label || '新曲绘',
        count: effCount,
        note: blind && ideaCast ? '' : String(note || '').slice(0, 48),
        state: 'storyboarding',
        _optimistic: true,
        _baseCount: baseImgCount,
        _at: Date.now(),
      };
      if (!auto) dismissed.delete(id);
      recentErrorsBySong.delete(id);
      queuesBySong.set(id, [...(queuesBySong.get(id) || []), optItem]);
      emit();
      try {
        const res = await post('/api/music/song-art/batch', body);
        if (canceledOptIds.has(optId) || res?.mode === 'canceled') {
          queuesBySong.set(id, (queuesBySong.get(id) || []).filter((q) => q.id !== optId && q.client_token !== optId));
          emit();
          return { ok: true, mode: 'canceled', canceled: optId };
        }
        if (!res || res.ok === false) {
          queuesBySong.set(id, (queuesBySong.get(id) || []).filter((q) => q.id !== optId));
          emit();
          return { ok: false, error: (res && res.error) || '没画成，再点一次试试' };
        }
        if (res.mode === 'hold') {
          queuesBySong.set(id, (queuesBySong.get(id) || []).filter((q) => q.id !== optId));
          emit();
          return { ok: false, error: '壁纸锁定着，没换' };
        }
        if (res.started === 0) {
          queuesBySong.set(id, (queuesBySong.get(id) || []).filter((q) => q.id !== optId));
        }
        songStateCache.delete(id);
        const existing = shownFor === id && imagesFor === id && images.length ? images : await loadImages(id, { force: true });
        if (disposed || canceledOptIds.has(optId)) return { ok: false, stale: true };
        const seenIds = new Set(existing.map((im) => Number(im.image_id)));
        const songSnap = { id, title: song.title || '', artist: song.artist || '', album: song.album || '', albumId: song.albumId || '' };
        void watchSongQueue(id, { seenIds, addedTotal: res.total || effCount, songSnap, fromEnqueue: res.started !== 0, variant: res.variants?.[0] });
        return res;
      } catch (err) {
        queuesBySong.set(id, (queuesBySong.get(id) || []).filter((q) => q.id !== optId));
        emit();
        return { ok: false, error: err?.message || '没画成，再点一次试试' };
      }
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
      if (storyActive) return;
      const song = currentSong();
      if (shownFor && shownUrl && (prefs.keep || Boolean(song))) showArt(shownUrl);
    },
    enterStoryFrame(url) {
      if (disposed || !url) return;
      storyActive = true;
      if (!parked) showArt(url);
    },
    leaveStoryFrame() {
      if (disposed || !storyActive) return;
      storyActive = false;
      if (!parked) {
        if (shownFor && shownUrl) showArt(shownUrl);
        else restore();
      }
    },
    keepChanged() {
      if (prefs.keep) { if (shownFor && shownUrl) pin(shownUrl, { fromKeepToggle: true }); return; }
      const song = currentSong();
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
      target.removeEventListener?.('resize', onViewportChange);
      target.removeEventListener?.('orientationchange', onViewportChange);
      target.removeEventListener?.('online', onResumeLifecycle);
      target.document?.removeEventListener?.('visibilitychange', onVisibilityChange);
      if (active === apiObj) active = null;
      emit();
    },
  };

  function onResumeLifecycle() {
    if (disposed) return;
    songStateCache.clear();
    if (busyFor || batchFor || watchingSongs.size > 0) wake();
    if (!get) return;
    const targets = new Set([shownFor, lastSongId, batchFor, String(currentSong()?.id || '')].filter(Boolean));
    for (const sid of targets) {
      if (watchingSongs.has(sid) || busyFor === sid || starBusy) continue;
      const my = gen;
      void loadImagesState(sid, { force: true }).then((st) => {
        if (disposed) return;
        if (st.fetchFailed) {
          if (((queuesBySong.get(sid)?.length || 0) > 0 || (activeJobsBySong.get(sid) || 0) > 0) && !watchingSongs.has(sid)) {
            void watchSongQueue(sid, { fromEnqueue: false });
          }
          return;
        }
        if (sid === shownFor && my === gen) {
          images = st.images;
          imagesFor = sid;
          coverImageId = st.coverImageId;
          archivedCount = st.archivedCount;
          syncShownFromImages();
        }
        if ((st.queue?.length || 0) > 0 || st.activeJobs > 0) {
          void watchSongQueue(sid, { fromEnqueue: false });
        } else {
          if (batchFor === sid) {
            batchFor = '';
            batchPending = 0;
          }
          if (st.recentError && sid === String(currentSong()?.id || '')) {
            notifySongArtError(sid, st.recentError);
          }
        }
        emit();
      });
    }
  }

  function onVisibilityChange() {
    if (target.document?.visibilityState === 'visible') {
      onResumeLifecycle();
    }
  }

  function onViewportChange() {
    if (disposed) return;
    const prev = activeOrientation;
    const next = viewportOrientation();
    if (prev === next) return;
    songStateCache.clear();
    cachedCounts.clear();
    const sid = shownFor || lastSongId;
    if (!sid || !get) { emit(); return; }
    const my = ++gen;
    void loadImagesState(sid, { force: true }).then((st) => {
      if (disposed || my !== gen) return;
      if (shownFor === sid) {
        if (st.images.length > 0) {
          applyStageFromState(sid, st);
        } else {
          clear();
        }
      }
      emit();
    });
  }

  target.addEventListener?.('nijika-music-change', onMusic);
  target.addEventListener?.('nijika-music-progress', onProgress);
  target.addEventListener?.('hakoniwa:resource-changed', onResourceChanged);
  target.addEventListener?.('resize', onViewportChange);
  target.addEventListener?.('orientationchange', onViewportChange);
  target.addEventListener?.('online', onResumeLifecycle);
  target.document?.addEventListener?.('visibilitychange', onVisibilityChange);
  active = apiObj;

  void (async () => {
    if (!loadSettings) { applySongArtPrefs({ castLoading: false }); return; }
    const started = new Map(prefEpoch);
    try {
      const saved = await loadSettings();
      if (disposed || !saved || saved.ok === false) return;
      if (Array.isArray(saved.style_catalog) && saved.style_catalog.length) {
        const synced = saved.style_catalog
          .filter((pair) => Array.isArray(pair) && pair[0] && pair[1])
          .map(([k, lbl]) => [String(k), String(lbl)]);
        if (synced.length) {
          STYLE_CATALOG.splice(0, STYLE_CATALOG.length, ...synced);
          ALL_STYLE_ORDER.splice(0, ALL_STYLE_ORDER.length, ...STYLE_CATALOG.map(([k]) => k), ...LEGACY_STYLE_KEYS);
        }
      }
      if (saved.legacy_style_labels && typeof saved.legacy_style_labels === 'object') {
        Object.assign(LEGACY_STYLE_LABELS, saved.legacy_style_labels);
      }
      const untouched = untouchedPrefs({ albumReuse: Boolean(saved.album_reuse), subject: saved.subject, cast: saved.cast, castCatalog: saved.cast_catalog,
        castCount: saved.count, castFavorites: saved.favorites,
        style: saved.style, stylePool: saved.style_pool, favoriteStyles: saved.favorite_styles,
        artForm: saved.art_form || 'classic', formRotation: saved.form_rotation || null, moment: Boolean(saved.moment), autoFav: saved.auto_favorites !== false,
        autoAll: Boolean(saved.auto_all), everywhere: saved.everywhere !== false, keep: Boolean(saved.keep), styleFixed: saved.style_fixed, autoAfter: saved.auto_after, drawCount: saved.draw_count }, started);
      const canRestorePin = Object.hasOwn(untouched, 'keep') && untouched.keep;
      applySongArtPrefs(untouched);
      const pinEpoch = prefEpoch.get('keep');
      // 「留作桌面」：上次留着的那张接着当桌面（严格核对当前设备横竖朝向，绝不把竖图刷到桌面）
      const orient = viewportOrientation();
      const rawPin = canRestorePin && saved.pinned && saved.pinned.url ? saved.pinned : null;
      const p = (rawPin && (!rawPin.orientation || rawPin.orientation === orient)) ? rawPin : null;
      if (p && !shownFor && !busyFor) {
        const pinSid = String(p.song_id || '');
        const pinUrl = String(p.url);
        const m = pinUrl.match(/\/api\/atelier\/images\/(\d+)\/image/);
        const pinImageId = m ? Number(m[1]) : 0;
        if (!p.orientation && get && pinSid && pinUrl.includes('/api/atelier/images/')) {
          const my = gen;
          const list = await loadImages(pinSid, { force: true });
          if (disposed || my !== gen || shownFor || busyFor || prefEpoch.get('keep') !== pinEpoch) return;
          const matched = list.find((im) => (pinImageId && Number(im.image_id) === pinImageId) || im.url === pinUrl);
          if (matched) {
            shownFor = pinSid;
            shownVariant = String(matched.variant || p.variant || '');
            shownUrl = matched.url;
            shownImageId = Number(matched.image_id) || pinImageId;
            shownWorkId = Number(matched.work_id) || 0;
            shownStarred = Boolean(matched.starred);
            images = list;
            imagesFor = pinSid;
            if (!parked) showArt(shownUrl);
            syncArtSide();
            emit();
          }
        } else {
          shownFor = pinSid;
          shownVariant = String(p.variant || '');
          shownUrl = pinUrl;
          if (pinImageId) shownImageId = pinImageId;
          if (!parked) showArt(shownUrl);
          emit();
          if (shownFor) {
            const my = gen;
            const sid = shownFor;
            void loadImages(sid).then((list) => {
              if (disposed || my !== gen || shownFor !== sid) return;
              if (shownUrl.includes('/api/atelier/images/') && !list.some((im) => (shownImageId && Number(im.image_id) === shownImageId) || im.url === shownUrl)) {
                clear();
                return;
              }
              images = list;
              imagesFor = sid;
              syncShownFromImages();
              emit();
            });
          }
        }
      }
    } catch { /* 角色页会显示读取失败 */ }
    finally { if (!disposed) applySongArtPrefs({ castLoading: false }); }
  })();

  return apiObj;
}
