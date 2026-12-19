// 箱庭新空间 · 陪伴脉搏（Companion Pulse）单元与视图契约测试
// 覆盖：自然时间格式化、脱黑话清洗、48h/7d 日程筛选、当下台面 100% 纯享壁纸判定与无框浮字、
//       只读旁观（viewer）隐藏撤回、自留地「她在想什么」原地对话衔接、32 类健康指标分组不伪造 0、390px 窄屏 CSS 契约。

import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT_DIR = path.resolve(__dirname, '..');

// 轻量最小 DOM 桩，供组件渲染与交互点击断言直接在 Node ESM 下实跑
function installMiniDom() {
  class MiniClassList {
    constructor(owner) {
      this._owner = owner;
      this._set = new Set();
    }
    _syncFromAttr(str) {
      this._set = new Set(String(str || '').split(/\s+/).filter(Boolean));
    }
    _writeAttr() {
      this._owner.attributes.class = [...this._set].join(' ');
    }
    add(...names) {
      for (const n of names) if (n) this._set.add(n);
      this._writeAttr();
    }
    remove(...names) {
      for (const n of names) this._set.delete(n);
      this._writeAttr();
    }
    toggle(name, force) {
      const shouldAdd = force === undefined ? !this._set.has(name) : Boolean(force);
      if (shouldAdd) this._set.add(name);
      else this._set.delete(name);
      this._writeAttr();
      return shouldAdd;
    }
    contains(name) {
      return this._set.has(name);
    }
  }

  class MiniNode {
    constructor(tag) {
      this.tag = String(tag || 'div').toUpperCase();
      this.nodeType = this.tag === '#TEXT' ? 3 : 1;
      this.attributes = {};
      this.dataset = {};
      this.style = {};
      this.children = [];
      this.parentElement = null;
      this.hidden = false;
      this.disabled = false;
      this.classList = new MiniClassList(this);
      this._listeners = new Map();
    }
    contains(node) {
      return node != null && (node === this || this.children.some(child => child.contains(node)));
    }
    get className() {
      return this.attributes.class || '';
    }
    set className(v) {
      this.setAttribute('class', String(v || ''));
    }
    setAttribute(k, v) {
      const val = String(v);
      this.attributes[k] = val;
      if (k === 'class') this.classList._syncFromAttr(val);
      if (k === 'hidden') this.hidden = true;
    }
    getAttribute(k) {
      return this.attributes[k] ?? null;
    }
    addEventListener(type, fn) {
      if (!this._listeners.has(type)) this._listeners.set(type, []);
      this._listeners.get(type).push(fn);
    }
    removeEventListener(type, fn) {
      const arr = this._listeners.get(type) || [];
      this._listeners.set(type, arr.filter((f) => f !== fn));
    }
    click() {
      const evt = {
        currentTarget: this,
        target: this,
        stopPropagation() {},
        preventDefault() {},
      };
      for (const fn of (this._listeners.get('click') || [])) {
        fn(evt);
      }
    }
    append(...nodes) {
      for (const raw of nodes) {
        if (raw == null || raw === false) continue;
        const child = typeof raw === 'object' && raw instanceof MiniNode
          ? raw
          : Object.assign(new MiniNode('#text'), { _text: String(raw) });
        child.parentElement = this;
        this.children.push(child);
      }
    }
    appendChild(n) {
      this.append(n);
      return n;
    }
    replaceChildren(...nodes) {
      this.children = [];
      for (const raw of nodes) {
        const child = typeof raw === 'object' && raw instanceof MiniNode
          ? raw
          : Object.assign(new MiniNode('#text'), { _text: String(raw) });
        child.parentElement = this;
        this.children.push(child);
      }
    }
    get textContent() {
      if (this.tag === '#TEXT') return this._text || '';
      return this.children.map((c) => c.textContent).join('');
    }
    set textContent(v) {
      this.children = [];
      if (v !== '' && v != null) {
        this.append(String(v));
      }
    }
    set innerHTML(v) {
      this._innerHTML = String(v || '');
    }
    get innerHTML() {
      return this._innerHTML || '';
    }
    querySelectorAll(selector) {
      const out = [];
      const matchOne = (node, sel) => {
        if (node.tag === '#TEXT') return false;
        if (sel.startsWith('.')) {
          const classes = sel.slice(1).split('.');
          return classes.every((c) => node.classList.contains(c));
        }
        return node.tag.toLowerCase() === sel.toLowerCase();
      };
      const walk = (n) => {
        for (const c of n.children) {
          if (matchOne(c, selector)) out.push(c);
          walk(c);
        }
      };
      walk(this);
      return out;
    }
    querySelector(selector) {
      return this.querySelectorAll(selector)[0] || null;
    }
  }

  globalThis.HTMLElement = MiniNode;
  globalThis.document = {
    createElement: (tag) => new MiniNode(tag),
    createElementNS: (_ns, tag) => new MiniNode(tag),
    createTextNode: (txt) => Object.assign(new MiniNode('#text'), { _text: String(txt) }),
    getElementById: () => null,
    body: new MiniNode('body'),
  };
  globalThis.window = {
    addEventListener() {},
    removeEventListener() {},
  };
  globalThis.location = {
    search: '',
    hash: '#/space',
    pathname: '/',
  };
}

