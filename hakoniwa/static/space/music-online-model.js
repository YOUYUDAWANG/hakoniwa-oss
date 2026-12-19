// 云端搜索的纯逻辑：同曲合并（区分版本）、按音源筛、结果缓存、搜框什么时候该触发搜索。
// 不碰 DOM、不发请求，页面（music-online.js / music-library.js）和测试都直接用。

export const SOURCE_ORDER = ['local', 'netease', 'qq', 'kuwo', 'youtube'];

const VERSION_PATTERNS = [
  ['inst', /(?<![a-z0-9])inst\.?(?![a-z0-9])|\binstrumental\b|off[\s._-]*vocal|less[\s._-]*vocal|without[\s._-]*vocal|no[\s._-]*vocal|w\/o[\s._-]*vocal|vocal[\s._-]*(?:less|off|out|cut)|オフボ(?:ーカル)?|インスト(?:ゥルメンタル)?|(?<!無)(?<!无)伴奏(?!者)|\bkaraoke\b|カラオケ|\bktv\b|backing\s*track|minus\s*one|ガイドなし|歌なし|ボーカル(?:なし|抜き)|无人声|無人声|消音版?|纯音乐版?|純音楽版?/i],
  ['remix', /\b(?:remix|mix|edit|mashup|vip|bootleg)\b|リミックス|混音/i],
  ['live', /\b(?:live|acoustic|unplugged|concert|tour)\b|现场|現場|ライブ|弾き語り|アコースティック/i],
  ['cover', /\b(?:cover|covered)\b|翻唱|カバー|歌ってみた|うたってみた/i],
  ['short', /\b(?:tv[\s-]?size|short[\s-]?ver(?:sion)?|game[\s-]?size)\b/i],
];

export function versionTag(title, album = '', artist = '') {
  const s = String(title || '').normalize('NFKC');
  const instHay = `${s} ${String(album || '').normalize('NFKC')} ${String(artist || '').normalize('NFKC')}`.trim();
  const tags = [];
  for (const [name, re] of VERSION_PATTERNS) {
    if (re.test(name === 'inst' ? instHay : s)) tags.push(name);
  }
  return tags.join('+');
}

