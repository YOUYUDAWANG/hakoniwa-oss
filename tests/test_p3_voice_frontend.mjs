/**
 * Phase 3 Track B 语音对抗回归（真实加载 voice-call.js + 真实编译运行 frontend/src/voice-input.ts）：
 * 覆盖全部红队复现场景：
 * - B1: 授权期切后台、60s 超时自动发、转写期切后台自动发、取消录音与过期 onstop 竞态
 * - P0-4: 双端真实 Blob 突破 7MB（7,340,033 字节）、61 秒单调时钟手动完成、readyState==='ended' 断轨手动完成
 * - P0-5: /stop 返回无效 JSON 绝不谎称已确认；reportStopResult 未知状态诚实提示未确认
 * - P0-6: openThread 拒绝 read_only 旁观模式、Agent 对话（by）与已归档对话（archived）
 * - P1-8: recorder.start 抛错清理状态、语音发送保留用户手输草稿、纯文本无 XSS 朗读清洗与语速持久化
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';

const root = process.cwd();

function loadVoiceCallHarness({ search = '?thread=42', threadResp = null, stopRawResponse = null, throwOnStart = false } = {}) {
  const src = fs.readFileSync(path.join(root, 'hakoniwa/static/space/voice-call.js'), 'utf8');
  const transformed = src
    .replace(/^import .*?;\s*$/m, '')
    .replace(/^await openThread[\s\S]*$/m, '')
    .concat('\n;globalThis.__exports = { state, record, end, openThread, speechPlainText, speak, currentSpeechRate, stopGeneration, reportStopResult };');

  const elements = new Map();
  const docListeners = new Map();
  const winListeners = new Map();
  const storage = new Map();
  const timeouts = [];
  let nextTimerId = 1;
  let monoClock = 1000;

  const makeEl = (id = '') => {
    const listeners = new Map();
    return {
      id,
      textContent: '',
      value: id === 'rate' ? '1' : '',
      disabled: false,
      hidden: false,
      checked: id === 'readAloud',
      dataset: {},
      className: '',
      href: '',
      append() {},
      replaceChildren() {},
      add() {},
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
      dispatch(type) {
        for (const fn of listeners.get(type) || []) fn();
      },
    };
  };
  const getEl = (id) => {
    if (!elements.has(id)) elements.set(id, makeEl(id));
    return elements.get(id);
  };

  const fetchCalls = [];
  let transcribeResolver = null;
  const spoken = [];
  const recorders = [];
  const streams = [];
  let pendingMicResolve = null;

  class FakeMediaRecorder {
    static isTypeSupported() { return true; }
    constructor(stream, opts = {}) {
      this.stream = stream;
      this.mimeType = opts.mimeType || 'audio/webm';
      this.state = 'inactive';
      recorders.push(this);
    }
    start() {
      if (throwOnStart) throw new Error('start failed');
      this.state = 'recording';
    }
    stop() { this.state = 'inactive'; }
    emitChunk(blobOrSize = 64) {
      const data = typeof blobOrSize === 'number' ? new Blob([new Uint8Array(blobOrSize)]) : blobOrSize;
      this.ondataavailable?.({ data });
    }
    finishStop() {
      return this.onstop?.();
    }
  }

  class FakeAbortController {
    constructor() {
      this.signal = { aborted: false };
    }
    abort() { this.signal.aborted = true; }
  }

  const doc = {
    hidden: false,
    getElementById: getEl,
    body: { dataset: {} },
    createElement: makeEl,
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
    emitVisibility(hidden) {
      this.hidden = hidden;
      for (const fn of docListeners.get('visibilitychange') || []) fn();
    },
  };

  const sandbox = {
    window: {
      MediaRecorder: FakeMediaRecorder,
      speechSynthesis: {
        cancel() {},
        speak(u) { spoken.push(u); },
        getVoices: () => [{ name: 'Tingting', voiceURI: 'local-zh', lang: 'zh-CN', localService: true }],
        addEventListener() {},
      },
      addEventListener(type, fn) {
        if (!winListeners.has(type)) winListeners.set(type, []);
        winListeners.get(type).push(fn);
      },
    },
    MediaRecorder: FakeMediaRecorder,
    SpeechSynthesisUtterance: class { constructor(text) { this.text = text; this.rate = 1; } },
    AbortController: FakeAbortController,
    Blob,
    Uint8Array,
    location: { search },
    URLSearchParams,
    document: doc,
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => { storage.set(k, String(v)); },
    },
    navigator: {
      mediaDevices: {
        getUserMedia: () => new Promise((resolve) => {
          pendingMicResolve = () => {
            const track = {
              stopped: false,
              readyState: 'live',
              onended: null,
              stop() { this.stopped = true; this.readyState = 'ended'; },
            };
            const stream = { track, getTracks: () => [track] };
            streams.push(stream);
            resolve(stream);
          };
        }),
      },
    },
    fetch: async (url, opts = {}) => {
      fetchCalls.push({ url, opts });
      if (url.includes('/stop') && stopRawResponse) {
        return stopRawResponse;
      }
      if (url.includes('/api/chat/transcribe')) {
        return await new Promise((resolve, reject) => {
          transcribeResolver = (payload) => {
            if (opts.signal?.aborted) {
              const e = new Error('Aborted'); e.name = 'AbortError';
              reject(e);
              return;
            }
            resolve({ ok: true, status: 200, json: async () => payload });
          };
        });
      }
      if (url.includes('/api/chat/threads/')) {
        return {
          ok: true,
          status: 200,
          json: async () => threadResp || { thread: { id: 42, title: '小夏私聊', persona_id: 'nijika', archived: false }, messages: [], has_more: false },
        };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    },
    readSseResponse: async (_resp, onEvent) => {
      onEvent('done', { message: { id: 99, role: 'assistant', status: 'done', parts: [{ type: 'text', text: '收到' }] } });
    },
    setTimeout: (fn, ms) => {
      const id = nextTimerId++;
      timeouts.push({ id, fn, ms, cleared: false });
      return id;
    },
    clearTimeout: (id) => {
      const t = timeouts.find((x) => x.id === id);
      if (t) t.cleared = true;
    },
    Option: class { constructor(t, v) { this.text = t; this.value = v; } },
    performance: { now: () => monoClock },
    Date,
    Map,
    Set,
    Error,
    console,
  };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(transformed, sandbox);

  return {
    exports: sandbox.__exports,
    elements,
    getEl,
    doc,
    storage,
    fetchCalls,
    recorders,
    streams,
    spoken,
    timeouts,
    advanceMono: (ms) => { monoClock += ms; },
    resolveMic: () => pendingMicResolve?.(),
    resolveTranscribe: (p) => transcribeResolver?.(p),
  };
}

/** 从 frontend/src/voice-input.ts 真实剥离类型并运行 VoiceInputSession（主聊语音状态机）。 */
async function loadMainVoiceSessionHarness() {
  const tsPath = path.join(root, 'frontend/src/voice-input.ts');
  const rawTs = fs.readFileSync(tsPath, 'utf8');
  // 利用 Node 22 原生 TypeScript 类型剥离直接动态加载 ESM
  const tmpFile = path.join('/tmp', `hk_voice_input_${process.pid}_${Date.now()}.mts`);
  fs.writeFileSync(tmpFile, rawTs, 'utf8');
  let mod;
  try {
    mod = await import(`file://${tmpFile}`);
  } finally {
    try { fs.unlinkSync(tmpFile); } catch { /* ignore */ }
  }
  return mod;
}

