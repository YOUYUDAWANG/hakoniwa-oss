// 新空间歌词的时间模型（static/space/music-lyric-model.js）。由 tests/test_space_shell.py 调用。
import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildItems, activeIndex, wordProgress, gapProgress, splitWord, topLyricLines, isCreditLine,
  getPosYSpringPolicy, computeStaggerDelays, wordMotion, interludeState,
} from '../hakoniwa/static/space/music-lyric-model.js';

test('逐字时间原样用；拼不回整行的不用', () => {
  const items = buildItems([
    { t: 0, text: 'Do you remember', d: 2400, w: [[0, 600, 'Do '], [600, 600, 'you '], [1200, 1200, 'remember']] },
    { t: 3000, text: '对不上的一行', w: [[0, 500, '别的'], [500, 500, '字']] },
    { t: 6000, text: '只有行时间' },
  ]);
  assert.deepEqual(items.map((x) => x.kind), ['line', 'line', 'line']);
  assert.equal(items[0].words.length, 3);
  assert.equal(items[1].words, undefined, '字拼起来和整行不一样：当成没有逐字时间');
  assert.equal(items[2].words, undefined);
  assert.deepEqual(wordProgress(items[0], 900), [1, 0.5, 0]);
  assert.deepEqual(wordProgress(items[2], 6500), [], '没有逐字时间的行不伪造');
});

test('前奏、空行、唱完后的长空白画成间奏；短的不画', () => {
  const items = buildItems([
    { t: 12000, text: '第一句', d: 3000, w: [[0, 1500, '第一'], [1500, 1500, '句']] },
    { t: 16000, text: '第二句' },
    { t: 19000, text: '' },                 // 标出来的间奏：到下一句 9 秒
    { t: 28000, text: '第三句', d: 2000, w: [[0, 1000, '第三'], [1000, 1000, '句']] },
    { t: 31000, text: '' },                 // 只隔 1 秒：不画
    { t: 32000, text: '第四句', d: 2000, w: [[0, 1000, '第四'], [1000, 1000, '句']] },
    { t: 45000, text: '第五句' },           // 第四句 34 秒唱完，隔 11 秒：间奏
  ]);
  assert.deepEqual(items.map((x) => (x.kind === 'gap' ? `gap ${x.t}-${x.until}` : x.text)),
    ['gap 0-12000', '第一句', '第二句', 'gap 19000-28000', '第三句', '第四句', 'gap 34000-45000', '第五句']);
  assert.equal(activeIndex(items, 5000), 0);
  assert.equal(activeIndex(items, 12000), 1);
  assert.equal(activeIndex(items, 20000), 3);
  assert.equal(gapProgress(items[3], 23500), 0.5);
  assert.equal(gapProgress(items[1], 13000), 0);
});

test('没有时间轴的歌词：只留有字的行，都不带时间', () => {
  const items = buildItems([{ t: null, text: '一' }, { t: null, text: '' }, { t: 1000, text: '二', w: [[0, 1, '二'], [1, 1, '']] }], false);
  assert.deepEqual(items, [{ kind: 'line', t: null, text: '一' }, { kind: 'line', t: null, text: '二' }]);
  assert.equal(activeIndex(items, 99999), -1);
});

test('字前后的空白拆出来', () => {
  assert.deepEqual(splitWord('you '), { lead: '', core: 'you', tail: ' ' });
  assert.deepEqual(splitWord(' 岩、'), { lead: ' ', core: '岩、', tail: '' });
  assert.deepEqual(splitWord('  '), { lead: '  ', core: '', tail: '' });
});

test('顶栏歌词去掉开头的歌名行和署名行（2026-11-16 线上左上角第二行是「曲：250/Ylva Dimberg」）', () => {
  const song = { title: 'Ditto – 250 Remix', artist: 'NewJeans' };
  const lines = [
    { t: 0, text: 'Ditto – 250 Remix - NewJeans' },
    { t: 1000, text: '词：Ylva Dimberg/Hyu-il Cho' },
    { t: 2000, text: '曲：250/Ylva Dimberg' },
    { t: 3000, text: '编曲：250' },
    { t: 4000, text: '制作人：250' },
    { t: 9000, text: 'Woo woo woo woo ooh' },
    { t: 12000, text: '' },
  ];
  assert.deepEqual(topLyricLines(lines, song).map((l) => l.text), ['Woo woo woo woo ooh', '']);
  const items = buildItems(topLyricLines(lines, song));
  assert.equal(items[0].kind, 'gap');                       // 前奏：只剩歌名那一行
  assert.equal(items[activeIndex(items, 2500)].kind, 'gap');
  assert.ok(isCreditLine('Producer: 250') && isCreditLine('作詞：x') && !isCreditLine('曲が流れる'));
  // 以歌名开头的真歌词不能删
  const real = [{ t: 0, text: 'Ditto, ditto' }, { t: 2000, text: '别的' }];
  assert.deepEqual(topLyricLines(real, { title: 'Ditto', artist: 'NewJeans' }).map((l) => l.text), ['Ditto, ditto', '别的']);
  assert.deepEqual(topLyricLines([{ t: 0, text: 'Ditto' }, { t: 1, text: 'x' }], { title: 'Ditto' }).map((l) => l.text), ['x']);
});

