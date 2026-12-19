// 个人生活账：有牌价时本月支出、分类、趋势折成日元，并写出来源和取值时间。
// 没有牌价时日元、人民币、里拉各自成行。
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const rootDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
// 2026-11-16 动效阶段起看板进场走 motion.js 的 enter()，用到浏览器才有的 requestAnimationFrame；
// node 里补一个不回调的：这里只验数字和文字，动画不跑（回调了会在测试结束后去碰假节点）
globalThis.requestAnimationFrame ??= () => 0;

function installDom() {
  class Node {
    constructor(tag) {
      this.tagName = String(tag || 'div').toUpperCase();
      this.nodeType = 1;
      this.attributes = {};
      this.children = [];
      this.parentElement = null;
      this.style = {};
      this.dataset = {};
      this._listeners = {};
    }
    set className(v) { this.attributes.class = String(v ?? ''); }
    get className() { return this.attributes.class || ''; }
    setAttribute(k, v) { this.attributes[k] = String(v); }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k) ? this.attributes[k] : null; }
    append(...nodes) {
      for (const raw of nodes) {
        if (raw == null || raw === false) continue;
        const child = raw.nodeType ? raw : textNode(String(raw));
        child.parentElement = this;
        this.children.push(child);
      }
    }
    appendChild(n) { this.append(n); return n; }
    replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
    addEventListener(type, fn) { (this._listeners[type] ||= []).push(fn); }
    remove() {}
    get classList() {
      const read = () => new Set(this.className.split(/\s+/).filter(Boolean));
      const write = (set) => { this.className = [...set].join(' '); };
      return {
        add: (...names) => { const set = read(); names.forEach((x) => set.add(x)); write(set); },
        remove: (...names) => { const set = read(); names.forEach((x) => set.delete(x)); write(set); },
        contains: (name) => read().has(name),
        toggle: (name, force) => { const set = read(); const on = force ?? !set.has(name); if (on) set.add(name); else set.delete(name); write(set); return on; },
      };
    }
    contains(n) { return n === this || this.children.some((c) => c.contains(n)); }
    get textContent() {
      if (this.nodeType === 3) return this._text || '';
      return this.children.map((c) => c.textContent).join('');
    }
    set textContent(v) {
      this.children = [];
      if (v != null && v !== '') this.append(textNode(String(v)));
    }
    set innerHTML(v) { this._html = String(v ?? ''); }
    get innerHTML() { return this._html || ''; }
  }
  function textNode(s) {
    const n = new Node('#text');
    n.nodeType = 3;
    n._text = s;
    return n;
  }
  globalThis.document = {
    body: new Node('body'),
    createElement: (tag) => new Node(tag),
    createElementNS: (_ns, tag) => new Node(tag),
    createTextNode: (s) => textNode(String(s)),
    getElementById: () => null,
    querySelector: () => null,
    querySelectorAll: () => [],
    // 看数的页面现在在 document 上听弹层合上（切板寄存用）：假 document 也得有，不然一建页面就抛错
    addEventListener() {},
    removeEventListener() {},
  };
  globalThis.window = { addEventListener() {}, removeEventListener() {}, CSS: { supports: () => false } };
  globalThis.location = { search: '', hash: '#/space', pathname: '/' };
  globalThis.Node = Node;
}

function walk(node, pred, out = []) {
  if (node && node.nodeType === 1 && pred(node)) out.push(node);
  for (const child of node?.children || []) walk(child, pred, out);
  return out;
}

function byClass(root, cls) {
  return walk(root, (n) => (n.className || '').split(/\s+/).includes(cls));
}

installDom();
const { formatMoneyLines, formatLedgerAmount, presentFinite, normalizeObservatory } = await import('../hakoniwa/static/space/space-api.js');
const { createObservatoryView } = await import('../hakoniwa/static/space/observatory-view.js');

const MIXED = {
  personal_finance: {
    month_spent: null,
    month_spent_by_currency: { JPY: 69844, CNY: 298 },
    budget_total: 100000,
    budget_by_currency: { JPY: 100000 },
    budget_remaining: 30156,
    budget_remaining_by_currency: { JPY: 30156 },
    upcoming_subscriptions_total: null,
    upcoming_subscriptions_by_currency: { JPY: 1345.67, TRY: 1989.99 },
    daily_series: [
      { date: '2026-11-13', amount: 0, amounts: {}, label: '11/13 · ¥0' },
      {
        date: '2026-11-14',
        amount: 69844,
        amounts: { JPY: 69844, CNY: 298 },
        label: '11/14 · 69,844 日元 + 298 人民币（4笔）',
      },
    ],
    categories: [
      { name: '数码', currency: 'JPY', amount: 56000, ratio: 0.8021 },
      { name: '通讯订阅', currency: 'JPY', amount: 13244, ratio: 0.1896 },
      { name: '餐饮', currency: 'JPY', amount: 600, ratio: 0.0086 },
      { name: '其他', currency: 'CNY', amount: 298, ratio: 1 },
    ],
    fx: {
      ok: false,
      needed: true,
      note: '汇率暂时取不到，按币种分开',
      source_label: '',
      fetched_label: '',
      fetched_at: null,
    },
  },
  mercari_studio: {
    received_30d: 50000,
    in_transit_total: 0,
    shop: { orders: 1, mine: { profit_jpy: 8000, unassigned: { orders: 0 } }, cost: { known_orders: 1, missing_orders: 0 }, gaps: [] },
    daily_series: [
      { date: '2026-11-13', revenue: 0, count: 0, label: '' },
      { date: '2026-11-14', revenue: 50000, count: 1, label: '实收 ¥50,000 · 1 单' },
    ],
    funnel: [],
  },
  // 四本账（2026-11-15）：旧的「煤炉经营」入口落到合伙卡牌这本
  books: {
    partner: {
      book: '合伙卡牌',
      profit_jpy: 8000,
      received_30d: 50000,
      orders_30d: 1,
      spent_30d: 0,
      series: [
        { date: '2026-11-13', revenue: 0, count: 0, label: '' },
        { date: '2026-11-14', revenue: 50000, count: 1, label: '实收 ¥50,000 · 1 单' },
      ],
      categories: [],
      gaps: [],
    },
  },
};

test('金额按币种分行，只有日元时仍是一个日元数', () => {
  assert.equal(formatMoneyLines({ JPY: 69844 }), '¥69,844');
  assert.equal(formatMoneyLines({ JPY: 69844, CNY: 298 }), '69,844 日元\n298 人民币');
  assert.equal(formatMoneyLines({ TRY: 1989.99, JPY: 1345.67 }), '1,345.67 日元\n1,989.99 里拉');
  assert.equal(formatMoneyLines({ CNY: 298 }), '298 人民币');
  assert.equal(formatLedgerAmount(-298, 'CNY'), '-298 人民币');
  assert.equal(formatLedgerAmount(-600, 'JPY'), '-¥600');
  assert.ok(!formatMoneyLines({ JPY: 69844, CNY: 298 }).includes('70'));
  assert.ok(!formatMoneyLines({ CNY: 298 }).includes('¥'));
});

