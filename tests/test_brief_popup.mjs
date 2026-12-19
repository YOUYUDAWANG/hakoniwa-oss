// 主页周期简报直出筛选与反馈上下文单测（2026-12-01）
import assert from 'node:assert/strict';
import {
  selectFreshUnreadBriefs,
  deskBriefPillLabel,
  buildBriefFeedbackContext,
  briefShortLabel,
  daysBetweenIso,
  createDeskBriefCenter,
} from '../hakoniwa/static/space/brief-popup.js';

const NOW = new Date('2026-12-01T10:00:00+09:00');

{
  // 同类多篇未读只取最新 1 篇；过滤已读、过旧、以及非早/周/月/年类型（晚间整理、自由时间）
  const briefs = [
    { id: 10, kind: '早报', on_date: '2026-12-01', title: '12月1日早报', seen_at: null, created_at: '2026-12-01T07:00:00+09:00' },
    { id: 9, kind: '早报', on_date: '2026-11-30', title: '11月30日早报', seen_at: null, created_at: '2026-11-30T07:00:00+09:00' },
    { id: 8, kind: '早报', on_date: '2026-11-25', title: '太旧的早报', seen_at: null },
    { id: 11, kind: '晚间整理', on_date: '2026-12-01', title: '晚间整理', seen_at: null },
    { id: 12, kind: '自由时间', on_date: '2026-12-01', title: '自由手记', seen_at: null },
    { id: 13, kind: '周回顾', on_date: '2026-11-29', title: '2026-W48 周回顾', seen_at: null },
    { id: 14, kind: '周回顾', on_date: '2026-11-20', title: '太旧的周回顾', seen_at: null },
    { id: 15, kind: '月报', on_date: '2026-12-01', title: '12月月报', seen_at: null },
    { id: 16, kind: '月报', on_date: '2026-11-01', title: '上月已过期月报', seen_at: null },
    { id: 17, kind: '年度回顾', on_date: '2026-11-28', title: '年度回顾（已读）', seen_at: '2026-11-29T09:00:00+09:00' },
  ];
  const { all, pendingAuto } = selectFreshUnreadBriefs(briefs, { now: NOW });
  assert.deepEqual(all.map((b) => [b.kind, b.id]), [
    ['早报', 10],
    ['周回顾', 13],
    ['月报', 15],
  ]);
  assert.deepEqual(pendingAuto.map((b) => b.id), [10, 13, 15]);
  assert.equal(deskBriefPillLabel(all), '早报 / 周报 / 月报 · 未读');

  // 稍后再看（snoozed）后：pendingAuto 过滤掉已延后的，但 all 仍保留以显示主页轻量重开胶囊
  const snoozed = new Set(['10', '13', '15']);
  const afterSnooze = selectFreshUnreadBriefs(briefs, { now: NOW, snoozedIds: snoozed });
  assert.deepEqual(afterSnooze.all.map((b) => b.id), [10, 13, 15]);
  assert.deepEqual(afterSnooze.pendingAuto, []);

  // 次日来了新的早报 id=20：即使旧周报/月报被 snooze，新早报仍触发自动弹出
  const withNewMorning = [{ id: 20, kind: '早报', on_date: '2026-12-01', title: '更新早报', seen_at: null, created_at: '2026-12-01T08:30:00+09:00' }, ...briefs];
  const next = selectFreshUnreadBriefs(withNewMorning, { now: NOW, snoozedIds: snoozed });
  assert.deepEqual(next.pendingAuto.map((b) => b.id), [20]);
}

