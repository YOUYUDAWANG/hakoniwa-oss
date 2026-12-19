// 箱庭新空间 · 全景个人日历视图（calendar-view.js，2026-11-14）
// 骨架照 macOS 日历（月历 7×6 网格 + 右侧当天详情流 + 近 7 天议程），视觉严守无边界透明风：
// 1. 本地日程可在这一页新建、修改、撤销；他人组织的谷歌邀请和 Google 重复日程只读，不能改或删；
// 2. 全景汇总：订阅扣费、证件/保修到期、复查体检、生日、目标与约定截止日（额度重置不进日历）；
// 3. 点过去或今天：展开当日个人支出明细与生活留痕（经历、日记、随身录音段数）。
// 遵循 modern-web-guidance: capture-location-agnostic-data (Temporal Plain types) + dialog (showModal, overscroll-behavior, 非位移确认)。

import { confirmDialog, el, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { mountModalDialog, openCellarSheet } from './cellar-dialog.js';
import { slideIndicator, reduced } from './motion.js';
import {
  fetchPanoramicCalendar,
  createCalendarEvent,
  updateCalendarEvent,
  deleteCalendarEvent,
  triggerCalendarSync,
  requestCaldavToken,
  shiftCalendarMonth,
  addPlainDays,
  formatRelativeSyncTime,
  cleanSpaceCopy,
  isViewerSessionSync,
  detectViewerSession,
  repeatDates,
  REPEAT_RULES,
  REPEAT_MAX,
} from './space-api.js';

const WEEKDAYS_MON = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];

function tokyoTodayISO() {
  try {
    return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Tokyo' }).format(new Date());
  } catch {
    return new Date().toISOString().slice(0, 10);
  }
}

function parseIsoDate(iso) {
  const s = String(iso || '').trim();
  if (typeof Temporal !== 'undefined' && Temporal.PlainDate) {
    try {
      const pd = Temporal.PlainDate.from(s);
      return { year: pd.year, month: pd.month, day: pd.day };
    } catch { /* fallback below */ }
  }
  const m = s.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!m) return null;
  return { year: Number(m[1]), month: Number(m[2]), day: Number(m[3]) };
}

function diffDaysIso(targetIso, baseIso) {
  if (typeof Temporal !== 'undefined' && Temporal.PlainDate) {
    try {
      const a = Temporal.PlainDate.from(targetIso);
      const b = Temporal.PlainDate.from(baseIso);
      return a.since(b, { largestUnit: 'days' }).days;
    } catch { /* fallback below */ }
  }
  const pa = parseIsoDate(targetIso);
  const pb = parseIsoDate(baseIso);
  if (!pa || !pb) return 0;
  const ua = Date.UTC(pa.year, pa.month - 1, pa.day);
  const ub = Date.UTC(pb.year, pb.month - 1, pb.day);
  return Math.round((ua - ub) / 86400000);
}

function formatMonthHeading(ym) {
  const m = String(ym || '').match(/^(\d{4})-(\d{2})$/);
  if (!m) return '日历';
  return `${Number(m[1])}年 ${Number(m[2])}月`;
}

function formatDayHeading(iso, refYear) {
  const p = parseIsoDate(iso);
  if (!p) return iso || '';
  if (refYear && p.year !== refYear) return `${p.year}年${p.month}月${p.day}日`;
  return `${p.month}月${p.day}日`;
}

function formatDayRelSub(iso, todayIso, weekdayLabel = '') {
  const diff = diffDaysIso(iso, todayIso);
  let rel = '';
  if (diff === 0) rel = '今天';
  else if (diff === 1) rel = '明天';
  else if (diff === 2) rel = '后天';
  else if (diff === -1) rel = '昨天';
  else if (diff === -2) rel = '前天';
  else if (diff > 2) rel = `${diff} 天后`;
  else if (diff < -2) rel = `${Math.abs(diff)} 天前`;
  return [weekdayLabel, rel].filter(Boolean).join(' · ');
}

function formatEventTimeRange(ev) {
  if (ev.all_day) {
    if (ev.end_date && ev.end_date > ev.date) {
      return `全天 · 至 ${formatDayHeading(ev.end_date, Number(ev.date?.slice(0, 4)))}`;
    }
    return '全天';
  }
  const st = ev.start_time || '';
  const et = ev.end_time || '';
  // end_date 是最后占用的日期，到次日零点结束时要看实际结束时间。
  const endDay = ev.end_at?.slice(0, 10) || ev.end_date;
  if (st && et && ev.date && endDay > ev.date) {
    const year = Number(ev.date.slice(0, 4));
    return `${formatDayHeading(ev.date, year)} ${st} – ${formatDayHeading(endDay, year)} ${et}`;
  }
  if (st && et) return `${st} – ${et}`;
  return st || '待定时间';
}

function eventIsGoogle(ev) {
  return String(ev?.source_kind || '').toLowerCase() === 'gcal';
}

function eventIsReadonly(ev) {
  if (!ev) return false;
  if (ev.editable === false || ev.gcal_recurring === true) return true;
  return eventIsGoogle(ev) && ev.editable == null && ev.organizer_self === false;
}

function eventReadonlyCopy(ev) {
  const given = String(ev?.readonly_reason || '').trim();
  if (given) return given;
  if (ev?.organizer_self === false) return '他人组织的谷歌日历邀请不能在这里改或删';
  return '从 Google 日历同步来的重复日程目前设为只读（暂不支持安全写回重复规则），请在 Google 日历中修改或删除';
}

function dotClassForEvent(ev) {
  // 来源只用同一种颜色：本地是实心点，谷歌是同色空心点。
  return eventIsGoogle(ev) ? 'is-gcal' : 'is-local';
}

function dotClassForMarker(mk) {
  const k = String(mk.kind || 'todo').toLowerCase();
  return `is-${k}`;
}

function formatCompactYen(val) {
  const n = Math.round(Number(val) || 0);
  if (n <= 0) return '';
  return `-¥${n.toLocaleString('ja-JP')}`;
}

function formatMarkerSubtitle(mk) {
  let sub = cleanSpaceCopy(mk?.subtitle || '').trim();
  const title = cleanSpaceCopy(mk?.title || '').trim();
  const amt = String(mk?.amount_text || '').trim();
  if (sub && amt) {
    const esc = amt.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    sub = sub.replace(new RegExp(`(?:\\s*[·・]\\s*|\\s+)${esc}$`), '').trim();
    if (sub === amt) sub = '';
  }
  if (!sub || sub === title) return '';
  return sub;
}

// 「聊聊这天」是预览，不用日程条数决定能不能看见续费。
function dayPreview(det, sourceNote) {
  const events = det.events || [];
  const reminders = det.markers || [];
  const label = (m, text) => {
    const amount = String(m.amount_text || '').trim();
    return cleanSpaceCopy(amount ? String(text || '').replaceAll(amount, '') : text);
  };
  const renewals = reminders.filter((m) => m.kind === 'subscription').map((m) => ({
    title: label(m, m.title), plan: label(m, formatMarkerSubtitle(m)),
  }));
  const others = reminders.filter((m) => m.kind !== 'subscription');
  const short = (text) => {
    const chars = Array.from(text);
    return chars.length > 24 ? `${chars.slice(0, 15).join('')}…${chars.slice(-8).join('')}` : chars.join('');
  };
  const shownEvents = events.slice(0, 3).map((e) => `${formatEventTimeRange(e)} ${short(cleanSpaceCopy(e.title))}`);
  const shownOthers = others.slice(0, 1).map((m) => short(label(m, m.title)));

  // 按可见名称看全组，不能把截断后仅剩的一项当成唯一，也不拿序号或金额区分同名账单。
  const shownRenewals = renewals.slice(0, 2);
  const bills = [];
  for (const title of new Set(shownRenewals.map((m) => m.title))) {
    const group = renewals.filter((m) => m.title === title);
    const shown = shownRenewals.filter((m) => m.title === title);
    const labels = shown.map((m) => {
      const plan = group.length > 1 ? short(m.plan) : '';
      return plan ? `${short(title)}（${plan}）` : short(title);
    });
    let line = labels.join('；');
    if (shown.length === 2 && labels[0] === labels[1]) {
      line = shown[0].plan === shown[1].plan
        ? `${labels[0]} × 2 笔（需核对）`
        : `${short(title)}（两笔方案名预览相同，需核对）`;
    }
    if (shown.length < group.length) line += `（同名共 ${group.length} 笔，仅列 ${shown.length} 笔）`;
    bills.push(line);
  }
  if (shownRenewals.length === 2 && shownRenewals[0].title !== shownRenewals[1].title
    && short(shownRenewals[0].title) === short(shownRenewals[1].title)) {
    bills.push('两笔名称预览相同，需核对');
  }
  if (events.length > shownEvents.length) shownEvents.push(`另有 ${events.length - shownEvents.length} 项日程未列`);
  if (renewals.length > shownRenewals.length) bills.push(`另有 ${renewals.length - shownRenewals.length} 笔续费未列`);
  if (others.length > shownOthers.length) shownOthers.push(`另有 ${others.length - shownOthers.length} 项其他提醒未列`);
  const markers = [...bills, ...shownOthers];
  return [sourceNote, shownEvents.length && `日程：${shownEvents.join('；')}`,
    markers.length && `提醒：${markers.join('；')}`].filter(Boolean).map((s) => `${s}。`).join('');
}