installMiniDom();

const spaceApi = await import('../hakoniwa/static/space/space-api.js');
const { deskIsPureWallpaper, createDeskView, dueMentionedOnDesk, whisperDismissKey } = await import('../hakoniwa/static/space/desk-view.js');
const { createSanctuaryView } = await import('../hakoniwa/static/space/sanctuary-view.js');
const { createObservatoryView } = await import('../hakoniwa/static/space/observatory-view.js');

// 固定基准时刻：2026-11-13 周五 12:00 (Asia/Tokyo, UTC+9 -> 03:00Z)
const FIXED_NOW = new Date('2026-11-13T03:00:00Z');

test('自然中文时间格式化：今天 / 明天 / 周几 / 相对小时，零原始 ISO 残留', () => {
  assert.equal(
    spaceApi.formatFriendlyScheduleTime('2026-11-13T07:00:00Z', '', { now: FIXED_NOW }),
    '今天 16:00',
  );
  assert.equal(
    spaceApi.formatFriendlyScheduleTime('2026-11-14T01:30:00Z', '', { now: FIXED_NOW }),
    '明天 10:30',
  );
  // 2026-11-16 是周一（距周五 +3 天）
  assert.equal(
    spaceApi.formatFriendlyScheduleTime('2026-11-16T05:00:00Z', '', { now: FIXED_NOW }),
    '周一 14:00',
  );
  assert.equal(
    spaceApi.formatFriendlyScheduleTime('2026-11-13', '', { allDay: true, now: FIXED_NOW }),
    '今天全天',
  );
  assert.equal(
    spaceApi.formatRelativeSyncTime('2026-11-13T01:00:00Z', FIXED_NOW),
    '2小时前',
  );
  assert.equal(
    spaceApi.formatRelativeSyncTime('2026-11-13T02:35:00Z', FIXED_NOW),
    '25分钟前',
  );
});

test('可读格式化：剥离明确内部前缀与年轮编号、转换已知健康指标与 ISO 时间，同时保留正常文本编号', () => {
  const dirty = 'hk_pulse: 关注 `sleep_hours` 与 custom_raw_key（对应年轮 ref），定在 2026-11-13T07:00:00Z 讨论 #14';
  const cleaned = spaceApi.scrubCompanionText(dirty, { now: FIXED_NOW });
  assert.ok(!cleaned.includes('hk_pulse:') && !cleaned.includes('对应年轮 ref'), `应剥离明确内部前缀与年轮引用: ${cleaned}`);
  assert.ok(!cleaned.includes('sleep_hours') && cleaned.includes('睡眠时长'), `已知指标键应转成中文: ${cleaned}`);
  assert.ok(cleaned.includes('custom_raw_key') && cleaned.includes('#14'), `正常编号与未知标识符保留不误删: ${cleaned}`);
  assert.ok(!cleaned.includes('2026-11-13T07:00:00Z') && cleaned.includes('今天 16:00'), `嵌入时间应转为自然中文: ${cleaned}`);
});

test('48 小时日程筛选：只保留正在进行或未来 48h 内日程，按时间升序且最多 2 条', () => {
  const rawSchedule = [
    // 已结束日程 -> 排除
    { id: 'past', title: '早上的旧日程', start_at: '2026-11-13T00:00:00Z', end_at: '2026-11-13T01:00:00Z' },
    // 超过 48h（+60h）-> 排除出当下台面，但保留在 7 天列表内
    { id: 'far', title: '下周一研讨', start_at: '2026-11-15T15:00:00Z', end_at: '2026-11-15T16:00:00Z' },
    // +22h -> 入选第 2 条
    { id: 'tmr', title: '明天上午讨论', start_at: '2026-11-14T01:30:00Z', end_at: '2026-11-14T02:30:00Z' },
    // +4h -> 入选第 1 条
    { id: 'today1', title: '早稻田组会', start_at: '2026-11-13T07:00:00Z', end_at: '2026-11-13T08:30:00Z', is_local: true, undo_item_id: 199 },
    // +30h -> 第 3 条，受限于最多 2 条被截断
    { id: 'tmr2', title: '取预订唱片', start_at: '2026-11-14T09:00:00Z', end_at: '2026-11-14T10:00:00Z' },
  ];

  const desk48h = spaceApi.filterDeskUpcoming48h(rawSchedule, FIXED_NOW, 2);
  assert.equal(desk48h.length, 2);
  assert.equal(desk48h[0].title, '早稻田组会');
  assert.equal(desk48h[0].timeText, '今天 16:00');
  assert.equal(desk48h[1].title, '明天上午讨论');
  assert.equal(desk48h[1].timeText, '明天 10:30');

  const week7d = spaceApi.filterUpcoming7d(rawSchedule, FIXED_NOW);
  assert.equal(week7d.length, 4);
});

