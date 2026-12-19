import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';

const root = process.cwd();

// 1. Test lib.js api() error propagation for 504/409 uncertain_delivery vs 409 conflict vs 400 accepted=false
{
  const src = fs.readFileSync(path.join(root, 'hakoniwa/static/lib.js'), 'utf8');
  const m = src.match(/export async function api\([\s\S]*?\n\}\n/);
  assert.ok(m, 'lib.js api() found');
  let nextResp;
  const sandbox = {
    GATEWAY_STATUS: new Set([502, 503, 504]),
    GATEWAY_RETRY_MS: [],
    GATEWAY_WORDS: 'gateway',
    fetch: async () => nextResp,
    sleep: async () => {},
    console,
    URLSearchParams,
    Error,
    Set,
    Array,
    Boolean,
    Object,
  };
  const fnCode = m[0].replace(/^export\s+/, '') + '\n;api;';
  const apiFn = vm.runInNewContext(fnCode, sandbox);

  // Case A: 504 uncertain_delivery without accepted=false
  nextResp = {
    ok: false,
    status: 504,
    text: async () => JSON.stringify({ error: 'kettu_start_uncertain', uncertain_delivery: true, detail: '回执超时待核' }),
    json: async () => ({ error: 'kettu_start_uncertain', uncertain_delivery: true, detail: '回执超时待核' }),
  };
  await assert.rejects(
    () => apiFn('/api/t3/threads/start', { method: 'POST' }),
    (err) => err.status === 504 && err.uncertain === true && err.accepted === undefined,
  );

  // Case B: 409 idempotency_conflict with accepted=false -> err.conflict === true
  nextResp = {
    ok: false,
    status: 409,
    text: async () => JSON.stringify({ error: 'idempotency_conflict', conflict: true, accepted: false, detail: '同号异参' }),
    json: async () => ({ error: 'idempotency_conflict', conflict: true, accepted: false, detail: '同号异参' }),
  };
  await assert.rejects(
    () => apiFn('/api/t3/threads/start', { method: 'POST' }),
    (err) => err.status === 409 && err.conflict === true && err.accepted === false && err.uncertain === false,
  );

  // Verify both workshop start callers preserve draft.attempt on BOTH uncertain AND conflict
  for (const rel of ['hakoniwa/static/space/workshop-desk.js', 'hakoniwa/static/space/t3-workspace-view.js']) {
    const body = fs.readFileSync(path.join(root, rel), 'utf8');
    assert.match(body, /const rejected = err\?\.accepted === false && !err\?\.uncertain && !err\?\.conflict;/, rel);
  }
}