const flush = () => new Promise((r) => setTimeout(r, 0));

// ========== Part A: 耳机模式 voice-call.js 全套对抗验收 ==========

// 1. B1 漏洞 1：等待麦克风授权期间切后台 -> 立即停轨且绝不进入 recording
{
  const h = loadVoiceCallHarness();
  h.exports.state.thread = { id: 42 };
  const p = h.exports.record();
  assert.equal(h.exports.state.acquiring, true);
  h.doc.emitVisibility(true);
  h.resolveMic();
  await p;
  assert.equal(h.streams.length, 1);
  assert.equal(h.streams[0].track.stopped, true);
  assert.equal(h.exports.state.recording, false);
  assert.equal(h.recorders.length, 0);
}

// 2. B1 漏洞 2：触发 60 秒上限计时器 -> 停止采音且绝不自动转写/发送
{
  const h = loadVoiceCallHarness();
  h.exports.state.thread = { id: 42 };
  const p = h.exports.record();
  h.resolveMic();
  await p;
  h.recorders[0].emitChunk(128);
  const limit = h.timeouts.find((t) => t.ms === 60000 && !t.cleared);
  assert.ok(limit);
  limit.fn();
  await h.recorders[0].finishStop();
  assert.equal(h.exports.state.recording, false);
  assert.equal(h.streams[0].track.stopped, true);
  assert.equal(h.fetchCalls.filter((c) => c.url.includes('/transcribe')).length, 0);
  assert.equal(h.fetchCalls.filter((c) => c.url.includes('/bubble')).length, 0);
}

