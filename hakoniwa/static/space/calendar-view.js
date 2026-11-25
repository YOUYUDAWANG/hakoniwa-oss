// 箱庭新空间 · 全景个人日历视图（calendar-view.js，2026-11-14）
// 骨架照 macOS 日历（月历 7×6 网格 + 右侧当天详情流 + 近 7 天议程），视觉严守无边界透明风：
// 1. 本地日程可在这一页新建、修改、撤销；从谷歌日历同步来的只读，不能在这里改或删；
// 2. 全景汇总：订阅扣费、证件/保修到期、复查体检、生日、目标与约定截止日（额度重置不进日历）；
// 3. 点过去或今天：展开当日个人支出明细与生活留痕（经历、日记、随身录音段数）。
// 遵循 modern-web-guidance: capture-location-agnostic-data (Temporal Plain types) + dialog (showModal, overscroll-behavior, 非位移确认)。

import { el, toast } from '../lib.js';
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
  if (st && et) return `${st} – ${et}`;
  return st || '待定时间';
}

function eventIsGoogle(ev) {
  return String(ev?.source_kind || '').toLowerCase() === 'gcal';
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
  let selectedDate = '';
  let snapshot = null;
  let loadSeq = 0;
  // 日程编辑弹层开着时她 showDate：先寄存，关掉后再翻（）
  let pendingShowDate = '';

  detectViewerSession().catch(() => {});

  const monthTitleEl = el('h1', { class: 'sp-cal-month-title' }, '日历');

  const prevBtn = el('button', {
    type: 'button',
    class: 'sp-cal-nav-btn',
    title: '上个月',
    'aria-label': '上个月',
    onclick: () => {
      if (!currentMonth) return;
      const nextYm = shiftCalendarMonth(currentMonth, -1);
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
      if (!currentMonth) return;
      const nextYm = shiftCalendarMonth(currentMonth, 1);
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
  const onCalResize = () => placeCalGlider({ instant: true });
  window.addEventListener('resize', onCalResize);
  requestAnimationFrame(() => placeCalGlider({ instant: true }));

  const syncDot = el('span', { class: 'sp-cal-sync-dot', 'aria-hidden': 'true' });
  const syncBtn = el('button', {
    type: 'button',
    class: 'sp-cal-action-btn',
    title: '连接 Apple 日历与 Google 日历双向同步',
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
    'aria-label': '日历',
  }, headRow, undatedStrip, stageRow);

  function switchMode(nextMode) {
    if (nextMode !== 'month' && nextMode !== 'agenda') return;
    mode = nextMode;
    const isMonth = mode === 'month';
    monthModeBtn.classList.toggle('is-active', isMonth);
    monthModeBtn.setAttribute('aria-selected', String(isMonth));
    agendaModeBtn.classList.toggle('is-active', !isMonth);
    agendaModeBtn.setAttribute('aria-selected', String(!isMonth));
    navGroup.style.display = isMonth ? '' : 'none';
    placeCalGlider();
    updateHeaderAndRender();
  }

  function updateSyncIndicator() {
    const g = snapshot?.sync?.google;
    const hasWarn = Boolean(
      (g?.pending_count || 0) > 0
      || (g?.accounts || []).some((a) => a.needs_reauth || a.error),
    );
    syncDot.classList.toggle('is-warn', hasWarn);
  }

  async function undoLocalEvent(ev) {
    if (!ev || eventIsGoogle(ev) || ev.source_kind !== 'local') return;
    try {
      // 一串重复日程是一次建出来的：撤销就是整串撤掉
      const r = await deleteCalendarEvent(ev.id, { scope: ev.series ? 'all' : 'one' });
      toast(ev.series ? `已撤销整串（${r?.count || 0} 次）` : '已撤销');
      await loadCalendar({ month: currentMonth, selected: selectedDate });
    } catch (err) {
      toast(err?.message || '没能撤销', 'error');
    }
  }

  function renderEventLine(ev) {
    const google = eventIsGoogle(ev);
    const metaBits = [
      ev.location ? cleanSpaceCopy(ev.location) : '',
      ev.description ? cleanSpaceCopy(ev.description) : '',
    ].filter(Boolean).join(' · ');
    const pendingHint = ev.sync_state === 'pending_push' ? ' · 待同步' : '';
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
          `${ev.source_label || '箱庭日程'}${ev.series ? ` · ${ev.series.label}` : ''}${pendingHint}`,
        ),
      ),
      el('div', { class: 'sp-cal-ev-title' }, cleanSpaceCopy(ev.title)),
      metaBits ? el('div', { class: 'sp-cal-ev-meta' }, metaBits) : null,
    );
    const undo = !google && ev.source_kind === 'local'
      ? el('button', {
        type: 'button',
        class: 'sp-cal-undo',
        'data-cal-undo': ev.id,
        onclick: () => undoLocalEvent(ev),
      }, ev.series ? '撤销整串' : '撤销')
      : null;
    return el('div', { class: 'sp-cal-ev-line' }, btn, undo);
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
    const visible = combined.slice(0, 3);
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

  function renderMonthGrid() {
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
        el('div', { class: 'sp-cal-cell-items' }, ...buildCellChipLines(cell)),
      );
    });

    const hadGridFocus = mainPane.contains(document.activeElement);
    const gridEl = el('div', { class: 'sp-cal-grid', role: 'grid', 'aria-label': `${formatMonthHeading(snapshot.month)}网格` }, ...cells);
    mainPane.replaceChildren(weekdayRow, gridEl);
    if (hadGridFocus && selectedDate) {
      gridEl.querySelector(`.sp-cal-cell[data-cal-date="${selectedDate}"]`)?.focus();
    }
  }

  function renderAgenda7d() {
    if (!snapshot) {
      mainPane.replaceChildren(el('p', { class: 'sp-cal-quiet-note' }, '正在展开近 7 天议程…'));
      return;
    }
    const rows = (snapshot.agenda_7d || []).map((day) => {
      const isSelected = day.date === selectedDate;
      const evNodes = (day.events || []).map((ev) => renderEventLine(ev));

      const mkNodes = (day.markers || []).map((mk) => el('div', { class: 'sp-cal-marker-row' },
        el('div', { class: 'sp-cal-marker-main' },
          el('span', { class: `sp-cal-dot ${dotClassForMarker(mk)}` }),
          el('span', { class: 'sp-cal-marker-title' }, cleanSpaceCopy(mk.title)),
          mk.subtitle && mk.subtitle !== mk.title
            ? el('span', { class: 'sp-cal-marker-sub' }, cleanSpaceCopy(mk.subtitle))
            : null,
        ),
        el('span', { class: 'sp-cal-marker-tag' }, mk.amount_text || mk.badge || ''),
      ));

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

    mainPane.replaceChildren(el('div', { class: 'sp-cal-agenda' }, ...rows));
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
        const summaryParts = [
          ...(det.events || []).map((e) => `${formatEventTimeRange(e)} ${e.title}`),
          ...(det.markers || []).map((m) => m.title),
        ].slice(0, 5);
        const brief = summaryParts.length ? `目前有：${summaryParts.join('；')}。` : '';
        onAskNijika({
          area: '日历',
          title: `${dayHeading}（${det.weekday_label}）`,
          prompt: `看看我 ${dayHeading}（${det.weekday_label}）的安排，${brief}帮我顺一下节奏或看看有没有要注意的事。`,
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
        ...markers.map((mk) => el('div', { class: 'sp-cal-marker-row' },
          el('div', { class: 'sp-cal-marker-main' },
            el('span', { class: `sp-cal-dot ${dotClassForMarker(mk)}` }),
            el('div', {},
              el('div', { class: 'sp-cal-marker-title' }, cleanSpaceCopy(mk.title)),
              mk.subtitle && mk.subtitle !== mk.title
                ? el('div', { class: 'sp-cal-marker-sub' }, cleanSpaceCopy(mk.subtitle))
                : null,
            ),
          ),
          el('span', { class: 'sp-cal-marker-tag' }, mk.amount_text || mk.badge || ''),
        )),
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
      sections.push(el('section', { class: 'sp-cal-sec' },
        el('div', { class: 'sp-cal-sec-head' },
          el('h3', { class: 'sp-cal-sec-title' }, '当日个人收支'),
          el('span', { class: 'sp-cal-sec-sum' }, sumParts.join(' · ') || `${txItems.length} 笔`),
        ),
        ...txItems.map((tx) => {
          const isInc = tx.direction === '收入';
          const title = cleanSpaceCopy(tx.merchant || tx.category || tx.note || '日常流水');
          const sub = [tx.category && tx.category !== title ? tx.category : '', tx.note && tx.note !== title ? cleanSpaceCopy(tx.note) : '']
            .filter(Boolean).join(' · ');
          const canEdit = tx.id != null && tx.id !== '' && !isViewerSessionSync();
          const inner = [
            el('div', { class: 'sp-cal-tx-main' },
              el('div', {},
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
              onChanged: () => { void loadCalendar({ month: currentMonth, selected: selectedDate }); },
            }),
          }, ...inner);
        }),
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

  function renderUndatedStrip() {
    const items = Array.isArray(snapshot?.undated_subscriptions) ? snapshot.undated_subscriptions : [];
    if (!items.length) {
      undatedStrip.hidden = true;
      undatedStrip.replaceChildren();
      return;
    }
    undatedStrip.hidden = false;
    undatedStrip.replaceChildren(el('p', { class: 'sp-cal-undated-line' },
      el('span', { class: 'sp-cal-undated-label' }, '没写下次扣款'),
      ...items.map((it) => el('span', { class: 'sp-cal-undated-item' },
        `${cleanSpaceCopy(it.service || it.merchant || '订阅')} ${it.amount_text || ''}`.trim(),
      )),
    ));
  }

  function updateHeaderAndRender() {
    renderUndatedStrip();
    if (mode === 'agenda') {
      monthTitleEl.textContent = '近 7 天议程';
      renderAgenda7d();
    } else {
      monthTitleEl.textContent = formatMonthHeading(currentMonth || snapshot?.month);
      renderMonthGrid();
    }
    renderSelectedDetail();
    updateSyncIndicator();
  }

  async function selectDay(isoDate, inCurrentMonth = true) {
    if (!isoDate) return;
    selectedDate = isoDate;
    const targetMonth = (!inCurrentMonth && mode === 'month') ? isoDate.slice(0, 7) : currentMonth;
    // 先即时高亮选中格，避免等待接口时点击无反馈
    root.querySelectorAll('.sp-cal-cell').forEach((btn) => {
      const match = btn.getAttribute('data-cal-date') === isoDate;
      btn.classList.toggle('is-selected', match);
      btn.setAttribute('aria-pressed', String(match));
    });
    root.querySelectorAll('.sp-cal-agenda-day').forEach((row) => {
      row.classList.toggle('is-selected', row.getAttribute('data-agenda-date') === isoDate);
    });
    revealDetail();
    await loadCalendar({ month: targetMonth, selected: isoDate });
    if (onPresenceChange) {
      onPresenceChange({ label: `日历 · ${formatDayHeading(isoDate, snapshot?.year)}` });
    }
    revealDetail();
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

  async function loadCalendar({ month = '', selected = '' } = {}) {
    const seq = ++loadSeq;
    try {
      const data = await fetchPanoramicCalendar({ month, selected });
      if (seq !== loadSeq || !data) return;
      snapshot = data;
      currentMonth = data.month || month || currentMonth;
      selectedDate = data.selected_date || selected || selectedDate;
      updateHeaderAndRender();
    } catch (err) {
      if (seq !== loadSeq) return;
      toast(err?.message || '日历数据暂时未能读取', 'error');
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
    // 先落到本地选中，再拉数；夹具 API 空对象时也能看见翻转（）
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
        el('p', { class: 'sp-cal-quiet-note' }, '从谷歌日历同步来的，不能在这里改。'),
      ),
      footerNode: el('div', { class: 'sp-cal-dlg-foot' }, closeBtn),
    });
    wireCalDialog(modal);
    modal.dialog.dataset.calReadonly = 'gcal';
  }

  function openEventModal({ event = null, defaultDate = '' } = {}) {
    if (event && eventIsGoogle(event)) {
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
      placeholder: '选填，如：A 号楼、新宿南口',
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
    const plus3m = (iso) => { const [y, m, d] = iso.split('-').map(Number); return new Date(Date.UTC(y, m + 2, d)).toISOString().slice(0, 10); };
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
    untilInput.addEventListener('input', paintRepeat);
    dateInput.addEventListener('change', paintRepeat);
    paintRepeat();
    // 改一串里的一次：作用于哪几次
    const series = event?.series || null;
    const scopeSelect = series ? el('select', { class: 'sp-cal-select', 'aria-label': '改动和删除作用于' },
      el('option', { value: 'one' }, '只这一次'),
      el('option', { value: 'following' }, '这一次和以后的'),
      el('option', { value: 'all' }, '整串')) : null;

    let confirmDelete = false;
    const confirmHintId = `sp-cal-del-hint-${Date.now()}`;
    const confirmHint = el('span', { id: confirmHintId, class: 'sp-cal-confirm-hint' }, '再点一次确认删除');
    const delBtnLabel = el('span', {}, '删除');
    const delBtn = isEdit ? el('button', {
      type: 'button',
      class: 'sp-cal-danger-btn',
      disabled: readOnly,
      'aria-describedby': confirmHintId,
      onclick: async () => {
        if (!confirmDelete) {
          confirmDelete = true;
          delBtnLabel.textContent = '确认删除';
          confirmHint.classList.add('is-visible');
          return;
        }
        delBtn.disabled = true;
        try {
          const scope = scopeSelect?.value || 'one';
          const r = await deleteCalendarEvent(event.id, { scope });
          modal.close();
          toast(scope === 'one' ? '已删除日程' : `已删除 ${r?.count || 0} 次`);
          await loadCalendar({ month: currentMonth, selected: selectedDate });
        } catch (err) {
          delBtn.disabled = false;
          toast(err?.message || '删除未能完成', 'error');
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
        if (readOnly) return;
        const title = titleInput.value.trim();
        if (!title) {
          titleInput.focus();
          return;
        }
        const startRaw = allDayCheck.checked ? '' : startTimeInput.value.trim();
        const endRaw = allDayCheck.checked ? '' : endTimeInput.value.trim();
        const allDay = allDayCheck.checked || !startRaw;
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
        saveBtn.disabled = true;
        try {
          if (isEdit) {
            const r = await updateCalendarEvent(event.id, payload);
            toast((r?.event?.changed || 1) > 1 ? `改了 ${r.event.changed} 次` : '日程已更新');
          } else {
            const r = await createCalendarEvent(payload);
            toast(r?.event?.series_count ? `已记入日历：${REPEAT_RULES[payload.repeat.rule]}，共 ${r.event.series_count} 次` : '已记入日历');
          }
          selectedDate = payload.date;
          currentMonth = payload.date.slice(0, 7);
          modal.close();
          await loadCalendar({ month: currentMonth, selected: selectedDate });
        } catch (err) {
          saveBtn.disabled = false;
          toast(err?.message || '保存未能完成', 'error');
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
    });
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
    const rotateLabel = el('span', {}, '重置密码');
    const rotateBtn = el('button', {
      type: 'button',
      class: 'sp-cal-nav-btn',
      disabled: readOnly,
      onclick: async () => {
        if (!confirmRotate) {
          confirmRotate = true;
          rotateLabel.textContent = '再点确认重置';
          return;
        }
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
      el('h3', { class: 'sp-cal-sync-h3' }, 'Apple 日历（iPhone / iPad / Mac 原生双向同步）'),
      el('p', { class: 'sp-cal-sync-desc' },
        '在手机和 Mac 自带的「日历」里加上这个账户，两边的日程就互相同步。',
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
          await triggerCalendarSync();
          toast('已与 Google 日历完成双向同步');
          modal.close();
          await loadCalendar({ month: currentMonth, selected: selectedDate });
        } catch (err) {
          syncNowBtn.disabled = false;
          toast(err?.message || '同步暂时未成功', 'error');
        }
      },
    }, spIcon('refresh'), el('span', {}, '立即双向同步'));

    const googleBlock = el('section', { class: 'sp-cal-sync-block' },
      el('h3', { class: 'sp-cal-sync-h3' }, 'Google 日历（双向读写同步）'),
      el('p', { class: 'sp-cal-sync-desc' },
        `上次同步：${lastSyncRel}${pendingCnt > 0 ? ` · 待推送变更 ${pendingCnt} 项` : ''}`,
      ),
      ...(gAccounts.length > 0
        ? gAccounts.map((acc) => {
          let stateText = '未开启日历权限';
          if (acc.needs_reauth) stateText = '授权已过期，请重新连接';
          else if (acc.calendar_write) stateText = '双向读写已开启';
          else if (acc.calendar) stateText = '当前仅只读（重新授权后可双向写入）';
          return el('div', { class: 'sp-cal-acct-row' },
            el('span', {}, acc.email),
            el('span', { class: 'sp-cal-marker-sub' }, stateText),
          );
        })
        : [el('p', { class: 'sp-cal-quiet-note' }, '还没连 Google 账号，到设置里连上就会自动同步。')]),
      el('div', { class: 'sp-cal-kv-v', style: 'margin-top: 4px;' },
        syncNowBtn,
        el('a', {
          href: google.reauth_path || '/#/settings?tab=mail',
          class: 'sp-cal-nav-btn',
          style: 'text-decoration: none;',
          onclick: () => modal.close(),
        }, '前往账号与授权设置 →'),
      ),
    );

    const modal = mountModalDialog({
      title: '外部日历双向同步',
      kicker: 'Apple 日历 · Google 日历',
      wide: true,
      bodyNode: el('div', { class: 'sp-cal-sync-panel' }, appleBlock, googleBlock),
    });
    wireCalDialog(modal);
  }

  function showDateGuarded(iso) {
    // 助手写了某一天的日程：翻到那个月、选中那一天；编辑弹层开着先寄存（）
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
      void loadCalendar({ month: currentMonth, selected: selectedDate });
    }
  };
  const onCalKeydown = async (e) => {
    if (!snapshot || !root.isConnected || mode !== 'month') return;
    if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey || e.isComposing) return;
    const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[e.key];
    if (!step || !mainPane.contains(document.activeElement)) return;
    if (document.querySelector('dialog[open]')) return;
    const base = selectedDate || snapshot.today;
    if (!base) return;
    e.preventDefault();
    const nextIso = addPlainDays(base, step);
    await selectDay(nextIso, nextIso.slice(0, 7) === currentMonth);
    mainPane.querySelector(`.sp-cal-cell[data-cal-date="${nextIso}"]`)?.focus();
  };
  window.addEventListener('hakoniwa:resource-changed', onResourceChanged);
  window.addEventListener('keydown', onCalKeydown);

  return {
    root,
    reveal() {
      if (!snapshot) {
        loadCalendar({ month: currentMonth, selected: selectedDate });
      }
    },
    refresh() {
      return loadCalendar({ month: currentMonth, selected: selectedDate });
    },
    showDate: showDateGuarded,
    openNewEvent(defaultDate = '') {
      openEventModal({ defaultDate: defaultDate || selectedDate || snapshot?.today || '' });
    },
    dispose() {
      window.removeEventListener('resize', onCalResize);
      window.removeEventListener('hakoniwa:resource-changed', onResourceChanged);
      window.removeEventListener('keydown', onCalKeydown);
    },
  };
}
