// 新空间对话纯逻辑的回归检查（node 直接跑）。由 tests/test_space_converse.py 调用。
// 起因（2026-11-12）：/api/butler/run 返回 {run: 203}，旧代码当对象读，每句都回写死的「已经替你办妥啦！」。
import assert from 'node:assert/strict';
import { runIdOf, liveText, finalText, recentTurns, blocksUnder } from '../hakoniwa/static/space/converse-core.js';

// 1. 后端返回的是整数编号：必须取得到
assert.equal(runIdOf({ run: 203 }), 203);
assert.equal(runIdOf({ run: { id: 5, status: 'running' } }), 5);
assert.equal(runIdOf(7), 7);
assert.equal(runIdOf({}), null);
assert.equal(runIdOf({ run: 0 }), null);
assert.equal(runIdOf(null), null);

// 2. 跑完：给真回复；没有回复、失败都照实说，不冒充办好了
assert.deepEqual(finalText({ status: 'done', answer: '明天上午先把消融实验的表填完。' }), { text: '明天上午先把消融实验的表填完。', tone: 'ok' });
const empty = finalText({ status: 'done', answer: '' });
assert.equal(empty.tone, 'empty');
assert.ok(!/办妥|搞定|完成啦/.test(empty.text), empty.text);
const failed = finalText({ status: 'failed', error: '连不上模型网关' });
assert.equal(failed.tone, 'failed');
assert.ok(failed.text.includes('连不上模型网关'));
assert.ok(!/办妥/.test(failed.text));
const cut = finalText({ status: 'done', answer: '说到一半', error: '到了用量上限' });
assert.equal(cut.tone, 'cut');
assert.ok(cut.text.startsWith('说到一半') && cut.text.includes('到了用量上限'));
assert.equal(finalText({ status: 'cancelled', answer: '' }).tone, 'cancelled');
const blocked = finalText({ status: 'done', answer: '这段回复混入了内部草稿，暂未展示。请让她重新回答。' });
assert.equal(blocked.tone, 'blocked');
assert.ok(blocked.text.includes('没显示'));

// 3. 跑着：有字给字，没字说在做什么
assert.equal(liveText({ status: 'running', live: { phase: 'thinking', partial_text: '先看了一下' } }), '正在想…');
assert.equal(liveText({ status: 'running', live: { phase: 'tool', partial_text: '' } }), '正在查证…');
assert.equal(liveText({ status: 'running', live: null, answer: '' }), '正在想…');
// 2026-11-15：等的时候说清在做哪一步、查了几步；旧黑话和兜底标签不拿来说
assert.equal(liveText({ status: 'running', tool_log: [{}, {}, {}], live: { phase: 'tool', active_tool: { label: '看邮件摘要 · 3 封' } } }), '正在看邮件摘要…（已经查了 3 步）');
assert.equal(liveText({ status: 'running', tool_log: [{}], live: { phase: 'tool', active_tool: { label: '处理记录' } } }), '正在查证…（已经查了 1 步）');
assert.equal(liveText({ status: 'running', tool_log: [{}, {}], live: { phase: 'thinking' } }), '正在想…（已经查了 2 步）');
assert.equal(liveText({ status: 'running', tool_log: [{}, { label: '看台面 · MCP server unreachable' }], live: { phase: 'thinking' } }), '正在想…（刚看台面，已经查了 2 步）');
assert.equal(liveText({ status: 'running', tool_log: [], live: { phase: 'tool', active_tool: { label: 'mcp__alife__hakoniwa_list' } } }), '正在查证…');
// 最近一步没做成、正式回复还没出来：等待句写明，不能只剩「正在想 / 正在查证」
const failedThink = liveText({ status: 'running', tool_log: [{ label: '查记录', ok: true }, { label: '在终端里查', ok: false }], live: { phase: 'thinking', partial_text: '' } });
assert.equal(failedThink, '在终端里查没做成，正在想…（已经查了 2 步）');
assert.ok(failedThink.includes('没做成') && failedThink !== '正在想…' && !failedThink.startsWith('正在查证'));
assert.equal(liveText({ status: 'running', tool_log: [{ label: 'terminal', ok: false }], live: { phase: 'tool' } }), '这一步没做成，正在查证…（已经查了 1 步）');
assert.equal(liveText({ status: 'running', tool_log: [{ label: '在终端里查', ok: false }, { label: '查记录', ok: true }], live: { phase: 'thinking' } }), '正在想…（刚查记录，已经查了 2 步）');
assert.equal(liveText({ status: 'running', tool_log: [{ label: '在终端里查', ok: false }], live: { phase: 'responding', partial_text: '查到了' } }), '查到了');

