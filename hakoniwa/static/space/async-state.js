/**
 * 极简原生 ES 异步状态与乐观更新原语（零外部依赖，~103 行）。
 *
 * 统一替代前端 8+ 核心视图中重复手写的 25 份过期取消 + 7 份分页游标 + 11 份乐观回滚状态机：
 * 1. createScopedFeed: 合并 seq 代号 + AbortController 中断 + scopeKey 归属 + 分页游标防环/去重/失败保旧/阻断自动重试
 * 2. createOptimisticPatch: 按字段组串行提交 + 推进真实 committed 基线 + 仅最新且未切对象才回滚
 */

export function createScopedFeed({ fetchPage, keyOf, preserveOnReset = false, onChange } = {}) {
  let seq = 0, ctrl = null, disposed = false;
  let s = {
    status: 'idle',
    key: null,
    data: null,
    items: [],
    cursor: null,
    hasMore: false,
    error: null,
    errorMore: null,
    repeated: false,
  };
  const seen = new Set();
  const ids = new Set();

  const emit = (patch) => {
    s = { ...s, ...patch };
    if (!disposed) onChange?.(s);
  };
  const abort = () => {
    try { ctrl?.abort(); } catch {}
    ctrl = null;
  };
  const start = (key) => {
    seq += 1;
    abort();
    const my = seq;
    const ac = typeof AbortController === 'function' ? new AbortController() : null;
    ctrl = ac;
    return {
      signal: ac?.signal,
      ok: () => !disposed && my === seq && s.key === key && !ac?.signal?.aborted,
    };
  };

  async function run(key, fn) {
    if (disposed) return { ok: false, stale: true };
    const keyChanged = key !== s.key;
    if (keyChanged) {
      seen.clear();
      ids.clear();
    }
    emit(keyChanged
      ? { status: 'loading', key, items: [], cursor: null, hasMore: false, error: null, errorMore: null, repeated: false }
      : { status: 'loading', key, error: null });
    const { signal, ok } = start(key);
    try {
      const data = await fn({ signal, isCurrent: ok, key });
      if (!ok()) return { ok: false, stale: true };
      ctrl = null;
      emit({ status: 'ready', data, error: null });
      return { ok: true, stale: false, data };
    } catch (error) {
      if (!ok()) return { ok: false, stale: true };
      ctrl = null;
      emit({ status: 'error', error });
      return { ok: false, stale: false, error };
    }
  }

  async function step(key, { reset = false, manual = false } = {}) {
    if (disposed || !fetchPage) return { ok: false, stale: true };
    if (!reset && (s.status === 'loading' || s.status === 'loadingMore' || !s.hasMore || ((s.error || s.errorMore) && !manual))) {
      return { ok: false, skipped: true };
    }
    const replaceItems = reset || s.status === 'error';
    const prevItems = s.items;
    if (reset) {
      seen.clear();
      ids.clear();
      emit({
        key,
        status: 'loading',
        items: preserveOnReset ? prevItems : [],
        cursor: null,
        hasMore: true,
        error: null,
        errorMore: null,
        repeated: false,
      });
    } else {
      emit({ status: replaceItems ? 'loading' : 'loadingMore', error: null, errorMore: null });
    }
    const cursor = reset ? null : s.cursor;
    const { signal, ok } = start(key);
    try {
      const res = (await fetchPage({ key, cursor, signal, isCurrent: ok })) || {};
      if (!ok()) return { ok: false, stale: true };
      ctrl = null;
      if (!replaceItems && cursor != null) {
        seen.add(String(cursor));
      }
      const added = [];
      for (const it of (res.items || [])) {
        const k = keyOf ? keyOf(it) : null;
        if (k != null) {
          if (ids.has(k)) continue;
          ids.add(k);
        }
        added.push(it);
      }
      const next = res.next ?? null;
      const repeated = next != null && (String(next) === String(cursor) || seen.has(String(next)));
      const hasMore = Boolean(next != null && !repeated && (res.hasMore !== undefined ? res.hasMore : added.length > 0));
      emit({
        status: 'ready',
        items: replaceItems ? added : [...s.items, ...added],
        cursor: hasMore ? next : null,
        hasMore,
        repeated,
        error: null,
        errorMore: null,
      });
      return { ok: true, stale: false, added };
    } catch (error) {
      if (!ok()) return { ok: false, stale: true };
      ctrl = null;
      emit(replaceItems ? { status: 'error', error } : { status: 'ready', errorMore: error });
      return { ok: false, stale: false, error };
    }
  }

  return {
    run,
    reset: (key) => step(key, { reset: true, manual: true }),
    more: (opts) => step(s.key, { reset: false, manual: Boolean(opts?.manual) }),
    cancel: () => {
      seq += 1;
      abort();
      emit({ status: 'idle', error: null, errorMore: null });
    },
    state: () => s,
    isCurrent: (key) => !disposed && s.key === key,
    dispose: () => {
      disposed = true;
      seq += 1;
      abort();
    },
  };
}