test('当下台面审美红线：全空时 100% 纯享壁纸零占位框；有 48h 日程/好价时无框浮字且 viewer 隐藏撤回', () => {
  const emptyDesk = {
    leadCompass: { id: 'calm-desk', title: '现在没有等你定的事' },
    curatedCards: [],
    workshopItems: [],
  };

  // 1. 仅存在 72h 之后的远期日程、无好价、无主卡 -> 必须 100% 纯享壁纸
  const farOnlyPulse = {
    upcoming_schedule: [{ id: 's-far', title: '四天后的安排', start_at: '2026-11-17T06:00:00Z' }],
    hit_wishes: [],
  };
  assert.equal(deskIsPureWallpaper(emptyDesk, farOnlyPulse, { now: FIXED_NOW }), true);

  const pureView = createDeskView({
    deskState: emptyDesk,
    companionPulse: farOnlyPulse,
    now: FIXED_NOW,
  });
  assert.equal(pureView.root.classList.contains('is-pure-wallpaper'), true);
  assert.equal(pureView.root.querySelector('.desk-whisper-list'), null);
  assert.equal(pureView.root.textContent, '', '空台面严禁出现任何「暂无近期日程 / 一切正常」占位文案');

  // 2. 有 48h 内本地日程 + 命中好价（本人会话） -> 浮现无框 .desk-whisper-list，绝不渲染占位主卡，显示撤回按钮
  const activePulse = {
    upcoming_schedule: [
      { id: 's1', title: '早稻田组会（对应年轮记录）', start_at: '2026-11-13T07:00:00Z', is_local: true, undo_item_id: 199 },
    ],
    hit_wishes: [
      { id: 1, title: '结束乐队黑胶', target_price: 5000, current_price: 4500, currency: 'JPY', url: 'https://example.com/vinyl' },
    ],
  };
  assert.equal(deskIsPureWallpaper(emptyDesk, activePulse, { now: FIXED_NOW }), false);

  const whisperView = createDeskView({
    deskState: emptyDesk,
    companionPulse: activePulse,
    now: FIXED_NOW,
  });
  assert.equal(whisperView.root.classList.contains('is-pure-wallpaper'), false);
  assert.equal(whisperView.root.classList.contains('is-whisper-only'), true);
  assert.equal(whisperView.root.querySelector('.sp-glass-card'), null, '当下台面浮字严禁套 .sp-glass-card 卡片框');
  const whisperList = whisperView.root.querySelector('.desk-whisper-list');
  assert.ok(whisperList, '应当渲染 .desk-whisper-list');
  assert.ok(whisperList.textContent.includes('今天 16:00'));
  assert.ok(whisperList.textContent.includes('早稻田组会'));
  assert.ok(!whisperList.textContent.includes('#88'));
  assert.ok(whisperList.textContent.includes('好价到了'));
  assert.ok(whisperList.textContent.includes('¥4,500'));
  assert.ok(whisperList.querySelector('.desk-whisper-undo'), '本人会话本地日程应显示撤回按钮');

  // 3. 只读旁观模式（viewer） -> 隐藏撤回按钮
  const viewerView = createDeskView({
    deskState: emptyDesk,
    companionPulse: { ...activePulse, read_only: true },
    now: FIXED_NOW,
  });
  assert.equal(viewerView.root.querySelector('.desk-whisper-undo'), null, 'viewer 只读模式不应渲染撤回按钮');
});

