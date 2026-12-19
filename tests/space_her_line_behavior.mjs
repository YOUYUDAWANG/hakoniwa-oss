// 计划阶段 2.3：台面左下角她先开口的那一句（hakoniwa/static/space/her-line.js）。
// 能挂时去问服务端、挂出她的第一句；点「看看」记采纳并进那段对话；点「晚点」记拒绝；呼出对话栏就收起；
// 不能挂的时候（不在台面、对话栏呼出着）不去问。
import assert from 'node:assert/strict';

class Node {
  constructor(tag = '') { this.tag = tag; this.children = []; this.listeners = {}; this.attrs = {}; this.nodeType = 1; this.parent = null; }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener(k, fn) { this.listeners[k] = fn; }
  append(...nodes) { for (const n of nodes) { if (n && typeof n === 'object') n.parent = this; this.children.push(n); } }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this); this.parent = null; }
  set textContent(s) { this.children = [{ nodeType: 3, textContent: s }]; }
  get textContent() { return this.children.map((c) => c.textContent || '').join(''); }
  find(pred) { if (pred(this)) return this; for (const c of this.children) { const f = c.find?.(pred); if (f) return f; } return null; }
}
globalThis.document = { createElement: (t) => new Node(t), createTextNode: (t) => ({ nodeType: 3, textContent: t }) };

const { createHerLine } = await import('../hakoniwa/static/space/her-line.js');

const calls = [];
let offerN = 0;
const fetchImpl = async (url, opts = {}) => {
  calls.push([url, opts.body ? JSON.parse(opts.body) : null]);
  if (url === '/api/say/her') {
    offerN += 1;
    return { ok: true, json: async () => ({ offer: { id: offerN, line: '铃木老师那封信这周内要回。', thread_id: 63, options: [] } }) };
  }
  return { ok: true, json: async () => ({ ok: true }) };
};

const host = new Node('div');
let can = false;
const opened = [];
const line = createHerLine({ host, canShow: () => can, onOpen: (id) => opened.push(id), fetchImpl });

await line.check();
assert.equal(calls.length, 0, '不能挂的时候（不在台面、对话栏呼出着）不去问');

can = true;
await line.check();
assert.equal(calls[0][0], '/api/say/her');
assert.equal(line.shown, true);
const box = host.children[0];
assert.ok(box.textContent.includes('铃木老师那封信这周内要回。'), box.textContent);
assert.ok(box.textContent.includes('看看') && box.textContent.includes('晚点'));
await line.check();
assert.equal(calls.length, 1, '已经挂着一句就不再问');

const look = box.find((n) => n.tag === 'button' && n.textContent === '看看');
look.listeners.click();
assert.deepEqual(opened, [63], '点「看看」进她说话的那段对话');
assert.equal(line.shown, false);
assert.deepEqual(calls.at(-1), ['/api/offers/1', { outcome: 'adopted', action: 'say.open' }]);

await line.check();
const later = host.children[0].find((n) => n.tag === 'button' && n.textContent === '晚点');
later.listeners.click();
assert.deepEqual(calls.at(-1), ['/api/offers/2', { outcome: 'rejected', action: 'say.later' }]);
assert.equal(host.children.length, 0);

await line.check();
line.hide();   // 他呼出对话栏：收起来，不报没理
assert.equal(host.children.length, 0);
assert.equal(calls.at(-1)[0], '/api/say/her');

// 台面未回的请求不属于下一次台面。期间可以在阅读/听歌气泡里处理这条，
// 或还有另一条待看；仅以回台面后的新响应为准，不把离开视为读过。
for (const current of [null, { id: 4, line: '另一笔有了结果。', thread_id: 72 }]) {
  let resolveOld;
  const old = new Promise(resolve => { resolveOld = resolve; });
  let requests = 0;
  const response = offer => ({ ok: true, json: async () => ({ offer }) });
  const floating = createHerLine({ host, canShow: () => can, onOpen: (id) => opened.push(id),
    fetchImpl: async path => path === '/api/say/her' && ++requests === 1 ? old : response(current) });
  const pending = floating.check();
  can = false;
  floating.hide();
  can = true;
  await floating.check();
  resolveOld(response({ id: 3, line: '上一笔旧结果。', thread_id: 64 }));
  await pending;
  assert.equal(requests, 2, '离开前尚未返回的请求不能挡住新核对');
  assert.equal(floating.shown, Boolean(current));
  if (current) {
    assert.equal(host.children.length, 1);
    assert.ok(host.textContent.includes(current.line));
    host.find(n => n.tag === 'button' && n.textContent === '看看').listeners.click();
    assert.equal(opened.at(-1), 72);
  }
  floating.hide();
}

