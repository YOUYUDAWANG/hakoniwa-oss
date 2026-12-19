import assert from 'node:assert/strict';
import test from 'node:test';

function setupDom() {
  const listeners = new Map();
  const storage = new Map();
  const fakeStorage = {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: (k) => storage.delete(k),
  };
  globalThis.window = {
    addEventListener: (t, fn) => {
      if (!listeners.has(t)) listeners.set(t, new Set());
      listeners.get(t).add(fn);
    },
    removeEventListener: (t, fn) => listeners.get(t)?.delete(fn),
    dispatchEvent: () => true,
  };
  globalThis.document = {
    hidden: false,
    addEventListener: () => {},
    removeEventListener: () => {},
  };
  globalThis.localStorage = fakeStorage;
  globalThis.sessionStorage = fakeStorage;
  globalThis.CustomEvent = class { constructor(type, init = {}) { this.type = type; this.detail = init.detail; } };
}

test('connectMusicSession pauses heartbeat on 401 and resumes after kick', async () => {
  setupDom();
  const scheduled = [];
  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  globalThis.setTimeout = (fn, ms) => {
    const id = scheduled.length + 1;
    scheduled.push({ id, fn, ms, cleared: false });
    return id;
  };
  globalThis.clearTimeout = (id) => {
    const item = scheduled.find((x) => x.id === id);
    if (item) item.cleared = true;
  };
  try {
    const { connectMusicSession } = await import('../hakoniwa/static/views/music-session.js');
    let calls = 0;
    let shouldFail = true;
    const engine = { meta: () => ({ song: null, status: 'idle', revision: 1 }), snapshot: () => ({ song: null, status: 'idle', revision: 1, queue: [] }), invalidate: () => {} };
    const post = async () => {
      calls += 1;
      if (shouldFail) {
        const err = new Error('未登录');
        err.status = 401;
        throw err;
      }
      return { commands: [] };
    };
    const sess = connectMusicSession(engine, post, () => {});
    await new Promise((r) => origSetTimeout(r, 20));
    assert.equal(calls, 1, 'initial heartbeat should run once');
    assert.equal(scheduled.filter((x) => !x.cleared).length, 0, '401 must stop scheduling next heartbeat');

    shouldFail = false;
    sess.kick();
    await new Promise((r) => origSetTimeout(r, 20));
    assert.equal(calls, 2, 'kick should retry heartbeat after login');
    assert.equal(scheduled.filter((x) => !x.cleared).length, 1, 'successful heartbeat resumes schedule');
    sess.dispose();
  } finally {
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
  }
});