test('早上台面放快到期的事（2026-11-15 用户决定）：没有卡也不再是纯壁纸，明天的续费排最前、点一下带进说话栏', () => {
  const emptyDesk = { leadCompass: { id: 'calm-desk', title: '现在没有等你定的事' }, curatedCards: [], workshopItems: [] };
  const pulse = { upcoming_schedule: [], hit_wishes: [], due_soon: [
    { kind: 'renew', label: '续费', title: 'ChatGPT Team', date: '2026-11-16', days_left: 1 },
    { kind: 'renew', label: '扣费', title: '谷歌 20X Ultra', date: '2026-11-17', days_left: 2 },
  ] };
  assert.deepEqual(spaceApi.normalizeDueItem(pulse.due_soon[0]).whenText, '明天');
  assert.equal(spaceApi.normalizeDueItem({ title: 'x', days_left: 5 }).whenText, '5 天后');
  assert.equal(spaceApi.normalizeDueItem({ title: '', days_left: 1 }), null);
  assert.equal(spaceApi.normalizeCompanionPulse(pulse).dueSoon.length, 2);
  assert.equal(deskIsPureWallpaper(emptyDesk, pulse, { now: FIXED_NOW }), false);
  const asked = [];
  const view = createDeskView({ deskState: emptyDesk, companionPulse: pulse, now: FIXED_NOW, onAskNijika: (ctx) => asked.push(ctx) });
  const list = view.root.querySelector('.desk-whisper-list');
  assert.ok(list, '有快到期的事就浮出细行');
  const rows = list.querySelectorAll('.desk-whisper-row.is-due');
  assert.equal(rows.length, 2);
  assert.ok(rows[0].textContent.includes('明天') && rows[0].textContent.includes('ChatGPT Team') && rows[0].textContent.includes('续费'));
  assert.ok(rows[0].classList.contains('is-urgent') && !rows[1].classList.contains('is-urgent'));
  rows[0].querySelector('.desk-whisper-due').click();
  assert.equal(asked.length, 1);
  assert.equal(asked[0].focusInput, true);
  assert.ok(!asked[0].autoSend, '只带进说话栏，不替他发');
});

test('台面靠到期对象识别重复，不靠品牌和卡片文案猜', () => {
  const brand = { title: '品牌甲 代码助手', kind: 'renew', days_left: 1, key: 'due:manual_subscription:2026-11-27:41' };
  const other = { ...brand, title: '品牌甲 团队空间', key: 'due:manual_subscription:2026-11-27:42' };
  const herDesk = { leadCompass: { id: 'nijika:1', title: '整理品牌甲的工程权限' }, curatedCards: [], workshopItems: [] };
  assert.equal(dueMentionedOnDesk(brand, herDesk), false);
  assert.equal(dueMentionedOnDesk(other, herDesk), false);
  herDesk.leadCompass.evidenceRefs = [{ kind: 'due', id: brand.key }];
  herDesk.leadCompass.title = '整理工程权限';
  assert.equal(dueMentionedOnDesk(brand, herDesk), true);
  assert.equal(dueMentionedOnDesk(other, herDesk), false);
  const view = createDeskView({ deskState: herDesk, now: FIXED_NOW, companionPulse: { due_soon: [brand,other], renewal_source: 'unknown' } });
  const rows = [...view.root.querySelectorAll('.desk-whisper-row.is-due')].map((r) => r.textContent);
  assert.equal(rows.length, 1);
  assert.ok(rows[0].includes('团队空间'));
  assert.ok(view.root.textContent.includes('年轮续费暂未核实'));
  const cleared = { leadCompass: null, markedTitles: [other.title] };
  assert.equal(dueMentionedOnDesk(brand, cleared), false);
  assert.equal(dueMentionedOnDesk(other, cleared), false);
  assert.equal(whisperDismissKey('due', other), other.key);
});

