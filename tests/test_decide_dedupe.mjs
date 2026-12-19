#!/usr/bin/env node
// 纯函数单测：等你定事项稳定身份键、被动/交互自动弹出分类、双存储合并与多标签防覆盖
import assert from 'node:assert/strict';
import {
  buildDecideQueue,
  createDecideArrivalPolicy,
  decideItemKeys,
  shouldAutoOpenDecideEntry,
  readDecideSeen,
  writeDecideSeen,
  filterUnseenDecideEntries,
  DECIDE_SEEN_KEY,
} from '../hakoniwa/static/space/decide-sheet.js';

function makeStore(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => { map.set(k, String(v)); },
    dump: () => Object.fromEntries(map.entries()),
  };
}

// 1. eBay 发货订单：同 order_ref 或同 thread_key 重复投递命中去重；不同 order_ref 的真新订单不被误吞
const diana = buildDecideQueue({
  mail_todo: [{
    id: '1a2444c8deb9b2f6',
    ids: ['1a2444c8deb9b2f6'],
    thread_key: '1a2444c8deb9b2f6',
    domain: 'ebay.com',
    kind: 'order',
    subject: 'You made the sale for LOL Riftbound Diana',
    order_ref: '11-15520-14960',
    due: '2026-12-12',
    in_days: 7,
  }],
})[0];

const dianaKeys = decideItemKeys(diana);
assert.ok(dianaKeys.includes('mail:id:1a2444c8deb9b2f6'));
assert.ok(dianaKeys.includes('mail:order:ebay.com:11-15520-14960'));
assert.ok(dianaKeys.includes('mail:thread:1a2444c8deb9b2f6'));
assert.equal(dianaKeys.some((k) => k.startsWith('mail:matter:')), false, '交易订单不得仅按 due 折叠不同订单');
assert.equal(shouldAutoOpenDecideEntry(diana), false, '后台邮件待办不得强弹全屏层');

const dianaResent = buildDecideQueue({
  mail_todo: [{
    id: '1a2444c8deb9b2f6-dup',
    ids: ['1a2444c8deb9b2f6-dup', '1a2444c8deb9b2f6'],
    thread_key: '1a2444c8deb9b2f6',
    domain: 'ebay.com',
    kind: 'order',
    subject: 'Reminder: Ship LOL Riftbound Diana',
    order_ref: '11-15520-14960',
    due: '2026-12-12',
    in_days: 7,
  }],
})[0];

const newEbayOrder = buildDecideQueue({
  mail_todo: [{
    id: '1a24999999999999',
    ids: ['1a24999999999999', '1a2444c8deb9b2f6'],
    thread_key: '1a24999999999999',
    domain: 'ebay.com',
    kind: 'order',
    subject: 'You made the sale for PTCG Pikachu',
    order_ref: '22-99999-88888',
    due: '2026-12-12',
    in_days: 7,
  }],
})[0];

const seen = new Set(dianaKeys);
assert.deepEqual(filterUnseenDecideEntries([diana], seen), [], '原事件再次刷新应被去重');
assert.deepEqual(filterUnseenDecideEntries([dianaResent], seen), [], '同 order_ref/thread 重投应被去重');
assert.equal(filterUnseenDecideEntries([newEbayOrder], seen).length, 1, '同域名同截止日的新订单必须保留为真新项');

// 2. 早稻田非交易手续邮件再送（新 id、新 thread、无 order_ref，但同 domain+due+核心主题）：命中 matter 键去重
const wasedaOrig = buildDecideQueue({
  mail_todo: [{
    id: 'waseda-1120',
    ids: ['waseda-1120'],
    thread_key: 'th-waseda-1',
    domain: 'example.com',
    kind: 'school',
    subject: '【重要】学位記氏名表記確認のお願い',
    order_ref: '',
    due: '2026-12-11',
  }],
})[0];
const wasedaResend = buildDecideQueue({
  mail_todo: [{
    id: 'waseda-1203',
    ids: ['waseda-1203'],
    thread_key: 'th-waseda-2',
    domain: 'example.com',
    kind: 'deadline',
    subject: '【再送】【締切間近】学位記氏名表記確認のお願い（再送）',
    order_ref: '',
    due: '2026-12-11',
  }],
})[0];
const wasedaSeen = new Set(decideItemKeys(wasedaOrig));
assert.deepEqual(filterUnseenDecideEntries([wasedaResend], wasedaSeen), [], '学校手续邮件换主题前缀再送应命中稳定 matter 键');