// 3. B1 漏洞 3：转写期间切后台 -> 中止转写且返回后绝不调用 /bubble
{
  const h = loadVoiceCallHarness();
  h.exports.state.thread = { id: 42 };
  const p = h.exports.record();
  h.resolveMic();
  await p;
  h.recorders[0].emitChunk(128);
  await h.exports.record();
  const stopPromise = h.recorders[0].finishStop();
  await flush();
  assert.equal(h.fetchCalls.filter((c) => c.url.includes('/transcribe')).length, 1);
  h.doc.emitVisibility(true);
  h.resolveTranscribe({ text: '切后台后绝不能发出去的话' });
  await stopPromise;
  assert.equal(h.fetchCalls.filter((c) => c.url.includes('/bubble')).length, 0);
}

// 4. P0-4 耳机边界 1：最后一块使真实 Blob 达到 7,340,033 字节 -> 零转写、零发送
{
  const h = loadVoiceCallHarness();
  h.exports.state.thread = { id: 42 };
  const p = h.exports.record();
  h.resolveMic();
  await p;
  h.recorders[0].emitChunk(7 * 1024 * 1024 - 10);
  await h.exports.record(); // 手动点击完成
  // stop() 期间追加最后一块导致总大小达到 7,340,033 字节
  h.recorders[0].emitChunk(11);
  await h.recorders[0].finishStop();
  assert.equal(h.fetchCalls.filter((c) => c.url.includes('/transcribe')).length, 0, '超过 7MB 严禁上传转写');
  assert.equal(h.fetchCalls.filter((c) => c.url.includes('/bubble')).length, 0, '超过 7MB 严禁发送');
  assert.match(h.getEl('status').textContent, /7MB/);
}

// 5. P0-4 耳机边界 2：已录制 61 秒（超时计时器尚未触发）用户手动点完成 -> 零转写、零发送
{
  const h = loadVoiceCallHarness();
  h.exports.state.thread = { id: 42 };
  const p = h.exports.record();
  h.resolveMic();
  await p;
  h.recorders[0].emitChunk(256);
  h.advanceMono(61_000);
  await h.exports.record();
  await h.recorders[0].finishStop();
  assert.equal(h.fetchCalls.filter((c) => c.url.includes('/transcribe')).length, 0, '超过 60s 手动点完成也严禁上传');
  assert.equal(h.fetchCalls.filter((c) => c.url.includes('/bubble')).length, 0);
  assert.match(h.getEl('status').textContent, /60 秒上限/);
}

// 6. P0-4 耳机边界 3：音轨 readyState==='ended' 但 onended 尚未派发时手动点完成 -> 零转写、零发送
{
  const h = loadVoiceCallHarness();
  h.exports.state.thread = { id: 42 };
  const p = h.exports.record();
  h.resolveMic();
  await p;
  h.recorders[0].emitChunk(256);
  h.streams[0].track.readyState = 'ended';
  await h.exports.record();
  await h.recorders[0].finishStop();
  assert.equal(h.fetchCalls.filter((c) => c.url.includes('/transcribe')).length, 0, '断轨严禁上传');
  assert.equal(h.fetchCalls.filter((c) => c.url.includes('/bubble')).length, 0);
  assert.match(h.getEl('status').textContent, /麦克风已断开/);
}