test('个人生活账页面把 298 人民币和日元分开，煤炉经营台仍是日元', () => {
  const norm = normalizeObservatory(MIXED);
  assert.equal(norm.personalFinance.series.at(-1).amount, 69844);
  assert.deepEqual(norm.personalFinance.series.at(-1).amounts, { JPY: 69844, CNY: 298 });
  assert.equal(norm.personalFinance.categories.find((c) => c.name === '其他').currency, 'CNY');

  const ledger = createObservatoryView({ snapshot: norm, initialBoard: 'ledger' });
  const spent = byClass(ledger.root, 'sp-kpi-tile').find((n) => n.textContent.includes('本月个人支出'));
  const spentValue = byClass(spent, 'sp-kpi-value')[0];
  assert.equal(spentValue.textContent, '69,844 日元\n298 人民币');
  assert.ok(spentValue.className.includes('is-split'));
  assert.ok(!spent.textContent.includes('占月度预算'));
  const rem = byClass(ledger.root, 'sp-kpi-tile').find((n) => n.textContent.includes('月度预算余量'));
  assert.equal(byClass(rem, 'sp-kpi-value')[0].textContent, '¥30,156');
  assert.ok(rem.textContent.includes('¥100,000'));
  assert.ok(!ledger.root.textContent.includes('23,749'));
  assert.ok(!ledger.root.textContent.includes('29,858'));

  const subs = byClass(ledger.root, 'sp-kpi-tile').find((n) => n.textContent.includes('个人固定订阅'));
  const subsValue = byClass(subs, 'sp-kpi-value')[0];
  assert.equal(subsValue.textContent, '1,345.67 日元\n1,989.99 里拉');

  const other = byClass(ledger.root, 'sp-bar-row').find((n) => n.textContent.includes('其他'));
  const digital = byClass(ledger.root, 'sp-bar-row').find((n) => n.textContent.includes('数码'));
  assert.ok(other.textContent.includes('298 人民币'));
  assert.ok(!other.textContent.includes('¥'));
  assert.ok(digital.textContent.includes('¥56,000'));

  const readout = byClass(ledger.root, 'sp-chart-readout')[0];
  assert.ok(readout.textContent.includes('69,844 日元'));
  assert.ok(readout.textContent.includes('298 人民币'));
  assert.ok(!ledger.root.textContent.includes('70,142'));
  assert.ok(!ledger.root.textContent.includes('70142'));
  assert.ok(!ledger.root.textContent.includes('¥298'));
  const failedNote = byClass(ledger.root, 'sp-fx-note')[0];
  assert.equal(failedNote.textContent, '汇率暂时取不到，按币种分开');
  assert.ok(!ledger.root.textContent.includes('欧洲央行'));

  const yenOnly = normalizeObservatory({
    personal_finance: {
      month_spent: 69844,
      month_spent_by_currency: { JPY: 69844 },
      budget_total: 100000,
      budget_by_currency: { JPY: 100000 },
      budget_remaining: 30156,
      budget_remaining_by_currency: { JPY: 30156 },
      upcoming_subscriptions_total: 1990,
      upcoming_subscriptions_by_currency: { JPY: 1990 },
      daily_series: [
        { date: '2026-11-13', amount: 0, amounts: {}, label: '11/13 · ¥0' },
        { date: '2026-11-14', amount: 69844, amounts: { JPY: 69844 }, label: '11/14 · ¥69,844（1笔）' },
      ],
      categories: [{ name: '数码', currency: 'JPY', amount: 69844, ratio: 1 }],
    },
  });
  const only = createObservatoryView({ snapshot: yenOnly, initialBoard: 'ledger' });
  const onlySpent = byClass(only.root, 'sp-kpi-value')[0];
  assert.equal(onlySpent.textContent, '¥69,844');
  assert.ok(!onlySpent.className.includes('is-split'));
  assert.ok(only.root.textContent.includes('占月度预算 70%'));
  const onlyRem = byClass(only.root, 'sp-kpi-tile').find((n) => n.textContent.includes('月度预算余量'));
  assert.equal(byClass(onlyRem, 'sp-kpi-value')[0].textContent, '¥30,156');
  assert.ok(onlyRem.textContent.includes('¥100,000'));
  assert.ok(!only.root.textContent.includes('人民币'));
  assert.ok(!only.root.textContent.includes('里拉'));
  assert.equal(byClass(only.root, 'sp-fx-note').length, 0);

  // 旧数据只有一个日元合计、分类上没有币种字段：仍然是一个日元数
  const legacy = normalizeObservatory({
    personal_finance: {
      month_spent: 1280,
      budget_total: 45000,
      budget_remaining: 43720,
      upcoming_subscriptions_total: 580,
      daily_series: [
        { date: '2026-11-13', amount: 0, label: '11/13 · ¥0' },
        { date: '2026-11-14', amount: 1280, label: '11/14 · ¥1,280（1笔）' },
      ],
      categories: [{ name: '餐饮', amount: 1280, ratio: 1 }],
    },
  });
  const legacyView = createObservatoryView({ snapshot: legacy, initialBoard: 'ledger' });
  assert.equal(byClass(legacyView.root, 'sp-kpi-value')[0].textContent, '¥1,280');
  assert.equal(byClass(legacyView.root, 'sp-kpi-value')[2].textContent, '¥580');
  assert.ok(byClass(legacyView.root, 'sp-bar-row')[0].textContent.includes('¥1,280'));
  assert.ok(!legacyView.root.textContent.includes('人民币'));

  const folded = normalizeObservatory({
    personal_finance: {
      month_spent: 76251,
      month_spent_in_jpy: true,
      currency: 'JPY',
      month_spent_by_currency: { JPY: 69844, CNY: 298 },
      budget_total: 100000,
      budget_by_currency: { JPY: 100000 },
      budget_remaining: 30156,
      budget_remaining_by_currency: { JPY: 30156 },
      upcoming_subscriptions_total: null,
      upcoming_subscriptions_by_currency: { JPY: 1345.67, TRY: 1989.99 },
      daily_series: [
        { date: '2026-11-13', amount: 0, amounts: {}, label: '11/13 · ¥0' },
        { date: '2026-11-14', amount: 76251, amounts: { JPY: 76251 }, label: '11/14 · ¥76,251（4笔）' },
      ],
      categories: [
        { name: '数码', currency: 'JPY', amount: 56000, ratio: 0.7344 },
        { name: '通讯订阅', currency: 'JPY', amount: 13244, ratio: 0.1737 },
        { name: '其他', currency: 'JPY', amount: 6407, ratio: 0.084 },
        { name: '餐饮', currency: 'JPY', amount: 600, ratio: 0.0079 },
      ],
      fx: {
        ok: true,
        needed: true,
        note: '人民币按今天的公开中间价折成日元',
        source_label: '欧洲央行',
        fetched_label: '今天 03:20',
        fetched_at: '2026-11-14T03:20:00+09:00',
      },
    },
    mercari_studio: MIXED.mercari_studio,
  });
  assert.equal(folded.personalFinance.monthSpentInJpy, true);
  assert.equal(folded.personalFinance.currency, 'JPY');
  assert.equal(folded.personalFinance.fx.sourceLabel, '欧洲央行');
  assert.equal(folded.personalFinance.fx.fetchedLabel, '今天 03:20');
  assert.equal(folded.personalFinance.fx.fetchedAt, '2026-11-14T03:20:00+09:00');
  const foldedView = createObservatoryView({ snapshot: folded, initialBoard: 'ledger' });
  const foldedSpent = byClass(foldedView.root, 'sp-kpi-tile').find((n) => n.textContent.includes('本月个人支出'));
  const foldedRem = byClass(foldedView.root, 'sp-kpi-tile').find((n) => n.textContent.includes('月度预算余量'));
  // 接口余量仍是只扣日元的 30,156。页面要改用折算后的 76,251，余量 23,749，三者相加对得上。
  assert.equal(byClass(foldedSpent, 'sp-kpi-value')[0].textContent, '¥76,251');
  assert.equal(byClass(foldedRem, 'sp-kpi-value')[0].textContent, '¥23,749');
  assert.ok(foldedRem.textContent.includes('¥100,000'));
  assert.ok(foldedSpent.textContent.includes('占月度预算 76%'));
  assert.ok(!foldedView.root.textContent.includes('30,156'));
  assert.ok(!foldedView.root.textContent.includes('29,858'));
  const foldedOther = byClass(foldedView.root, 'sp-bar-row').find((n) => n.textContent.includes('其他'));
  assert.ok(foldedOther.textContent.includes('¥6,407'));
  assert.ok(!foldedOther.textContent.includes('298'));
  const foldedReadout = byClass(foldedView.root, 'sp-chart-readout')[0];
  assert.ok(foldedReadout.textContent.includes('¥76,251'));
  assert.ok(!foldedReadout.textContent.includes('298 人民币'));
  const foldedNote = byClass(foldedView.root, 'sp-fx-note')[0];
  assert.equal(foldedNote.textContent, '人民币按今天的公开中间价折成日元 · 欧洲央行 · 今天 03:20');
  assert.ok(!foldedView.root.textContent.includes('70,142'));
  const foldedSubs = byClass(foldedView.root, 'sp-kpi-tile').find((n) => n.textContent.includes('个人固定订阅'));
  assert.equal(byClass(foldedSubs, 'sp-kpi-value')[0].textContent, '1,345.67 日元\n1,989.99 里拉');

  const mercari = createObservatoryView({ snapshot: norm, initialBoard: 'mercari' });
  assert.equal(mercari.root.dataset.track, 'partner');
  assert.ok(mercari.root.textContent.includes('¥8,000'));
  assert.ok(mercari.root.textContent.includes('¥50,000'));
  assert.ok(!mercari.root.textContent.includes('人民币'));
  assert.ok(!mercari.root.textContent.includes('里拉'));
});

