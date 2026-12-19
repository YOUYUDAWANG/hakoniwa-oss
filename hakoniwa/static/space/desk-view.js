// 姿态一：「当下台面」（desk-view.js）
// 设计准则：
// - 有卡片时字只待在左边一栏，右边留给画（2026-11-22 用户看过样板后选「A」：只摆开一件，其余各缩成一行）；没有卡片时这一页只留壁纸。
// - 台面克制只陈列：1 份主线引路手稿夹摆开 + 其余的事一行一件（点一下原地展开，同时只开一件）+ 1 行静默护盾低语与自留地小邮票。
// - 每一处结论均附原件核对入口（点击抽出 <dialog> 底册核对单），全界面零工程黑话。

import { createSanctuaryView } from './sanctuary-view.js';
import { createDeskKitWidget, isDeskKitCreation } from './desk-kit-widget.js';
import { api, el, post, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { openCellarSheet } from './cellar-dialog.js';
import { openWorkshopDrawer } from './workshop-drawer.js';
import { nameThen } from './space-api.js';
import * as spaceApi from './space-api.js';
import { stagger } from './motion.js';

// 台面卡片关联的那件提案（她摆卡时写的 action_payload：{kind: 'butler_item', item_id}）
export function linkedItemId(card) {
  const p = card?.actionPayload || card?.action_payload || null;
  if (p && (p.kind === 'butler_item' || p.kind === 'item') && p.item_id != null) return p.item_id;
  return card?.itemId ?? null;
}

// 有明确提案时，「聊聊」和台面气泡只按这件事接续。标题会改，同一卷宗也能先后关联多件事。
function deskItemScope(card) {
  const action = card?.actionPayload;
  if (!['item', 'butler_item'].includes(action?.kind)) return;
  const raw = action.item_id;
  const id = typeof raw === 'string' && /^[1-9]\d*$/.test(raw) ? Number(raw) : raw;
  if (Number.isSafeInteger(id) && id > 0) return { area: 'desk', object: 'item:' + id };
}

const MAX_DESK_ROWS = 6;   // 主卡下面最多排几行（agent 定的上限：再多就该去顶栏「等你定」里看）
const DECIDED_LINGER_MS = 10 * 1000;   // 定完那一行在台面上留多久（能撤销的这段时间里能撤），然后这张卡记成做完了

// 程序在「没什么可摆」时塞的占位主卡，不是用户要读的一张卡。
const PLACEHOLDER_LEAD_IDS = new Set(['empty', 'calm-desk']);
const PLACEHOLDER_LEAD_TITLE = '现在没有等你定的事';

// 列表编号只认行首「数字 + 点/顿号/括号 + 空格」，或单独的 - / • 后跟空格。
// 行会先 trim，所以「• 」会变成只剩记号；记号后面紧挨着字（11.15、3、4、-5）不是编号。
const LIST_MARK = /^(?:[-•](?:\s+|$)|\d+[.)）、](?:\s+|$)|[☐☑✓✔□■]\s*|\[(?: |x|X|✓)\]\s*)/;

function stripListMarks(line) {
  let s = String(line || '').trim();
  let prev = null;
  while (s && s !== prev) {
    prev = s;
    s = s.replace(LIST_MARK, '').trim();
  }
  return s;
}

/** 主位说明：一行一句，纯文字。不拆品目清单，不画勾选、圆点或数字项目符号。 */
export function formatCompassWhyNodes(text, elFn = el) {
  const lines = String(text || '')
    .replace(/\r\n?/g, '\n')
    .split('\n')
    .map(stripListMarks)
    .filter(Boolean);
  if (!lines.length) return [];
  let raw = lines.join('\n');
  raw = raw.replace(/([。！？；])[ \t]*\n+/g, '$1\n');
  raw = raw.replace(/([^\n。！？；])\n+/g, '$1 ');
  raw = raw.replace(/[ \t]+/g, ' ').replace(/([：:])\s+/g, '$1').trim();
  if (!raw) return [];
  const chunks = raw.split(/(?<=[。！？；])/).map((s) => s.trim()).filter(Boolean);
  return chunks.map((t) => elFn('p', { class: 'sp-compass-why' }, t));
}

function leadIsReal(compass) {
  if (!compass || typeof compass !== 'object') return false;
  if (PLACEHOLDER_LEAD_IDS.has(compass.id)) return false;
  const title = String(compass.title || '').trim();
  if (!title || title === PLACEHOLDER_LEAD_TITLE) return false;
  return true;
}

/** 就地定事选项：优先用完整 options；若只有 action.options 字符串列表，补成 {label, does}。
 * 否则会出现 is-deciding 卡但 `.say-opts .btn` 为空（台面测曾踩到）。 */
export function coerceDecisionOptions(item) {
  const raw = Array.isArray(item?.options) ? item.options.filter(Boolean) : [];
  if (raw.length) {
    return raw.map((o) => (typeof o === 'string'
      ? { label: o, does: item?.action?.type === 'inquire' ? 'answer' : 'accept' }
      : o));
  }
  const act = Array.isArray(item?.action?.options) ? item.action.options : [];
  if (!act.length) return [];
  const does = item?.action?.type === 'inquire' ? 'answer' : 'accept';
  return act.map((o) => (typeof o === 'string' ? { label: o, does } : o)).filter((o) => o && o.label);
}

/** 交付卡的标题：编程手起的任务名常常是一串英文代号（线上出现过「non-retryable rejection exits done」），
 * 他不看代码，读不出是什么事。没有一个中文字的就不拿来当标题，换成「哪个项目的一处改动」；改了什么由卡片正文说。 */
export function handoffTitle(ws) {
  const raw = String(ws?.taskTitle || ws?.title || '').trim();
  if (/[\u3400-\u9fff\u3040-\u30ff]/.test(raw)) return raw;
  const project = String(ws?.project || '').trim();
  return project ? `${project}的一处改动` : '一处交回来的改动';
}

/** 交付卡正文那句事实：谁交回来的、检查和复查怎么样、现在什么状态。
 * 「改了 6 个文件，115 项检查通过」这类数字不上台面（2026-11-22 他看过去掉数字的样板后说都可以做），点「去看看再定」里面有；
 * 检查没过的照原样说，那是他要知道的。 */
export function handoffFacts(ws) {
  const checks = String(ws?.checksText || '').trim();
  return [
    nameThen(ws?.coderHand, '交回来的改动'),
    /^\d+ 项检查通过$/.test(checks) ? '检查都过了' : checks,
    ws?.reviewed ? ws.reviewWords : '',   // 真有人复查过才说；没人复查的那种状态，后面那半句已经说了
    ws?.stateFact,
  ].filter(Boolean).join('，');
}

/** 台面上现在摆着的那几件，给搜索没输字时当「今天的事」列出来：[{ title, tag }]。 */
export function deskTodayItems(d = {}) {
  const out = [];
  if (!d || d.unavailable) return out;
  if (leadIsReal(d.leadCompass)) out.push({ title: String(d.leadCompass.title).trim(), tag: d.leadCompass.kicker || '' });
  const ws = (Array.isArray(d.workshopItems) ? d.workshopItems : [])[0];
  if (ws && typeof ws === 'object') out.push({ title: handoffTitle(ws), tag: ws.stateShort || ws.stateLabel || '' });
  for (const c of (Array.isArray(d.curatedCards) ? d.curatedCards : [])) {
    if (c && String(c.title || '').trim()) out.push({ title: String(c.title).trim(), tag: c.badge || '' });
  }
  return out.slice(0, 6);
}

