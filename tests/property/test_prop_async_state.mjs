/**
 * 前端架构减法原语（async-state.js）10 条形式化不变量随机状态机测试。
 * 以确定性种子驱动 400 轮乱序异步 resolve/reject、切 key、自动/手动翻页、游标环、dispose 与并发乐观更新。
 */

import assert from 'node:assert/strict';
import { createScopedFeed, createOptimisticPatch, createQueryCache } from '../../hakoniwa/static/space/async-state.js';

function makeRng(seed) {
  let a = seed >>> 0;
  return () => {
    a |= 0;
    a = (a + 0x6D2B79F5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// ---------- 1. createScopedFeed 随机乱序状态机（不变量 1~6） ----------
async function testScopedFeedStateMachine() {
  const rng = makeRng(20261206);
  for (let trial = 0; trial < 200; trial += 1) {
    const inflight = [];
    let changeAfterDispose = 0;
    let disposed = false;

    const feed = createScopedFeed({
      keyOf: (it) => it.id,
      fetchPage: ({ key, cursor, signal }) => new Promise((resolve, reject) => {
        inflight.push({ key, cursor, signal, resolve, reject, settled: false });
      }),
      onChange: () => {
        if (disposed) changeAfterDispose += 1;
      },
    });

    const keys = ['board-A', 'board-B', 'board-C'];
    for (let step = 0; step < 25; step += 1) {
      const act = Math.floor(rng() * 7);
      if (act === 0) {
        // 切换 key reset，验证前一个在途请求被同步 abort
        const prevOpen = inflight.filter((r) => !r.settled);
        const k = keys[Math.floor(rng() * keys.length)];
        feed.reset(k);
        for (const r of prevOpen) {
          assert.equal(r.signal.aborted, true, 'reset 未同步中止上一在途请求');
        }
      } else if (act === 1 || act === 2) {
        const manual = act === 2;
        const stBefore = feed.state();
        const lenBefore = inflight.length;
        const p = feed.more({ manual });
        if (!manual && stBefore.errorMore) {
          // 不变量 4：失败态下自动翻页必是纯 no-op
          const out = await p;
          assert.equal(out.skipped, true);
          assert.equal(inflight.length, lenBefore, '失败态自动翻页竟发起了请求');
        }
      } else if (act === 3 || act === 4) {
        // 随机挑一个在途请求（可能是已过期的！）乱序 resolve 或 reject
        const pending = inflight.filter((r) => !r.settled);
        if (pending.length > 0) {
          const idx = Math.floor(rng() * pending.length);
          const req = pending[idx];
          req.settled = true;
          const stBefore = feed.state();
          const isStale = req.signal.aborted;
          if (act === 3) {
            const pageNum = req.cursor ? Number(String(req.cursor).replace('p', '')) : 0;
            // 偶尔注入游标环与重复 ID
            const loopBack = rng() < 0.2;
            const next = loopBack ? (req.cursor ?? 'p0') : (pageNum < 3 ? `p${pageNum + 1}` : null);
            const items = [
              { id: `${req.key}-${pageNum}-a`, owner: req.key },
              { id: `${req.key}-0-a`, owner: req.key }, // 故意注入重复 ID
              { id: `${req.key}-${pageNum}-b`, owner: req.key },
            ];
            req.resolve({ items, next });
          } else {
            req.reject(new Error('network fail'));
          }
          await Promise.resolve();
          await Promise.resolve();
          const stAfter = feed.state();
          if (isStale) {
            // 不变量 1：过期响应零污染
            assert.deepEqual(stAfter, stBefore, '过期响应污染了当前状态');
          } else if (act === 4 && req.cursor != null) {
            // 不变量 3：翻页失败保留旧列表且游标不丢失
            assert.deepEqual(stAfter.items, stBefore.items, '翻页失败清空了已加载列表');
            assert.equal(stAfter.cursor, req.cursor, '翻页失败弄丢了重试游标');
            assert.equal(stAfter.hasMore, true);
            assert.ok(stAfter.errorMore);
          }
        }
      } else if (act === 5) {
        feed.cancel();
      } else {
        // 不变量 2 & 5：归属键强一致 + ID 零重复
        const st = feed.state();
        if (st.status === 'ready') {
          const seenIds = new Set();
          for (const it of st.items) {
            assert.equal(it.owner, st.key, `结果归属错乱: item.owner=${it.owner} != key=${st.key}`);
            assert.equal(seenIds.has(it.id), false, `出现重复项 id=${it.id}`);
            seenIds.add(it.id);
          }
          if (st.repeated) {
            assert.equal(st.hasMore, false, '游标成环但未终止 hasMore');
          }
        }
      }
    }
    disposed = true;
    feed.dispose();
    for (const r of inflight.filter((x) => !x.settled)) {
      r.settled = true;
      assert.equal(r.signal.aborted, true, 'dispose 未中止在途请求');
      r.resolve({ items: [{ id: 'ghost', owner: r.key }], next: 'p99' });
    }
    await Promise.resolve();
    assert.equal(changeAfterDispose, 0, 'dispose 后仍触发 onChange');
  }
}

// ---------- 2. createOptimisticPatch 随机并发乐观更新状态机（不变量 7~10） ----------
async function testOptimisticPatchStateMachine() {
  const rng = makeRng(20261207);
  for (let trial = 0; trial < 200; trial += 1) {
    let owner = 'item-1';
    const store = { a: 0, b: 0 };
    const serverReceived = { a: [], b: [] };
    const pendingCommits = [];

    const opt = createOptimisticPatch({
      ownerKey: () => owner,
      read: (g) => store[g],
      apply: (g, val) => { store[g] = val; },
      commit: (g, val) => new Promise((resolve, reject) => {
        serverReceived[g].push(val);
        pendingCommits.push({ g, val, resolve, reject, settled: false });
      }),
    });

    // 同组连点 v1 -> v2，验证串行与精确基线回滚
    const p1 = opt.mutate('a', 1);
    assert.equal(store.a, 1, '不变量 7：乐观写未同步可见');
    const p2 = opt.mutate('a', 2);
    assert.equal(store.a, 2);
    // 并发写独立组 b
    const pb = opt.mutate('b', 10);
    assert.equal(store.b, 10);

    await Promise.resolve();
    // 组 a 必须串行：此时服务端只收到 a=1，未收到 a=2；组 b 独立并行已收到 b=10
    assert.deepEqual(serverReceived.a, [1], '同组未串行提交');
    assert.deepEqual(serverReceived.b, [10], '不同组互相阻塞');

    const failFirst = rng() < 0.5;
    const failSecond = rng() < 0.5;
    const switchOwnerBeforeSecond = rng() < 0.3;

    // 结束 a=1 与 b=10
    const ca1 = pendingCommits.find((c) => c.g === 'a' && c.val === 1);
    const cb1 = pendingCommits.find((c) => c.g === 'b' && c.val === 10);
    if (failFirst) ca1.reject(new Error('fail a1'));
    else ca1.resolve('ok');
    cb1.resolve('ok');
    await p1;
    await pb;

    // a=1 无论成败，都不应回滚已显示的 a=2，也不应影响 b=10！
    assert.equal(store.a, 2, '早先请求结束误覆盖了更新的乐观值 a=2');
    assert.equal(store.b, 10, '组 a 影响到了独立组 b');

    // 此时 a=2 应已进入服务端
    await Promise.resolve();
    assert.deepEqual(serverReceived.a, [1, 2], '组 a 第二个提交未按序接力');
    const ca2 = pendingCommits.find((c) => c.g === 'a' && c.val === 2);
    if (switchOwnerBeforeSecond) owner = 'item-2';
    if (failSecond) ca2.reject(new Error('fail a2'));
    else ca2.resolve('ok');
    await p2;

    if (failSecond) {
      if (switchOwnerBeforeSecond) {
        // 不变量 10：切对象后绝不把旧对象基线回滚覆盖当前态
        assert.equal(store.a, 2, '切对象后错误回滚污染了新对象');
      } else {
        // 不变量 8：回滚到真实已提交基线（若 a1 成功则是 1，否则是 0）
        const expectedBase = failFirst ? 0 : 1;
        assert.equal(store.a, expectedBase, `未回滚到真实基线 ${expectedBase}，实际 ${store.a}`);
      }
      assert.equal(store.b, 10, '不变量 9：组 a 回滚冲掉了组 b 已提交值');
    } else {
      assert.equal(store.a, 2);
    }
  }
}

await testScopedFeedStateMachine();
console.log('PASS createScopedFeed 200-trial stateful property suite (invariants 1-6)');

// 回归不变量：不同筛选共享相同 item ID 时，切筛选 reset 首屏失败后再点 manual retry，绝不被旧筛选去重集吞掉！
async function testSharedIdsAcrossFilterResetFailureRetry() {
  let failOnce = true;
  const feed = createScopedFeed({
    keyOf: (it) => it.id,
    fetchPage: async ({ key }) => {
      if (key === 'played' && failOnce) {
        failOnce = false;
        throw new Error('transient 503');
      }
      return { items: [{ id: 'movie-0' }, { id: 'movie-1' }], next: null, hasMore: false };
    },
  });
  const r1 = await feed.reset('all');
  assert.equal(r1.ok, true);
  assert.equal(feed.state().items.length, 2);
  const r2 = await feed.reset('played');
  assert.equal(r2.ok, false);
  const r3 = await feed.more({ manual: true });
  assert.equal(r3.ok, true);
  assert.deepEqual(feed.state().items.map((x) => x.id), ['movie-0', 'movie-1']);
}
await testSharedIdsAcrossFilterResetFailureRetry();
console.log('PASS shared-ID filter reset failure + manual retry invariant');

// 回归不变量（Grok 4.7 Blocking #1）：首页 reset 失败后自动 more() 必须跳过；preserveOnReset 下手动重试必须替换而非拼接旧 key 列表，且不携带旧 key 的 seen/ids
async function testPage0ErrorBlocksAutoMoreAndReplacesPreservedItems() {
  let calls = 0;
  let failBOnce = true;
  const feed = createScopedFeed({
    preserveOnReset: true,
    keyOf: (it) => it.id,
    fetchPage: async ({ key, cursor }) => {
      calls += 1;
      if (key === 'a' && cursor == null) return { items: [{ id: 1, owner: 'a' }, { id: 2, owner: 'a' }], next: 'c1' };
      if (key === 'a' && cursor === 'c1') return { items: [{ id: 9, owner: 'a' }], next: 'c2' };
      if (key === 'b' && failBOnce) {
        failBOnce = false;
        throw new Error('page0 fail');
      }
      if (key === 'b' && cursor == null) return { items: [{ id: 1, owner: 'b' }, { id: 3, owner: 'b' }], next: 'c1' };
      if (key === 'b' && cursor === 'c1') return { items: [{ id: 4, owner: 'b' }], next: null, hasMore: false };
      return { items: [], next: null, hasMore: false };
    },
  });
  await feed.reset('a');
  await feed.more({ manual: true });
  const rFail = await feed.reset('b');
  assert.equal(rFail.ok, false);
  assert.equal(feed.state().status, 'error');
  const callsAfterFail = calls;

  // 自动 more() 必须跳过，绝不发起请求
  const autoRes = await feed.more();
  assert.equal(autoRes.ok, false);
  assert.equal(autoRes.skipped, true);
  assert.equal(calls, callsAfterFail);

  // 手动重试成功：必须替换旧 key 'a' 保留的 items，不被 'a' 的 ids(1) 或 seen('c1') 误伤
  const retryRes = await feed.more({ manual: true });
  assert.equal(retryRes.ok, true);
  assert.deepEqual(feed.state().items, [{ id: 1, owner: 'b' }, { id: 3, owner: 'b' }]);
  assert.equal(feed.state().repeated, false);
  assert.equal(feed.state().hasMore, true);

  // 继续翻页到 'c1' 也必须正常发出
  const nextRes = await feed.more({ manual: true });
  assert.equal(nextRes.ok, true);
  assert.deepEqual(feed.state().items.map((x) => `${x.owner}:${x.id}`), ['b:1', 'b:3', 'b:4']);
}
await testPage0ErrorBlocksAutoMoreAndReplacesPreservedItems();
console.log('PASS page-0 error auto-more guard + preserveOnReset replacement invariant');

// 回归不变量（Grok 4.7 Blocking #2）：run() 切换新 key 后必须清掉旧 key 的列表与翻页错误，不残留归属错乱
async function testRunSwitchKeyClearsStaleFeedState() {
  const feed = createScopedFeed({
    keyOf: (it) => it.id,
    fetchPage: async ({ cursor }) => {
      if (cursor == null) return { items: [{ id: 1, owner: 'a' }], next: 'c1' };
      throw new Error('page2 boom');
    },
  });
  await feed.reset('a');
  await feed.more({ manual: true });
  assert.ok(feed.state().errorMore);
  assert.equal(feed.state().items.length, 1);

  const out = await feed.run('b', async () => ({ detail: true }));
  assert.equal(out.ok, true);
  const st = feed.state();
  assert.equal(st.key, 'b');
  assert.deepEqual(st.data, { detail: true });
  assert.deepEqual(st.items, []);
  assert.equal(st.errorMore, null);
  assert.equal(st.cursor, null);
  assert.equal(st.hasMore, false);
}
await testRunSwitchKeyClearsStaleFeedState();
console.log('PASS run() key switch clears stale feed state invariant');

// 回归不变量（Grok 4.7 Blocking #3）：跨 owner 同 group 保持串行、不拿未提交脏值当回滚基线、跨 owner 失败标记 stale:true
async function testOptimisticCrossOwnerSerialAndCleanBaseline() {
  let owner = 'item-1';
  const store = { a: 0 };
  const inflight = [];
  const opt = createOptimisticPatch({
    ownerKey: () => owner,
    read: (g) => store[g],
    apply: (g, val) => { store[g] = val; },
    commit: (g, val, { owner: o }) => new Promise((resolve, reject) => {
      inflight.push({ g, val, owner: o, resolve, reject });
    }),
  });

  const p1 = opt.mutate('a', 1);
  owner = 'item-2';
  const p2 = opt.mutate('a', 5);
  await Promise.resolve();

  // 同 group 跨 owner 仍必须串行：此时只有 item-1:1 在途
  assert.equal(inflight.length, 1);
  assert.equal(inflight[0].owner, 'item-1');

  inflight[0].reject(new Error('fail-1'));
  const r1 = await p1;
  assert.equal(r1.ok, false);
  assert.equal(r1.stale, true);
  assert.equal(r1.rolledBack, false);

  await Promise.resolve();
  assert.equal(inflight.length, 2);
  assert.equal(inflight[1].owner, 'item-2');
  inflight[1].reject(new Error('fail-2'));
  const r2 = await p2;
  assert.equal(r2.ok, false);
  assert.equal(r2.stale, false);
  assert.equal(r2.rolledBack, true);
  // 绝不能停在未提交的脏值 1，必须回滚到真实 committed 基线 0
  assert.equal(store.a, 0);
  assert.equal(opt.pending('a'), false);
}
await testOptimisticCrossOwnerSerialAndCleanBaseline();
console.log('PASS cross-owner optimistic serial + clean baseline rollback invariant');

await testOptimisticPatchStateMachine();
console.log('PASS createOptimisticPatch 200-trial concurrent optimistic suite (invariants 7-10)');

// 回归不变量 11-14：createQueryCache singleflight 去重、失效代际防脏回写、错误/unavailable 永不入缓存、LRU 容量上限
async function testQueryCacheInvariants() {
  const cache = createQueryCache({ maxEntries: 3 });
  let calls = 0;
  let resolveFirst;
  const p1 = cache.query('k:1', () => {
    calls += 1;
    return new Promise((r) => { resolveFirst = r; });
  });
  const p2 = cache.query('k:1', () => {
    calls += 1;
    return Promise.resolve({ v: 'dup' });
  });
  assert.equal(calls, 1, '同键并发读必须 singleflight 合并为单次请求');
  resolveFirst({ v: 'fresh-1' });
  assert.deepEqual(await p1, { v: 'fresh-1' });
  assert.deepEqual(await p2, { v: 'fresh-1' });
  assert.deepEqual(cache.peek('k:1'), { v: 'fresh-1' });

  // 失效代际栅栏：在途旧请求晚于 invalidate 返回时绝不污染新缓存
  let resolveOld;
  const oldP = cache.query('k:race', () => new Promise((r) => { resolveOld = r; }));
  cache.invalidate('k:');
  const freshRes = await cache.query('k:race', async () => ({ v: 'after-invalidate' }));
  assert.deepEqual(freshRes, { v: 'after-invalidate' });
  resolveOld({ v: 'stale-before-invalidate' });
  await oldP;
  assert.deepEqual(cache.peek('k:race'), { v: 'after-invalidate' }, '失效前发起的在途响应绝不得覆写新缓存');

  // unavailable 与异常绝不入缓存
  const unavail = await cache.query('k:unavail', async () => ({ unavailable: true, items: [] }));
  assert.equal(unavail.unavailable, true);
  assert.equal(cache.peek('k:unavail'), null);
  await assert.rejects(() => cache.query('k:err', async () => { throw new Error('boom'); }));
  assert.equal(cache.peek('k:err'), null);

  // LRU 容量上限不变量
  cache.invalidate();
  for (let i = 0; i < 6; i += 1) {
    await cache.query(`lru:${i}`, async () => ({ i }));
  }
  assert.equal(cache.size(), 3);
  assert.equal(cache.peek('lru:0'), null);
  assert.deepEqual(cache.peek('lru:5'), { i: 5 });
}
await testQueryCacheInvariants();
console.log('PASS createQueryCache singleflight + invalidation fence + non-poisoning + LRU invariants (11-14)');