const MAIL_SOURCE_RE = /(?:^|\s*[·・]\s*)来自邮箱\s+([^\s·・]+)/g;

function splitTxNoteSources(rawNote) {
  const sources = [];
  const cleaned = cleanSpaceCopy(rawNote || '')
    .replace(MAIL_SOURCE_RE, (_m, addr) => {
      const trimmed = String(addr || '').trim();
      if (trimmed && !sources.includes(trimmed)) sources.push(trimmed);
      return '';
    })
    .replace(/^\s*[·・]\s*|\s*[·・]\s*$/g, '')
    .replace(/\s*[·・]\s*[·・]\s*/g, ' · ')
    .trim();
  return { note: cleaned, sources };
}

function cellChipLayout() {
  const mobile = typeof window !== 'undefined' && window.innerWidth <= 640;
  const cap = typeof window !== 'undefined' && !mobile && window.innerHeight < 800 ? 2 : 3;
  return { mobile, cap };
}

function visibleCellChipCount(cell, { mobile, cap }) {
  const total = (cell.events?.length || 0) + (cell.markers?.length || 0);
  return Math.min(total, !mobile && total > cap ? Math.max(1, cap - 1) : cap);
}

async function copyText(text, label = '已复制') {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      toast(`${label}已复制到剪贴板`);
      return true;
    }
  } catch { /* ignore */ }
  toast(`请手动复制：${text}`);
  return false;
}