// 4. 对话记录：接口按编号倒序给，要取「最近一段」并按时间顺序排；别的 agent 问的不算
const turns = [
  { id: 203, job: 'ask', trigger: 'owner', status: 'done', root_id: 201, thread_id: 202, display_input: '第三句', answer: '回三' },
  { id: 202, job: 'ask', trigger: 'owner', status: 'done', root_id: 201, thread_id: 201, display_input: '第二句', answer: '回二' },
  { id: 210, job: 'ask', trigger: 'key:codex', status: 'done', root_id: 210, display_input: 'agent 问的', answer: '给 agent 的' },
  { id: 201, job: 'ask', trigger: 'owner', status: 'done', root_id: 201, display_input: '第一句', answer: '回一' },
  { id: 150, job: 'ask', trigger: 'owner', status: 'done', root_id: 150, display_input: '很早的一段', answer: '旧回复' },
  { id: 199, job: 'morning', trigger: 'schedule', status: 'done', root_id: null, answer: '早报' },
];
const recent = recentTurns(turns);
assert.equal(recent.threadId, 203);
assert.equal(recent.rootId, 201);
assert.deepEqual(recent.turns.map((t) => `${t.role}:${t.text}`), ['user:第一句', 'nijika:回一', 'user:第二句', 'nijika:回二', 'user:第三句', 'nijika:回三']);
assert.deepEqual(recentTurns([]), { threadId: null, rootId: null, turns: [] });
assert.deepEqual(recentTurns(null), { threadId: null, rootId: null, turns: [] });
assert.deepEqual(recentTurns(turns, 8, null), { threadId: null, rootId: null, turns: [] });   // 新会话不拉旧话
// 还在跑的那一轮也要出现
const running = recentTurns([{ id: 9, job: 'ask', trigger: 'owner', status: 'running', root_id: 9, display_input: '在吗', answer: '', live: { phase: 'thinking', partial_text: '' } }]);
assert.deepEqual(running.turns.map((t) => t.text), ['在吗', '正在想…']);

// ---- 整页对话（2026-11-12）：你本人说的每一轮按时间铺开，带附件名和时间 ----
const { ownerTurns, ownerThreads, waitedWords, shortThreadTitle } = await import('../hakoniwa/static/space/converse-core.js');
const page = ownerTurns([
  { id: 12, job: 'ask', trigger: 'owner', status: 'done', root_id: 10, display_input: '这张小票记一下', answer: '记好了：松屋 980 日元，餐饮。',
    attachments: [{ id: 'a1', name: '小票.jpg', method: 'vision', chars: 40 }], started_at: '2026-11-12T12:00:00+00:00' },
  { id: 10, job: 'ask', trigger: 'owner', status: 'done', root_id: 10, display_input: '在吗', answer: '在。', started_at: '2026-11-11T09:00:00+00:00' },
  { id: 11, job: 'ask', trigger: 'key:claude-code-mac', status: 'done', display_input: '别的 agent 问的', answer: '不算你的对话' },
  { id: 13, job: 'morning', trigger: 'schedule', status: 'done', answer: '早报' },
  { id: 14, job: 'ask', trigger: 'owner', status: 'running', root_id: 14, display_input: '排一下明天', answer: '', live: { phase: 'tool' } },
]);
assert.deepEqual(page.map((t) => t.id), [10, 12, 14]);                 // 按时间排，只算你本人说的
assert.deepEqual(page[1].attachments, ['小票.jpg']);
assert.equal(page[1].at, '2026-11-12T12:00:00+00:00');
assert.equal(page[1].reply, '记好了：松屋 980 日元，餐饮。');          // 整页里不折叠、不截断
assert.equal(page[1].rootId, 10);
assert.equal(page[2].pending, true);
assert.equal(page[2].tone, 'pending');
assert.equal(page[2].reply, '正在查证…');
assert.deepEqual(ownerTurns(null), []);
const groups = ownerThreads([
  { id: 12, job: 'ask', trigger: 'owner', status: 'done', root_id: 10, display_input: '这张小票记一下', answer: '记好了', started_at: '2026-11-12T12:00:00+00:00' },
  { id: 10, job: 'ask', trigger: 'owner', status: 'done', root_id: 10, display_input: '在吗', answer: '在。', started_at: '2026-11-11T09:00:00+00:00' },
  { id: 20, job: 'ask', trigger: 'owner', status: 'done', root_id: 20, display_input: '另一席', answer: '好', started_at: '2026-11-13T09:00:00+00:00' },
]);
assert.deepEqual(groups.map((g) => g.rootId), [20, 10]);               // 新在前
assert.equal(groups[1].title, '在吗');
assert.equal(groups[1].turns.length, 2);