test('汇率还在取的时候不说取不到，余量仍按币种分开', () => {
  const norm = normalizeObservatory({
    personal_finance: {
      month_spent: null,
      month_spent_by_currency: { JPY: 69844, CNY: 298 },
      budget_total: 100000,
      budget_by_currency: { JPY: 100000 },
      budget_remaining: 30156,
      budget_remaining_by_currency: { JPY: 30156 },
      fx: {
        ok: false,
        needed: true,
        loading: true,
        state: 'loading',
        note: '汇率暂时取不到，按币种分开',
      },
    },
  });
  assert.equal(norm.personalFinance.fx.loading, true);
  const view = createObservatoryView({ snapshot: norm, initialBoard: 'ledger' });
  const note = byClass(view.root, 'sp-fx-note')[0];
  assert.equal(note.textContent, '正在获取最新汇率，暂按币种分开显示');
  assert.ok(!view.root.textContent.includes('取不到'));
  const spent = byClass(view.root, 'sp-kpi-tile').find((n) => n.textContent.includes('本月个人支出'));
  assert.equal(byClass(spent, 'sp-kpi-value')[0].textContent, '69,844 日元\n298 人民币');
  const rem = byClass(view.root, 'sp-kpi-tile').find((n) => n.textContent.includes('月度预算余量'));
  assert.equal(byClass(rem, 'sp-kpi-value')[0].textContent, '¥30,156');
  assert.ok(!view.root.textContent.includes('23,749'));
  assert.ok(!view.root.textContent.includes('29,858'));
  assert.ok(!spent.textContent.includes('占月度预算'));
});

test('过期牌价继续折成日元，小字写取值时间', () => {
  const norm = normalizeObservatory({
    personal_finance: {
      month_spent: 76251,
      month_spent_by_currency: { JPY: 69844, CNY: 298 },
      budget_total: 100000,
      budget_by_currency: { JPY: 100000 },
      budget_remaining: 30156,
      budget_remaining_by_currency: { JPY: 30156 },
      fx: {
        ok: true,
        needed: true,
        stale: false,
        loading: false,
        note: '人民币按11月13日的公开中间价折成日元',
        source_label: '欧洲央行',
        fetched_label: '11月13日 21:00',
        fetched_at: '2026-11-13T21:00:00+09:00',
      },
    },
  });
  const view = createObservatoryView({ snapshot: norm, initialBoard: 'ledger' });
  const note = byClass(view.root, 'sp-fx-note')[0];
  assert.equal(note.textContent, '人民币按11月13日的公开中间价折成日元 · 欧洲央行 · 11月13日 21:00');
  assert.ok(!view.root.textContent.includes('取不到'));
  const rem = byClass(view.root, 'sp-kpi-tile').find((n) => n.textContent.includes('月度预算余量'));
  assert.equal(byClass(rem, 'sp-kpi-value')[0].textContent, '¥23,749');
  assert.equal(byClass(view.root, 'sp-kpi-value')[0].textContent, '¥76,251');

  const failedStale = normalizeObservatory({
    personal_finance: {
      month_spent: 76251,
      month_spent_by_currency: { JPY: 69844, CNY: 298 },
      budget_total: 100000,
      budget_by_currency: { JPY: 100000 },
      budget_remaining: 23749,
      budget_remaining_by_currency: { JPY: 23749 },
      fx: {
        ok: true,
        needed: true,
        stale: true,
        note: '人民币按11月13日的公开中间价折成日元（这是最近一次取到的牌价，此刻取不到新的）',
        source_label: '欧洲央行',
        fetched_label: '11月13日 21:00',
      },
    },
  });
  const staleView = createObservatoryView({ snapshot: failedStale, initialBoard: 'ledger' });
  const staleNote = byClass(staleView.root, 'sp-fx-note')[0];
  assert.ok(staleNote.textContent.includes('最近一次'));
  assert.ok(staleNote.textContent.includes('11月13日 21:00'));
  const staleRem = byClass(staleView.root, 'sp-kpi-tile').find((n) => n.textContent.includes('月度预算余量'));
  assert.equal(byClass(staleRem, 'sp-kpi-value')[0].textContent, '¥23,749');
});