test('台面低语提醒（快到期/日程/好价）可随时关闭并恢复纯壁纸；viewer 隐藏关闭；失败时保留不误关', async () => {
  const emptyDesk = { leadCompass: null, curatedCards: [], workshopItems: [] };
  const pulse = {
    upcoming_schedule: [],
    hit_wishes: [],
    due_soon: [
      { kind: 'renew', label: '扣费', title: 'Paidy 分期（¥4,994）', date: '2026-11-27', days_left: 1 },
      { kind: 'renew', label: '扣费', title: '房租', date: '2026-11-27', days_left: 1 },
    ],
  };

  // 1. 已在服务端收起全部低语 -> 立即判定纯壁纸
  const allKeys = pulse.due_soon.map((d) => whisperDismissKey('due', d));
  assert.equal(deskIsPureWallpaper(emptyDesk, { ...pulse, dismissed_whispers: allKeys }, { now: FIXED_NOW }), true);

  // 2. 只读 viewer 不展示关闭按钮
  const viewerView = createDeskView({ deskState: emptyDesk, companionPulse: { ...pulse, read_only: true }, now: FIXED_NOW });
  assert.equal(viewerView.root.querySelector('.desk-whisper-dismiss'), null, 'viewer 模式隐藏关闭按钮');

  // 3. 失败时不误删条目，按钮恢复可点
  const failView = createDeskView({
    deskState: emptyDesk,
    companionPulse: pulse,
    now: FIXED_NOW,
    onDismissWhisper: async () => { throw new Error('网络断了'); },
  });
  assert.equal(failView.root.querySelectorAll('.desk-whisper-dismiss').length, 2);
  failView.root.querySelector('.desk-whisper-dismiss').click();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(failView.root.querySelectorAll('.desk-whisper-row.is-due').length, 2, '服务端失败时保留原提醒');
  assert.equal(failView.root.querySelector('.desk-whisper-dismiss').disabled, false, '失败后按钮恢复可点');

  // 4. 逐条收起后：持久化 key 上报，收完最后一条立刻回到 100% 纯享壁纸
  const dismissedCalls = [];
  const ownerView = createDeskView({
    deskState: emptyDesk,
    companionPulse: pulse,
    now: FIXED_NOW,
    onDismissWhisper: async (key, opts) => {
      dismissedCalls.push({ key, opts });
      return { ok: true, dismissed_whispers: dismissedCalls.map((c) => c.key) };
    },
  });
  ownerView.root.querySelector('.desk-whisper-dismiss').click();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(dismissedCalls.length, 1);
  assert.equal(dismissedCalls[0].key, allKeys[0]);
  assert.ok(dismissedCalls[0].opts.expiresAt, '到期提醒带上到期日后的过期时间');
  assert.equal(ownerView.root.querySelectorAll('.desk-whisper-row.is-due').length, 1);
  assert.equal(ownerView.root.classList.contains('is-pure-wallpaper'), false);

  ownerView.root.querySelector('.desk-whisper-dismiss').click();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(ownerView.root.querySelector('.desk-whisper-list'), null);
  assert.equal(ownerView.root.classList.contains('is-pure-wallpaper'), true, '收完最后一条低语后首页恢复纯享壁纸');
});