// 3. 组头不变但同组并入补同步旧单（ids 增长）：仍识别为真新项，不误吞
const groupWithBackfill = buildDecideQueue({
  mail_todo: [{
    id: '1a2444c8deb9b2f6',
    ids: ['1a2444c8deb9b2f6', '1a24000000000001'],
    thread_key: '1a2444c8deb9b2f6',
    domain: 'ebay.com',
    kind: 'order',
    subject: 'You made the sale for LOL Riftbound Diana',
    order_ref: '11-15520-14960',
    due: '2026-12-12',
    in_days: 7,
  }],
})[0];
assert.equal(filterUnseenDecideEntries([groupWithBackfill], seen).length, 1, '同组并入未见过旧单 ID 必须识别为新事项');
const seenWithBackfill = new Set([...seen, ...decideItemKeys(groupWithBackfill)]);
assert.deepEqual(filterUnseenDecideEntries([groupWithBackfill], seenWithBackfill), [], '补同步成员记看过后再刷新应静默');

// 4. 无 order_ref 交易类邮件：显式再送标命中去重，无再送标的同款第二笔真实新单不被误吞
const noRefOrig = buildDecideQueue({
  mail_todo: [{
    id: 'ebay-noref-1',
    ids: ['ebay-noref-1'],
    thread_key: 'ebay-noref-1',
    domain: 'ebay.com',
    kind: 'order',
    subject: 'You made the sale for LOL Riftbound Diana',
    order_ref: '',
    due: '2026-12-12',
  }],
})[0];
const noRefResend = buildDecideQueue({
  mail_todo: [{
    id: 'ebay-noref-1-rem',
    ids: ['ebay-noref-1-rem', 'ebay-noref-1'],
    thread_key: 'ebay-noref-1-rem',
    domain: 'ebay.com',
    kind: 'order',
    subject: 'Reminder: You made the sale for LOL Riftbound Diana',
    order_ref: '',
    due: '2026-12-12',
  }],
})[0];
const noRefSecondSale = buildDecideQueue({
  mail_todo: [{
    id: 'ebay-noref-2',
    ids: ['ebay-noref-2', 'ebay-noref-1'],
    thread_key: 'ebay-noref-2',
    domain: 'ebay.com',
    kind: 'order',
    subject: 'You made the sale for LOL Riftbound Diana',
    order_ref: '',
    due: '2026-12-12',
  }],
})[0];
const noRefSeen = new Set(decideItemKeys(noRefOrig));
assert.deepEqual(filterUnseenDecideEntries([noRefResend], noRefSeen), [], '无单号但带 Reminder 再送标应被去重');
assert.equal(filterUnseenDecideEntries([noRefSecondSale], noRefSeen).length, 1, '无单号且无再送标的第二笔真实新单不得误吞');

// 5. 交互类条目允许在刚开口后自动弹一次；被动类（mail/promise/portrait 及 renew:/charge-big:/纯提醒）不强弹
const mixed = buildDecideQueue({
  pending: [
    { id: 101, key: 'k1', kind: '整理', title: '提案', action: { type: 'apply' } },
    { id: 102, key: 'renew:icloud-2026-12-10', kind: '提醒', title: 'iCloud 续费', action: { type: 'confirm' } },
    { id: 103, key: 'charge-big:998', kind: '提醒', title: '大额扣费', action: { type: 'confirm' } },
    { id: 104, key: 'rem:plain', kind: '提醒', title: '纯提醒', action: { type: 'none' } },
  ],
  cards: [{ id: 202, kind: 'ask', state: 'open', title: '提问' }],
  drafts: [{ id: 303, subject: '草稿' }],
  promises: [{ id: 404, direction: '我答应的', what: '约定', in_days: 1 }],
  portrait: [{ id: 505, text: '画像' }],
}, [{ deliverableId: 606, title: '改动' }]);
const autoKinds = mixed.filter(shouldAutoOpenDecideEntry).map((e) => `${e.kind}:${e.id}`).sort();
const passiveKinds = mixed.filter((e) => !shouldAutoOpenDecideEntry(e)).map((e) => `${e.kind}:${e.id}`).sort();
assert.deepEqual(autoKinds, ['ask:c202', 'dev:w606', 'draft:d303', 'say:i101']);
assert.deepEqual(passiveKinds, ['portrait:u505', 'promise:p404', 'say:i102', 'say:i103', 'say:i104']);