// 另一个设备处理时这里可能断线。重连不靠未读条数推断某句话的状态。
{
  let requests = 0, finish;
  const actions = [];
  const again = createHerLine({ host, canShow: () => true, onOpen: id => opened.push(id),
    fetchImpl: async path => {
      if (path !== '/api/say/her') { actions.push(path); return; }
      requests++;
      return new Promise(resolve => { finish = offer => resolve({ ok: offer !== false, json: async () => ({ offer }) }); });
    } });
  const old = { id: 20, line: '旧展签等你确认。', thread_id: 64 };
  const fresh = { id: 21, line: '另一笔蓝图已经归档。', thread_id: 71 };
  const load = async data => { const req = again.check(); finish(data); await req; };
  again.invalidate({feedback:true});
  assert.equal(again.takeFeedbackRefresh(), false, '当前没有提示，不因另一端反馈新挂一句');
  const priorRead = again.check(), finishPrior = finish;
  again.invalidate({feedback:true});
  assert.equal(again.takeFeedbackRefresh(), true, '挂出前回执已变，原请求不能复活它');
  await load(old);
  finishPrior(fresh); await priorRead;
  assert.ok(host.textContent.includes(old.line) && !host.textContent.includes(fresh.line));
  const first = host.children[0];
  again.invalidate({feedback:true});
  again.invalidate({feedback:true});
  assert.equal(again.takeFeedbackRefresh(), true);
  assert.equal(again.takeFeedbackRefresh(), false, '合并窗口内只复核一次');
  again.invalidate();
  await load(false);
  assert.equal(host.children[0], first, '临时失败不抹掉已挂的提示');
  await load(old);
  assert.equal(host.children[0], first, '同一条不重挂');
  await again.check();
  assert.equal(requests, 4, '正常刷新不增加重复请求');
  again.invalidate();
  const pending = again.check();
  await again.check();
  assert.equal(requests, 5, '恢复中的重复检查共用一次请求');
  const prior = opened.length;
  const look = host.find(n => n.tag === 'button' && n.textContent === '看看');
  look.listeners.click();
  assert.deepEqual([opened.length - prior, actions], [0, []], '恢复中误点不进旧会话，也不报采纳');
  assert.equal(look.attrs['aria-disabled'], 'true');
  finish(fresh); await pending;
  assert.equal(host.find(n => n.tag === 'button' && n.textContent === '看看'), look);
  assert.equal(look.attrs['aria-disabled'], 'false');
  assert.equal(host.children.length, 1);
  assert.ok(host.textContent.includes(fresh.line) && !host.textContent.includes(old.line));
  host.find(n => n.tag === 'button' && n.textContent === '看看').listeners.click();
  assert.equal(opened.at(-1), 71);
  await load(old); again.invalidate(); await load(null);
  assert.equal(again.shown, false);
  await load(old); again.invalidate({feedback:true});
  assert.equal(again.takeFeedbackRefresh(), true);
  const slow = again.check();
  host.find(n => n.tag === 'button' && n.textContent === '晚点').listeners.click();
  assert.equal(again.takeFeedbackRefresh(), false, '已收起，就不在刷新后再弹');
  finish(old); await slow;
  assert.deepEqual(actions, ['/api/offers/21'], '旧提示的晚点仅本地收起，不记拒绝');
  assert.equal(again.shown, false, '不能覆盖恢复途中主动收起');
}

console.log('her line ok');
