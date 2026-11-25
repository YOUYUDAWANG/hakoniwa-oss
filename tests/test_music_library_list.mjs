import assert from 'node:assert/strict';
import test from 'node:test';

import { applySongPage, songListFoot, songListQuery, songListSubtitle, songSort } from '../hakoniwa/static/space/music-library-list.js';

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