test('预算里有这张牌价盖不住的币时，同排支出、预算、余量都按原币', () => {
  const finance = {
    month_spent: null,
    month_spent_by_currency: { JPY: 69844, CNY: 298 },
    budget_total: null,
    budget_by_currency: { JPY: 100000, TRY: 50 },
    budget_remaining: null,
    budget_remaining_by_currency: { JPY: 30156, TRY: 50 },
    daily_series: [
      { date: '2026-11-13', amount: 0, amounts: {}, label: '11/13 · ¥0' },
      { date: '2026-11-14', amount: 76251, amounts: { JPY: 76251 }, label: '11/14 · ¥76,251（4笔）' },
    ],
    categories: [
      { name: '其他', currency: 'JPY', amount: 6407, ratio: 0.084 },
    ],
    fx: {
      ok: true,
      needed: true,
      note: '人民币按今天的公开中间价折成日元',
      source_label: '欧洲央行',
      fetched_label: '今天 03:20',
    },
  };
  const view = createObservatoryView({
    snapshot: normalizeObservatory({ personal_finance: finance }),
    initialBoard: 'ledger',
  });
  const spent = byClass(view.root, 'sp-kpi-tile').find((n) => n.textContent.includes('本月个人支出'));
  const rem = byClass(view.root, 'sp-kpi-tile').find((n) => n.textContent.includes('月度预算余量'));
  assert.equal(byClass(spent, 'sp-kpi-value')[0].textContent, '69,844 日元\n298 人民币');
  assert.equal(byClass(rem, 'sp-kpi-value')[0].textContent, '30,156 日元\n50 里拉');
  assert.ok(rem.textContent.includes('100,000 日元'));
  assert.ok(rem.textContent.includes('50 里拉'));
  assert.ok(!spent.textContent.includes('占月度预算'));
  assert.ok(!spent.textContent.includes('76,251'));
  assert.ok(!rem.textContent.includes('76,251'));
  assert.ok(!view.root.textContent.includes('23,749'));
  assert.ok(!view.root.textContent.includes('29,858'));
  // 支出币种仍有牌价：分类和趋势继续用日元，只有预算这一排退回原币。
  const other = byClass(view.root, 'sp-bar-row').find((n) => n.textContent.includes('其他'));
  assert.ok(other.textContent.includes('¥6,407'));
  assert.ok(byClass(view.root, 'sp-chart-readout')[0].textContent.includes('¥76,251'));

  // 就算接口仍塞来折算支出，这一排也不跟余量混用两把尺子。
  const stale = createObservatoryView({
    snapshot: normalizeObservatory({
      personal_finance: { ...finance, month_spent: 76251, daily_series: [], categories: [] },
    }),
    initialBoard: 'ledger',
  });
  const staleSpent = byClass(stale.root, 'sp-kpi-tile').find((n) => n.textContent.includes('本月个人支出'));
  const staleRem = byClass(stale.root, 'sp-kpi-tile').find((n) => n.textContent.includes('月度预算余量'));
  assert.equal(byClass(staleSpent, 'sp-kpi-value')[0].textContent, '69,844 日元\n298 人民币');
  assert.equal(byClass(staleRem, 'sp-kpi-value')[0].textContent, '30,156 日元\n50 里拉');
  assert.ok(!stale.root.textContent.includes('76,251'));
  assert.ok(!stale.root.textContent.includes('23,749'));
});

test('外币预算折成日元后，支出、预算、余量同一排对得上', () => {
  const norm = normalizeObservatory({
    personal_finance: {
      month_spent: 76251,
      month_spent_by_currency: { JPY: 69844, CNY: 298 },
      budget_total: 101500,
      budget_by_currency: { JPY: 101500 },
      budget_remaining: 80000,
      budget_remaining_by_currency: { JPY: 80000 },
      fx: {
        ok: true,
        needed: true,
        note: '人民币按今天的公开中间价折成日元',
        source_label: '欧洲央行',
        fetched_label: '今天 03:20',
      },
    },
  });
  const view = createObservatoryView({ snapshot: norm, initialBoard: 'ledger' });
  const spent = byClass(view.root, 'sp-kpi-tile').find((n) => n.textContent.includes('本月个人支出'));
  const rem = byClass(view.root, 'sp-kpi-tile').find((n) => n.textContent.includes('月度预算余量'));
  assert.equal(byClass(spent, 'sp-kpi-value')[0].textContent, '¥76,251');
  assert.equal(byClass(rem, 'sp-kpi-value')[0].textContent, '¥25,249');
  assert.ok(rem.textContent.includes('¥101,500'));
  assert.ok(spent.textContent.includes('占月度预算 75%'));
  assert.ok(!view.root.textContent.includes('80,000'));
});