export function createOptimisticPatch({ read, apply, commit, ownerKey = () => null, onError } = {}) {
  const groups = new Map();
  let seq = 0;

  function mutate(group, patch, meta) {
    const owner = ownerKey();
    const prev = groups.get(group);
    const cur = read(group);
    // 同一 group 跨对象始终复用同一串行 tail；按 owner 独立记住真实 committed 基线，绝不把未提交的旧乐观脏值当成新基线
    const entry = prev || { seq: 0, committed: cur, optimistic: undefined, committedByOwner: new Map(), owner, tail: Promise.resolve() };
    if (!entry.committedByOwner.has(owner)) {
      const isDirtyFromPrev = Boolean(prev && prev.owner !== owner && Object.is(cur, prev.optimistic));
      entry.committedByOwner.set(owner, isDirtyFromPrev ? prev.committed : cur);
    }
    entry.owner = owner;
    entry.optimistic = patch;
    const my = ++seq;
    entry.seq = my;
    groups.set(group, entry);
    apply(group, patch, { optimistic: true, owner, meta });
    const run = entry.tail.then(async () => {
      try {
        const value = await commit(group, patch, { owner, meta });
        if (groups.get(group) === entry) {
          entry.committed = patch;
          entry.committedByOwner.set(owner, patch);
          if (entry.seq === my) groups.delete(group);
        }
        return { ok: true, stale: entry.seq !== my || ownerKey() !== owner, value };
      } catch (error) {
        const sameEntry = groups.get(group) === entry;
        const isLatest = sameEntry && entry.seq === my;
        const sameOwner = ownerKey() === owner;
        const rolledBack = isLatest && sameOwner;
        if (isLatest) {
          groups.delete(group);
          if (rolledBack) apply(group, entry.committedByOwner.get(owner), { rollback: true, owner, meta });
        }
        const stale = !isLatest || !sameOwner;
        onError?.(error, { group, patch, rolledBack, stale, owner, meta });
        return { ok: false, stale, rolledBack, error };
      }
    });
    entry.tail = run.then(() => {}, () => {});
    return run;
  }

  return {
    mutate,
    pending: (group) => (group == null ? groups.size > 0 : groups.has(group)),
    reset: (group) => (group == null ? groups.clear() : groups.delete(group)),
  };
}

/**
 * 轻量 SWR + Singleflight 只读查询缓存（统一归口至 async-state.js，避免另起重复缓存原语）。
 * 不变量：
 * 1. 同键并发读共享单次请求（singleflight），不重复打后端；
 * 2. invalidate(prefix) 递增代号，早于失效发起的在途响应绝不回写脏值；
 * 3. 失败或标记 unavailable 的结果永不入缓存，不掩盖真实错误。
 */
export function createQueryCache({ maxEntries = 48 } = {}) {
  const store = new Map();
  const inflight = new Map();
  let epoch = 0;

  const isCacheable = (val) => val != null && !(typeof val === 'object' && val.unavailable === true);
  const touch = (key, entry) => {
    store.delete(key);
    store.set(key, entry);
    while (store.size > maxEntries) store.delete(store.keys().next().value);
  };

  function fetchShared(key, fetcher) {
    if (inflight.has(key)) return inflight.get(key);
    const startEpoch = epoch;
    let raw;
    try { raw = fetcher(); }
    catch (err) { return Promise.reject(err); }
    const p = Promise.resolve(raw).then((val) => {
      if (inflight.get(key) === p) inflight.delete(key);
      if (epoch === startEpoch && isCacheable(val)) touch(key, { val, at: Date.now() });
      return val;
    }, (err) => {
      if (inflight.get(key) === p) inflight.delete(key);
      throw err;
    });
    inflight.set(key, p);
    return p;
  }

  async function query(key, fetcher, { ttlMs = 15000, staleMs = 0, force = false, onFresh = null } = {}) {
    const now = Date.now();
    const hit = !force ? store.get(key) : null;
    if (hit) {
      const age = now - hit.at;
      if (age <= ttlMs) {
        touch(key, hit);
        return hit.val;
      }
      if (staleMs > 0 && age <= ttlMs + staleMs) {
        touch(key, hit);
        const bgEpoch = epoch;
        void fetchShared(key, fetcher).then((fresh) => {
          if (epoch === bgEpoch && isCacheable(fresh)) onFresh?.(fresh);
        }).catch(() => {});
        return hit.val;
      }
    }
    return fetchShared(key, fetcher);
  }

  function invalidate(prefix = '') {
    epoch += 1;
    if (!prefix) {
      store.clear();
      inflight.clear();
      return;
    }
    for (const k of [...store.keys()]) if (k === prefix || k.startsWith(prefix)) store.delete(k);
    for (const k of [...inflight.keys()]) if (k === prefix || k.startsWith(prefix)) inflight.delete(k);
  }

  return {
    query,
    invalidate,
    peek: (key) => store.get(key)?.val ?? null,
    size: () => store.size,
  };
}
