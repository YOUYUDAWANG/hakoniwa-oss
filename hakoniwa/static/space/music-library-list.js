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

// 非正歌过滤（与后端 music_match.is_non_song / is_karaoke_or_inst 保持同一套口径）：
// 自动播放、随机播放、续播时踢掉 MC、谈话、广播剧、卡拉OK/无人声伴奏、过场、试听片段与 QA 测试夹具；
// 整专顺序播放保留 MC 与过场（keepTalk: true），同时去掉附赠卡拉OK/无人声伴奏（显式点该行仍可放）。
const NON_SONG_INST_RE = /(?<![a-z0-9])inst\.?(?![a-z0-9])|\binstrumental\b|off[\s._-]*vocal|less[\s._-]*vocal|without[\s._-]*vocal|no[\s._-]*vocal|w\/o[\s._-]*vocal|vocal[\s._-]*(?:less|off|out|cut)|オフボ(?:ーカル)?|インスト(?:ゥルメンタル)?|(?<!無)(?<!无)伴奏(?!者)|\bkaraoke\b|カラオケ|\bktv\b|backing\s*track|minus\s*one|ガイドなし|歌なし|ボーカル(?:なし|抜き)|无人声|無人声|消音版?|[（(\[]\s*(?:纯音乐|純音楽)\s*[）)\]]|纯音乐版|純音楽版?/i;
const NON_SONG_STREAM_RE = /歌枠|うたわく|直播|作業用|作业用|\bmedley\b|メドレー|全曲集|歌单合集|ノンストップ|non[\s-]*stop\s*mix|\bplaylist\b|\bfull\s*album\b|アルバム全曲|\b\d+\s*(?:hours?|hrs?)\b|\d+\s*(?:時間|小时)/i;
const NON_SONG_TALK_RE = /^\s*m\.?c\.?(?:\s*[\d①-⑩]+)?(?:\s*[-–—:：].*)?$|^\s*m\.?c\.?\s*[\d①-⑩]+|[(\[（【]\s*mc(?:\s*\d+)?\s*[)\]）】]|\bmc(?:\s*\d+)?\s*(?:トーク|タイム|コーナー)|(?:^|\s)mc\s*\d+\b|(?:op|ed|mc|オープニング|エンディング|フリー|アフター|ボーナス|スペシャル|キャスト|メンバー|ラジオ|ライブ|interlude)\s*(?:トーク|talk)|トーク(?:パート|コーナー|トラック|タイム)|チャレンジのコーナー|^\s*(?:トーク|talk|おしゃべり|おまけ|閑話休題)(?:\s*\d+)?\s*$|[(\[（【]\s*(?:トーク|talk)(?:\s*\d+)?\s*[)\]）】]|\btalk\s*(?:track|part|session|corner|time)\b|(?:ボイス|ミニ|オーディオ|ボーナスス?|スペシャル|特典)ドラマ|ドラマパート|ドラマトラック|ドラマ\s*cd|(?<![ァ-ヶー])ドラマ(?![ァ-ヶー])|\b(?:audio|voice|mini|bonus)\s*drama\b|\bdrama\s*(?:track|part|cd)\b|[(\[（【]\s*drama\s*[)\]）】]|广播剧|廣播劇|voice\s*message|ボイスメッセージ|(?<![ァ-ヶー])ラジオ(?![ァ-ヶー])|雑談|杂谈|朗読|朗读|コメント(?:動画|トラック|ボイス)?|\bskit\b|语音|語音|座談会|オーディオコメンタリー|audio\s*commentary|^\s*(?:opening|ending|overture|interlude|encore|アンコール[!!！]*)(?:\s*[\d①-⑩]+)?(?:\s*[（(\[][^）)\]]*live[^）)\]]*[）)\]])?\s*$|[（(\[]\s*(?:\d+\s*秒)?片段\s*[）)\]]/i;
const NON_SONG_TALK_ALBUM_RE = /ドラマ\s*cd|\bdrama\s*cd\b|\baudio\s*drama\b|ボイスドラマ|广播剧|廣播劇/i;
const NON_SONG_QA_RE = /(?:^|\b)(?:cloudmusic-qa|queue\s+verification|fixture\s*\d+|pipeline-qa|system-qa|nd\s+workflow\s+qa)(?:\b|$)/i;
const FORMAL_LONG_RE = /交響曲|交响曲|協奏曲|协奏曲|組曲|组曲|ソナタ|\bsymphony\b|\bconcerto\b|\bsonata\b|\bsuite\b|\bmovement\b|乐章|樂章|\bop\.?\s*\d+|\bmov\.?\s*\d+/i;
const SHORT_CUT_RE = /(?:tv\s*size|tvサイズ|short\s*ver|ショート(?:サイズ|ver)|第\d+話挿入歌|オープニング主題歌|エンディング主題歌|\bop\s*ver|\bed\s*ver)/i;