test('折算成功时零和负数仍用日元，空的合计不当成零', () => {
  // Number(null) === 0。缺的合计不能走这条路，否则会和真正的 0 日元混在一起。
  assert.equal(Number(null), 0);
  assert.equal(presentFinite(null), null);
  assert.equal(presentFinite(undefined), null);
  assert.equal(presentFinite(''), null);
  assert.equal(presentFinite('  '), null);
  assert.equal(presentFinite(0), 0);
  assert.equal(presentFinite(-6407), -6407);
  assert.equal(presentFinite('0'), 0);

  const fx = {
    ok: true,
    needed: true,
    note: '人民币按今天的公开中间价折成日元',
    source_label: '欧洲央行',
    fetched_label: '今天 03:20',
  };
  const open = (personal) => createObservatoryView({
    snapshot: normalizeObservatory({ personal_finance: { ...personal, fx } }),
    initialBoard: 'ledger',
  });
  const spentOf = (view) => {
    const spent = byClass(view.root, 'sp-kpi-tile').find((n) => n.textContent.includes('本月个人支出'));
    return { tile: spent, value: byClass(spent, 'sp-kpi-value')[0].textContent };
  };
  const remOf = (view) => {
    const rem = byClass(view.root, 'sp-kpi-tile').find((n) => n.textContent.includes('月度预算余量'));
    return { tile: rem, value: byClass(rem, 'sp-kpi-value')[0].textContent };
  };

  // 原币对冲成 0 日元。接口余量若只扣了里面的 1,000 日元会是 99,000；同排要按 0 重算成 100,000。
  const zeroNorm = normalizeObservatory({
    personal_finance: {
      month_spent: 0,
      month_spent_by_currency: { JPY: 1000, CNY: -46.51 },
      budget_total: 100000,
      budget_by_currency: { JPY: 100000 },
      budget_remaining: 99000,
      budget_remaining_by_currency: { JPY: 99000 },
      fx,
    },
  });
  assert.equal(zeroNorm.personalFinance.monthSpent, 0);
  const zero = createObservatoryView({ snapshot: zeroNorm, initialBoard: 'ledger' });
  const zeroSpent = spentOf(zero);
  const zeroRem = remOf(zero);
  assert.equal(zeroSpent.value, '¥0');
  assert.equal(zeroRem.value, '¥100,000');
  assert.ok(zeroRem.tile.textContent.includes('¥100,000'));
  assert.ok(zeroSpent.tile.textContent.includes('占月度预算 0%'));
  assert.ok(!zeroSpent.value.includes('1,000'));
  assert.ok(!zero.root.textContent.includes('46.51'));
  assert.ok(!zero.root.textContent.includes('99,000'));
  assert.ok(!zero.root.textContent.includes('99000'));

  // -6,407 日元支出，余量是 100,000 − (−6,407) = 106,407。不能退回显示 -298 人民币。
  const negNorm = normalizeObservatory({
    personal_finance: {
      month_spent: -6407,
      month_spent_by_currency: { CNY: -298 },
      budget_total: 100000,
      budget_by_currency: { JPY: 100000 },
      budget_remaining: 100298,
      budget_remaining_by_currency: { JPY: 100298 },
      fx,
    },
  });
  assert.equal(negNorm.personalFinance.monthSpent, -6407);
  const neg = createObservatoryView({ snapshot: negNorm, initialBoard: 'ledger' });
  const negSpent = spentOf(neg);
  const negRem = remOf(neg);
  assert.equal(negSpent.value, '-¥6,407');
  assert.equal(negRem.value, '¥106,407');
  assert.ok(negRem.tile.textContent.includes('¥100,000'));
  assert.ok(negSpent.tile.textContent.includes('占月度预算 -6%'));
  assert.ok(!negSpent.value.includes('人民币'));
  assert.ok(!neg.root.textContent.includes('100,298'));
  assert.ok(!neg.root.textContent.includes('100298'));

  // 没设预算：折成的 0 和负数仍是日元，不退回原币。
  const aloneZero = open({
    month_spent: 0,
    month_spent_by_currency: { JPY: 1000, CNY: -46.51 },
    budget_total: 0,
    budget_by_currency: {},
    budget_remaining: null,
    budget_remaining_by_currency: {},
  });
  const aloneZeroSpent = spentOf(aloneZero);
  assert.equal(aloneZeroSpent.value, '¥0');
  assert.ok(aloneZero.root.textContent.includes('弹性记录'));
  assert.ok(!aloneZeroSpent.tile.textContent.includes('占月度预算'));
  assert.ok(!aloneZero.root.textContent.includes('1,000'));
  assert.ok(!aloneZero.root.textContent.includes('46.51'));

  const aloneNeg = open({
    month_spent: -6407,
    month_spent_by_currency: { CNY: -298 },
    budget_total: 0,
    budget_by_currency: {},
    budget_remaining: null,
  });
  const aloneNegSpent = spentOf(aloneNeg);
  assert.equal(aloneNegSpent.value, '-¥6,407');
  assert.ok(aloneNeg.root.textContent.includes('弹性记录'));
  assert.ok(!aloneNegSpent.value.includes('人民币'));
  assert.ok(!aloneNegSpent.tile.textContent.includes('占月度预算'));

  // 合计缺失：即使牌价状态是成功、预算已经是日元，也不能把空值显示成 ¥0 再把余量改成整笔预算。
  for (const monthSpent of [null, '', '  ']) {
    const missingNorm = normalizeObservatory({
      personal_finance: {
        month_spent: monthSpent,
        month_spent_by_currency: { JPY: 69844, CNY: 298 },
        budget_total: 100000,
        budget_by_currency: { JPY: 100000 },
        budget_remaining: 30156,
        budget_remaining_by_currency: { JPY: 30156 },
        fx,
      },
    });
    assert.equal(missingNorm.personalFinance.monthSpent, null);
    const missing = createObservatoryView({ snapshot: missingNorm, initialBoard: 'ledger' });
    const missingSpent = spentOf(missing);
    const missingRem = remOf(missing);
    assert.equal(missingSpent.value, '69,844 日元\n298 人民币');
    assert.equal(missingRem.value, '¥30,156');
    assert.ok(!missingSpent.tile.textContent.includes('占月度预算'));
    assert.ok(!missingSpent.value.includes('¥0'));
  }

  const aloneMissingNorm = normalizeObservatory({
    personal_finance: {
      month_spent: null,
      month_spent_by_currency: { CNY: -298 },
      budget_total: 0,
      budget_by_currency: {},
      budget_remaining: null,
      fx,
    },
  });
  assert.equal(aloneMissingNorm.personalFinance.monthSpent, null);
  const aloneMissing = createObservatoryView({ snapshot: aloneMissingNorm, initialBoard: 'ledger' });
  assert.equal(spentOf(aloneMissing).value, '-298 人民币');
  assert.ok(!spentOf(aloneMissing).value.includes('¥'));

  // 视图自己拿到的就是空合计，不经过再一次 Number。
  const direct = createObservatoryView({
    snapshot: {
      personalFinance: {
        monthSpent: null,
        monthSpentByCurrency: { JPY: 69844, CNY: 298 },
        budgetTotal: 100000,
        budgetByCurrency: { JPY: 100000 },
        budgetRemaining: 30156,
        budgetRemainingByCurrency: { JPY: 30156 },
        fx: {
          ok: true,
          needed: true,
          note: '人民币按今天的公开中间价折成日元',
          sourceLabel: '欧洲央行',
          fetchedLabel: '今天 03:20',
        },
        series: [],
        categories: [],
      },
    },
    initialBoard: 'ledger',
  });
  assert.equal(spentOf(direct).value, '69,844 日元\n298 人民币');
  assert.equal(remOf(direct).value, '¥30,156');
  assert.ok(!spentOf(direct).tile.textContent.includes('占月度预算'));
});