// 她交回字面的「(empty)」等于没有回复（2026-11-12 真出现过，页面上照着显示了这几个字符）
for (const blank of ['(empty)', '（empty）', ' (Empty) ']) {
  const shown = finalText({ status: 'done', answer: blank });
  assert.equal(shown.tone, 'empty', blank);
  assert.ok(!/empty/i.test(shown.text), shown.text);
}
assert.equal(finalText({ status: 'done', answer: '这首歌里有一句 (empty) 我很喜欢' }).tone, 'ok');   // 正文里提到不算

// 等回复时说已经等了多久
assert.equal(waitedWords(3000), '');
assert.equal(waitedWords(28000), '已经 28 秒');
assert.equal(waitedWords(208000), '已经 3 分 28 秒');

// 气泡开着时退掉的只能是真被「气泡 + 输入栏」压到的东西。
// 起因（2026-11-13）：第一版只看「下沿够不够得到气泡顶」，音乐界面里输入栏下面的播放器、没被压到的歌词整块被藏掉。
const rect = (top, bottom, left = 60, right = 540) => ({ top, bottom, left, right, height: bottom - top, width: right - left });
const block = (name, r, children = []) => ({ name, children, getBoundingClientRect: () => r });
const pressBox = { top: 375, bottom: 553, left: 42, right: 570 };           // 气泡 385–490，输入栏到 553
const lyricRows = [block('row-above', rect(300, 330)), block('row-hit', rect(380, 410)), block('row-below', rect(600, 630))];
const musicStage = block('stage', rect(0, 741, 0, 1224), [
  block('lyrics', rect(280, 640), lyricRows),          // 自己会滚动的一栏：往里找
  block('player', rect(580, 710)),                     // 在输入栏下面：不算被压到
  block('side', rect(380, 480, 700, 1100)),            // 在气泡右边：不算
]);
const pressed = blocksUnder(musicStage, pressBox, { stageHeight: 741, scrolls: (n) => n.name === 'lyrics' }).map((n) => n.name);
assert.deepEqual(pressed, ['row-hit'], pressed.join(','));
const deskStage = block('stage', rect(0, 741, 0, 1224), [
  block('column', rect(80, 720), [block('hero', rect(150, 365)), block('cards', rect(420, 560)), block('foot', rect(680, 705))]),
]);
assert.deepEqual(blocksUnder(deskStage, { top: 586, bottom: 723, left: 42, right: 570 }, { stageHeight: 741 }).map((n) => n.name), ['foot']);
assert.deepEqual(blocksUnder(deskStage, { top: 540, bottom: 723, left: 42, right: 570 }, { stageHeight: 741 }).map((n) => n.name), ['cards', 'foot']);
// 听歌曲库：左栏导航包在一层不占位置的包装里（宽高 0）。压到的导航项也要退（2026-11-17，docs/ux-ledger.md U06）
const navItems = [block('nav-top', rect(100, 130, 38, 210)), block('nav-hit', rect(480, 510, 38, 210)), block('nav-hit2', rect(520, 550, 38, 210))];
const libStage = block('stage', rect(0, 741, 0, 1224), [
  block('side', rect(70, 651, 38, 210), [block('search', rect(83, 121, 38, 210)), block('contents-wrap', rect(0, 0, 0, 0), navItems)]),
]);
const libPressed = blocksUnder(libStage, { top: 468, bottom: 600, left: 42, right: 560 }, { stageHeight: 741 }).map((n) => n.name);
assert.deepEqual(libPressed, ['nav-hit', 'nav-hit2'], libPressed.join(','));
// 仅呼出说话栏（未展开回复气泡）：只算 .sp-omni-idle-hint + .sp-omni-bar 的矩形，压到的底块与左栏项要退，输入栏正下方的播放条不能误藏
const barOnlyDesk = blocksUnder(deskStage, { top: 696, bottom: 788, left: 18, right: 658 }, { stageHeight: 741 }).map((n) => n.name);
assert.deepEqual(barOnlyDesk, ['foot'], barOnlyDesk.join(','));
const libWithPlayer = block('stage', rect(0, 800, 0, 1280), [
  block('spm-root', rect(66, 782, 0, 1280), [
    block('spm-side', rect(66, 710, 20, 216), [
      block('contents', rect(0, 0, 0, 0), [
        block('nav-top', rect(120, 152, 20, 216)),
        block('nav-liked', rect(605, 637, 20, 216)),
      ]),
    ]),
    block('spm-main', rect(66, 710, 228, 960), [
      block('spm-page', rect(66, 710, 228, 960), [
        block('head', rect(80, 130, 248, 940)),
        block('recent-shelf', rect(615, 760, 248, 940)),
      ]),
    ]),
    block('sp-vinyl-pod', rect(722, 782, 20, 1260)),
  ]),
]);
const libBarOnly = blocksUnder(libWithPlayer, { top: 600, bottom: 706, left: 18, right: 658 }, {
  stageHeight: 800,
  scrolls: (n) => n.name === 'spm-side' || n.name === 'spm-page',
}).map((n) => n.name);
assert.deepEqual(libBarOnly, ['nav-liked', 'recent-shelf'], libBarOnly.join(','));

