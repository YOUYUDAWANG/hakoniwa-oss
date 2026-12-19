import { createParser } from '../vendor/eventsource-parser/index.js';

/** 读 SSE 事件流（兼容 POST 与 GET 续接）：每来一条事件调 onEvent(名字, 数据, { id })。 */
export async function readSseResponse(res, onEvent) {
  if (!res.ok) {
    let data = {};
    try { data = await res.json(); } catch { /* 不是 JSON */ }
    throw Object.assign(new Error(data.detail || data.error || `HTTP ${res.status}`), { status: res.status, data });
  }
  const reader = res.body?.getReader?.();
  if (!reader) return;
  const dec = new TextDecoder();
  const parser = createParser({
    onEvent(ev) {
      if (!ev.data) return;
      let parsed;
      try {
        parsed = JSON.parse(ev.data);
      } catch {
        return; // 坏 JSON 帧跳过，不让单帧拖垮整条回复流
      }
      onEvent(ev.event || 'message', parsed, { id: ev.id });
    },
  });
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      parser.feed(dec.decode(value, { stream: true }));
    }
    const tail = dec.decode();
    if (tail) parser.feed(tail);
    // 冲刷流末尾可能缺少尾随空行的最后一帧（正常以 \n\n 结尾时为空操作）
    parser.feed('\n\n');
    parser.reset();
  } finally {
    reader.cancel?.().catch(() => {});
  }
}