test('订阅折成了，没折成的人民币支出不能当成日元', () => {
  // 本月只花了 298 人民币，预算 100,000 日元。人民币没有牌价，美元订阅折成了 1,500 日元。
  // 全局汇率是成功的，但 month_spent 仍是 298 人民币，不是 298 日元。余量保持 100,000。
  const finance = {
    month_spent: 298,
    month_spent_folded: false,
    currency: 'CNY',
    month_spent_by_currency: { CNY: 298 },
    budget_total: 100000,
    budget_by_currency: { JPY: 100000 },
    budget_remaining: 100000,
    budget_remaining_by_currency: { JPY: 100000 },
    upcoming_subscriptions_total: 1500,
    upcoming_subscriptions_by_currency: { JPY: 1500 },
    daily_series: [
      { date: '2026-11-13', amount: 0, amounts: {}, label: '11/13 · ¥0' },
      { date: '2026-11-14', amount: 298, amounts: { CNY: 298 }, label: '11/14 · 298 人民币（1笔）' },
    ],
    categories: [{ name: '其他', currency: 'CNY', amount: 298, ratio: 1 }],
    fx: {
      ok: true,
      needed: true,
      note: '美元按今天的公开中间价折成日元',
      source_label: '欧洲央行',
      fetched_label: '今天 03:20',
    },
  };
  const norm = normalizeObservatory({ personal_finance: finance });
  assert.equal(norm.personalFinance.monthSpentFolded, false);
  assert.equal(norm.personalFinance.monthSpent, 298);
  const view = createObservatoryView({ snapshot: norm, initialBoard: 'ledger' });
  const spent = byClass(view.root, 'sp-kpi-tile').find((n) => n.textContent.includes('本月个人支出'));
  const rem = byClass(view.root, 'sp-kpi-tile').find((n) => n.textContent.includes('月度预算余量'));
  const subs = byClass(view.root, 'sp-kpi-tile').find((n) => n.textContent.includes('个人固定订阅'));
  assert.equal(byClass(spent, 'sp-kpi-value')[0].textContent, '298 人民币');
  assert.equal(byClass(rem, 'sp-kpi-value')[0].textContent, '¥100,000');
  assert.ok(rem.textContent.includes('¥100,000'));
  assert.equal(byClass(subs, 'sp-kpi-value')[0].textContent, '¥1,500');
  assert.ok(!spent.textContent.includes('占月度预算'));
  assert.ok(!view.root.textContent.includes('99,702'));
  assert.ok(!view.root.textContent.includes('99702'));
  assert.ok(!view.root.textContent.includes('¥298'));
  const other = byClass(view.root, 'sp-bar-row').find((n) => n.textContent.includes('其他'));
  assert.ok(other.textContent.includes('298 人民币'));
  const readout = byClass(view.root, 'sp-chart-readout')[0];
  assert.ok(readout.textContent.includes('298 人民币'));
  assert.ok(!readout.textContent.includes('¥298'));
  assert.equal(byClass(view.root, 'sp-fx-note')[0].textContent, '美元按今天的公开中间价折成日元 · 欧洲央行 · 今天 03:20');

  // 标记明确说没折成，就算合计数字和原币不同，也不许把这个数印成日元。
  const flagged = normalizeObservatory({
    personal_finance: {
      ...finance,
      month_spent: 6407,
      month_spent_folded: false,
      daily_series: [],
      categories: [],
    },
  });
  assert.equal(flagged.personalFinance.monthSpentFolded, false);
  const flaggedView = createObservatoryView({ snapshot: flagged, initialBoard: 'ledger' });
  const flaggedSpent = byClass(flaggedView.root, 'sp-kpi-tile').find((n) => n.textContent.includes('本月个人支出'));
  assert.equal(byClass(flaggedSpent, 'sp-kpi-value')[0].textContent, '298 人民币');
  assert.ok(!flaggedSpent.textContent.includes('占月度预算'));
  assert.ok(!flaggedView.root.textContent.includes('6,407'));
  assert.ok(!flaggedView.root.textContent.includes('93,593'));

  // 旧数据没带标记：单一外币且合计等于这笔原币，同样不能当成日元。
  const unmarkedFinance = { ...finance, daily_series: [], categories: [] };
  delete unmarkedFinance.month_spent_folded;
  const unmarked = normalizeObservatory({ personal_finance: unmarkedFinance });
  assert.equal(unmarked.personalFinance.monthSpentFolded, null);
  const unmarkedView = createObservatoryView({ snapshot: unmarked, initialBoard: 'ledger' });
  const unmarkedSpent = byClass(unmarkedView.root, 'sp-kpi-tile').find((n) => n.textContent.includes('本月个人支出'));
  assert.equal(byClass(unmarkedSpent, 'sp-kpi-value')[0].textContent, '298 人民币');
  assert.ok(!unmarkedSpent.textContent.includes('占月度预算'));
  assert.ok(!unmarkedView.root.textContent.includes('99,702'));

  // 没设预算时也不能因为订阅折成了，就把 298 人民币印成 ¥298。
  const alone = createObservatoryView({
    snapshot: normalizeObservatory({
      personal_finance: {
        ...finance,
        budget_total: 0,
        budget_by_currency: {},
        budget_remaining: null,
        budget_remaining_by_currency: {},
        daily_series: [],
        categories: [],
      },
    }),
    initialBoard: 'ledger',
  });
  const aloneSpent = byClass(alone.root, 'sp-kpi-tile').find((n) => n.textContent.includes('本月个人支出'));
  assert.equal(byClass(aloneSpent, 'sp-kpi-value')[0].textContent, '298 人民币');
  assert.ok(alone.root.textContent.includes('弹性记录'));
  assert.ok(!aloneSpent.textContent.includes('¥'));

  // 标记说已经折成，汇率恰好 1 时仍按日元。不能只凭「数字和原币一样」退回。
  const oneToOne = createObservatoryView({
    snapshot: normalizeObservatory({
      personal_finance: {
        ...finance,
        month_spent_folded: true,
        daily_series: [],
        categories: [],
      },
    }),
    initialBoard: 'ledger',
  });
  const oneSpent = byClass(oneToOne.root, 'sp-kpi-tile').find((n) => n.textContent.includes('本月个人支出'));
  const oneRem = byClass(oneToOne.root, 'sp-kpi-tile').find((n) => n.textContent.includes('月度预算余量'));
  assert.equal(byClass(oneSpent, 'sp-kpi-value')[0].textContent, '¥298');
  assert.equal(byClass(oneRem, 'sp-kpi-value')[0].textContent, '¥99,702');
  assert.ok(oneSpent.textContent.includes('占月度预算 0%'));
});

function unconvertedCnySeries() {
  const days = [];
  const end = Date.UTC(2026, 10, 14);
  for (let back = 29; back >= 0; back -= 1) {
    const iso = new Date(end - back * 86400000).toISOString().slice(0, 10);
    const md = `${iso.slice(5, 7)}/${iso.slice(8, 10)}`;
    const spend = iso === '2026-11-14';
    days.push({
      date: iso,
      amount: spend ? 298 : 0,
      amounts: spend ? { CNY: 298 } : {},
      count: spend ? 1 : 0,
      label: spend ? `${md} · 298 人民币（1笔）` : `${md} · ¥0`,
      ref: { kind: 'personal_finance', id: iso },
    });
  }
  return days;
}

// 没有牌价时的个人账形状。测试自己带这份，不从截图脚本注入。
const LEDGER_UNCONVERTED_PERSONAL = {
  owner: '个人',
  currency: 'CNY',
  month_spent: null,
  month_spent_folded: false,
  month_spent_in_jpy: false,
  expense_note: '人民币支出尚未折算，没有算进日元预算',
  month_spent_by_currency: { CNY: 298 },
  budget_total: 100000,
  budget_by_currency: { JPY: 100000 },
  budget_remaining: null,
  budget_remaining_by_currency: { JPY: 100000 },
  upcoming_subscriptions_total: 1500,
  upcoming_subscriptions_by_currency: { JPY: 1500 },
  subscriptions: [{
    service: 'Extra',
    plan: '月付',
    amount: 10,
    currency: 'USD',
    period: 'month',
    monthly: 10,
    monthly_jpy: 1500,
    next_renewal: null,
  }],
  daily_series: unconvertedCnySeries(),
  categories: [{
    name: '其他',
    currency: 'CNY',
    amount: 298,
    ratio: 1,
    ref: { kind: 'personal_finance', id: 'category:其他' },
  }],
  fx: {
    ok: true,
    needed: true,
    loading: false,
    state: 'ok',
    stale: false,
    base: 'JPY',
    note: '美元按今天的公开中间价折成日元',
    source_label: '欧洲央行',
    fetched_label: '今天 03:20',
    fetched_at: '2026-11-14T03:20:00+09:00',
    rate_date: '2026-11-14',
    currencies: ['USD'],
  },
};

function cnyOnlyPayload() {
  const fromBackend = process.env.LEDGER_BACKEND_PAYLOAD;
  if (fromBackend && fs.existsSync(fromBackend)) return JSON.parse(fs.readFileSync(fromBackend, 'utf8'));
  return LEDGER_UNCONVERTED_PERSONAL;
}