// 2026-12-01 回归：横向多列分栏（如经济页 sp-obs-split）、超深层纵向大容器（如复盘时间线）、
// 边缘轻擦的大图表卡、大部分露在气泡外的 MV 画面与多行部分重叠列表，绝不可被整块标成 is-under-bubble 不让渲染
const econStage = block('stage', rect(0, 900, 0, 1440), [
  block('sp-obs-split', rect(298, 666, 56, 1384), [
    block('econ-left-chart', rect(298, 666, 56, 700)),      // 仅底沿擦过气泡 14px，高 368px
    block('econ-right-panel', rect(298, 666, 720, 1384)),   // 在气泡右侧，完全不重叠
  ]),
]);
assert.deepEqual(blocksUnder(econStage, { top: 652, bottom: 888, left: 30, right: 670 }, { stageHeight: 900 }).map((n) => n.name), []);

const mvStage = block('stage', rect(0, 900, 0, 1440), [
  block('spm-mv-frame', rect(253, 699, 323, 1117)),         // 794×446 MV 画幅，大部分在气泡上方与右侧
]);
assert.deepEqual(blocksUnder(mvStage, { top: 652, bottom: 888, left: 30, right: 670 }, { stageHeight: 900 }).map((n) => n.name), []);

const mailAcctStage = block('stage', rect(0, 900, 0, 1440), [
  block('sp-mail-acct-list', rect(503, 813, 58, 247), [
    block('acct-1', rect(503, 560, 58, 247)),
    block('acct-2', rect(560, 617, 58, 247)),
    block('acct-3', rect(617, 674, 58, 247)),
    block('acct-4', rect(674, 731, 58, 247)),
    block('acct-5', rect(731, 813, 58, 247)),
  ]),
]);
assert.deepEqual(
  blocksUnder(mailAcctStage, { top: 652, bottom: 888, left: 30, right: 670 }, { stageHeight: 900 }).map((n) => n.name),
  ['acct-3', 'acct-4', 'acct-5'],
);

// 深度 > 6 的高容器（如 994px 高复盘时间线）也要往下钻，只退底部真被压住的条目
let deepTimeline = block('timeline', rect(822, 1816, 56, 856), [
  block('entry-top', rect(822, 860, 56, 856)),
  block('entry-below', rect(920, 1020, 56, 856)),
]);
for (let d = 0; d < 7; d += 1) deepTimeline = block(`wrap-${d}`, rect(66, 1816, 0, 1440), [deepTimeline]);
assert.deepEqual(
  blocksUnder(block('stage', rect(0, 900, 0, 1440), [deepTimeline]), { top: 652, bottom: 888, left: 30, right: 670 }, { stageHeight: 900 }).map((n) => n.name),
  ['entry-top'],
);