test('自留地「她在想什么」展区：默认一行一事轻量摘要、问题优先且最多先露 3 条，点开才见详述并可「知道了」收起', async () => {
  let askedCtx = null;
  const sanc = createSanctuaryView({
    companionPulse: {
      nijika_thoughts: [
        {
          id: 11,
          key: 'pure_note_1',
          origin: 'self',
          title: '下北泽冬日窗边那张换上了',
          view: '内部推理底稿一：左边留白干净。',
          question: '',
          to_say: '今早那张图我看过了才换上的。不喜欢就跟我说，我重画。',
          updated_at: '2026-11-13T04:00:00Z',
        },
        {
          id: 12,
          key: 'pure_note_2',
          origin: 'self',
          title: '目标格子换小切口',
          view: '内部推理底稿二：他说对目标表没兴趣。',
          question: '',
          to_say: '',
          updated_at: '2026-11-13T03:00:00Z',
        },
        {
          id: 13,
          key: 'pure_note_3',
          origin: 'self',
          title: '更早的一条笔记',
          view: '内部推理底稿三。',
          question: '',
          to_say: '顺便记一下。',
          updated_at: '2026-11-13T02:00:00Z',
        },
        {
          id: 14,
          key: 'paper_rhythm',
          origin: 'self',
          title: '深夜写完实验章后的恢复节奏（对应年轮记录）',
          view: '你这两天下午写得特别顺。',
          question: '周四晚上的提醒要不要提前半小时？',
          to_say: '今晚早点睡，我陪你听张唱片。',
          updated_at: '2026-11-13T01:00:00Z',
        },
      ],
    },
    onAskNijika: (ctx) => {
      askedCtx = ctx;
    },
  });

  const exhibit = sanc.root.querySelector('.sp-thoughts-exhibit');
  assert.ok(exhibit && !exhibit.hidden, '自留地应展示「她在想什么」展区');
  assert.ok(exhibit.textContent.includes('她在想什么'));
  assert.ok(exhibit.textContent.includes('1 件等你搭话'));
  assert.ok(!exhibit.textContent.includes('#14'), '不应泄漏内部编号');

  const initialRows = exhibit.querySelectorAll('.sp-thought-row');
  assert.equal(initialRows.length, 3, '默认最多先显示 3 条，把空间留给自留地画廊');
  assert.ok(initialRows[0].textContent.includes('深夜写完实验章后的恢复节奏'), '带问题的条目应排在最前');
  assert.ok(initialRows[0].textContent.includes('周四晚上的提醒要不要提前半小时？'));
  assert.ok(!initialRows[0].textContent.includes('你这两天下午写得特别顺。'), '默认收起时不摊平内部底稿 view');
  assert.ok(!initialRows[0].textContent.includes('今晚早点睡，我陪你听张唱片。'), '默认收起时不重复铺长段 to_say');
  assert.ok(initialRows[1].textContent.includes('今早那张图我看过了才换上的。'), '无问题时摘要只取第一句');
  assert.ok(!initialRows[1].textContent.includes('不喜欢就跟我说，我重画。'), '无问题时第二句起收在展开里');

  const moreBtn = exhibit.querySelector('.sp-thoughts-more');
  assert.ok(moreBtn && moreBtn.textContent.includes('还有 1 条较早的惦记'));
  moreBtn.click();
  assert.equal(exhibit.querySelectorAll('.sp-thought-row').length, 4, '点击展开其余较早惦记');

  const firstTrigger = exhibit.querySelector('.sp-thought-trigger');
  firstTrigger.click();
  const expandedRow = exhibit.querySelector('.sp-thought-row.is-open');
  assert.ok(expandedRow, '点击行应原地展开详情');
  assert.ok(expandedRow.textContent.includes('「今晚早点睡，我陪你听张唱片。」'));
  assert.ok(expandedRow.textContent.includes('你这两天下午写得特别顺。'));

  const layout = sanc.root.querySelector('.sp-sanc-layout');
  const atelier = sanc.root.querySelector('.sp-sanc-atelier');
  assert.ok(layout?.classList.contains('has-thoughts'), '有想法时应标记 has-thoughts');
  assert.ok(atelier, '自留地画廊应包在 atelier 里');
  assert.equal(layout.children[0], exhibit, '「她在想什么」在上');
  assert.equal(layout.children[layout.children.length - 1], atelier, '自留地画廊在想法区底下');

  const chatBtn = exhibit.querySelector('.sp-thought-chat-btn');
  assert.ok(chatBtn, '每条想法应带「聊聊」按钮');
  chatBtn.click();
  assert.ok(askedCtx, '点击后应触发原地对话回调');
  assert.equal(askedCtx.area, '她在想什么');
  assert.equal(askedCtx.focusInput, true);
  assert.ok(askedCtx.prompt.includes('今晚早点睡'));

  const muteBtn = exhibit.querySelector('.sp-thought-mute-btn');
  assert.ok(muteBtn, 'owner 模式应提供「知道了」收起按钮');
  const origFetch = globalThis.fetch;
  const muteCalls = [];
  globalThis.fetch = async (url, init = {}) => {
    muteCalls.push({ url, init });
    return { ok: true, status: 200, json: async () => ({ ok: true, id: 14, status: 'muted' }) };
  };
  try {
    muteBtn.click();
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(muteCalls.length, 1);
    assert.equal(muteCalls[0].url, '/api/heart/concerns/14');
    assert.equal(JSON.parse(muteCalls[0].init.body).mark, 'mute');
    assert.equal(exhibit.querySelectorAll('.sp-thought-row').length, 3, '点击知道了后应立即收起该条');

    const failMuteBtn = exhibit.querySelector('.sp-thought-mute-btn');
    globalThis.fetch = async () => ({ ok: false, status: 500, json: async () => ({ error: 'boom' }) });
    failMuteBtn.click();
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(exhibit.querySelectorAll('.sp-thought-row').length, 3, '请求失败时应回滚保留原条目');
  } finally {
    globalThis.fetch = origFetch;
  }
  sanc.dispose();

  const viewerSanc = createSanctuaryView({
    companionPulse: {
      read_only: true,
      nijika_thoughts: [
        { id: 21, title: '只读预览条', question: '确认是否隐藏知道了？', updated_at: '2026-11-13T01:00:00Z' },
      ],
    },
  });
  assert.equal(viewerSanc.root.querySelector('.sp-thought-mute-btn'), null, 'viewer 只读模式不应渲染知道了按钮');
  assert.ok(!viewerSanc.root.querySelector('.sp-thoughts-exhibit')?.textContent.includes('null'), '不应向 DOM 写入 null 字符串');
  viewerSanc.dispose();
});

