// 顶栏和浮层的时间跟这件事自己何时到来，不跟这次取数的 sampled_at。
// 来信 6 小时前到、列表刚才才刷新：不能写成「刚刚」，要按来信时间写成「小时前」或「今早」。
import assert from 'node:assert/strict';
import { buildDecideQueue, decideChromeText } from '../hakoniwa/static/space/decide-sheet.js';

const now = new Date('2026-11-24T03:10:00.000Z');
const received = new Date(now.getTime() - 6 * 60 * 60 * 1000).toISOString();
const sampled = now.toISOString();

const data = {
  sampled_at: sampled,
  mail_todo: [{
    id: 'ccb-bill',
    ids: ['ccb-bill'],
    domain: 'cc.cmbchina.com',
    action: '中国建设银行信用卡电子账单',
    summary: '本期账单已出',
    in_days: 18,
    count: 1,
    received_at: received,
  }],
};
const queue = buildDecideQueue(data, [], { now });
assert.equal(queue.length, 1);
assert.equal(queue[0].data.in_days, 18);
assert.equal(queue[0].data.received_at, received);

const { tip, kicker } = decideChromeText(queue, { now, sampledAt: sampled, sampled_at: sampled });
for (const text of [tip, kicker]) {
  assert.equal(text.includes('刚刚'), false, text);
  assert.match(text, /小时前|今早/, text);
}
assert.match(tip, /有 1 件等你定：中国建设银行信用卡电子账单/);
assert.match(kicker, /^1 件 · /);

// 过半分钟再刷新一次：取数时间变了，到来时间不变，仍然不是刚刚
const later = new Date(now.getTime() + 45 * 1000);
const refreshed = decideChromeText(queue, { now: later, sampledAt: later.toISOString() });
assert.equal(refreshed.tip.includes('刚刚'), false, refreshed.tip);
assert.equal(refreshed.kicker.includes('刚刚'), false, refreshed.kicker);
assert.match(refreshed.tip, /小时前|今早/);
assert.match(refreshed.kicker, /小时前|今早/);

// 提案也一样：出现在 6 小时前，不拿刚才的 sampled_at 当成刚刚
const proposal = buildDecideQueue({
  sampled_at: sampled,
  pending: [{
    id: 7, key: 'ask:old', kind: '叩问', title: '导师问周四下午能不能见面',
    options: [], action: { type: 'inquire' }, created_at: received,
  }],
}, [], { now });
const proposalCopy = decideChromeText(proposal, { now, sampledAt: sampled });
assert.equal(proposalCopy.tip.includes('刚刚'), false, proposalCopy.tip);
assert.match(proposalCopy.tip, /小时前|今早/);
assert.match(proposalCopy.kicker, /小时前|今早/);

// 真的刚出现的那一件，仍然可以说刚刚（到来时刻就是刚才，不是取数时刻碰巧是刚才）
const freshAt = now.toISOString();
const fresh = buildDecideQueue({
  pending: [{
    id: 8, key: 'ask:new', kind: '叩问', title: '刚到的一件',
    options: [], action: { type: 'inquire' }, created_at: freshAt,
  }],
}, [], { now });
const freshCopy = decideChromeText(fresh, { now, sampledAt: received });
assert.match(freshCopy.tip, /刚刚/);
assert.match(freshCopy.kicker, /刚刚/);

// 单条待定时标题为空不拼出多余冒号
const untitled = decideChromeText([{ data: { created_at: freshAt } }], { now });
assert.equal(untitled.tip.includes('：'), false, untitled.tip);
assert.match(untitled.tip, /^有 1 件等你定 · /);

console.log('decide arrival ok', tip, '|', kicker);
