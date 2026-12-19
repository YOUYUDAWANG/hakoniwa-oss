// 箱庭新空间 · 复盘姿态（2026-11-15 v3）
// 1. 顶栏统一日期控制器（04:00–次日 04:00 切日 + 原生选日跳转）+ 近 14 天信号速览条（跨子页点选任意一天联动刷新）；
// 2. 「一日总览」：24h 实况光谱 + 5 项体征 KPI + 紧凑实景轨迹预览 + 全天实况时间线 + 虹夏清醒导师与 30 秒可撤销收口；
// 3. 「足迹轨迹」：Web Mercator 街道瓦片与发光矢量轨迹全画幅交互地图（步行/乘车/断续弧线、单日/7d/14d 叠印、时间轴彗星回放、停留点与录音锚点联动）+ 右栏停留与移动明细；
// 4. 「身心节律」：选中日三同心环与 Mac/手机 24h 分时柱 + 近 7/14/30 天可交互历史趋势 SVG + Apple Health 全量分类矩阵；
// 5. 「录音复盘」：渐进式左栏（初筛展示对话速览与发言占比，剖析后展开四维博弈参谋与日语先提示后展开 #974）+ 右栏音栖歌词流与 15 分钟切片章节锚点。

import { el, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { openCellarSheet } from './cellar-dialog.js';
import { createFootprintMap, openPlaceAnchorDialog, renderSavedPlaceAnchorsBlock } from './footprint-map.js';
import { createReviewBriefsView } from './review-briefs.js';
import { renderAudioTrendsDrawerView } from './review-trends-drawer.js';
import { buildThatDaySection } from './review-that-day.js';
import { reduced as reduceMotion, slideIndicator } from './motion.js';
import { isFullscreenEscape } from './space-back.js';
import {
  fetchDailyReview,
  fetchDayPage,
  fetchReviewFootprints,
  fetchReviewRhythm,
  fetchReviewSessions,
  fetchReviewSessionDetail,
  fetchReviewAudioTrends,
  bindReviewSpeaker,
  fetchReviewVoices,
  confirmReviewVoice,
  reviewVoiceClipUrl,
  applyReviewItem,
  undoReviewItem,
} from './space-api.js';
import {
  organizeReviewSession,
  mergeReviewSessions,
  splitReviewSession,
  renameReviewSession,
} from './review-ops-api.js';
import {
  buildDialogueRows,
  renderCleanNoteBar,
  renderInlineSpeakerPopover,
  renderPipelineStrip,
  renderSessionSplitMergeBar,
  renderSpeakerQuickHints,
  turnNodeMatchesIdx,
} from './review-dialogue.js';
import { createReviewDayReadFeedback, readReviewDay } from './review-day-read-feedback.js';
import { renderAudioAnalysisBody } from './review-analysis-pane.js';
import {
  buildConcentricRingsSvg,
  computePanelSig,
  createReviewDraftGuard,
  highlightTurnText,
  renderDateHeading,
  shiftIsoDate,
  shortWeekday,
  svgEl,
  syncReviewPanel,
} from './review-dom-sync.js';

// 界面上的字说人话：不写「正事场」「初筛就绪」这类内部说法（2026-11-15）
const SESSION_KIND_LABELS = {
  substantive: '对话',
  casual: '闲聊',
  monologue: '自言自语',
  noise: '杂音',
};

const STATE_LABELS = {
  pending: '待整理',
  ready: '已整理',
  reviewed: '已记下',
};
const SPEAKER_STATS_SHOWN = 5;

const RHYTHM_METRICS = [
  { id: 'screen', label: '屏幕时长', unit: '分钟', sub: 'Mac 亮屏 + 手机屏幕每日合计与 7 日均线' },
  { id: 'steps', label: '步数与距离', unit: '步', sub: 'Apple Health 每日步数（虚线基准 8,000 步）' },
  { id: 'sleep', label: '睡眠时长', unit: 'h', sub: '每日睡眠恢复时长（虚线基准 7.5h）' },
  { id: 'heart', label: '心率与 HRV', unit: 'bpm', sub: '静息心率与心率变异性（HRV ms）恢复波动' },
  { id: 'audio', label: '听觉音量', unit: 'dB', sub: '耳机音量与环境噪声暴露分贝' },
];

function normalizeReviewTab(rawTab) {
  const t = String(rawTab || '').trim().toLowerCase();
  if (t === 'footprints' || t === 'gps' || t === 'map') return 'map';
  if (t === 'briefs' || t === 'reviews' || t === 'weekly' || t === 'monthly' || t === 'making') return 'briefs';
  if (['daily', 'map', 'rhythm', 'audio', 'briefs'].includes(t)) return t;
  return 'daily';
}

export function createReviewView({
  initialDate = '',
  initialTab = 'daily',
  initialSessionId = null,
  onAskNijika = null,
  onPresenceChange = null,
} = {}) {
  let selectedDate = initialDate || '';
  let todayDate = '';
  let activeTab = normalizeReviewTab(initialTab);
  let rhythmDays = 14;
  let rhythmMetric = 'screen';
  let footprintsDays = 1;
  let selectedStopIndex = null;
  let pendingStopNameHint = '';

  let dailyData = null;
  let dayPage = null;   // 这一天定稿的日页；没定稿是 null
  let footprintsData = null;
  let rhythmData = null;
  let sessionsPack = null;
  let ribbonItems = [];
  let selectedSessionId = initialSessionId ? Number(initialSessionId) : null;
  let sessionDetail = null;
  // usable：只看清洗留下的，文字是整理过的（有标点、去了口头禅，整行「嗯」「啊」收起）；all：机器听写的原话全开（旁音变淡）
  let transcriptFilter = 'usable';
  let cleanNoteOpen = false;
  let cleanNoteDraft = '';
  let splitMergeOpen = false;
  let splitMergeBusy = false;
  let renamingTitle = false;
  let renameDraft = '';
  let peopleList = [];
  let activeAnchorTurnIdx = null;
  let activeAnchorQuote = '';
  let activeSpeakerPopover = null;
  // 行内认人 / 改名 / 认声音开着时她想切日/场次：先记着，合上后再开，别冲正在填的名字（ref ref）
  let pendingOpenTarget = null;
  let loadingSeq = 0;
  let disposed = false;
  let activeFetchCtrl = null;
  let audioTrendsOpen = false;
  let audioTrendsData = null;
  let audioTrendsLoading = false;
  // 认声音（声纹确认页）：开着时盖住场次内容；认过以后回到场次要重新取一遍
  let voicesOpen = false;
  let voicesPack = null;
  let voicesDirty = false;
  let voiceEditingId = null;
  let voiceBusyId = null;
  let voiceAudio = null;
  let voiceClipKey = '';

  let overviewMiniMapCtrl = null;
  let activeMapCtrl = null;

  function nextFetchSignal() {
    if (activeFetchCtrl) activeFetchCtrl.abort();
    activeFetchCtrl = new AbortController();
    return activeFetchCtrl.signal;
  }

  function destroyMiniMap() {
    if (overviewMiniMapCtrl) {
      overviewMiniMapCtrl.destroy();
      overviewMiniMapCtrl = null;
    }
  }

  function destroyFullMap() {
    if (activeMapCtrl) {
      activeMapCtrl.destroy();
      activeMapCtrl = null;
    }
  }

  const root = el('section', {
    class: 'sp-rev-posture',
    'aria-label': '复盘',
  });
  let sessionsListSeq = 0;
  let renderedSigs = { daily: '', map: '', rhythm: '', audio: '' };
  const resetRenderedSigs = () => { renderedSigs = { daily: '', map: '', rhythm: '', audio: '' }; };
  const draftGuard = createReviewDraftGuard(root, {
    isHoldingExtra: () => Boolean(activeSpeakerPopover) || renamingTitle || voicesOpen,
    onIdleFlush: () => {
      if (disposed) return;
      if (pendingOpenTarget && !activeSpeakerPopover && !renamingTitle && !voicesOpen) {
        flushPendingOpenTarget();
        return;
      }
      void refreshCurrentTab({ preserveAnchor: true, background: true });
    },
  });

  // ---- 顶栏：统一日期控制器 + 无障碍四页签（一日总览 · 足迹轨迹 · 身心节律 · 录音复盘） ----
  const dateHeading = el('h1', { class: 'sp-rev-date-title' }, '正在调取复盘底片…');
  const cutoffHint = el('span', { class: 'sp-rev-cutoff-note', hidden: true });

  const prevDayBtn = el('button', {
    type: 'button',
    class: 'sp-rev-nav-btn',
    'aria-label': '前一天',
    onclick: () => jumpToDate(shiftIsoDate(selectedDate || todayDate, -1)),
  }, spIcon('chevronLeft'));

  const todayBtn = el('button', {
    type: 'button',
    class: 'sp-rev-today-btn',
    onclick: () => {
      if (todayDate && selectedDate !== todayDate) jumpToDate(todayDate);
    },
  }, '今天');

  const nextDayBtn = el('button', {
    type: 'button',
    class: 'sp-rev-nav-btn',
    'aria-label': '后一天',
    onclick: () => {
      const base = selectedDate || todayDate;
      if (!base) return;
      if (todayDate && base >= todayDate) return;
      jumpToDate(shiftIsoDate(base, 1));
    },
  }, spIcon('chevronRight'));

  const datePicker = el('input', {
    type: 'date',
    class: 'sp-rev-date-picker num',
    'aria-label': '跳转到指定日期',
    onchange: (e) => {
      const v = String(e.target.value || '').trim();
      if (/^\d{4}-\d{2}-\d{2}$/.test(v) && v !== selectedDate) {
        jumpToDate(v);
      }
    },
  });

  const tabDailyBtn = el('button', {
    type: 'button',
    role: 'tab',
    id: 'sp-rev-tab-daily',
    class: 'sp-rev-tab',
    'aria-selected': String(activeTab === 'daily'),
    tabindex: activeTab === 'daily' ? '0' : '-1',
    onclick: () => setTab('daily'),
  }, '一日总览');

  const tabMapBtn = el('button', {
    type: 'button',
    role: 'tab',
    id: 'sp-rev-tab-map',
    class: 'sp-rev-tab',
    'aria-selected': String(activeTab === 'map'),
    tabindex: activeTab === 'map' ? '0' : '-1',
    onclick: () => setTab('map'),
  }, '足迹轨迹');

  const tabRhythmBtn = el('button', {
    type: 'button',
    role: 'tab',
    id: 'sp-rev-tab-rhythm',
    class: 'sp-rev-tab',
    'aria-selected': String(activeTab === 'rhythm'),
    tabindex: activeTab === 'rhythm' ? '0' : '-1',
    onclick: () => setTab('rhythm'),
  }, '身心节律');

  const audioCountBadge = el('span', { class: 'sp-rev-tab-count num', hidden: true }, '0');
  const tabAudioBtn = el('button', {
    type: 'button',
    role: 'tab',
    id: 'sp-rev-tab-audio',
    class: 'sp-rev-tab',
    'aria-selected': String(activeTab === 'audio'),
    tabindex: activeTab === 'audio' ? '0' : '-1',
    onclick: () => setTab('audio'),
  }, '录音复盘', audioCountBadge);

  const tabBriefsBtn = el('button', {
    type: 'button',
    role: 'tab',
    id: 'sp-rev-tab-briefs',
    class: 'sp-rev-tab',
    'aria-selected': String(activeTab === 'briefs'),
    tabindex: activeTab === 'briefs' ? '0' : '-1',
    onclick: () => setTab('briefs'),
  }, '阶段回顾');

  const ALL_TABS = [
    ['daily', tabDailyBtn],
    ['map', tabMapBtn],
    ['rhythm', tabRhythmBtn],
    ['audio', tabAudioBtn],
    ['briefs', tabBriefsBtn],
  ];

  const revGlider = el('span', { class: 'sp-rev-glider', 'aria-hidden': 'true' });

  const tabList = el('div', {
    class: 'sp-rev-tablist',
    role: 'tablist',
    'aria-label': '复盘维度切换',
    focusgroup: 'tablist nomemory',
    onkeydown: (e) => {
      const idx = ALL_TABS.findIndex(([k]) => k === activeTab);
      if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
        e.preventDefault();
        const nextIdx = (idx + (e.key === 'ArrowRight' ? 1 : ALL_TABS.length - 1)) % ALL_TABS.length;
        setTab(ALL_TABS[nextIdx][0], { focusTab: true });
      } else if (e.key === 'Home') {
        e.preventDefault();
        setTab('daily', { focusTab: true });
      } else if (e.key === 'End') {
        e.preventDefault();
        setTab('briefs', { focusTab: true });
      }
    },
  }, revGlider, tabDailyBtn, tabMapBtn, tabRhythmBtn, tabAudioBtn, tabBriefsBtn);

  const placeRevGlider = ({ instant = false } = {}) => {
    const active = ALL_TABS.find(([k]) => k === activeTab)?.[1];
    if (active) slideIndicator(revGlider, active, { instant, underline: true, underlineGap: 13 });
  };
  const onRevResize = () => placeRevGlider({ instant: true }), revTabRo = typeof ResizeObserver === 'function' ? new ResizeObserver(onRevResize) : null;
  revTabRo?.observe(tabList); window.addEventListener('resize', onRevResize);

  const headerBar = el('header', { class: 'sp-rev-header' },
    el('div', { class: 'sp-rev-date-cluster' },
      el('div', { class: 'sp-rev-title-stack' }, dateHeading, cutoffHint),
      el('div', { class: 'sp-rev-date-stepper' }, prevDayBtn, todayBtn, nextDayBtn, datePicker),
    ),
    tabList,
  );

  // ---- 近 14 天信号速览条（全子页共享，点任意一天切换 selectedDate） ----
  const ribbonBar = el('nav', {
    class: 'sp-rev-ribbon',
    'aria-label': '近 14 天信号速览',
  });

  // modern-web-guidance (tabs): tabpanel 自身不设 padding/border/margin/background，由内部 inner 承载
  const dailyInner = el('div', { class: 'sp-rev-panel-inner sp-rev-daily-inner' });
  const dayRead = createReviewDayReadFeedback(dailyInner);
  const dailyPanel = el('div', {
    role: 'tabpanel',
    id: 'sp-rev-panel-daily',
    'aria-labelledby': 'sp-rev-tab-daily',
    tabindex: '0',
  }, dailyInner, dayRead.root);

  const mapInner = el('div', { class: 'sp-rev-panel-inner sp-rev-map-inner' });
  const mapRead = createReviewDayReadFeedback(mapInner);
  const mapPanel = el('div', {
    role: 'tabpanel',
    id: 'sp-rev-panel-map',
    'aria-labelledby': 'sp-rev-tab-map',
    tabindex: '0',
  }, mapInner, mapRead.root);

  const rhythmInner = el('div', { class: 'sp-rev-panel-inner sp-rev-rhythm-inner' });
  const rhythmRead = createReviewDayReadFeedback(rhythmInner);
  const rhythmPanel = el('div', {
    role: 'tabpanel',
    id: 'sp-rev-panel-rhythm',
    'aria-labelledby': 'sp-rev-tab-rhythm',
    tabindex: '0',
  }, rhythmInner, rhythmRead.root);

  const audioInner = el('div', { class: 'sp-rev-panel-inner sp-rev-audio-inner' });
  const audioPanel = el('div', {
    role: 'tabpanel',
    id: 'sp-rev-panel-audio',
    'aria-labelledby': 'sp-rev-tab-audio',
    tabindex: '0',
  }, audioInner);

  const briefsCtrl = createReviewBriefsView({
    onAskNijika,
    onJumpDate: (isoDate) => {
      if (!isoDate) return;
      selectedDate = isoDate;
      setTab('daily');
    },
  });
  const briefsInner = el('div', { class: 'sp-rev-panel-inner sp-rev-briefs-inner' }, briefsCtrl.root);
  const briefsPanel = el('div', {
    role: 'tabpanel',
    id: 'sp-rev-panel-briefs',
    'aria-labelledby': 'sp-rev-tab-briefs',
    tabindex: '0',
  }, briefsInner);

  const ALL_PANELS = [
    ['daily', dailyPanel],
    ['map', mapPanel],
    ['rhythm', rhythmPanel],
    ['audio', audioPanel],
    ['briefs', briefsPanel],
  ];

  root.append(headerBar, ribbonBar, dailyPanel, mapPanel, rhythmPanel, audioPanel, briefsPanel);

  function syncTabA11y({ focusTab = false } = {}) {
    for (const [k, btn] of ALL_TABS) {
      const sel = k === activeTab;
      btn.setAttribute('aria-selected', String(sel));
      btn.tabIndex = sel ? 0 : -1;
      btn.classList.toggle('is-active', sel);
      if (sel) btn.setAttribute('focusgroupstart', '');
      else btn.removeAttribute('focusgroupstart');
      if (focusTab && sel) btn.focus();
    }
    for (const [k, panel] of ALL_PANELS) {
      if (k === activeTab) panel.removeAttribute('hidden');
      else panel.setAttribute('hidden', 'until-found');
    }
    // 身心节律自带多日趋势与多日色带，阶段回顾是跨日长文库，二者隐藏顶部 14 天条避免时间轴重复打架
    ribbonBar.hidden = activeTab === 'rhythm' || activeTab === 'briefs' || !ribbonItems.length;
    const rawCutoff = String(dailyData?.cutoff_label || '').trim();
    const isDefaultFullDay = !rawCutoff || /^00:00\s*[-–—~]\s*24:00$/.test(rawCutoff);
    cutoffHint.textContent = isDefaultFullDay ? '' : rawCutoff;
    cutoffHint.hidden = isDefaultFullDay;
    placeRevGlider();
  }

  for (const [k, panel] of ALL_PANELS) {
    panel.addEventListener('beforematch', () => {
      activeTab = k;
      syncTabA11y();
    });
  }
  syncTabA11y();

  function emitPresence() {
    if (!onPresenceChange) return;
    const subLabel = activeTab === 'daily'
      ? '一日总览'
      : (activeTab === 'map'
        ? '足迹轨迹'
        : (activeTab === 'rhythm'
          ? '身心节律'
          : (activeTab === 'briefs' ? '阶段回顾' : (sessionDetail?.title || '录音复盘'))));
    onPresenceChange({ label: `复盘 · ${subLabel}` });
  }

  function syncHeaderChrome() {
    const cur = selectedDate || todayDate;
    const wk = dailyData?.date === cur
      ? dailyData.weekday
      : (footprintsData?.date === cur
        ? footprintsData.weekday
        : (rhythmData?.date === cur ? rhythmData.weekday : ''));
    renderDateHeading(dateHeading, cur, todayDate, wk);
    todayBtn.disabled = Boolean(todayDate && cur === todayDate);
    nextDayBtn.disabled = Boolean(todayDate && cur >= todayDate);
    if (cur) datePicker.value = cur;
    if (todayDate) datePicker.max = todayDate;

    const sessCount = dailyData?.date === cur
      ? (dailyData.sessions?.items?.length || 0)
      : (sessionsPack?.date === cur
        ? (sessionsPack.sessions?.length || 0)
        : (footprintsData?.date === cur ? (footprintsData.selected_day?.session_pin_count || 0) : 0));
    if (sessCount > 0) {
      audioCountBadge.textContent = String(sessCount);
      audioCountBadge.hidden = false;
    } else {
      audioCountBadge.hidden = true;
    }
  }

  function renderSignalRibbon() {
    if (!Array.isArray(ribbonItems) || !ribbonItems.length) {
      ribbonBar.hidden = true;
      ribbonBar.replaceChildren();
      return;
    }
    ribbonBar.hidden = activeTab === 'rhythm' || activeTab === 'briefs';
    const cur = selectedDate || todayDate;
    ribbonBar.replaceChildren(
      el('span', { class: 'sp-rev-ribbon-kicker' }, '近 14 日'),
      el('div', { class: 'sp-rev-ribbon-track' },
        ...ribbonItems.map((item) => {
          const isSel = item.date === cur;
          const pct = Math.max(0, Math.min(100, Number(item.intensity_pct) || 0));
          const btn = el('button', {
            type: 'button',
            class: `sp-rev-ribbon-day${isSel ? ' is-selected' : ''}${item.is_today ? ' is-today' : ''}${pct === 0 ? ' is-empty' : ''}`,
            'data-ribbon-date': item.date,
            'aria-current': isSel ? 'date' : null,
            'aria-label': item.tooltip || item.date,
            onclick: () => jumpToDate(item.date),
          },
            el('span', { class: 'sp-rev-ribbon-wk' }, shortWeekday(item.weekday)),
            el('span', { class: 'sp-rev-ribbon-bar-wrap', 'aria-hidden': 'true' },
              el('span', {
                class: 'sp-rev-ribbon-bar',
                style: `height:${pct > 0 ? Math.max(18, pct) : 8}%`,
              }),
              item.has_gps ? el('i', { class: 'sp-rev-ribbon-gps-dot' }) : null,
              item.has_audio ? el('i', { class: 'sp-rev-ribbon-dot' }) : null,
            ),
            el('span', { class: 'sp-rev-ribbon-num num' }, item.day_num || item.label),
          );
          return btn;
        }),
      ),
    );
  }

  function ingestRibbon(pack) {
    if (Array.isArray(pack?.ribbon_14d) && pack.ribbon_14d.length) {
      ribbonItems = pack.ribbon_14d;
    } else if (Array.isArray(ribbonItems) && ribbonItems.length) {
      ribbonItems = ribbonItems.map((it) => ({ ...it, is_selected: it.date === selectedDate }));
    }
    renderSignalRibbon();
  }

  function renderActionToggleButton(actionPayload, appliedState, { label = '记下', doneLabel = '已记下 · 撤销', compact = false } = {}) {
    const isApplied = Boolean(appliedState?.active && appliedState?.butler_item_id);
    const btn = el('button', {
      type: 'button',
      class: `sp-rev-act-btn${isApplied ? ' is-applied' : ''}${compact ? ' is-compact' : ''}`,
      'data-rev-action': actionPayload.item_key || '',
      onclick: async (ev) => {
        ev.stopPropagation();
        if (disposed || btn.disabled) return;
        btn.disabled = true;
        try {
          if (isApplied) {
            if (!appliedState.can_undo) {
              toast('该条记录已不支持自动回滚');
              return;
            }
            const res = await undoReviewItem(appliedState.butler_item_id);
            if (disposed) return;
            toast(res.result || '已撤销入库');
            window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', { detail: { source: 'review' } }));
            await refreshCurrentTab({ preserveAnchor: true });
          } else {
            const res = await applyReviewItem(actionPayload);
            if (disposed) return;
            toast(res.result || '已记下');
            window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', { detail: { source: 'review' } }));
            await refreshCurrentTab({ preserveAnchor: true });
          }
        } catch (err) {
          if (!disposed) toast(err?.message || '操作未成功，请重试', 'error');
        } finally {
          if (!disposed && btn.isConnected) btn.disabled = false;
        }
      },
    }, isApplied ? doneLabel : label);
    return btn;
  }

  // =========================================================================
  // Tab 1：一日总览（首屏核心结论 + 关键 KPI + 触屏 24h 光谱 + 可折叠时间账本）
  // =========================================================================
  function renderDailyPanel() {
    destroyMiniMap();
    if (!dailyData) {
      dailyInner.replaceChildren(el('p', { class: 'sp-rev-empty-hint' }, '正在调取当日轨迹…'));
      return;
    }

    const {
      spectrum,
      kpis,
      footprints,
      reconcile,
      finance,
      mentor,
      wrapup_actions: wrapups = [],
      timeline = [],
      day_blocks: dayBlocks = [],
    } = dailyData;
    const slots = Array.isArray(spectrum?.slots) ? spectrum.slots : [];
    const segments = Array.isArray(spectrum?.segments) && spectrum.segments.length ? spectrum.segments : null;
    const placeSpans = Array.isArray(spectrum?.place_spans) ? spectrum.place_spans : [];
    const sleepSpans = Array.isArray(spectrum?.sleep_spans) ? spectrum.sleep_spans : [];
    const anchors = Array.isArray(spectrum?.session_anchors) ? spectrum.session_anchors : [];
    const hasPhonePending = Boolean(segments && segments.some((seg) => seg.phone_pending));

    const defaultSpecBits = [];
    if (sleepSpans.length) {
      defaultSpecBits.push(`睡眠 ${sleepSpans.map((sp) => `${sp.start_time}–${sp.end_time}`).join(' / ')}`);
    } else if (kpis?.sleep?.hours != null) {
      defaultSpecBits.push(`睡眠 ${kpis.sleep.display}`);
    }
    if (kpis?.mac_screen?.synced) defaultSpecBits.push(`深度创作 ${kpis.mac_screen.display}`);
    if (kpis?.phone_screen?.synced) defaultSpecBits.push(`手机 ${kpis.phone_screen.display}`);
    if (placeSpans.length) defaultSpecBits.push(`驻留 ${placeSpans.length} 处`);
    if (anchors.length) defaultSpecBits.push(`录音 ${anchors.length} 场`);
    const defaultSpecText = defaultSpecBits.join(' · ') || '00:00 – 24:00 全天节律';
    const specReadout = el('span', { class: 'sp-rev-spec-readout num', 'aria-live': 'polite' }, defaultSpecText);
    const specCursor = el('span', { class: 'sp-rev-spec-cursor', hidden: true, 'aria-hidden': 'true' });

    const trackItems = segments
      ? segments.map((seg) => {
        const showDualPhone = Number(seg.phone_pct) >= 18 && seg.track !== 'phone' && seg.track !== 'sleep' && !seg.future;
        return el('div', {
          role: 'listitem',
          class: `sp-rev-spec-seg is-${seg.track || 'rest'}${seg.idx % 4 === 0 ? ' is-hour-start' : ''}${seg.phone_live ? ' is-live' : ''}${seg.phone_pending ? ' is-phone-pending' : ''}`,
          'data-slice': String(seg.idx),
          'aria-label': seg.tooltip || `${seg.start_time}–${seg.end_time}`,
        },
          showDualPhone ? el('span', {
            class: 'sp-rev-spec-dual-phone',
            style: `height:${Math.max(24, Math.min(46, Math.round(seg.phone_pct * 0.46)))}%`,
          }) : null,
        );
      })
      : slots.map((sl) => el('div', {
        role: 'listitem',
        class: `sp-rev-spec-slot is-${sl.track || 'rest'}`,
        'data-hour': sl.hour_label,
        'aria-label': sl.tooltip || sl.hour_label,
      }));

    const trackBar = el('div', {
      class: segments ? 'sp-rev-spectrum-bar is-96' : 'sp-rev-spectrum-bar',
      role: 'list',
      'aria-label': '24 小时全景时间节律（可拖动或悬停查看各时段）',
    }, ...trackItems, specCursor);

    // 容器级触屏 + 鼠标连贯 scrub：支持手机按住左右滑动实时读出每一刻
    const scrubItems = segments || slots;
    let scrubbingPointerId = null;
    const updateScrubFromClientX = (clientX) => {
      if (!scrubItems.length) return;
      const rect = trackBar.getBoundingClientRect();
      if (!rect.width) return;
      const ratio = Math.max(0, Math.min(0.9999, (clientX - rect.left) / rect.width));
      const idx = Math.min(scrubItems.length - 1, Math.floor(ratio * scrubItems.length));
      const item = scrubItems[idx];
      if (!item) return;
      specCursor.hidden = false;
      specCursor.style.left = `${(ratio * 100).toFixed(2)}%`;
      specReadout.textContent = item.tooltip || (item.start_time ? `${item.start_time}–${item.end_time}` : item.hour_label || defaultSpecText);
    };
    const clearScrub = () => {
      scrubbingPointerId = null;
      specCursor.hidden = true;
      specReadout.textContent = defaultSpecText;
    };
    trackBar.addEventListener('pointerdown', (ev) => {
      if (ev.pointerType === 'mouse' && ev.button !== 0) return;
      scrubbingPointerId = ev.pointerId;
      try { trackBar.setPointerCapture(ev.pointerId); } catch { /* ignore */ }
      updateScrubFromClientX(ev.clientX);
    });
    trackBar.addEventListener('pointermove', (ev) => {
      if (ev.pointerType === 'mouse' || scrubbingPointerId === ev.pointerId) {
        updateScrubFromClientX(ev.clientX);
      }
    });
    trackBar.addEventListener('pointerup', (ev) => {
      if (scrubbingPointerId === ev.pointerId) clearScrub();
    });
    trackBar.addEventListener('pointercancel', clearScrub);
    trackBar.addEventListener('pointerleave', (ev) => {
      if (ev.pointerType === 'mouse' && scrubbingPointerId == null) clearScrub();
    });

    const anchorOverlay = anchors.length
      ? el('div', { class: 'sp-rev-spec-anchors' },
        ...anchors.map((a) => el('button', {
          type: 'button',
          class: `sp-rev-spec-beacon${a.flagged ? ' is-flagged' : ''}`,
          style: `left:${Math.max(0.6, Math.min(96, Number(a.offset_pct) || 0))}%;width:${Math.max(1.6, Math.min(28, Number(a.span_pct) || 2))}%`,
          'aria-label': `${a.start_time}–${a.end_time} ${a.title}（点击进入录音复盘）`,
          'data-spec-session-id': String(a.id),
          onmouseenter: () => { specReadout.textContent = `${a.start_time}–${a.end_time} · 录音：${a.title}`; },
          onmouseleave: () => { specReadout.textContent = defaultSpecText; },
          onfocus: () => { specReadout.textContent = `${a.start_time}–${a.end_time} · 录音：${a.title}`; },
          onblur: () => { specReadout.textContent = defaultSpecText; },
          onclick: () => openAudioSession(a.id),
        }, el('span', { class: 'sr-only' }, a.title))),
      )
      : null;

    const placeRail = placeSpans.length
      ? el('div', { class: 'sp-rev-place-rail', 'aria-label': '当日空间驻留时段' },
        ...placeSpans.map((ps) => el('button', {
          type: 'button',
          class: 'sp-rev-place-pin',
          onmouseenter: () => { specReadout.textContent = `${ps.start_time}–${ps.end_time} · 驻留：${ps.label}`; },
          onmouseleave: () => { specReadout.textContent = defaultSpecText; },
          onclick: () => openFootprintStop(null, ps.label),
        },
          el('em', { class: 'sp-rev-place-pin-time num' }, ps.start_time),
          el('span', {}, ps.label),
        )),
      )
      : null;

    const axisRow = el('div', { class: 'sp-rev-spec-axis num', 'aria-hidden': 'true' },
      el('span', {}, '00:00'),
      el('span', {}, '04:00'),
      el('span', {}, '08:00'),
      el('span', {}, '12:00'),
      el('span', {}, '16:00'),
      el('span', {}, '20:00'),
      el('span', {}, '24:00'),
    );

    const legendRow = el('div', { class: 'sp-rev-spec-legend' },
      el('span', { class: 'sp-rev-leg is-sleep' }, '睡眠'),
      el('span', { class: 'sp-rev-leg is-mac_deep' }, '深度创作'),
      el('span', { class: 'sp-rev-leg is-mac_light' }, '桌面常规'),
      el('span', { class: 'sp-rev-leg is-phone' }, '手机屏幕'),
      el('span', { class: 'sp-rev-leg is-place' }, '外出与移动'),
      hasPhonePending ? el('span', { class: 'sp-rev-leg is-phone-pending' }, '手机待续传') : null,
      anchors.length ? el('span', { class: 'sp-rev-leg is-beacon' }, `录音 (${anchors.length})`) : null,
    );

    const NON_REAL_TRACKS = new Set(['rest', 'untracked', 'unknown', 'future', 'pending', 'idle']);
    const hasSpectrumData = Boolean(
      sleepSpans.length
      || (kpis?.sleep?.synced && Number(kpis?.sleep?.hours) > 0)
      || kpis?.mac_screen?.synced
      || kpis?.phone_screen?.synced
      || placeSpans.length
      || anchors.length
      || (segments && segments.some((s) => s.track && !NON_REAL_TRACKS.has(s.track) && !s.future))
      || (slots && slots.some((s) => s.track && !NON_REAL_TRACKS.has(s.track))),
    );

    const spectrumSection = hasSpectrumData ? el('section', { class: 'sp-rev-spectrum-wrap' },
      el('div', { class: 'sp-rev-spec-head' },
        el('span', { class: 'sp-rev-spec-kicker' }, '24h 全景复原'),
        specReadout,
      ),
      el('div', { class: 'sp-rev-spectrum-stage' }, trackBar, anchorOverlay),
      axisRow,
      placeRail,
      legendRow,
    ) : null;

    // 只把真正采到数据的指标排成卡片；未同步项收成安静的一行说明，绝不用四个「未同步」大空框占满首屏（2026-11-27）
    const convKpi = kpis?.conversations || {
      session_count: anchors.length,
      display: `${anchors.length} 场`,
      sub: '当日录音与随身小结',
    };
    const sleepMissing = !kpis?.sleep?.synced && kpis?.sleep?.hours == null && !sleepSpans.length;
    const sleepVal = sleepMissing
      ? (kpis?.sleep?.any_body_synced ? (kpis?.sleep?.display || '无睡眠记录') : '无睡眠记录')
      : (kpis?.sleep?.display || '未同步');
    const sleepSub = sleepMissing
      ? (kpis?.sleep?.sub || '当日无睡眠记录')
      : (kpis?.sleep?.sub || '');
    const kpiDefs = [
      ['Mac 深度创作', kpis?.mac_screen?.display || '未同步', kpis?.mac_screen?.sub || '', !kpis?.mac_screen?.synced, () => setTab('rhythm')],
      ['手机屏幕', kpis?.phone_screen?.display || '未同步', kpis?.phone_screen?.sub || '', !kpis?.phone_screen?.synced, () => setTab('rhythm')],
      ['身体与睡眠', sleepVal, sleepSub, !(kpis?.sleep?.synced || kpis?.sleep?.any_body_synced), () => setTab('rhythm')],
      ['对话与小结', convKpi.display || '0 场', convKpi.sub || '', !convKpi.session_count && !convKpi.note_count, () => setTab('audio')],
      ['个人生活支出', kpis?.personal_spend?.display || '没记', kpis?.personal_spend?.sub || '',
        kpis?.personal_spend?.recorded === false,
        (kpis?.personal_spend?.recorded === false && onAskNijika) ? () => onAskNijika({
          area: '一日复盘',
          title: `${selectedDate} 的花销`,
          prompt: `${selectedDate} 我花了：`,
          focusInput: true,
        }) : null],
    ];
    const activeKpis = kpiDefs.filter(([, , , unsynced]) => !unsynced);
    const unsyncedNames = kpiDefs.filter(([lbl, , , unsynced]) => unsynced && lbl !== '对话与小结' && lbl !== '个人生活支出').map(([lbl]) => lbl.replace('身体与', '').replace(' 深度创作', ''));
    const addSpendNoteBtn = (kpis?.personal_spend?.recorded === false && onAskNijika)
      ? el('button', {
          type: 'button',
          class: 'sp-rev-quiet-act',
          onclick: () => onAskNijika({
            area: '一日复盘',
            title: `${selectedDate} 的花销`,
            prompt: `${selectedDate} 我花了：`,
            focusInput: true,
          }),
        }, '+ 补记花销')
      : null;
    const kpiStrip = activeKpis.length
      ? el('div', { class: 'sp-rev-kpi-strip' },
          ...activeKpis.map(([lbl, val, sub, , jumpFn]) => el(jumpFn ? 'button' : 'div', {
            ...(jumpFn ? { type: 'button', onclick: jumpFn } : {}),
            class: `sp-rev-kpi${jumpFn ? ' is-interactive' : ''}`,
          },
            el('span', { class: 'sp-rev-kpi-label' }, lbl),
            el('strong', { class: 'sp-rev-kpi-val num' }, val),
            el('span', { class: 'sp-rev-kpi-sub' }, sub),
          )),
        )
      : el('div', { class: 'sp-rev-kpi-strip is-compact-note' },
          el('span', { class: 'sp-rev-unsynced-inline' },
            unsyncedNames.length ? `${unsyncedNames.join(' · ')} 暂未同步` : '当日暂无设备体征采样'),
          addSpendNoteBtn,
        );

    // 轻量当日足迹摘要条（替代重复的 204px 缩略双 Canvas 地图，保留 data-fp-expand="1" 一键直达全画幅足迹）
    let footprintSummaryBlock = null;
    if (footprints?.has_gps) {
      const stopNames = (Array.isArray(footprints.stops) ? footprints.stops : [])
        .map((st) => st.name)
        .filter((nm) => nm && !nm.startsWith('停留点'))
        .slice(0, 4);
      const summaryStats = [
        footprints.distance_display || '',
        footprints.moving_minutes > 0 ? `移动 ${footprints.moving_minutes} 分钟` : '',
        footprints.stop_count > 0 ? `${footprints.stop_count} 处停留` : '',
      ].filter(Boolean).join(' · ');
      footprintSummaryBlock = el('section', { class: 'sp-rev-block sp-rev-fp-summary' },
        el('div', { class: 'sp-rev-fp-summary-copy' },
          el('span', { class: 'sp-rev-fp-summary-kicker' }, '当日足迹'),
          el('strong', { class: 'sp-rev-fp-summary-stat num' }, summaryStats || '已采集 GPS 轨迹'),
          stopNames.length ? el('span', { class: 'sp-rev-fp-summary-places' }, stopNames.join(' → ')) : null,
        ),
        el('button', {
          type: 'button',
          class: 'sp-rev-ghost-btn',
          'data-fp-expand': '1',
          onclick: () => openFootprintStop(null),
        }, '展开足迹地图 →'),
      );
    }

    const txItems = Array.isArray(finance?.items) ? finance.items : [];

    const renderCompanionItem = (comp) => {
      const cSess = comp.kind === 'session' && comp.session_id;
      const cDeliv = comp.kind === 'deliverable' && comp.deliverable_id;
      const cClick = Boolean(cSess || cDeliv);
      return el(cClick ? 'button' : 'div', {
        ...(cClick ? {
          type: 'button',
          onclick: (ev) => {
            ev.stopPropagation();
            if (cSess) openAudioSession(comp.session_id);
            else if (cDeliv) openCellarSheet({ kind: 'deliverable', id: String(comp.deliverable_id), label: comp.title, onAskNijika });
          },
        } : {}),
        class: `sp-rev-comp-row is-${comp.kind}${cClick ? ' is-clickable' : ''}`,
        ...(cSess ? { 'data-tl-session-id': String(comp.session_id) } : {}),
      },
        comp.time ? el('span', { class: 'sp-rev-comp-time num' }, comp.time) : null,
        el('span', { class: `sp-rev-tl-badge is-${comp.kind}${comp.flagged ? ' is-flagged' : ''}` }, comp.badge || (comp.kind === 'git' ? '提交' : '')),
        el('span', { class: 'sp-rev-comp-title' }, comp.title),
        comp.sub ? el('span', { class: 'sp-rev-comp-sub' }, comp.sub) : null,
        cSess ? el('span', { class: 'sp-rev-tl-jump' }, '看原话 →') : null,
        cDeliv ? el('span', { class: 'sp-rev-tl-jump' }, '看交付 →') : null,
      );
    };

    const renderCompanionsBlock = (comps) => {
      if (!comps.length) return null;
      if (comps.length <= 2) {
        return el('div', { class: 'sp-rev-comp-list' }, ...comps.map(renderCompanionItem));
      }
      const listEl = el('div', { class: 'sp-rev-comp-list' }, ...comps.slice(0, 2).map(renderCompanionItem));
      let expanded = false;
      const moreBtn = el('button', {
        type: 'button',
        class: 'sp-rev-comp-more',
        'aria-expanded': 'false',
        onclick: (ev) => {
          ev.stopPropagation();
          expanded = !expanded;
          moreBtn.setAttribute('aria-expanded', String(expanded));
          moreBtn.textContent = expanded ? '收起伴随记录' : `展开其余 ${comps.length - 2} 条`;
          listEl.replaceChildren(...(expanded ? comps : comps.slice(0, 2)).map(renderCompanionItem), moreBtn);
        },
      }, `展开其余 ${comps.length - 2} 条`);
      listEl.append(moreBtn);
      return listEl;
    };

    const timelineNode = dayBlocks.length
      ? el('div', { class: 'sp-rev-timeline sp-rev-day-ledger', role: 'list', 'aria-label': '24 小时连续时间块账本' },
        ...dayBlocks.map((blk) => {
          const isPlace = blk.kind === 'place' && blk.place_name;
          const isSession = blk.kind === 'session' && blk.session_id;
          const hasHourRef = Boolean(blk.hour_ref);
          const primaryClick = isSession
            ? () => openAudioSession(blk.session_id)
            : (isPlace
              ? () => openFootprintStop(null, blk.place_name)
              : (hasHourRef
                ? () => openCellarSheet({ kind: blk.hour_ref.kind, id: blk.hour_ref.id, label: blk.hour_ref_label || blk.title, onAskNijika })
                : null));
          const comps = Array.isArray(blk.companions) ? blk.companions : [];
          const timeRange = blk.end_time ? `${blk.start_time}–${blk.end_time}` : blk.start_time;
          const carryPrevBtn = blk.carry_prev
            ? el('button', {
              type: 'button',
              class: 'sp-rev-carry-pill is-prev',
              onclick: (ev) => {
                ev.stopPropagation();
                jumpToDate(shiftIsoDate(selectedDate || todayDate, -1));
              },
            }, `↰ ${blk.carry_prev}`)
            : null;
          const carryNextBtn = blk.carry_next
            ? el('button', {
              type: 'button',
              class: 'sp-rev-carry-pill is-next',
              onclick: (ev) => {
                ev.stopPropagation();
                const base = selectedDate || todayDate;
                if (base && (!todayDate || base < todayDate)) jumpToDate(shiftIsoDate(base, 1));
              },
            }, `↳ ${blk.carry_next}`)
            : null;
          const headLine = el(primaryClick ? 'button' : 'div', {
            ...(primaryClick ? { type: 'button', onclick: primaryClick } : {}),
            class: `sp-rev-blk-main${primaryClick ? ' is-clickable' : ''}`,
            ...(isSession ? { 'data-tl-session-id': String(blk.session_id) } : {}),
          },
            el('div', { class: 'sp-rev-tl-head' },
              el('span', { class: `sp-rev-tl-badge is-${blk.kind}` }, blk.badge),
              el('strong', { class: 'sp-rev-tl-title' }, blk.title),
              isSession ? el('span', { class: 'sp-rev-tl-jump' }, '看原话 →') : null,
              isPlace ? el('span', { class: 'sp-rev-tl-jump is-place' }, '查看轨迹 →') : null,
              hasHourRef ? el('span', { class: 'sp-rev-tl-jump is-window' }, '窗口原件 →') : null,
            ),
            blk.sub ? el('p', { class: 'sp-rev-tl-sub' }, blk.sub) : null,
          );
          return el('div', {
            role: 'listitem',
            class: `sp-rev-tl-row sp-rev-ledger-row is-${blk.kind}`,
          },
            el('div', { class: 'sp-rev-ledger-clock num' },
              el('span', { class: 'sp-rev-tl-time' }, timeRange),
              blk.duration_label ? el('small', { class: 'sp-rev-ledger-dur' }, blk.duration_label) : null,
            ),
            el('span', { class: `sp-rev-ledger-spine is-${blk.kind}`, 'aria-hidden': 'true' }),
            el('div', { class: 'sp-rev-tl-body' },
              carryPrevBtn,
              headLine,
              renderCompanionsBlock(comps),
              carryNextBtn,
            ),
          );
        }),
      )
      : (timeline.length
        ? el('div', { class: 'sp-rev-timeline', role: 'list' },
          ...timeline.map((item) => {
            const isSession = item.kind === 'session' && item.session_id;
            const isDeliv = item.kind === 'deliverable' && item.deliverable_id;
            const isPlace = item.kind === 'place';
            const clickable = Boolean(isSession || isDeliv || isPlace);
            const timeRange = item.end_time ? `${item.time}–${item.end_time}` : item.time;
            return el(clickable ? 'button' : 'div', {
              ...(clickable ? {
                type: 'button',
                onclick: () => {
                  if (isSession) openAudioSession(item.session_id);
                  else if (isPlace) openFootprintStop(null, item.title);
                  else if (isDeliv) openCellarSheet({ kind: 'deliverable', id: String(item.deliverable_id), label: item.title, onAskNijika });
                },
              } : {}),
              role: 'listitem',
              class: `sp-rev-tl-row is-${item.kind}${clickable ? ' is-clickable' : ''}`,
              ...(isSession ? { 'data-tl-session-id': String(item.session_id) } : {}),
            },
              el('span', { class: 'sp-rev-tl-time num' }, timeRange),
              el('span', { class: 'sp-rev-tl-dot', 'aria-hidden': 'true' }),
              el('div', { class: 'sp-rev-tl-body' },
                el('div', { class: 'sp-rev-tl-head' },
                  el('span', { class: `sp-rev-tl-badge is-${item.kind}${item.flagged ? ' is-flagged' : ''}` }, item.badge),
                  el('strong', { class: 'sp-rev-tl-title' }, item.title),
                  isSession ? el('span', { class: 'sp-rev-tl-jump' }, '看原话 →') : null,
                  isPlace ? el('span', { class: 'sp-rev-tl-jump is-place' }, '查看轨迹 →') : null,
                ),
                item.sub ? el('p', { class: 'sp-rev-tl-sub' }, item.sub) : null,
              ),
            );
          }),
        )
        : el('p', { class: 'sp-rev-quiet-line' }, '这一天没有记录。'));

    const hasInsight = mentor?.source !== 'deterministic' && Boolean(mentor?.headline || mentor?.body || mentor?.calibration);
    const diaryInterview = wrapups.find(w => w.payload?.kind === 'diary_interview');
    const diaryBtn = diaryInterview && onAskNijika ? el('button', {
      type: 'button',
      class: 'sp-rev-act-btn',
      onclick: () => onAskNijika({
        area: '日记采访',
        title: diaryInterview.payload.title || `${selectedDate} 日记采访`,
        prompt: diaryInterview.payload.prompt || `帮我做一下 ${selectedDate} 的日记采访，聊完再帮我整理成一篇日记。`,
        autoSend: true,
      }),
    }, '聊聊写日记') : null;
    const thatDaySection = buildThatDaySection(dayPage, {
      date: selectedDate, isToday: Boolean(dailyData.is_today), llmReady: dailyData.llm_ready !== false, onAskNijika,
      diaryAction: hasInsight ? null : diaryBtn,
      onDayPageUpdated: (nextDp, nextTecho) => {
        dayPage = (nextDp && nextDp.page) ? nextDp : (nextTecho ? { ...(dayPage || { frozen: false, date: selectedDate }), page: { ...(dayPage?.page || {}), techo: nextTecho } } : dayPage);
        renderDailyPanel();
      },
    });

    // 虹夏核心反差与收口胶囊（首屏置顶，结论先于细账）
    const refreshMentorBtn = el('button', {
      type: 'button',
      class: 'sp-rev-ghost-btn',
      onclick: async () => {
        if (disposed || refreshMentorBtn.disabled) return;
        const reqDate = selectedDate;
        const seq = ++loadingSeq;
        refreshMentorBtn.disabled = true;
        refreshMentorBtn.textContent = '正在重算…';
        try {
          const fresh = await fetchDailyReview({ date: reqDate, refresh: true, signal: nextFetchSignal() });
          if (disposed || seq !== loadingSeq || selectedDate !== reqDate) return;
          dailyData = fresh;
          ingestRibbon(dailyData);
          renderDailyPanel();
          if (fresh?.mentor_refresh_status === 'failed') toast('模型暂时不可用，当前仍显示基础汇总', 'error');
          else toast('已重新生成复盘洞察');
        } catch (err) {
          if (!disposed && err?.name !== 'AbortError') toast(err?.message || '刷新失败', 'error');
        } finally {
          if (!disposed && refreshMentorBtn.isConnected) {
            refreshMentorBtn.disabled = false;
            refreshMentorBtn.textContent = '再看一遍';
          }
        }
      },
    }, '再看一遍');

    const chatDailyBtn = onAskNijika ? el('button', {
      type: 'button',
      class: 'sp-rev-ghost-btn',
      onclick: () => onAskNijika({
        area: '一日总览',
        title: `${selectedDate} 复盘对账`,
        prompt: `基于我 ${selectedDate} 的客观轨迹（${mentor?.headline || ''}），帮我拆一下明早最该先钉死哪一件事？`,
        focusInput: true,
      }),
    }, spIcon('speak'), el('span', {}, '深聊复盘')) : null;

    const mentorCopy = hasInsight ? el('div', { class: 'sp-rev-mentor-copy' },
      el('div', { class: 'sp-rev-mentor-head' },
        el('div', { class: 'sp-rev-mentor-kicker' },
          el('span', { class: 'sp-rev-nijika-dot', 'aria-hidden': 'true' }),
          el('span', {}, '复盘洞察'),
        ),
        el('div', { class: 'sp-rev-mentor-tools' }, refreshMentorBtn, chatDailyBtn),
      ),
      el('p', { class: 'sp-rev-mentor-headline' }, mentor?.headline || ''),
      mentor?.body ? el('p', { class: 'sp-rev-mentor-body' }, mentor.body) : null,
      mentor?.calibration ? el('div', { class: 'sp-rev-calibration' },
        el('span', { class: 'sp-rev-cal-label' }, '明日校准'),
        el('p', {}, mentor.calibration),
      ) : null,
    ) : null;
    const remainingWrapups = !hasInsight && (thatDaySection || !diaryBtn)
      ? wrapups.filter(w => w !== diaryInterview) : wrapups;
    const wrapupPanel = remainingWrapups.length ? el('div', { class: `sp-rev-wrapups${hasInsight ? '' : ' is-standalone'}` },
      hasInsight ? el('span', { class: 'sp-rev-wrapups-title' }, '顺手做完') : null,
      ...remainingWrapups.map((w) => {
        const isInterview = w === diaryInterview;
        const actBtn = isInterview
          ? diaryBtn
          : renderActionToggleButton(w.payload, w.applied, { label: '记下', doneLabel: '已记下 · 撤销' });
        if (isInterview && !hasInsight) return actBtn;
        return el('div', { class: 'sp-rev-wrapup-row' },
          el('div', { class: 'sp-rev-wrapup-copy' },
            el('strong', {}, w.label),
            w.sub ? el('span', {}, w.sub) : null,
          ),
          actBtn,
        );
      }),
    ) : null;

    const factsMain = el('div', { class: 'sp-rev-daily-facts' },
      el('section', { class: 'sp-rev-block' },
        el('div', { class: 'sp-rev-block-head' },
          el('h2', { class: 'sp-rev-h2' }, '这一天'),
        ),
        timelineNode,
      ),
      footprintSummaryBlock,
    );

    const factsAside = el('aside', { class: 'sp-rev-daily-aside' },
      el('section', { class: 'sp-rev-block' },
        el('div', { class: 'sp-rev-block-head' },
          el('h2', { class: 'sp-rev-h2' }, '个人花销明细'),
          finance?.income_text ? el('span', { class: 'sp-rev-income-pill num' }, `个人入账 ${finance.income_text}`) : null,
        ),
        txItems.length
          ? el('div', {},
            el('ul', { class: 'sp-rev-line-list' },
              ...txItems.slice(0, 8).map((tx) => el('li', { class: 'sp-rev-line-item' },
                el('span', { class: 'sp-rev-line-sub' }, tx.category),
                el('span', { class: 'sp-rev-line-main' }, tx.title, tx.note ? el('em', { class: 'sp-rev-tx-note' }, ` · ${tx.note}`) : null),
                el('strong', { class: `sp-rev-tx-amt num ${tx.direction === '收入' ? 'is-in' : ''}` }, tx.amount_text),
              ))),
            txItems.length > 8 ? el('p', { class: 'sp-rev-quiet-line num' }, `共 ${txItems.length} 笔，仅展示前 8 笔`) : null)
          : el('p', { class: 'sp-rev-quiet-line' }, '当日无个人支出记录。'),
      ),
    );

    syncReviewPanel(dailyInner, [
      thatDaySection,
      mentorCopy ? el('section', { class: 'sp-rev-mentor-lead' }, mentorCopy, wrapupPanel) : wrapupPanel,
      kpiStrip,
      spectrumSection,
      el('div', { class: 'sp-rev-daily-grid' }, factsMain, factsAside),
    ], { contextKey: `daily:${selectedDate || ''}` });
    renderedSigs.daily = computePanelSig({ dailyData, dayPage });
  }

  // =========================================================================
  // Tab 2：足迹轨迹（Web Mercator 街道瓦片全画幅地图 + 右栏停留与移动明细）
  // =========================================================================
  function highlightItineraryStop(stopIdx, { panMap = true } = {}) {
    selectedStopIndex = stopIdx != null ? Number(stopIdx) : null;
    mapInner.querySelectorAll('[data-fp-stop]').forEach((btn) => {
      const isHit = selectedStopIndex != null && Number(btn.dataset.fpStop) === selectedStopIndex;
      btn.classList.toggle('is-active', isHit);
      btn.setAttribute('aria-current', isHit ? 'step' : 'false');
      if (isHit && !panMap) {
        btn.scrollIntoView({ behavior: reduceMotion() ? 'auto' : 'smooth', block: 'nearest' });
      }
    });
    if (panMap && activeMapCtrl && selectedStopIndex != null) {
      activeMapCtrl.focusStop(selectedStopIndex);
    }
  }

  async function changeFootprintsSpan(nextSpan) {
    const span = nextSpan >= 14 ? 14 : (nextSpan >= 7 ? 7 : 1);
    if (footprintsDays === span && footprintsData?.days === span) return;
    footprintsDays = span;
    await loadFootprintsData();
  }

  function renderFootprintsPanel() {
    destroyFullMap();
    if (!footprintsData) {
      mapInner.replaceChildren(el('p', { class: 'sp-rev-empty-hint' }, '正在调取空间足迹与运动轨迹…'));
      return;
    }

    const sel = footprintsData.selected_day || {};
    const overlay = footprintsData.overlay || {};
    const overlayTrails = Array.isArray(overlay.trails) ? overlay.trails : [];
    const stops = Array.isArray(sel.stops) ? sel.stops : [];
    const itinerary = Array.isArray(sel.itinerary) ? sel.itinerary : [];
    const unlocated = Array.isArray(sel.unlocated_places) ? sel.unlocated_places : [];

    if (pendingStopNameHint && stops.length) {
      const matched = stops.find((s) => s.name === pendingStopNameHint || pendingStopNameHint.includes(s.name) || s.name.includes(pendingStopNameHint));
      if (matched) selectedStopIndex = matched.index;
      pendingStopNameHint = '';
    }

    const hasOverlayVisual = footprintsDays > 1 && overlayTrails.length > 0;
    const canShowMap = Boolean(sel.has_gps || hasOverlayVisual);

    let stageNode = null;
    if (canShowMap) {
      activeMapCtrl = createFootprintMap({
        dayData: sel,
        overlayData: overlay,
        compact: false,
        activeStopIndex: selectedStopIndex,
        overlaySpan: footprintsDays,
        onChangeOverlaySpan: (sp) => changeFootprintsSpan(sp),
        onSelectStop: (st) => highlightItineraryStop(st.index, { panMap: false }),
        onSelectSession: (sid) => openAudioSession(sid),
        onSelectDate: (iso) => jumpToDate(iso),
      });
      stageNode = activeMapCtrl.root;
    } else {
      const recentGpsDay = [...ribbonItems].reverse().find((it) => it.has_gps && it.date !== selectedDate);
      stageNode = el('div', { class: 'sp-rev-fp-empty-stage' },
        el('div', { class: 'sp-rev-fp-empty-inner' },
          el('h2', { class: 'sp-rev-empty-title' }, '当日尚未同步 GPS 轨迹采样'),
          el('p', { class: 'sp-rev-quiet-line' }, '这一天没有定位记录。'),
          el('div', { class: 'sp-rev-fp-empty-actions' },
            recentGpsDay ? el('button', {
              type: 'button',
              class: 'sp-rev-act-btn',
              'data-fp-jump-recent': recentGpsDay.date,
              onclick: () => jumpToDate(recentGpsDay.date),
            }, `查看最近有轨迹的 ${recentGpsDay.label} (${recentGpsDay.weekday}) →`) : null,
            el('button', {
              type: 'button',
              class: 'sp-rev-ghost-btn',
              'data-fp-span': '7',
              onclick: () => changeFootprintsSpan(7),
            }, '叠印近 7 日轨迹'),
          ),
        ),
      );
    }

    // 右栏：无框停留与移动时间轴（Safari list-style:none 显式加 role="list" 保无障碍列表语义）
    const metaFacts = [];
    if (sel.walking_m > 0) metaFacts.push({ label: '步行', val: sel.walking_display, cls: 'is-walk' });
    if (sel.transit_m > 0) metaFacts.push({ label: '乘车', val: sel.transit_display, cls: 'is-transit' });
    if (sel.point_count > 0) metaFacts.push({ label: '轨迹点', val: `${sel.point_count}`, cls: '' });
    if (overlay.days_with_gps_14d > 0) {
      metaFacts.push({
        label: '近 14 日',
        val: `${overlay.days_with_gps_14d} 天 · ${overlay.total_distance_14d_display}`,
        cls: '',
      });
    }

    const savedAnchors = Array.isArray(footprintsData.place_anchors) ? footprintsData.place_anchors : [];
    const anchorById = new Map(savedAnchors.map((a) => [a.id, a]));
    const reloadAfterAnchor = async () => { footprintsData = null; dailyData = null; await loadFootprintsData(); };

    const itineraryNode = itinerary.length
      ? el('ol', { class: 'sp-rev-fp-itinerary', role: 'list', 'aria-label': '当日停留与移动顺序明细' },
        ...itinerary.map((item) => {
          if (item.kind === 'move') {
            return el('li', { class: `sp-rev-fp-move-li is-${item.mode || 'walking'}` },
              el('span', { class: 'sp-rev-fp-move-line', 'aria-hidden': 'true' }),
              el('span', { class: 'sp-rev-fp-move-text num' }, `${item.mode_label || '移动'} ${item.distance_display} · ${item.duration_minutes}m`));
          }
          const isSelStop = selectedStopIndex != null && Number(selectedStopIndex) === Number(item.index);
          const stopSessions = Array.isArray(item.sessions) ? item.sessions : [];
          const pinnedAnchor = item.anchor_id ? anchorById.get(item.anchor_id) : null;
          return el('li', { class: 'sp-rev-fp-stop-li', 'data-stop-li': String(item.index) },
            el('div', { class: 'sp-rev-fp-stop-row' },
              el('button', {
                type: 'button',
                class: `sp-rev-fp-stop-btn${isSelStop ? ' is-active' : ''}`,
                'data-fp-stop': String(item.index),
                'aria-current': isSelStop ? 'step' : 'false',
                onclick: () => highlightItineraryStop(item.index, { panMap: true }),
              },
                el('span', { class: 'sp-rev-fp-pin-num num' }, String(item.index)),
                el('div', { class: 'sp-rev-fp-stop-body' },
                  el('div', { class: 'sp-rev-fp-stop-top' },
                    el('strong', { class: 'sp-rev-fp-stop-name' }, item.name),
                    item.area ? el('span', { class: 'sp-rev-fp-area' }, item.area) : null,
                    item.duration_display ? el('span', { class: 'sp-rev-fp-dur num' }, item.duration_display) : null),
                  el('div', { class: 'sp-rev-fp-stop-sub num' },
                    el('span', {}, `${item.start_time}${item.end_time ? `–${item.end_time}` : ''}`),
                    item.event ? el('span', { class: 'sp-rev-fp-event' }, item.event) : null,
                    item.photo_count > 0 ? el('span', { class: 'sp-rev-fp-meta-tag' }, `照片 ${item.photo_count}`) : null))),
              el('button', {
                type: 'button',
                class: `sp-rev-fp-pin-btn${pinnedAnchor ? ' is-pinned' : ''}`,
                'data-fp-pin-stop': String(item.index),
                onclick: () => openPlaceAnchorDialog({ stop: item, anchor: pinnedAnchor, onChanged: reloadAfterAnchor }),
              }, pinnedAnchor ? '调整' : '固定')),
            stopSessions.length ? el('div', { class: 'sp-rev-fp-stop-sessions' },
              ...stopSessions.map((ss) => el('button', {
                type: 'button',
                class: 'sp-rev-fp-sess-chip',
                'data-fp-session-id': String(ss.id),
                onclick: () => openAudioSession(ss.id),
              }, `🎙 ${ss.start_time} ${ss.title}`))) : null);
        }))
      : (sel.has_gps
        ? el('p', { class: 'sp-rev-quiet-line' }, `这天一直在移动，没有停留超过 12 分钟的地方。`)
        : el('p', { class: 'sp-rev-quiet-line' }, '当日暂无带坐标的停留点明细。'));

    const overlayListBlock = (footprintsDays > 1 && overlayTrails.length > 0)
      ? el('section', { class: 'sp-rev-block' },
        el('div', { class: 'sp-rev-block-head' },
          el('h3', { class: 'sp-rev-h3' }, `叠印历史轨迹 (${overlayTrails.length} 天)`),
          el('span', { class: 'sp-rev-sub-meta' }, '点选切至该日'),
        ),
        el('ul', { class: 'sp-rev-line-list', role: 'list' },
          ...overlayTrails.slice().reverse().map((tr) => el('li', { class: 'sp-rev-line-item' },
            el('button', {
              type: 'button',
              class: 'sp-rev-fp-trail-jump',
              'data-fp-trail-date': tr.date,
              onclick: () => jumpToDate(tr.date),
            },
              el('span', { class: 'num' }, `${tr.label} ${tr.weekday}`),
              el('strong', { class: 'num' }, tr.distance_display),
            ),
          )),
        ),
      )
      : null;

    const unlocatedBlock = unlocated.length
      ? el('section', { class: 'sp-rev-block' },
        el('h3', { class: 'sp-rev-h3' }, '未附坐标的地点记录'),
        el('ul', { class: 'sp-rev-line-list', role: 'list' },
          ...unlocated.map((up) => el('li', { class: 'sp-rev-line-item' },
            el('span', { class: 'sp-rev-line-sub num' }, `${up.start_time}${up.end_time ? `–${up.end_time}` : ''}`),
            el('span', { class: 'sp-rev-line-main' }, up.name),
            up.area ? el('span', { class: 'sp-rev-line-sub' }, up.area) : null,
          )),
        ),
      )
      : null;

    const railCol = el('aside', { class: 'sp-rev-fp-rail', 'aria-label': '当日停留与移动明细' },
      metaFacts.length ? el('div', { class: 'sp-rev-fp-facts' },
        ...metaFacts.map((mf) => el('div', { class: `sp-rev-fp-fact ${mf.cls}` },
          el('span', {}, mf.label),
          el('strong', { class: 'num' }, mf.val),
        )),
      ) : null,
      el('section', { class: 'sp-rev-block' },
        el('div', { class: 'sp-rev-block-head' },
          el('h2', { class: 'sp-rev-h2' }, '停留与移动明细'),
          stops.length ? el('span', { class: 'sp-rev-sub-meta' }, '点选地名定位') : null,
        ),
        itineraryNode,
      ),
      overlayListBlock,
      renderSavedPlaceAnchorsBlock(savedAnchors, (anc) => openPlaceAnchorDialog({ anchor: anc, onChanged: reloadAfterAnchor })),
      unlocatedBlock,
    );

    mapInner.replaceChildren(
      el('div', { class: 'sp-rev-fp-grid' }, stageNode, railCol),
    );
  }

  // =========================================================================
  // Tab 3：身心节律（选中日三同心环 + 跨日 24h 作息色带 + 7/14/30d 趋势图 + 体征矩阵）
  // =========================================================================
  function buildHistoricalTrendSection(history = {}) {
    const series = Array.isArray(history?.series) ? history.series : [];
    const curMetricDef = RHYTHM_METRICS.find((m) => m.id === rhythmMetric) || RHYTHM_METRICS[0];

    const rangePills = el('div', { class: 'sp-rev-pill-group', role: 'group', 'aria-label': '历史时间跨度' },
      ...[7, 14, 30].map((dNum) => el('button', {
        type: 'button',
        class: `sp-rev-chip-btn num${rhythmDays === dNum ? ' is-active' : ''}`,
        'data-rhythm-days': String(dNum),
        'aria-pressed': String(rhythmDays === dNum),
        onclick: async () => {
          if (rhythmDays === dNum) return;
          rhythmDays = dNum;
          await loadRhythmData();
        },
      }, `近 ${dNum} 天`)),
    );

    const metricPills = el('div', { class: 'sp-rev-pill-group', role: 'group', 'aria-label': '趋势指标切换' },
      ...RHYTHM_METRICS.map((m) => el('button', {
        type: 'button',
        class: `sp-rev-chip-btn${rhythmMetric === m.id ? ' is-active' : ''}`,
        'data-rhythm-metric': m.id,
        'aria-pressed': String(rhythmMetric === m.id),
        onclick: () => {
          rhythmMetric = m.id;
          renderRhythmPanel();
        },
      }, m.label)),
    );

    const extractVal = (row) => {
      if (rhythmMetric === 'screen') return row.screen_total_minutes;
      if (rhythmMetric === 'steps') return row.steps;
      if (rhythmMetric === 'sleep') return row.sleep_hours;
      if (rhythmMetric === 'heart') return row.resting_hr;
      if (rhythmMetric === 'audio') return row.headphone_db != null && row.env_db != null ? Math.max(row.headphone_db, row.env_db) : (row.headphone_db ?? row.env_db);
      return null;
    };

    const formatRowReadout = (row) => {
      if (!row) return curMetricDef.sub;
      const prefix = `${row.date} ${row.weekday}`;
      if (rhythmMetric === 'screen') {
        if (row.screen_total_minutes == null) return `${prefix} · 屏幕数据未同步`;
        const mTxt = row.mac_minutes != null ? `Mac ${row.mac_minutes}m` : 'Mac 未同步';
        const pTxt = row.phone_minutes != null ? `手机 ${row.phone_minutes}m` : '手机未同步';
        return `${prefix} · 合计 ${row.screen_total_minutes} 分钟（${mTxt} · ${pTxt}）`;
      }
      if (rhythmMetric === 'steps') {
        if (row.steps == null) return `${prefix} · 步数未同步`;
        return `${prefix} · ${row.steps.toLocaleString()} 步${row.distance_km != null ? ` · ${row.distance_km} km` : ''}`;
      }
      if (rhythmMetric === 'sleep') {
        return row.sleep_hours != null ? `${prefix} · 睡眠 ${row.sleep_hours.toFixed(1)} 小时` : `${prefix} · 睡眠未记录`;
      }
      if (rhythmMetric === 'heart') {
        const parts = [];
        if (row.resting_hr != null) parts.push(`静息心率 ${row.resting_hr} bpm`);
        if (row.hrv_ms != null) parts.push(`HRV ${row.hrv_ms} ms`);
        return `${prefix} · ${parts.length ? parts.join(' · ') : '心率体征未同步'}`;
      }
      const aParts = [];
      if (row.headphone_db != null) aParts.push(`耳机 ${row.headphone_db} dB`);
      if (row.env_db != null) aParts.push(`环境 ${row.env_db} dB`);
      return `${prefix} · ${aParts.length ? aParts.join(' · ') : '听觉音量未记录'}`;
    };

    const selRow = series.find((r) => r.date === selectedDate) || series[series.length - 1];
    const defaultReadout = formatRowReadout(selRow);
    const liveReadout = el('p', { class: 'sp-rev-trend-readout num' }, defaultReadout);

    // SVG 交互式趋势图（点击任意日期列切换 selectedDate，顶部三环与 24h 柱状图即刻联动回溯该日）
    const W = 860;
    const H = 216;
    const padL = 42;
    const padR = 18;
    const padT = 20;
    const padB = 34;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const n = Math.max(1, series.length);
    const stepX = plotW / n;

    const validVals = series.map(extractVal).filter((v) => v != null && Number.isFinite(v));
    let minY = 0;
    let maxY = 100;
    let refVal = null;
    let refLabel = '';

    if (rhythmMetric === 'screen') {
      maxY = Math.max(240, ...(validVals.length ? validVals : [240])) * 1.12;
      refVal = 240;
      refLabel = '4h';
    } else if (rhythmMetric === 'steps') {
      maxY = Math.max(10000, ...(validVals.length ? validVals : [10000])) * 1.12;
      refVal = 8000;
      refLabel = '8k';
    } else if (rhythmMetric === 'sleep') {
      maxY = Math.max(9.5, ...(validVals.length ? validVals : [9.5]));
      refVal = 7.5;
      refLabel = '7.5h';
    } else if (rhythmMetric === 'heart') {
      minY = validVals.length ? Math.max(38, Math.min(...validVals) - 8) : 45;
      maxY = validVals.length ? Math.max(minY + 24, Math.max(...validVals) + 8) : 85;
    } else if (rhythmMetric === 'audio') {
      minY = 35;
      maxY = Math.max(85, ...(validVals.length ? validVals : [85])) * 1.05;
      refVal = 80;
      refLabel = '80dB';
    }

    const yOf = (val) => {
      const clamped = Math.max(minY, Math.min(maxY, val));
      return padT + plotH - ((clamped - minY) / Math.max(1e-6, maxY - minY)) * plotH;
    };

    const svg = svgEl('svg', {
      class: 'sp-rev-trend-svg',
      viewBox: `0 0 ${W} ${H}`,
      role: 'group',
      'aria-label': `${curMetricDef.label}近 ${n} 天趋势图（点击任意日期查看当日节律明细）`,
    });

    // 水平网格线
    for (const frac of [0, 0.5, 1]) {
      const val = minY + (maxY - minY) * frac;
      const yy = yOf(val);
      const lblTxt = rhythmMetric === 'steps' && val >= 1000
        ? `${(val / 1000).toFixed(val % 1000 === 0 ? 0 : 1)}k`
        : (rhythmMetric === 'sleep' ? `${val.toFixed(1)}` : `${Math.round(val)}`);
      svg.append(
        svgEl('line', { class: 'sp-rev-grid-line', x1: padL, y1: yy.toFixed(1), x2: W - padR, y2: yy.toFixed(1) }),
        svgEl('text', { class: 'sp-rev-axis-txt', x: padL - 8, y: (yy + 4).toFixed(1), 'text-anchor': 'end' }, lblTxt),
      );
    }

    if (refVal != null && refVal >= minY && refVal <= maxY) {
      const ry = yOf(refVal);
      svg.append(
        svgEl('line', { class: 'sp-rev-ref-line', x1: padL, y1: ry.toFixed(1), x2: W - padR, y2: ry.toFixed(1) }),
        svgEl('text', { class: 'sp-rev-ref-txt', x: W - padR, y: (ry - 5).toFixed(1), 'text-anchor': 'end' }, `基准 ${refLabel}`),
      );
    }

    const barW = Math.max(8, Math.min(26, stepX * 0.52));
    const lineSegments = [];
    let curSeg = [];
    const avgPoints = [];

    series.forEach((row, i) => {
      const cx = padL + stepX * (i + 0.5);
      const isSel = row.date === selectedDate;
      if (isSel) {
        svg.append(svgEl('rect', {
          class: 'sp-rev-sel-band',
          x: (padL + stepX * i + 2).toFixed(1),
          y: padT,
          width: Math.max(4, stepX - 4).toFixed(1),
          height: plotH,
          rx: 6,
        }));
      }

      const v = extractVal(row);
      if (rhythmMetric === 'screen' && v != null) {
        const macM = row.mac_minutes || 0;
        const phM = row.phone_minutes || 0;
        const baseBottom = padT + plotH;
        const macH = ((macM - minY) / Math.max(1e-6, maxY - minY)) * plotH;
        const phH = ((phM - minY) / Math.max(1e-6, maxY - minY)) * plotH;
        if (macH > 0.5) {
          svg.append(svgEl('rect', {
            class: `sp-rev-bar-mac${isSel ? ' is-selected' : ''}`,
            x: (cx - barW / 2).toFixed(1),
            y: (baseBottom - macH).toFixed(1),
            width: barW.toFixed(1),
            height: macH.toFixed(1),
            rx: 3,
          }));
        }
        if (phH > 0.5) {
          svg.append(svgEl('rect', {
            class: `sp-rev-bar-phone${isSel ? ' is-selected' : ''}`,
            x: (cx - barW / 2).toFixed(1),
            y: (baseBottom - macH - phH).toFixed(1),
            width: barW.toFixed(1),
            height: phH.toFixed(1),
            rx: 3,
          }));
        }
      } else if (rhythmMetric === 'audio' && (row.headphone_db != null || row.env_db != null)) {
        const halfW = Math.max(4, barW * 0.46);
        if (row.headphone_db != null) {
          const yy = yOf(row.headphone_db);
          svg.append(svgEl('rect', { class: `sp-rev-bar-metric is-audio${isSel ? ' is-selected' : ''}`, x: (cx - halfW - 1).toFixed(1), y: yy.toFixed(1), width: halfW.toFixed(1), height: Math.max(3, padT + plotH - yy).toFixed(1), rx: 2 }));
        }
        if (row.env_db != null) {
          const yy = yOf(row.env_db);
          svg.append(svgEl('rect', { class: `sp-rev-bar-phone${isSel ? ' is-selected' : ''}`, x: (cx + 1).toFixed(1), y: yy.toFixed(1), width: halfW.toFixed(1), height: Math.max(3, padT + plotH - yy).toFixed(1), rx: 2 }));
        }
      } else if ((rhythmMetric === 'steps' || rhythmMetric === 'sleep') && v != null) {
        const yy = yOf(v);
        const hBar = Math.max(3, padT + plotH - yy);
        svg.append(svgEl('rect', {
          class: `sp-rev-bar-metric is-${rhythmMetric}${isSel ? ' is-selected' : ''}`,
          x: (cx - barW / 2).toFixed(1),
          y: yy.toFixed(1),
          width: barW.toFixed(1),
          height: hBar.toFixed(1),
          rx: 3,
        }));
      }

      if (v != null) {
        curSeg.push([cx, yOf(v), row, isSel]);
      } else if (curSeg.length) {
        lineSegments.push(curSeg);
        curSeg = [];
      }

      // 7 日滚动均线（仅在该窗口至少有 2 个有效值时绘制，绝不拿 0 充数）
      const winSlice = series.slice(Math.max(0, i - 6), i + 1).map(extractVal).filter((x) => x != null);
      if (winSlice.length >= 2) {
        const avg = winSlice.reduce((a, b) => a + b, 0) / winSlice.length;
        avgPoints.push(`${cx.toFixed(1)},${yOf(avg).toFixed(1)}`);
      }

      // X 轴日期标签（30 天模式下隔 2–3 天标一次以保持呼吸感，选中日和今天始终标出）
      const showTick = n <= 14 || isSel || row.is_today || i === 0 || i === n - 1 || i % 3 === 0;
      if (showTick) {
        svg.append(svgEl('text', {
          class: `sp-rev-axis-txt${isSel ? ' is-selected' : ''}`,
          x: cx.toFixed(1),
          y: H - 10,
          'text-anchor': 'middle',
        }, row.label));
      }
    });
    if (curSeg.length) lineSegments.push(curSeg);

    if (avgPoints.length >= 2) {
      svg.append(svgEl('polyline', {
        class: 'sp-rev-ma-line',
        fill: 'none',
        points: avgPoints.join(' '),
      }));
    }

    if (rhythmMetric === 'heart') {
      for (const seg of lineSegments) {
        if (seg.length >= 2) svg.append(svgEl('polyline', { class: 'sp-rev-heart-line', fill: 'none', points: seg.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' ') }));
        for (const [x, y, , isSel] of seg) svg.append(svgEl('circle', { class: `sp-rev-heart-dot${isSel ? ' is-selected' : ''}`, cx: x.toFixed(1), cy: y.toFixed(1), r: isSel ? 5 : 3.2 }));
      }
      const hrvVals = series.map((r) => r.hrv_ms).filter((x) => x != null && Number.isFinite(x));
      if (hrvVals.length) {
        const hMin = Math.max(10, Math.min(...hrvVals) - 8);
        const hMax = Math.max(hMin + 20, Math.max(...hrvVals) + 8);
        const yHrv = (hv) => padT + plotH - ((hv - hMin) / Math.max(1e-6, hMax - hMin)) * plotH;
        const hPts = series.map((r, idx) => (r.hrv_ms != null ? [padL + stepX * (idx + 0.5), yHrv(r.hrv_ms), r.date === selectedDate] : null)).filter(Boolean);
        if (hPts.length >= 2) svg.append(svgEl('polyline', { class: 'sp-rev-ma-line', fill: 'none', 'stroke-dasharray': '4 3', points: hPts.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' ') }));
        for (const [x, y, isSel] of hPts) svg.append(svgEl('circle', { class: `sp-rev-heart-dot is-hrv${isSel ? ' is-selected' : ''}`, cx: x.toFixed(1), cy: y.toFixed(1), r: isSel ? 4.2 : 2.6, opacity: '0.8' }));
      }
    }

    // 透明全高可点击热区：鼠标滑过更新读数，点击或回车直接跳到该历史日看上方三环和 24h 明细
    series.forEach((row, i) => {
      const hit = svgEl('rect', {
        class: 'sp-rev-trend-hit',
        x: (padL + stepX * i).toFixed(1),
        y: padT,
        width: stepX.toFixed(1),
        height: plotH + 22,
        role: 'button',
        tabindex: '0',
        'aria-label': formatRowReadout(row),
        'data-trend-date': row.date,
      });
      hit.addEventListener('mouseenter', () => { liveReadout.textContent = formatRowReadout(row); });
      hit.addEventListener('mouseleave', () => { liveReadout.textContent = defaultReadout; });
      hit.addEventListener('focus', () => { liveReadout.textContent = formatRowReadout(row); });
      hit.addEventListener('blur', () => { liveReadout.textContent = defaultReadout; });
      hit.addEventListener('click', () => jumpToDate(row.date));
      hit.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          jumpToDate(row.date);
        }
      });
      svg.append(hit);
    });

    return el('section', { class: 'sp-rev-rhythm-history' },
      el('div', { class: 'sp-rev-history-toolbar' },
        el('div', { class: 'sp-rev-history-title-wrap' },
          el('h2', { class: 'sp-rev-h2' }, '身心节律历史趋势'),
          el('span', { class: 'sp-rev-sub-meta' }, '点选任意一天回溯当日节律'),
        ),
        el('div', { class: 'sp-rev-history-controls' }, metricPills, rangePills),
      ),
      liveReadout,
      validVals.length
        ? el('div', { class: 'sp-rev-rhythm-chart' }, svg)
        : el('div', { class: 'sp-rev-rhythm-chart is-empty' },
          svg,
          el('p', { class: 'sp-rev-chart-empty-note' }, `所选 ${n} 天内暂无「${curMetricDef.label}」同步样本`),
        ),
    );
  }

  function renderMultiDayStripsMatrix(history = {}) {
    const strips = Array.isArray(history?.day_strips) ? history.day_strips : [];
    const selStrip = strips.find((s) => s.date === selectedDate) || strips[strips.length - 1];
    const fmtStripSummary = (row) => {
      if (!row) return '点选任意日期回溯当天三环与体征';
      const bits = [`${row.date} ${row.weekday}`];
      if (row.sleep_window) bits.push(`睡眠 ${row.sleep_window}`);
      else if (row.sleep_hours != null) bits.push(`睡眠 ${Number(row.sleep_hours).toFixed(1)}h`);
      if (row.mac_deep_minutes != null) bits.push(`深度 ${(row.mac_deep_minutes / 60).toFixed(1)}h`);
      if (row.screen_total_minutes != null) bits.push(`亮屏 ${row.screen_total_minutes}m`);
      return bits.join(' · ');
    };
    const defaultText = fmtStripSummary(selStrip);
    const readout = el('span', { class: 'sp-rev-hourly-readout num', 'aria-live': 'polite' }, defaultText);

    if (!strips.length) {
      return el('div', { class: 'sp-rev-strips-col' },
        el('div', { class: 'sp-rev-device-head' },
          el('strong', {}, '多日 24h 作息对齐'),
          readout,
        ),
        el('p', { class: 'sp-rev-quiet-line' }, '暂无多日节律样本。'),
      );
    }

    const ordered = [...strips].reverse();
    const isCompact = ordered.length > 16;
    const rowsNode = el('div', {
      class: `sp-rev-day-strips${isCompact ? ' is-compact' : ''}`,
      role: 'list',
      'aria-label': `近 ${ordered.length} 天 24 小时作息对齐色带`,
    },
      ...ordered.map((row) => {
        const isSel = row.date === selectedDate;
        const cells = Array.isArray(row.cells) ? row.cells : [];
        const rightMeta = row.sleep_hours != null
          ? `${Number(row.sleep_hours).toFixed(1)}h`
          : (row.mac_deep_minutes != null ? `深 ${(row.mac_deep_minutes / 60).toFixed(1)}h` : '—');
        return el('button', {
          type: 'button',
          role: 'listitem',
          class: `sp-rev-strip-row${isSel ? ' is-selected' : ''}`,
          'data-strip-date': row.date,
          'aria-current': isSel ? 'date' : 'false',
          onmouseenter: () => { readout.textContent = fmtStripSummary(row); },
          onmouseleave: () => { readout.textContent = defaultText; },
          onfocus: () => { readout.textContent = fmtStripSummary(row); },
          onblur: () => { readout.textContent = defaultText; },
          onclick: () => jumpToDate(row.date),
        },
          el('span', { class: 'sp-rev-strip-date num' }, `${row.label} ${row.weekday.replace('周', '')}`),
          el('span', { class: 'sp-rev-strip-cells', 'aria-hidden': 'true' },
            ...cells.map((c) => el('span', {
              class: `sp-rev-strip-cell is-${c.track || 'rest'}`,
              onmouseenter: (ev) => {
                ev.stopPropagation();
                const cellBits = [`${row.label} ${c.hour_label}`];
                if (c.track === 'sleep') cellBits.push('睡眠');
                if (c.place) cellBits.push(`在 ${c.place}`);
                if (c.mac_minutes >= 1) cellBits.push(`Mac ${Math.round(c.mac_minutes)}m`);
                if (c.phone_minutes >= 1) cellBits.push(`手机 ${Math.round(c.phone_minutes)}m`);
                readout.textContent = cellBits.join(' · ');
              },
            })),
          ),
          el('span', { class: 'sp-rev-strip-stat num' }, rightMeta),
        );
      }),
    );

    const axis = el('div', { class: 'sp-rev-strip-axis num', 'aria-hidden': 'true' },
      el('span', {}, '00:00'),
      el('span', {}, '06:00'),
      el('span', {}, '12:00'),
      el('span', {}, '18:00'),
      el('span', {}, '24:00'),
    );

    return el('div', { class: 'sp-rev-strips-col' },
      el('div', { class: 'sp-rev-device-head' },
        el('strong', {}, `近 ${ordered.length} 天 · 24h 作息对齐`),
        readout,
      ),
      rowsNode,
      axis,
    );
  }

  function sleepAccountLine(rings) {
    const b = rings?.sleep?.breakdown;
    if (!b) return null;
    const night = b.night_hours == null ? null : Number(b.night_hours);
    const nap = Number(b.nap_hours) || 0;
    const bed = Number(b.in_bed_hours) || 0;
    const bits = [];
    if (night != null) bits.push(`夜间 ${night.toFixed(1)}h`);
    if (nap > 0) bits.push(`午睡 ${nap.toFixed(1)}h`);
    if (bed > 0) bits.push(`卧床 ${bed.toFixed(1)}h`);
    const columns = [night != null, nap > 0, bed > 0].filter(Boolean).length;
    if (columns < 2 && b.completeness !== 'in_bed_only') return null;
    if (!bits.length) return null;
    return el('p', { class: 'sp-rev-rhythm-note' }, bits.join(' · '));
  }

  function renderRhythmPanel() {
    if (!rhythmData) {
      rhythmInner.replaceChildren(el('p', { class: 'sp-rev-empty-hint' }, '正在调取身心节律与历史趋势…'));
      return;
    }

    const sel = rhythmData.selected_day || {};
    const rings = sel.rings || {};
    const vitals = Array.isArray(sel.vitals) ? sel.vitals : [];
    const history = rhythmData.history || {};
    const healthGroups = Array.isArray(history.health_groups) ? history.health_groups : [];

    // 1. 选中日上半屏：左侧三环与体征 + 右侧跨天 24h 作息对齐色带（单日连续明细统一在「一日总览」）
    const ringsCard = el('div', { class: 'sp-rev-rhythm-hero' },
      el('div', { class: 'sp-rev-rings-row' },
        buildConcentricRingsSvg(rings, sel.score_pct),
        el('div', { class: 'sp-rev-rings-legend' },
          ...['focus', 'sleep', 'walk'].map((rk) => {
            const info = rings[rk] || {};
            return el('div', { class: `sp-rev-ring-stat is-${rk}${info.measured ? '' : ' is-unsynced'}` },
              el('span', { class: 'sp-rev-ring-lbl' }, info.label || rk),
              el('strong', { class: 'num' }, info.value_display || '未测'),
              el('small', {}, info.target_display || ''),
            );
          }),
        ),
      ),
      sleepAccountLine(rings),
      // 有数据时这句只是把旁边的数字再念一遍，不放；一项都没测到时才说明
      ['focus', 'sleep', 'walk'].some((rk) => rings[rk]?.measured) ? null : el('p', { class: 'sp-rev-rhythm-note' }, sel.nijika_note || ''),
      vitals.length
        ? el('div', { class: 'sp-rev-vitals-strip' },
          ...vitals.map((v) => el('span', { class: 'sp-rev-vital-pill num' },
            el('em', {}, v.label),
            el('strong', {}, v.value),
          )),
        )
        : null,
      el('button', {
        type: 'button',
        class: 'sp-rev-ghost-btn sp-rev-jump-ledger-btn',
        onclick: () => setTab('daily'),
      }, '查看当日 24h 完整账本 →'),
    );

    const upperGrid = el('section', { class: 'sp-rev-rhythm-upper' },
      ringsCard,
      renderMultiDayStripsMatrix(history),
    );

    // 2. 历史趋势 SVG 图
    const trendSection = buildHistoricalTrendSection(history);

    // 3. Apple Health 体征矩阵：核心分组直显，其余折叠进「全部体征」减少首屏压迫
    const renderHealthGroup = (grp) => el('div', { class: 'sp-rev-health-group' },
      el('h3', { class: 'sp-rev-h3' }, grp.category),
      el('div', { class: 'sp-rev-health-grid' },
        ...grp.items.map((item) => {
          const maxV = Math.max(1e-6, Number(item.max_value) || 1);
          const defaultValText = item.day_measured
            ? item.day_display
            : (item.latest_display ? `当日未测 · 近值 ${item.latest_display}` : '当日未测');
          const valNode = el('strong', { class: 'sp-rev-hm-val num' }, defaultValText);
          return el('div', { class: `sp-rev-hm-row${item.day_measured ? '' : ' is-fallback'}` },
            el('div', { class: 'sp-rev-hm-top' },
              el('span', { class: 'sp-rev-hm-label' }, item.label),
              valNode,
            ),
            el('div', { class: 'sp-rev-hm-spark', role: 'list', 'aria-label': `${item.label}逐日微缩柱` },
              ...(item.points || []).map((pt) => {
                const hasV = pt.value != null;
                const hPct = hasV ? Math.max(18, Math.round((Number(pt.value) / maxV) * 100)) : 8;
                const labelTxt = `${pt.date} · ${hasV ? `${pt.value} ${item.unit || ''}`.trim() : '未测'}`;
                return el('button', {
                  type: 'button',
                  class: `sp-rev-hm-bar${pt.is_selected ? ' is-selected' : ''}${hasV ? '' : ' is-empty'}`,
                  'aria-label': labelTxt,
                  onmouseenter: () => { valNode.textContent = labelTxt; },
                  onmouseleave: () => { valNode.textContent = defaultValText; },
                  onfocus: () => { valNode.textContent = labelTxt; },
                  onblur: () => { valNode.textContent = defaultValText; },
                  onclick: () => jumpToDate(pt.date),
                }, el('span', { style: `height:${hPct}%` }));
              }),
            ),
            el('div', { class: 'sp-rev-hm-meta num' },
              el('span', {}, `均值 ${item.avg_display}`),
              el('span', {}, `区间 ${item.range_display}`),
            ),
          );
        }),
      ),
    );

    const primaryGroups = healthGroups.slice(0, 1);
    const extraGroups = healthGroups.slice(1);
    const extraItemCount = extraGroups.reduce((acc, g) => acc + (g.items?.length || 0), 0);

    const matrixSection = el('section', { class: 'sp-rev-health-matrix' },
      el('div', { class: 'sp-rev-block-head' },
        el('h2', { class: 'sp-rev-h2' }, '身体体征历史'),
        el('span', { class: 'sp-rev-sub-meta num' }, `${history.window_start || ''} 至 ${history.window_end || ''}`),
      ),
      healthGroups.length
        ? el('div', { class: 'sp-rev-health-groups' },
          ...primaryGroups.map(renderHealthGroup),
          extraGroups.length ? el('details', { class: 'sp-rev-health-more' },
            el('summary', {}, `全部体征（其余 ${extraGroups.length} 类 · ${extraItemCount} 项）`),
            el('div', { class: 'sp-rev-health-groups is-extra' }, ...extraGroups.map(renderHealthGroup)),
          ) : null,
        )
        : el('p', { class: 'sp-rev-quiet-line' }, '当前时间窗口暂无 Apple Health 体征数据同步。'),
    );

    syncReviewPanel(rhythmInner, [upperGrid, trendSection, matrixSection]);
    renderedSigs.rhythm = computePanelSig({ rhythmData, rhythmMetric });
  }

  // =========================================================================
  // Tab 4：录音复盘（渐进式左栏速览/四维参谋 + 30 天跨场趋势 + 右栏歌词流）
  // =========================================================================
  function focusTranscriptTurn(turnIdx, quoteAnchor = '') {
    if (turnIdx == null || turnIdx < 0) return;
    activeAnchorTurnIdx = Number(turnIdx);
    activeAnchorQuote = String(quoteAnchor || '');
    let container = audioInner.querySelector('.sp-rev-transcript');
    if (!container) return;
    const findHit = (box) => box && Array.from(box.querySelectorAll('.sp-rev-turn')).find((n) => turnNodeMatchesIdx(n, activeAnchorTurnIdx)) || null;
    if (!findHit(container) && transcriptFilter === 'usable') {
      transcriptFilter = 'all';
      renderAudioPanel();
      container = audioInner.querySelector('.sp-rev-transcript');
    }
    if (!container) return;
    let scrolled = false;
    container.querySelectorAll('.sp-rev-turn').forEach((node) => {
      const isHit = turnNodeMatchesIdx(node, activeAnchorTurnIdx);
      node.classList.toggle('is-focused', isHit);
      const textHost = node.querySelector('.sp-rev-turn-text');
      if (textHost && node._rawUtter != null) {
        const base = node._isDialogueEntry
          ? (node._shownUtter ?? node._rawUtter)
          : (isHit && activeAnchorQuote ? node._rawUtter : (node._shownUtter ?? node._rawUtter));
        textHost.replaceChildren(...(isHit ? highlightTurnText(base, activeAnchorQuote) : [base]));
      }
      if (isHit && !scrolled) { scrolled = true; node.scrollIntoView({ behavior: reduceMotion() ? 'auto' : 'smooth', block: 'center' }); }
    });
  }

  function renderAnchorJumpChip(turnIdx, quoteAnchor, turns) {
    if (turnIdx == null || turnIdx < 0) return null;
    const t = Array.isArray(turns)
      ? (turns.find((x) => Number(x.idx) === Number(turnIdx)) || turns[turnIdx])
      : null;
    if (!t) return null;
    return el('button', {
      type: 'button',
      class: 'sp-rev-anchor-chip num',
      'aria-label': `定位右侧原话：${quoteAnchor || t.text}`,
      onclick: (ev) => {
        ev.stopPropagation();
        focusTranscriptTurn(turnIdx, quoteAnchor);
      },
    }, `↗ ${t.time_label || `#${turnIdx + 1}`} 原话`);
  }

  function closeSpeakerPopover({ flush = true } = {}) {
    const was = Boolean(activeSpeakerPopover);
    activeSpeakerPopover = null;
    if (was && flush) flushPendingOpenTarget();
  }

  function toggleSpeakerPopover(target) {
    if (!target) return;
    const same = activeSpeakerPopover && activeSpeakerPopover.key === target.key;
    if (same) {
      closeSpeakerPopover({ flush: true });
    } else {
      activeSpeakerPopover = target;
    }
    renderAudioPanel();
  }

  async function submitSpeakerBind(session, body, okMsg = '', failMsg = '校准失败') {
    if (disposed) return;
    try {
      const out = await bindReviewSpeaker({ session_id: session.id, ...body });
      if (disposed || Number(selectedSessionId) !== Number(session.id)) return;
      sessionDetail = out.session;
      peopleList = out.people || peopleList;
      closeSpeakerPopover({ flush: false });
      toast(okMsg || (body.unbind ? '已解除说话人绑定' : (body.refresh_analysis ? '已校准，正在刷新复盘要点…' : '已校准说话人')));
      await refreshSessionsListOnly();
      if (!disposed) {
        renderAudioPanel();
        flushPendingOpenTarget();
      }
      if (out?.analyzing && !disposed) {
        const targetSid = session.id;
        const targetDate = selectedDate;
        for (let i = 0; i < 40; i += 1) {
          await new Promise((r) => setTimeout(r, 4000));
          if (disposed || Number(selectedSessionId) !== Number(targetSid)) return;
          const d = await fetchReviewSessionDetail(targetSid, { date: targetDate });
          if (disposed || Number(selectedSessionId) !== Number(targetSid)) return;
          if (!d?.analyzing) {
            if (d?.session) sessionDetail = d.session;
            renderAudioPanel();
            toast('复盘要点已按新名字刷新');
            break;
          }
        }
      }
    } catch (err) {
      if (!disposed) toast(err?.message || failMsg, 'error');
    }
  }

  function renderPendingActionsBlock(session, promises, peopleIncs, appliedMap, turns) {
    if (!promises.length && !peopleIncs.length) return null;
    return el('section', { class: 'sp-rev-dim-sec' },
      el('h3', { class: 'sp-rev-dim-title' }, '可以记下来的'),
      ...promises.map((pr) => el('div', {
        class: 'sp-rev-critique-row',
        onclick: () => focusTranscriptTurn(pr.turn_idx, pr.quote_anchor),
      },
        el('div', { class: 'sp-rev-row-top' },
          el('span', { class: `sp-rev-tag ${pr.direction === '我答应的' ? 'is-warn' : 'is-info'}` }, pr.direction),
          pr.due ? el('span', { class: 'sp-rev-due-lbl num' }, `截止 ${pr.due}`) : null,
          renderAnchorJumpChip(pr.turn_idx, pr.quote_anchor, turns),
        ),
        el('p', {}, pr.what),
        el('div', { class: 'sp-rev-inline-actions' },
          renderActionToggleButton({
            scope: 'session',
            session_id: session.id,
            on_date: session.on_date,
            item_key: pr.item_key,
            kind: 'promise',
            direction: pr.direction,
            what: pr.what,
            due: pr.due,
            person_id: pr.person_id,
            quote_anchor: pr.quote_anchor,
          }, appliedMap[pr.item_key], { label: '记入约定表', doneLabel: '已记约定 · 撤销', compact: true }),

          pr.due ? renderActionToggleButton({
            scope: 'session',
            session_id: session.id,
            on_date: session.on_date,
            item_key: `${pr.item_key}:sched`,
            kind: 'schedule',
            title: pr.what,
            date: pr.due,
            quote_anchor: pr.quote_anchor,
          }, appliedMap[`${pr.item_key}:sched`], { label: '排入日程', doneLabel: '已排日程 · 撤销', compact: true }) : null,
        ),
      )),

      ...peopleIncs.map((pi) => el('div', {
        class: 'sp-rev-critique-row',
        onclick: () => focusTranscriptTurn(pi.turn_idx, pi.quote_anchor),
      },
        el('div', { class: 'sp-rev-row-top' },
          el('span', { class: 'sp-rev-tag is-info' }, `往来 · ${pi.person_name}`),
          renderAnchorJumpChip(pi.turn_idx, pi.quote_anchor, turns),
        ),
        el('p', {}, pi.summary),
        pi.person_id
          ? el('div', { class: 'sp-rev-inline-actions' },
            renderActionToggleButton({
              scope: 'session',
              session_id: session.id,
              on_date: session.on_date,
              item_key: pi.item_key,
              kind: 'interaction',
              person_id: pi.person_id,
              interaction_kind: pi.kind || '见面',
              summary: pi.summary,
              quote_anchor: pi.quote_anchor,
            }, appliedMap[pi.item_key], { label: '记入往来记录', doneLabel: '已记往来 · 撤销', compact: true }),
            pi.note_append ? renderActionToggleButton({
              scope: 'session',
              session_id: session.id,
              on_date: session.on_date,
              item_key: `${pi.item_key}:note`,
              kind: 'person_note',
              person_id: pi.person_id,
              note_append: pi.note_append,
              quote_anchor: pi.quote_anchor,
            }, appliedMap[`${pi.item_key}:note`], { label: '补充档案备注', doneLabel: '已补备注 · 撤销', compact: true }) : null,
          )
          : (/^(说话人|声音|Speaker|原声记录)\s*\S{0,4}$/i.test(String(pi.person_name || '').trim())
            ? el('p', { class: 'sp-rev-quiet-line' }, '先在右边认出是谁，才能记进往来。')
            // 剖析认出了名字的新朋友：直接记成新认识的人（名字和已有人物对得上时后端会记到那个人名下）
            : el('div', { class: 'sp-rev-inline-actions' },
              renderActionToggleButton({
                scope: 'session',
                session_id: session.id,
                on_date: session.on_date,
                item_key: pi.item_key,
                kind: 'interaction',
                person_id: null,
                person_name: pi.person_name,
                interaction_kind: pi.kind || '见面',
                summary: pi.summary,
                quote_anchor: pi.quote_anchor,
              }, appliedMap[pi.item_key], { label: '记下这个人', doneLabel: '已记下 · 撤销', compact: true }),
            )),
      )),
    );
  }

  // ---------- 认声音（2026-11-15 声纹第二期）----------
  // 每个还没认的声音放三段，点一下是谁；认过以后别的场次里同一个声音自己带上名字。

  function fmtVoiceSpan(seconds) {
    const sec = Number(seconds) || 0;
    return sec >= 90 ? `${Math.round(sec / 60)} 分钟` : `${Math.round(sec)} 秒`;
  }

  function syncVoiceClipButtons(state = '') {
    audioInner.querySelectorAll('[data-voice-clip]').forEach((btn) => {
      const on = btn.dataset.voiceClip === voiceClipKey;
      btn.classList.toggle('is-playing', on && state === 'playing');
      btn.classList.toggle('is-loading', on && state === 'loading');
      btn.setAttribute('aria-pressed', String(on && state !== ''));
    });
  }

  function stopVoiceClip() {
    if (voiceAudio) {
      voiceAudio.pause();
      voiceAudio.removeAttribute('src');
    }
    voiceClipKey = '';
    syncVoiceClipButtons('');
  }

  function toggleVoiceClip(clip) {
    const key = `${clip.chunk}#${clip.seq}`;
    if (voiceClipKey === key) {
      stopVoiceClip();
      return;
    }
    if (!voiceAudio) {
      voiceAudio = new Audio();
      voiceAudio.preload = 'none';
      voiceAudio.addEventListener('playing', () => syncVoiceClipButtons('playing'));
      voiceAudio.addEventListener('ended', () => stopVoiceClip());
      voiceAudio.addEventListener('error', () => {
        if (!voiceClipKey) return;
        stopVoiceClip();
        toast('这一段没取到，换一段听听', 'error');
      });
    }
    voiceClipKey = key;
    syncVoiceClipButtons('loading');      // 录音是从网盘现取的，头一段要等两三秒
    voiceAudio.src = reviewVoiceClipUrl(clip);
    voiceAudio.play().catch(() => {});
  }

  async function openVoices() {
    if (disposed) return;
    voicesOpen = true;
    voiceEditingId = null;
    renderAudioPanel();
    try {
      const pack = await fetchReviewVoices();
      if (disposed || !voicesOpen) return;
      voicesPack = pack;
      peopleList = voicesPack.people || peopleList;
      if (sessionsPack) sessionsPack.voices_pending = voicesPack.pending;
    } catch (err) {
      if (disposed) return;
      toast(err?.message || '声音没取到', 'error');
      voicesOpen = false;
    }
    if (!disposed) renderAudioPanel();
  }

  function closeVoices() {
    stopVoiceClip();
    voicesOpen = false;
    voiceEditingId = null;
    if (voicesDirty) {
      voicesDirty = false;
      loadAudioData(selectedSessionId);     // 认过以后场次里的名字变了，重新取
    } else {
      renderAudioPanel();
    }
    // 合上认声音：放开她寄存的切日/场次（ref）
    flushPendingOpenTarget();
  }

  async function answerVoice(voice, payload, said) {
    if (voiceBusyId || disposed) return;
    voiceBusyId = voice.id;
    renderAudioPanel();
    try {
      const out = await confirmReviewVoice(voice.id, payload);
      if (disposed) return;
      voicesPack = out;
      peopleList = out.people || peopleList;
      if (sessionsPack) sessionsPack.voices_pending = out.pending;
      voicesDirty = true;
      voiceEditingId = null;
      stopVoiceClip();
      toast(said);
    } catch (err) {
      if (!disposed) toast(err?.message || '没记上', 'error');
    } finally {
      voiceBusyId = null;
      if (!disposed) renderAudioPanel();
    }
  }

  function voiceKnownLabel(v) {
    if (v.kind === 'self') return '我';
    if (v.kind === 'nonspeech') return `${v.name || '环境声'} · 不算人声`;
    if (v.kind === 'person') return v.name || v.code;
    if (v.mixed) return `${v.code} · 多人混着说`;
    return `${v.name || v.code} · 不认识`;
  }

  function renderVoiceRow(v) {
    const busy = voiceBusyId === v.id;
    const days = Array.isArray(v.days) ? v.days : [];
    const clips = Array.isArray(v.clips) ? v.clips : [];
    const nameInput = el('input', {
      type: 'text',
      class: 'sp-rev-input sp-rev-voice-name',
      placeholder: '是谁，写个名字',
      list: 'sp-rev-voice-people',
      'aria-label': `${v.code} 是谁`,
      disabled: busy,
    });
    const sayPerson = () => {
      const typed = nameInput.value.trim();
      if (!typed) {
        nameInput.focus();
        return;
      }
      const hit = peopleList.find((p) => p.name === typed);
      answerVoice(v, hit ? { as: 'person', person_id: hit.id } : { as: 'person', new_person_name: typed }, `记下了，${v.code} 是${typed}`);
    };
    nameInput.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' && !ev.isComposing && ev.keyCode !== 229) {
        ev.preventDefault();
        sayPerson();
      }
    });
    const pick = (label, payload, said, lead = false) => el('button', {
      type: 'button',
      class: `sp-rev-voice-pick${lead ? ' is-lead' : ''}`,
      disabled: busy,
      onclick: () => answerVoice(v, payload, said),
    }, label);
    const sg = v.pending ? v.suggest : null;
    return el('li', { class: `sp-rev-voice${busy ? ' is-busy' : ''}`, 'data-voice-id': String(v.id) },
      el('div', { class: 'sp-rev-voice-id' },
        el('strong', { class: 'num' }, v.pending ? v.code : voiceKnownLabel(v)),
        el('span', { class: 'num' }, [fmtVoiceSpan(v.seconds), days.length > 3 ? `${days[0]} 起 ${days.length} 天` : days.join('、')].filter(Boolean).join(' · ')),
      ),
      el('div', { class: 'sp-rev-voice-clips' },
        ...(clips.length
          ? clips.map((c) => el('button', {
            type: 'button',
            class: 'sp-rev-voice-clip',
            'data-voice-clip': `${c.chunk}#${c.seq}`,
            'aria-pressed': 'false',
            'aria-label': `听这一段（${c.seconds} 秒）`,
            onclick: () => toggleVoiceClip(c),
          },
            el('span', { class: 'sp-rev-voice-knob', 'aria-hidden': 'true' }, spIcon('play'), spIcon('pause')),
            el('span', { class: 'sp-rev-voice-text' }, c.text || '（这一句没有转出字）'),
            el('span', { class: 'sp-rev-voice-at num' }, c.at || ''),
          ))
          : [el('span', { class: 'sp-rev-voice-noclip' }, '没有能放的片段')]),
      ),
      el('div', { class: 'sp-rev-voice-ask' },
        sg ? pick(sg.as === 'self' ? '像你，是我' : `是${sg.name}`,
          sg.as === 'self' ? { as: 'self' } : { as: 'person', person_id: sg.person_id },
          sg.as === 'self' ? `记下了，${v.code} 是你` : `记下了，${v.code} 是${sg.name}`, true) : null,
        v.kind === 'self' ? null : pick('是我', { as: 'self' }, `记下了，${v.code} 是你`),
        el('span', { class: 'sp-rev-voice-who' },
          nameInput,
          el('button', { type: 'button', class: 'sp-rev-voice-pick', disabled: busy, onclick: sayPerson }, '是这个人'),
        ),
        v.kind === 'nonspeech' ? null : pick('环境声或广播', { as: 'noise' }, `${v.code} 记成环境声，以后先收起`),
        // 好几个人同时说话、或两个人的对话并成了一个声音：不是哪一个人，话留着，只是不安名字
        v.mixed ? null : pick('多人混着说', { as: 'mixed' }, `${v.code} 记成多人混着说，话照旧留着`),
        v.pending ? pick('不认识', { as: 'unknown' }, `${v.code} 先留着编号，不再问`) : null,
      ),
    );
  }

  function renderVoicePanel() {
    if (!voicesPack) return el('p', { class: 'sp-rev-empty-hint' }, '正在取声音…');
    const voices = Array.isArray(voicesPack.voices) ? voicesPack.voices : [];
    const pending = voices.filter((v) => v.pending);
    const known = voices.filter((v) => !v.pending);
    return el('section', { class: 'sp-rev-voices', 'aria-label': '认声音' },
      el('datalist', { id: 'sp-rev-voice-people' }, ...peopleList.map((p) => el('option', { value: p.name }))),
      el('div', { class: 'sp-rev-voices-head' },
        el('h3', {}, pending.length ? `${pending.length} 个声音还没认` : '声音都认过了'),
        el('button', { type: 'button', class: 'sp-rev-voices-back', onclick: closeVoices }, '回到场次'),
      ),
      pending.length
        ? el('p', { class: 'sp-rev-quiet-line' }, '听一段，点一下是谁。认过以后，别的场次里同一个声音会自己带上名字。')
        : null,
      pending.length ? el('ul', { class: 'sp-rev-voice-list' }, ...pending.map(renderVoiceRow)) : null,
      known.length
        ? el('details', { class: 'sp-rev-voices-known', open: !pending.length || known.some((v) => v.id === voiceEditingId) },
          el('summary', {}, `认过的 ${known.length} 个`),
          el('ul', { class: 'sp-rev-voice-list is-known' },
            ...known.map((v) => (v.id === voiceEditingId
              ? renderVoiceRow(v)
              : el('li', { class: 'sp-rev-voice is-known', 'data-voice-id': String(v.id) },
                el('div', { class: 'sp-rev-voice-id' },
                  el('strong', {}, voiceKnownLabel(v)),
                  el('span', { class: 'num' }, [v.code, v.seconds ? fmtVoiceSpan(v.seconds) : ''].filter(Boolean).join(' · ')),
                ),
                el('button', {
                  type: 'button',
                  class: 'sp-rev-voices-back',
                  onclick: () => { voiceEditingId = v.id; renderAudioPanel(); },
                }, '改'),
              ))),
          ),
        )
        : null,
    );
  }

  async function toggleAudioTrends() {
    if (disposed) return;
    audioTrendsOpen = !audioTrendsOpen;
    if (audioTrendsOpen && !audioTrendsData && !audioTrendsLoading) {
      audioTrendsLoading = true;
      renderAudioPanel();
      try {
        const res = await fetchReviewAudioTrends(30);
        if (disposed) return;
        audioTrendsData = res;
      } catch (err) {
        if (!disposed) toast(err?.message || '读取跨场趋势失败', 'error');
      } finally {
        audioTrendsLoading = false;
        if (!disposed) renderAudioPanel();
      }
      return;
    }
    renderAudioPanel();
  }

  function renderAudioTrendsDrawer() {
    return renderAudioTrendsDrawerView({
      el,
      open: audioTrendsOpen,
      loading: audioTrendsLoading,
      data: audioTrendsData,
      onOpenSession: ({ date, sessionId }) => openTarget({ date, tab: 'audio', sessionId }),
    });
  }

  function getTalkContext() {
    const shown = activeTab === 'audio' && audioInner.querySelector('[data-review-session]')?.dataset;
    const sessionTag = shown?.reviewDate === selectedDate ? shown.reviewSession : '';
    const tag = [selectedDate, activeTab, sessionTag ? `录音#${sessionTag}` : ''].filter(Boolean).join(' · ');
    return { area: '复盘', title: tag ? `复盘 · ${tag}` : '复盘', scope: { area: 'review', object: tag } };
  }

  function renderAudioPanel() {
    const activeSessions = Array.isArray(sessionsPack?.sessions) ? sessionsPack.sessions : [];
    const noiseSessions = Array.isArray(sessionsPack?.noise_sessions) ? sessionsPack.noise_sessions : [];
    const voicesPending = Number(sessionsPack?.voices_pending || 0);
    const pipelineStrip = renderPipelineStrip(el, sessionsPack?.pipeline);

    const sessionPills = el('div', { class: 'sp-rev-session-strip' },
      ...activeSessions.map((s) => {
        const isSel = sessionDetail && Number(sessionDetail.id) === Number(s.id);
        return el('button', {
          type: 'button',
          class: `sp-rev-session-pill${isSel ? ' is-active' : ''}${s.flagged ? ' is-flagged' : ''}`,
          'data-session-pill': String(s.id),
          onclick: () => selectSession(s.id, s.session_key),
        },
          el('span', { class: 'sp-rev-sp-time num' }, `${s.start_time}–${s.end_time}`),
          el('strong', { class: 'sp-rev-sp-title' }, s.title),
          el('span', { class: `sp-rev-sp-state is-${s.review_state} num` }, `${s.duration_minutes}m · ${STATE_LABELS[s.review_state] || '待看'}`),
        );
      }),
      noiseSessions.length
        ? el('details', { class: 'sp-rev-noise-fold' },
          el('summary', {}, `环境碎片段 (${noiseSessions.length} 处已折叠)`),
          el('ul', { class: 'sp-rev-noise-list' },
            ...noiseSessions.map((ns) => el('li', {},
              el('button', {
                type: 'button',
                class: `sp-rev-noise-item-btn${sessionDetail && Number(sessionDetail.id) === Number(ns.id) ? ' is-active' : ''}`,
                'data-noise-session-id': String(ns.id),
                onclick: () => selectSession(ns.id, ns.session_key),
              }, `${ns.start_time} ${ns.title}（${ns.char_count} 字）`),
            )),
          ),
        )
        : null,
      el('button', {
        type: 'button',
        class: `sp-rev-voice-entry${audioTrendsOpen ? ' is-active' : ''}`,
        'data-audio-trends-btn': '1',
        'aria-pressed': String(audioTrendsOpen),
        onclick: () => void toggleAudioTrends(),
      }, '近 30 天趋势'),
      // 认声音的入口：有没认的声音才亮；都认过了只留一个安静的字
      sessionsPack && sessionsPack.voices_pending != null
        ? el('button', {
          type: 'button',
          class: `sp-rev-voice-entry${voicesPending ? ' has-pending' : ''}${voicesOpen ? ' is-active' : ''}`,
          'data-voice-entry': '1',
          'aria-pressed': String(voicesOpen),
          onclick: () => (voicesOpen ? closeVoices() : openVoices()),
        }, voicesPending ? `${voicesPending} 个声音等你认` : '认过的声音')
        : null,
    );

    if (voicesOpen) {
      renderedSigs.audio = '';
      syncReviewPanel(audioInner, [sessionPills, renderVoicePanel()], { contextKey: `voices:${selectedDate || ''}` });
      return;
    }

    const trendsDrawer = renderAudioTrendsDrawer();

    if (!activeSessions.length && !sessionDetail) {
      syncReviewPanel(audioInner, [
        sessionPills,
        ...(pipelineStrip ? [pipelineStrip] : []),
        ...(trendsDrawer ? [trendsDrawer] : []),
        el('div', { class: 'sp-rev-empty-stage' },
          el('p', { class: 'sp-rev-empty-title' }, '这一天没有进入复盘的有效对话录音'),
          el('p', { class: 'sp-rev-quiet-line' },
            noiseSessions.length
              ? `仅检测到 ${noiseSessions.length} 段零碎的环境声，点上方折叠条可预览或捞回。`
              : '手表或手机的录音传上来后，会自动分成一场一场。'),
        ),
      ], { contextKey: `empty:${selectedDate || ''}` });
      return;
    }

    if (!sessionDetail) {
      syncReviewPanel(audioInner, [
        sessionPills,
        ...(pipelineStrip ? [pipelineStrip] : []),
        ...(trendsDrawer ? [trendsDrawer] : []),
        el('p', { class: 'sp-rev-empty-hint' }, '正在打开…'),
      ], { contextKey: `loading:${selectedDate || ''}:${selectedSessionId || ''}` });
      return;
    }

    const s = sessionDetail;
    const analysis = s.analysis || {};
    const turns = Array.isArray(s.turns) ? s.turns : [];
    const chapters = Array.isArray(s.chapters) ? s.chapters : [];
    const appliedMap = s.applied_items || {};
    const fd = analysis.four_dimensions || {};
    const myExpr = fd.my_expression || {};
    const isLlm = analysis.source === 'llm_verified';
    const isNoise = s.session_kind === 'noise';

    const anchoredTurnIndices = new Set();
    const collectIdx = (arr) => (Array.isArray(arr) ? arr.forEach((x) => { if (x?.turn_idx != null) anchoredTurnIndices.add(Number(x.turn_idx)); }) : null);
    collectIdx(analysis.conclusions);
    collectIdx(analysis.monologue_outline);
    collectIdx(analysis.open_questions);
    if (myExpr.conclusion_first?.turn_idx != null) anchoredTurnIndices.add(Number(myExpr.conclusion_first.turn_idx));
    collectIdx(myExpr.hedging_and_fillers);
    collectIdx(myExpr.ja_corrections);
    collectIdx(fd.my_gaps?.items);
    collectIdx(fd.counterparty_gaps?.items);
    collectIdx(fd.info_analysis?.facts);
    collectIdx(fd.info_analysis?.verify);
    collectIdx(analysis.promises);
    collectIdx(analysis.people_increments);

    const cleanMeta = s.clean || {};
    const cleanReady = Boolean(cleanMeta.ready);
    const fullyOrganized = cleanReady && isLlm;
    const organizeLabel = isNoise ? '捞回并整理' : (fullyOrganized ? '重新整理' : '整理这场');

    const runOrganizeSession = async ({ force = false, note = '', rescue = false } = {}) => {
      if (disposed || organizeBtn.disabled) return;
      const targetSid = s.id;
      const targetDate = selectedDate;
      organizeBtn.disabled = true;
      organizeBtn.textContent = '正在整理对话…';
      try {
        let out = await organizeReviewSession(targetSid, { force, note, rescue });
        if (disposed || Number(selectedSessionId) !== Number(targetSid)) return;
        if (out?._fixture_organized) {
          s.session_kind = 'substantive';
          s.analysis_source = 'llm_verified';
          s.review_state = s.review_state === 'pending' ? 'ready' : s.review_state;
          if (!s.analysis || s.analysis.source !== 'llm_verified') {
            s.analysis = { ...(s.analysis || {}), source: 'llm_verified', scene_profile: 'negotiation', scene_label: '商务博弈' };
          }
          if (note) s.clean = { ...(s.clean || {}), ready: true, source: 'llm_clean', note };
          if (sessionsPack && rescue) {
            sessionsPack.noise_sessions = (sessionsPack.noise_sessions || []).filter((x) => Number(x.id) !== Number(targetSid));
            if (!(sessionsPack.sessions || []).some((x) => Number(x.id) === Number(targetSid))) {
              sessionsPack.sessions = [...(sessionsPack.sessions || []), s];
            }
          }
          cleanNoteOpen = false;
          renderAudioPanel();
          toast(rescue ? '已捞回并完成整理' : '对话与复盘要点已同步更新');
          return;
        }
        if (out?.status === 'organizing') {
          toast('正在后台整理对话并提炼要点，完成后自动刷新');
          for (let i = 0; i < 75; i += 1) {
            await new Promise((r) => setTimeout(r, 4000));
            if (disposed || Number(selectedSessionId) !== Number(targetSid)) return;
            const d = await fetchReviewSessionDetail(targetSid, { date: targetDate });
            if (disposed || Number(selectedSessionId) !== Number(targetSid)) return;
            if (d?.organizing) {
              if (organizeBtn.isConnected) {
                organizeBtn.textContent = d.organize_stage === 'analyzing' ? '正在提炼要点…' : '正在整理对话…';
              }
              continue;
            }
            out = d;
            break;
          }
          if (out?.status === 'organizing') throw new Error('整理还在后台运行，稍后再打开看看');
        }
        if (out?.session) sessionDetail = out.session;
        peopleList = out?.people || peopleList;
        // 尊重用户手动选中的「全部原话」视角，后台整理完成后不强行切回「整理后」
        if (transcriptFilter !== 'all') transcriptFilter = 'usable';
        cleanNoteOpen = false;
        await refreshSessionsListOnly();
        if (disposed || Number(selectedSessionId) !== Number(targetSid)) return;
        renderAudioPanel();
        toast(out?.note || (rescue ? '已捞回并完成整理' : '对话与复盘要点已更新'));
      } catch (err) {
        if (!disposed) toast(err?.message || '整理暂未完成', 'error');
        if (!disposed && organizeBtn.isConnected) {
          organizeBtn.disabled = false;
          organizeBtn.textContent = organizeLabel;
        }
      }
    };

    const organizeBtn = el('button', {
      type: 'button',
      class: `sp-rev-primary-btn${fullyOrganized && !isNoise ? ' is-secondary' : ''}`,
      'data-rev-organize-btn': '1',
      onclick: () => runOrganizeSession({ force: fullyOrganized || isNoise, note: cleanNoteDraft, rescue: isNoise }),
    }, organizeLabel);

    const askSessionBtn = onAskNijika ? el('button', {
      type: 'button',
      class: 'sp-rev-ghost-btn',
      onclick: () => onAskNijika({
        ...getTalkContext(), area: '录音复盘', title: s.title, focusInput: true,
        prompt: `关于「${s.title}」（${s.start_time}–${s.end_time}）这场对话，帮我推演下一步怎么跟进最稳妥？`,
      }),
    }, spIcon('speak'), el('span', {}, '聊聊这场')) : null;

    const commitRename = async (nextTitle) => {
      if (disposed) return;
      const targetSid = s.id;
      try {
        const out = await renameReviewSession(targetSid, nextTitle);
        if (disposed || Number(selectedSessionId) !== Number(targetSid)) return;
        if (out?._fixture_renamed) {
          s.title = out.title || s.title;
          s.title_manual = Boolean(out.title);
          if (sessionsPack?.sessions) {
            sessionsPack.sessions = sessionsPack.sessions.map((x) => (Number(x.id) === Number(targetSid) ? { ...x, title: s.title } : x));
          }
        } else if (out?.session) {
          sessionDetail = out.session;
          await refreshSessionsListOnly();
        }
        renamingTitle = false;
        renameDraft = '';
        renderAudioPanel();
        flushPendingOpenTarget();
        toast(nextTitle.trim() ? '标题已更新' : '已恢复自动标题');
      } catch (err) {
        if (!disposed) toast(err?.message || '修改标题失败', 'error');
      }
    };

    const titleEl = renamingTitle
      ? el('div', { class: 'sp-rev-title-edit' },
        el('input', {
          type: 'text',
          class: 'sp-rev-input sp-rev-title-input',
          value: renameDraft,
          placeholder: '输入新标题，留空恢复自动标题',
          oninput: (ev) => { renameDraft = ev.target.value; },
          onkeydown: (ev) => {
            if (ev.key === 'Enter' && !ev.isComposing && ev.keyCode !== 229) { ev.preventDefault(); commitRename(renameDraft); }
            if (ev.key === 'Escape') { if (isFullscreenEscape(ev)) ev.preventDefault(); renamingTitle = false; renderAudioPanel(); flushPendingOpenTarget(); }
          },
        }),
        el('button', { type: 'button', class: 'sp-rev-act-btn is-compact', onclick: () => commitRename(renameDraft) }, '保存'),
        el('button', { type: 'button', class: 'sp-rev-act-btn is-compact is-applied', onclick: () => { renamingTitle = false; renderAudioPanel(); flushPendingOpenTarget(); } }, '取消'),
      )
      : el('div', { class: 'sp-rev-title-row' },
        el('h2', {
          class: 'sp-rev-session-title',
          title: '点击修改标题',
          onclick: () => { renamingTitle = true; renameDraft = s.title || ''; renderAudioPanel(); },
        }, s.title),
      );

    titleEl.dataset.reviewSession = String(s.id);
    titleEl.dataset.reviewDate = s.on_date || selectedDate;
    const leftBodyNodes = renderAudioAnalysisBody({
      el,
      toast,
      session: s,
      turns,
      appliedMap,
      focusTranscriptTurn,
      renderAnchorJumpChip,
      renderActionToggleButton,
      renderPendingActionsBlock,
      speakerStatsShown: SPEAKER_STATS_SHOWN,
    });

    const leftPane = el('div', { class: 'sp-rev-critique-pane' },
      el('div', { class: 'sp-rev-session-head' },
        el('div', { class: 'sp-rev-session-head-copy' },
          el('div', { class: 'sp-rev-session-meta' },
            el('span', { class: 'sp-rev-kind-pill' }, s.scene_label || SESSION_KIND_LABELS[s.session_kind] || '对话'),
            s.place ? el('span', { class: 'sp-rev-place-lbl' }, s.place) : null,
            el('span', { class: 'sp-rev-place-lbl num' }, `${s.start_time}–${s.end_time} · ${s.duration_minutes}m${s.chunk_count > 1 ? ` · ${s.chunk_count} 段` : ''}`),
            s.ja_active ? el('span', { class: 'sp-rev-ja-badge' }, `日语 ${Math.round((s.ja_ratio || 0) * 100)}%`) : null,
          ),
          titleEl,
        ),
        el('div', { class: 'sp-rev-session-actions' }, organizeBtn, askSessionBtn),
      ),
      ...leftBodyNodes,
    );

    // 右栏：极简工具条 + 音栖歌词流式原话剧本（点击人名原地认人）
    const chapterByTurn = new Map(chapters.map((ch) => [Number(ch.turn_idx), ch]));
    const chapterJumpBar = chapters.length > 1
      ? el('div', { class: 'sp-rev-chapter-strip' },
        ...chapters.map((ch) => el('button', {
          type: 'button',
          class: `sp-rev-chapter-chip num${ch.flagged ? ' is-flagged' : ''}`,
          onclick: () => focusTranscriptTurn(ch.turn_idx, ''),
        }, `片段 ${ch.index} · ${ch.label}`)),
      )
      : null;

    const switchTranscriptFilter = (nextFilter) => {
      if (transcriptFilter === nextFilter) return;
      const prevBox = audioInner.querySelector('.sp-rev-transcript');
      const prevScrollTop = prevBox ? prevBox.scrollTop : 0;
      let anchorTurn = null;
      if (prevBox && prevScrollTop > 12) {
        const boxTop = prevBox.getBoundingClientRect().top;
        for (const rowEl of prevBox.querySelectorAll('.sp-rev-turn')) {
          if (rowEl.getBoundingClientRect().bottom >= boxTop + 4) {
            anchorTurn = rowEl.dataset.turnIdx;
            break;
          }
        }
      }
      transcriptFilter = nextFilter;
      renderAudioPanel();
      requestAnimationFrame(() => {
        const nextBox = audioInner.querySelector('.sp-rev-transcript');
        if (!nextBox) return;
        const found = anchorTurn != null ? nextBox.querySelector(`.sp-rev-turn[data-turn-idx="${anchorTurn}"]`) : null;
        if (found) found.scrollIntoView({ behavior: 'instant', block: 'start' });
        else if (prevScrollTop > 0) nextBox.scrollTop = prevScrollTop;
      });
    };

    const tidyReady = cleanReady && Boolean(cleanMeta.tidy_ready);
    const dialogueObj = cleanMeta.dialogue && Array.isArray(cleanMeta.dialogue.sections) ? cleanMeta.dialogue : null;
    const dialogueOn = cleanReady && transcriptFilter === 'usable' && Boolean(dialogueObj && dialogueObj.sections.length);
    const savedNote = String(cleanMeta.note || dialogueObj?.note || '');
    const canSplitOrMerge = chapters.length > 1 || activeSessions.length > 1;

    const noteToggleBtn = el('button', {
      type: 'button',
      class: `sp-rev-clean-chip${cleanNoteOpen || savedNote ? ' is-active' : ''}`,
      onclick: () => {
        cleanNoteOpen = !cleanNoteOpen;
        if (cleanNoteOpen && !cleanNoteDraft && savedNote) cleanNoteDraft = savedNote;
        renderAudioPanel();
      },
    }, savedNote ? '背景已填' : '补背景');

    const splitMergeToggleBtn = canSplitOrMerge && !isNoise ? el('button', {
      type: 'button',
      class: `sp-rev-clean-chip${splitMergeOpen ? ' is-active' : ''}`,
      'data-split-merge-btn': '1',
      onclick: () => { splitMergeOpen = !splitMergeOpen; renderAudioPanel(); },
    }, '合并/拆分') : null;

    const filterBar = el('div', { class: 'sp-rev-clean-bar', role: 'group', 'aria-label': '对话视图控制' },
      el('div', { class: 'sp-rev-clean-toggles' },
        cleanReady ? el('button', {
          type: 'button',
          class: `sp-rev-clean-chip${transcriptFilter === 'usable' ? ' is-active' : ''}`,
          onclick: () => switchTranscriptFilter('usable'),
        }, dialogueObj ? '正式对话' : (tidyReady ? '整理后' : '只看可用')) : null,
        cleanReady ? el('button', {
          type: 'button',
          class: `sp-rev-clean-chip${transcriptFilter === 'all' ? ' is-active' : ''}`,
          onclick: () => switchTranscriptFilter('all'),
        }, '全部原话') : null,
        (isNoise && activeSessions.length > 0) || (cleanReady && transcriptFilter === 'all') ? el('button', {
          type: 'button',
          class: 'sp-rev-clean-chip',
          onclick: () => {
            if (cleanReady && transcriptFilter !== 'usable') switchTranscriptFilter('usable');
            if (isNoise && activeSessions[0]) void selectSession(activeSessions[0].id, activeSessions[0].session_key);
          },
        }, '回到默认') : null,
      ),
      el('div', { class: 'sp-rev-clean-toggles' },
        noteToggleBtn,
        splitMergeToggleBtn,
      ),
    );

    const noteBar = renderCleanNoteBar({
      el,
      open: cleanNoteOpen,
      value: cleanNoteDraft,
      savedNote,
      onInput: (val) => { cleanNoteDraft = val; },
      onSubmit: () => runOrganizeSession({ force: true, note: cleanNoteDraft, rescue: isNoise }),
    });

    const splitMergePanel = renderSessionSplitMergeBar({
      el,
      open: splitMergeOpen && !isNoise,
      session: s,
      activeSessions,
      chapters,
      busy: splitMergeBusy,
      onMerge: async (ids) => {
        if (disposed || splitMergeBusy) return;
        splitMergeBusy = true;
        renderAudioPanel();
        try {
          const out = await mergeReviewSessions(ids);
          if (disposed) return;
          splitMergeOpen = false;
          toast('两场录音已合并');
          if (out?._fixture_merged) {
            if (sessionsPack?.sessions) {
              const keepId = Number(ids[0]);
              const dropIds = new Set(ids.slice(1).map(Number));
              sessionsPack.sessions = sessionsPack.sessions.filter((x) => !dropIds.has(Number(x.id)));
              selectedSessionId = keepId;
            }
            renderAudioPanel();
          } else {
            await loadAudioData(out.merged_session_id);
          }
        } catch (err) {
          if (!disposed) toast(err?.message || '合并场次失败', 'error');
        } finally {
          splitMergeBusy = false;
          if (!disposed) renderAudioPanel();
        }
      },
      onSplit: async (chunkId) => {
        if (disposed || splitMergeBusy) return;
        splitMergeBusy = true;
        renderAudioPanel();
        try {
          const out = await splitReviewSession(s.id, chunkId);
          if (disposed) return;
          splitMergeOpen = false;
          toast('已拆分为两场录音');
          if (out?._fixture_split) {
            renderAudioPanel();
          } else {
            await loadAudioData(out.session_ids?.[0] || s.id);
          }
        } catch (err) {
          if (!disposed) toast(err?.message || '拆分场次失败', 'error');
        } finally {
          splitMergeBusy = false;
          if (!disposed) renderAudioPanel();
        }
      },
    });

    const quickHints = renderSpeakerQuickHints({
      el,
      session: s,
      onQuickBind: async (ev, body, okMsg, failMsg) => {
        const btn = ev.currentTarget;
        const group = btn.parentElement ? [...btn.parentElement.querySelectorAll('button')] : [btn];
        if (disposed || btn.disabled) return;
        group.forEach((b) => { b.disabled = true; });
        await submitSpeakerBind(s, body, okMsg, failMsg);
      },
    });

    const renderPopoverFor = (target) => renderInlineSpeakerPopover({
      el,
      toast,
      target,
      peopleList,
      hasAnalysis: isLlm,
      onSubmit: (body) => submitSpeakerBind(s, body),
      onClose: () => { closeSpeakerPopover({ flush: true }); renderAudioPanel(); },
    });

    const transcriptRows = dialogueOn
      ? buildDialogueRows({
        el,
        dialogueObj,
        turns,
        activeAnchorTurnIdx,
        activeAnchorQuote,
        anchoredTurnIndices,
        highlightTurnText,
        focusTranscriptTurn,
        activeSpeakerPopoverKey: activeSpeakerPopover?.key || '',
        onSpeakerClick: toggleSpeakerPopover,
        renderPopoverFor,
      })
      : [];
    if (!dialogueOn) {
      let prevShown = null;
      for (const t of turns) {
        const dropped = cleanReady && t.clean_keep === false;
        if (transcriptFilter === 'usable' && dropped) continue;
        const chStart = chapterByTurn.get(Number(t.idx));
        if (chStart) {
          transcriptRows.push(el('div', { class: 'sp-rev-chapter-divider num' },
            `片段 ${chStart.index} · ${chStart.label}${chStart.flagged ? ' ★ 重点段' : ''}`,
          ));
          prevShown = null;
        }
        const isFocused = activeAnchorTurnIdx != null && Number(t.idx) === activeAnchorTurnIdx;
        const isAnchored = anchoredTurnIndices.has(Number(t.idx));
        const tidyOn = tidyReady && transcriptFilter === 'usable';
        if (tidyOn && t.clean_filler && !isAnchored && !isFocused) continue;
        const shownText = tidyOn && t.clean_tidy ? t.clean_tidy : t.text;
        const focusText = isFocused && activeAnchorQuote ? t.text : shownText;
        const textSpan = el('span', { class: 'sp-rev-turn-text' },
          ...(isFocused ? highlightTurnText(focusText, activeAnchorQuote) : [shownText]),
        );
        const sceneKey = `${t.clean_label || ''}|${dropped ? 'drop' : 'keep'}`;
        const sceneChanged = !prevShown || prevShown.sceneKey !== sceneKey;
        const startMs = Date.parse(t.started_at || '');
        const isCont = tidyOn && Boolean(prevShown) && Boolean(t.has_explicit_speaker) && prevShown.speaker === t.raw_speaker
          && !sceneChanged && !t.flagged
          && Number.isFinite(startMs) && Number.isFinite(prevShown.endMs) && startMs - prevShown.endMs < 90000
          && startMs - prevShown.paraStartMs < 180000;
        prevShown = { speaker: t.raw_speaker, sceneKey, endMs: Date.parse(t.ended_at || t.started_at || ''),
          paraStartMs: isCont ? prevShown.paraStartMs : startMs };

        const popKey = `raw:${t.idx}`;
        const rawTarget = t.has_explicit_speaker ? {
          key: popKey,
          rawSpeaker: t.raw_speaker,
          dialogueSpeaker: '',
          displayName: t.speaker_label || t.raw_speaker,
          turnIdxs: [Number(t.idx)],
          voiceId: t.voice_id || null,
          personId: t.person_id || null,
          isSelf: Boolean(t.is_self),
          isBound: Boolean(t.person_id || t.is_self),
        } : null;

        const row = el('div', {
          class: `sp-rev-turn${isAnchored ? ' is-anchored' : ''}${isFocused ? ' is-focused' : ''}${t.flagged ? ' is-flagged' : ''}${t.is_self ? ' is-self' : ''}${dropped ? ' is-dropped' : ''}${isCont ? ' is-cont' : ''}`,
          'data-turn-idx': String(t.idx),
          onclick: () => focusTranscriptTurn(t.idx, ''),
        },
          isCont ? null : el('div', { class: 'sp-rev-turn-meta' },
            t.time_label ? el('span', { class: 'sp-rev-turn-time num' }, t.time_label) : null,
            rawTarget ? el('button', {
              type: 'button',
              class: `sp-rev-turn-spk sp-rev-turn-spk-btn${activeSpeakerPopover?.key === popKey ? ' is-open' : ''}`,
              'data-spk-btn': rawTarget.rawSpeaker,
              'data-spk-label': rawTarget.displayName,
              title: '点击改名或绑定人物',
              onclick: (ev) => {
                ev.stopPropagation();
                toggleSpeakerPopover(rawTarget);
              },
            }, rawTarget.displayName) : null,
            t.clean_label && sceneChanged ? el('span', { class: `sp-rev-scene-tag${dropped ? ' is-drop' : ''}` }, t.clean_label) : null,
            t.flagged ? el('span', { class: 'sp-rev-turn-star', 'aria-label': '录音中打过重点标记' }, '★') : null,
          ),
          textSpan,
          !isCont && activeSpeakerPopover?.key === popKey ? renderPopoverFor(rawTarget) : null,
        );
        row._rawUtter = t.text;
        row._shownUtter = shownText;
        transcriptRows.push(row);
      }
    }

    const rightPane = el('div', { class: 'sp-rev-script-pane' },
      filterBar,
      quickHints,
      noteBar,
      splitMergePanel,
      dialogueOn ? null : chapterJumpBar,
      el('div', { class: 'sp-rev-transcript', role: 'region', 'aria-label': '对话原话剧本' },
        ...(transcriptRows.length ? transcriptRows : [el('p', { class: 'sp-rev-quiet-line' },
          transcriptFilter === 'usable' && cleanReady
            ? '可用句已收起，点「全部原话」可查看完整记录'
            : '暂无可展示的转写文本')]),
      ),
    );

    syncReviewPanel(audioInner, [
      sessionPills,
      ...(pipelineStrip ? [pipelineStrip] : []),
      ...(trendsDrawer ? [trendsDrawer] : []),
      el('div', { class: 'sp-rev-audio-split' }, leftPane, rightPane),
    ], { contextKey: `sess:${selectedSessionId || s.id || ''}` });
    renderedSigs.audio = computePanelSig({ sessionsPack, selectedSessionId, sessionDetail, transcriptFilter, cleanNoteOpen, splitMergeOpen, audioTrendsOpen, activeSpeakerPopover });
  }

  // ---- 数据加载编排 ----
  async function refreshSessionsListOnly() {
    if (disposed) return;
    const reqDate = selectedDate;
    const seq = ++sessionsListSeq;
    const pack = await fetchReviewSessions({ date: reqDate });
    if (disposed || seq !== sessionsListSeq || selectedDate !== reqDate) return;
    sessionsPack = pack;
    peopleList = sessionsPack?.people || peopleList;
    ingestRibbon(sessionsPack);
    syncHeaderChrome();
  }

  async function selectSession(sessionId, sessionKey = '') {
    const heldVoices = voicesOpen;
    if (voicesOpen) {
      stopVoiceClip();
      voicesOpen = false;
      voiceEditingId = null;
      if (voicesDirty) {            // 刚认过声音：场次的标题和名字都可能变了，整页重新取
        voicesDirty = false;
        loadAudioData(sessionId);
        // 放弃认声音：放开她寄存的切日/场次（ref）
        flushPendingOpenTarget();
        return;
      }
    }
    selectedSessionId = Number(sessionId);
    activeAnchorTurnIdx = null;
    activeAnchorQuote = '';
    cleanNoteOpen = false;
    cleanNoteDraft = '';
    splitMergeOpen = false;
    renamingTitle = false;
    renameDraft = '';
    const heldCalibrate = Boolean(activeSpeakerPopover);
    activeSpeakerPopover = null;
    const reqDate = selectedDate;
    const seq = ++loadingSeq;
    const signal = nextFetchSignal();
    try {
      const detailOut = await fetchReviewSessionDetail(selectedSessionId, {
        date: reqDate,
        sessionKey,
        signal,
      });
      if (disposed || seq !== loadingSeq || (reqDate && selectedDate && selectedDate !== reqDate)) return;
      sessionDetail = detailOut.session;
      peopleList = detailOut.people || peopleList;
      renderAudioPanel();
      emitPresence();
      // 用户自己换场次等于放弃校准 / 认声音：放开她寄存的切日/场次（ref ref）
      if (heldCalibrate || heldVoices) flushPendingOpenTarget();
    } catch (err) {
      if (disposed || err?.name === 'AbortError' || seq !== loadingSeq) return;
      toast(err?.message || '读取对话详情失败', 'error');
      if (heldCalibrate || heldVoices) flushPendingOpenTarget();
    }
  }

  async function loadDailyData({ background = false } = {}) {
    const reqDate = selectedDate;
    const seq = ++loadingSeq;
    const signal = nextFetchSignal();
    if (dayRead.prepare(reqDate, dailyData?.date, destroyMiniMap)) { dailyData = null; dayPage = null; }
    try {
      const [dOut, pOut] = await readReviewDay(
        fetchDailyReview({ date: reqDate, signal }), fetchDayPage({ date: reqDate, signal }),
      );
      if (disposed || seq !== loadingSeq || (reqDate && selectedDate && selectedDate !== reqDate)) return;
      if (reqDate && dOut.date && reqDate !== dOut.date) throw new Error('返回的日期不匹配，请重试。');
      dayRead.clear();
      dailyData = dOut;
      dayPage = pOut && pOut.page && (!pOut.date || pOut.date === (dOut.date || selectedDate)) ? pOut : null;
      selectedDate = dOut.date || selectedDate;
      todayDate = dOut.today || todayDate;
      ingestRibbon(dOut);
      syncHeaderChrome();
      if (background && holdingReviewDraft()) {
        draftGuard.deferRefresh();
        return;
      }
      const nextSig = computePanelSig({ dailyData, dayPage });
      if (background && nextSig && nextSig === renderedSigs.daily && dailyInner.firstElementChild) {
        emitPresence();
        return;
      }
      renderDailyPanel();
      emitPresence();
    } catch (err) {
      if (disposed || err?.name === 'AbortError' || seq !== loadingSeq) return;
      if (dayRead.retain({ background, requested: reqDate, displayed: dailyData?.date, error: err, onRetry: () => void loadDailyData({ background: true }) })) return;
      dayRead.clear();
      dailyData = null; dayPage = null; renderedSigs.daily = '';
      if (err?.status === 401 || err?.status === 403) { ingestRibbon(null); syncHeaderChrome(); }
      destroyMiniMap();
      if (dateHeading.textContent === '正在调取复盘底片…') dateHeading.textContent = selectedDate || '复盘';
      dailyInner.replaceChildren(el('div', { class: 'sp-inline-error', role: 'alert' },
        el('p', { class: 'sp-rev-empty-hint' }, `读取失败：${err?.message || '请稍后重试'}`),
        el('button', { type: 'button', class: 'sp-inline-retry-btn', onclick: () => { void loadDailyData(); } }, '重试')));
    }
  }

  const loadFootprintsData = (opts) => loadDatedPanel('map', opts);
  const loadRhythmData = (opts) => loadDatedPanel('rhythm', opts);

  // 两个分项和总览共用同一日期边界：跨日先撤掉旧面板，同日只有暂时失败才保留。
  async function loadDatedPanel(key, { background = false } = {}) {
    const map = key === 'map';
    const inner = map ? mapInner : rhythmInner;
    const read = map ? mapRead : rhythmRead;
    const previous = map ? footprintsData : rhythmData;
    const fetchPanel = map ? fetchReviewFootprints : fetchReviewRhythm;
    const reqDate = selectedDate;
    const seq = ++loadingSeq;
    const signal = nextFetchSignal();
    const invalidate = () => {
      if (map) footprintsData = null;
      else rhythmData = null;
      renderedSigs[key] = '';
    };
    if (read.prepare(reqDate, previous?.date, map ? destroyFullMap : () => {})) invalidate();
    try {
      const out = await fetchPanel({ date: reqDate, days: map ? footprintsDays : rhythmDays, signal });
      if (disposed || seq !== loadingSeq || (reqDate && selectedDate && selectedDate !== reqDate)) return;
      if (reqDate && out.date !== reqDate) throw new Error('返回的日期不匹配，请重试。');
      read.clear();
      if (map) footprintsData = out;
      else rhythmData = out;
      selectedDate = out.date || selectedDate;
      todayDate = out.today || todayDate;
      ingestRibbon(out);
      syncHeaderChrome();
      if (background && holdingReviewDraft()) {
        draftGuard.deferRefresh();
        return;
      }
      const nextSig = computePanelSig(map ? { footprintsData, footprintsDays } : { rhythmData, rhythmMetric });
      if (!background || !nextSig || nextSig !== renderedSigs[key] || !inner.firstElementChild) {
        if (map) renderFootprintsPanel();
        else renderRhythmPanel();
        renderedSigs[key] = nextSig;
      }
      emitPresence();
    } catch (err) {
      if (disposed || err?.name === 'AbortError' || seq !== loadingSeq) return;
      if (read.retain({ background, requested: reqDate, displayed: previous?.date, error: err, onRetry: () => void loadDatedPanel(key, { background: true }) })) return;
      read.clear();
      invalidate();
      if (map) destroyFullMap();
      if (err?.status === 401 || err?.status === 403) {
        if (ribbonItems === previous?.ribbon_14d) { ribbonItems = []; renderSignalRibbon(); }
        syncHeaderChrome();
      }
      inner.replaceChildren(el('div', { class: 'sp-inline-error', role: 'alert' },
        el('p', { class: 'sp-rev-empty-hint' }, `读取${map ? '足迹轨迹' : '身心节律'}失败：${err?.message || '请稍后重试'}`),
        el('button', { type: 'button', class: 'sp-inline-retry-btn', onclick: () => { void loadDatedPanel(key); } }, '重试')));
    }
  }

  async function loadAudioData(preferSessionId = null, { background = false } = {}) {
    const reqDate = selectedDate;
    const seq = ++loadingSeq;
    sessionsListSeq += 1;
    const signal = nextFetchSignal();
    try {
      const sPack = await fetchReviewSessions({ date: reqDate, signal });
      if (disposed || seq !== loadingSeq || (reqDate && selectedDate && selectedDate !== reqDate)) return;
      sessionsPack = sPack;
      selectedDate = sPack.date || selectedDate;
      todayDate = sPack.today || todayDate;
      peopleList = sPack.people || [];
      ingestRibbon(sPack);
      syncHeaderChrome();

      const active = Array.isArray(sPack.sessions) ? sPack.sessions : [];
      const noiseList = Array.isArray(sPack.noise_sessions) ? sPack.noise_sessions : [];
      const allSessions = [...active, ...noiseList];
      const preservedMeta = (preferSessionId && allSessions.find((x) => Number(x.id) === Number(preferSessionId)))
        || (selectedSessionId && allSessions.find((x) => Number(x.id) === Number(selectedSessionId)))
        || null;
      if (!active.length && !preservedMeta) {
        sessionDetail = null;
        selectedSessionId = null;
        if (background && holdingReviewDraft()) { draftGuard.deferRefresh(); return; }
        renderAudioPanel();
        emitPresence();
        return;
      }
      const targetMeta = preservedMeta || active[0];
      selectedSessionId = Number(targetMeta.id);
      const detailOut = await fetchReviewSessionDetail(selectedSessionId, {
        date: selectedDate,
        sessionKey: targetMeta.session_key || '',
        signal,
      });
      if (disposed || seq !== loadingSeq || (reqDate && selectedDate && selectedDate !== reqDate)) return;
      sessionDetail = detailOut.session;
      peopleList = detailOut.people || peopleList;
      if (background && holdingReviewDraft()) {
        draftGuard.deferRefresh();
        return;
      }
      const nextSig = computePanelSig({ sessionsPack, selectedSessionId, sessionDetail, transcriptFilter, cleanNoteOpen, splitMergeOpen, audioTrendsOpen, activeSpeakerPopover });
      if (background && nextSig && nextSig === renderedSigs.audio && audioInner.firstElementChild) {
        emitPresence();
        return;
      }
      renderAudioPanel();
      emitPresence();
    } catch (err) {
      if (disposed || err?.name === 'AbortError' || seq !== loadingSeq) return;
      audioInner.replaceChildren(el('p', { class: 'sp-rev-empty-hint' }, `读取录音复盘失败：${err?.message || '请稍后重试'}`));
    }
  }

  async function refreshCurrentTab({ preserveAnchor = false, background = false } = {}) {
    if (disposed) return;
    if (!preserveAnchor) {
      activeAnchorTurnIdx = null;
      activeAnchorQuote = '';
    }
    if (activeTab === 'daily') {
      await loadDailyData({ background });
    } else if (activeTab === 'map') {
      await loadFootprintsData({ background });
    } else if (activeTab === 'rhythm') {
      await loadRhythmData({ background });
    } else if (activeTab === 'briefs') {
      briefsCtrl.refresh();
      emitPresence();
    } else {
      await loadAudioData(selectedSessionId, { background });
    }
  }

  async function jumpToDate(nextDate) {
    if (!nextDate || disposed) return;
    const heldCalibrate = Boolean(activeSpeakerPopover) || renamingTitle;
    const heldVoices = voicesOpen;
    activeSpeakerPopover = null;
    renamingTitle = false;
    splitMergeOpen = false;
    sessionsListSeq += 1;
    draftGuard.clearPending();
    resetRenderedSigs();
    if (voicesOpen) {
      stopVoiceClip();
      voicesOpen = false;
      voiceEditingId = null;
      voicesDirty = false;
    }
    selectedDate = nextDate;
    selectedStopIndex = null;
    pendingStopNameHint = '';
    sessionDetail = null;
    selectedSessionId = null;
    activeAnchorTurnIdx = null;
    activeAnchorQuote = '';
    syncHeaderChrome();
    ingestRibbon(null);
    if (activeTab === 'briefs') {
      activeTab = 'daily';
      syncTabA11y();
    }
    if (activeTab === 'daily') {
      await loadDailyData();
    } else if (activeTab === 'map') {
      await loadFootprintsData();
    } else if (activeTab === 'rhythm') {
      await loadRhythmData();
    } else {
      await loadAudioData();
    }
    if (heldCalibrate || heldVoices) flushPendingOpenTarget();
  }

  function setTab(nextTab, { focusTab = false, sessionId = null } = {}) {
    const normalized = normalizeReviewTab(nextTab);
    const heldVoices = voicesOpen && (normalized !== 'audio' || Boolean(sessionId));
    if (heldVoices) {
      stopVoiceClip();
      voicesOpen = false;
      voiceEditingId = null;
      voicesDirty = false;
    }
    const heldCalibrate = (Boolean(activeSpeakerPopover) || renamingTitle)
      && (normalized !== 'audio' || (sessionId && Number(sessionId) !== Number(selectedSessionId)));
    if (heldCalibrate) { activeSpeakerPopover = null; renamingTitle = false; }
    activeTab = normalized;
    syncTabA11y({ focusTab });
    if (normalized === 'audio') {
      loadAudioData(sessionId || selectedSessionId);
    } else if (normalized === 'briefs') {
      briefsCtrl.ensureLoaded();
      emitPresence();
    } else if (normalized === 'map') {
      if (!footprintsData || footprintsData.date !== selectedDate || footprintsData.days !== footprintsDays) {
        loadFootprintsData();
      } else {
        renderFootprintsPanel();
        emitPresence();
      }
    } else if (normalized === 'rhythm') {
      if (!rhythmData || rhythmData.date !== selectedDate || rhythmData.days !== rhythmDays) {
        loadRhythmData();
      } else {
        renderRhythmPanel();
        emitPresence();
      }
    } else if (!dailyData || dailyData.date !== selectedDate) {
      loadDailyData();
    } else {
      renderDailyPanel();
      emitPresence();
    }
    if (heldCalibrate || heldVoices) flushPendingOpenTarget();
  }

  function openAudioSession(sessionId) {
    setTab('audio', { sessionId: Number(sessionId) });
  }

  function openFootprintStop(stopIdx = null, stopNameHint = '') {
    selectedStopIndex = stopIdx != null ? Number(stopIdx) : null;
    pendingStopNameHint = String(stopNameHint || '').trim();
    setTab('map');
  }

  function clearPendingOpenTarget() {
    pendingOpenTarget = null;
    if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
      window.__hkReviewPendingOpen = null;
    }
  }

  function flushPendingOpenTarget() {
    const pending = pendingOpenTarget;
    pendingOpenTarget = null;
    if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
      window.__hkReviewPendingOpen = null;
      if (pending) window.__hkReviewFlushedOpen = pending;
    }
    if (pending) {
      queueMicrotask(() => { openTarget(pending); });
    }
  }

  function openTarget({ date = '', tab = '', sessionId = null } = {}) {
    const wantTab = tab
      ? normalizeReviewTab(tab)
      : (sessionId ? 'audio' : activeTab);
    if (date && date !== selectedDate) {
      selectedDate = date;
      selectedStopIndex = null;
      pendingStopNameHint = '';
      dailyData = null;
      footprintsData = null;
      rhythmData = null;
      sessionsPack = null;
      sessionDetail = null;
      activeSpeakerPopover = null;
      renamingTitle = false;
      splitMergeOpen = false;
      sessionsListSeq += 1;
      draftGuard.clearPending();
      resetRenderedSigs();
    }
    if (sessionId) selectedSessionId = Number(sessionId);
    activeTab = wantTab;
    syncTabA11y();
    if (activeTab === 'audio') {
      loadAudioData(selectedSessionId);
    } else if (activeTab === 'briefs') {
      briefsCtrl.ensureLoaded();
      emitPresence();
    } else if (activeTab === 'map') {
      loadFootprintsData();
    } else if (activeTab === 'rhythm') {
      loadRhythmData();
    } else {
      loadDailyData();
    }
  }

  function holdingReviewDraft() {
    return draftGuard.isHolding();
  }

  /** 她 / 外壳要切日或场次：校准 / 认声音中则寄存，别冲正在填的名字（ref ref） */
  function openTargetGuarded(opts = {}) {
    const date = opts.date || '';
    const tab = opts.tab || '';
    const sessionId = opts.sessionId != null ? Number(opts.sessionId) : null;
    if (!holdingReviewDraft()) {
      openTarget(opts);
      return true;
    }
    const sameDate = !date || date === selectedDate;
    const wantTab = tab ? normalizeReviewTab(tab) : (sessionId ? 'audio' : activeTab);
    const sameTab = wantTab === activeTab;
    const sameSession = sessionId == null || sessionId === Number(selectedSessionId || 0);
    if (sameDate && sameTab && sameSession) return true;
    pendingOpenTarget = { date, tab, sessionId };
    return false;
  }

  return {
    root,
    reveal(extra = {}) {
      if (extra.date || extra.tab || extra.sessionId) {
        return openTargetGuarded(extra);
      }
      if (!dailyData && !footprintsData && !rhythmData && !sessionsPack) {
        // 校准 / 认声音中别整页重拉：会冲掉正在填的名字（ref ref）
        if (holdingReviewDraft()) return true;
        refreshCurrentTab();
        return true;
      }
      emitPresence();
      return true;
    },
    openTarget: openTargetGuarded,
    getTalkContext,
    refresh: () => {
      // 校准 / 认声音 / 输入草稿 / CJK IME 组字中：挂起主面板重绘，仅静默刷新列表元数据，退出输入后自动无闪补刷
      if (holdingReviewDraft()) {
        draftGuard.deferRefresh();
        void refreshSessionsListOnly().catch(() => {});
        return;
      }
      draftGuard.clearPending();
      void refreshCurrentTab({ preserveAnchor: true, background: true });
    },
    dispose() {
      disposed = true;
      loadingSeq += 1;
      sessionsListSeq += 1;
      draftGuard.dispose();
      if (activeFetchCtrl) {
        activeFetchCtrl.abort();
        activeFetchCtrl = null;
      }
      briefsCtrl.dispose();
      stopVoiceClip();
      destroyMiniMap();
      destroyFullMap();
      revTabRo?.disconnect(); window.removeEventListener('resize', onRevResize);
    },
  };
}