// ---- 分支（2026-11-14）：改某一句另开的分支 ----
const { visiblePath } = await import('../hakoniwa/static/space/converse-core.js');
const T = (id, parentId, said = `s${id}`) => ({ id, parentId, said });
const linear = [T(1, null), T(2, 1), T(3, 2)];
assert.deepEqual(visiblePath(linear, { rootId: 1 }).turns.map((t) => t.id), [1, 2, 3]);
assert.equal(visiblePath(linear, { rootId: 1 }).leafId, 3);
assert.equal(linear[1].branch, null);                                     // 一条线上没有分支标记
// 改第 2 句：新轮 4 也接在 1 后面，是 2 的兄弟；默认走最新的，原来的 2、3 收起
const forked = [T(1, null), T(2, 1), T(3, 2), T(4, 1)];
let vp = visiblePath(forked, { rootId: 1 });
assert.deepEqual(vp.turns.map((t) => t.id), [1, 4]);
assert.equal(vp.leafId, 4);
assert.deepEqual(vp.turns[1].branch, { index: 2, total: 2, ids: [2, 4], parent: 1 });
// 选回第一条分支：路径回到 1 → 2 → 3，末端是 3
vp = visiblePath(forked, { rootId: 1, picks: new Map([[1, 2]]) });
assert.deepEqual(vp.turns.map((t) => t.id), [1, 2, 3]);
assert.equal(vp.leafId, 3);
assert.deepEqual(vp.turns[1].branch, { index: 1, total: 2, ids: [2, 4], parent: 1 });
// 分支里再分支：以孩子的父亲为单位各自记选择
const deep = [T(1, null), T(2, 1), T(3, 2), T(4, 2), T(5, 1)];
assert.deepEqual(visiblePath(deep, { rootId: 1, picks: new Map([[1, 2]]) }).turns.map((t) => t.id), [1, 2, 4]);
// 父轮不在这段里（记录被截断）：接在前一轮后面，不消失
assert.deepEqual(visiblePath([T(1, null), T(5, 99), T(6, 5)], { rootId: 1 }).turns.map((t) => t.id), [1, 5, 6]);
// 还没落库的本地轮（没有 id）排在最后，接在它声明的父亲后面
const pendingLocal = [T(1, null), T(2, 1), { id: null, parentId: 2, at: 'now', local: true, said: '新' }];
vp = visiblePath(pendingLocal, { rootId: 1 });
assert.equal(vp.turns.length, 3);
assert.equal(vp.leafId, 2);
// 改名：自定义标题优先，没有就取第一句
const titled = ownerThreads([{ id: 30, job: 'ask', trigger: 'owner', status: 'done', root_id: 30, display_input: '第一句话', answer: '好', started_at: '2026-11-13T09:00:00+00:00' }], { titles: { 30: '下周安排' } });
assert.equal(titled[0].title, '下周安排');
assert.equal(titled[0].customTitle, true);
assert.equal(titled[0].archived, false);
assert.equal(ownerThreads([{ id: 30, job: 'ask', trigger: 'owner', status: 'done', root_id: 30, display_input: '第一句话', answer: '好' }])[0].title, '第一句话');
assert.equal(shortThreadTitle('我希望esc键可以关掉这个浮层'), '我希望esc键可以关');
assert.equal(shortThreadTitle('看看我 10月25日的账本流水对不对'), '看看我');
assert.ok([...shortThreadTitle('这首歌叫什么名字来着我忘了')].length <= 10);
const archived = ownerThreads([{ id: 30, job: 'ask', trigger: 'owner', status: 'done', root_id: 30, display_input: '旧话', answer: '好' }], { archived: ['30'] });
assert.equal(archived[0].archived, true);
assert.equal(ownerTurns([{ id: 31, job: 'ask', trigger: 'owner', status: 'done', root_id: 30, thread_id: 30, display_input: 'x', answer: 'y' }])[0].parentId, 30);

console.log('ok');

assert.equal(liveText({live:{phase:'responding',partial_text:'流水没记错'}}), '流水没记错');
assert.equal(liveText({live:{phase:'tool',partial_text:'过时过程'}}), '正在查证…');
assert.equal(finalText({status:'done',answer:'合计显示错了，流水没错。'}).text, '合计显示错了，流水没错。');
