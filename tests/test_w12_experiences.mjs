import assert from 'node:assert/strict';
import { createArtIdeaSession } from '../hakoniwa/static/space/music-art-ideas.js';
import { isJapaneseOrLearningGoal, } from '../hakoniwa/static/space/jp-clinic-panel.js';
import { loadGoalAnchors, saveGoalAnchor, mergeGoalChapters } from '../hakoniwa/static/space/goals-chapters.js';
import { resolveKeptDetailSelection } from '../hakoniwa/static/space/cinema-mobile-filters.js';

const catalog = [
  { label: '甲', units: [{ key: 'aa', label: '甲组', members: [{ name: '甲一' }, { name: '甲二' }] }] },
  { label: '乙', units: [{ key: 'bb', label: '乙组', members: [{ name: '乙一' }, { name: '乙二' }] }] },
  { label: '丙', units: [{ key: 'cc', label: '丙组', members: [{ name: '丙一' }] }] },
];
const styles = [['film', '胶片'], ['cel90s', '赛璐珞'], ['movie', '剧场']];

// 1. 单锁拉霸：同时锁定画风 + 场景，只重摇未锁角色
const draw = createArtIdeaSession(() => 0.2);
const base = draw({ mode: 'encounter', songId: 's1', catalog, styles });
const lockedRoll = draw({
  mode: 'encounter',
  songId: 's1',
  catalog,
  styles,
  locked: [base.roles[0]],
  lockedStyle: base.style[0],
  lockedPremise: base.name,
});
assert.equal(lockedRoll.roles[0].name, base.roles[0].name);
assert.equal(lockedRoll.style[0], base.style[0]);
assert.equal(lockedRoll.name, base.name);

// 2. 歌词瞬间模式：以当前歌词为锚点，且换一句时切换不同歌词
const lyric1 = draw({
  mode: 'lyric',
  songId: 's2',
  catalog,
  styles,
  currentLyric: '雨上がりのホームで君を待っていた',
  lyricLines: ['雨上がりのホームで君を待っていた', '終電のベルが遠くで鳴り響く'],
});
assert.equal(lyric1.lyricLine, '雨上がりのホームで君を待っていた');
assert.ok(lyric1.name.includes('歌词瞬间'));
assert.ok(lyric1.note.includes('雨上がりのホームで君を待っていた'));
const lyric2 = draw({
  mode: 'lyric',
  songId: 's2',
  catalog,
  styles,
  currentLyric: '雨上がりのホームで君を待っていた',
  lyricLines: ['雨上がりのホームで君を待っていた', '終電のベルが遠くで鳴り響く'],
});
assert.equal(lyric2.lyricLine, '終電のベルが遠くで鳴り響く');

// 2b. 换歌后首次歌词瞬间重置 lastLyric，稳锚新歌当前句
const lyricNewSong = draw({
  mode: 'lyric',
  songId: 's2-next',
  catalog,
  styles,
  currentLyric: '夜明け前のコンビニの白い光',
  lyricLines: ['夜明け前のコンビニの白い光', 'ポケットの中で鍵が鳴る'],
});
assert.equal(lyricNewSong.lyricLine, '夜明け前のコンビニの白い光');

// 2c. 命运盲盒绝不继承上一模式留下的角色锁与画风锁
const mysteryDraw = createArtIdeaSession(() => 0.99);
const blind = mysteryDraw({
  mode: 'mystery',
  songId: 's2-next',
  catalog,
  styles,
  locked: [{ team: 'aa', name: '甲一' }],
  lockedStyle: 'film',
  lockedPremise: '借来的排练室',
});
assert.equal(blind.blind, true);
assert.notEqual(blind.style[0], 'film');
assert.ok(!blind.roles.some((r) => r.name === '甲一'));

// 3. 旧作再演保画风·换跨作角色（repriseKeep: 'style'）
const repriseStyle = draw({
  mode: 'parallel',
  songId: 's3',
  catalog,
  styles,
  carry: { aa: ['甲一'] },
  repriseKeep: 'style',
  sourceStyle: 'cel90s',
});
assert.equal(repriseStyle.style[0], 'cel90s');
assert.equal(repriseStyle.repriseKeep, 'style');
assert.ok(new Set(repriseStyle.roles.map((r) => r.work)).size >= 2);
assert.ok(repriseStyle.note.includes('保留旧作画风气质'));

// 4. 目标锚点持久化 & 人生章节合并 & 日语目标判定
const memStore = new Map();
globalThis.localStorage = {
  getItem: (k) => (memStore.has(k) ? memStore.get(k) : null),
  setItem: (k, v) => memStore.set(k, String(v)),
};
saveGoalAnchor(1, '/api/music/song-art/image/42');
assert.equal(loadGoalAnchors()['1'], '/api/music/song-art/image/42');
saveGoalAnchor(1, '');
assert.equal(loadGoalAnchors()['1'], undefined);

assert.equal(isJapaneseOrLearningGoal({ area: '学习', title: '日语口语进阶' }), true);
assert.equal(isJapaneseOrLearningGoal({ area: '健康', title: '早睡' }), false);

const chapters = mergeGoalChapters(
  { id: 1, area: '学习', title: '日语进阶' },
  [
    { goal_id: 1, on_date: '2026-12-05', amount: 30, unit: '分钟', note: '练了两段换对象表达' },
    { goal_id: 2, on_date: '2026-12-06', note: '别的目标不应混入' },
  ],
  [
    { on_date: '2026-11-20', kind: '学业', title: '通过中期发表', place: '东京' },
    { on_date: '2026-12-01', kind: '旅行', title: '去箱根泡温泉', place: '箱根' },
  ],
);
assert.equal(chapters.length, 2);
assert.equal(chapters[0].date, '2026-12-05');
assert.equal(chapters[1].date, '2026-11-20');
assert.ok(chapters[1].text.includes('通过中期发表'));

// 5. 放映厅原地刷新（keep: true）保留用户手动选择的季与片源版本
const kept = resolveKeptDetailSelection(
  {
    season_id: 's1',
    seasons: [{ id: 's1', name: '第 1 季' }, { id: 's2', name: '第 2 季' }],
    versions: [{ id: 'v1', selected: true }, { id: 'v2', selected: false }],
  },
  { keep: true, prevSeason: 's2', prevVersion: 'v2' },
);
assert.equal(kept.detailSeason, 's2');
assert.equal(kept.detailVersion, 'v2');
assert.equal(kept.needSeasonFetch, true);

const fresh = resolveKeptDetailSelection(
  { season_id: 's1', seasons: [{ id: 's1' }, { id: 's2' }], versions: [{ id: 'v1', selected: true }, { id: 'v2' }] },
  { keep: false, prevSeason: 's2', prevVersion: 'v2' },
);
assert.equal(fresh.detailSeason, 's1');
assert.equal(fresh.detailVersion, 'v1');
assert.equal(fresh.needSeasonFetch, false);

console.log('test_w12_experiences OK');
