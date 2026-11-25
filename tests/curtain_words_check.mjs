// 派活进度的说法只照事件说话（2026-11-12 回归：没有任何进度时界面自己补了一句「正在拉起编码环境」，
// 三件早就失败的派活一直显示「正在推进」）。node 直接跑：node tests/curtain_words_check.mjs
import assert from 'node:assert/strict';
import { describeCurtainEvent, initialCurtainState } from '../hakoniwa/static/views/curtain-words.js';

const now = Date.parse('2026-11-12T19:00:00+09:00');

// 刚派出、还没有任何进度：只说已派出，不说在做
const fresh = initialCurtainState({ created_at: '2026-11-12T18:50:00+09:00', exec: { state: 'queued' } }, now);
assert.equal(fresh.tone, 'waiting');
assert.ok(!/正在/.test(fresh.text), fresh.text);

// 派出九小时一条进度都没有：说没有回音，不说正在推进
const silent = initialCurtainState({ created_at: '2026-11-12T10:02:00+09:00', exec: { state: 'queued' } }, now);
assert.equal(silent.tone, 'silent');
assert.equal(silent.pill, '没有回音');
assert.ok(silent.text.includes('8 小时') && silent.text.includes('没在跑'), silent.text);

// 派活上记着失败：直接说第几次、失败在哪
const failedItem = initialCurtainState({ created_at: '2026-11-12T10:02:00+09:00',
  exec: { state: 'queued', run_failure: { reason: "程序门禁拦截：未知的 coder_hand 'gpt-pilot'", attempt: 10 } } }, now);
assert.equal(failedItem.tone, 'failed');
assert.ok(failedItem.text.startsWith('第 10 次没跑成：') && failedItem.text.includes('未知的 coder_hand'), failedItem.text);

// 失败事件没带原因也照实说
const bare = describeCurtainEvent({ step: 'failed', status: 'failed', detail: {} });
assert.equal(bare.pill, '没跑成');
assert.ok(bare.text.includes('没有留下原因'));

// 正常进度：谁在做、测试过没过
assert.equal(describeCurtainEvent({ step: 'coding', status: 'running', detail: { round: 2 } }, 'Grok Build').text, 'Grok Build 正在改代码（第 2 轮）。');
assert.ok(describeCurtainEvent({ step: 'test_gate', status: 'running', detail: { passed: 117, failed: 0 } }).text.includes('117 项通过'));
assert.ok(describeCurtainEvent({ step: 'test_gate', status: 'running', detail: { passed: 3, failed: 2 } }).text.includes('2 项没过'));

// 复查：通过的报是谁；没人接住的不报最后试过的那只手的名字
assert.equal(describeCurtainEvent({ step: 'review', status: 'running', detail: { reviewer: 'agy', verdict: 'pass' } }).text, 'Antigravity 复查通过。');
const nobody = describeCurtainEvent({ step: 'review', status: 'running', detail: { reviewer: 'cursor-agent(grok-4.7-xhigh)', verdict: 'unavailable' } });
assert.ok(nobody.text.includes('暂时没接上') && !nobody.text.includes('额度') && !/cursor/i.test(nobody.text), nobody.text);
const timedOut = describeCurtainEvent({ step: 'review', status: 'running', detail: { reviewer: 'agy', verdict: 'timeout' } });
assert.ok(timedOut.text.includes('超时') && !timedOut.text.includes('额度') && !/Antigravity|agy/i.test(timedOut.text), timedOut.text);
const quota = describeCurtainEvent({ step: 'review', status: 'running', detail: { reviewer: 'codex', verdict: 'quota_skipped' } });
assert.ok(quota.text.includes('额度用完') && !quota.text.includes('超时'), quota.text);

// 回归证明
assert.ok(describeCurtainEvent({ step: 'regression_proof', status: 'running', detail: { proof: 'not_proved' } }).text.includes('没查到改动'));

// 写完了但门禁没过
assert.equal(describeCurtainEvent({ step: 'completed', status: 'failed', detail: {} }).tone, 'failed');
assert.equal(describeCurtainEvent({ step: 'completed', status: 'ready', detail: {} }).tone, 'done');

console.log('curtain words: ok');

// 界面截图：拍了几张说几张；没拍成说为什么
assert.equal(describeCurtainEvent({ step: 'screenshots', status: 'running', detail: { shots: 4, note: '', page_errors: 0 } }).text, '拍了 4 张界面截图。');
const noShots = describeCurtainEvent({ step: 'screenshots', status: 'running', detail: { shots: 0, note: '没拍成：找不到 playwright-core', page_errors: 0 } });
assert.ok(noShots.text.includes('没拍成：找不到 playwright-core'), noShots.text);
assert.ok(describeCurtainEvent({ step: 'screenshots', status: 'running', detail: { shots: 2, page_errors: 1 } }).text.includes('多了 1 条报错'));
console.log('curtain words (screenshots): ok');