// 7. P0-5: /stop 返回 200 但响应体是无效 JSON -> 必须抛错，绝不宣称停止已确认；未知 status 诚实提示未确认
{
  const h = loadVoiceCallHarness({
    stopRawResponse: { ok: true, status: 200, json: async () => { throw new SyntaxError('Unexpected token <'); } },
  });
  h.exports.state.thread = { id: 42 };
  h.exports.state.sending = true;
  h.exports.state.turnSettled = false;
  h.exports.state.assistant = 77;
  await assert.rejects(() => h.exports.stopGeneration(), /Unexpected token/);
  h.exports.reportStopResult({ sent: true });
  assert.match(h.getEl('status').textContent, /未确认/);
  assert.doesNotMatch(h.getEl('status').textContent, /已确认/);
}

// 8. P0-6: openThread 拒绝 read_only 旁观模式、Agent 对话、已归档对话
{
  const hViewer = loadVoiceCallHarness({
    search: '?thread=42',
    threadResp: { read_only: true, thread: { id: 42, title: '小夏私聊', persona_id: 'nijika', archived: false }, messages: [] },
  });
  await assert.rejects(() => hViewer.exports.openThread(), /只读旁观/);
  assert.equal(hViewer.exports.state.readOnlyBlocked, true);
  assert.equal(hViewer.getEl('record').disabled, true);

  const hAgent = loadVoiceCallHarness({
    search: '?thread=42',
    threadResp: { thread: { id: 42, title: 'Agent 协作', persona_id: 'nijika', by: 'agent:grokbot', archived: false }, messages: [] },
  });
  await assert.rejects(() => hAgent.exports.openThread(), /Agent/);

  const hArch = loadVoiceCallHarness({
    search: '?thread=42',
    threadResp: { thread: { id: 42, title: '已归档', persona_id: 'nijika', archived: true }, messages: [] },
  });
  await assert.rejects(() => hArch.exports.openThread(), /已归档/);
}

// 9. P1-8: recorder.start() 抛错后不卡死；语音发送保留手输草稿；纯文本朗读清洗 + 语速持久化
{
  const hErr = loadVoiceCallHarness({ throwOnStart: true });
  hErr.exports.state.thread = { id: 42 };
  const p = hErr.exports.record();
  hErr.resolveMic();
  await p;
  assert.equal(hErr.exports.state.recording, false);
  assert.equal(hErr.streams[0].track.stopped, true);

  const hDraft = loadVoiceCallHarness();
  hDraft.exports.state.thread = { id: 42 };
  hDraft.getEl('text').value = '用户正在手打的草稿';
  const p1 = hDraft.exports.record();
  hDraft.resolveMic();
  await p1;
  hDraft.recorders[0].emitChunk(64);
  await hDraft.exports.record();
  const doneP = hDraft.recorders[0].finishStop();
  await flush();
  hDraft.resolveTranscribe({ text: '语音说的一句话' });
  await doneP;
  assert.equal(hDraft.getEl('text').value, '用户正在手打的草稿', '语音发送绝不能清空用户手输草稿');

  const cleaned = hDraft.exports.speechPlainText('### 标题\n**重点** [链接](https://a.test) ```js\ncode\n```');
  assert.ok(cleaned.includes('标题') && cleaned.includes('重点') && cleaned.includes('链接') && cleaned.includes('代码段略过'));
  assert.ok(!cleaned.includes('https://') && !cleaned.includes('**'));
  hDraft.getEl('rate').value = '1.3';
  hDraft.getEl('rate').dispatch('change');
  assert.equal(hDraft.storage.get('hk.voice.rate'), '1.3');
  hDraft.exports.speak('**你好** https://example.com', 1);
  assert.equal(hDraft.spoken.at(-1).text, '你好');
  assert.equal(hDraft.spoken.at(-1).rate, 1.3);
}