export function normText(s) {
  return String(s || '').normalize('NFKC').toLowerCase()
    .replace(/\s*[（(]?\b(?:feat\.?|ft\.?|featuring)\s+[^)）]+[)）]?/gi, '')
    .replace(/[\s/、,，・·\-_~〜!！?？.'"`()（）【】\[\]]+/g, '');
}

export function recKey(s) {
  // 服务端判过曲库里有的（music_match，带 library）：按曲库那首的歌名歌手归组，网上写成罗马字、中文名的也并到曲库那首下面
  const base = s.library || s;
  const t = normText(base.title);
  const a = normText(String(base.artist || '').split(/[、/,&×]/)[0]);
  const ver = versionTag(base.title, base.album, base.artist);
  if (t && a) return ver ? `${t}::${a}::${ver}` : `${t}::${a}`;
  return String(s.id || '');
}

const asLocal = (s) => ({ ...s, provider: 'local', sourceLabel: '曲库', online: false });

function synthLibraryVariant(s) {
  const libId = s?.library?.id || s?.libraryId;
  if (!libId) return null;
  const lib = s.library || {};
  const albumId = lib.albumId ?? s.albumId ?? null;
  return {
    id: libId,
    title: lib.title || s.title || '',
    artist: lib.artist || s.artist || '',
    artistId: lib.artistId ?? null,
    album: lib.album || s.album || '',
    albumId,
    duration: lib.duration ?? s.duration ?? 0,
    starred: Boolean(lib.starred ?? s.starred),
    coverArt: lib.coverArt || (albumId ? `al-${albumId}` : `mf-${libId}`),
    provider: 'local',
    sourceLabel: '曲库',
    online: false,
    inLibrary: true,
    onlineId: s.id,
    onlineProvider: s.provider || 'netease',
  };
}

/** 同名同歌手同版本的并成一条，曲库的版本排最前；_variants 是这一条下面的各个音源。 */
export function groupTracks(localSongs = [], onlineSongs = []) {
  const buckets = new Map();
  const add = (item) => {
    const k = recKey(item);
    if (!buckets.has(k)) buckets.set(k, []);
    const vars = buckets.get(k);
    if (!vars.some((v) => v.id === item.id)) vars.push(item);      // 翻页重叠时同一首不重复算
  };
  for (const s of localSongs) add(asLocal(s));
  for (const s of onlineSongs) {
    const prov = SOURCE_ORDER.includes(s.provider) ? s.provider : (s.provider || 'netease');
    const item = s.provider ? s : { ...s, provider: prov };
    // 后端 music_match 已确认曲库里已有这首：把曲库版本放进分组首位，点播放直接放曲库无损、点红心直接走曲库
    const libVar = synthLibraryVariant(item);
    if (libVar) add(libVar);
    add(item);
  }

  const out = [];
  for (const vars of buckets.values()) {
    vars.sort((a, b) => {
      const ia = SOURCE_ORDER.indexOf(a.provider || 'online');
      const ib = SOURCE_ORDER.indexOf(b.provider || 'online');
      return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
    });
    const head = { ...vars[0], _variants: vars.length > 1 ? vars : null };
    if (vars.some((v) => v.libraryId || v.provider === 'local')) head.inLibrary = true;
    out.push(head);
  }
  return out;
}

/** 搜索页要画的那一列：src 是 all / local / 某个音源；全部时按 merge 决定并不并同曲。翻页追加的也走这里，所以一样会并。 */
export function searchView({ localSongs = [], onlineSongs = [], src = 'all', merge = true } = {}) {
  if (src === 'local') return localSongs.map(asLocal);
  if (src !== 'all') return onlineSongs.filter((s) => (s.provider || 'netease') === src);
  return merge ? groupTracks(localSongs, onlineSongs) : [...localSongs.map(asLocal), ...onlineSongs];
}

/** 每个音源各有几首，给筛选条用：没结果的音源不用摆出来。 */
export function sourceCounts(localSongs = [], onlineSongs = []) {
  const n = { local: localSongs.length };
  for (const s of onlineSongs) { const p = s.provider || 'netease'; n[p] = (n[p] || 0) + 1; }
  return n;
}

/** 晚到的音源补进已有结果：已经在的不动、不重排，新来的接在后面。返回新加了几首。 */
export function appendLate(existing = [], incoming = []) {
  const seen = new Set(existing.map((x) => x.id));
  let added = 0;
  for (const t of incoming) {
    if (!t || seen.has(t.id)) continue;
    seen.add(t.id); existing.push(t); added += 1;
  }
  return added;
}

/** 网关说搜得太勤了：这不是「没有这首歌」，要给重试而不是空结果。 */
export function isThrottled(warnings = []) {
  return (Array.isArray(warnings) ? warnings : [warnings]).some((w) => /过于频繁|too many|rate.?limit|429/i.test(String(w || '')));
}

/** 小的带时限缓存：同一个词、同一页不重复请求（切音源、合并开关、返回再进都用缓存）。 */
export function createSearchCache({ ttl = 5 * 60 * 1000, cap = 24, now = () => Date.now() } = {}) {
  const m = new Map();
  return {
    get(key) {
      const hit = m.get(key);
      if (!hit) return null;
      if (now() - hit.at > ttl) { m.delete(key); return null; }
      return hit.data;
    },
    set(key, data) {
      m.delete(key);
      m.set(key, { at: now(), data });
      while (m.size > cap) m.delete(m.keys().next().value);
    },
    clear() { m.clear(); },
    get size() { return m.size; },
  };
}

/** 搜框触发器：停手 delay 毫秒才搜；输入法组字（拼音、假名还没选字）期间一律不搜，选完字再算一次停手。 */
export function createSearchTrigger({ delay = 400, onSearch, setTimer = setTimeout, clearTimer = clearTimeout } = {}) {
  let timer = null, composing = false;
  const schedule = (value) => {
    clearTimer(timer);
    timer = setTimer(() => { timer = null; onSearch(String(value || '').trim()); }, delay);
  };
  return {
    input(value, isComposing = false) {
      if (composing || isComposing) { clearTimer(timer); timer = null; return; }
      schedule(value);
    },
    compositionStart() { composing = true; clearTimer(timer); timer = null; },
    compositionEnd(value) { composing = false; schedule(value); },
    cancel() { clearTimer(timer); timer = null; },
    get composing() { return composing; },
  };
}
