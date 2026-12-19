import assert from 'node:assert/strict';
import test from 'node:test';

import { readSseResponse } from '../hakoniwa/static/space/chat-sse.js';
import { chatApi, readEvents, ResumeHeaderTimeout } from '../frontend/src/ask-api.ts';

function makeChunkedResponse(chunks, { status = 200 } = {}) {
  const enc = new TextEncoder();
  const byteChunks = chunks.map((c) => (c instanceof Uint8Array ? c : enc.encode(c)));
  let i = 0;
  let cancelled = false;
  return {
    ok: status >= 200 && status < 300,
    status,
    get cancelled() {
      return cancelled;
    },
    async json() {
      return { error: 'bad_request', detail: '测试报错' };
    },
    body: {
      getReader() {
        return {
          async read() {
            if (i >= byteChunks.length) return { value: undefined, done: true };
            return { value: byteChunks[i++], done: false };
          },
          async cancel() {
            cancelled = true;
          },
        };
      },
    },
  };
}

test('解析 CRLF、注释行、多行 data 与 id 游标透传', async () => {
  const res = makeChunkedResponse([
    ': keepalive\r\n\r\n',
    'id: a1b2c3d4:1\r\nevent: delta\r\ndata: {"text":\r\ndata: "你好"}\r\n\r\n',
    'id: 2\ndata: {"plain":true}\n\n',
  ]);
  const received = [];
  await readSseResponse(res, (name, data, meta) => {
    received.push({ name, data, id: meta?.id });
  });
  assert.deepEqual(received, [
    { name: 'delta', data: { text: '你好' }, id: 'a1b2c3d4:1' },
    { name: 'message', data: { plain: true }, id: '2' },
  ]);
  assert.equal(res.cancelled, true);
});

test('跨 chunk 拆分 UTF-8 多字节字符与字段名截断无损还原', async () => {
  const full = new TextEncoder().encode('id: 9\nevent: done\ndata: {"reply":"箱庭虹夏测试🎉"}\n\n');
  // 故意按 3 字节切分，切断多字节中文和 emoji 边界
  const slices = [];
  for (let off = 0; off < full.length; off += 3) {
    slices.push(full.slice(off, off + 3));
  }
  const res = makeChunkedResponse(slices);
  const received = [];
  await readSseResponse(res, (name, data, meta) => {
    received.push({ name, data, id: meta?.id });
  });
  assert.deepEqual(received, [
    { name: 'done', data: { reply: '箱庭虹夏测试🎉' }, id: '9' },
  ]);
});

test('EOF 缺少尾部空行的残帧完整冲刷，且正常结尾不重复派发', async () => {
  const resNoBlank = makeChunkedResponse([
    'id: 10\nevent: delta\ndata: {"part":1}\n\n',
    'id: 11\nevent: done\ndata: {"part":2}',
  ]);
  const out1 = [];
  await readSseResponse(resNoBlank, (name, data, meta) => out1.push([name, data.part, meta?.id]));
  assert.deepEqual(out1, [
    ['delta', 1, '10'],
    ['done', 2, '11'],
  ]);

  const resNormal = makeChunkedResponse([
    'id: 20\nevent: done\ndata: {"ok":true}\n\n',
  ]);
  const out2 = [];
  await readSseResponse(resNormal, (name, data, meta) => out2.push([name, data.ok, meta?.id]));
  assert.deepEqual(out2, [['done', true, '20']]);
});

test('单条畸形 JSON 帧容错跳过，不拖垮后续合法事件；向后兼容 2 参数回调', async () => {
  const res = makeChunkedResponse([
    'event: delta\ndata: {broken json\n\n',
    'event: done\ndata: {"ok":1}\n\n',
  ]);
  const out = [];
  await readSseResponse(res, (name, data) => out.push([name, data.ok]));
  assert.deepEqual(out, [['done', 1]]);
});

test('非 2xx 响应抛出带 status 和 data 的错误', async () => {
  const res = makeChunkedResponse([], { status: 409 });
  await assert.rejects(
    () => readSseResponse(res, () => {}),
    (err) => err.status === 409 && err.message === '测试报错' && err.data?.error === 'bad_request',
  );
});

test('frontend/src/ask-api.ts 的 readEvents 共用 eventsource-parser：支持 CRLF、多行 data、坏帧跳过与 EOF 残帧', async () => {
  const res = makeChunkedResponse([
    ': keepalive\r\n\r\n',
    'id: g1:7\r\nevent: delta\r\ndata: {"t":\r\ndata: "你好"}\r\n\r\n',
    'id: 8\nevent: delta\ndata: {broken\n\n',
    'id: 9\nevent: done\ndata: {"ok":true}',
  ]);
  const got = [];
  for await (const ev of readEvents(res, 2000)) {
    got.push(ev);
  }
  assert.deepEqual(got, [
    { seq: 7, name: 'delta', data: { t: '你好' } },
    { seq: 9, name: 'done', data: { ok: true } },
  ]);
  assert.equal(res.cancelled, true);
});

test('续流响应头超时不截慢正文、不吞取消和鉴权错误、也不重发 POST', async t => {
  t.mock.timers.enable({apis: ['setTimeout']});
  const calls = [];
  let reply;
  t.mock.method(globalThis, 'fetch', async (path, init) => {
    calls.push({path, ...init});
    return reply || new Promise((_, reject) => {
      init.signal.addEventListener('abort', () => reject(init.signal.reason), {once: true});
    });
  });
  const ctl = new AbortController();
  const pending = chatApi.events(109, 8, ctl.signal);
  t.mock.timers.tick(10001);
  await assert.rejects(pending, ResumeHeaderTimeout);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].path, '/api/chat/messages/109/events?after=8');
  assert.equal(ctl.signal.aborted, false);
  const pendingStop = new AbortController();
  const opening = chatApi.events(109, 8, pendingStop.signal);
  pendingStop.abort();
  await assert.rejects(opening, {name: 'AbortError'});

  reply = new Response('', {status: 401});
  await assert.rejects(chatApi.events(109, 8, ctl.signal), {status: 401});
  reply = new Response(new ReadableStream({}));
  await chatApi.events(109, 8, ctl.signal);
  const streaming = calls.at(-1).signal;
  t.mock.timers.tick(20000);
  assert.equal(streaming.aborted, false);
  ctl.abort();
  assert.equal(streaming.aborted, true);

  reply = null;
  const send = new AbortController();
  const original = chatApi.send(64, {text: '合成'}, send.signal);
  t.mock.timers.tick(62000);
  assert.equal(calls.at(-1).signal.aborted, false);
  assert.equal(calls.filter(r => r.method === 'POST').length, 1);
  send.abort();
  await assert.rejects(original, {name: 'AbortError'});
});