{
  // 边界与辅助函数
  assert.equal(briefShortLabel('周回顾'), '周报');
  assert.equal(briefShortLabel('年度回顾'), '年报');
  assert.equal(daysBetweenIso('2026-11-29', '2026-12-01'), 2);
  assert.equal(daysBetweenIso('bad-date', '2026-12-01'), Number.POSITIVE_INFINITY);
  assert.equal(deskBriefPillLabel([]), '');
  assert.equal(deskBriefPillLabel([{ kind: '月报' }]), '月报 · 未读');

  const ctx = buildBriefFeedbackContext({ id: 52, kind: '月报', on_date: '2026-12-01', title: '12 月月报' }, '下个月多加一点账本拆解');
  assert.equal(ctx.autoSend, true);
  assert.equal(ctx.area, '月报');
  assert.equal(ctx.prompt, '关于《12 月月报》（2026-12-01）的反馈：下个月多加一点账本拆解');
  assert.deepEqual(ctx.scope, { area: 'review', object: 'brief:52' });
  assert.deepEqual(ctx.focus, { app_label: '简报', collection: 'briefs', id: '52', title: '12 月月报' });
}

{
  // 复现重连/切页/新标签页重复弹出同一未读周期简报：
  // 1) 同会话内点了「稍后再看」或关闭后，visibility/切回台面/SSE 触发 refresh({ auto: true }) 不再重弹；
  // 2) 重载页面或新开标签页（sessionStorage 清空但 localStorage 保留）仍不重弹旧 id=49，但未读胶囊仍保留；
  // 3) 真正出现新简报 id=55 时，照常自动弹出 1 次。
  const makeStorage = () => {
    const map = new Map();
    return {
      getItem: (k) => (map.has(k) ? map.get(k) : null),
      setItem: (k, v) => { map.set(k, String(v)); },
      removeItem: (k) => { map.delete(k); },
      clear: () => { map.clear(); },
    };
  };
  const ls = makeStorage();
  const ss = makeStorage();
  const todayIso = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Tokyo' }).format(new Date());
  let serverBriefs = [
    { id: 49, kind: '月报', on_date: todayIso, title: '12月月报', body: '含早稻田学位记', seen_at: null, created_at: `${todayIso}T09:00:00+09:00` },
  ];
  const openEvents = [];
  const makeNode = (tag) => {
    const node = {
      nodeType: 1,
      tagName: String(tag || 'div').toUpperCase(),
      className: '',
      value: '',
      textContent: '',
      innerHTML: '',
      scrollTop: 0,
      dataset: {},
      style: {},
      children: [],
      attributes: {},
      classList: {
        add() {}, remove() {}, toggle() {}, contains() { return false; },
      },
      setAttribute(k, v) { this.attributes[k] = String(v); },
      getAttribute(k) { return this.attributes[k] ?? null; },
      removeAttribute(k) { delete this.attributes[k]; },
      append(...xs) { this.children.push(...xs); },
      appendChild(x) { this.children.push(x); return x; },
      replaceChildren(...xs) { this.children = [...xs]; },
      addEventListener(ev, fn) { (this._ev ||= {})[ev] = [...((this._ev ||= {})[ev] || []), fn]; },
      removeEventListener() {},
      contains(other) { return this === other || this.children.some((child) => child === other || child?.contains?.(other)); },
      querySelector() { return null; },
      querySelectorAll() { return []; },
      focus() {},
      remove() {},
      getBoundingClientRect() { return { left: 0, right: 100, top: 0, bottom: 100 }; },
      showModal() { this.open = true; openEvents.push('open'); },
      close() {
        this.open = false;
        for (const fn of (this._ev?.close || [])) fn();
      },
    };
    return node;
  };

  globalThis.localStorage = ls;
  globalThis.sessionStorage = ss;
  globalThis.location = { search: '', hash: '#/space/desk', origin: 'https://hakoniwa.test' };
  globalThis.window = {
    location: globalThis.location,
    addEventListener() {},
    removeEventListener() {},
    matchMedia: () => ({ matches: false }),
  };
  globalThis.document = {
    body: makeNode('body'),
    documentElement: makeNode('html'),
    createElement: (t) => makeNode(t),
    createElementNS: (_ns, t) => makeNode(t),
    createTextNode: (t) => ({ nodeType: 3, textContent: String(t) }),
    createDocumentFragment: () => makeNode('fragment'),
    getElementById: () => null,
    querySelector: () => null,
    querySelectorAll: () => [],
    activeElement: null,
    addEventListener() {},
    removeEventListener() {},
  };
  globalThis.fetch = async () => ({
    ok: true,
    status: 200,
    headers: { get: () => 'application/json' },
    json: async () => ({ briefs: serverBriefs }),
    text: async () => JSON.stringify({ briefs: serverBriefs }),
  });

  const center1 = createDeskBriefCenter({ canAutoOpen: () => true });
  const centerLiveTabB = createDeskBriefCenter({ canAutoOpen: () => true });
  await center1.refresh({ auto: true, force: true });
  assert.equal(openEvents.length, 1, '首次发现未读月报应自动弹出 1 次');
  // 模拟点「稍后再看」/关闭弹层
  const dlg1 = globalThis.document.body.children.at(-1);
  assert.ok(dlg1 && dlg1.open, '弹层应已挂载到 document.body');
  dlg1.close();

  // 同会话重连/切回台面再次 refresh({ auto: true })：必须 0 次重弹
  await center1.refresh({ auto: true, force: true });
  assert.equal(openEvents.length, 1, '同会话延后后 refresh/重连不得重弹同一简报');

  // 已打开的另一个活跃标签页 B 未刷新整页，收到 refresh({ auto: true }) 时也必须同步读到 localStorage 延后状态（0 次重弹）
  await centerLiveTabB.refresh({ auto: true, force: true });
  assert.equal(openEvents.length, 1, '另一个已打开的标签页不得重弹刚在标签 A 延后的同一简报');

  // 模拟新标签页 / 重载（sessionStorage 清空，localStorage 保留）
  ss.clear();
  const center2 = createDeskBriefCenter({ canAutoOpen: () => true });
  await center2.refresh({ auto: true, force: true });
  assert.equal(openEvents.length, 1, '重载/新标签页不得重弹已延后的同一简报 id=49');
  assert.deepEqual(center2.getUnread().map((b) => b.id), [49], '未读胶囊列表仍保留 id=49 供手动点开');

  // 真正新的一篇早报 id=55 到来：照常自动弹出 1 次；关掉 id=55 时不得覆盖先前已延后的 id=49
  serverBriefs = [
    { id: 55, kind: '早报', on_date: todayIso, title: '今日早报', body: '新内容', seen_at: null, created_at: `${todayIso}T10:00:00+09:00` },
    ...serverBriefs,
  ];
  await center2.refresh({ auto: true, force: true });
  assert.equal(openEvents.length, 2, '真正的新简报 id=55 必须照常自动弹出 1 次');
  const dlg2 = globalThis.document.body.children.at(-1);
  dlg2.close();

  // 两个已开标签页各自关闭不同简报（独立 sessionStorage、共享 localStorage）：后者写回时必须合并而非覆盖前者
  const ssTabC = makeStorage();
  globalThis.sessionStorage = ssTabC;
  const centerTabC = createDeskBriefCenter({ canAutoOpen: () => true });
  serverBriefs = [
    { id: 60, kind: '周回顾', on_date: todayIso, title: '本周回顾', body: '周报内容', seen_at: null, created_at: `${todayIso}T11:00:00+09:00` },
    ...serverBriefs,
  ];
  await centerTabC.refresh({ auto: true, force: true });
  assert.equal(openEvents.length, 3, '新周报 id=60 弹出 1 次');
  globalThis.document.body.children.at(-1).close();
  const savedAfterMerge = JSON.parse(ls.getItem('hk.space.briefPopup.snoozed') || '[]');
  assert.ok(savedAfterMerge.includes('49') && savedAfterMerge.includes('55') && savedAfterMerge.includes('60'), '多标签页依次延后不得互相覆盖');
}

console.log('brief popup unit checks passed');