function curatedIsReal(cards) {
  return (Array.isArray(cards) ? cards : []).some((c) => c && String(c.title || '').trim());
}

function workshopIsReal(items) {
  const w = (Array.isArray(items) ? items : [])[0];
  return Boolean(w && typeof w === 'object');
}

/** 只有一笔明确命中的到期事项才折叠；文案与品牌名称不参与身份判断。 */
export function dueMentionedOnDesk(item, d = {}) {
  const key = String(item?.key || '');
  if (!key.startsWith('due:')) return false;
  const lead = d.leadCompass && leadIsReal(d.leadCompass) ? d.leadCompass : null;
  return [lead, ...(d.curatedCards || [])].some(card =>
    (card?.evidenceRefs || card?.evidence_refs || []).some(ref => ref?.kind === 'due' && ref.id === key));
}

/** 台面低语提醒的稳定收起标识：按单次到期日/日程/心愿隔离，下周期再到期仍会提醒。 */
export function whisperDismissKey(kind, item) {
  if (!item || typeof item !== 'object') return '';
  if (kind === 'due') {
    if (typeof item.key === 'string' && item.key.startsWith('due:')) return item.key;
    const k = String(item.kind || 'renew').trim().toLowerCase();
    const dt = String(item.date || '').trim();
    const title = String(item.title || '').trim().toLowerCase();
    return title ? `due:${k}:${dt}:${title}` : '';
  }
  if (kind === 'schedule') {
    const id = String(item.id || item.undoItemId || item.title || '').trim();
    // 同一 UTC 日可能横跨东京的两天；收起只对原定的那一次生效。
    const start = Date.parse(item.startAt || item.start_at || '');
    return id && Number.isFinite(start) ? `sched:${id}:${start}` : '';
  }
  if (kind === 'wish') {
    const id = String(item.slug || item.id || item.title || '').trim().toLowerCase();
    return id ? `wish:${id}` : '';
  }
  return '';
}

function whisperExpiresAt(kind, item) {
  const rawDate = kind === 'due' ? item?.date : (kind === 'schedule' ? (item?.endAt || item?.startAt || item?.start_at) : '');
  const s = String(rawDate || '').trim();
  if (!s) return null;
  const parsed = new Date(/^\d{4}-\d{2}-\d{2}$/.test(s) ? `${s}T23:59:59Z` : s);
  if (Number.isNaN(parsed.getTime())) return null;
  return new Date(parsed.getTime() + 2 * 24 * 3600 * 1000).toISOString();
}

function extractDeskPulseWhispers(pulse, now, localDismissed = null) {
  if (!pulse || typeof pulse !== 'object') {
    return { upcoming48h: [], hitWishes: [], dueSoon: [], isViewer: false };
  }
  const dismissed = new Set([
    ...(Array.isArray(pulse.dismissedWhispers) ? pulse.dismissedWhispers : []),
    ...(Array.isArray(pulse.dismissed_whispers) ? pulse.dismissed_whispers : []),
    ...(localDismissed || []),
  ]);
  const rawSched = pulse.upcomingSchedule || pulse.upcoming_schedule || [];
  const rawWishes = pulse.hitWishes || pulse.hit_wishes || [];
  const upcoming48hAll = typeof spaceApi.filterDeskUpcoming48h === 'function'
    ? spaceApi.filterDeskUpcoming48h(rawSched, now, 10)
    : [];
  // 已保存的旧版日期键仍按原期限有效；不再写入这种粗粒度的键。
  const upcoming48h = upcoming48hAll.filter((s) => !dismissed.has(whisperDismissKey('schedule', s))
    && !dismissed.has(`sched:${s.id}:${s.startAt.slice(0, 10)}`)).slice(0, 2);
  const hitWishesAll = typeof spaceApi.selectDeskHitWishes === 'function'
    ? spaceApi.selectDeskHitWishes(rawWishes, 6, { now })
    : [];
  const hitWishes = hitWishesAll.filter((w) => !dismissed.has(whisperDismissKey('wish', w))).slice(0, 2);
  const isViewer = Boolean(
    pulse.isViewer
    || pulse.read_only
    || pulse.is_viewer
    || (typeof spaceApi.isViewerSessionSync === 'function' && spaceApi.isViewerSessionSync()),
  );
  const rawDue = Array.isArray(pulse.dueSoon) ? pulse.dueSoon
    : (Array.isArray(pulse.due_soon) && typeof spaceApi.normalizeDueItem === 'function' ? pulse.due_soon.map(spaceApi.normalizeDueItem).filter(Boolean) : []);
  const dueSoon = rawDue.filter((it) => !dismissed.has(whisperDismissKey('due', it))).slice(0, 3);
  const renewalSource = pulse.renewalSource || pulse.renewal_source;
  const renewalMsg = isViewer ? '' : renewalSource === 'unknown' ? '年轮续费暂未核实'
    : renewalSource === 'stale' ? '年轮续费暂用上次记录' : '';
  const calendarSource = pulse.calendarSource || pulse.calendar_source;
  const calendarNote = isViewer ? '' : calendarSource === 'stale' ? '外部日历暂用上次记录'
    : calendarSource === 'unknown' ? '外部日历暂未核实' : '';
  return { upcoming48h, hitWishes, dueSoon, isViewer, sourceNote: [renewalMsg, calendarNote].filter(Boolean).join(' · ') };
}

/** 台面没有要读的卡片，且未来 48 小时内无日程、没有快到期的事、也无命中的心愿好价时，保持 100% 空无一物的纯享壁纸。 */
export function deskIsPureWallpaper(d = {}, pulse = null, { now } = {}) {
  const safeDesk = d || {};
  if (safeDesk.unavailable) return false;   // 读不到不等于空：那句「台面读不到」要显示出来
  if (workshopIsReal(safeDesk.workshopItems)) return false;
  if (curatedIsReal(safeDesk.curatedCards)) return false;
  if (leadIsReal(safeDesk.leadCompass)) return false;
  if (pulse) {
    const { upcoming48h, hitWishes, dueSoon, sourceNote } = extractDeskPulseWhispers(pulse, now);
    if (upcoming48h.length > 0 || hitWishes.length > 0 || dueSoon.length > 0 || sourceNote) return false;
  }
  return true;
}