function ledgerFacts(personalFinance) {
  const norm = normalizeObservatory({
    personal_finance: personalFinance,
    mercari_studio: MIXED.mercari_studio,
  });
  const ledger = createObservatoryView({ snapshot: norm, initialBoard: 'ledger' });
  const tile = (label) => byClass(ledger.root, 'sp-kpi-tile').find((n) => n.textContent.includes(label));
  const spent = tile('本月个人支出');
  const remaining = tile('月度预算余量');
  const subs = tile('个人固定订阅');
  return {
    spent: byClass(spent, 'sp-kpi-value')[0].textContent,
    spentSub: byClass(spent, 'sp-kpi-sub')[0].textContent,
    remaining: byClass(remaining, 'sp-kpi-value')[0].textContent,
    remainingSub: byClass(remaining, 'sp-kpi-sub')[0].textContent,
    subs: byClass(subs, 'sp-kpi-value')[0].textContent,
    note: (byClass(ledger.root, 'sp-fx-note')[0] || { textContent: '' }).textContent,
    readout: byClass(ledger.root, 'sp-chart-readout')[0].textContent,
    category: byClass(ledger.root, 'sp-bar-row').find((n) => n.textContent.includes('其他')).textContent,
    page: ledger.root.textContent,
    monthSpentInJpy: norm.personalFinance.monthSpentInJpy,
    budgetRemaining: norm.personalFinance.budgetRemaining,
  };
}

test('真实返回的人民币支出，首屏写人民币和尚未折算', () => {
  // 跟 _build_personal_finance 同一份：合计和余量是空的，不是 298 和 100000。
  // 环境变量里有后端刚算出来的 JSON 时用那一份，否则用截图脚本注入的同一份。
  const finance = cnyOnlyPayload();
  assert.equal(finance.month_spent, null);
  assert.equal(finance.budget_remaining, null);
  assert.equal(finance.month_spent_in_jpy, false);
  assert.equal(finance.month_spent_folded, false);
  assert.equal(finance.currency, 'CNY');
  assert.equal(finance.expense_note, '人民币支出尚未折算，没有算进日元预算');
  assert.equal(Number(finance.month_spent_by_currency.CNY), 298);
  assert.equal(Number(finance.budget_by_currency.JPY), 100000);
  assert.equal(Number(finance.budget_remaining_by_currency.JPY), 100000);
  assert.equal(finance.daily_series.length, 30);
  const spendDay = finance.daily_series.find((d) => Number(d.amount) !== 0);
  assert.equal(Number(spendDay.amounts.CNY), 298);
  assert.equal(spendDay.amounts.JPY, undefined);

  const facts = ledgerFacts(finance);
  assert.equal(facts.monthSpentInJpy, false);
  assert.equal(facts.budgetRemaining, null);
  assert.equal(facts.spent, '298 人民币');
  assert.equal(facts.spentSub, '还没折成日元');
  assert.equal(facts.remaining, '尚未折算');
  assert.equal(facts.remainingSub, '总预算 ¥100,000 · 还没折进来');
  assert.equal(facts.subs, '¥1,500');
  assert.equal(facts.note, '人民币支出尚未折算，没有算进日元预算 · 美元按今天的公开中间价折成日元 · 欧洲央行 · 今天 03:20');
  assert.ok(facts.readout.includes('298 人民币'));
  assert.ok(!facts.readout.includes('暂无波动'));
  assert.ok(!facts.readout.includes('¥298'));
  assert.ok(facts.category.includes('298 人民币'));
  assert.ok(!facts.category.includes('¥'));
  assert.ok(!facts.page.includes('¥298'));
  assert.ok(!facts.page.includes('298 日元'));
  assert.ok(!facts.page.includes('99,702'));
  assert.ok(!facts.page.includes('99702'));
  assert.ok(!facts.page.includes('占月度预算'));
  assert.ok(!facts.remaining.includes('100'));
  assert.ok(!facts.remaining.includes('¥'));
});

test('分行只靠换行，不加底色和边框', () => {
  const css = fs.readFileSync(path.join(rootDir, 'hakoniwa/static/space/space.css'), 'utf8');
  const clear = fs.readFileSync(path.join(rootDir, 'hakoniwa/static/space/space-clear.css'), 'utf8');
  const block = css.match(/\.sp-kpi-value\.is-split[\s\S]*?\{[^}]*\}/);
  assert.ok(block, '缺少分行样式');
  assert.match(block[0], /white-space:\s*pre-line/);
  assert.ok(!/background\s*:/.test(block[0]));
  assert.ok(!/border\s*:/.test(block[0]));
  assert.match(clear, /\.hk-space-root \.sp-kpi-tile[\s\S]*?background:\s*transparent/);
});

test('经济页近期流水明细随账本渲染，并支持无日元错混的正负金额展示', () => {
  const sample = {
    personal_finance: {
      ...MIXED.personal_finance,
      recent_items: [
        {
          id: '4941',
          ref: { kind: 'personal_finance', id: '4941' },
          on_date: '2026-11-14',
          direction: '支出',
          amount: 614,
          currency: 'JPY',
          category: '餐饮',
          merchant: 'まいばすけっと',
          note: '店舗決済',
          book: '个人收支',
          book_by: 'rule',
          void_reason: '',
        },
        {
          id: '3118',
          ref: { kind: 'personal_finance', id: '3118' },
          on_date: '2026-11-12',
          direction: '支出',
          amount: 298,
          currency: 'CNY',
          category: '其他',
          merchant: '企业微信',
          note: '',
          book: '个人收支',
          book_by: 'rule',
          void_reason: '',
        },
      ],
    },
    mercari_studio: MIXED.mercari_studio,
    books: {
      partner: {
        book: '合伙卡牌',
        recent_items: [
          {
            id: '9421',
            ref: { kind: 'book_partner', id: '9421' },
            on_date: '2026-11-15',
            direction: '支出',
            amount: 12000,
            currency: 'JPY',
            category: '公司经营',
            merchant: 'Yahoo!拍卖',
            note: 'パワー・オブ・ザ・デュエリスト アルティメット レリーフ 3枚',
            book: '合伙卡牌',
            book_by: 'manual',
            void_reason: '',
          },
        ],
      },
    },
  };
  const norm = normalizeObservatory(sample);
  assert.equal(norm.personalFinance.recentItems.length, 2);
  assert.equal(norm.personalFinance.recentItems[0].amountLabel, '-¥614');
  assert.equal(norm.personalFinance.recentItems[1].amountLabel, '-298 人民币');
  assert.equal(norm.books.partner.recentItems[0].merchant, 'Yahoo!拍卖');

  const ledger = createObservatoryView({ snapshot: norm, initialBoard: 'ledger' });
  const recentCard = byClass(ledger.root, 'sp-obs-recent-card')[0];
  assert.ok(recentCard, '应渲染近期个人收支明细卡片');
  const rows = byClass(recentCard, 'sp-tx-row');
  assert.equal(rows.length, 2);
  assert.ok(rows[0].textContent.includes('まいばすけっと'));
  assert.ok(rows[0].textContent.includes('-¥614'));
  assert.ok(rows[1].textContent.includes('-298 人民币'));
  assert.ok(!rows[1].textContent.includes('¥298'));

  const partnerView = createObservatoryView({ snapshot: norm, initialBoard: 'economy', initialTrack: 'partner' });
  const partnerRecent = byClass(partnerView.root, 'sp-obs-recent-card')[0];
  assert.ok(partnerRecent.textContent.includes('近期合伙卡牌明细'));
  assert.ok(partnerRecent.textContent.includes('Yahoo!拍卖'));
});