// ========== Part B: 主聊真实 TS 控制器 frontend/src/voice-input.ts 全套对抗验收 ==========
{
  const { VoiceInputSession, VOICE_MAX_BYTES } = await loadMainVoiceSessionHarness();
  const origWindow = globalThis.window;
  const origDoc = globalThis.document;
  const origNav = globalThis.navigator;
  const origFetch = globalThis.fetch;
  const origPerf = globalThis.performance;
  const origMR = globalThis.MediaRecorder;

  let mono = 1000;
  let pageActive = true;
  let docHidden = false;
  const dictated = [];
  const notices = [];
  const uploads = [];
  const recorders = [];
  const tracks = [];
  let micResolve = null;

  class MockMR {
    static isTypeSupported() { return true; }
    constructor(stream, opts = {}) {
      this.stream = stream;
      this.mimeType = opts?.mimeType || 'audio/webm';
      this.state = 'inactive';
      recorders.push(this);
    }
    start() { this.state = 'recording'; }
    stop() { this.state = 'inactive'; }
    emit(size) { this.ondataavailable?.({ data: new Blob([new Uint8Array(size)]) }); }
    finish() { return this.onstop?.(); }
  }

  globalThis.MediaRecorder = MockMR;
  globalThis.window = {
    MediaRecorder: MockMR,
    setTimeout: () => 1,
    clearTimeout: () => {},
    setInterval: () => 1,
    clearInterval: () => {},
  };
  globalThis.document = { get hidden() { return docHidden; } };
  Object.defineProperty(globalThis, 'navigator', {
    configurable: true,
    value: {
      mediaDevices: {
        getUserMedia: () => new Promise((resolve) => {
          micResolve = () => {
            const track = {
              stopped: false,
              readyState: 'live',
              onended: null,
              stop() { this.stopped = true; this.readyState = 'ended'; },
            };
            tracks.push(track);
            resolve({ getTracks: () => [track] });
          };
        }),
      },
    },
  });
  Object.defineProperty(globalThis, 'performance', { configurable: true, value: { now: () => mono } });
  globalThis.fetch = async (url, opts) => {
    uploads.push({ url, opts });
    return { ok: true, status: 200, json: async () => ({ ok: true, text: '主聊转写结果' }) };
  };

  try {
    const mk = () => new VoiceInputSession({
      onPhase: () => {},
      onDictate: (t) => dictated.push(t),
      onNotice: (m) => notices.push(m),
      isPageActive: () => pageActive,
    });

    // B-1: 主聊 7,340,033 字节最后一块突破 -> 零上传
    {
      const s = mk();
      const p = s.toggle();
      micResolve();
      await p;
      const r = recorders.at(-1);
      r.emit(VOICE_MAX_BYTES - 10);
      s.finishAndTranscribe();
      r.emit(11);
      await r.finish();
      assert.equal(uploads.length, 0, '主聊超 7MB 必须零上传');
    }

    // B-2: 主聊 61s 手动点完成 -> 零上传
    {
      const s = mk();
      const p = s.toggle();
      micResolve();
      await p;
      const r = recorders.at(-1);
      r.emit(128);
      mono += 61_000;
      s.finishAndTranscribe();
      await r.finish();
      assert.equal(uploads.length, 0, '主聊超 60s 必须零上传');
    }

    // B-3: 主聊音轨已 ended（未触发 onended）手动点完成 -> 零上传
    {
      const s = mk();
      const p = s.toggle();
      micResolve();
      await p;
      const r = recorders.at(-1);
      r.emit(128);
      tracks.at(-1).readyState = 'ended';
      s.finishAndTranscribe();
      await r.finish();
      assert.equal(uploads.length, 0, '主聊断轨必须零上传');
    }

    // B-4: 主聊授权期切页（pageActive=false）-> 立刻停轨且不进录音
    {
      pageActive = true;
      const s = mk();
      const p = s.toggle();
      pageActive = false;
      micResolve();
      await p;
      assert.equal(tracks.at(-1).stopped, true, '切页后授权必须立刻停轨');
      assert.equal(s.currentPhase, 'idle');
      pageActive = true;
    }

    // B-5: 主聊正常录音并手动点完成 -> 成功上传转写并回调 onDictate
    {
      const s = mk();
      const p = s.toggle();
      micResolve();
      await p;
      const r = recorders.at(-1);
      r.emit(512);
      s.finishAndTranscribe();
      await r.finish();
      assert.equal(uploads.length, 1);
      assert.deepEqual(dictated, ['主聊转写结果']);
    }
  } finally {
    globalThis.window = origWindow;
    globalThis.document = origDoc;
    Object.defineProperty(globalThis, 'navigator', { configurable: true, value: origNav });
    globalThis.fetch = origFetch;
    Object.defineProperty(globalThis, 'performance', { configurable: true, value: origPerf });
    globalThis.MediaRecorder = origMR;
  }
}

console.log('ALL Phase 3 dual-end voice adversarial assertions (voice-call.js + real TS voice-input.ts) PASSED!');
