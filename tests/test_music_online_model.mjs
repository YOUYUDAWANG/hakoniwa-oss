// 云端搜索的纯逻辑：版本区分同曲合并（含翻页追加与曲库首选）、四音源筛选、限流判断、结果缓存、输入法组字不触发搜索
import assert from 'node:assert/strict';
import { SOURCE_ORDER, groupTracks, searchView, sourceCounts, isThrottled, createSearchCache, createSearchTrigger, appendLate } from '../hakoniwa/static/space/music-online-model.js';

assert.deepEqual(SOURCE_ORDER, ['local', 'netease', 'qq', 'kuwo', 'youtube']);

const local = [{ id: 'mf1', title: '晴る', artist: 'ヨルシカ' }];
const page1 = [
  { id: 'online:netease:1', provider: 'netease', title: '晴る', artist: 'ヨルシカ' },
  { id: 'online:qq:2', provider: 'qq', title: '晴る (Live)', artist: 'ヨルシカ' },
  { id: 'online:kuwo:3', provider: 'kuwo', title: '又三郎', artist: 'ヨルシカ' },
];
const page2 = [
  { id: 'online:youtube:4', provider: 'youtube', title: '又三郎', artist: 'ヨルシカ/n-buna' },
  { id: 'online:netease:1', provider: 'netease', title: '晴る', artist: 'ヨルシカ' },      // 翻页重叠
];

// 合并：曲库版本排最前并标「已有」，原版与 Live 独立呈现不再压成一条
{
  const g = groupTracks(local, page1);
  assert.equal(g.length, 3);
  assert.equal(g[0].provider, 'local'); assert.equal(g[0].inLibrary, true);
  assert.deepEqual(g[0]._variants.map((v) => v.provider), ['local', 'netease']);
  assert.equal(g[1].title, '晴る (Live)'); assert.equal(g[1]._variants, null);
  assert.equal(g[2]._variants, null);
}
// 回归：伴奏 / Remix / Cover 以及专辑/歌手伪装的卡拉OK都各自独立，绝不和原版合并
{
  const g = groupTracks(
    [{ id: 'mf_gh', title: 'golden hour', artist: 'JVKE', album: 'golden hour (Karaoke Version)' }],
    [
      { id: 'online:netease:10', provider: 'netease', title: '夜に駆ける', artist: 'YOASOBI' },
      { id: 'online:qq:11', provider: 'qq', title: '夜に駆ける (Off Vocal)', artist: 'YOASOBI' },
      { id: 'online:kuwo:12', provider: 'kuwo', title: '夜に駆ける (Remix)', artist: 'YOASOBI' },
      { id: 'online:youtube:13', provider: 'youtube', title: '夜に駆ける (Cover)', artist: 'YOASOBI' },
      { id: 'online:netease:14', provider: 'netease', title: 'golden hour', artist: 'JVKE', album: 'this is what ____ feels like' },
    ],
  );
  assert.equal(g.length, 6);
}
// 回归：「加载更多」追加进来的同版本并进已有分组，重叠的那首不重复算
{
  const v = searchView({ localSongs: local, onlineSongs: [...page1, ...page2], src: 'all', merge: true });
  assert.equal(v.length, 3);
  assert.deepEqual(v[2]._variants.map((x) => x.provider), ['kuwo', 'youtube']);
  assert.equal(v[0]._variants.length, 2);
}
// 切音源在已有结果里筛，不需要再请求；不合并时原样全列
{
  const all = [...page1, ...page2.slice(0, 1)];
  assert.deepEqual(searchView({ localSongs: local, onlineSongs: all, src: 'kuwo' }).map((s) => s.id), ['online:kuwo:3']);
  assert.deepEqual(searchView({ localSongs: local, onlineSongs: all, src: 'local' }).map((s) => s.provider), ['local']);
  assert.equal(searchView({ localSongs: local, onlineSongs: all, src: 'all', merge: false }).length, 5);
  assert.deepEqual(sourceCounts(local, all), { local: 1, netease: 1, qq: 1, kuwo: 1, youtube: 1 });
}
// 服务端判过曲库里有的（带 library / libraryId）：即使 localSongs 里没返回这首，也把曲库版放进分组首位
{
  const roma = { id: 'online:kuwo:9', provider: 'kuwo', title: '晴る', artist: 'Yorushika', libraryId: 'mf1', library: { id: 'mf1', title: '晴る', artist: 'ヨルシカ', albumId: 'al1' } };
  const g = groupTracks([], [roma]);
  assert.equal(g.length, 1);
  assert.equal(g[0].id, 'mf1');
  assert.equal(g[0].provider, 'local');
  assert.equal(g[0].inLibrary, true);
  assert.deepEqual(g[0]._variants.map((v) => v.id), ['mf1', 'online:kuwo:9']);
}
// 限流不是「没找到」
assert.equal(isThrottled(['搜索过于频繁，请稍候再试']), true);
assert.equal(isThrottled(['YouTube Music 暂时不可用']), false);
assert.equal(isThrottled([]), false);

// 缓存：同一个键不用再取；过期、超量会清
{
  let t = 0; const c = createSearchCache({ ttl: 100, cap: 2, now: () => t });
  c.set('a', 1); assert.equal(c.get('a'), 1);
  t = 101; assert.equal(c.get('a'), null);
  c.set('a', 1); c.set('b', 2); c.set('c', 3); assert.equal(c.get('a'), null); assert.equal(c.get('c'), 3); assert.equal(c.size, 2);
}

// 回归：输入法组字期间（假名、拼音还没选字）每敲一下都触发一次全网搜索，几下就被网关限流
{
  const fired = []; let pending = null;
  const trig = createSearchTrigger({ delay: 400, onSearch: (q) => fired.push(q), setTimer: (fn) => { pending = fn; return fn; }, clearTimer: () => { pending = null; } });
  const tick = () => { const fn = pending; pending = null; fn?.(); };
  trig.compositionStart();
  for (const part of ['y', 'よ', 'よr', 'よる', 'よるs', 'よるし', 'よるしk', 'よるしか']) { trig.input(part, true); tick(); }
  assert.deepEqual(fired, []);                       // 组字中：一次都不搜
  trig.compositionEnd('ヨルシカ'); tick();
  assert.deepEqual(fired, ['ヨルシカ']);              // 选完字：搜一次
  trig.input('ヨルシカ 晴', false); trig.input('ヨルシカ 晴る', false); tick();
  assert.deepEqual(fired, ['ヨルシカ', 'ヨルシカ 晴る']);   // 连着敲只算最后一次
  trig.input('x', true); tick();                     // 没收到 compositionstart 但事件自己带 isComposing：也不搜
  assert.equal(fired.length, 2);
  trig.input('abc', false); trig.cancel(); tick();
  assert.equal(fired.length, 2);
}
// 晚到的音源（YouTube Music）补进来：已有的顺序不变，新来的接在后面，重复的不算
{
  const have = [{ id: 'online:netease:1' }, { id: 'online:qq:2' }];
  const n = appendLate(have, [{ id: 'online:qq:2' }, { id: 'online:netease:1' }, { id: 'online:youtube:YT1' }, { id: 'online:youtube:YT1' }]);
  assert.equal(n, 1);
  assert.deepEqual(have.map((x) => x.id), ['online:netease:1', 'online:qq:2', 'online:youtube:YT1']);
}
console.log('music online model: version-aware merge, library-first, 4-source filter, throttle, cache and IME-safe search trigger passed');
