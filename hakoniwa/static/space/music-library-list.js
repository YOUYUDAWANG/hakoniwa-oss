// 曲库「歌曲」这一页怎么翻（2026-11-13）：默认洗一批，滚到底再续；最近加入 / 常听 / 按名称走稳定的顺序，能翻到整库。
// 纯函数，没有页面。服务端如果把同一页又交回来（offset 没生效），就停，不再把那 100 首重复接上。

export const SONG_SORTS = [
  ['random', '随机'],
  ['newest', '最近加入'],
  ['frequent', '常听'],
  ['name', '按名称'],
];
export const SONG_PAGE = 100;

const SORT_IDS = new Set(SONG_SORTS.map(([id]) => id));

export function songSort(sort) {
  return SORT_IDS.has(sort) ? sort : 'random';
}

export function newSongSeed() {
  return Math.floor(Math.random() * 0x7fffffff) || 1;
}

export function songListQuery({ sort, offset = 0, size = SONG_PAGE, seed = 0 } = {}) {
  const by = songSort(sort);
  const q = new URLSearchParams();
  q.set('sort', by);
  q.set('offset', String(Math.max(0, Math.floor(Number(offset) || 0))));
  q.set('size', String(Math.min(200, Math.max(1, Math.floor(Number(size) || SONG_PAGE)))));
  if (by === 'random') q.set('seed', String(Math.floor(Number(seed) || 0)));
  return `/api/music/songs?${q}`;
}

/** 把新的一页接上。整页都是已经有的歌（服务端没往后翻）就停，next 变成 null。 */
export function applySongPage(have, batch, next) {
  const seen = new Set((have || []).map((s) => s && s.id).filter(Boolean));
  const fresh = [];
  for (const s of batch || []) {
    if (!s || !s.id || seen.has(s.id)) continue;
    seen.add(s.id);
    fresh.push(s);
  }
  return {
    songs: (have || []).concat(fresh),
    next: fresh.length > 0 && next != null ? next : null,
    added: fresh.length,
  };
}

export function songListSubtitle({ total = null, shown = 0, sort = 'random' } = {}) {
  const bits = [];
  if (typeof total === 'number' && total >= 0) bits.push(`曲库共 ${total} 首`);
  else if (shown > 0) bits.push(`已列出 ${shown} 首`);
  if (sort === 'random') bits.push('这一批是洗过的');
  else if (sort === 'newest') bits.push('最近加入的在前');
  else if (sort === 'frequent') bits.push('听得最多的在前');
  else bits.push('按歌名排');
  return bits.join(' · ');
}

export function songListFoot({ total = null, shown = 0, sort = 'name', next = null } = {}) {
  if (next != null) return '';
  if (!shown) return '曲库里还没有歌。';
  if (typeof total === 'number' && shown < total) return sort === 'random' ? `这一批 ${shown} 首` : `先列出 ${shown} 首`;
  return `就这些，${shown} 首`;
}
