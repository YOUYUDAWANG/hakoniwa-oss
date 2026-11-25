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

console.log('her line ok');
