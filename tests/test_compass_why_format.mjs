import assert from 'node:assert/strict';
import { readFileSync, writeFileSync, mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const src = readFileSync(new URL('../hakoniwa/static/space/desk-view.js', import.meta.url), 'utf8');
const css = readFileSync(new URL('../hakoniwa/static/space/space-clear.css', import.meta.url), 'utf8');

const stub = `
let creations = [];
const kitCalls = [];
export function __setCreations(v) { creations = v; }
export function __kitCalls() { return kitCalls.slice(); }
export function __resetKits() { kitCalls.length = 0; }
export const createSanctuaryView = () => ({ root: mk('section', { class: 'is-embedded-creation' }), dispose() {} });
export const createDeskKitWidget = (c) => {
  kitCalls.push(c && c.widget_type);
  return { root: mk('section', { class: 'sp-kit-widget', 'data-widget-type': (c && c.widget_type) || '' }), dispose() {}, slug: (c && c.slug) || '' };
};
export const isDeskKitCreation = (c) => Boolean(c && (c.widget_type === 'checklist' || c.widget_type === 'countdown'));
export async function fetchSanctuaryCreations() { return creations.slice(); }
const mk = (tag, attrs, ...kids) => {
  const node = { tag, attrs: { ...(attrs || {}) }, kids: kids.flat().filter((k) => k != null && k !== false),
    replaceChildren(...k) { this.kids = k; }, setAttribute(k, v) { this.attrs[k] = v; }, addEventListener() {} };
  const names = () => new Set(String(node.attrs.class || '').split(/\\s+/).filter(Boolean));
  const write = (set) => { node.attrs.class = [...set].join(' '); };
  node.classList = {
    add(...xs) { const s = names(); xs.forEach((x) => x && s.add(x)); write(s); },
    remove(...xs) { const s = names(); xs.forEach((x) => s.delete(x)); write(s); },
    toggle(name, force) {
      const s = names();
      const on = force === undefined ? !s.has(name) : Boolean(force);
      if (on) s.add(name); else s.delete(name);
      write(s);
      return on;
    },
    contains(name) { return names().has(name); },
  };
  return node;
};
export const el = mk;
export const toast = () => {};
export const spIcon = () => mk('i');
export const openCellarSheet = () => {};
export const openWorkshopDrawer = () => {};
export const nameThen = (n, r) => String(n || '') + r;
export const filterDeskUpcoming48h = () => [];
export const selectDeskHitWishes = () => [];
export const isViewerSessionSync = () => false;
export const fetchCompanionPulse = async () => ({});
export const stagger = () => {};
`;

globalThis.window = { addEventListener() {}, removeEventListener() {} };
const dir = mkdtempSync(join(tmpdir(), 'why-'));
writeFileSync(join(dir, 'stub.js'), stub);
writeFileSync(join(dir, 'desk-view.mjs'), src.replace(/from '[^']+'/g, "from './stub.js'"));
const stubMod = await import(pathToFileURL(join(dir, 'stub.js')).href);
const mod = await import(pathToFileURL(join(dir, 'desk-view.mjs')).href);

function textsOf(nodes) {
  return nodes.map((n) => String((n.kids || [])[0] ?? ''));
}

function walk(node, acc = []) {
  if (!node || typeof node !== 'object') return acc;
  acc.push(node);
  for (const k of node.kids || []) walk(k, acc);
  return acc;
}

const sample = '十二点到白金高轮。只收现金。要买：挂毯 1000、手环 3000、长袖 6000。共七件。';
const nodes = mod.formatCompassWhyNodes(sample);
const lines = textsOf(nodes);
assert.deepEqual(lines, [
  '十二点到白金高轮。',
  '只收现金。',
  '要买：挂毯 1000、手环 3000、长袖 6000。',
  '共七件。',
]);
assert.ok(nodes.every((n) => n.tag === 'p' && n.attrs.class === 'sp-compass-why'), 'one plain paragraph per sentence');
assert.equal(nodes.some((n) => String(n.attrs.class).includes('is-line')), false);
assert.equal(nodes.some((n) => n.tag === 'ul' || n.tag === 'ol' || n.tag === 'li' || n.tag === 'input'), false);

const marked = mod.formatCompassWhyNodes('• 十二点到白金高轮。\n1. 只收现金。\n☐ 要买：挂毯 1000。\n- 手环 3000\n共七件。');
assert.deepEqual(textsOf(marked), [
  '十二点到白金高轮。',
  '只收现金。',
  '要买：挂毯 1000。',
  '手环 3000 共七件。',
]);
assert.ok(textsOf(marked).every((t) => !/^[•·▪]|^\d+[.)）、]|^[-*☐☑✓]/.test(t)));
assert.deepEqual(mod.formatCompassWhyNodes('  \n• \n'), []);
assert.deepEqual(textsOf(mod.formatCompassWhyNodes('今晚把立牌寄掉')), ['今晚把立牌寄掉']);

// 回归：句首的日期、枚举、负数不是列表编号，要原样留下；真正的「数字 + 点 + 空格」仍去掉编号。
assert.deepEqual(textsOf(mod.formatCompassWhyNodes('11.15 交房租')), ['11.15 交房租']);
assert.deepEqual(textsOf(mod.formatCompassWhyNodes('3、4 号')), ['3、4 号']);
assert.deepEqual(textsOf(mod.formatCompassWhyNodes('-5 度')), ['-5 度']);
assert.deepEqual(textsOf(mod.formatCompassWhyNodes('1. 买菜')), ['买菜']);
assert.deepEqual(textsOf(mod.formatCompassWhyNodes('1、 买菜')), ['买菜']);
assert.deepEqual(textsOf(mod.formatCompassWhyNodes('1) 买菜')), ['买菜']);
assert.deepEqual(textsOf(mod.formatCompassWhyNodes('1） 买菜')), ['买菜']);

async function flush() {
  for (let i = 0; i < 6; i += 1) await Promise.resolve();
}

const lead = {
  id: 'buy-day',
  title: '白金高轮',
  whyNow: sample,
  evidenceRefs: [],
};

stubMod.__resetKits();
stubMod.__setCreations([
  { slug: 'buy-today', placement: 'desk', widget_type: 'checklist', title: '今天代买', widget_spec: { title: '今天代买', items: [{ id: 'tap', label: '挂毯' }] } },
]);
const hidden = mod.createDeskView({
  deskState: { leadCompass: lead, curatedCards: [], workshopItems: [] },
  companionPulse: {},
});
await flush();
const hiddenNodes = walk(hidden.root);
assert.equal(stubMod.__kitCalls().length, 0, 'checklist widget must not be created on the desk');
assert.equal(hiddenNodes.some((n) => n.tag === 'input' || String(n.attrs?.type) === 'checkbox'), false);
assert.equal(hiddenNodes.some((n) => String(n.attrs?.class || '').includes('sp-kit-widget')), false);
assert.equal(hiddenNodes.some((n) => n.tag === 'ul' || n.tag === 'li'), false);
const shown = hiddenNodes.filter((n) => n.tag === 'p' && n.attrs.class === 'sp-compass-why');
assert.deepEqual(textsOf(shown), lines);

stubMod.__resetKits();
stubMod.__setCreations([
  { slug: 'focus', placement: 'desk', widget_type: 'countdown', title: '番茄', widget_spec: { title: '番茄', seconds: 60 } },
]);
const timed = mod.createDeskView({
  deskState: { leadCompass: lead, curatedCards: [], workshopItems: [] },
  companionPulse: {},
});
await flush();
assert.deepEqual(stubMod.__kitCalls(), ['countdown']);
assert.equal(walk(timed.root).some((n) => String(n.attrs?.class || '').includes('sp-kit-widget')), true);

const whyCss = css.slice(css.indexOf('主位说明：一句一行'), css.indexOf('.hk-space-root .sp-desk-artifacts'));
assert.ok(whyCss.includes('font-size: 15px'));
assert.ok(whyCss.includes('color: var(--sp-ink-1)'));
assert.ok(whyCss.includes('text-shadow: 0 1px 2px rgba(0, 0, 0, 0.55), 0 0 12px rgba(0, 0, 0, 0.30)'));
assert.ok(whyCss.includes('background: transparent'));
assert.ok(whyCss.includes('backdrop-filter: none'));
assert.ok(whyCss.includes('list-style: none'));
assert.equal(whyCss.includes('is-line'), false);
assert.equal(/backdrop-filter:\s*(?!none)[a-z]/i.test(whyCss), false);
assert.equal(src.includes('sp-compass-why-list'), false);
assert.equal(src.includes("class: 'sp-compass-why is-line'"), false);
assert.ok(src.includes("widget_type || '').toLowerCase() === 'checklist'"));

console.log('compass why is one plain sentence per line, checklist stays off the desk');