test('没写下次扣款的订阅不进已排期日元总额', async () => {
  const finance = {
    month_spent: 0,
    month_spent_by_currency: { JPY: 0 },
    budget_total: 0,
    budget_by_currency: {},
    budget_remaining: null,
    upcoming_subscriptions_total: 79045,
    upcoming_subscriptions_by_currency: { JPY: 79045 },
    undated_subscriptions: [
      { service: 'So-net', plan: '网费', amount: 8470, currency: 'JPY', period: 'month', monthly: 8470 },
      { service: '谷歌 20X Ultra', plan: '', amount: 420, currency: 'CNY', period: 'month', monthly: 420 },
    ],
    daily_series: [
      { date: '2026-11-26', amount: 0, amounts: {}, label: '11/26 · ¥0' },
      { date: '2026-11-27', amount: 0, amounts: {}, label: '11/27 · ¥0' },
    ],
    categories: [],
    fx: { ok: true, needed: false, note: '' },
  };
  const norm = normalizeObservatory({ personal_finance: finance });
  assert.equal(norm.personalFinance.upcomingSubTotal, 79045);
  assert.equal(norm.personalFinance.undatedSubscriptions.length, 2);
  assert.equal(norm.personalFinance.undatedSubscriptions[1].currency, 'CNY');
  const view = createObservatoryView({ snapshot: norm, initialBoard: 'economy' });
  const subs = byClass(view.root, 'sp-kpi-tile').find((n) => n.textContent.includes('个人固定订阅'));
  assert.equal(byClass(subs, 'sp-kpi-value')[0].textContent, '¥79,045');
  assert.ok(subs.textContent.includes('没写下次扣款'));
  assert.ok(subs.textContent.includes('8,470 日元'));
  assert.ok(subs.textContent.includes('420 人民币'));
  assert.ok(!byClass(subs, 'sp-kpi-value')[0].textContent.includes('97,540'));
  assert.ok(!subs.textContent.includes('97,540'));
  assert.ok(!subs.textContent.includes('96,545'));
  assert.ok(!subs.textContent.includes('87,515'));

  globalThis.Node.prototype.contains = function contains() { return false; };
  globalThis.Node.prototype.querySelector = function querySelector() { return null; };
  globalThis.Node.prototype.querySelectorAll = function querySelectorAll() { return []; };
  globalThis.Node.prototype.focus = function focus() {};
  globalThis.Node.prototype.getBoundingClientRect = function getBoundingClientRect() {
    return { top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 };
  };
  if (!globalThis.Node.prototype.classList) {
    Object.defineProperty(globalThis.Node.prototype, 'classList', {
      get() {
        return {
          toggle() { return false; },
          add() {},
          remove() {},
          contains() { return false; },
        };
      },
    });
  }
  globalThis.document.activeElement = null;
  globalThis.document.querySelector = () => null;
  globalThis.document.querySelectorAll = () => [];
  const { createCalendarView } = await import('../hakoniwa/static/space/calendar-view.js');
  const cal = createCalendarView({
    snapshot: {
      ok: true,
      today: '2026-11-24',
      month: '2026-11',
      year: 2026,
      selected_date: '2026-11-27',
      cells: [],
      agenda_7d: [],
      undated_subscriptions: [
        { service: 'So-net', amount: 8470, currency: 'JPY', amount_text: '¥8,470' },
        { service: '谷歌 20X Ultra', amount: 420, currency: 'CNY', amount_text: 'RMB 420' },
      ],
      selected_detail: {
        date: '2026-11-27',
        weekday_label: '周五',
        events: [],
        markers: [
          { kind: 'subscription', title: 'Paidy 续费', subtitle: 'Paidy · 甲', amount_text: '¥4,994', badge: '订阅续费' },
          { kind: 'subscription', title: 'Paidy 续费', subtitle: 'Paidy · 乙', amount_text: '¥611', badge: '订阅续费' },
          { kind: 'subscription', title: '房租 续费', subtitle: '房租', amount_text: '¥73,440', badge: '订阅续费' },
        ],
        finance: { items: [] },
        traces: {},
      },
    },
  });
  const text = cal.root.textContent;
  assert.ok(text.includes('没写下次扣款'));
  assert.ok(text.includes('So-net'));
  assert.ok(text.includes('¥8,470'));
  assert.ok(text.includes('谷歌 20X Ultra'));
  assert.ok(text.includes('RMB 420'));
  assert.ok(text.includes('¥4,994'));
  assert.ok(text.includes('¥611'));
  assert.ok(text.includes('¥73,440'));
  assert.ok(!text.includes('97,540'));
});

test('经济页合伙卡牌/自营生意KPI钻取按账本查orders-30d，且手机端流水明细列不溢出遮挡金额', async () => {
  const { readFileSync } = await import('node:fs');
  const obsSrc = readFileSync(new URL('../hakoniwa/static/space/observatory-view.js', import.meta.url), 'utf8');
  const bizStart = obsSrc.indexOf('function renderBusinessBook(');
  const bizEnd = obsSrc.indexOf('function renderMercariBoard(', bizStart);
  assert.ok(bizStart > 0 && bizEnd > bizStart, '应找到 renderBusinessBook 定义');
  const bizFn = obsSrc.slice(bizStart, bizEnd);
  assert.ok(bizFn.includes("openCellarSheet({ kind, id: 'orders-30d'"), '业务账本 KPI 应按当前账本 kind 钻取 orders-30d');
  assert.ok(!bizFn.includes("id: 'settled-30d'"), 'renderBusinessBook 不应再把合伙卡牌与自营生意混跳到旧 mercari settled-30d');

  const css = readFileSync(new URL('../hakoniwa/static/space/space.css', import.meta.url), 'utf8');
  const mobileBlockMatch = css.match(/@media\s*\(max-width:\s*640px\)\s*\{[^}]*\.sp-edit-grid-2[\s\S]*?\.sp-tx-main\s*\{([\s\S]*?)\}/);
  assert.ok(mobileBlockMatch, 'space.css 应包含 <=640px 下的 .sp-tx-main 规则');
  assert.match(mobileBlockMatch[1], /align-items:\s*stretch\s*;/, '手机端 .sp-tx-main 切竖排时必须 align-items: stretch，防止长备注横穿右侧金额');
  const maxWidthMatch = css.match(/\.sp-tx-title,\s*\.sp-tx-meta\s*\{([\s\S]*?)\}/);
  assert.ok(maxWidthMatch && /max-width:\s*100%\s*;/.test(maxWidthMatch[1]), '手机端 .sp-tx-title 与 .sp-tx-meta 须限制 max-width: 100%');
});