export function createCalendarView({ onAskNijika = null, onPresenceChange = null, snapshot: seeded = null } = {}) {
  let mode = 'month'; // 'month' | 'agenda'
  let currentMonth = '';
  let pendingMonth = '';
  let refreshPending = false;
  let selectedDate = '';
  let snapshot = null;
  let loadSeq = 0;
  // 日程编辑弹层开着时她 showDate：先寄存，关掉后再翻（ref）
  let pendingShowDate = '';

  detectViewerSession().catch(() => {});

  const monthTitleEl = el('h1', { class: 'sp-cal-month-title' }, '日历');

  const prevBtn = el('button', {
    type: 'button',
    class: 'sp-cal-nav-btn',
    title: '上个月',
    'aria-label': '上个月',
    onclick: () => {
      const from = pendingMonth || currentMonth;
      if (!from) return;
      const nextYm = shiftCalendarMonth(from, -1);
      loadCalendar({ month: nextYm, selected: `${nextYm}-01` });
    },
  }, spIcon('chevronLeft'));

  const todayBtn = el('button', {
    type: 'button',
    class: 'sp-cal-nav-btn',
    title: '回到今天',
    onclick: () => {
      const t = snapshot?.today || '';
      const ym = t ? t.slice(0, 7) : '';
      if (mode === 'agenda') {
        selectedDate = t || selectedDate;
        loadCalendar({ month: ym, selected: t });
      } else {
        loadCalendar({ month: ym, selected: t });
      }
    },
  }, '今天');

  const nextBtn = el('button', {
    type: 'button',
    class: 'sp-cal-nav-btn',
    title: '下个月',
    'aria-label': '下个月',
    onclick: () => {
      const from = pendingMonth || currentMonth;
      if (!from) return;
      const nextYm = shiftCalendarMonth(from, 1);
      loadCalendar({ month: nextYm, selected: `${nextYm}-01` });
    },
  }, spIcon('chevronRight'));

  const navGroup = el('div', { class: 'sp-cal-nav-group', role: 'group', 'aria-label': '月份翻页' },
    prevBtn,
    todayBtn,
    nextBtn,
  );

  const monthModeBtn = el('button', {
    type: 'button',
    role: 'tab',
    class: 'sp-cal-mode-btn is-active',
    'aria-selected': 'true',
    onclick: () => switchMode('month'),
  }, '月历');

  const agendaModeBtn = el('button', {
    type: 'button',
    role: 'tab',
    class: 'sp-cal-mode-btn',
    'aria-selected': 'false',
    onclick: () => switchMode('agenda'),
  }, '近 7 天');

  const calGlider = el('span', { class: 'sp-cal-glider', 'aria-hidden': 'true' });
  const modeSwitch = el('div', { class: 'sp-cal-mode-switch', role: 'tablist', 'aria-label': '日历视图模式' },
    calGlider,
    monthModeBtn,
    agendaModeBtn,
  );

  const placeCalGlider = ({ instant = false } = {}) => {
    const active = mode === 'month' ? monthModeBtn : agendaModeBtn;
    slideIndicator(calGlider, active, { instant });
  };
  let chipLayout = cellChipLayout();
  let monthChipHosts = [];
  const onCalResize = () => {
    placeCalGlider({ instant: true });
    const next = cellChipLayout();
    if (next.cap === chipLayout.cap && next.mobile === chipLayout.mobile) return;
    const previous = chipLayout;
    chipLayout = next;
    // Resize changes only the day previews, never the focused date button.
    for (const { cell, host } of monthChipHosts) {
      if (visibleCellChipCount(cell, previous) !== visibleCellChipCount(cell, next)) {
        host.replaceChildren(...buildCellChipLines(cell));
      }
    }
  };
  window.addEventListener('resize', onCalResize);
  requestAnimationFrame(() => placeCalGlider({ instant: true }));

  const syncDot = el('span', { class: 'sp-cal-sync-dot', 'aria-hidden': 'true' });
  const syncBtn = el('button', {
    type: 'button',
    class: 'sp-cal-action-btn',
    title: 'Apple 日历与 Google 日历的同步设置',
    onclick: () => openSyncModal(),
  }, syncDot, el('span', {}, '同步'));

  const newEventBtn = el('button', {
    type: 'button',
    class: 'sp-cal-action-btn is-primary',
    onclick: () => openEventModal({ defaultDate: selectedDate || snapshot?.today || '' }),
  }, spIcon('plus'), el('span', {}, '记日程'));

  const headRow = el('header', { class: 'sp-cal-head' },
    el('div', { class: 'sp-cal-head-left' }, monthTitleEl, navGroup),
    el('div', { class: 'sp-cal-head-right' }, modeSwitch, syncBtn, newEventBtn),
  );

  const undatedStrip = el('div', { class: 'sp-cal-undated', hidden: true });
  const mainPane = el('div', { class: 'sp-cal-main' });
  const detailPane = el('aside', { class: 'sp-cal-detail', 'aria-label': '所选日期详情' });
  const stageRow = el('div', { class: 'sp-cal-stage' }, mainPane, detailPane);

  const root = el('section', {
    class: 'sp-cal-posture',
    'data-cal-mode': mode,
    'aria-label': '日历',
  }, headRow, undatedStrip, stageRow);

  function switchMode(nextMode) {
    if (nextMode !== 'month' && nextMode !== 'agenda') return;
    mode = nextMode;
    root.dataset.calMode = mode;
    const isMonth = mode === 'month';
    monthModeBtn.classList.toggle('is-active', isMonth);
    monthModeBtn.setAttribute('aria-selected', String(isMonth));
    agendaModeBtn.classList.toggle('is-active', !isMonth);
    agendaModeBtn.setAttribute('aria-selected', String(!isMonth));
    navGroup.style.display = isMonth ? '' : 'none';
    placeCalGlider();
    updateHeaderAndRender();
  }

  // 只说明外部日历的同步范围，不把本地账单和日程一起判为过期。
  function googleCalendarNote() {
    const g = snapshot?.sync?.google;
    if (!g) return '';
    if (g.connected) return (g.stale || g.missing_accounts?.length) ? 'Google 日历暂用上次记录' : '';
    return (g.accounts?.length || g.missing_accounts?.length || g.last_sync) ? 'Google 日历暂未核实' : '';
  }

  function updateSyncIndicator() {
    const g = snapshot?.sync?.google;
    const hasWarn = Boolean(
      googleCalendarNote() || (g?.pending_count || 0) > 0
      || (g?.accounts || []).some((a) => a.needs_reauth || a.error),
    );
    syncDot.classList.toggle('is-warn', hasWarn);
  }

  // 后台刷新不是另一次选日。跳转进行中只记一次，落定后重读最终那天。
  function refreshCalendar() {
    if (pendingMonth) {
      refreshPending = true;
      return;
    }
    return loadCalendar({ month: currentMonth, selected: selectedDate });
  }

  const deletingIds = new Set();
  async function undoLocalEvent(ev, triggerBtn = null) {
    if (!ev || eventIsGoogle(ev) || ev.source_kind !== 'local') return;
    if (deletingIds.has(ev.id)) return;
    if (ev.series && !await confirmDialog(`永久删除「${cleanSpaceCopy(ev.title)}」这一整串重复日程？`, { confirm: '全部删除', destructive: true })) return;
    deletingIds.add(ev.id);
    if (triggerBtn) triggerBtn.disabled = true;
    try {
      // 一串重复日程是一次建出来的：撤销就是整串撤掉
      const r = await deleteCalendarEvent(ev.id, {
        scope: ev.series ? 'all' : 'one',
        occurrenceStart: ev.recurrence_id || ev.occurrence_start || '',
      });
      toast(ev.series ? `已删除整串（${r?.count || 0} 次）` : '已删除日程');
      if (root.isConnected) await refreshCalendar();
    } catch (err) {
      toast(err?.message || '没能删除', 'error');
    } finally {
      deletingIds.delete(ev.id);
      if (triggerBtn) triggerBtn.disabled = false;
    }
  }

  function renderEventLine(ev) {
    const google = eventIsGoogle(ev);
    const metaBits = [
      ev.location ? cleanSpaceCopy(ev.location) : '',
      ev.description ? cleanSpaceCopy(ev.description) : '',
    ].filter(Boolean).join(' · ');
    const pendingHint = ev.sync_state === 'pending_push' ? ' · 待同步' : '';
    // 带重复规则的日程只留在箱庭和 Apple 日历（不写回 Google）；说在来源行上，不让人以为它也同步过去了。
    const localOnlyHint = ev.sync_state === 'local_only' && !google ? ' · 不同步到 Google' : '';
    const btn = el('button', {
      type: 'button',
      class: 'sp-cal-ev-btn',
      'data-event-id': ev.id,
      'data-source-kind': ev.source_kind || '',
      onclick: () => openEventModal({ event: ev }),
    },
      el('div', { class: 'sp-cal-ev-top' },
        el('span', { class: 'sp-cal-ev-time' }, formatEventTimeRange(ev)),
        el('span', { class: 'sp-cal-ev-src' },
          el('span', { class: `sp-cal-dot ${dotClassForEvent(ev)}`, title: ev.source_label || '' }),
          `${ev.source_label || '箱庭日程'}${ev.series ? ` · ${ev.series.label}` : ''}${pendingHint}${localOnlyHint}`,
        ),
      ),
      el('div', { class: 'sp-cal-ev-title' }, cleanSpaceCopy(ev.title)),
      metaBits ? el('div', { class: 'sp-cal-ev-meta' }, metaBits) : null,
      // 这一条没能完整展开（规则读不了 / 数据损坏 / 范围里场次太多）：原因直接说在卡上。
      ev.degraded ? el('p', { class: 'sp-cal-ev-degraded', 'data-cal-degraded': ev.degraded.reason_code }, cleanSpaceCopy(ev.degraded.detail)) : null,
    );
    const undo = !google && ev.source_kind === 'local'
      ? el('button', {
        type: 'button',
        class: 'sp-cal-undo',
        'data-cal-undo': ev.id,
        onclick: (e) => undoLocalEvent(ev, e.currentTarget),
      }, ev.series ? '撤销整串' : '撤销')
      : null;
    const identity = ev.id == null ? null : JSON.stringify([
      ev.source_kind || '', ev.id, ev.recurrence_id || ev.occurrence_start || '',
    ]);
    return el('div', { class: 'sp-cal-ev-line', 'data-cal-event-key': identity }, btn, undo);
  }

  function buildCellChipLines(cell) {
    const combined = [];
    for (const ev of cell.events || []) {
      combined.push({
        isMarker: false,
        dot: dotClassForEvent(ev),
        time: ev.all_day ? '' : (ev.start_time || ''),
        text: cleanSpaceCopy(ev.title || '（无标题）'),
      });
    }
    for (const mk of cell.markers || []) {
      combined.push({
        isMarker: true,
        dot: dotClassForMarker(mk),
        time: '',
        text: cleanSpaceCopy(mk.title || mk.badge || ''),
      });
    }
    const visible = combined.slice(0, visibleCellChipCount(cell, chipLayout));
    const extraCount = Math.max(0, combined.length - visible.length);
    const nodes = visible.map((it) => el('div', {
      class: `sp-cal-chip-line${it.isMarker ? ' is-marker' : ''}`,
    },
      el('span', { class: `sp-cal-dot ${it.dot}`, 'aria-hidden': 'true' }),
      it.time ? el('span', { class: 'sp-cal-chip-time' }, it.time) : null,
      el('span', { class: 'sp-cal-chip-text' }, it.text),
    ));
    if (extraCount > 0) {
      nodes.push(el('div', { class: 'sp-cal-more' }, `+${extraCount} 项`));
    }
    return nodes;
  }

  function renderMonthGrid(followGridFocus = null) {
    monthChipHosts = [];
    chipLayout = cellChipLayout();
    if (!snapshot) {
      mainPane.replaceChildren(el('p', { class: 'sp-cal-quiet-note' }, '正在展开日历…'));
      return;
    }
    const weekdayRow = el('div', { class: 'sp-cal-weekdays', 'aria-hidden': 'true' },
      ...WEEKDAYS_MON.map((w, idx) => el('div', {
        class: `sp-cal-wd${idx >= 5 ? ' is-weekend' : ''}`,
      }, w)),
    );

    const cells = (snapshot.cells || []).map((cell) => {
      const isSelected = cell.date === selectedDate;
      const cls = [
        'sp-cal-cell',
        !cell.in_month ? 'is-outside' : '',
        cell.is_today ? 'is-today' : '',
        isSelected ? 'is-selected' : '',
      ].filter(Boolean).join(' ');

      const expLabel = (cell.is_past || cell.is_today)
        ? (cell.expense_text || (cell.expense_jpy > 0 ? formatCompactYen(cell.expense_jpy) : ''))
        : '';

      const footMeta = (expLabel || cell.has_traces)
        ? el('span', { class: 'sp-cal-cell-foot-meta' },
          expLabel ? el('span', { class: 'sp-cal-cell-exp', title: expLabel }, expLabel) : null,
          cell.has_traces ? el('span', { class: 'sp-cal-trace-dot', title: '当天有生活记录' }) : null,
        )
        : null;

      const chipHost = el('div', { class: 'sp-cal-cell-items' }, ...buildCellChipLines(cell));
      monthChipHosts.push({ cell, host: chipHost });
      return el('button', {
        type: 'button',
        class: cls,
        'data-cal-date': cell.date,
        'aria-pressed': String(isSelected),
        'aria-current': cell.is_today ? 'date' : false,
        'aria-label': `${formatDayHeading(cell.date, snapshot.year)}${cell.is_today ? '（今天）' : ''}`,
        onclick: () => selectDay(cell.date, cell.in_month),
        ondblclick: () => openEventModal({ defaultDate: cell.date }),
      },
        el('div', { class: 'sp-cal-cell-top' },
          el('span', { class: 'sp-cal-day-num' }, String(cell.day)),
          footMeta,
        ),
        chipHost,
      );
    });

    const active = document.activeElement;
    const focusedDate = mainPane.contains(active)
      ? (active === followGridFocus ? selectedDate : (active?.dataset.calDate || selectedDate)) : null;
    const gridEl = el('div', { class: 'sp-cal-grid', role: 'grid', 'aria-label': `${formatMonthHeading(snapshot.month)}网格` }, ...cells);
    mainPane.replaceChildren(weekdayRow, gridEl);
    if (focusedDate) {
      const sameDay = gridEl.querySelector(`.sp-cal-cell[data-cal-date="${CSS.escape(focusedDate)}"]`);
      (sameDay || gridEl.querySelector('.sp-cal-cell.is-selected'))?.focus({ preventScroll: active !== followGridFocus });
    }
  }

  function renderAgenda7d() {
    monthChipHosts = [];
    if (!snapshot) {
      mainPane.replaceChildren(el('p', { class: 'sp-cal-quiet-note' }, '正在展开近 7 天议程…'));
      return;
    }
    const rows = (snapshot.agenda_7d || []).map((day) => {
      const isSelected = day.date === selectedDate;
      const evNodes = (day.events || []).map((ev) => renderEventLine(ev));

      const mkNodes = (day.markers || []).map((mk) => {
        const subText = formatMarkerSubtitle(mk);
        return el('div', { class: 'sp-cal-marker-row' },
          el('div', { class: 'sp-cal-marker-main' },
            el('span', { class: `sp-cal-dot ${dotClassForMarker(mk)}` }),
            el('span', { class: 'sp-cal-marker-title' }, cleanSpaceCopy(mk.title)),
            subText
              ? el('span', { class: 'sp-cal-marker-sub' }, subText)
              : null,
          ),
          el('span', { class: 'sp-cal-marker-tag' }, mk.amount_text || mk.badge || ''),
        );
      });

      const allItems = [...evNodes, ...mkNodes];
      const rightCol = allItems.length > 0
        ? el('div', { class: 'sp-cal-agenda-list' }, ...allItems)
        : null;

      return el('div', {
        class: `sp-cal-agenda-day${day.is_today ? ' is-today' : ''}${isSelected ? ' is-selected' : ''}`,
        'data-agenda-date': day.date,
      },
        el('button', {
          type: 'button',
          class: 'sp-cal-agenda-date-btn',
          onclick: () => selectDay(day.date, true),
        },
          el('span', { class: 'sp-cal-agenda-rel' }, day.rel_label || day.weekday_label),
          el('span', { class: 'sp-cal-agenda-md' }, `${formatDayHeading(day.date, snapshot.year)} · ${day.weekday_label}`),
        ),
        rightCol,
      );
    });

    const active = document.activeElement;
    const focusedDate = mainPane.contains(active) ? active.closest('[data-agenda-date]')?.dataset.agendaDate : null;
    const eventKey = focusedDate ? active.closest('[data-cal-event-key]')?.dataset.calEventKey : null;
    const eventAction = active?.matches('.sp-cal-undo') ? '.sp-cal-undo' : '.sp-cal-ev-btn';
    const agenda = el('div', { class: 'sp-cal-agenda' }, ...rows);
    mainPane.replaceChildren(agenda);
    if (focusedDate) {
      const sameDay = agenda.querySelector(`[data-agenda-date="${CSS.escape(focusedDate)}"]`);
      const sameEvent = eventKey && sameDay
        ? [...sameDay.querySelectorAll('[data-cal-event-key]')].find((row) => row.dataset.calEventKey === eventKey)
        : null;
      const target = sameEvent?.querySelector(eventAction) || sameDay?.querySelector('.sp-cal-agenda-date-btn')
        || agenda.querySelector('.is-selected .sp-cal-agenda-date-btn');
      target?.focus({ preventScroll: true });
    }
  }

  function renderSelectedDetail() {
    const det = snapshot?.selected_detail;
    if (!det) {
      detailPane.replaceChildren(el('p', { class: 'sp-cal-quiet-note' }, '点左边的日期看当天。'));
      return;
    }
    const todayIso = snapshot.today || det.date;
    const dayHeading = formatDayHeading(det.date, Number(todayIso.slice(0, 4)));
    const daySub = formatDayRelSub(det.date, todayIso, det.weekday_label);

    const addDayBtn = el('button', {
      type: 'button',
      class: 'sp-cal-nav-btn',
      title: `在 ${dayHeading} 记一条日程`,
      'aria-label': '在这天记日程',
      onclick: () => openEventModal({ defaultDate: det.date }),
    }, spIcon('plus'));

    const askDayBtn = onAskNijika ? el('button', {
      type: 'button',
      class: 'sp-cal-nav-btn',
      title: '展开聊聊这一天的安排',
      'aria-label': '聊聊这天',
      onclick: () => {
        const brief = dayPreview(det, googleCalendarNote());
        onAskNijika({
          area: '日历',
          title: `${dayHeading}（${det.weekday_label}）`,
          prompt: `看看我 ${dayHeading}（${det.weekday_label}）的安排，${brief}帮我顺一下节奏或看看有没有要注意的事。`,
          scope: { area: 'calendar', object: det.date ? `date:${det.date}` : '' },
          focusInput: true,
        });
      },
    }, spIcon('chat')) : null;

    const reviewDayBtn = det.date <= todayIso ? el('button', {
      type: 'button',
      class: 'sp-cal-nav-btn',
      title: `复盘 ${dayHeading}`,
      'aria-label': '复盘这一天',
      'data-cal-open-review': det.date,
      onclick: () => {
        window.dispatchEvent(new CustomEvent('hakoniwa:open-page', {
          detail: { page: 'review', date: det.date, tab: 'daily' },
        }));
      },
    }, spIcon('review')) : null;

    const header = el('div', { class: 'sp-cal-detail-head' },
      el('div', {},
        el('h2', { class: 'sp-cal-detail-date' }, dayHeading),
        el('p', { class: 'sp-cal-detail-sub' }, daySub),
      ),
      el('div', { class: 'sp-cal-detail-head-acts' }, reviewDayBtn, addDayBtn, askDayBtn),
    );

    const sections = [header];

    // 1. 日程列表
    const evList = det.events || [];
    if (evList.length > 0) {
      sections.push(el('section', { class: 'sp-cal-sec' },
        el('div', { class: 'sp-cal-sec-head' },
          el('h3', { class: 'sp-cal-sec-title' }, '日程安排'),
          el('span', { class: 'sp-cal-sec-sum' }, `${evList.length} 项`),
        ),
        ...evList.map((ev) => renderEventLine(ev)),
      ));
    }

    // 2. 箱庭全景提醒（订阅扣费、证件/保修到期、体检复查、生日、目标/约定）
    const markers = det.markers || [];
    if (markers.length > 0) {
      sections.push(el('section', { class: 'sp-cal-sec' },
        el('div', { class: 'sp-cal-sec-head' },
          el('h3', { class: 'sp-cal-sec-title' }, '箱庭提醒与节点'),
          el('span', { class: 'sp-cal-sec-sum' }, `${markers.length} 项`),
        ),
        ...markers.map((mk) => {
          const isSub = mk.kind === 'subscription' && !isViewerSessionSync();
          const isPaidTx = mk.kind === 'subscription_paid' && mk.tx_id != null && !isViewerSessionSync();
          const canOpen = isSub || isPaidTx;
          const subText = formatMarkerSubtitle(mk);
          const inner = [
            el('div', { class: 'sp-cal-marker-main' },
              el('span', { class: `sp-cal-dot ${dotClassForMarker(mk)}` }),
              el('div', { class: 'sp-cal-marker-copy' },
                el('div', { class: 'sp-cal-marker-title' }, cleanSpaceCopy(mk.title)),
                subText
                  ? el('div', { class: 'sp-cal-marker-sub' }, subText)
                  : null,
              ),
            ),
            el('span', { class: 'sp-cal-marker-tag' },
              mk.amount_text || mk.badge || '',
              canOpen ? spIcon('chevronRight', 'sp-cal-tx-arrow') : null,
            ),
          ];
          if (!canOpen) return el('div', { class: 'sp-cal-marker-row' }, ...inner);
          return el('button', {
            type: 'button',
            class: 'sp-cal-marker-row is-editable',
            title: isPaidTx ? '点开核对或修改这笔扣费归属' : '点开核对或修改这项固定消费',
            onclick: () => openCellarSheet({
              kind: isPaidTx ? 'personal_finance' : (mk.manual_id ? 'subscription' : 'personal_finance'),
              id: isPaidTx ? String(mk.tx_id) : (mk.manual_id ? String(mk.manual_id) : 'subscriptions'),
              label: cleanSpaceCopy(mk.title),
              onAskNijika,
              onChanged: refreshCalendar,
            }),
          }, ...inner);
        }),
      ));
    }

    // 3. 过去/今天个人收支花销明细
    const fin = det.finance;
    const txItems = fin?.items || [];
    if (txItems.length > 0) {
      const sumParts = [];
      if (fin.expense_text) sumParts.push(`支出 ${fin.expense_text}`);
      if (fin.income_text) sumParts.push(`收入 ${fin.income_text}`);
      const fxInfo = fin.fx;
      const fxNoteText = fxInfo?.needed
        ? (fxInfo.ok
          ? [fxInfo.note, fxInfo.source_label, fxInfo.fetched_label].filter(Boolean).join(' · ')
          : (fxInfo.note || ''))
        : '';
      const mailSources = [];
      const txNodes = txItems.map((tx) => {
        const isInc = tx.direction === '收入';
        const title = cleanSpaceCopy(tx.merchant || tx.category || tx.note || '日常流水');
        const { note: cleanNote, sources } = splitTxNoteSources(tx.note || '');
        for (const addr of sources) {
          if (!mailSources.includes(addr)) mailSources.push(addr);
        }
        const sub = [tx.category && tx.category !== title ? tx.category : '', cleanNote && cleanNote !== title ? cleanNote : '']
          .filter(Boolean).join(' · ');
        const canEdit = tx.id != null && tx.id !== '' && !isViewerSessionSync();
        const inner = [
          el('div', { class: 'sp-cal-tx-main' },
            el('div', { class: 'sp-cal-tx-copy' },
              el('div', { class: 'sp-cal-tx-title' }, title),
              sub ? el('div', { class: 'sp-cal-tx-sub' }, sub) : null,
            ),
          ),
          el('span', { class: `sp-cal-tx-amt${isInc ? ' is-income' : ''}` },
            tx.amount_text || '',
            canEdit ? spIcon('chevronRight', 'sp-cal-tx-arrow') : null,
          ),
        ];
        if (!canEdit) return el('div', { class: 'sp-cal-tx-row' }, ...inner);
        return el('button', {
          type: 'button',
          class: 'sp-cal-tx-row is-editable',
          'data-cal-tx-id': String(tx.id),
          title: '点开核对或修改这笔收支',
          onclick: () => openCellarSheet({
            kind: 'personal_finance',
            id: String(tx.id),
            label: title,
            onAskNijika,
            onChanged: refreshCalendar,
          }),
        }, ...inner);
      });
      const mailSourceNote = mailSources.length
        ? `来源邮箱：${mailSources.join('、')}`
        : '';
      sections.push(el('section', { class: 'sp-cal-sec' },
        el('div', { class: 'sp-cal-sec-head' },
          el('h3', { class: 'sp-cal-sec-title' }, '当日个人收支'),
          el('span', { class: 'sp-cal-sec-sum' }, sumParts.join(' · ') || `${txItems.length} 笔`),
        ),
        ...txNodes,
        mailSourceNote ? el('p', { class: 'sp-cal-fx-note sp-cal-src-note', 'data-cal-mail-sources': mailSources.join(',') }, mailSourceNote) : null,
        fxNoteText ? el('p', { class: 'sp-cal-fx-note' }, fxNoteText) : null,
      ));
    }

    // 4. 过去/今天生活留痕（经历、日记、随身录音）
    const tr = det.traces;
    const lifeEvents = tr?.life_events || [];
    const journals = tr?.journal || [];
    const recCount = Number(tr?.recordings_count) || 0;
    if (lifeEvents.length > 0 || journals.length > 0 || recCount > 0) {
      const traceNodes = [];
      for (const le of lifeEvents) {
        const sub = [le.place, le.detail].filter(Boolean).map((x) => cleanSpaceCopy(x)).join(' · ');
        traceNodes.push(el('div', { class: 'sp-cal-trace-row' },
          el('div', {},
            el('div', { class: 'sp-cal-marker-title' }, cleanSpaceCopy(le.title)),
            sub ? el('div', { class: 'sp-cal-marker-sub' }, sub) : null,
          ),
          el('span', { class: 'sp-cal-marker-tag' }, le.kind || '经历'),
        ));
      }
      for (const jn of journals) {
        const jBody = String(jn.body || '').trim();
        if (jBody) traceNodes.push(el('div', { class: 'sp-cal-trace-block' }, jBody));
      }
      if (recCount > 0) {
        traceNodes.push(el('button', {
          type: 'button',
          class: 'sp-cal-trace-row is-link',
          'data-cal-review-audio': det.date,
          onclick: () => {
            window.dispatchEvent(new CustomEvent('hakoniwa:open-page', {
              detail: { page: 'review', date: det.date, tab: 'audio' },
            }));
          },
        },
          el('span', { class: 'sp-cal-marker-title' }, `随身录音归档 ${recCount} 段`),
          el('span', { class: 'sp-cal-marker-tag is-link-tag' },
            tr.recordings_flagged > 0 ? `重点标记 ${tr.recordings_flagged} 段 · 复盘` : '去录音复盘',
            spIcon('chevronRight'),
          ),
        ));
      }
      sections.push(el('section', { class: 'sp-cal-sec' },
        el('div', { class: 'sp-cal-sec-head' },
          el('h3', { class: 'sp-cal-sec-title' }, '生活留痕'),
        ),
        ...traceNodes,
      ));
    }

    detailPane.replaceChildren(...sections.filter(Boolean));
  }

  function undatedLine() {
    const items = Array.isArray(snapshot?.undated_subscriptions) ? snapshot.undated_subscriptions : [];
    if (!items.length) return null;
    return el('p', { class: 'sp-cal-undated-line' },
      el('span', { class: 'sp-cal-undated-label' }, '没写下次扣款'),
      ...items.map((it) => el('button', {
        type: 'button',
        class: 'sp-cal-undated-item is-clickable',
        title: '点开补上下次扣款日或停订',
        onclick: () => openCellarSheet({
          kind: it.manual_id ? 'subscription' : 'personal_finance',
          id: it.manual_id ? String(it.manual_id) : 'subscriptions',
          label: cleanSpaceCopy(it.service || it.merchant || '固定订阅'),
          onAskNijika,
          onChanged: refreshCalendar,
        }),
      },
        `${cleanSpaceCopy(it.service || it.merchant || '订阅')} ${it.amount_text || ''}`.trim(),
      )),
    );
  }

  // 有日程没能完整展开时，页顶轻提示栏只报「几条、是哪几条」；原因写在那张日程卡上，不在这里重复。
  function degradedLine() {
    const items = Array.isArray(snapshot?.degraded) ? snapshot.degraded : [];
    if (!items.length) return null;
    return el('p', { class: 'sp-cal-undated-line', 'data-cal-degraded-strip': '' },
      el('span', { class: 'sp-cal-undated-label' }, items.length === 1 ? '有 1 条日程没显示完整' : `有 ${items.length} 条日程没显示完整`),
      ...items.map((it) => el('span', {}, cleanSpaceCopy(it.title))),
    );
  }

  // 来源提示不替代原有的日程和账单提醒。
  function renderUndatedStrip() {
    const note = googleCalendarNote();
    const lines = [note && el('p', { class: 'sp-cal-undated-line' }, note), degradedLine(), undatedLine()].filter(Boolean);
    undatedStrip.replaceChildren(...lines);
    undatedStrip.hidden = !lines.length;
  }

  function updateHeaderAndRender(followGridFocus = null) {
    renderUndatedStrip();
    if (mode === 'agenda') {
      monthTitleEl.textContent = '近 7 天议程';
      renderAgenda7d();
    } else {
      monthTitleEl.textContent = formatMonthHeading(currentMonth || snapshot?.month);
      renderMonthGrid(followGridFocus);
    }
    renderSelectedDetail();
    updateSyncIndicator();
  }

  function paintSelectedDay(isoDate) {
    root.querySelectorAll('.sp-cal-cell').forEach((btn) => {
      const match = btn.getAttribute('data-cal-date') === isoDate;
      btn.classList.toggle('is-selected', match);
      btn.setAttribute('aria-pressed', String(match));
    });
    root.querySelectorAll('.sp-cal-agenda-day').forEach((row) => {
      row.classList.toggle('is-selected', row.getAttribute('data-agenda-date') === isoDate);
    });
  }

  async function selectDay(isoDate, inCurrentMonth = true, { showDetail = true, followGridFocus = null } = {}) {
    if (!isoDate) return false;
    const selectedMode = mode;
    selectedDate = isoDate;
    const targetMonth = (!inCurrentMonth && mode === 'month') ? isoDate.slice(0, 7) : currentMonth;
    // 先即时高亮，只有最新请求失败时才恢复到仍在显示的日程。
    paintSelectedDay(isoDate);
    if (!await loadCalendar({ month: targetMonth, selected: isoDate, followGridFocus })) return false;
    if (onPresenceChange) {
      onPresenceChange({ label: `日历 · ${formatDayHeading(isoDate, snapshot?.year)}` });
    }
    if (showDetail && mode === selectedMode && root.isConnected) revealDetail();
    return true;
  }

  // 窄一点的窗口（手机、半屏）月历和当天详情上下排：点了日期，详情在屏幕下面看不见，滚过去给他看（docs/ux-ledger.md U30）。
  // 两栏并排时详情本来就在旁边，不动
  function revealDetail() {
    const r = detailPane.getBoundingClientRect?.();
    if (!r || typeof window === 'undefined') return;
    const vh = window.innerHeight || 0;
    // 详情整块都在屏幕里、或开头已经在上半截：看得见，不动。只露个标题在底边、下面被截掉的，才滚进来
    if (r.bottom <= vh || r.top < vh * 0.55) return;
    try { detailPane.scrollIntoView({ block: 'start', behavior: reduced?.() ? 'auto' : 'smooth' }); } catch { /* ignore */ }
  }

  async function loadCalendar({ month = '', selected = '', followGridFocus = null } = {}) {
    const seq = ++loadSeq;
    pendingMonth = month || currentMonth;
    navGroup.setAttribute('aria-busy', 'true');
    detailPane.setAttribute('aria-busy', 'true');
    try {
      // 同一条答复会先定位日期、紧接着刷新；发出请求前合并，已发出后才到的变更仍需重读。
      await Promise.resolve();
      if (seq !== loadSeq) return false;
      refreshPending = false;
      const data = await fetchPanoramicCalendar({ month, selected });
      if (seq !== loadSeq || !data) return false;
      snapshot = data;
      currentMonth = data.month || month || currentMonth;
      selectedDate = data.selected_date || selected || selectedDate;
      updateHeaderAndRender(followGridFocus);
      return true;
    } catch (err) {
      if (seq !== loadSeq) return false;
      const msg = err?.message || '日历数据暂时未能读取';
      if (!snapshot) {
        mainPane.replaceChildren(
          el('div', { class: 'sp-inline-error', role: 'alert' },
            el('p', { class: 'sp-inline-error-text' }, `日历加载失败：${msg}`),
            el('button', {
              type: 'button',
              class: 'sp-inline-retry-btn',
              onclick: () => { void loadCalendar({ month, selected }); },
            }, '重试'),
          ),
        );
      } else {
        selectedDate = snapshot.selected_date || snapshot.selected_detail?.date || '';
        paintSelectedDay(selectedDate);
        toast(msg, 'error');
      }
      return false;
    } finally {
      if (seq === loadSeq) {
        pendingMonth = '';
        navGroup.removeAttribute('aria-busy');
        detailPane.removeAttribute('aria-busy');
        if (refreshPending) queueMicrotask(() => {
          if (seq === loadSeq && refreshPending) void refreshCalendar();
        });
      }
    }
  }

  function isCalDialogOpen() {
    return Boolean(document.querySelector('dialog.sp-cal-dialog[open]'));
  }

  function flushPendingShowDate() {
    const iso = pendingShowDate;
    pendingShowDate = '';
    if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
      window.__hkCalPendingShowDate = '';
      if (iso) window.__hkCalFlushedShowDate = iso;
    }
    if (!iso || !/^\d{4}-\d{2}-\d{2}$/.test(iso)) return;
    // 先落到本地选中，再拉数；夹具 API 空对象时也能看见翻转（ref）
    selectedDate = iso;
    currentMonth = iso.slice(0, 7);
    void loadCalendar({ month: iso.slice(0, 7), selected: iso });
  }

  function wireCalDialog(modal) {
    modal.dialog.classList.add('sp-cal-dialog');
    modal.dialog.addEventListener('close', () => {
      queueMicrotask(() => {
        if (!isCalDialogOpen()) flushPendingShowDate();
      });
    }, { once: true });
  }

  function openGoogleReadonly(event) {
    let modal;
    const closeBtn = el('button', {
      type: 'button',
      class: 'sp-btn',
      onclick: () => modal.close(),
    }, '关闭');
    modal = mountModalDialog({
      title: cleanSpaceCopy(event.title || '日程'),
      kicker: event.source_label || 'Google 日历',
      bodyNode: el('div', { class: 'sp-cal-readonly', 'data-cal-readonly': 'gcal' },
        el('p', { class: 'sp-cal-ev-time' }, formatEventTimeRange(event)),
        event.location ? el('p', { class: 'sp-cal-ev-meta' }, cleanSpaceCopy(event.location)) : null,
        event.description ? el('p', { class: 'sp-cal-ev-meta' }, cleanSpaceCopy(event.description)) : null,
        el('p', { class: 'sp-cal-quiet-note', 'data-cal-readonly-reason': '1' }, eventReadonlyCopy(event)),
      ),
      footerNode: el('div', { class: 'sp-cal-dlg-foot' }, closeBtn),
    });
    wireCalDialog(modal);
    modal.dialog.dataset.calReadonly = 'gcal';
  }

  function openEventModal({ event = null, defaultDate = '' } = {}) {
    if (event && eventIsReadonly(event)) {
      openGoogleReadonly(event);
      return;
    }
    const isEdit = Boolean(event && event.id);
    const readOnly = isViewerSessionSync();
    const initDate = event?.date || defaultDate || selectedDate || snapshot?.today || tokyoTodayISO();
    const initEndDate = event?.end_date || initDate;
    const initAllDay = event ? Boolean(event.all_day) : false;
    const initStart = event?.start_time || '';
    const initEnd = event?.end_time || '';
    const initSync = event?.sync_state === 'local_only' ? 'local' : 'auto';

    const titleInput = el('input', {
      type: 'text',
      class: 'sp-cal-input',
      required: true,
      autofocus: true,
      maxlength: '300',
      placeholder: '例如：研究室组会、牙科复查、和朋友晚饭',
      value: event?.title || '',
    });

    const allDayCheck = el('input', {
      type: 'checkbox',
      role: 'switch',
      class: 'ui-switch',
      checked: initAllDay,
    });

    const dateInput = el('input', {
      type: 'date',
      class: 'sp-cal-input',
      required: true,
      value: initDate,
    });

    const endDateInput = el('input', {
      type: 'date',
      class: 'sp-cal-input',
      value: initEndDate,
    });

    const startTimeInput = el('input', {
      type: 'time',
      class: 'sp-cal-input',
      value: initStart,
    });

    const endTimeInput = el('input', {
      type: 'time',
      class: 'sp-cal-input',
      value: initEnd,
    });

    const timeRow = el('div', { class: 'sp-cal-field-row' },
      el('label', { class: 'sp-cal-field' },
        el('span', { class: 'sp-cal-label' }, '开始时间'),
        startTimeInput,
      ),
      el('label', { class: 'sp-cal-field' },
        el('span', { class: 'sp-cal-label' }, '结束时间'),
        endTimeInput,
      ),
    );

    const endDateField = el('label', { class: 'sp-cal-field' },
      el('span', { class: 'sp-cal-label' }, '结束日期（跨天全天可选）'),
      endDateInput,
    );

    const syncAllDayVisibility = () => {
      const ad = allDayCheck.checked;
      timeRow.style.display = ad ? 'none' : '';
      endDateField.style.display = ad ? '' : 'none';
      if (ad && (!endDateInput.value || endDateInput.value < dateInput.value)) {
        endDateInput.value = dateInput.value;
      }
    };
    allDayCheck.addEventListener('change', syncAllDayVisibility);
    dateInput.addEventListener('change', () => {
      if (endDateInput.value && endDateInput.value < dateInput.value) {
        endDateInput.value = dateInput.value;
      }
    });
    syncAllDayVisibility();

    const locInput = el('input', {
      type: 'text',
      class: 'sp-cal-input',
      maxlength: '300',
      placeholder: '选填，如：63 号馆、新宿南口',
      value: event?.location || '',
    });

    const descInput = el('textarea', {
      class: 'sp-cal-textarea',
      rows: '3',
      placeholder: '选填备注…',
    }, event?.description || '');

    const syncSelect = el('select', { class: 'sp-cal-select' },
      el('option', { value: 'auto', selected: initSync === 'auto' }, '双向同步（Google 日历 + Apple 日历 + 箱庭）'),
      el('option', { value: 'local', selected: initSync === 'local' }, '仅箱庭与 Apple 日历（不推向 Google）'),
    );

    // 重复（新建时）：建成一串单独的日程，最多 REPEAT_MAX 次、一年；整串能一步删掉
    const plus3m = (iso) => {
      if (!parseIsoDate(iso)) return '';
      const month = shiftCalendarMonth(iso.slice(0, 7), 3);
      const last = addPlainDays(`${shiftCalendarMonth(month, 1)}-01`, -1).slice(-2);
      return `${month}-${String(Math.min(Number(iso.slice(-2)), Number(last))).padStart(2, '0')}`;
    };
    let untilEdited = false;
    const repeatSelect = el('select', { class: 'sp-cal-select', 'aria-label': '重复' },
      el('option', { value: 'none' }, '不重复'),
      ...Object.entries(REPEAT_RULES).map(([k, v]) => el('option', { value: k }, v)));
    const untilInput = el('input', { type: 'date', class: 'sp-cal-input', 'aria-label': '重复到哪天为止', value: plus3m(initDate) });
    const repeatNote = el('p', { class: 'sp-cal-quiet-note', 'aria-live': 'polite' });
    const untilField = el('label', { class: 'sp-cal-field' }, el('span', { class: 'sp-cal-label' }, '到哪天为止'), untilInput);
    const paintRepeat = () => {
      const on = repeatSelect.value !== 'none';
      untilField.style.display = on ? '' : 'none';
      repeatNote.hidden = !on;
      if (!on) return;
      const n = repeatDates(dateInput.value, repeatSelect.value, untilInput.value).length;
      repeatNote.textContent = !n ? '到哪天为止要晚于第一次'
        : n >= REPEAT_MAX ? `一共 ${n} 次（最多 ${REPEAT_MAX} 次，后面的不排）；整串能一步删掉`
          : `一共 ${n} 次；建成一串，以后能只改一次，也能整串改或删`;
    };
    repeatSelect.addEventListener('change', paintRepeat);
    untilInput.addEventListener('input', () => { untilEdited = true; paintRepeat(); });
    dateInput.addEventListener('change', () => {
      if (!untilEdited) untilInput.value = plus3m(dateInput.value);
      paintRepeat();
    });
    paintRepeat();
    // 改一串里的一次：作用于哪几次
    const series = event?.series || null;
    const scopeSelect = series ? el('select', { class: 'sp-cal-select', 'aria-label': '改动和删除作用于' },
      el('option', { value: 'one' }, '只这一次'),
      el('option', { value: 'following' }, '这一次和以后的'),
      el('option', { value: 'all' }, '整串')) : null;

    // Both actions operate on the same editor snapshot; only one may own its receipt.
    let writePending = false;
    function setWritePending(on) {
      writePending = on;
      saveBtn.disabled = readOnly || on;
      if (delBtn) delBtn.disabled = readOnly || on;
      cancelBtn.textContent = on ? '关闭' : '取消';
      modal.dialog.setAttribute('aria-busy', String(on));
    }

    let confirmDelete = false;
    let disarmDeleteTimer = 0;
    const confirmHintId = `sp-cal-del-hint-${Date.now()}`;
    const confirmHint = el('span', { id: confirmHintId, class: 'sp-cal-confirm-hint' }, '再点一次确认删除');
    const delBtnLabel = el('span', {}, '删除');
    const disarmDelete = () => {
      if (disarmDeleteTimer) { clearTimeout(disarmDeleteTimer); disarmDeleteTimer = 0; }
      if (!confirmDelete) return;
      confirmDelete = false;
      delBtnLabel.textContent = '删除';
      confirmHint.classList.remove('is-visible');
    };
    const delBtn = isEdit ? el('button', {
      type: 'button',
      class: 'sp-cal-danger-btn',
      disabled: readOnly,
      'aria-describedby': confirmHintId,
      onclick: async () => {
        if (readOnly || writePending) return;
        if (!confirmDelete) {
          confirmDelete = true;
          delBtnLabel.textContent = '确认删除';
          confirmHint.classList.add('is-visible');
          disarmDeleteTimer = setTimeout(disarmDelete, 3500);
          return;
        }
        disarmDelete();
        setWritePending(true);
        try {
          const scope = scopeSelect?.value || 'one';
          const r = await deleteCalendarEvent(event.id, {
            scope,
            occurrenceStart: event.recurrence_id || event.occurrence_start || '',
          });
          modal.close();
          toast(scope === 'one' ? '已删除日程' : `已删除 ${r?.count || 0} 次`);
          if (root.isConnected) await refreshCalendar();
        } catch (err) {
          toast(err?.message || '删除未能完成', 'error');
        } finally {
          setWritePending(false);
        }
      },
    }, spIcon('trash'), delBtnLabel) : null;

    const cancelBtn = el('button', {
      type: 'button',
      class: 'sp-btn',
      onclick: () => modal.close(),
    }, '取消');

    const saveBtn = el('button', {
      type: 'submit',
      form: 'sp-cal-event-form',
      class: 'sp-btn sp-btn-primary',
      disabled: readOnly,
    }, isEdit ? '保存修改' : '记入日历');

    const formEl = el('form', {
      id: 'sp-cal-event-form',
      class: 'sp-cal-form',
      onsubmit: async (e) => {
        e.preventDefault();
        if (readOnly || writePending) return;
        const title = titleInput.value.trim();
        if (!title) {
          toast('请先写日程标题', 'error');
          titleInput.focus();
          return;
        }
        const startRaw = allDayCheck.checked ? '' : startTimeInput.value.trim();
        const endRaw = allDayCheck.checked ? '' : endTimeInput.value.trim();
        const allDay = allDayCheck.checked || !startRaw;
        if (!allDay && endRaw && endRaw <= startRaw) {
          toast('结束时间需要晚于开始时间', 'error');
          endTimeInput.focus();
          return;
        }
        if (allDay && endDateInput.value && dateInput.value && endDateInput.value < dateInput.value) {
          toast('结束日期不能早于开始日期', 'error');
          endDateInput.focus();
          return;
        }
        if (!isEdit && repeatSelect.value !== 'none' && untilInput.value && dateInput.value && untilInput.value < dateInput.value) {
          toast('重复截止日期不能早于开始日期', 'error');
          untilInput.focus();
          return;
        }
        const payload = {
          title,
          date: dateInput.value,
          end_date: allDay ? (endDateInput.value || dateInput.value) : dateInput.value,
          all_day: allDay,
          start_time: allDay ? '' : startRaw,
          end_time: allDay ? '' : endRaw,
          location: locInput.value.trim(),
          description: descInput.value.trim(),
          sync_target: syncSelect.value,
        };
        if (!isEdit && repeatSelect.value !== 'none') payload.repeat = { rule: repeatSelect.value, until: untilInput.value };
        if (scopeSelect) payload.scope = scopeSelect.value;
        if (isEdit && (event?.recurrence_id || event?.occurrence_start)) {
          payload.occurrence_start = event.recurrence_id || event.occurrence_start;
        }
        disarmDelete();
        setWritePending(true);
        try {
          if (isEdit) {
            const r = await updateCalendarEvent(event.id, payload);
            toast((r?.event?.changed || 1) > 1 ? `改了 ${r.event.changed} 次` : '日程已更新');
          } else {
            const r = await createCalendarEvent(payload);
            toast(r?.event?.series_count ? `已记入日历：${REPEAT_RULES[payload.repeat.rule]}，共 ${r.event.series_count} 次` : '已记入日历');
          }
          const savedMonth = payload.date.slice(0, 7);
          if (!modal.dialog.open) {
            // The write was submitted, but closing its editor gave up control
            // of the calendar. Refresh only the same idle month in place.
            if (root.isConnected && !isCalDialogOpen() && !pendingMonth && currentMonth === savedMonth) {
              await loadCalendar({ month: currentMonth, selected: selectedDate });
            }
            return;
          }
          selectedDate = payload.date;
          currentMonth = savedMonth;
          modal.close();
          await loadCalendar({ month: currentMonth, selected: selectedDate });
        } catch (err) {
          toast(err?.message || '保存未能完成', 'error');
        } finally {
          setWritePending(false);
        }
      },
    },
      el('label', { class: 'sp-cal-field' },
        el('span', { class: 'sp-cal-label' }, '标题'),
        titleInput,
      ),
      el('div', { class: 'sp-cal-field-row' },
        el('label', { class: 'sp-cal-field' },
          el('span', { class: 'sp-cal-label' }, '日期'),
          dateInput,
        ),
        el('label', { class: 'sp-cal-switch-row', style: 'align-self: end; padding-bottom: 8px; cursor: pointer;' },
          el('span', { class: 'sp-cal-label' }, '全天日程'),
          allDayCheck,
        ),
      ),
      timeRow,
      endDateField,
      el('label', { class: 'sp-cal-field' },
        el('span', { class: 'sp-cal-label' }, '地点'),
        locInput,
      ),
      el('label', { class: 'sp-cal-field' },
        el('span', { class: 'sp-cal-label' }, '备注'),
        descInput,
      ),
      !isEdit ? el('div', { class: 'sp-cal-field-row' },
        el('label', { class: 'sp-cal-field' }, el('span', { class: 'sp-cal-label' }, '重复'), repeatSelect),
        untilField,
      ) : null,
      !isEdit ? repeatNote : null,
      scopeSelect ? el('label', { class: 'sp-cal-field' },
        el('span', { class: 'sp-cal-label' }, `这是「${series.label}」重复的一次 · 改动和删除作用于`),
        scopeSelect,
      ) : null,
      !isEdit ? el('label', { class: 'sp-cal-field' },
        el('span', { class: 'sp-cal-label' }, '同步范围'),
        syncSelect,
      ) : null,
      readOnly ? el('p', { class: 'sp-cal-quiet-note' }, '访客只能看，不能改日程。') : null,
    );

    const footerEl = el('div', { class: 'sp-cal-dlg-foot' },
      el('div', { class: 'sp-cal-dlg-foot-left' }, delBtn, isEdit ? confirmHint : null),
      el('div', { class: 'sp-cal-dlg-foot-right' }, cancelBtn, saveBtn),
    );

    const modal = mountModalDialog({
      title: isEdit ? '编辑日程' : '新建日程',
      kicker: isEdit ? (event.source_label || '日程详情') : formatDayHeading(initDate, snapshot?.year),
      bodyNode: formEl,
      footerNode: footerEl,
      onClose: () => disarmDelete(),
    });
    formEl.addEventListener('input', disarmDelete);
    formEl.addEventListener('change', disarmDelete);
    wireCalDialog(modal);
  }

  function openSyncModal() {
    const syncInfo = snapshot?.sync || {};
    const caldav = syncInfo.caldav || {};
    const google = syncInfo.google || {};
    const readOnly = isViewerSessionSync();

    const serverHost = caldav.server_host || location.host;
    const serverUrl = caldav.server_url || `${location.origin}/dav/calendar/`;
    const username = caldav.username || 'owner';

    const tokenCodeEl = el('code', { class: 'sp-cal-code' },
      caldav.token_ready ? (caldav.token_masked || '已生成（点击右侧复制完整密码）') : '尚未生成（点击右侧一键生成）',
    );

    const revealCopyBtn = el('button', {
      type: 'button',
      class: 'sp-cal-action-btn',
      disabled: readOnly,
      onclick: async () => {
        revealCopyBtn.disabled = true;
        try {
          const res = await requestCaldavToken({ rotate: false });
          if (res?.token) {
            tokenCodeEl.textContent = res.token;
            await copyText(res.token, 'Apple 日历专用密码');
          }
        } catch (err) {
          toast(err?.message || '获取专用密码失败', 'error');
        } finally {
          revealCopyBtn.disabled = false;
        }
      },
    }, spIcon('copy'), el('span', {}, '查看并复制密码'));

    let confirmRotate = false;
    let disarmRotateTimer = 0;
    const rotateLabel = el('span', {}, '重置密码');
    const disarmRotate = () => {
      if (disarmRotateTimer) { clearTimeout(disarmRotateTimer); disarmRotateTimer = 0; }
      if (!confirmRotate) return;
      confirmRotate = false;
      rotateLabel.textContent = '重置密码';
    };
    const rotateBtn = el('button', {
      type: 'button',
      class: 'sp-cal-nav-btn',
      disabled: readOnly,
      onclick: async () => {
        if (!confirmRotate) {
          confirmRotate = true;
          rotateLabel.textContent = '再点确认重置';
          disarmRotateTimer = setTimeout(disarmRotate, 3500);
          return;
        }
        disarmRotate();
        rotateBtn.disabled = true;
        try {
          const res = await requestCaldavToken({ rotate: true });
          confirmRotate = false;
          rotateLabel.textContent = '重置密码';
          if (res?.token) {
            tokenCodeEl.textContent = res.token;
            await copyText(res.token, '新专用密码');
          }
        } catch (err) {
          toast(err?.message || '重置失败', 'error');
        } finally {
          rotateBtn.disabled = false;
        }
      },
    }, rotateLabel);

    const appleBlock = el('section', { class: 'sp-cal-sync-block' },
      el('h3', { class: 'sp-cal-sync-h3' }, 'Apple 日历（iPhone / iPad / Mac 原生）'),
      el('p', { class: 'sp-cal-sync-desc' },
        '在手机和 Mac 自带的「日历」里加上这个账户，两边的日程就互相同步。重复日程在这里和 Apple 日历之间完整对应，可以只改一次、改这一次和以后的，或整串改。',
      ),
      el('div', { class: 'sp-cal-kv-grid' },
        el('span', { class: 'sp-cal-kv-k' }, '服务器'),
        el('div', { class: 'sp-cal-kv-v' },
          el('code', { class: 'sp-cal-code' }, serverHost),
          el('button', { type: 'button', class: 'sp-cal-nav-btn', onclick: () => copyText(serverHost, '服务器域名') }, spIcon('copy')),
        ),
        el('span', { class: 'sp-cal-kv-k' }, '完整地址'),
        el('div', { class: 'sp-cal-kv-v' },
          el('code', { class: 'sp-cal-code' }, serverUrl),
          el('button', { type: 'button', class: 'sp-cal-nav-btn', onclick: () => copyText(serverUrl, 'CalDAV 地址') }, spIcon('copy')),
        ),
        el('span', { class: 'sp-cal-kv-k' }, '用户名'),
        el('div', { class: 'sp-cal-kv-v' },
          el('code', { class: 'sp-cal-code' }, username),
          el('button', { type: 'button', class: 'sp-cal-nav-btn', onclick: () => copyText(username, '用户名') }, spIcon('copy')),
        ),
        el('span', { class: 'sp-cal-kv-k' }, '专用密码'),
        el('div', { class: 'sp-cal-kv-v' }, tokenCodeEl, revealCopyBtn, rotateBtn),
      ),
      el('p', { class: 'sp-cal-quiet-note' },
        'iPhone 配法：设置 → App → 日历 → 日历账户 → 添加账户 → 其他 → 添加 CalDAV 账户，填入上方服务器、用户名与专用密码。Mac 日历选「添加账户 → 其他 CalDAV 账户 → 高级」填入服务器地址与路径 /dav/calendar/。',
      ),
    );

    const gAccounts = google.accounts || [];
    const lastSyncRel = google.last_sync ? formatRelativeSyncTime(google.last_sync) : '尚未同步';
    const pendingCnt = Number(google.pending_count) || 0;

    const syncNowBtn = el('button', {
      type: 'button',
      class: 'sp-cal-action-btn',
      disabled: readOnly || !gAccounts.length,
      onclick: async () => {
        syncNowBtn.disabled = true;
        try {
          const syncRes = await triggerCalendarSync();
          const errs = Array.isArray(syncRes?.errors) ? syncRes.errors : [];
          if (syncRes?.ok === false || errs.length > 0) {
            syncNowBtn.disabled = false;
            const brief = errs.length === 1 ? errs[0] : `${errs.length} 个账号同步失败`;
            toast(`Google 日历同步未完全成功：${brief}`, 'error');
            await loadCalendar({ month: currentMonth, selected: selectedDate });
            return;
          }
          toast('已与 Google 日历同步');
          modal.close();
          await loadCalendar({ month: currentMonth, selected: selectedDate });
        } catch (err) {
          syncNowBtn.disabled = false;
          toast(err?.message || '同步暂时未成功', 'error');
        }
      },
    }, spIcon('refresh'), el('span', {}, '立即同步'));

    const formatGoogleAccountError = (raw) => {
      const text = String(raw || '').trim();
      if (!text) return '';
      const jsonStart = text.indexOf('{');
      if (jsonStart >= 0) {
        const prefix = text.slice(0, jsonStart).replace(/[：:\s]+$/, '').trim();
        try {
          const parsed = JSON.parse(text.slice(jsonStart));
          const msg = String(parsed?.error?.message || (typeof parsed?.error === 'string' ? parsed.error : '') || '').trim();
          if (prefix && /404/.test(prefix) && (!msg || /^not found$/i.test(msg))) {
            return `${prefix}（远端不存在或已取消订阅）`;
          }
          if (prefix && msg) return `${prefix}：${msg}`;
          if (msg) return msg;
        } catch { /* fall through */ }
        if (prefix) return prefix;
      }
      const oneLine = text.replace(/\s+/g, ' ');
      return oneLine.length > 72 ? `${oneLine.slice(0, 71)}…` : oneLine;
    };

    const googleBlock = el('section', { class: 'sp-cal-sync-block' },
      el('h3', { class: 'sp-cal-sync-h3' }, 'Google 日历'),
      el('p', { class: 'sp-cal-sync-desc' },
        `上次同步：${lastSyncRel}${pendingCnt > 0 ? ` · 待推送变更 ${pendingCnt} 项` : ''}`,
      ),
      el('p', { class: 'sp-cal-sync-boundary' },
        '单次日程两边的改动互相同步。重复规则不写回 Google：带重复规则的日程只留在箱庭和 Apple 日历。',
      ),
      ...(gAccounts.length > 0
        ? gAccounts.map((acc) => {
          const cleanErr = formatGoogleAccountError(acc.error);
          let stateText = '未开启日历权限';
          let isWarn = false;
          if (acc.needs_reauth) {
            stateText = '授权已过期，请重新连接';
            isWarn = true;
          } else if (cleanErr && /未开通 Google 日历|未启用 Google Calendar API/.test(cleanErr)) {
            stateText = cleanErr;
            isWarn = true;
          } else if (acc.calendar_write) {
            stateText = cleanErr ? `可写入 · 同步异常：${cleanErr}` : '已授权读写';
            isWarn = Boolean(cleanErr);
          } else if (acc.calendar) {
            stateText = cleanErr ? `只读 · 同步异常：${cleanErr}` : '只读（重新授权后可写入）';
            isWarn = Boolean(cleanErr);
          } else if (cleanErr) {
            stateText = `同步异常：${cleanErr}`;
            isWarn = true;
          }
          return el('div', { class: `sp-cal-acct-row${isWarn ? ' is-warn' : ''}` },
            el('span', { class: 'sp-cal-acct-email' }, acc.email),
            el('span', { class: 'sp-cal-marker-sub sp-cal-acct-state', title: cleanErr || stateText }, stateText),
          );
        })
        : [el('p', { class: 'sp-cal-quiet-note' }, '还没连 Google 账号，到设置里连上就会自动同步。')]),
      el('div', { class: 'sp-cal-kv-v', style: 'margin-top: 4px;' },
        syncNowBtn,
        el('a', {
          href: String(google.reauth_path || '#/settings?tab=mail').replace(/^\/#/, '#'),
          class: 'sp-cal-nav-btn',
          style: 'text-decoration: none;',
          onclick: () => modal.close(),
        }, '前往账号与授权设置 →'),
      ),
    );

    const modal = mountModalDialog({
      title: '外部日历同步',
      kicker: 'Apple 日历 · Google 日历',
      wide: true,
      bodyNode: el('div', { class: 'sp-cal-sync-panel' }, appleBlock, googleBlock),
      onClose: () => disarmRotate(),
    });
    wireCalDialog(modal);
  }

  function showDateGuarded(iso) {
    // 虹夏写了某一天的日程：翻到那个月、选中那一天；编辑弹层开着先寄存（ref）
    if (!/^\d{4}-\d{2}-\d{2}$/.test(String(iso))) return undefined;
    if (isCalDialogOpen()) {
      pendingShowDate = String(iso);
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkCalPendingShowDate = pendingShowDate;
      }
      return false;
    }
    return loadCalendar({ month: iso.slice(0, 7), selected: iso });
  }

  if (seeded && typeof seeded === 'object') {
    snapshot = seeded;
    currentMonth = seeded.month || '';
    selectedDate = seeded.selected_date || seeded.selected_detail?.date || '';
    updateHeaderAndRender();
  }

  const onResourceChanged = (e) => {
    if (!snapshot || !root.isConnected) return;
    const col = e?.detail?.collection || '';
    if (!col || col === 'transactions' || col === 'manual_subscriptions') {
      void refreshCalendar();
    }
  };
  const onCalKeydown = (e) => {
    if (!snapshot || !root.isConnected || mode !== 'month') return;
    if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey || e.isComposing || e.keyCode === 229) return;
    const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[e.key];
    if (!step || !mainPane.contains(document.activeElement)) return;
    if (document.querySelector('dialog[open]')) return;
    const base = selectedDate || snapshot.today;
    if (!base) return;
    e.preventDefault();
    const nextIso = addPlainDays(base, step);
    // The grid restores the day's focus only if focus is still within it.
    void selectDay(nextIso, nextIso.slice(0, 7) === currentMonth, { showDetail: false, followGridFocus: document.activeElement });
  };
  window.addEventListener('hakoniwa:resource-changed', onResourceChanged);
  window.addEventListener('keydown', onCalKeydown);

  return {
    root,
    reveal(opts = {}) {
      const wantDate = /^\d{4}-\d{2}-\d{2}$/.test(opts?.date || '') ? opts.date : '';
      if (wantDate) {
        void showDateGuarded(wantDate);
        return;
      }
      if (!snapshot) {
        loadCalendar({ month: currentMonth, selected: selectedDate });
      }
    },
    refresh: refreshCalendar,
    showDate: showDateGuarded,
    openNewEvent(defaultDate = '') {
      openEventModal({ defaultDate: defaultDate || selectedDate || snapshot?.today || '' });
    },
    getTalkContext() {
      const day = selectedDate || snapshot?.today || '';
      return {
        area: '日历',
        title: day ? `日历 · ${day}` : '日历',
        context: day ? `当前正在看 ${day} 的日历安排` : '',
        scope: { area: 'calendar', object: day ? `date:${day}` : '' },
      };
    },
    dispose() {
      window.removeEventListener('resize', onCalResize);
      window.removeEventListener('hakoniwa:resource-changed', onResourceChanged);
      window.removeEventListener('keydown', onCalKeydown);
    },
  };
}
