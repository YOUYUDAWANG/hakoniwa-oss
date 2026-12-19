// 新空间歌词的时间模型（static/space/music-lyric-model.js）。由 tests/test_space_shell.py 调用。
import test from 'node:test';
import assert from 'node:assert/strict';
import {
  lyricPhrases, wrapLyricParts, buildItems, activeIndex, activeIndices, lineEndMs, wordProgress, gapProgress, splitWord, topLyricLines, isCreditLine,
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

test('Apple Music 纵向弹簧刚度与焦点零延迟起步 + 后续行 45ms 波浪级联', () => {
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
  assert.equal(delays[1], 0, '焦点上方行零延迟立刻退场');
  assert.equal(delays[2], 0, '紧邻上方行零延迟立刻退场');
  assert.equal(delays[3], 0, '当前唱到的焦点行零延迟立刻起步，绝不拖慢跟唱');
  assert.equal(delays[4], 45, '焦点下一行以 45ms 承接波浪相位');
  assert.ok(delays[5] > delays[4] && delays[6] - delays[5] < delays[5] - delays[4], '焦点行之后步幅按 /=1.05 渐进收敛');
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

test('括号读音（言(い)い聞(き)かせた）整首出现多处才去掉，逐字时间跟着去', () => {
  const items = buildItems([
    { t: 0, text: 'そう言(い)い聞(き)かせた', w: [[0, 300, 'そう'], [300, 200, '言'], [500, 100, '(い)'], [600, 200, 'い'], [800, 200, '聞'], [1000, 100, '(き)'], [1100, 400, 'かせた']] },
    { t: 3000, text: '強(つよ)がる私(わたし)は臆病(おくびょう)で' },
  ]);
  assert.equal(items[0].text, 'そう言い聞かせた');
  assert.equal(items[0].words.map((w) => w.text).join(''), 'そう言い聞かせた', '读音那几块整块丢掉，逐字时间还在');
  assert.equal(items[1].text, '強がる私は臆病で');
  const once = buildItems([{ t: 0, text: '夢（ゆめ）を見た' }, { t: 2000, text: 'ただの一行' }]);
  assert.equal(once[0].text, '夢（ゆめ）を見た', '整首只有一处时不动，可能是和声');
});

test('双人对唱 duet、背景和声 bg 逐字清洗，以及重叠并发高亮 activeIndices', () => {
  const items = buildItems([
    {
      t: 1000, d: 4000, text: '窓辺に光が揺れる',
      w: [[0, 1800, '窓辺に'], [1800, 2200, '光が揺れる']],
      bg: [{ t: 3000, d: 2800, text: '(そっと、まだ)', w: [[0, 1200, '(そっと、'], [1200, 1600, 'まだ)']], sub: '（轻轻地）' }],
    },
    {
      t: 4200, d: 3000, text: '君の声がそばにある', duet: true,
      w: [[0, 1400, '君の声が'], [1400, 1600, 'そばにある']],
    },
    {
      t: 14000, d: 2000, text: '夜を越えて',
      w: [[0, 1000, '夜を'], [1000, 1000, '越えて']],
    },
  ]);

  assert.equal(items[0].duet, undefined);
  assert.equal(items[0].bg.length, 1);
  assert.equal(items[0].bg[0].words.length, 2);
  assert.equal(items[0].bg[0].sub, '（轻轻地）');
  assert.equal(lineEndMs(items[0]), 5800, '行结束时间覆盖到较晚结束的背景和声');
  assert.equal(items[1].duet, true);
  // 第 0 行主词 5000ms、和声 5800ms，第 1 行 4200ms 接唱：两者之间绝不插入间奏，第 1 行 7200ms 到 14000ms 隔 6.8s 不达 8s 也不插间奏
  assert.deepEqual(items.map((x) => x.kind), ['line', 'line', 'line']);

  // 4500ms 时第 1 行（副唱）已抢拍接唱，第 0 行主词尾音和背景和声仍在演唱：两行并发高亮
  assert.deepEqual(activeIndices(items, 4500, 180), { primary: 1, active: [0, 1] });
  // 5400ms 时第 0 行主词已停但背景和声（至 5800ms）仍在唱：第 0 行保持并发活跃
  assert.deepEqual(activeIndices(items, 5400, 180), { primary: 1, active: [0, 1] });
  // 5900ms 时第 0 行（含背景和声）全部唱完：仅剩第 1 行活跃
  assert.deepEqual(activeIndices(items, 5900, 180), { primary: 1, active: [1] });
});

test('日语断句不拆促音或吞并已有时间片，原文和空白逐项保留', () => {
  const text = 'あの日言えなかったことを今なら君に伝えられるかな';
  const phrases = lyricPhrases(text);
  assert.equal(phrases.join(''), text);
  assert.ok(phrases.some(t => t.includes('った')));
  for (const parts of [[...text], [' あの', '日言えな', 'かっ', 'たことを今', 'なら', '君に', '伝えられる', 'かな '], ['不拆中文', ' ', '朝の光']]) {
    const spans = parts.map(textContent => ({ textContent }));
    const ordered = wrapLyricParts(spans, run => run).flat();
    assert.equal(ordered.length, spans.length);
    ordered.forEach((node, i) => assert.equal(node, spans[i]));
  }
});