// 2. Execute real voice-call.js stop button + stopGeneration + follow against all B9 edge cases
{
  const voiceSrc = fs.readFileSync(path.join(root, 'hakoniwa/static/space/voice-call.js'), 'utf8');
  const transformed = voiceSrc
    .replace(/^import .*?;\s*$/m, '')
    .replace(/^await openThread[\s\S]*$/m, '')
    .concat('\n;globalThis.__exports = { state, stopGeneration, follow, reportStopResult };');
  const elements = new Map();
  const makeEl = () => {
    const listeners = new Map();
    return {
      textContent: '',
      value: '',
      disabled: false,
      checked: false,
      dataset: {},
      className: '',
      append() {},
      replaceChildren() {},
      setAttribute() {},
      querySelector() { return null; },
      scrollIntoView() {},
      addEventListener(type, fn) {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
      click() {
        for (const fn of listeners.get('click') || []) fn();
      },
    };
  };
  const getEl = (id) => {
    if (!elements.has(id)) elements.set(id, makeEl());
    return elements.get(id);
  };

  let stopResponse = { ok: true, status: 202, json: async () => ({ ok: true, stopped: false, status: 'stopping' }) };
  const fetchCalls = [];
  let sseEvents = [];
  const sandbox = {
    window: { speechSynthesis: { cancel() {}, speak() {}, getVoices: () => [], addEventListener() {} }, addEventListener() {} },
    document: { getElementById: getEl, body: { dataset: {} }, createElement: makeEl, addEventListener() {} },
    navigator: {},
    fetch: async (url, opts) => {
      fetchCalls.push({ url, opts });
      return stopResponse;
    },
    readSseResponse: async (_resp, onEvent) => {
      for (const [ev, data] of sseEvents) onEvent(ev, data);
    },
    setTimeout,
    clearTimeout,
    Option: class Option { constructor(t, v) { this.text = t; this.value = v; } },
    performance,
    Map,
    Error,
    console,
  };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(transformed, sandbox);
  const { state, stopGeneration, follow } = sandbox.__exports;
  const flush = () => new Promise((r) => setTimeout(r, 0));

  // Scenario 2a: stop clicked BEFORE state.assistant arrives -> 0 HTTP calls, MUST NOT claim confirmed
  fetchCalls.length = 0;
  state.thread = { id: 1 };
  state.assistant = null;
  state.sending = true;
  state.turnSettled = false;
  state.turnEpoch = 1;
  state.controller = { abort() {} };
  state.closed = false;
  state.stopRequested = false;
  getEl('stop').click();
  await flush();
  assert.equal(fetchCalls.length, 0, 'no HTTP stop before assistant id exists');
  assert.doesNotMatch(getEl('status').textContent, /已确认/, `must not claim confirmed with 0 calls: ${getEl('status').textContent}`);
  assert.match(getEl('status').textContent, /排队|拿到编号后/);

  // Scenario 2b: restored streaming session (state.controller === null, state.assistant === 55, state.sending === true)
  // Clicking stop MUST keep state.sending true long enough to POST /stop
  fetchCalls.length = 0;
  state.assistant = 55;
  state.sending = true;
  state.turnSettled = false;
  state.turnEpoch = 2;
  state.controller = null;
  state.stopRequested = false;
  stopResponse = { ok: true, status: 202, json: async () => ({ ok: true, stopped: false, status: 'stopping' }) };
  getEl('stop').click();
  await flush();
  assert.equal(fetchCalls.length, 1, 'restored streaming session must send POST /stop');
  assert.equal(fetchCalls[0].url, '/api/chat/messages/55/stop');
  assert.match(getEl('status').textContent, /等待后台安全停下/);

  // Scenario 2c: backend returns 200 { ok: true, stopped: false, status: 'done' } -> MUST NOT say waiting to stop
  fetchCalls.length = 0;
  state.assistant = 56;
  state.sending = true;
  state.turnSettled = false;
  state.turnEpoch = 3;
  state.controller = { abort() {} };
  state.stopRequested = false;
  stopResponse = { ok: true, status: 200, json: async () => ({ ok: true, stopped: false, status: 'done' }) };
  getEl('stop').click();
  await flush();
  assert.equal(fetchCalls.length, 1);
  assert.doesNotMatch(getEl('status').textContent, /等待后台安全停下/, `done must not say waiting: ${getEl('status').textContent}`);
  assert.match(getEl('status').textContent, /已完成/);

  // Scenario 2d: backend returns 200 { ok: true, stopped: false, status: 'failed' } -> MUST NOT say waiting to stop
  fetchCalls.length = 0;
  state.assistant = 57;
  state.sending = true;
  state.turnSettled = false;
  state.turnEpoch = 4;
  state.stopRequested = false;
  stopResponse = { ok: true, status: 200, json: async () => ({ ok: true, stopped: false, status: 'failed' }) };
  getEl('stop').click();
  await flush();
  assert.doesNotMatch(getEl('status').textContent, /等待后台安全停下/);
  assert.match(getEl('status').textContent, /已结束/);

  // Scenario 2e: stop returns 202 stopping, then SSE delivers real `done` -> MUST NOT fake "已停下"
  state.assistant = 42;
  state.sending = true;
  state.turnSettled = false;
  state.turnEpoch = 5;
  state.stopRequested = false;
  stopResponse = { ok: true, status: 202, json: async () => ({ ok: true, stopped: false, status: 'stopping' }) };
  const stopRes = await stopGeneration(5);
  assert.equal(stopRes.sent, true);
  assert.equal(stopRes.status, 'stopping');
  assert.equal(state.stopRequested, true);
  sseEvents = [['done', { message: { id: 42, role: 'assistant', status: 'done', parts: [{ type: 'text', text: '真实完成的回复' }] } }]];
  await follow({}, 0, 5);
  const statusText = getEl('status').textContent;
  assert.ok(!statusText.startsWith('已停下'), `must not fake stopped on done, got: ${statusText}`);
  assert.match(statusText, /已完成/);
  assert.equal(state.assistant, null, 'completed turn MUST clear active assistant id');
  assert.equal(state.turnSettled, true);

  // Scenario 2f: stop request throws -> stopRequested MUST reset to false immediately
  state.assistant = 43;
  state.sending = true;
  state.turnSettled = false;
  state.turnEpoch = 6;
  state.stopRequested = false;
  stopResponse = { ok: false, status: 502, json: async () => ({ error: 'cancel_failed', detail: '未送达' }) };
  await assert.rejects(() => stopGeneration(6), /未送达/);
  assert.equal(state.stopRequested, false);

  // Scenario 2g: SSE delivers genuine `stopped` -> shows stopped, AND a late HTTP 202 arriving AFTER SSE stopped
  // MUST NOT overwrite status with "等待后台安全停下"!
  let resolveLateStop;
  state.assistant = 44;
  state.sending = true;
  state.turnSettled = false;
  state.turnEpoch = 7;
  state.stopRequested = false;
  sandbox.fetch = async (url, opts) => {
    fetchCalls.push({ url, opts });
    return await new Promise((resolve) => { resolveLateStop = resolve; });
  };
  getEl('stop').click();
  sseEvents = [['done', { message: { id: 44, role: 'assistant', status: 'stopped', parts: [] } }]];
  await follow({}, 0, 7);
  assert.equal(getEl('status').textContent, '已停下，文字和已完成的操作保留');
  resolveLateStop({ ok: true, status: 202, json: async () => ({ ok: true, stopped: false, status: 'stopping' }) });
  await flush();
  await flush();
  assert.equal(getEl('status').textContent, '已停下，文字和已完成的操作保留', 'late 202 must not overwrite settled stopped status');

  // Scenario 2h (Finding #8): Turn 2 transcribing -> click stop MUST NOT POST /stop to Turn 1 AND MUST unlock controls!
  fetchCalls.length = 0;
  state.sending = false;
  state.transcribing = true;
  state.recording = false;
  getEl('stop').click();
  await flush();
  assert.equal(fetchCalls.length, 0, 'stopping during transcription must not POST /stop to previous turn');
  assert.equal(state.sending, false);
  assert.equal(state.transcribing, false);
  assert.equal(getEl('record').disabled, false);
  assert.equal(getEl('send').disabled, false);
  assert.equal(getEl('status').textContent, '朗读与采音已停');
}

// 3. Verify omni-converse.js & ask-store.ts distinguish status==='stopping' from done/failed in both stop & delayed stop-after-start
{
  const omniSrc = fs.readFileSync(path.join(root, 'hakoniwa/static/space/omni-converse.js'), 'utf8');
  assert.match(omniSrc, /function toastStopOutcome\(res\)/);
  assert.doesNotMatch(omniSrc, /res\?\.status === 'stopping' \|\| res\?\.stopped === false/);
  assert.match(omniSrc, /if \(cancelled\) \{\s*api\(`\/api\/chat\/messages\/\$\{id\}\/stop`, \{ method: 'POST', body: '\{\}' \}\)\s*\.then\(\(res\) => \{ if \(!disposed\) toastStopOutcome\(res\); \}\)/);

  const askSrc = fs.readFileSync(path.join(root, 'frontend/src/ask-store.ts'), 'utf8');
  assert.match(askSrc, /function reportStopOutcome\(res: any\)/);
  assert.doesNotMatch(askSrc, /res\?\.status === 'stopping' \|\| res\?\.stopped === false/);
  assert.match(askSrc, /if \(run\.stopWanted\) \{\s*run\.stopWanted = false;\s*void chatApi\.stop\(assistant\.id\)\s*\.then\(reportStopOutcome\)/);
}

console.log('test_p1_frontend_trust OK');