const nfkc = (v) => String(v || '').normalize('NFKC').trim();
const baseSongTitle = (t) => String(t || '')
  .replace(/[\s]*(?:【[^】]*】|\[[^\]]*\]|（[^）]*）|\([^)]*\))\s*$/g, '')
  .replace(/\s+/g, ' ')
  .trim()
  .toLowerCase();

export function isKaraokeOrInstTrack(song) {
  if (!song || typeof song !== 'object') return false;
  const all = `${nfkc(song.title)} ${nfkc(song.artist)} ${nfkc(song.album)}`.trim();
  return Boolean(all && NON_SONG_INST_RE.test(all));
}

export function isNonSongTrack(song) {
  if (!song || typeof song !== 'object') return false;
  if (isKaraokeOrInstTrack(song)) return true;
  const title = nfkc(song.title);
  const artist = nfkc(song.artist);
  const album = nfkc(song.album);
  const both = `${title} ${album}`.trim();
  if (title && NON_SONG_STREAM_RE.test(title)) return true;
  if ((title && NON_SONG_TALK_RE.test(title)) || (album && NON_SONG_TALK_ALBUM_RE.test(album))) return true;
  if (NON_SONG_QA_RE.test(`${title} ${artist} ${album}`)) return true;
  const dur = Number(song.duration) || 0;
  if (dur >= 3600) return true;
  if (dur >= 2700 && !FORMAL_LONG_RE.test(both)) return true;
  return false;
}

/** 播放前滤掉非正歌：默认踢掉全部非正歌（MC/谈话/广播剧/卡拉OK无人声/夹具）；整专顺序听传 keepTalk:true 保留 MC/过场但仍踢掉卡拉OK/无人声伴奏；用户显式点击的那一行永远保留。 */
export function filterPlayableList(songs, clickedIndex = -1, { dedupeCuts = false, keepTalk = false } = {}) {
  if (!Array.isArray(songs) || !songs.length) return { list: [], index: 0 };
  const drop = (s) => (keepTalk
    ? (isKaraokeOrInstTrack(s) || NON_SONG_QA_RE.test(`${nfkc(s?.title)} ${nfkc(s?.artist)} ${nfkc(s?.album)}`))
    : isNonSongTrack(s));
  const fullTitles = dedupeCuts ? new Set(
    songs
      .filter((s) => !drop(s) && !SHORT_CUT_RE.test(String(s?.title || '')))
      .map((s) => baseSongTitle(s?.title))
      .filter(Boolean),
  ) : null;
  const list = [];
  let mappedIndex = -1;
  for (let i = 0; i < songs.length; i++) {
    const s = songs[i];
    if (!s) continue;
    if (i === clickedIndex) {
      mappedIndex = list.length;
      list.push(s);
      continue;
    }
    if (drop(s)) continue;
    if (fullTitles && SHORT_CUT_RE.test(String(s.title || ''))) {
      const base = baseSongTitle(s.title);
      if (base && fullTitles.has(base)) continue;
    }
    list.push(s);
  }
  if (!list.length) return { list: songs, index: Math.max(0, clickedIndex) };
  return { list, index: mappedIndex >= 0 ? mappedIndex : 0 };
}