test('Apple Music 纵向弹簧刚度与视口顶起 50ms 波浪级联', () => {
  const seekPolicy = getPosYSpringPolicy({ isSeeking: true, intervalMs: 300 });
  assert.deepEqual(seekPolicy, { stiffness: 90, damping: 15, mass: 1 }, '手动点按或浏览归位使用丝绒低刚度弹簧');

  const fastPolicy = getPosYSpringPolicy({ intervalMs: 250 });
  const midPolicy = getPosYSpringPolicy({ intervalMs: 750 });
  assert.ok(fastPolicy.stiffness > midPolicy.stiffness && midPolicy.stiffness >= 170, '快歌刚度自适应高于慢歌');

  // 模拟 7 行：第 0 行完全在视口上方，第 1 行是视口顶部第一条可见行，焦点在第 3 行
  const rowsMeta = [
    { restY: -80, height: 50 },
    { restY: 12, height: 50 },
    { restY: 86, height: 50 },
    { restY: 160, height: 50 },
    { restY: 234, height: 50 },
    { restY: 308, height: 50 },
    { restY: 382, height: 50 },
  ];
  const delays = computeStaggerDelays(rowsMeta, 3, false);
  assert.equal(delays[1], 0, '视口内第一条可见行零延迟起跳');
  assert.equal(delays[2], 50, '往下每行递增 50ms 形成液体波浪');
  assert.equal(delays[3], 100, '当前唱到的焦点行承接上方波浪相位');
  assert.ok(delays[4] - delays[3] > 45 && delays[6] - delays[5] < delays[4] - delays[3], '焦点行之后步幅按 /=1.05 渐进收敛');
  assert.deepEqual(computeStaggerDelays(rowsMeta, 3, true), [0, 0, 0, 0, 0, 0, 0], '点按 seek 时全屏齐整零错位');
});

test('逐字持续托举（>=1000ms 不回落）与间奏两段式退场', () => {
  const item = {
    kind: 'line',
    t: 1000,
    text: '君 の 歌',
    words: [
      { off: 0, dur: 200, text: '君 ' },
      { off: 200, dur: 300, text: 'の ' },
      { off: 500, dur: 1400, text: '歌' },
    ],
  };
  const atMidShort = wordMotion(item, 1300);   // 第一个短词已唱完（200ms），处于 300ms 持续托举途中
  const atDoneShort = wordMotion(item, 2100);  // 第一个短词过 1100ms，长词处于 600/1400 中段
  assert.equal(atMidShort[0].p, 1, '短词字面扫光已满');
  assert.ok(atMidShort[0].lift > 0.4 && atMidShort[0].lift < 0.9, '短词按 1000ms 曲线柔和托起，不瞬间弹顶');
  assert.equal(atMidShort[0].glow, 0, '短词不触发长音白晕');
  assert.equal(atDoneShort[0].lift, 1, '已唱完的词保持稳态托举 1.0，绝不上下打地鼠回落');
  assert.ok(atDoneShort[2].glow > 0.9, '满足 >=1000ms 的长音词中段泛起柔和呼吸光晕');

  const gap = { kind: 'gap', t: 0, until: 8000 };
  const body = interludeState(gap, 4000);
  const swell = interludeState(gap, 7450);   // 距结束 550ms：前段吸气微胀
  const tuck = interludeState(gap, 7900);    // 距结束 100ms：后段收拢淡出
  assert.equal(body.leaving, false);
  assert.ok(swell.scale > 1.05 && !swell.leaving, '开唱前先微幅吸气膨胀');
  assert.ok(tuck.scale < 0.75 && tuck.leaving && tuck.containerOpacity < 0.35, '紧接着收拢淡出给下一句让位');
});
