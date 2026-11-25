// 设置里「她连着什么」（计划阶段 3.1）和「她定期做的事」（4.3）：有问题的数据源排前面、写旧了多久和怎么接；
// 例行里写死的那几样和她建的列在一起。
import assert from 'node:assert/strict';

class Node {
  constructor(tag = '') { this.tag = tag; this.children = []; this.listeners = {}; this.attrs = {}; this.nodeType = 1; this.className = ''; this._text = null; }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener(k, fn) { this.listeners[k] = fn; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; this._text = null; }
  get textContent() { return this._text ?? this.children.map((c) => (c && c.textContent) || '').join(''); }
  set textContent(v) { this._text = v; this.children = []; }
  all(pred, out = []) { if (pred(this)) out.push(this); for (const c of this.children) if (c && c.all) c.all(pred, out); return out; }
}
globalThis.document = { createElement: (t) => new Node(t), createTextNode: (t) => ({ nodeType: 3, textContent: String(t) }), getElementById: () => null };
globalThis.localStorage = { getItem: () => null, setItem() {} };

const { renderHerSources, summaryLine, agoText } = await import('../hakoniwa/static/space/her-sources.js');
const { renderHerRoutines } = await import('../hakoniwa/static/space/her-routines.js');
const tick = () => new Promise((r) => setTimeout(r, 0));

const now = Date.now();
assert.equal(agoText(new Date(now - 5 * 60000).toISOString(), now), '5 分钟前');
assert.equal(agoText(null), '');
const sources = [
  { key: 'mail', label: '邮箱', state: 'ok', latest_at: new Date(now - 300000).toISOString(), cadence: '后台每几分钟同步一次', how: '设置 → 邮箱连接' },
  { key: 'health', label: '身体数据', state: 'stale', latest_at: new Date(now - 3 * 86400000).toISOString(), cadence: 'iPhone 每天推', how: 'iPhone 快捷指令' },
  { key: 'obsidian', label: 'Obsidian 笔记的改动', state: 'empty', latest_at: null, cadence: '改了就有', not_for_her: '没有正文' },
];
assert.equal(summaryLine(sources), '连着 3 样 · 1 样旧了 · 1 样没有数据');
const page = renderHerSources({ loadImpl: async () => ({ sources }) });
await tick();
const rows = page.all((n) => n.className === 'sp-src-row');
assert.deepEqual(rows.map((r) => r.attrs['data-key']), ['health', 'obsidian', 'mail'], '有问题的排前面');
assert.ok(rows[0].textContent.includes('旧了') && rows[0].textContent.includes('3 天前') && rows[0].textContent.includes('怎么接：iPhone 快捷指令'));
assert.ok(rows[1].textContent.includes('禁止读取：没有正文'));
assert.ok(!rows[2].textContent.includes('怎么接'), '正常的不写怎么接');

const failing = renderHerSources({ loadImpl: async () => { throw new Error('网络断了'); } });
await tick();
assert.ok(failing.textContent.includes('读不到：网络断了'));

const rt = renderHerRoutines({ loadImpl: async () => ({
  mine: [{ id: 3, title: '看煤炉新订单', times: ['08:30'], weekdays: [], when: '每天 08:30', enabled: true, last_run_at: null }],
  builtin: [{ job: 'morning', label: '早报', when: '08:00', enabled: false }],
}) });
await tick();
assert.ok(rt.textContent.includes('看煤炉新订单') && rt.textContent.includes('早报') && rt.textContent.includes('箱庭自带的'));
const switches = rt.all((n) => n.tag === 'input' && n.attrs.role === 'switch');
assert.equal(switches.length, 2);
assert.equal(switches.find((s) => s.attrs['aria-label'].startsWith('早报')).attrs['aria-label'], '早报：停了');
console.log('settings her pages ok');
