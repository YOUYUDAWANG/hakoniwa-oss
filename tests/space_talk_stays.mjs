// 在画室听歌、全景视界、自留地、当下台面说话：留在当前页，回复和话题浮在原地。
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  postureInHash,
  postureAfterHash,
  keepSpaceMounted,
  parseSettingsHash,
  hashWithPosture,
  songTalkContext,
  createSpaceTalkController,
  createPostureTrail,
} from '../hakoniwa/static/space/space-stay.js';

assert.equal(postureInHash('#/space'), 'desk');
assert.equal(postureInHash('#/space/'), 'desk');
assert.equal(postureInHash('#/space?foo=1'), '');
assert.equal(postureInHash('#/space?posture=desk'), 'desk');
assert.equal(postureInHash('#/space/music'), 'music');
assert.equal(postureInHash('#/space/observatory?lens=finance'), 'observatory');
assert.equal(postureInHash('#/space/nope'), '');
assert.equal(postureInHash('#/search'), '');

assert.equal(postureAfterHash('music', '#/space'), 'desk');
assert.equal(postureAfterHash('music', '#/space?foo=1'), 'music');
assert.equal(postureAfterHash('sanctuary', '#/space?posture=desk'), 'desk');
assert.equal(postureAfterHash('sanctuary', '#/space/observatory'), 'observatory');
assert.equal(postureAfterHash('nope', '#/space'), 'desk');
assert.equal(postureAfterHash('talk', '#/space?foo=1'), 'talk');
assert.equal(postureAfterHash('mercari', '#/space?foo=1'), 'mercari');
assert.equal(postureAfterHash('fleet', '#/space?foo=1'), 'fleet');
assert.equal(postureAfterHash('music', '#/space?posture=talk'), 'talk');
assert.equal(postureAfterHash('desk', '#/space?posture=ledger'), 'ledger');
assert.equal(postureInHash('#/space?posture=observatory&lens=rhythm'), 'observatory');
assert.equal(postureInHash('#/space/talk'), 'talk');
assert.equal(postureInHash('#/space/mail'), 'mail');
assert.equal(postureInHash('#/space/calendar'), 'calendar');
assert.equal(postureInHash('#/space/cinema'), 'cinema');
assert.equal(postureInHash('#/space/growth'), 'growth');
assert.equal(postureInHash('#/space/growth?x=1'), 'growth');
assert.equal(postureAfterHash('cinema', '#/space/growth'), 'growth');
assert.equal(postureAfterHash('growth', '#/space/cinema'), 'cinema');
assert.equal(postureAfterHash('growth', '#/space?foo=1'), 'growth');

{
  // 挂进导航的每一页都走同一份地址识别。漏掉的页（成长页曾经漏在这份名单外）改地址不会切。
  const { POSTURES } = await import('../hakoniwa/static/space/space-postures.js');
  const postureIds = POSTURES.map(([id]) => id);
  assert.ok(postureIds.includes('growth') && postureIds.includes('calendar') && postureIds.includes('cinema'));
  for (const id of postureIds) {
    assert.equal(postureInHash(`#/space/${id}`), id, `#/space/${id}`);
  }
}

assert.equal(keepSpaceMounted('#/space?posture=music', { inSpace: true, hasRoot: true }), true);
assert.equal(keepSpaceMounted('#/space', { inSpace: true, hasRoot: true }), true);
assert.equal(keepSpaceMounted('#/settings?tab=mail', { inSpace: true, hasRoot: true }), true);
assert.equal(keepSpaceMounted('#/space/settings?tab=connections', { inSpace: true, hasRoot: true }), true);
assert.equal(keepSpaceMounted('#/search', { inSpace: true, hasRoot: true }), false);
assert.equal(keepSpaceMounted('#/space', { inSpace: false, hasRoot: true }), false);
assert.equal(keepSpaceMounted('#/space', { inSpace: true, hasRoot: false }), false);