test('身心节律视图：32 类健康指标按 category 分组且空缺绝不伪造 0，近期日程完整呈现', () => {
  const pulse = {
    upcoming_schedule: [
      { id: '1', title: '及川研发表预演', start_at: '2026-11-14T05:00:00Z', location: '63号馆', is_local: true, undo_item_id: 301 },
    ],
    health_highlights: [
      { metric: 'sleep_hours', label: '睡眠时长', category: '睡眠与恢复', value: 6.5, unit: '小时', recorded_at: '2026-11-13T01:00:00Z', trend_7d: [6.1, 6.5, 6.8] },
      { metric: 'vo2_max', label: '最大摄氧量', category: '心肺与体能', value: null, unit: 'mL/kg·min', recorded_at: '' },
      { metric: 'blood_oxygen', label: '血氧饱和度', category: '心肺与体能', value: undefined, unit: '%' },
      { metric: 'resting_heart_rate', label: '', category: '心肺与体能', value: 58, unit: '次/分', recorded_at: '2026-11-13T02:00:00Z', trend_7d: [60, 59, 58] },
    ],
  };

  const groups = spaceApi.groupHealthHighlights(pulse.health_highlights, FIXED_NOW);
  assert.equal(groups.length, 2);
  const allMetrics = groups.flatMap((g) => g.items);
  assert.equal(allMetrics.length, 2, 'null / undefined 的指标绝不能伪造为 0 混入结果');
  assert.ok(!allMetrics.some((m) => m.metric === 'vo2_max' || m.metric === 'blood_oxygen'));
  assert.equal(allMetrics[1].label, '静息心率', '缺省标签应映射为自然中文而非英文 snake_case');

  const obs = createObservatoryView({
    snapshot: { rhythm: { rings: {}, hourly: [] } },
    companionPulse: pulse,
    now: FIXED_NOW,
    initialBoard: 'rhythm',
  });
  const schedSec = obs.root.querySelector('.sp-rhythm-schedule-sec');
  const healthSec = obs.root.querySelector('.sp-health-wall-sec');
  assert.ok(schedSec.textContent.includes('及川研发表预演'));
  assert.ok(schedSec.textContent.includes('63号馆'));
  assert.ok(schedSec.querySelector('.sp-rhythm-undo-btn'));
  assert.ok(healthSec.textContent.includes('睡眠与恢复'));
  assert.ok(healthSec.textContent.includes('6.5'));
  assert.ok(!healthSec.textContent.includes('最大摄氧量'));
});