export function createDeskView({
  deskState,
  cartridge,
  companionPulse = null,
  now = null,
  onAskNijika,
  onSwitchPosture,
  onRefreshDesk,
  onRollbackDesk,
  onMarkCard,
  onDismissWhisper = null,
  getPendingItem = null,   // (id) → 还在等你定的那件提案；还没取到数据 undefined，已经不在待定里 null
  // 画那张定事卡的函数（decide-sheet.js 的 embedDecision），由外壳传进来：台面不直接引它，
  // 免得把旧桌面那一串模块拖进来（node 里单测台面时会因为它们碰 document 而起不来）
  renderDecision = null,
  onOpenChat = null,
  onDecided = null,        // 在台面上定了一件（或撤销了）：顶栏「等你定」跟着重取
  onOpenBriefs = null,     // 点主页底沿「早报 / 周报 · 未读」胶囊重开周期简报弹层
  grokHub = null,          // 线上空间壳注入的 Grok Bot 主动工作台 + 底部悬浮指挥岛（独立单测保持原纯壁纸行为）
}) {
  let openRowKey = null;   // 缩成一行的那几件里现在摆开的是哪件（同时只开一件）；重画时照这个还原
  let rowTouched = false;  // 他自己点过展开/收起以后，不再替他把第一件摆开
  let unreadBriefs = [];   // 未读的新鲜周期简报（稍后再看时留一枚轻量入口在主页）
  // 嵌进台面卡片的定事卡：同一件提案在两次重画之间用同一份 DOM，展开的依据、打到一半的字、正在等服务器回话的按钮都不丢
  const decisionNodes = new Map();   // itemId → { sig, cardId, node, settled, timer }
  const decisionOpenIds = new Set();
  const markingCards = new Set();    // 正在提交做完/收起的卡片 ID，防双击重入与 409
  let draftExpanded = false;   // 默认收起：主卡先只说事和理由，她铺好的那半步点一下再看
  let pulseState = companionPulse || null;
  const undoingIds = new Set();
  const localDismissedWhispers = new Set();
  const dismissingWhispers = new Set();
  const widgets = new Map();
  let disposed = false;
  let deskStaggered = false;   // 台面卡片列第一次出现才依次进场；数据刷新重画不重播

  // 跨端专注 / 出门倒计时轻浮条（对接 /api/life/adhd/active，无活跃会话时零占位完全隐形）
  let focusSession = null;     // { session_id, kind, title, target_at, remaining_sec, endsAtMs, revision }
  let focusBusy = false;
  let focusReadSeq = 0;
  let focusPollTimer = 0;
  let focusTickTimer = 0;
  let focusTimerEl = null;

  function formatFocusRemaining(endsAtMs, kind) {
    if (!Number.isFinite(endsAtMs)) return '';
    const rem = Math.max(0, Math.ceil((endsAtMs - Date.now()) / 1000));
    if (rem <= 0) return kind === 'departure' ? '该出门了' : '到点了';
    const h = Math.floor(rem / 3600);
    const m = Math.floor((rem % 3600) / 60);
    const s = rem % 60;
    const pad = (n) => String(n).padStart(2, '0');
    return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`;
  }

  function stopFocusTick() {
    if (focusTickTimer) {
      clearInterval(focusTickTimer);
      focusTickTimer = 0;
    }
  }

  function syncFocusTick() {
    stopFocusTick();
    if (!focusSession || !Number.isFinite(focusSession.endsAtMs) || disposed) return;
    const updateClock = () => {
      if (!focusSession || !focusTimerEl) return;
      const text = formatFocusRemaining(focusSession.endsAtMs, focusSession.kind);
      focusTimerEl.textContent = text;
      if (focusSession.endsAtMs <= Date.now()) stopFocusTick();
    };
    updateClock();
    if (focusSession.endsAtMs > Date.now()) {
      focusTickTimer = setInterval(updateClock, 1000);
      focusTickTimer?.unref?.();
    }
  }

  function normalizeFocusSession(raw) {
    if (!raw || typeof raw !== 'object' || !raw.session_id) return null;
    const targetMs = raw.target_at ? Date.parse(raw.target_at) : NaN;
    const remSec = Number.isFinite(Number(raw.remaining_sec)) ? Number(raw.remaining_sec) : null;
    const endsAtMs = Number.isFinite(targetMs)
      ? targetMs
      : (remSec != null ? Date.now() + Math.max(0, remSec) * 1000 : NaN);
    const kind = String(raw.kind || 'body_doubling');
    const fallback = kind === 'departure' ? '准备出门' : (kind === 'wind_down' ? '睡前收尾' : '专注中');
    return {
      session_id: String(raw.session_id),
      kind,
      title: String(raw.title || '').trim() || fallback,
      target_at: raw.target_at || null,
      remaining_sec: remSec,
      endsAtMs,
      revision: Number(raw.revision || 0),
    };
  }

  function focusSig(s) {
    return s ? `${s.session_id}|${s.kind}|${s.title}|${s.target_at || ''}|${s.revision}` : '';
  }

  async function refreshFocusSession() {
    if (disposed || focusBusy) return;
    if (typeof spaceApi.isFixtureMode === 'function' && spaceApi.isFixtureMode()) {
      const mock = typeof window !== 'undefined' ? window.__hkFixtureAdhd : null;
      const next = normalizeFocusSession(mock?.active_sessions?.[0] || null);
      if (focusSig(next) !== focusSig(focusSession)) {
        focusSession = next;
        render();
      }
      return;
    }
    if (typeof fetch !== 'function') return;
    const seq = ++focusReadSeq;
    try {
      const data = await api('/api/life/adhd/active');
      if (disposed || seq !== focusReadSeq) return;
      const next = normalizeFocusSession(Array.isArray(data?.active_sessions) ? data.active_sessions[0] : null);
      if (focusSig(next) !== focusSig(focusSession)) {
        focusSession = next;
        render();
      } else if (next && focusSession && Number.isFinite(next.endsAtMs)) {
        focusSession.endsAtMs = next.endsAtMs;
        syncFocusTick();
      }
    } catch { /* 静默跳过，不扰动台面 */ }
  }

  async function extendFocusSession() {
    if (!focusSession || focusBusy) return;
    focusBusy = true;
    focusReadSeq++;
    render();
    try {
      const res = await post(`/api/life/adhd/sessions/${encodeURIComponent(focusSession.session_id)}/extend`, { add_minutes: 10 });
      if (disposed) return;
      const updated = normalizeFocusSession(res?.session_id ? res : { ...focusSession, target_at: res?.target_at || focusSession.target_at, remaining_sec: res?.remaining_sec ?? (focusSession.remaining_sec != null ? focusSession.remaining_sec + 600 : 600), revision: Number(res?.revision ?? (focusSession.revision + 1)) });
      if (updated) focusSession = updated;
      toast('已顺延 10 分钟');
    } catch (err) {
      toast(err?.message || '顺延没成功，稍后再试', 'error');
    } finally {
      focusBusy = false;
      if (!disposed) {
        render();
        void refreshFocusSession();
      }
    }
  }

  async function endFocusSession() {
    if (!focusSession || focusBusy) return;
    const sid = focusSession.session_id;
    focusBusy = true;
    focusReadSeq++;
    render();
    try {
      await post(`/api/life/adhd/sessions/${encodeURIComponent(sid)}/end`, { status: 'completed', resume_note: '' });
      if (disposed) return;
      focusSession = null;
      stopFocusTick();
      toast('已收尾');
    } catch (err) {
      toast(err?.message || '没收尾成功，稍后再试', 'error');
    } finally {
      focusBusy = false;
      if (!disposed) {
        render();
        void refreshFocusSession();
      }
    }
  }

  function renderFocusBar(isViewer) {
    if (!focusSession) {
      focusTimerEl = null;
      stopFocusTick();
      return null;
    }
    const s = focusSession;
    const hasClock = Number.isFinite(s.endsAtMs);
    focusTimerEl = hasClock
      ? el('span', { class: 'sp-desk-focus-time num' }, formatFocusRemaining(s.endsAtMs, s.kind))
      : null;
    const bar = el('div', {
      class: `sp-desk-focus-bar${s.kind === 'departure' ? ' is-departure' : ''}`,
      role: 'status',
      'aria-live': 'off',
    },
      el('span', { class: 'sp-desk-focus-dot', 'aria-hidden': 'true' }),
      el('span', { class: 'sp-desk-focus-title' }, s.title),
      focusTimerEl,
      !isViewer && hasClock ? el('button', {
        type: 'button',
        class: 'sp-desk-focus-btn',
        disabled: focusBusy,
        onclick: () => void extendFocusSession(),
      }, '+10 分钟') : null,
      !isViewer ? el('button', {
        type: 'button',
        class: 'sp-desk-focus-btn is-done',
        disabled: focusBusy,
        onclick: () => void endFocusSession(),
      }, '完成') : null,
    );
    syncFocusTick();
    return bar;
  }

  const onFocusVisibility = () => {
    if (typeof document !== 'undefined' && document.visibilityState === 'visible') {
      void refreshFocusSession();
    }
  };
  async function refreshWidgets() {
    if (!spaceApi.fetchSanctuaryCreations) return;
    try {
      // 主页手头工具（Mini-PageKit）：放行全部 6 类合法组件库类型（同时最多一块），支持双向状态与快捷对话动作。
      const placed = (await spaceApi.fetchSanctuaryCreations()).filter((c) => c.placement === 'desk');
      const kitItems = placed.filter((c) => isDeskKitCreation(c)).slice(0, 1);
      const deskItems = kitItems.length ? kitItems : placed.filter((c) => !isDeskKitCreation(c));
      if (disposed) return;
      for (const [slug, view] of widgets) {
        if (!deskItems.some((c) => c.slug === slug)) {
          view.dispose();
          widgets.delete(slug);
        }
      }
      for (const c of deskItems) {
        const existing = widgets.get(c.slug);
        if (existing) {
          if (existing.version === c.version) continue;
          existing.dispose();
          widgets.delete(c.slug);
        }
        const created = isDeskKitCreation(c)
          ? createDeskKitWidget(c, { onAskNijika })
          : createSanctuaryView({ initialSlug: c.slug, embedded: true, companionPulse: {}, onAskNijika });
        created.version = c.version;
        widgets.set(c.slug, created);
      }
      render();
    } catch (err) {
      console.warn('[desk] refreshWidgets failed:', err);
    }
  }
  window.addEventListener('hakoniwa:resource-changed', refreshWidgets);

  const root = el('section', {
    class: 'sp-posture sp-desk-posture',
    'aria-label': '当下台面',
  });

  async function refreshPulse() {
    if (typeof spaceApi.fetchCompanionPulse !== 'function') return;
    try {
      const next = await spaceApi.fetchCompanionPulse(now ? { now } : {});
      pulseState = next;
      render();
    } catch (err) {
      console.warn('[desk] refreshPulse failed:', err);
      pulseState = { ...(pulseState || {}), unavailable: true, error: err?.message || '动态暂不可用' };
      render();
    }
  }

  async function handleUndoSchedule(item) {
    if (!item || item.undoItemId == null || typeof spaceApi.undoSchedule !== 'function') return;
    const undoId = item.undoItemId;
    if (undoingIds.has(undoId)) return;
    undoingIds.add(undoId);
    render();
    let saved = false;
    try {
      await spaceApi.undoSchedule(undoId);
      // Delayed pulse reads may still contain this exact reminder after a confirmed undo.
      localDismissedWhispers.add(whisperDismissKey('schedule', item));
      saved = true;
      toast('已撤回这项日程');
    } catch (err) {
      toast(err?.message || '暂时没能撤回这项日程', 'error');
    } finally {
      undoingIds.delete(undoId);
      if (!disposed) {
        render();
        if (saved) {
          void refreshPulse();
          onRefreshDesk?.();
        }
      }
    }
  }

  async function handleDismissWhisper(kind, item) {
    const key = whisperDismissKey(kind, item);
    const fn = onDismissWhisper || spaceApi.dismissDeskWhisper;
    if (!key || typeof fn !== 'function' || dismissingWhispers.has(key)) return;
    dismissingWhispers.add(key);
    render();
    try {
      const res = await fn(key, { expiresAt: whisperExpiresAt(kind, item) });
      localDismissedWhispers.add(key);
      if (pulseState && typeof pulseState === 'object') {
        const nextList = Array.isArray(res?.dismissed_whispers)
          ? res.dismissed_whispers
          : [...new Set([...(pulseState.dismissedWhispers || pulseState.dismissed_whispers || []), key])];
        pulseState = { ...pulseState, dismissedWhispers: nextList, dismissed_whispers: nextList };
      }
      toast('已收起这条提醒');
    } catch (err) {
      toast(err?.message || '没收起成功，再点一次试试', 'error');
    } finally {
      dismissingWhispers.delete(key);
      if (!disposed) render();
    }
  }

  function renderWhisperList(upcoming48h, hitWishes, isViewer, dueSoon = [], sourceNote = '') {
    if (!upcoming48h.length && !hitWishes.length && !dueSoon.length && !sourceNote) return null;
    const dismissBtn = (kind, item, labelText) => {
      if (isViewer) return null;
      const key = whisperDismissKey(kind, item);
      if (!key) return null;
      const busy = dismissingWhispers.has(key);
      return el('button', {
        type: 'button',
        class: 'desk-whisper-dismiss',
        disabled: busy,
        title: '收起，先不看',
        'aria-label': `收起提醒：${labelText}`,
        onclick: (e) => {
          e.stopPropagation();
          handleDismissWhisper(kind, item);
        },
      }, spIcon('close'));
    };

    // 快到期的事排最前（2026-11-15 用户决定早上台面放到期提醒；2026-11-26 补可随时收起，不再常驻首页）。点文字带进说话栏，点 × 收起。
    const dueRows = dueSoon.map((it) => {
      const ask = () => onAskNijika?.({
        area: '快到期',
        title: it.title,
        prompt: `${it.title}${it.whenText}${it.label}，`,
        focusInput: true,
      });
      return el('div', { class: `desk-whisper-row is-due${it.daysLeft <= 1 ? ' is-urgent' : ''}`, role: 'listitem' },
        el('button', { type: 'button', class: 'desk-whisper-due', onclick: ask, 'aria-label': `${it.whenText}${it.label}：${it.title}，展开聊聊` },
          el('span', { class: 'desk-whisper-time' }, it.whenText),
          el('span', { class: 'desk-whisper-sep', 'aria-hidden': 'true' }, '·'),
          el('span', { class: 'desk-whisper-title' }, it.title),
          el('span', { class: 'desk-whisper-due-label' }, it.label)),
        dismissBtn('due', it, `${it.whenText}${it.label} ${it.title}`));
    });

    const scheduleRows = upcoming48h.map((s) => {
      const canUndo = Boolean(s.isLocal && s.undoItemId != null && !isViewer);
      const isUndoing = undoingIds.has(s.undoItemId);
      return el('div', { class: 'desk-whisper-row is-schedule', role: 'listitem' },
        el('span', { class: 'desk-whisper-body' },
          el('span', { class: 'desk-whisper-time num' }, s.timeText),
          el('span', { class: 'desk-whisper-sep', 'aria-hidden': 'true' }, '·'),
          el('span', { class: 'desk-whisper-title' }, s.title),
          s.location ? el('span', { class: 'desk-whisper-loc' }, s.location) : null,
        ),
        canUndo ? el('button', {
          type: 'button',
          class: 'desk-whisper-undo',
          disabled: isUndoing,
          'aria-label': `撤回日程「${s.title}」`,
          onclick: (e) => {
            e.stopPropagation();
            handleUndoSchedule(s);
          },
        }, isUndoing ? '撤回中' : '撤回') : null,
        dismissBtn('schedule', s, s.title),
      );
    });

    const wishRows = hitWishes.map((w) => {
      const askAboutWish = () => {
        if (!onAskNijika) return;
        const summaryHint = w.hitSummary ? `（${w.hitSummary}）` : '';
        onAskNijika({
          area: '心愿好价',
          title: w.title,
          prompt: `心愿单里的「${w.title}」降到 ${w.priceText || '目标好价'} 了${summaryHint}，帮我看看值不值得现在收？`,
          focusInput: true,
        });
      };

      const innerNodes = [
        el('span', { class: 'desk-whisper-wish-kicker' }, '好价到了'),
        el('span', { class: 'desk-whisper-sep', 'aria-hidden': 'true' }, '·'),
        el('span', { class: 'desk-whisper-wish-title' }, w.title),
        w.priceText ? el('span', { class: 'desk-whisper-wish-price num' }, w.priceText) : null,
      ];

      if (w.url) {
        return el('div', { class: 'desk-whisper-row is-wish', role: 'listitem' },
          el('a', {
            class: 'desk-whisper-wish-link',
            href: w.url,
            target: '_blank',
            rel: 'noopener noreferrer',
          }, ...innerNodes),
          onAskNijika ? el('button', {
            type: 'button',
            class: 'desk-whisper-chat',
            'aria-label': `展开聊聊「${w.title}」`,
            onclick: (e) => {
              e.stopPropagation();
              askAboutWish();
            },
          }, '聊聊') : null,
          dismissBtn('wish', w, w.title),
        );
      }

      return el('div', { class: 'desk-whisper-row is-wish', role: 'listitem' },
        el('button', {
          type: 'button',
          class: 'desk-whisper-wish-link is-button',
          onclick: askAboutWish,
        }, ...innerNodes),
        dismissBtn('wish', w, w.title),
      );
    });

    return el('div', {
      class: 'desk-whisper-list',
      role: 'list',
      'aria-label': '快到期的事、近期日程与心愿好价',
    }, ...dueRows, ...scheduleRows, ...wishRows, sourceNote ? el('small', { class: 'sp-muted-note', role: 'listitem' }, sourceNote) : null);
  }

  // 副卡能收成一行用的那颗按钮：收着时只露徽标和标题，整行可点；摆开后点标题那一行收回去。
  // 只改类名，不重画：卡里正在等服务器回话的按钮、打到一半的字都不丢。
  function foldToggle(row, rows) {
    const label = (r) => `${r.key === openRowKey ? '收起' : '展开'}：${r.title || ''}`;
    const sync = () => {
      for (const r of rows) {
        const open = r.key === openRowKey;
        r.node?.classList.toggle('is-folded', !open);
        r.toggle?.setAttribute('aria-expanded', String(open));
        r.toggle?.setAttribute('aria-label', label(r));
      }
    };
    return el('button', {
      type: 'button',
      class: 'sp-row-toggle',
      'aria-expanded': String(row.key === openRowKey),
      'aria-label': label(row),
      onclick: (e) => {
        e.stopPropagation();
        rowTouched = true;
        openRowKey = openRowKey === row.key ? null : row.key;
        sync();
      },
    }, spIcon('chevronRight'));
  }

  function deskHasCard(d, cardId) {
    if (!d || !cardId) return false;
    if (cardId === 'reason') return Boolean(d.reasonNote && !d.reasonHidden);
    if (leadIsReal(d.leadCompass) && String(d.leadCompass.id || '') === cardId) return true;
    if ((Array.isArray(d.curatedCards) ? d.curatedCards : []).some((c) => c && String(c.id || '') === cardId)) return true;
    return (Array.isArray(d.workshopItems) ? d.workshopItems : []).some(
      (w) => w && (w.deliverableId ? `ws:${w.deliverableId}` : String(w.id || '')) === cardId,
    );
  }

  function cancelDecisionTimersForCard(cardId) {
    for (const [k, entry] of decisionNodes) {
      if (entry.cardId === cardId) {
        clearTimeout(entry.timer);
        decisionNodes.delete(k);
      }
    }
  }

  // 只带按钮渲染当时的展示凭据。刷新后即使 ID 没换，也可能已是另一笔到期事项。
  function markSnapshot(markToken) {
    return { version: deskState.version, updatedAt: deskState.updatedAt, markToken };
  }

  // 每张卡右上角的两个小按钮：做完了 / 收起。用户 2026-11-12：「看起来像是通知 但是完全没法消掉 就不太合理」
  function markButtons(cardId, { canDone = true, markToken } = {}) {
    if (!cardId || !onMarkCard) return null;
    const shown = markSnapshot(markToken);
    const busy = markingCards.has(cardId);
    // 「做完了」带字：只有一个 ✓ 时看不出点了会怎样（agy 验收：和卡片里「已经做了的」撞意思）；✕ 人人认得，只留图标
    const btn = (verdict, icon, label, text = '') => el('button', {
      type: 'button',
      class: `sp-mark-btn${text ? ' has-label' : ''}`,
      disabled: busy,
      title: label,
      'aria-label': label,
      onclick: async (e) => {
        e.stopPropagation();
        if (markingCards.has(cardId)) return;
        cancelDecisionTimersForCard(cardId);
        markingCards.add(cardId);
        render();
        try {
          await onMarkCard(cardId, verdict, { shown });
        } finally {
          markingCards.delete(cardId);
          if (!disposed && deskHasCard(deskState, cardId)) render();
        }
      },
    }, spIcon(icon), text ? el('span', {}, text) : null);
    return el('div', { class: 'sp-card-marks' },
      canDone ? btn('done', 'check', '做完了', '做完了') : null,
      btn('hide', 'close', '收起，先不看'),
    );
  }

  function render() {
    const d = deskState || {};
    if (d.unavailable) {
      // 台面接口读不到：照实写一句，不当成「台面是空的」（那是「没有等你定的事」的意思）
      for (const cls of ['is-pure-wallpaper', 'is-empty-desk', 'is-empty', 'is-whisper-only']) root.classList.remove(cls);
      root.replaceChildren(el('div', { class: 'sp-desk-column' },
        el('p', { class: 'sp-muted-note sp-desk-unavailable', role: 'status' }, '台面读不到，稍后再试')));
      return;
    }
    const effectiveNow = now || new Date();
    const hasCards = workshopIsReal(d.workshopItems) || curatedIsReal(d.curatedCards) || leadIsReal(d.leadCompass);
    const whispers = extractDeskPulseWhispers(pulseState, effectiveNow, localDismissedWhispers);
    const { upcoming48h, hitWishes, isViewer, sourceNote } = whispers;
    const dueSoon = whispers.dueSoon.filter((it) => !dueMentionedOnDesk(it, d));
    const hasWhispers = upcoming48h.length > 0 || hitWishes.length > 0 || dueSoon.length > 0 || Boolean(sourceNote);

    // 没有主位卡、精选卡、交付卡，也没有 48h 日程、命中好价、活跃专注会话和可见 Grok 任务时：100% 壁纸纯享。
    const hasFocus = Boolean(focusSession);
    const hasGrok = Boolean(grokHub?.hasVisibleContent?.());
    const pure = !hasCards && !hasWhispers && !widgets.size && !hasFocus && !hasGrok;
    const whisperOnly = !hasCards && !hasGrok && (hasWhispers || hasFocus) && !widgets.size;
    root.classList.toggle('is-pure-wallpaper', pure);
    root.classList.toggle('is-empty-desk', pure);
    // is-empty 留给顶栏投影：纯享卸掉暗纱后，图标要自己带影子
    root.classList.toggle('is-empty', pure);
    root.classList.toggle('is-whisper-only', whisperOnly);

    const compass = leadIsReal(d.leadCompass) ? d.leadCompass : null;
    const wsItem = hasCards ? ((d.workshopItems || [])[0] || null) : null;
    const cards = hasCards ? (d.curatedCards || []) : [];

    // 台面记录（排布备注与退回上一版）：统一折进角落/底沿可展开的「台面记录」，不占首屏第一行。
    // 程序自己排的那一版没有「上一版」可言，不画记录入口。
    const renderDeskHistory = () => {
      if (d.curatedBy === 'system') return null;
      const showNote = !d.reasonHidden && Boolean(d.reasonNote);
      if (!d.canRollback && !showNote) return null;
      return el('details', { class: 'sp-desk-history' },
        el('summary', { title: '台面记录', 'aria-label': '台面记录' }, spIcon('clock')),
        el('div', { class: 'sp-desk-history-body' },
          showNote ? el('p', {}, d.reasonNote) : null,
          d.canRollback ? el('button', {
            type: 'button',
            class: 'sp-ghost-link',
            title: '退回上一版台面',
            onclick: () => onRollbackDesk?.(),
          }, '退回上一版台面') : null,
        ),
      );
    };
    const history = renderDeskHistory();
    const shortKind = (k) => ({ '早报': '早报', '周回顾': '周报', '月报': '月报', '年度回顾': '年报' }[k] || k || '简报');
    const renderBriefPill = () => {
      if (!onOpenBriefs || !unreadBriefs.length) return null;
      const label = `${unreadBriefs.map((b) => shortKind(b.kind)).join(' / ')} · 未读`;
      return el('button', {
        type: 'button',
        class: 'sp-brief-pill',
        onclick: () => onOpenBriefs(unreadBriefs[0]?.id),
      },
        el('span', { class: 'sp-brief-pill-dot', 'aria-hidden': 'true' }),
        spIcon('zine'),
        el('span', {}, label),
      );
    };
    const briefPill = renderBriefPill();

    // 壁纸纯享：不画卡、低语条、护盾和自留地，绝不渲染任何「暂无近期日程」占位框。
    // 有留言、可退回或未读简报（稍后再看）时，只在底角留轻入口，不破坏壁纸纯享。
    if (pure) {
      root.replaceChildren(...[
        briefPill ? el('div', { class: 'sp-desk-pure-corner' }, briefPill) : null,
        history,
      ].filter(Boolean));
      return;
    }

    const focusBar = renderFocusBar(isViewer);
    const whisperList = renderWhisperList(upcoming48h, hitWishes, isViewer, dueSoon, sourceNote);

    // 核心手稿夹（Lead Compass）
    const compassCard = compass ? renderCompassFolder(compass) : null;

    // 其余的事：一行一件，排在主卡下面（交付卡在前，随手卡在后）。点一行原地摆开，同时只开一件。
    // 原来是右边并排两张、多了翻页；现在每件都有自己的一行，不用翻页。
    const rows = [];
    if (wsItem) rows.push({ key: wsItem.deliverableId ? `ws:${wsItem.deliverableId}` : String(wsItem.id || wsItem.t3ThreadId || wsItem.taskTitle || wsItem.title || ''), title: handoffTitle(wsItem), draw: (t) => renderWorkshopArtifact(wsItem, t) });
    cards.slice(0, MAX_DESK_ROWS - rows.length).forEach((c, idx) => {
      rows.push({ key: `card:${c.id ?? idx}`, title: c.title, draw: (t) => renderCuratedCard(c, t) });
    });
    if (openRowKey && !rows.some((r) => r.key === openRowKey)) openRowKey = null;
    // 没有主卡时第一件自己摆开，免得一打开全是收着的行
    if (!compassCard && rows.length && openRowKey == null && !rowTouched) openRowKey = rows[0].key;
    for (const r of rows) {
      r.toggle = foldToggle(r, rows);
      r.node = r.draw(r.toggle);
      r.node.classList.add('sp-desk-row');
      r.node.classList.toggle('is-folded', r.key !== openRowKey);
    }

    const artifactGrid = rows.length
      ? el('div', { class: 'sp-desk-artifacts' },
          compassCard ? el('p', { class: 'sp-desk-rest-label' }, `还有 ${rows.length} 件`) : null,
          ...rows.map((r) => r.node))
      : null;

    // 台面底沿：未读简报轻入口 + 静默护盾低语 + 自留地新礼物邮票（仅有桌面卡片时展示）+ 可展开的台面记录
    const footItems = [
      briefPill,
      hasCards && d.shieldWhisper?.text ? el('button', {
        type: 'button',
        class: 'sp-shield-pill',
        title: '查看今天收起的提醒',
        onclick: () => openCellarSheet({
          kind: d.shieldWhisper.refKind || 'shield',
          id: 'today',
          label: '今天收起的提醒',
          onAskNijika,
        }),
      },
        spIcon('shield'),
        el('span', {}, d.shieldWhisper.text),
      ) : null,
      history,
    ].filter(Boolean);
    const footBar = footItems.length ? el('div', { class: 'sp-desk-foot' }, ...footItems) : null;

    const colClasses = [
      'sp-desk-column',
      whisperOnly ? 'is-whisper-only' : '',
      focusBar ? 'has-focus-bar' : '',
    ].filter(Boolean).join(' ');
    const deskColumn = el('div', { class: colClasses },
      grokHub ? grokHub.hubRoot : null,
      focusBar,
      compassCard,
      artifactGrid,
      whisperList,
      ...[...widgets.values()].map(v => v.root),
      footBar,
    );

    root.replaceChildren(deskColumn);
    if (!deskStaggered) {
      deskStaggered = true;
      stagger(deskColumn.children, { from: 'rise', dist: 6, step: 24 });
    }
  }

  /**
   * 台面卡片关联了一件还在等你定的提案：就地给选项，点了就定（2026-11-15）。
   * 设计约定：「点击拍板是去是留竟然是对话 我觉得这种就完全没有智能」。和顶栏「等你定」是同一张定事卡、同一套逻辑。
   * 返回 null 表示没有关联、或者还在取数据；返回 'settled-elsewhere' 表示这件已经不在待定里（在别处定过了）。
   */
  function decisionBlock(cardId, card) {
    const itemId = linkedItemId(card);
    if (itemId == null || !renderDecision) return null;
    const key = String(itemId);
    const cached = decisionNodes.get(key);
    if (cached?.settled) return cached.node;   // 刚在这里定完：那一行留着，等它把这张卡记成做完了
    const item = getPendingItem ? getPendingItem(itemId) : undefined;
    if (item === undefined) return null;
    if (item === null) return 'settled-elsewhere';
    const options = coerceDecisionOptions(item);
    // 提问（action.type === 'inquire'）无预设选项时卡内自带就地输入框；其余无选项空壳才跳过嵌入
    if (!options.length && item.action?.type !== 'inquire' && item.kind === '叩问') return null;
    const sig = JSON.stringify([item.status, item.title, item.did, options, item.evidence, item.revision]);
    if (cached && cached.sig === sig) return cached.node;
    // 她摆卡时写的「先做了的」：提案自己没写「做了什么」时补上；选项统一成 sayCard 能画按钮的形状
    const it = {
      ...(item.did ? item : { ...item, did: card.halfStep || '' }),
      options,
    };
    const entry = { sig, cardId, shown: markSnapshot(card.markToken), node: null, settled: false, timer: null };
    entry.node = renderDecision(it, {
      primary: true,
      foldTitle: '已提前准备',
      openIds: decisionOpenIds,
      onOpenChat,
      onSettled: (_node, _it, how) => {
        if (how === 'reworded') { entry.sig = ''; onDecided?.(); return; }
        entry.settled = true;
        onDecided?.();
        clearTimeout(entry.timer);
        entry.timer = setTimeout(() => {
          // 她接着在办、结果要写回这张卡的，或卡片已因手动标记/新版台面消失：不再补打 mark
          if (!entry.settled || entry.following || disposed || decisionNodes.get(key) !== entry) return;
          decisionNodes.delete(key);
          if (!deskHasCard(deskState, cardId) || markingCards.has(cardId)) return;
          onMarkCard?.(cardId, 'done', { quiet: true, shown: entry.shown });   // 定了的事，这张台面卡也就做完了
        }, DECIDED_LINGER_MS);
      },
      onReopened: () => {
        clearTimeout(entry.timer);
        decisionNodes.delete(key);
        onDecided?.();
      },
      onFollow: () => { entry.following = true; },
    });
    decisionNodes.set(key, entry);
    return entry.node;
  }

  // 真要展开聊的才进对话，按钮上写明会进对话（不再把二选一的事做成「去聊天」）
  function chatLink(card, { quiet = true } = {}) {
    if (!onAskNijika) return null;
    const scope = deskItemScope(card);
    const focus = scope ? { app_label: '台面', kind: 'butler_item', id: scope.object, title: card.title } : undefined;
    return el('button', {
      type: 'button',
      class: quiet ? 'sp-ghost-link sp-chat-about' : 'sp-btn sp-btn-tonal sp-chat-about',
      title: '打开对话并附带这张卡片',
      onclick: () => onAskNijika({ area: '台面', title: card.title, scope, focus, prompt: '', focusInput: true }),
    }, spIcon('chats'), el('span', {}, '到对话里聊这件事'));
  }

  function renderCompassFolder(compass) {
    const decision = decisionBlock(compass.id, compass);
    if (decision && decision !== 'settled-elsewhere') {
      // 定完那一行自带「去聊天看」，不再另挂一个进对话的按钮
      const settled = decisionNodes.get(String(linkedItemId(compass)))?.settled;
      return el('article', { class: 'sp-glass-card sp-compass-card is-deciding' },
        markButtons(compass.id, compass),
        compass.kicker ? el('div', { class: 'sp-compass-top' }, el('span', { class: 'sp-kicker-pill' }, compass.kicker)) : null,
        el('h1', { class: 'sp-compass-title' }, compass.title),
        ...(compass.whyNow ? [el('div', { class: 'sp-compass-why-block' }, ...formatCompassWhyNodes(compass.whyNow))] : []),
        decision,
        settled ? null : el('div', { class: 'sp-card-actions sp-compass-chat' }, chatLink(compass)),
      );
    }
    const linked = linkedItemId(compass) != null;
    const hasDraft = Boolean(compass.halfStep);
    const toggleBtn = hasDraft ? el('button', {
      type: 'button',
      class: 'sp-draft-toggle',
      'aria-expanded': String(draftExpanded),
      onclick: () => {
        draftExpanded = !draftExpanded;
        render();
      },
    },
      // 这里拿不到 render() 里的 d：用外层的 deskState（2026-11-12 写成 d.curatedBy，默认标题去掉后整页报 d is not defined）
      // 写明是她做的：只写「我已经做了的」，会被读成「你自己已经做了」，和右上角的「做完了」分不清
      el('span', {}, compass.halfStepTitle || (deskState?.curatedBy === 'system' ? '已经做了的' : '已提前准备')),
      spIcon(draftExpanded ? 'chevronDown' : 'chevronRight'),
    ) : null;

    const draftSheet = (hasDraft && draftExpanded)
      ? el('div', { class: 'sp-compass-draft' },
          el('p', {}, compass.halfStep),
        )
      : null;

    const refChips = (compass.evidenceRefs || []).map((r) => el('button', {
      type: 'button',
      class: 'sp-ref-chip',
      onclick: () => openCellarSheet({ kind: r.kind, id: r.id, label: r.label, onAskNijika }),
    }, spIcon('fileText'), el('span', {}, r.label)));

    // 这张卡没有可以就地定的事：唯一能做的是去对话里接着说，按钮就照实写「到对话里聊这件事」。
    // 原来一律写她起的「拍板留还是停」加一个外链箭头，点了却是进对话（2026-11-15 需求：「这种就完全没有智能」）。
    // 关联的提案已经在别处定过了：照实说一句，不再摆按钮。
    const settledLine = decision === 'settled-elsewhere'
      ? el('p', { class: 'sp-compass-settled' }, spIcon('check'), el('span', {}, '这件你已经定过了'))
      : null;

    return el('article', { class: 'sp-glass-card sp-compass-card' },
      markButtons(compass.id, compass),
      compass.kicker ? el('div', { class: 'sp-compass-top' }, el('span', { class: 'sp-kicker-pill' }, compass.kicker)) : null,
      el('h1', { class: 'sp-compass-title' }, compass.title),
      ...(compass.whyNow ? [el('div', { class: 'sp-compass-why-block' }, ...formatCompassWhyNodes(compass.whyNow))] : []),
      toggleBtn,
      draftSheet,
      settledLine,
      el('div', { class: 'sp-card-actions' },
        el('div', { class: 'sp-ref-group' }, ...refChips),
        // 关联了提案但还没取到：先不摆按钮，免得一闪一个「去对话」
        linked && !settledLine && decision == null ? null : chatLink(compass, { quiet: false }),
      ),
    );
  }

  function renderWorkshopArtifact(ws, toggle = null) {
    const isLiveThread = !ws.deliverableId && Boolean(ws.t3ThreadId);
    const facts = isLiveThread
      ? [ws.environmentLabel || '工坊会话', ws.stateWords || ws.stateLabel || '进行中'].filter(Boolean).join(' · ')
      : handoffFacts(ws);
    // 编程手自己写的说明：一句话的那种等于没写（设计约定：「写了和没写一样」），不上卡片，抽屉里能看到；写得长的才露出来
    const said = String(ws.summary || '');
    // 照着逐行改动写的两三句话：卡片上最多放两条。虹夏自己写了话的时候放她的，不再叠一层。
    const changed = ws.nijikaNote ? [] : (ws.changeNotes?.changed || []).slice(0, 2);
    const saidWorthShowing = !ws.nijikaNote && !changed.length && (isLiveThread ? said.length >= 4 : said.length >= 40);
    const openDrawer = (mode) => (isLiveThread
      ? onSwitchPosture?.('workshop', { threadId: ws.t3ThreadId, envId: ws.environmentId })
      : openWorkshopDrawer(ws, { initialMode: mode, onUpdated: onRefreshDesk, onAskNijika }));
    const btnLabel = isLiveThread
      ? (ws.state === 'waiting' ? '进工坊答复' : ws.state === 'failed' ? '进工坊处理' : '进工坊查看')
      : (ws.awaiting ? '去看看再定' : '看它改了什么');
    const primaryCta = isLiveThread ? (ws.state === 'waiting' || ws.state === 'failed') : ws.awaiting;
    return el('article', { class: 'sp-glass-card sp-artifact-card is-workshop' },
      toggle,
      markButtons(ws.deliverableId ? `ws:${ws.deliverableId}` : String(ws.id || ''), { canDone: false, markToken: ws.markToken }),
      el('div', { class: 'sp-artifact-head' },
        el('span', { class: 'sp-badge-ok' }, ws.stateShort || ws.stateLabel || ws.stateWords || '进行中'),
        el('span', { class: 'sp-artifact-meta' }, ws.project),
      ),
      el('h2', { class: 'sp-artifact-title' }, handoffTitle(ws)),
      // 虹夏摆这张卡时写的话放最前：改了什么、她建议怎么定
      ws.nijikaNote ? el('p', { class: 'sp-artifact-desc sp-handoff-note' }, ws.nijikaNote) : null,
      changed.length ? el('ul', { class: 'sp-handoff-changes' }, ...changed.map((t) => el('li', {}, t))) : null,
      el('p', { class: `sp-artifact-desc${(ws.nijikaNote || changed.length) ? ' sp-handoff-said' : ''}` }, `${facts}。`),
      saidWorthShowing ? el('p', { class: 'sp-artifact-desc sp-handoff-said' },
        isLiveThread
          ? `${said.length > 120 ? `${said.slice(0, 120)}…` : said}`
          : `它自己的说明：「${said.length > 120 ? `${said.slice(0, 120)}…` : said}」`) : null,
      el('div', { class: 'sp-artifact-foot' },
        el('span'),
        el('button', {
          type: 'button',
          class: primaryCta ? 'sp-btn sp-btn-tonal' : 'sp-ghost-link',
          onclick: () => openDrawer(ws.awaiting ? 'preview' : 'curtain'),
        }, el('span', {}, btnLabel), spIcon('chevronRight')),
      ),
    );
  }

  function renderCuratedCard(card, toggle = null) {
    const iconName = card.kind === 'mail_draft' ? 'mail' : (card.kind === 'wish' ? 'ticket' : 'sparkles');
    const firstRef = (card.evidenceRefs || [])[0] || null;

    const head = [
      toggle,
      markButtons(card.id, card),
      el('div', { class: 'sp-artifact-head' },
        el('span', { class: 'sp-pill-tag' }, spIcon(iconName), el('span', {}, card.badge)),
      ),
      el('h2', { class: 'sp-artifact-title' }, card.title),
      card.summary ? el('p', { class: 'sp-artifact-desc' }, card.summary) : null,
    ];
    // 关联了还在等你定的提案：和主卡片一样就地给选项
    const decision = card.deliverableId ? null : decisionBlock(card.id, card);
    if (decision && decision !== 'settled-elsewhere') {
      return el('article', { class: 'sp-glass-card sp-artifact-card is-curated is-deciding' },
        ...head, decision, el('div', { class: 'sp-artifact-foot' }, el('span'), chatLink(card)));
    }

    return el('article', { class: 'sp-glass-card sp-artifact-card is-curated' },
      ...head,
      decision === 'settled-elsewhere' ? el('p', { class: 'sp-compass-settled' }, spIcon('check'), el('span', {}, '这件你已经定过了')) : null,
      el('div', { class: 'sp-artifact-foot' },
        firstRef ? el('button', {
          type: 'button',
          class: 'sp-ref-chip',
          onclick: () => openCellarSheet({ kind: firstRef.kind, id: firstRef.id, label: firstRef.label, onAskNijika }),
        }, spIcon('fileText'), el('span', {}, firstRef.label)) : el('span'),
        // 交付卡点开是验收抽屉，照她写的说法；别的点了只能进对话，就照实写会进对话
        card.deliverableId ? el('button', {
          type: 'button',
          class: 'sp-btn sp-btn-tonal',
          onclick: () => openWorkshopDrawer(card, { onUpdated: onRefreshDesk, onAskNijika }),
        }, el('span', {}, card.actionLabel || '去看看再定')) : chatLink(card, { quiet: false }),
      ),
    );
  }

  render();
  refreshWidgets();
  if (companionPulse === null) {
    refreshPulse();
  }
  void refreshFocusSession();
  if (typeof spaceApi.isFixtureMode !== 'function' || !spaceApi.isFixtureMode()) {
    focusPollTimer = setInterval(() => {
      if (typeof document === 'undefined' || document.visibilityState !== 'hidden') {
        void refreshFocusSession();
      }
    }, 30000);
    focusPollTimer?.unref?.();
    if (typeof document !== 'undefined') {
      document.addEventListener?.('visibilitychange', onFocusVisibility);
    }
  }

  return {
    root,
    dispose() {
      disposed = true;
      stopFocusTick();
      if (focusPollTimer) { clearInterval(focusPollTimer); focusPollTimer = 0; }
      if (typeof document !== 'undefined') {
        document.removeEventListener?.('visibilitychange', onFocusVisibility);
      }
      for (const e of decisionNodes.values()) clearTimeout(e.timer);
      window.removeEventListener('hakoniwa:resource-changed', refreshWidgets);
      grokHub?.dispose();
      for (const view of widgets.values()) view.dispose();
    },
    refreshPulse,
    setUnreadBriefs(list) {
      unreadBriefs = Array.isArray(list) ? list.slice() : [];
      if (!disposed) render();
    },
    getTalkContext() {
      const kit = [...widgets.values()].find(view => view.getContext)?.getContext();
      if (kit) return kit;
      const lead = leadIsReal(deskState?.leadCompass) ? String(deskState.leadCompass.title || '').trim() : '';
      const title = lead ? `台面 · ${lead}` : '台面';
      // 看见头卡不等于选中。只有点「聊这件事」才把这一项带进追问。
      if (lead && deskItemScope(deskState.leadCompass)) {
        return { area: '台面', title, scope: { area: 'desk', object: '' },
          focus: { app_label: '台面', title, kind: 'desk_overview' } };
      }
      return { area: '台面', title, scope: { area: 'desk', object: lead ? `lead:${lead.slice(0, 40)}` : '' } };
    },
    update(nextDesk, nextCartridge, nextPulse) {
      if (nextDesk) {
        deskState = nextDesk;
        for (const [k, entry] of decisionNodes) {
          if (entry.shown.version !== nextDesk.version || entry.shown.updatedAt !== nextDesk.updatedAt
              || ![nextDesk.leadCompass, ...(nextDesk.curatedCards || [])].some(
                c => c && c.id === entry.cardId && c.markToken === entry.shown.markToken)) {
            clearTimeout(entry.timer);
            decisionNodes.delete(k);
          }
        }
      }
      if (nextCartridge) cartridge = nextCartridge;
      if (nextPulse !== undefined) {
        pulseState = nextPulse;
      } else if (nextDesk) {
        refreshPulse();
      }
      render();
    },
  };
}
