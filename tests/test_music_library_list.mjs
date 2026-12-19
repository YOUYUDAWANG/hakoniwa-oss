import assert from 'node:assert/strict';
import test from 'node:test';

import { applySongPage, filterPlayableList, isKaraokeOrInstTrack, isNonSongTrack, songListFoot, songListQuery, songListSubtitle, songSort } from '../hakoniwa/static/space/music-library-list.js';

test('歌曲列表默认洗牌，并带上偏移、条数和种子', () => {
  assert.equal(songSort(undefined), 'random');
  assert.equal(songSort('nope'), 'random');
  assert.equal(songSort('newest'), 'newest');
  assert.equal(
    songListQuery({ sort: 'newest', offset: 100, size: 50 }),
    '/api/music/songs?sort=newest&offset=100&size=50',
  );
  assert.equal(songListQuery({ sort: 'random', offset: 0, size: 100, seed: 7 }), '/api/music/songs?sort=random&offset=0&size=100&seed=7');
  assert.equal(songListQuery({ sort: 'name', seed: 9 }).includes('seed='), false);
  assert.equal(songListQuery({ size: 0 }), '/api/music/songs?sort=random&offset=0&size=100&seed=0');
  assert.match(songListQuery({ size: 9999 }), /size=200/);
});

test('同一页重复交回来就停，不再把那 100 首接第二次', () => {
  const first = applySongPage([], [{ id: 'a' }, { id: 'b' }, { id: '' }], 100);
  assert.deepEqual(first.songs.map((s) => s.id), ['a', 'b']);
  assert.equal(first.next, 100);
  const again = applySongPage(first.songs, [{ id: 'a' }, { id: 'b' }], 200);
  assert.equal(again.added, 0);
  assert.equal(again.next, null);
  assert.equal(again.songs.length, 2);
  const more = applySongPage(first.songs, [{ id: 'b' }, { id: 'c' }], null);
  assert.deepEqual(more.songs.map((s) => s.id), ['a', 'b', 'c']);
  assert.equal(more.next, null);
});

test('列表头写出曲库总数，翻完才说就这些', () => {
  assert.equal(songListSubtitle({ total: 2941, shown: 100, sort: 'random' }), '曲库共 2941 首 · 这一批是洗过的');
  assert.equal(songListSubtitle({ total: 2941, shown: 100, sort: 'frequent' }), '曲库共 2941 首 · 听得最多的在前');
  assert.equal(songListFoot({ total: 2941, shown: 100, sort: 'random', next: null }), '这一批 100 首');
  assert.equal(songListFoot({ total: 2941, shown: 100, sort: 'name', next: 100 }), '');
  assert.equal(songListFoot({ total: 2941, shown: 2941, sort: 'name', next: null }), '就这些，2941 首');
  assert.equal(songListFoot({ total: 0, shown: 0, sort: 'name', next: null }), '曲库里还没有歌。');
});

test('自动/随机播放过滤踢掉 MC、广播剧、伴奏与测试夹具，不误杀正常曲目', () => {
  for (const s of [
    { id: '1', title: 'MC2', artist: 'ヰ世界情緒', album: 'CANDY LIVE', duration: 119 },
    { id: '2', title: 'MC12I SCREAM LIVE', artist: '花譜', album: 'I SCREAM LIVE', duration: 264 },
    { id: '3', title: 'MC1（Live）', artist: 'CIEL', album: 'STRAWBERRY LIVE', duration: 70 },
    { id: '4', title: '生っすか第一部OPトーク', artist: '765PRO ALLSTARS', duration: 227 },
    { id: '5', title: 'ボーナスドラマ・クールな収録後', artist: 'THE IDOLM@STER', duration: 840 },
    { id: '6', title: 'ボーナススドラマ　～クールな番組収録中～', artist: 'THE IDOLM@STER', duration: 1456 },
    { id: '7', title: '閑話休題', artist: 'THE IDOLM@STER', duration: 110 },
    { id: '8', title: 'Ending（Live）', artist: 'CIEL', album: 'STRAWBERRY LIVE', duration: 306 },
    { id: '9', title: 'INTERNET YAMERO (30秒片段)', artist: 'Aiobahn', duration: 30 },
    { id: '10', title: 'Fixture 1', artist: 'CloudMusic QA', album: 'Pipeline 1788735466', duration: 2 },
    { id: '11', title: 'Bubble Gum (Instrumental)', artist: 'NewJeans', duration: 200 },
    { id: '12', title: '真美チャレンジのコーナー', artist: 'THE IDOLM@STER', duration: 335 },
    { id: '13', title: 'golden hour', artist: 'karaoke SESH', album: 'golden hour (Karaoke Version)', duration: 213 },
    { id: '14', title: 'キズナヒトツ (纯音乐)', artist: '山本希望', duration: 231 },
    { id: '15', title: '夜の歌 (Less Vocal)', artist: 'A', duration: 200 },
  ]) {
    assert.equal(isNonSongTrack(s), true, s.title);
  }
  for (const s of [
    { id: 'a', title: '古いSF映画(Live)', artist: 'ヰ世界情緒', album: 'CANDY LIVE 2', duration: 675 },
    { id: 'b', title: 'YMCA', artist: 'Village People', duration: 284 },
    { id: 'c', title: 'ドラマツルギー', artist: 'Eve', duration: 240 },
    { id: 'd', title: 'Last Song (Ending ver.)', artist: 'ryo', duration: 329 },
    { id: 'e', title: 'プロローグ', artist: 'Uru', duration: 302 },
    { id: 'f', title: "U Can't Touch This", artist: 'MC Hammer', duration: 257 },
    { id: 'g', title: '友人A君を私の伴奏者に任命します', artist: '横山克', duration: 146 },
    { id: 'h', title: '無伴奏チェロ組曲 第一番~チェロ単独~', artist: 'Johann Sebastian Bach', duration: 172 },
  ]) {
    assert.equal(isNonSongTrack(s), false, s.title);
    assert.equal(isKaraokeOrInstTrack(s), false, s.title);
  }

  const album = [
    { id: 's1', title: 'シリウスの心臓', duration: 299 },
    { id: 'm1', title: 'MC1', duration: 126 },
    { id: 's2', title: '古いSF映画(Live)', duration: 675 },
    { id: 'k1', title: 'Bubble Gum (Instrumental)', duration: 200 },
    { id: 'm2', title: 'MC12I SCREAM LIVE', duration: 264 },
  ];
  assert.deepEqual(filterPlayableList(album).list.map((x) => x.id), ['s1', 's2']);
  // 整专顺序播放（keepTalk: true）：保留现场 MC 流程，但踢掉附赠卡拉OK/无人声版本
  assert.deepEqual(filterPlayableList(album, -1, { keepTalk: true }).list.map((x) => x.id), ['s1', 'm1', 's2', 'm2']);
  // 整专顺序播放里显式点卡拉OK行时，被点的这一首保留
  const clickedKaraoke = filterPlayableList(album, 3, { keepTalk: true });
  assert.deepEqual(clickedKaraoke.list.map((x) => x.id), ['s1', 'm1', 's2', 'k1', 'm2']);
  assert.equal(clickedKaraoke.index, 3);
  // 非整专列表显式点击 MC 那一行时保留被点的那一首，其余 MC/卡拉OK 仍滤掉
  const clicked = filterPlayableList(album, 1);
  assert.deepEqual(clicked.list.map((x) => x.id), ['s1', 'm1', 's2']);
  assert.equal(clicked.index, 1);
});