test('CSS 视觉与 390px 窄屏契约：无框透明浮字、双列健康网格、顶栏横向顺滑滚动与底部安全区', () => {
  const spaceCss = fs.readFileSync(path.join(ROOT_DIR, 'hakoniwa/static/space/space.css'), 'utf8');
  const clearCss = fs.readFileSync(path.join(ROOT_DIR, 'hakoniwa/static/space/space-clear.css'), 'utf8');

  assert.match(spaceCss, /\.desk-whisper-list\s*\{[^}]*background:\s*transparent/s);
  assert.match(spaceCss, /\.desk-whisper-list\s*\{[^}]*border:\s*0/s);
  assert.match(spaceCss, /@media\s*\(max-width:\s*640px\)[\s\S]*?\.sp-health-grid\s*\{[^}]*repeat\(2,\s*minmax\(0,\s*1fr\)\)/);
  assert.match(clearCss, /@media\s*\(max-width:\s*640px\)[\s\S]*?\.sp-posture-tabs\s*\{[^}]*overflow-x:\s*auto/);
  assert.match(clearCss, /env\(safe-area-inset-bottom/);
});

test('台面标记防连点重入，且台面更新或手动收起后取消 10s 自动收卡定时器（年轮 ref ②）', async () => {
  const calls = [];
  let releaseMark;
  const pendingMark = new Promise((r) => { releaseMark = r; });
  const desk = createDeskView({
    deskState: {
      leadCompass: { id: 'lead-1', title: '确认这一单', whyNow: '今天截止' },
      curatedCards: [],
      workshopItems: [],
    },
    companionPulse: {},
    onMarkCard: async (cardId, verdict, opts) => {
      calls.push({ cardId, verdict, opts });
      await pendingMark;
    },
  });
  const doneBtn = desk.root.querySelector('.sp-mark-btn.has-label');
  assert.ok(doneBtn);
  doneBtn.click();
  doneBtn.click();
  assert.equal(calls.length, 1, '请求在途时双击不应发出第二次 mark 请求');
  assert.notEqual(desk.root.querySelector('.sp-mark-btn.has-label')?.getAttribute('disabled'), null, '请求在途时标记按钮应禁用');
  releaseMark();
  await new Promise((r) => setTimeout(r, 0));
  desk.dispose();

  // 就地拍板后卡片已被新版台面替换：定时器应被清除，到期不再补打旧卡 mark
  const markCalls2 = [];
  let settledCb = null;
  const timers = [];
  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  const cleared = new Set();
  globalThis.setTimeout = (fn, ms) => {
    const id = timers.length + 1;
    timers.push({ id, fn, ms });
    return id;
  };
  globalThis.clearTimeout = (id) => { if (id != null) cleared.add(id); };
  try {
    const desk2 = createDeskView({
      deskState: {
        leadCompass: { id: 'lead-old', title: '就地拍板卡', actionPayload: { kind: 'butler_item', item_id: 88 } },
        curatedCards: [],
        workshopItems: [],
      },
      companionPulse: {},
      getPendingItem: (id) => (id === 88 ? { id: 88, status: 'open', title: '就地拍板卡', options: [{ label: '好', does: 'accept' }] } : null),
      renderDecision: (_it, hooks) => {
        settledCb = hooks.onSettled;
        return document.createElement('div');
      },
      onMarkCard: async (cardId, verdict, opts) => { markCalls2.push({ cardId, verdict, opts }); },
    });
    assert.equal(typeof settledCb, 'function');
    settledCb(null, null, 'accepted');
    assert.equal(timers.length, 1);
    // 10s 内新版台面到达、旧卡消失
    desk2.update({ leadCompass: { id: 'lead-new', title: '新卡' }, curatedCards: [], workshopItems: [] });
    assert.ok(cleared.has(timers[0].id), '旧卡不在新版台面后应立即清除自动收卡定时器');
    // 就算回调被意外触发，也应因卡片不在台面而直接跳过
    timers[0].fn();
    assert.equal(markCalls2.length, 0, '旧卡消失后不应再发 mark 请求');
    // 同版同 ID 的卷宗也能换到另一期；旧决定的计时器不能替新凭据标完成。
    const dueCard = markToken => ({ leadCompass: { id: 'same', title: '续费', markToken,
      actionPayload: {kind: 'butler_item', item_id: 88} }, curatedCards: [], workshopItems: [] });
    desk2.update(dueCard('first'));
    settledCb(null, null, 'accepted');
    const old = timers.at(-1);
    desk2.update(dueCard('next'));
    assert.ok(cleared.has(old.id));
    old.fn();
    assert.equal(markCalls2.length, 0);
    settledCb(null, null, 'accepted');
    timers.at(-1).fn();
    assert.equal(markCalls2.length, 1);
    assert.equal(markCalls2[0].opts.shown.markToken, 'next');
    desk2.dispose();
  } finally {
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
  }
});

test('东京跨日改期不沿用原时点的收起；保留同名另一场、跨夜进行中和外部日历来源', () => {
  const now = new Date('2026-11-15T00:10:00+09:00');
  const before = { id: 'a', title: '合成排练', start_at: '2026-11-14T23:30:00+09:00' };
  const moved = { ...before, start_at: '2026-11-15T07:00:00+09:00' };
  const other = { ...moved, id: 'b', start_at: '2026-11-15T08:00:00+09:00' };
  const oldKey = whisperDismissKey('schedule', before);
  assert.equal(oldKey, whisperDismissKey('schedule', { ...before, start_at: '2026-11-14T14:30:00Z' }));
  const view = (events, dismissed, source) => createDeskView({ deskState: {}, now, companionPulse:
    spaceApi.normalizeCompanionPulse({ upcoming_schedule: events, dismissed_whispers: dismissed, calendar_source: source }, { now })
  }).root.textContent;
  const visible = view([moved, other], [oldKey], 'stale');
  assert.match(visible, /07:00.*08:00/);
  assert.match(visible, /外部日历暂用上次记录/);
  const hidden = view([moved, other], [whisperDismissKey('schedule', moved)], 'current');
  assert.doesNotMatch(hidden, /07:00|暂用上次/);
  assert.match(hidden, /08:00/);
  assert.match(view([{ ...before, end_at: '2026-11-15T01:00:00+09:00' }], [], 'unknown'), /进行中.*01:00/);
});

test('跨日改成长于一天的全天安排，首页和七天列表都保留到排他终点', () => {
  const now = new Date('2026-12-13T00:04:00+09:00');
  const moved = { id: 'festival', title: '双日排演', all_day: true, start_at: '2026-12-12', end_at: '2026-12-14' };
  const expired = { ...moved, id: 'old', title: '旧场', end_at: '2026-12-13' };
  const unverified = { ...moved, id: 'unknown', title: '单日', end_at: '' };
  const pulse = spaceApi.normalizeCompanionPulse({ upcoming_schedule: [expired, moved, unverified] }, { now });
  const view = createDeskView({ deskState: {}, now, companionPulse: pulse }).root.textContent;
  assert.match(view, /今天全天.*双日排演/);
  assert.doesNotMatch(view, /昨天|旧场|单日/);
  for (const filter of [spaceApi.filterDeskUpcoming48h, spaceApi.filterUpcoming7d]) {
    const items = filter(pulse.upcomingSchedule, now);
    assert.deepEqual(items.map((it) => it.id), [moved.id]);
    assert.equal(items[0].timeText, '今天全天');
    assert.deepEqual(filter(pulse.upcomingSchedule, new Date('2026-12-13T15:00:00Z')), []);
  }
});
