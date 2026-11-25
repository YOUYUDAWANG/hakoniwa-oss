// 计划阶段 2.6：气泡「整页」交接时，整页输入框上出「在看：…」（hakoniwa/static/space/ask-view.js 的 topicOf）。
// 台面、整页对话本身不算「别的页面」，不出标签；标题和应用同名只写一个。
import assert from 'node:assert/strict';
globalThis.document = { createElement: () => ({ append() {}, setAttribute() {}, addEventListener() {} }), querySelector: () => null };
const { topicOf } = await import('../hakoniwa/static/space/ask-view.js');
assert.equal(topicOf(null), null);
assert.equal(topicOf({ focus: { app_label: '当下台面', title: '当下台面' }, scope: { area: 'desk', object: '' } }), null, '台面不出标签');
assert.equal(topicOf({ focus: { app_label: '整页对话' }, scope: { area: 'talk', object: '' } }), null);
const cal = topicOf({ focus: { app_label: '日历', title: '日历' }, scope: { area: 'calendar', object: '' } });
assert.equal(cal.label, '日历');
assert.deepEqual(cal.scope, { area: 'calendar', object: '' });
assert.equal(topicOf({ focus: { app_label: '日历', title: '11-18' }, scope: { area: 'calendar', object: '2026-11-18' } }).label, '日历 11-18');
assert.equal(topicOf({ focus: { title: '歌曲A', subtitle: '歌手' }, scope: { area: 'music', object: 'a' } }).label, '歌曲A');
console.log('ask topic ok');