assert.deepEqual(parseSettingsHash('#/settings?tab=mail'), { tab: 'mail', mail: '', mailError: '' });
assert.deepEqual(parseSettingsHash('#/space/settings?tab=models'), { tab: 'models', mail: '', mailError: '' });
assert.deepEqual(parseSettingsHash('#/settings?mail=ok'), { tab: 'connections', mail: 'ok', mailError: '' });
assert.deepEqual(parseSettingsHash('#/settings?mail_error=token%20expired'), { tab: 'connections', mail: '', mailError: 'token expired' });
assert.equal(parseSettingsHash('#/space/calendar'), null);
assert.equal(parseSettingsHash('#/search'), null);

{
  const trail = createPostureTrail();
  assert.equal(trail.retreat('desk'), null);
  assert.equal(trail.retreat('music'), null, '没有来处时不回台面');
  trail.note('desk', 'talk');
  trail.note('talk', 'talk');
  trail.note('talk', 'music', { record: false });
  assert.equal(trail.depth(), 1);
  assert.equal(trail.retreat('music'), 'desk');
  assert.equal(trail.retreat('desk'), null);
  assert.equal(trail.depth(), 0);

  const via = createPostureTrail();
  via.note('desk', 'music');
  via.note('music', 'talk');
  assert.equal(via.retreat('talk'), 'music');
  assert.equal(via.retreat('music'), 'desk');
  assert.equal(via.retreat('talk'), null);

  const home = createPostureTrail();
  home.note('music', 'talk');
  home.note('talk', 'desk');
  assert.equal(home.retreat('desk'), null, '已经在台面不退');
  assert.equal(home.depth(), 2, '不退的时候也不丢掉记录');

  const capped = createPostureTrail();
  for (let i = 0; i < 45; i += 1) capped.note(`p${i}`, `p${i + 1}`);
  assert.equal(capped.depth(), 40);
  assert.equal(capped.retreat('later'), 'p44');
}

assert.equal(hashWithPosture('#/space/music', 'music'), '#/space?posture=music');
const withLens = hashWithPosture('#/space?lens=finance', 'observatory');
assert.ok(withLens.startsWith('#/space?'));
assert.ok(new URLSearchParams(withLens.slice(8)).get('posture') === 'observatory');
assert.ok(new URLSearchParams(withLens.slice(8)).get('lens') === 'finance');

const song = { title: '青春コンプレックス', artist: '結束バンド' };
const spoken = songTalkContext(song, { autoSend: true });
assert.equal(spoken.area, '同听音乐');
assert.equal(spoken.title, '《青春コンプレックス》');
assert.equal(spoken.prompt, '说说这首《青春コンプレックス》（結束バンド）');
assert.equal(spoken.autoSend, true);
assert.equal(spoken.focusInput, true);
const quiet = songTalkContext(song, { focusInput: false });
assert.equal(quiet.prompt, '');
assert.equal(quiet.autoSend, false);
assert.equal(quiet.focusInput, false);

for (const posture0 of ['desk', 'observatory', 'music', 'sanctuary']) {
  const startHash = `#/space?posture=${posture0}`;
  let posture = posture0;
  let hash = startHash;
  const talk = createSpaceTalkController({
    getPosture: () => posture,
    restorePosture: (p) => { posture = p; },
    getHash: () => hash,
    setHash: (h) => { hash = h; },
    applySummon() { posture = 'desk'; hash = '#/search'; },
    askWithContext() { posture = 'desk'; hash = '#/search'; },
  });
  talk.summon(true);
  assert.equal(posture, posture0, `summon ${posture0}`);
  assert.equal(hash, startHash, `summon hash ${posture0}`);
  posture = posture0;
  hash = startHash;
  talk.ask(songTalkContext(song, { autoSend: true }));
  assert.equal(posture, posture0, `ask ${posture0}`);
  assert.equal(hash, startHash, `ask hash ${posture0}`);
}