// 6. 对话中寄存：切去别处清寄存、或超 90 秒过期后，下一次刷新不得在别页补弹全屏（P1-1 回归）
{
  let nowMs = 1_000_000;
  let conversing = true;
  let opens = 0;
  const toasts = [];
  const memSeen = new Set();
  let curQueue = [];
  const fakeDecide = {
    isInitialized: () => true,
    isOpen: () => false,
    queue: () => curQueue,
    unseenEntries: (q = curQueue) => filterUnseenDecideEntries(q, memSeen),
    acknowledge: (list = curQueue) => { for (const e of list) for (const k of decideItemKeys(e)) memSeen.add(k); },
    acknowledgeKeys: (keys) => { for (const k of keys || []) memSeen.add(k); },
    open: () => { opens += 1; },
  };
  const policy = createDecideArrivalPolicy({
    decide: fakeDecide,
    askedRecently: () => true,
    isConversing: () => conversing,
    onToast: (m) => toasts.push(m),
    pendingMs: 90_000,
    now: () => nowMs,
  });
  policy.handleChange({ ok: true }); // 首轮空基线
  // 6a. 对话中来提案 #901 -> 寄存；切去听歌清寄存 -> 下一次刷新不得弹全屏
  curQueue = buildDecideQueue({ pending: [{ id: 901, key: 'k901', kind: '整理', title: 'A', action: { type: 'apply' } }] });
  policy.handleChange({ ok: true });
  assert.equal(policy.hasPending(), true);
  assert.equal(opens, 0);
  conversing = false;
  policy.clearPending();
  policy.handleChange({ ok: true });
  assert.equal(opens, 0, '清寄存后下一次刷新不得在其他页弹全屏');
  assert.deepEqual(toasts, []);

  // 6b. 对话中来提案 #902 -> 寄存；超过 90 秒过期 -> flush 与下一次刷新均不得弹全屏
  conversing = true;
  curQueue = buildDecideQueue({ pending: [
    { id: 901, key: 'k901', kind: '整理', title: 'A', action: { type: 'apply' } },
    { id: 902, key: 'k902', kind: '整理', title: 'B', action: { type: 'apply' } },
  ] });
  policy.handleChange({ ok: true });
  assert.equal(policy.hasPending(), true);
  nowMs += 95_000;
  conversing = false;
  policy.flushPending();
  assert.equal(opens, 0, '超时寄存不得弹出');
  policy.handleChange({ ok: true });
  assert.equal(opens, 0, '超时寄存被放弃后下一次刷新不得补弹全屏');
}

// 7. 多标签/双存储合并写入、损坏 JSON 容错与 200 条容量上限淘汰
const localS = makeStore({ [DECIDE_SEEN_KEY]: JSON.stringify(['say:1', 'mail:id:old']) });
const sessS = makeStore({ [DECIDE_SEEN_KEY]: JSON.stringify(['say:2']) });
const before = readDecideSeen([localS, sessS]);
assert.equal(before.has('say:1') && before.has('say:2') && before.has('mail:id:old'), true);
writeDecideSeen(['say:3'], [localS, sessS]);
const after = readDecideSeen([localS, sessS]);
assert.equal(after.has('say:1') && after.has('say:2') && after.has('say:3') && after.has('mail:id:old'), true);

const brokenS = makeStore({ [DECIDE_SEEN_KEY]: '{not-json' });
assert.equal(readDecideSeen([brokenS]).size, 0);
assert.equal(readDecideSeen([brokenS, localS]).has('say:3'), true, '一边损坏一边正常时应合并健康存储');

const capS = makeStore();
const bulk = Array.from({ length: 205 }, (_, i) => `say:${i + 1}`);
writeDecideSeen(bulk, [capS]);
const capped = readDecideSeen([capS]);
assert.equal(capped.size, 200, '已看过集合应上限裁剪为 200 条');
assert.equal(capped.has('say:1'), false);
assert.equal(capped.has('say:205'), true);

// 8. ジモティー不同帖子共享同一 Gmail thread_id：同帖按 order_ref 去重，不同帖不被泛用 thread_key 误吞
const jmtyPostA = buildDecideQueue({
  mail_todo: [{
    id: '1a273947b266b390',
    ids: ['1a273947b266b390'],
    thread_key: '1a26c40947449588',
    domain: 'jmty.jp',
    kind: 'personal',
    subject: '【ジモティー】新着メッセージが届きました',
    order_ref: 'jmty:post:aaaaaaaaaaaaaaaa',
    due: null,
  }],
})[0];
const jmtyPostAResend = buildDecideQueue({
  mail_todo: [{
    id: '1a273947b266b399',
    ids: ['1a273947b266b399'],
    thread_key: '1a26c40947449588',
    domain: 'jmty.jp',
    kind: 'personal',
    subject: '【ジモティー】新着メッセージが届きました',
    order_ref: 'jmty:post:aaaaaaaaaaaaaaaa',
    due: null,
  }],
})[0];
const jmtyPostB = buildDecideQueue({
  mail_todo: [{
    id: '1a272bf0fff1f4a5',
    ids: ['1a272bf0fff1f4a5'],
    thread_key: '1a26c40947449588',
    domain: 'jmty.jp',
    kind: 'personal',
    subject: '【ジモティー】新着メッセージが届きました',
    order_ref: 'jmty:post:bbbbbbbbbbbbbbbb',
    due: null,
  }],
})[0];
const jmtySeenA = new Set(decideItemKeys(jmtyPostA));
assert.equal(jmtySeenA.has('mail:thread:1a26c40947449588'), false, 'ジモティー带帖子键时不得写入泛用 Gmail thread 键');
assert.deepEqual(filterUnseenDecideEntries([jmtyPostAResend], jmtySeenA), [], '同一ジモティー帖子重投必须去重');
assert.equal(filterUnseenDecideEntries([jmtyPostB], jmtySeenA).length, 1, '同 Gmail thread 下的不同ジモティー帖子不得被误吞');

console.log('OK test_decide_dedupe');
