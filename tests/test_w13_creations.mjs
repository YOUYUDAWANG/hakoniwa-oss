import assert from 'node:assert/strict';
import { extractTransferEcho } from '../hakoniwa/static/space/jp-clinic-panel.js';
import { mergeGoalChapters } from '../hakoniwa/static/space/goals-chapters.js';

// 1. 跨日迁移回声提取：优先取上次复述句，否则取原句，并附全新生活场景
const echo = extractTransferEcho([
  { goal_id: 2, on_date: '2026-12-06', note: '原句：别的目标' },
  { goal_id: 1, on_date: '2026-12-05', note: '【日语表达迁移】情境：婉拒聚餐\n原句：ちょっと忙しいです\n复述：今週バタバタしてて来週なら行けそう' },
], 1);
assert.ok(echo);
assert.equal(echo.date, '2026-12-05');
assert.ok(echo.phrase.includes('バタバタしてて'));
assert.ok(echo.nextSituation.includes('换个全新生活场景'));

// 2. 个人长期经历录：合并章节性质标签 + 摘抄共振 + 人生经历
const chapters = mergeGoalChapters(
  { id: 1, area: '学习', title: '日语口语' },
  [
    { goal_id: 1, on_date: '2026-12-06', note: '【转折点】发现通用句本身是安全垫，关键是会换挡' },
  ],
  [
    { on_date: '2026-11-20', kind: '学业', title: '第一次完整用日语讨论完论文' },
  ],
  [
    { on_date: '2026-10-15', tags: '学习,表达', source_ref: '读书笔记', text: '语言的分寸感在于留白与切近之间的距离。' },
  ],
);
assert.equal(chapters.length, 3);
assert.equal(chapters[0].kind, '转折点');
assert.equal(chapters[0].isMilestone, true);
assert.equal(chapters[2].kind, '摘抄共振');
assert.ok(chapters[2].text.includes('读书笔记'));

console.log('test_w13_creations OK');