class Node {
  constructor(tag = '') {
    this.style = {};
    this.tagName = String(tag || '').toUpperCase();
    this.nodeType = 1;
    this.children = [];
    this.parentNode = null;
    this.listeners = {};
    this.attrs = {};
    this.value = '';
    this.hidden = false;
    this.disabled = false;
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this._classes = new Set();
    this._html = '';
    this._text = null;
    this.classList = {
      contains: (name) => this._classes.has(name),
      add: (...names) => { for (const n of names) if (n) this._classes.add(n); },
      remove: (...names) => { for (const n of names) this._classes.delete(n); },
      toggle: (name, force) => {
        const on = force === undefined ? !this._classes.has(name) : Boolean(force);
        if (on) this._classes.add(name);
        else this._classes.delete(name);
        return on;
      },
    };
  }
  get className() { return [...this._classes].join(' '); }
  set className(v) { this._classes = new Set(String(v || '').split(/\s+/).filter(Boolean)); }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k === 'class') this.className = v; if (k === 'hidden') this.hidden = true; }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; if (k === 'hidden') this.hidden = false; }
  addEventListener(k, fn) { (this.listeners[k] ||= []).push(fn); }
  append(...nodes) {
    for (const n of nodes) {
      if (n == null || n === false) continue;
      const node = n.nodeType ? n : document.createTextNode(String(n));
      node.parentNode = this;
      this.children.push(node);
    }
  }
  replaceChildren(...nodes) {
    this.children = [];
    this._html = '';
    this._text = null;
    this.append(...nodes);
  }
  replaceWith(...nodes) {
    const parent = this.parentNode;
    if (!parent) return;
    const i = parent.children.indexOf(this);
    const next = [];
    for (const n of nodes.flat()) {
      if (n == null || n === false) continue;
      const node = n.nodeType ? n : document.createTextNode(String(n));
      node.parentNode = parent;
      next.push(node);
    }
    if (i < 0) parent.children.push(...next);
    else parent.children.splice(i, 1, ...next);
    this.parentNode = null;
  }
  closest(sel) {
    const cls = String(sel || '').startsWith('.') ? String(sel).slice(1) : '';
    let n = this;
    while (n) {
      if (cls && n.classList?.contains(cls)) return n;
      n = n.parentNode;
    }
    return null;
  }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  focus() {}
  blur() {}
  setSelectionRange() {}
  get innerHTML() { return this._html; }
  set innerHTML(v) { this._html = String(v ?? ''); this._text = null; this.children = []; }
  get textContent() {
    if (this.nodeType === 3 || this.nodeType === 8) return this._text || '';
    const kids = this.children.map((c) => c.textContent || '').join('');
    if (kids) return kids;
    if (this._html) return this._html.replace(/<[^>]+>/g, '');
    return this._text || '';
  }
  set textContent(v) { this._text = String(v ?? ''); this._html = ''; this.children = []; }
}

const body = new Node('body');
globalThis.document = {
  documentElement: { dataset: {} },
  body,
  head: new Node('head'),
  activeElement: body,
  createElement: (t) => new Node(t),
  createElementNS: (_ns, t) => new Node(t),
  createTextNode: (t) => { const n = new Node(''); n.nodeType = 3; n._text = String(t ?? ''); return n; },
  createComment: (t) => { const n = new Node(''); n.nodeType = 8; n._text = String(t ?? ''); return n; },
  getElementById: () => null,
  querySelector: () => null,
};
globalThis.window = {
  location: { search: '', hash: '#/space?posture=music' },
  addEventListener() {},
  removeEventListener() {},
};
globalThis.location = window.location;
globalThis.sessionStorage = { getItem: () => null };
globalThis.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
globalThis.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });

// 气泡走整页对话那一份（计划阶段 2.2）：历史读 /api/chat/threads，说话走 /api/chat/bubble（事件流）
const enc = new TextEncoder();
globalThis.fetch = async (url) => {
  if (url === '/api/chat/threads?limit=1') return { ok: true, json: async () => ({ threads: [] }) };
  if (url === '/api/chat/bubble') {
    const events = [
      ['start', { thread: { id: 7, title: '' } }],
      ['nijika', { text: '真实中间回复', said: '', status: '', ops: [] }],
      ['done', { message: { id: 2, status: 'done', parts: [{ type: 'text', text: '虹夏的真实最终回复' }] } }],
    ];
    let i = 0;
    return { ok: true, status: 200, body: { getReader: () => ({
      read: async () => (i < events.length
        ? { value: enc.encode(`event: ${events[i][0]}\ndata: ${JSON.stringify(events[i++][1])}\n\n`), done: false }
        : { done: true }),
    }) } };
  }
  throw new Error(`unexpected ${url}`);
};

const { createOmniConverse } = await import('../hakoniwa/static/space/omni-converse.js');
const ui = createOmniConverse();
const space = new Node('div');
space.className = 'hk-space-root';
space.dataset = { posture: 'music' };
space.append(ui.root);

let posture = 'music';
let hash = '#/space?posture=music';
const talk = createSpaceTalkController({
  getPosture: () => posture,
  restorePosture: (p) => { posture = p; space.dataset.posture = p; },
  getHash: () => hash,
  setHash: (h) => { hash = h; location.hash = h; },
  applySummon(open) {
    posture = 'desk';
    hash = '#/search';
    location.hash = '#/search';
    space.dataset.posture = 'desk';
    space.classList.toggle('is-chat-summoned', open == null ? !space.classList.contains('is-chat-summoned') : Boolean(open));
  },
  askWithContext: (ctx) => ui.askWithContext(ctx),
});

const pending = talk.ask(songTalkContext(song, { autoSend: true }));
assert.equal(posture, 'music');
assert.equal(hash, '#/space?posture=music');
assert.equal(space.dataset.posture, 'music');
assert.equal(space.classList.contains('is-chat-summoned'), true);
const deadline = Date.now() + 4000;
while (Date.now() < deadline && !ui.root.textContent.includes('虹夏的真实最终回复')) {
  await new Promise((ok) => setTimeout(ok, 50));
}
await pending;
assert.equal(posture, 'music');
assert.equal(hash, '#/space?posture=music');
assert.equal(location.hash, '#/space?posture=music');
assert.equal(space.dataset.posture, 'music');
assert.ok(ui.root.textContent.includes('虹夏的真实最终回复'), ui.root.textContent);
assert.ok(ui.root.textContent.includes('青春コンプレックス'), ui.root.textContent);
// 主干：这句话发出去，话题条就收起，回复留在输入栏上方的气泡里
const chip = walk(ui.root).find((n) => n.classList?.contains('sp-omni-topic-chip'));
assert.ok(chip && chip.hidden === true);
const bubble = walk(ui.root).find((n) => n.classList?.contains('sp-chat-bubble'));
assert.ok(bubble && bubble.hidden === false);

function walk(node, acc = []) {
  acc.push(node);
  for (const c of node.children || []) walk(c, acc);
  return acc;
}

const clearCss = readFileSync(new URL('../hakoniwa/static/space/space-clear.css', import.meta.url), 'utf8');
assert.ok(!clearCss.includes('.sp-chat-edge'));      // 侧面对话按钮 2026-11-16 删了
// 两个视图共用同一底栏。实际覆盖范围由 space_bubble_window 验证。
assert.ok(clearCss.includes('[data-posture="music"] .sp-omni-dock { bottom: var(--sp-dock-lift,'));
assert.ok(clearCss.includes('blur(22px)'));
assert.ok(!clearCss.includes('bottom: 76px'));
assert.ok(!clearCss.includes('468px'));
const spaceCss = readFileSync(new URL('../hakoniwa/static/space/space.css', import.meta.url), 'utf8');
assert.ok(!spaceCss.includes('padding-right: 468px'));
assert.ok(!spaceCss.includes('.hk-space-root.is-chat-open .sp-stage-main'));

console.log('space talk stays ok');
