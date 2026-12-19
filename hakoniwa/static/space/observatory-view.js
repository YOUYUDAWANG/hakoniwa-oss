// 姿态二：「全景视界」（observatory-view.js）
// 设计准则：
// - 高定画册级交互仪表盘（Apple Health / Linear Insights 质感），彻底告别满屏拥挤监控墙。
// - 右侧保留充沛窗景与人物呼吸空间；顶部三枚精巧透镜：「财务与煤炉」·「身心节律」·「主线与算力」。
// - 财务透镜内严守物理双轨切换：「个人生活账」与「煤炉经营台」绝不混算；任意曲线点、分类条、漏斗阶均可点按调阅原件核对单。

import { createResources } from './ai-resources.js';
import { el, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { slideIndicator } from './motion.js';
import {
  formatYen,
  formatMoneyLines,
  formatWhen,
  presentFinite,
  fetchCompanionPulse,
  fetchObservatorySnapshot,
  undoSchedule,
  filterUpcoming7d,
  groupHealthHighlights,
  normalizeCompanionPulse,
  isViewerSessionSync,
} from './space-api.js';
import { openCellarSheet, openFinanceCreateDialog } from './cellar-dialog.js';
import { createFleetOpsCard } from './fleet-ops.js';
import { createCommissions } from './workshop-commissions.js';
import { createT3CardsSection } from './t3-workspace-view.js';
import { createGoalsChaptersSection } from './goals-chapters.js';
import { createPrismStudioSection } from './prism-studio.js';

// 2026-11-15 起：经济、项目、机器；身心已并入复盘。经济页按用户同日分的四本账切：个人收支 / 代购 / 合伙卡牌 / 自营生意。
const BOARDS = {
  economy: '经济',
  mercari: '经济',   // 旧链接兼容
  ledger: '经济',
  rhythm: '身心节律',
  projects: '项目',
  fleet: '机器与算力',
};

const ECONOMY_TRACKS = {
  personal: '个人收支',
  daigou: '代购',
  partner: '合伙卡牌',
  own: '自营生意',
};

/** 旧的「哪一块 + 哪本账」说法换成现在的入口。 */
function boardFromLegacy(lens, track) {
  if (lens === 'rhythm' || lens === 'projects' || lens === 'fleet') return lens;
  return 'economy';
}

function economyTrackFrom(track, board) {
  if (track === 'daigou' || track === '代购') return 'daigou';
  if (track === 'own' || track === '自营' || track === '自营生意' || track === '自营煤炉') return 'own';
  if (track === 'partner' || track === '合伙' || track === '合伙卡牌') return 'partner';
  // 旧的「公司」「煤炉」两轨：生意大头是合伙的卡牌，落到合伙卡牌
  if (track === 'company' || track === '公司' || track === 'mercari' || track === '煤炉' || board === 'mercari') return 'partner';
  return 'personal';
}

const LOADING_FX_NOTE = '正在获取最新汇率，暂按币种分开显示';

/** 本月支出折成日元，才把合计当日元。全局汇率成功可能只来自订阅。
 *  这一排自己的标记优先；都没写时，币种是外币就不算日元。 */
function expensesQuotedInYen(pf = {}) {
  if (pf.monthSpentFolded === true || pf.monthSpentInJpy === true) return true;
  if (pf.monthSpentFolded === false || pf.monthSpentInJpy === false) return false;
  const cur = String(pf.currency || '').toUpperCase();
  if (cur === 'JPY') return true;
  if (cur) return false;
  const bag = pf.monthSpentByCurrency || {};
  const keys = Object.keys(bag).filter((k) => Number(bag[k]) !== 0);
  return !keys.some((k) => k !== 'JPY');
}

/** 折成日元时带上来源和取值时间。正在第一次取时不说失败。
 *  接口明确说支出还没折进日元时，先写尚未折算，再写已经折成的订阅。 */
function ledgerFxNote(fxInfo, pf) {
  if (fxInfo && (fxInfo.loading || fxInfo.state === 'loading')) {
    const note = String(fxInfo.note || '');
    if (note.includes('正在获取') && note.includes('按币种分开')) return note;
    return LOADING_FX_NOTE;
  }
  if (pf && pf.monthSpentInJpy === false && fxInfo && fxInfo.ok) {
    const gap = pf.expenseNote || '本月支出还没折成日元，按币种分开';
    const converted = [fxInfo.note, fxInfo.sourceLabel, fxInfo.fetchedLabel].filter(Boolean).join(' · ');
    return converted ? `${gap} · ${converted}` : gap;
  }
  if (!fxInfo || !fxInfo.needed) return '';
  if (!fxInfo.ok) return fxInfo.note || '';
  return [fxInfo.note, fxInfo.sourceLabel, fxInfo.fetchedLabel].filter(Boolean).join(' · ');
}

function soleMoney(bag) {
  const keys = Object.keys(bag || {}).filter((k) => {
    const n = presentFinite(bag[k]);
    return n != null && n !== 0;
  });
  if (keys.length !== 1) return null;
  return { code: keys[0], amount: presentFinite(bag[keys[0]]) };
}

/** 本月支出这一个数是不是已经折成的日元。
 *  订阅折成了，不代表支出也折成了：全局汇率成功时，单一外币的 monthSpent 仍可能是原币金额。
 *  有 monthSpentFolded 就以它为准。没有这份标记时，单一外币且合计等于这笔原币，不当成日元。 */
function monthSpendIsYen(pf, yenSpend, spentBag) {
  if (yenSpend == null) return false;
  if (pf.monthSpentFolded === true || pf.monthSpentInJpy === true) return true;
  if (pf.monthSpentFolded === false || pf.monthSpentInJpy === false) return false;
  const fxInfo = pf.fx || {};
  if (!(fxInfo.ok && fxInfo.needed)) return false;
  const parts = Object.entries(spentBag).filter(([code, amount]) => {
    const n = presentFinite(amount);
    return code && n != null && n !== 0;
  });
  const foreign = parts.filter(([code]) => code !== 'JPY');
  if (foreign.length === 1 && parts.length === 1) {
    const only = presentFinite(foreign[0][1]);
    if (only != null && Math.abs(only - yenSpend) < 0.005) return false;
  }
  return foreign.length > 0;
}

/** 预算也能折成一笔日元时，同排支出、预算、余量用这一笔。预算折不了就三个数都按原币，不留半边折算。
 *  折成没折成看本月支出自己的标记，不看订阅有没有折成。0 和负数也算折成了。空值不是 0。 */
function personalHeadline(pf = {}) {
  const yenSpend = presentFinite(pf.monthSpent);
  const spentBag = pf.monthSpentByCurrency || (yenSpend != null ? { JPY: yenSpend } : {});
  const budgetFallback = presentFinite(pf.budgetTotal);
  const budgetBag = pf.budgetByCurrency || (budgetFallback != null && budgetFallback > 0 ? { JPY: budgetFallback } : {});
  const remFallback = presentFinite(pf.budgetRemaining);
  const remBag = pf.budgetRemainingByCurrency || (remFallback != null ? { JPY: remFallback } : {});
  const hasBudget = Object.values(budgetBag).some((v) => {
    const n = presentFinite(v);
    return n != null && n > 0;
  });
  const budgetOne = soleMoney(budgetBag);
  const spentOne = soleMoney(spentBag);
  const budgetIsOneYen = Boolean(budgetOne && budgetOne.code === 'JPY' && budgetOne.amount > 0);
  const yenKnown = monthSpendIsYen(pf, yenSpend, spentBag);
  const rowInYen = Boolean(yenKnown && budgetIsOneYen);

  if (rowInYen) {
    const budgetN = Math.round(budgetOne.amount);
    const spentN = Math.round(yenSpend);
    const remN = budgetN - spentN;
    return {
      hasBudget: true,
      spentText: formatYen(spentN),
      remText: formatYen(remN),
      budgetText: formatYen(budgetN),
      usedPct: Math.min(100, Math.round((spentN / budgetN) * 100)),
    };
  }

  const sameOne = Boolean(hasBudget && spentOne && budgetOne && spentOne.code === budgetOne.code && budgetOne.amount > 0);
  const spendAloneInYen = Boolean(yenKnown && !hasBudget);
  return {
    hasBudget,
    spentText: spendAloneInYen ? formatYen(yenSpend) : formatMoneyLines(spentBag),
    remText: hasBudget ? formatMoneyLines(remBag) : '',
    budgetText: hasBudget ? formatMoneyLines(budgetBag) : '',
    usedPct: sameOne ? Math.min(100, Math.round((spentOne.amount / budgetOne.amount) * 100)) : null,
  };
}

function bagHasMoney(bag) {
  return Object.keys(bag || {}).some((k) => {
    const n = presentFinite(bag[k]);
    return n != null && n !== 0;
  });
}

function scheduledMoneyText(bag) {
  return (Object.keys(bag).length === 1 && bag.JPY != null)
    ? formatYen(bag.JPY)
    : formatMoneyLines(bag);
}

function undatedMoneyBag(items) {
  const bag = {};
  for (const it of items || []) {
    const n = presentFinite(it.monthly ?? it.amount);
    if (n == null || n === 0) continue;
    const cur = String(it.currency || 'JPY').toUpperCase();
    bag[cur] = Math.round(((Number(bag[cur]) || 0) + n) * 100) / 100;
  }
  return bag;
}

/** 大数字只放已经写了下次扣款日的合计。没写日期的不折成同一笔日元。 */
function subscriptionTileValue(subBag, undatedSubs) {
  if (bagHasMoney(subBag)) return scheduledMoneyText(subBag);
  const undatedBag = undatedMoneyBag(undatedSubs);
  if (Object.keys(undatedBag).length) return formatMoneyLines(undatedBag);
  return scheduledMoneyText(subBag);
}

function subscriptionTileCaption(subBag, undatedSubs) {
  const undated = Array.isArray(undatedSubs) ? undatedSubs : [];
  if (!undated.length) return '月度折算自动续费总额';
  const extra = formatMoneyLines(undatedMoneyBag(undated)).split('\n').filter(Boolean).join('、');
  if (bagHasMoney(subBag)) {
    return extra
      ? `已排期 · 另有 ${undated.length} 笔没写下次扣款（${extra}）`
      : `已排期 · 另有 ${undated.length} 笔没写下次扣款`;
  }
  return '没写下次扣款，没有算进已排期';
}

export function createObservatoryView({
  snapshot,
  companionPulse = null,
  now = null,
  onOriginChat,
  initialBoard = '',
  initialLens = 'finance',
  initialTrack = 'personal',
  onAskNijika,
  onPresenceChange,
  onRetrySnapshot,
}) {
  let board = BOARDS[initialBoard] ? initialBoard : boardFromLegacy(initialLens, initialTrack);
  if (board === 'mercari' || board === 'ledger') board = 'economy';
  let economyTrack = economyTrackFrom(initialTrack, initialBoard);
  let selectedNodeId = '';
  let rhythmHour = null;
  let pulseState = companionPulse
    ? normalizeCompanionPulse(companionPulse, { now: now || new Date() })
    : null;
  const undoingIds = new Set();
  const fleetOps = createFleetOpsCard();
  const fleetTabs = el('div', { class: 'sp-fleet-tabs', role: 'tablist', 'aria-label': '机器与算力' });
  const fleetHead = el('div', { class: 'sp-fleet-head' }, fleetTabs);
  const fleetLayout = el('div', { class: 'sp-obs-body is-solo is-fleet' }, fleetHead);
  const fleetPanels = {};
  let fleetTab = 'machines';
  let resources = null;
  const t3ProjectsCard = createT3CardsSection({ maxVisible: 5, quietWhenIdle: true, compact: true });
  const goalsChaptersCard = createGoalsChaptersSection();
  const prismStudioCard = createPrismStudioSection({
    onAskNijika,
    onGoalLogSaved: () => void goalsChaptersCard.refresh(),
  });
  if (board === 'projects') {
    void t3ProjectsCard.refresh();
    void goalsChaptersCard.refresh();
  }
  // 底册/记账弹层开着时她切板：先记着，合上弹层后再切，别冲掉他填的东西（ref）
  let pendingBoard = null; // { board, track }
  let pendingRender = false;
  let retryingSnapshot = false;
  let projectsBody = null;

  const root = el('section', {
    class: 'sp-posture sp-obs-posture',
    tabindex: '-1',
    'aria-label': board === 'economy' ? `经济 · ${ECONOMY_TRACKS[economyTrack]}` : BOARDS[board],
  });

  function showFleet() {
    if (board !== 'fleet') return;
    const useAI = fleetTab === 'assistants' || fleetTab === 'quotas';
    if (useAI && !resources && !isViewerSessionSync()) {
      resources = createResources(onAskNijika, fleetPanels.assistants);
      fleetHead.append(resources.stamp);
      fleetPanels.assistants.append(resources.node);
      fleetPanels.quotas.prepend(resources.ledger);
    }
    resources?.setActive(useAI);
    if (fleetTab === 'ops') fleetOps.ensureLoaded();
  }

  function selectFleetTab(id) {
    fleetTab = id;
    fleetLayout.dataset.tab = id;
    for (const tab of fleetTabs.children) {
      const active = tab.dataset.tab === id;
      tab.setAttribute('aria-selected', String(active));
      tab.tabIndex = active ? 0 : -1;
      fleetPanels[tab.dataset.tab].hidden = !active;
    }
    showFleet();
  }

  function initFleetTabs() {
    const labels = { machines: '机器', assistants: 'AI 助手', quotas: '订阅额度', ops: '维护' };
    if (isViewerSessionSync()) delete labels.assistants;
    for (const [id, label] of Object.entries(labels)) {
      const tabId = `sp-fleet-tab-${id}`;
      const panelId = `sp-fleet-panel-${id}`;
      const tab = el('button', {
        type: 'button', role: 'tab', id: tabId, 'data-tab': id, 'aria-controls': panelId,
        onclick: () => selectFleetTab(id),
      }, label);
      fleetTabs.append(tab);
      fleetPanels[id] = el('div', { class: 'sp-fleet-panel', role: 'tabpanel', id: panelId,
        'aria-labelledby': tabId, tabindex: '0' });
      fleetLayout.append(fleetPanels[id]);
    }
    fleetTabs.addEventListener('keydown', e => {
      if (e.isComposing || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
      const tabs = [...fleetTabs.children];
      const i = tabs.indexOf(e.target);
      const next = { ArrowLeft: (i + tabs.length - 1) % tabs.length, ArrowRight: (i + 1) % tabs.length,
        Home: 0, End: tabs.length - 1 }[e.key];
      if (next == null) return;
      e.preventDefault();
      tabs[next].focus();
      selectFleetTab(tabs[next].dataset.tab);
    });
    fleetPanels.ops.append(fleetOps.node);
    selectFleetTab('machines');
  }

  function hideFleet() {
    resources?.dispose();
    resources = null;
  }

  function holdingObsDraft() {
    return Boolean(typeof document !== 'undefined' && document.querySelector('dialog.sp-dialog[open]'));
  }

  function flushPendingBoard() {
    const pending = pendingBoard;
    pendingBoard = null;
    if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
      window.__hkObsPendingBoard = null;
      if (pending) window.__hkObsFlushedBoard = pending;
    }
    if (!pending) return;
    queueMicrotask(() => {
      setBoard(pending.board, { track: pending.track });
      if (pendingRender) renderLatestSnapshot();
    });
  }

  function clearPendingBoard() {
    pendingBoard = null;
    if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
      window.__hkObsPendingBoard = null;
    }
  }

  // 弹层合上后补做她寄存的切板（ref）
  const onDialogClose = () => {
    queueMicrotask(() => {
      if (holdingObsDraft()) return;
      if (pendingBoard) flushPendingBoard();
      else if (pendingRender) renderLatestSnapshot();
    });
  };
  if (typeof document !== 'undefined') {
    document.addEventListener?.('close', onDialogClose, true);
  }

  async function refreshPulse() {
    try {
      const next = await fetchCompanionPulse(now ? { now } : {});
      pulseState = next;
      if (board === 'rhythm') renderLatestSnapshot();
    } catch (err) {
      console.warn('[observatory] refreshPulse failed:', err);
      pulseState = { ...(pulseState || {}), unavailable: true, error: err?.message || '动态暂不可用' };
      if (board === 'rhythm') renderLatestSnapshot();
    }
  }

  async function handleUndoSchedule(item) {
    if (!item || item.undoItemId == null) return;
    const undoId = item.undoItemId;
    if (undoingIds.has(undoId)) return;
    undoingIds.add(undoId);
    renderLatestSnapshot();
    let undone = false;
    try {
      await undoSchedule(undoId);
      if (pulseState && Array.isArray(pulseState.upcomingSchedule)) {
        pulseState = {
          ...pulseState,
          upcomingSchedule: pulseState.upcomingSchedule.filter((s) => s.undoItemId !== undoId),
        };
      }
      undone = true;
      toast('已撤回这项日程');
    } catch (err) {
      toast(err?.message || '暂时没能撤回这项日程', 'error');
    } finally {
      undoingIds.delete(undoId);
      if (board === 'rhythm') renderLatestSnapshot();
      if (undone) void refreshPulse();
    }
  }

  function notifyFocus() {
    if (!onPresenceChange) return;
    const label = board === 'economy'
      ? `经济 · ${ECONOMY_TRACKS[economyTrack]}`
      : BOARDS[board];
    onPresenceChange({ board, track: economyTrack, label });
  }

  let econGlider = el('span', { class: 'sp-econ-glider is-hidden', 'aria-hidden': 'true' });

  function renderEconomyTrackBar() {
    const from = econGlider.isConnected ? econGlider.getBoundingClientRect() : null;
    if (econGlider.isConnected) econGlider.remove();
    const bar = el('div', { class: 'sp-econ-tracks', role: 'tablist', 'aria-label': '经济分轨' },
      econGlider,
      ...Object.entries(ECONOMY_TRACKS).map(([id, label]) => el('button', {
        type: 'button',
        role: 'tab',
        class: `sp-econ-track${economyTrack === id ? ' is-active' : ''}`,
        'data-obs-focus': `track:${id}`,
        'aria-selected': String(economyTrack === id),
        onclick: () => {
          if (economyTrack === id) return;
          economyTrack = id;
          render();
          notifyFocus();
        },
      }, label)),
    );
    requestAnimationFrame(() => {
      const active = bar.querySelector('.sp-econ-track.is-active');
      if (active) {
        econGlider.classList.remove('is-hidden');
        slideIndicator(econGlider, active, { from });
      } else {
        econGlider.classList.add('is-hidden');
      }
    });
    return bar;
  }

  // 这份数是什么时候的：用后端算快照的那一刻（generated_at），写在看板标题那一行。
  // 重取没成功时手里那份照旧显示（它是之前真读到的），这里写明没读到新的。
  function asOfText() {
    const at = snapshot?.generatedAt ? new Date(snapshot.generatedAt) : null;
    if (!at || Number.isNaN(at.getTime())) return '';
    const mins = Math.max(0, Math.floor(((now || new Date()).getTime() - at.getTime()) / 60000));
    const ago = mins < 1 ? '刚刚' : mins < 60 ? `${mins} 分钟前` : mins < 2880 ? `${Math.floor(mins / 60)} 小时前` : `${Math.floor(mins / 1440)} 天前`;
    return `${ago}更新${snapshot.refreshFailed ? ' · 刚才没读到新的' : ''}`;
  }
  function asOfNote() {
    const text = asOfText();
    return text ? el('small', { class: 'sp-obs-asof num', title: formatWhen(snapshot.generatedAt) }, text) : null;
  }

  function boardDataSignature(data = {}) {
    if (data.loading) return 'loading';
    if (data.unavailable) return `unavailable:${Boolean(data.refreshFailed)}`;
    const slice = board === 'economy'
      ? (economyTrack === 'daigou'
        ? data.books?.daigou
        : (economyTrack === 'partner' || economyTrack === 'own')
          ? { book: data.books?.[economyTrack], mc: data.mercariStudio?.inTransitTotal }
          : data.personalFinance)
      : board === 'rhythm'
        ? { rhythm: data.rhythm, pulse: pulseState, undoing: [...undoingIds] }
        : board === 'projects'
          ? { projects: data.projects, meta: data.projectsPulseMeta }
          : data.fleet;
    try {
      return `${board}|${economyTrack}|${Boolean(data.refreshFailed)}|${JSON.stringify(slice ?? null)}`;
    } catch {
      return '';
    }
  }
  let lastRenderedSig = '';

  function render() {
    pendingRender = false;
    const active = document.activeElement;
    const focusKey = active?.dataset?.obsFocus && root.contains(active) ? active.dataset.obsFocus : null;
    const data = snapshot || {};
    const savedRootScroll = root.scrollTop || 0;
    const savedStageScroll = root.parentElement?.scrollTop || 0;
    let stageBody;
    if (data.loading) {
      stageBody = el('div', { class: 'sp-obs-body is-solo' },
        el('p', { class: 'sp-muted-note', role: 'status' }, '正在读取看板数据…'));
    } else if (data.unavailable) {
      // 接口读不到：一行浮字 + 一键重试，不画 ¥0、空曲线和空列表（那些看起来像「真的是零」）
      stageBody = el('div', { class: 'sp-obs-body is-solo' },
        el('div', { class: 'sp-inline-error', role: 'alert' },
          el('p', { class: 'sp-muted-note sp-obs-unavailable' }, '读不到，稍后再试'),
          el('button', {
            type: 'button',
            class: 'sp-inline-retry-btn',
            'data-obs-focus': 'retry-snapshot',
            'aria-disabled': String(retryingSnapshot),
            onclick: async (e) => {
              if (retryingSnapshot) return;
              const startedFrom = snapshot;
              retryingSnapshot = true;
              e.currentTarget.setAttribute('aria-disabled', 'true');
              try {
                const fresh = await (onRetrySnapshot?.() ?? fetchObservatorySnapshot({ force: true }));
                if (!root.isConnected) return;
                if (!onRetrySnapshot && snapshot === startedFrom && fresh && !fresh.unavailable) {
                  snapshot = fresh;
                  renderLatestSnapshot();
                }
                if (snapshot?.unavailable) toast('仍然读不到，稍后再试', 'error');
              } finally {
                retryingSnapshot = false;
                root.querySelector('[data-obs-focus="retry-snapshot"]')?.setAttribute('aria-disabled', 'false');
              }
            },
          }, '重试'),
        ));
    } else if (board === 'economy') {
      const bk = data.books || {};
      let trackBody;
      if (economyTrack === 'daigou') trackBody = renderDaigouBoard(bk.daigou || {});
      else if (economyTrack === 'partner' || economyTrack === 'own') {
        trackBody = renderBusinessBook(bk[economyTrack] || {}, economyTrack, data.mercariStudio || {});
      } else trackBody = renderLedgerBoard(data.personalFinance || {}, 'personal');
      stageBody = el('div', { class: 'sp-econ-wrap' },
        el('div', { class: 'sp-econ-head' }, renderEconomyTrackBar(), asOfNote()),
        trackBody);
    } else if (board === 'rhythm') stageBody = renderRhythmBoard(data.rhythm);
    else if (board === 'projects') stageBody = renderProjectsBoard(data.projects, data.projectsPulseMeta);
    else stageBody = renderFleetBoard(data.fleet);

    // 快照只更新机器读数和 HG 明细，切换标签不丢委托草稿或展开状态。
    if (board === 'fleet') {
      if (!fleetPanels.machines) initFleetTabs();
      fleetPanels.machines.replaceChildren(stageBody);
      const previous = fleetPanels.quotas.querySelector('.sp-fleet-hg');
      if (data.unavailable || data.loading) previous?.remove();
      else {
        const hg = renderHgQuotas(data.fleet, previous?.open);
        if (previous) previous.replaceWith(hg);
        else fleetPanels.quotas.append(hg);
      }
      stageBody = fleetLayout;
    }

    root.setAttribute('aria-label', board === 'economy' ? `经济 · ${ECONOMY_TRACKS[economyTrack]}` : BOARDS[board]);
    root.dataset.board = board;
    root.dataset.track = board === 'economy' ? economyTrack : '';
    if (root.firstElementChild?.firstElementChild !== stageBody) {
      root.replaceChildren(el('div', { class: 'sp-obs-column' }, stageBody));
    }
    lastRenderedSig = boardDataSignature(data);
    if (focusKey && document.activeElement === document.body) {
      const target = [...root.querySelectorAll('[data-obs-focus]')].find((node) => node.dataset.obsFocus === focusKey);
      (target || (focusKey === 'retry-snapshot' || focusKey.startsWith('rhythm-hour:') ? root : null))?.focus({ preventScroll: true });
    }
    if (savedRootScroll > 0) root.scrollTop = savedRootScroll;
    if (savedStageScroll > 0 && root.parentElement) root.parentElement.scrollTop = savedStageScroll;
  }

  function renderLedgerBoard(pf = {}, track = 'personal') {
    const isCompany = track === 'company';
    const sheetKind = isCompany ? 'company_finance' : 'personal_finance';
    const who = isCompany ? '公司' : '个人';
    const fxInfo = pf.fx || {};
    const expensesInJpy = expensesQuotedInYen(pf);
    const row = personalHeadline(pf);
    const spentBag = pf.monthSpentByCurrency || {};
    const budgetBag = pf.budgetByCurrency || {};
    const subBag = pf.subscriptionsByCurrency || { JPY: Number(pf.upcomingSubTotal) || 0 };
    const undatedSubs = Array.isArray(pf.undatedSubscriptions) ? pf.undatedSubscriptions : [];
    const nonzeroKeys = (bag) => Object.keys(bag || {}).filter((k) => {
      const n = presentFinite(bag[k]);
      return n != null && n !== 0;
    });
    const spentKeys = nonzeroKeys(spentBag);
    const budgetKeys = nonzeroKeys(budgetBag);
    const yenSpend = presentFinite(spentBag.JPY) || 0;
    const foreignSpend = spentKeys.filter((k) => k !== 'JPY');
    // 接口明确说支出没折进日元，而且这笔支出和预算不是同一币种：余量不写成一整笔日元。
    const onlyUnconvertedForeign = pf.monthSpentInJpy === false
      && !expensesInJpy
      && yenSpend === 0
      && foreignSpend.length > 0
      && row.hasBudget
      && !foreignSpend.some((k) => budgetKeys.includes(k));
    const budgetText = row.budgetText || formatMoneyLines(budgetBag);
    const spentText = onlyUnconvertedForeign ? formatMoneyLines(spentBag) : row.spentText;
    const spentSub = onlyUnconvertedForeign
      ? '还没折成日元'
      : (row.usedPct != null
        ? `占月度预算 ${row.usedPct}%`
        : (isCompany ? '仅计公司经营流水' : '仅计个人生活日常流水'));
    const remainingText = !row.hasBudget
      ? '弹性记录'
      : (onlyUnconvertedForeign ? '尚未折算' : row.remText);
    const remainingSub = !row.hasBudget
      ? '尚未设月度上限 · 点击查看'
      : (onlyUnconvertedForeign
        ? `总预算 ${budgetText.split('\n').join(' · ')} · 还没折进来`
        : `总预算 ${budgetText.split('\n').join(' · ')}`);

    const kpiRow = el('div', { class: 'sp-kpi-strip' },
      buildKpiTile(`本月${who}支出`, spentText, spentSub, () =>
        openCellarSheet({ kind: sheetKind, id: 'month', label: `本月${who}支出明细`, onAskNijika })),
      buildKpiTile(
        row.hasBudget ? '月度预算余量' : `${who}预算状态`,
        remainingText,
        remainingSub,
        () => openCellarSheet({ kind: sheetKind, id: 'budget', label: `${who}预算余量核对`, onAskNijika }),
      ),
      buildKpiTile(
        `${who}固定订阅`,
        subscriptionTileValue(subBag, undatedSubs),
        subscriptionTileCaption(subBag, undatedSubs),
        () => openCellarSheet({ kind: sheetKind, id: 'subscriptions', label: `${who}订阅清单`, onAskNijika }),
      ),
    );

    const chartCard = buildInteractiveCurveCard({
      title: isCompany ? '近期公司经营支出脉络' : '近期个人日常支出脉络',
      subtitle: pf.note || (isCompany ? '仅计公司经营流水 · 与个人生活账分轨' : '仅计个人开销与订阅 · 代购周转金独立分轨'),
      points: (pf.series || []).map((d) => {
        const bag = d.amounts && Object.keys(d.amounts).length ? d.amounts : null;
        // 每天的袋子自己说明币种。订阅折成了，不能把还没折的人民币读数印成日元。
        const bagHasForeign = Boolean(bag && Object.keys(bag).some((k) => k !== 'JPY' && Number(bag[k]) !== 0));
        const valueText = bag
          ? ((expensesInJpy && !bagHasForeign) ? formatYen(d.amount) : formatMoneyLines(bag))
          : (expensesInJpy || !pf.currency || pf.currency === 'JPY'
            ? formatYen(d.amount)
            : formatMoneyLines({ [pf.currency]: d.amount || 0 }));
        return {
          xLabel: d.date,
          value: d.amount,
          valueText,
          active: bag ? Object.values(bag).some((v) => Number(v) !== 0) : Math.abs(Number(d.amount) || 0) > 0,
          detail: d.label || `${d.date} ${who}消费`,
          ref: d.ref || { kind: sheetKind, id: d.fullDate || d.date },
        };
      }),
      accent: isCompany ? 'emerald' : 'amber',
    });

    const personalCats = pf.categories || [];
    const personalCurrencies = new Set(personalCats.map((item) => String(item.currency || 'JPY').toUpperCase()));
    const personalCatTotal = personalCurrencies.size <= 1
      ? personalCats.reduce((acc, item) => acc + Math.max(0, Number(item.amount) || 0), 0)
      : 0;
    const catList = personalCats.map((c) => {
      const rawPct = personalCatTotal > 0
        ? (Math.max(0, Number(c.amount) || 0) / personalCatTotal) * 100
        : (Number.isFinite(Number(c.ratio)) ? Number(c.ratio) : 0);
      const barW = rawPct <= 0 ? 0 : Math.min(100, Number(rawPct.toFixed(2)));
      return el('button', {
        type: 'button',
        class: 'sp-bar-row',
        onclick: () => openCellarSheet({
          kind: c.ref?.kind || sheetKind,
          id: c.ref?.id || c.name,
          label: `${who}账 · ${c.name}`,
          onAskNijika,
        }),
      },
        el('div', { class: 'sp-bar-labels' },
          el('span', { class: 'sp-bar-name' }, c.name),
          el('strong', { class: 'num sp-bar-val' }, formatMoneyLines({ [c.currency || 'JPY']: c.amount })),
        ),
        el('div', { class: 'sp-bar-track' },
          el('span', { class: `sp-bar-fill ${isCompany ? 'is-emerald' : 'is-amber'}`, style: `width:${barW}%;${barW > 0 ? 'min-width:2px;' : ''}` }),
        ),
      );
    });

    const catCard = el('section', { class: 'sp-glass-card sp-obs-side-card' },
      el('div', { class: 'sp-card-head-compact' },
        el('h2', { class: 'sp-card-h2' }, isCompany ? '经营去向构成' : '生活去向构成'),
        el('span', { class: 'sp-card-caption' }, '点按核对凭条'),
      ),
      el('div', { class: 'sp-bar-list' },
        ...(catList.length ? catList : [el('p', { class: 'sp-muted-note' }, isCompany ? '本月尚无公司分类支出记录。' : '这个月还没有支出，记了账会自动分类。')]),
      ),
    );

    const recentCard = renderRecentTxCard({
      title: isCompany ? '近期公司收支明细' : '近期个人收支明细',
      emptyText: isCompany ? '近期还没有公司收支记录。' : '近期还没有个人收支记录。',
      items: pf.recentItems || [],
      sheetKind,
      defaultBook: isCompany ? '合伙卡牌' : '个人收支',
      isMultiBook: isCompany,
      onAskNijika,
    });

    const noteText = ledgerFxNote(fxInfo, pf);
    return el('div', { class: 'sp-obs-body' },
      kpiRow,
      noteText ? el('p', { class: 'sp-fx-note' }, noteText) : null,
      el('div', { class: 'sp-obs-split' }, chartCard, catCard),
      recentCard,
    );
  }

  function renderRecentTxCard({ title, emptyText, items, sheetKind, defaultBook, isMultiBook = false, onAskNijika }) {
    const visible = Array.isArray(items) ? items.slice(0, 12) : [];
    const listNode = visible.length
      ? el('div', { class: 'sp-tx-list' },
          ...visible.map((it) => {
            const metaParts = [
              isMultiBook ? it.book : '',
              it.category,
              it.bookBy === 'guess' ? '待确认' : '',
              it.voidReason ? `不计入（${it.voidReason}）` : '',
              it.note,
            ].filter(Boolean);
            const dateLabel = it.onDate && it.onDate.length >= 10
              ? `${it.onDate.slice(5, 7)}/${it.onDate.slice(8, 10)}`
              : (it.onDate || '—');
            return el('button', {
              type: 'button',
              class: `sp-tx-row${it.voidReason ? ' is-void' : ''}`,
              onclick: () => openCellarSheet({
                kind: it.ref?.kind || sheetKind,
                id: it.ref?.id || it.id,
                label: it.merchant || it.category || title,
                onAskNijika,
              }),
            },
              el('span', { class: 'sp-tx-date num' }, dateLabel),
              el('span', { class: 'sp-tx-main' },
                el('strong', { class: 'sp-tx-title' }, it.merchant || it.category || '收支记录'),
                metaParts.length ? el('span', { class: 'sp-tx-meta' }, metaParts.join(' · ')) : null,
              ),
              el('span', { class: 'sp-tx-right num' },
                el('strong', { class: `sp-tx-amt${it.direction === '收入' ? ' is-pos' : ''}` }, it.amountLabel || ''),
                el('span', { class: 'sp-tx-edit-cue' }, '修改 ›'),
              ),
            );
          }),
        )
      : el('p', { class: 'sp-muted-note' }, emptyText);

    return el('section', { class: 'sp-glass-card sp-obs-recent-card' },
      el('div', { class: 'sp-card-head-compact' },
        el('div', {},
          el('h2', { class: 'sp-card-h2' }, title),
          el('span', { class: 'sp-card-caption' }, visible.length ? '点按任意一笔可核对或改归属账本' : '可直接手动补记'),
        ),
        el('div', { class: 'sp-obs-recent-actions' },
          el('button', {
            type: 'button',
            class: 'sp-btn sp-btn-secondary sp-btn-sm',
            onclick: () => openFinanceCreateDialog({ book: defaultBook }),
          }, '+ 记一笔'),
          el('button', {
            type: 'button',
            class: 'sp-btn sp-btn-ghost sp-btn-sm',
            onclick: () => openCellarSheet({ kind: sheetKind, id: 'recent', label: `${title}（全部）`, onAskNijika }),
          }, '全部流水'),
        ),
      ),
      listNode,
    );
  }

  function renderDaigouBoard(dg = {}) {
    const sheet = (id, label) => () => openCellarSheet({ kind: 'book_daigou', id, label, onAskNijika });
    const owed = dg.outstandingByCurrency || {};
    const owedKeys = Object.keys(owed);
    const moneyOf = (bag) => (Object.keys(bag || {}).length ? formatMoneyLines(bag) : formatYen(0));
    const kpiRow = el('div', { class: 'sp-kpi-strip' },
      buildKpiTile('还没收回', moneyOf(owed), owedKeys.length ? '垫出去的减掉对方已还的' : '没有在外面的钱',
        sheet('recent', '代购流水')),
      buildKpiTile('一共垫过', moneyOf(dg.paidByCurrency), `${dg.count || 0} 笔 · 本月 ${moneyOf(dg.paidMonthByCurrency).split('\n').join(' · ')}`,
        sheet('recent', '代购流水')),
      buildKpiTile('对方已还', moneyOf(dg.backByCurrency), '记成代购收入的', sheet('recent', '代购流水')),
    );
    const items = Array.isArray(dg.items) ? dg.items : [];
    const rows = items.map((it) => {
      const back = it.direction === '收入';
      return el('button', {
        type: 'button',
        class: 'sp-bar-row sp-book-row',
        onclick: () => openCellarSheet({ kind: it.ref?.kind || 'book_daigou', id: it.ref?.id || String(it.id), label: `代购 · ${it.merchant || it.date}`, onAskNijika }),
      },
        el('div', { class: 'sp-bar-labels' },
          el('span', { class: 'sp-bar-name' }, [it.merchant || '代购', it.person ? `替 ${it.person}` : ''].filter(Boolean).join(' · ')),
          el('strong', { class: `num sp-bar-val${back ? ' is-in' : ''}` },
            `${back ? '+' : '−'}${formatMoneyLines({ [it.currency || 'JPY']: it.amount })}`),
        ),
        el('span', { class: 'sp-book-meta' }, `${it.fullDate || it.date}${back ? ' · 对方还的' : ''}`),
      );
    });
    const listCard = el('section', { class: 'sp-glass-card sp-obs-side-card' },
      el('div', { class: 'sp-card-head-compact' },
        el('h2', { class: 'sp-card-h2' }, '代购流水'),
        el('span', { class: 'sp-card-caption' }, '点按核对原件'),
      ),
      el('div', { class: 'sp-bar-list' },
        ...(rows.length ? rows : [el('p', { class: 'sp-muted-note' }, '还没有记成代购的流水。替别人买东西时在对话中注明「这是代购」，就会记在这里。')]),
      ),
    );
    return el('div', { class: 'sp-obs-body' },
      kpiRow,
      el('p', { class: 'sp-fx-note' }, dg.note || '替别人垫的钱 · 不算你的收支 · 对方还钱记一笔代购收入就会扣掉'),
      el('div', { class: 'sp-obs-split is-list-only' }, listCard),
    );
  }

  function renderBusinessBook(b = {}, track = 'partner', mc = {}) {
    // 合伙卡牌和自营生意同一个排法：利润、实收、这本账的支出；每日实收；支出去向和拿不准的几笔
    const isPartner = track === 'partner';
    const kind = isPartner ? 'book_partner' : 'book_own';
    const name = isPartner ? '合伙卡牌' : '自营生意';
    const rough = Number(b.costMissing || 0) > 0 || (Array.isArray(b.gaps) && b.gaps.length > 0);
    const kpiRow = el('div', { class: 'sp-kpi-strip' },
      buildKpiTile(rough ? '近 30 日你的利润（约）' : '近 30 日你的利润', formatYen(b.profitJpy || 0),
        isPartner ? '和合伙人各一半，这是你那一半' : '全算你的',
        () => openCellarSheet({ kind, id: 'orders-30d', label: `${name}近 30 日实收订单`, onAskNijika }), 'is-emerald'),
      buildKpiTile('近 30 日实收', formatYen(b.received30d || 0),
        `${b.orders30d || 0} 单${isPartner ? ' · 两人合计' : ''}`,
        () => openCellarSheet({ kind, id: 'orders-30d', label: `${name}近 30 日实收订单`, onAskNijika })),
      buildKpiTile('近 30 日支出', formatYen(b.spent30d || 0),
        isPartner ? '在日本买卡、运费等，两人一起摊' : '在日本买的货和费用',
        () => openCellarSheet({ kind, id: 'expense30d', label: `${name}近 30 日支出`, onAskNijika })),
    );
    const gaps = Array.isArray(b.gaps) ? b.gaps : [];
    const notes = [];
    if (isPartner && Number(mc.inTransitTotal || 0) > 0) notes.push(`在途待回款 ${formatYen(mc.inTransitTotal)}（整店，没分合伙和自营）`);
    if (gaps.length) notes.push(`利润按现在登记的成本算：${gaps.join('；')}`);

    const chartCard = buildInteractiveCurveCard({
      title: '每日实收',
      subtitle: b.note || (isPartner ? '和合伙人一起做的卡牌' : '自己进货卖的周边和其他东西'),
      points: (b.series || []).map((d) => ({
        xLabel: d.date,
        value: d.revenue,
        valueText: formatYen(d.revenue),
        detail: d.label || `${d.date} 实收`,
        ref: d.ref || { kind, id: d.fullDate || d.date },
      })),
      accent: 'emerald',
    });

    const bookCats = b.categories || [];
    const bookCurrencies = new Set(bookCats.map((item) => String(item.currency || 'JPY').toUpperCase()));
    const bookCatTotal = bookCurrencies.size <= 1
      ? bookCats.reduce((acc, item) => acc + Math.max(0, Number(item.amount) || 0), 0)
      : 0;
    const catRows = bookCats.map((c) => {
      const rawPct = bookCatTotal > 0
        ? (Math.max(0, Number(c.amount) || 0) / bookCatTotal) * 100
        : (Number.isFinite(Number(c.ratio)) ? Number(c.ratio) : 0);
      const barW = rawPct <= 0 ? 0 : Math.min(100, Number(rawPct.toFixed(2)));
      return el('button', {
        type: 'button',
        class: 'sp-bar-row',
        onclick: () => openCellarSheet({ kind: c.ref?.kind || kind, id: c.ref?.id || c.name, label: `${name} · ${c.name}`, onAskNijika }),
      },
        el('div', { class: 'sp-bar-labels' },
          el('span', { class: 'sp-bar-name' }, c.name),
          el('strong', { class: 'num sp-bar-val' }, formatMoneyLines({ [c.currency || 'JPY']: c.amount })),
        ),
        el('div', { class: 'sp-bar-track' },
          el('span', { class: 'sp-bar-fill is-emerald', style: `width:${barW}%;${barW > 0 ? 'min-width:2px;' : ''}` }),
        ),
      );
    });
    const unsure = Number(b.unsureCount || 0);
    const sideCard = el('section', { class: 'sp-glass-card sp-obs-side-card' },
      el('div', { class: 'sp-card-head-compact' },
        el('h2', { class: 'sp-card-h2' }, '支出去向'),
        el('span', { class: 'sp-card-caption' }, '近 30 日 · 点按核对'),
      ),
      el('div', { class: 'sp-bar-list' },
        ...(catRows.length ? catRows : [el('p', { class: 'sp-muted-note' }, `近 30 天${name}没有记到支出。`)]),
      ),
      unsure ? el('button', {
        type: 'button',
        class: 'sp-book-unsure',
        onclick: () => openCellarSheet({ kind: b.unsureRef?.kind || kind, id: b.unsureRef?.id || 'guess', label: `拿不准是不是${name}的`, onAskNijika }),
      }, `${unsure} 笔拿不准是不是${name}的，先放在这里 · 看看`) : null,
    );

    const recentCard = renderRecentTxCard({
      title: `近期${name}明细`,
      emptyText: `近期还没有${name}流水。`,
      items: b.recentItems || [],
      sheetKind: kind,
      defaultBook: b.book || name,
      isMultiBook: false,
      onAskNijika,
    });

    return el('div', { class: 'sp-obs-body' },
      kpiRow,
      ...notes.map((t) => el('p', { class: 'sp-fx-note' }, t)),
      el('div', { class: 'sp-obs-split' }, chartCard, sideCard),
      recentCard,
    );
  }

  function renderMercariBoard(mc = {}) {
    // 2026-11-12：这里原来写「落袋净利」「净毛利率」「物流全程追踪正常」，是拿两人合计的实收减在日本买卡的钱，
    // 没扣共同卡牌的进货成本，也没按两人各一半分；物流系统也没在追。用户随后定了规则并说「只显示我自己的利润」：
    // 第一格是你自己的利润（自己的谷子全算、共同卡牌算一半，按现在登记的成本），缺什么在下面那张卡里照实写。
    const shop = mc.shop || {};
    const mine = shop.mine || {};
    const cost = shop.cost || {};
    const counted = Number(shop.orders || 0) - Number(mine.unassigned?.orders || 0);
    const rough = Array.isArray(shop.gaps) && shop.gaps.length;
    const costSub = !counted
      ? '还没有同步到已完结的订单'
      : (cost.missing_orders ? `还缺 ${cost.missing_orders} 单，补上以后利润会变少` : '每一单的成本都登记了');
    const kpiRow = el('div', { class: 'sp-kpi-strip' },
      buildKpiTile(rough ? '近 30 日你的利润（约）' : '近 30 日你的利润', formatYen(mine.profit_jpy || 0), '自己的谷子全算 · 共同卡牌算一半', () =>
        openCellarSheet({ kind: 'mercari', id: 'settled-30d', label: '煤炉近 30 日已结算的单', onAskNijika }), 'is-emerald'),
      buildKpiTile('在途待回款', formatYen(mc.inTransitTotal || 0), '买家已拍下，还没完结 · 整店的数', () =>
        openCellarSheet({ kind: 'mercari', id: 'in-transit', label: '煤炉在途的单', onAskNijika })),
      buildKpiTile('进货成本登记', `${Number(cost.known_orders || 0)} / ${counted} 单`, costSub, () =>
        openCellarSheet({ kind: 'mercari', id: 'cost', label: '煤炉已结算的单', onAskNijika })),
    );

    const gaps = Array.isArray(shop.gaps) ? shop.gaps : [];
    const gapCard = gaps.length ? el('section', { class: 'sp-glass-card sp-obs-side-card' },
      el('h2', { class: 'sp-card-h2' }, '这个利润是按现在登记的成本算的'),
      el('p', { class: 'sp-muted-note' }, `${gaps.join('；')}。`),
    ) : null;

    const chartCard = buildInteractiveCurveCard({
      title: '每日实收',
      subtitle: '整店每天到账的钱 · 卡牌那部分有合伙人的一半',
      points: (mc.series || []).map((d) => ({
        xLabel: d.date,
        value: d.revenue,
        valueText: formatYen(d.revenue),
        detail: d.label || `${d.date} 结算 ${d.count || 0} 单`,
        ref: d.ref || { kind: 'mercari', id: d.fullDate || d.date },
      })),
      accent: 'emerald',
    });

    const maxCount = Math.max(1, ...(mc.funnel || []).map((f) => f.count || 0));
    const funnelRows = (mc.funnel || []).map((f) => el('button', {
      type: 'button',
      class: 'sp-funnel-row',
      onclick: () => openCellarSheet({
        kind: 'mercari',
        id: f.stage || f.label,
        label: `煤炉经营 · ${f.label}`,
        onAskNijika,
      }),
    },
      el('div', { class: 'sp-funnel-top' },
        el('span', { class: 'sp-funnel-name' }, f.label),
        el('span', { class: 'num sp-funnel-count' }, `${f.count} 单 · ${formatYen(f.amount)}`),
      ),
      el('div', { class: 'sp-bar-track' },
        el('span', {
          class: `sp-bar-fill ${f.stage === 'settled' ? 'is-emerald' : 'is-amber'}`,
          style: `width:${Math.max(10, Math.round(((f.count || 0) / maxCount) * 100))}%`,
        }),
      ),
    ));

    const funnelCard = el('section', { class: 'sp-glass-card sp-obs-side-card' },
      el('div', { class: 'sp-card-head-compact' },
        el('h2', { class: 'sp-card-h2' }, '在途与结算漏斗'),
        el('span', { class: 'sp-card-caption' }, '点击查看单号'),
      ),
      el('div', { class: 'sp-funnel-list' }, ...funnelRows),
    );

    return el('div', { class: 'sp-obs-body' },
      kpiRow,
      gapCard,
      el('div', { class: 'sp-obs-split' }, chartCard, funnelCard),
    );
  }

  function renderRhythmBoard(rt = {}) {
    const rings = rt.rings || {};
    // 没有数据就是「待同步」和空环，不放看起来像真的示例数字
    const focus = rings.focus || { current: 0, target: 4, label: '深度专注', display: '待同步' };
    const sleep = rings.sleep || { current: 0, target: 7.5, label: '昨夜睡眠', display: '待同步', detail: '' };
    const walk = rings.walk || { current: 0, target: 45, label: '离屏透气', display: '待同步' };
    const hasScore = Number.isFinite(rt.scorePct);

    const ringSvg = buildConcentricRingsSvg([
      { ratio: safeRatio(focus.current, focus.target), color: 'var(--sp-ring-1)', r: 58 },
      { ratio: safeRatio(sleep.current, sleep.target), color: 'var(--sp-ring-2)', r: 44 },
      { ratio: safeRatio(walk.current, walk.target), color: 'var(--sp-ring-3)', r: 30 },
    ], hasScore ? rt.scorePct : '—');

    const ringLegend = el('div', { class: 'sp-ring-legend' },
      buildRingStatItem('is-r1', focus.label, focus.display, focus.label === '屏幕活跃' ? '今天在屏幕前' : '写代码和读东西'),
      buildRingStatItem('is-r2', sleep.label, sleep.display, sleep.detail || ''),
      // 步数是哪天的由后端给：不是今天的照实写「昨天的数」「前天的数」，不冒充今天
      buildRingStatItem('is-r3', walk.label, walk.display, walk.dayLabel ? (walk.isToday ? '今天' : `${walk.dayLabel}的数`) : ''),
    );

    const ringsCard = el('section', { class: 'sp-glass-card sp-rhythm-rings-card' },
      el('div', { class: 'sp-card-head-compact' },
        el('h2', { class: 'sp-card-h2' }, '今日身心三环'),
        el('span', { class: 'sp-pill-tag num' }, hasScore ? `节律状态 ${rt.scorePct} 分` : '节律状态 待同步'),
      ),
      el('div', { class: 'sp-rings-layout' }, ringSvg, ringLegend),
      rt.nijikaNote ? el('p', { class: 'sp-nijika-whisper-box' }, rt.nijikaNote) : null,
    );

    const phoneCard = renderPhoneCard(rt.phone);
    const scheduleSec = renderRhythmScheduleSection();
    const healthWallSec = renderHealthHighlightsSection();
    const hourly = Array.isArray(rt.hourly) ? rt.hourly : [];
    if (!hourly.length) {   // 没有屏幕记录就照实说，不画示例柱子
      rhythmHour = null;
      return el('div', { class: 'sp-obs-body is-rhythm' }, ringsCard,
        el('section', { class: 'sp-glass-card sp-spectrum-card' },
          el('div', { class: 'sp-card-head-compact' }, el('h2', { class: 'sp-card-h2' }, '电脑 · 今天的屏幕节律')),
          el('p', { class: 'sp-muted-note' }, '今天还没有屏幕记录同步过来。'),
        ), phoneCard, scheduleSec, healthWallSec);
    }
    const defaultBarIdx = (() => {
      for (let i = hourly.length - 1; i >= 0; i--) {
        if (!hourly[i].future && (hourly[i].minutes || 0) > 0) return i;
      }
      const firstFuture = hourly.findIndex((h) => h.future);
      return firstFuture > 0 ? firstFuture - 1 : hourly.length - 1;
    })();
    const heldBarIdx = hourly.findIndex((h) => String(h.hour) === rhythmHour);
    const selectedBarIdx = heldBarIdx >= 0 ? heldBarIdx : defaultBarIdx;
    if (heldBarIdx < 0) rhythmHour = null;
    const initBar = hourly[selectedBarIdx];
    const readout = el('span', { class: 'sp-card-caption num' }, `${initBar.hour}:00 · ${initBar.label}`);
    const denseHours = hourly.length > 14;

    // 右上角的读数说的是哪一根柱子：那根描边，鼠标或键盘移到别的柱子上就跟着换
    const pickBar = (node, h) => {
      rhythmHour = String(h.hour);
      readout.textContent = `${h.hour}:00 · ${h.label || `${h.minutes} 分钟`}`;
      node.parentElement?.querySelector('.sp-spectrum-col.is-current')?.classList.remove('is-current');
      node.classList.add('is-current');
    };

    const bars = hourly.map((h, idx) => {
      // 柱高只按真实分钟数：没活动的小时留一小截底，还没到的小时不画
      const mins = h.future ? 0 : Number(h.minutes || 0);
      const pct = mins > 0 ? Math.max(8, Math.min(100, Math.round((mins / 60) * 100))) : (h.future ? 0 : 3);
      const showHr = !denseHours || (idx % 3 === 0);
      const btn = el('button', {
        type: 'button',
        class: `sp-spectrum-col is-${h.kind || 'create'}${h.future ? ' is-future' : ''}${!h.future && mins <= 0 ? ' is-idle' : ''}${idx === selectedBarIdx ? ' is-current' : ''}`,
        'aria-label': `${h.hour}:00 ${h.label || ''}`,
        'data-obs-focus': `rhythm-hour:${h.hour}`,
        onmouseenter: (e) => pickBar(e.currentTarget, h),
        onfocus: (e) => pickBar(e.currentTarget, h),
        onclick: () => openCellarSheet({
          kind: 'rhythm',
          id: h.hour,
          label: `${h.hour}:00 时段节律记录`,
          onAskNijika,
        }),
      },
        el('span', { class: 'sp-spectrum-bar-wrap' },
          el('span', { class: 'sp-spectrum-bar', style: `height:${pct}%` }),
        ),
        el('small', { class: 'num sp-spectrum-hr' }, showHr ? h.hour : '\u00A0'),
      );
      return btn;
    });

    const spectrumCard = el('section', { class: 'sp-glass-card sp-spectrum-card' },
      el('div', { class: 'sp-card-head-compact' },
        el('h2', { class: 'sp-card-h2' }, '电脑 · 今天的屏幕节律'),   // 下面还有手机一栏，写明这张是电脑
        readout,
      ),
      el('div', { class: 'sp-spectrum-stage' }, ...bars),
      el('div', { class: 'sp-spectrum-key' },
        el('span', { class: 'sp-key-item is-create' }, '屏幕活跃'),
        el('span', { class: 'sp-key-item is-read' }, '精读输入'),
        el('span', { class: 'sp-key-item is-talk' }, '往来沟通'),
        el('span', { class: 'sp-key-item is-none' }, '没有活动'),
      ),
    );

    return el('div', { class: 'sp-obs-body is-rhythm' }, ringsCard, spectrumCard, phoneCard, scheduleSec, healthWallSec);
  }

  function renderRhythmScheduleSection() {
    const effectiveNow = now || new Date();
    const rawSched = pulseState?.upcomingSchedule || [];
    const schedule7d = filterUpcoming7d(rawSched, effectiveNow);
    const isViewer = Boolean(pulseState?.isViewer || isViewerSessionSync());

    const rows = schedule7d.map((s) => {
      const canUndo = Boolean(s.isLocal && s.undoItemId != null && !isViewer);
      const isUndoing = undoingIds.has(s.undoItemId);
      return el('div', { class: 'sp-rhythm-sched-row', role: 'listitem' },
        el('div', { class: 'sp-rhythm-sched-main' },
          el('span', { class: 'sp-rhythm-sched-time num' }, s.timeText),
          el('strong', { class: 'sp-rhythm-sched-title' }, s.title),
          s.location ? el('span', { class: 'sp-rhythm-sched-loc' }, s.location) : null,
        ),
        canUndo ? el('button', {
          type: 'button',
          class: 'sp-rhythm-undo-btn',
          disabled: isUndoing,
          'aria-label': `撤回日程「${s.title}」`,
          onclick: () => handleUndoSchedule(s),
        }, isUndoing ? '撤回中' : '撤回') : null,
      );
    });

    return el('section', { class: 'sp-glass-card sp-rhythm-schedule-sec' },
      el('div', { class: 'sp-card-head-compact' },
        el('h2', { class: 'sp-card-h2' }, '近期日程'),
        el('span', { class: 'sp-card-caption num' }, schedule7d.length ? `未来 7 天 · ${schedule7d.length} 项` : '未来 7 天'),
      ),
      rows.length
        ? el('div', { class: 'sp-rhythm-sched-list', role: 'list' }, ...rows)
        : el('p', { class: 'sp-muted-note' }, '未来 7 天暂时没有排定的日程。'),
    );
  }

  function buildMiniTrendBars(trend7d) {
    if (!Array.isArray(trend7d) || trend7d.length < 2) return null;
    const min = Math.min(...trend7d);
    const max = Math.max(...trend7d);
    const span = max - min;
    return el('div', { class: 'sp-health-spark', 'aria-hidden': 'true' },
      ...trend7d.map((v, idx) => {
        const pct = span <= 0 ? 56 : Math.round(24 + ((v - min) / span) * 76);
        const isLatest = idx === trend7d.length - 1;
        return el('span', {
          class: `sp-health-spark-bar${isLatest ? ' is-latest' : ''}`,
          style: `height:${pct}%`,
        });
      }),
    );
  }

  function renderHealthHighlightsSection() {
    const effectiveNow = now || new Date();
    const groups = Array.isArray(pulseState?.healthGroups)
      ? pulseState.healthGroups
      : groupHealthHighlights(pulseState?.healthHighlights || [], effectiveNow);
    const totalCount = groups.reduce((sum, g) => sum + g.items.length, 0);

    return el('section', { class: 'sp-glass-card sp-health-wall-sec' },
      el('div', { class: 'sp-card-head-compact' },
        el('h2', { class: 'sp-card-h2' }, '身心指标总览'),
        el('span', { class: 'sp-card-caption num' }, totalCount ? `已同步 ${totalCount} 项生理与活动指标` : 'Apple Health'),
      ),
      groups.length
        ? el('div', { class: 'sp-health-groups' },
            ...groups.map((g) => el('div', { class: 'sp-health-group' },
              el('h3', { class: 'sp-health-cat-title' }, g.category),
              el('div', { class: 'sp-health-grid' },
                ...g.items.map((m) => el('div', { class: 'sp-health-cell' },
                  el('div', { class: 'sp-health-cell-top' },
                    el('span', { class: 'sp-health-label' }, m.label),
                    m.syncText ? el('span', { class: 'sp-health-sync num' }, m.syncText) : null,
                  ),
                  el('div', { class: 'sp-health-cell-body' },
                    el('div', { class: 'sp-health-num-wrap' },
                      el('strong', { class: 'sp-health-val num' }, m.valueText),
                      m.unit ? el('span', { class: 'sp-health-unit' }, m.unit) : null,
                    ),
                    buildMiniTrendBars(m.trend7d),
                  ),
                )),
              ),
            )),
          )
        : el('p', { class: 'sp-muted-note' }, '尚未收到近期生理与活动指标记录。'),
    );
  }

  // 手机的屏幕使用。记录是从电脑上读同步过来的，会晚几个小时到一天：
  // 所以昨天给一整天，今天只画已经同步到的小时；还没同步到的小时只留一道淡虚线，不画成「没用」，
  // 从几点起还不知道就写在那一行的标题旁边
  function renderPhoneCard(phone) {
    if (!phone) return null;   // 从没同步到过：不画这一栏
    const now = new Date();
    const synced = phone.syncedUntil;
    const dayStart = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate());
    const dayGap = synced ? Math.round((dayStart(now) - dayStart(synced)) / 86400000) : 99;   // 同步到的那一刻是今天(0)、昨天(1)还是更早
    const hh = synced ? `${String(synced.getHours()).padStart(2, '0')}:${String(synced.getMinutes()).padStart(2, '0')}` : '';
    const syncedHour = synced ? synced.getHours() + (synced.getMinutes() > 0 ? 1 : 0) : 0;
    // 每一行从哪个小时起还不知道：同步到的时刻落在这一天就从那个小时起，更早就是这一天整天都还没到
    const unknownFrom = (rowGap) => (dayGap === rowGap ? syncedHour : (dayGap > rowGap ? 0 : 24));
    // 手机自己实时报的那一路（只含自动化里勾选的 App）：接在电脑那份后面，从它开始有的那个小时起
    const live = phone.live;
    const liveGap = live ? Math.round((dayStart(now) - dayStart(live.since)) / 86400000) : 99;
    const liveFrom = (rowGap) => (!live ? 24 : (liveGap === rowGap ? live.since.getHours() : (liveGap > rowGap ? 0 : 24)));

    const stamp = (d) => d ? `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}` : '时间未知';
    const dayRow = (name, day, rowGap) => {
      const from = unknownFrom(rowGap);
      const lf = Math.max(from, liveFrom(rowGap));
      const lastHour = rowGap === 0 ? now.getHours() : 23;      // 这一行里已经过去的最后一个小时
      const isLive = (idx) => Boolean(live) && idx >= lf && idx <= lastHour;
      const hasLive = Boolean(live) && lf <= lastHour;
      const pending = from >= 24 ? '' : (hasLive
        ? `同步 ${synced ? stamp(synced) : '暂无'} · 快捷指令 ${stamp(live.last)}`
        : (from <= 0
          ? (synced ? `还没同步到，上次到${dayGap === 1 ? '昨天' : `${synced.getMonth() + 1} 月 ${synced.getDate()} 日`} ${hh}` : '还没同步到')
          : `${hh} 以后还没同步到`));
      const head = el('div', { class: 'sp-phone-day-head' },
        el('h2', { class: 'sp-card-h2' }, `手机 · ${name}`),
        pending ? el('span', { class: 'sp-phone-sync num', title: hasLive ? `同步记录截至 ${synced ? stamp(synced) : '暂无'}；快捷指令仅覆盖已配置 App，最后事件 ${stamp(live.last)}` : pending }, pending) : null,
        day ? el('span', { class: 'sp-phone-total num' }, fmtMinutes(day.minutes)) : null,
      );
      const hours = day ? day.hours : Array.from({ length: 24 }, (_, h) => ({ hour: String(h).padStart(2, '0'), minutes: 0, app: '' }));
      const strip = el('div', { class: 'sp-phone-strip', role: 'img', 'aria-label': `${name}手机每小时的使用` },
        ...hours.map((h, idx) => {
          const liveHour = isLive(idx);
          const unknown = idx >= from && !liveHour;
          const tip = unknown ? `${h.hour}:00 · 还没同步到`
            : (h.minutes > 0 ? `${h.hour}:00 · ${h.app ? `${h.app} 等 ` : ''}${h.minutes} 分钟${liveHour ? '（快捷指令补充，仅已配置 App）' : ''}`
              : `${h.hour}:00 · ${liveHour ? '暂无已配置 App 的记录' : '没在用'}`);
          return el('span', { class: `sp-phone-cell${unknown ? ' is-unknown' : ''}${liveHour ? ' is-live' : ''}`, title: tip },
            el('span', { class: 'sp-phone-track' },
              el('span', { class: 'sp-phone-bar', style: `height:${unknown || h.minutes <= 0 ? 0 : Math.max(10, Math.min(100, Math.round((h.minutes / 60) * 100)))}%` }),
            ),
            el('small', { class: 'num sp-phone-hr' }, idx % 6 === 0 ? h.hour : '\u00A0'),   // 和上面电脑那张图一样：小时写在那一格正下方
          );
        }),
      );
      const top = day ? day.topApps.slice(0, 3) : [];
      const apps = top.length
        ? el('p', { class: 'sp-phone-apps' }, ...top.map((a) => el('span', {}, `${a.app} ${fmtMinutes(a.minutes)}`)))   // 一个 App 一段，换行不从名字中间断
        : null;
      return el('div', { class: 'sp-phone-day' }, head, strip, apps);
    };

    return el('section', { class: 'sp-glass-card sp-phone-card' },
      dayRow('昨天', phone.yesterday, 1),
      dayRow('今天', phone.today, 0),
    );
  }

  function fmtMinutes(m) {
    const n = Math.max(0, Math.round(Number(m || 0)));
    if (n < 60) return `${n} 分钟`;
    return n % 60 ? `${Math.floor(n / 60)} 小时 ${n % 60} 分` : `${Math.floor(n / 60)} 小时`;
  }

  const GENERIC_MILESTONE_RE = /^(?:暂无(?:近期)?(?:明确)?(?:进展|动态|记录|更新|阶段总结)|无(?:近期|明显|实质)?(?:进展|动态|记录|更新)|没有(?:近期|明显|实质)?(?:进展|动态)|待整理|待补充|持续推进中?|正常推进中?|稳定运行中?|进行中|在推进|在册)$/i;
  const isGenericMilestone = (text) => {
    const s = String(text || '').trim();
    if (!s) return true;
    return GENERIC_MILESTONE_RE.test(s) || /(?:暂无(?:明确|实质)?进展|近期无(?:明显|实质)?进展|没有(?:明显|实质)?进展)/.test(s);
  };

  let projectView;
  let pendingProjects = null;
  function renderProjectsBoard(projects = [], pulseMeta = null) {
    if (!projectView) {
      projectView = createCommissions({
        ask: onAskNijika, chat: onOriginChat,
        desk: detail => window.dispatchEvent(new CustomEvent('hakoniwa:open-t3', { detail })),
        records: p => openCellarSheet({ kind: p.ref?.kind || 'project',
          id: p.ref?.id || p.slug || p.id, label: p.name, onAskNijika }),
        pulse: buildReal7dPulse,
      });
      projectsBody = el('div', { class: 'sp-obs-body is-solo is-projects' },
        projectView.root, goalsChaptersCard.root, prismStudioCard.root, t3ProjectsCard.root);
    }
    projectView.update(projects.map(p => ({ ...p, milestone: isGenericMilestone(p.milestone) ? '' : p.milestone })),
      asOfText(), pulseMeta?.ok === false ? pulseMeta.unavailable : '');
    if (pendingProjects) {
      projectView.show(...pendingProjects);
      pendingProjects = null;
    }
    return projectsBody;
  }

  function renderHgQuotas(fleet = {}, open = false) {
    const quotaSync = fleet.quotaSync;
    const rows = (fleet.hands || []).map(h => {
      const tone = ['stale', 'danger', 'warn'].includes(h.tone) ? ` is-${h.tone}` : '';
      return el('div', { class: 'sp-bar-labels' },
        el('span', { class: 'sp-bar-name' }, h.name),
        el('small', { class: `sp-hand-quota${tone}` }, h.quotaLabel));
    });
    return el('details', { class: 'sp-fleet-hg', open: open || isViewerSessionSync() },
      el('summary', {}, el('span', { class: 'sp-fleet-subhead' }, 'HG 额度明细',
        quotaSync && el('small', { class: 'num' }, quotaSync.label)), spIcon('chevronDown')),
      rows.length ? el('div', { class: 'sp-hand-list' }, rows)
        : el('p', { class: 'sp-muted-note' }, quotaSync?.ok ? 'HG 目前没有显示额度。' : '还没有从 HG 同步到额度。'));
  }

  function renderFleetBoard(fleet = {}) {
    const nodes = Array.isArray(fleet.nodes) ? fleet.nodes : [];
    const activeNode = nodes.find((n) => n.id === selectedNodeId)
      || nodes.find((n) => Array.isArray(n.samples) && n.samples.length >= 2)
      || nodes.find((n) => Array.isArray(n.samples) && n.samples.length >= 1)
      || nodes[0]
      || null;
    if (activeNode) selectedNodeId = activeNode.id;

    // 那行小字：读数前面带上后端给的说明（过期写「2 小时前」，虹夏不在线写「电脑开着 · 她不在线」）。
    // 过期又不知道是什么时候采的读数不写出来，只写状态；一个读数都没有就是「读不到」。
    const formatNodeVitals = (n) => {
      const lat = n.latest;
      if (lat && (n.sampledAt || !n.stale)) {
        const parts = [];
        if (lat.cpuPct != null) parts.push(`CPU ${Math.round(lat.cpuPct)}%`);
        if (lat.memPct != null) parts.push(`内存 ${Math.round(lat.memPct)}%`);
        if (lat.vramPct != null) parts.push(`显存 ${Math.round(lat.vramPct)}%`);
        if (parts.length) return [n.readingNote, ...parts].filter(Boolean).join(' · ');
      }
      return [n.specSummary, n.statusLabel].filter(Boolean).join(' · ') || n.role;
    };

    const nodeItems = nodes.map((n) => {
      const isSel = Boolean(activeNode && n.id === activeNode.id);
      return el('button', {
        type: 'button',
        class: `sp-node-pill${isSel ? ' is-selected' : ''}${n.stale ? ' is-stale' : ''}`,
        'aria-pressed': String(isSel),
        'data-node-id': n.id,
        title: n.statusLabel,
        onclick: () => {
          selectedNodeId = n.id;
          render();
        },
      },
        el('span', { class: `sp-node-dot${n.online ? ' is-on' : ''}`, 'aria-hidden': 'true' }),
        el('div', { class: 'sp-node-text' },
          el('strong', {}, n.name),
          el('small', { class: 'num' }, formatNodeVitals(n)),
        ),
      );
    });

    const machineChart = activeNode
      ? buildMachineTelemetryChart(activeNode, () => openCellarSheet({
          kind: 'machine',
          // 虹夏这一格 id 固定是 wsl-nijika，读数在 sampleKey。底册按 id 跟桥的 host 找机器；用 sampleKey 会打开成 Windows 主机或开发主机。
          id: activeNode.id,
          label: activeNode.name,
          onAskNijika,
        }))
      : null;

    const shieldTotal = (fleet.shieldMuted || 0) + (fleet.shieldArchived || 0);
    const shieldFoot = shieldTotal > 0
      ? el('button', {
          type: 'button',
          class: 'sp-fleet-shield-foot',
          onclick: () => openCellarSheet({
            kind: 'shield',
            id: 'today',
            label: '今天收起的提醒',
            onAskNijika,
          }),
        },
          spIcon('shield'),
          el('span', {}, [
            // 后端按东京自然日统计今日静音收起与归档（event_coalescer.shield_stats_today），与台面同一口径
            fleet.shieldMuted > 0 ? `今日静音收起 ${fleet.shieldMuted} 条` : '',
            fleet.shieldArchived > 0 ? `归档 ${fleet.shieldArchived} 条` : '',
          ].filter(Boolean).join(' · ')),
        )
      : null;

    return el('section', { class: 'sp-glass-card sp-obs-side-card sp-fleet-card' },
      el('div', { class: 'sp-card-head-compact' },
        el('h2', { class: 'sp-card-h2' }, nodes.length ? `${nodes.length} 台设备` : '设备'),
        asOfNote(),
      ),
      el('div', { class: 'sp-node-grid', role: 'group', 'aria-label': '切换查看机器资源波动' }, ...nodeItems),
      machineChart,
      shieldFoot,
    );
  }

  function buildKpiTile(label, value, sub, onClick, toneCls = '') {
    const valueText = value == null ? '' : String(value);
    const subText = sub == null ? '' : String(sub);
    return el('button', {
      type: 'button',
      class: `sp-glass-card sp-kpi-tile ${toneCls}`.trim(),
      onclick: onClick,
    },
      el('span', { class: 'sp-kpi-label' }, label),
      el('strong', { class: `num sp-kpi-value${valueText.includes('\n') ? ' is-split' : ''}` }, valueText),
      el('span', { class: `sp-kpi-sub${subText.includes('\n') ? ' is-split' : ''}` }, subText),
    );
  }

  function buildInteractiveCurveCard({ title, subtitle, points = [], accent = 'amber' }) {
    if (!points.length) {
      return el('section', { class: 'sp-glass-card sp-obs-chart-card' },
        el('div', { class: 'sp-chart-head' }, el('div', {},
          el('h2', { class: 'sp-card-h2' }, title),
          el('p', { class: 'sp-chart-sub' }, subtitle))),
        el('p', { class: 'sp-muted-note' }, '这段时间还没有可画的记录。'));
    }
    const pointActive = (pt) => (pt.active != null ? Boolean(pt.active) : Math.abs(pt.value || 0) > 0);
    let defaultIdx = points.length - 1;
    for (let i = points.length - 1; i >= 0; i--) {
      if (pointActive(points[i])) {
        defaultIdx = i;
        break;
      }
    }
    const formatReadoutSub = (pt) => {
      const det = String(pt.detail || '').trim();
      if (!det) return pt.xLabel;
      return det.startsWith(pt.xLabel) ? det : `${pt.xLabel} · ${det}`;
    };
    const readoutStrong = (text) => el('strong', { class: String(text).includes('\n') ? 'is-split' : '' }, text);
    const initPt = points[defaultIdx];
    const activeReadout = el('div', { class: 'sp-chart-readout num' },
      readoutStrong(initPt.valueText),
      el('span', {}, formatReadoutSub(initPt)),
    );

    const W = 480;
    const H = 164;
    const padX = 20;
    const padTop = 18;
    const padBot = 24;
    const vals = points.map((p) => p.value);
    const minV = Math.min(0, ...vals);
    const maxV = Math.max(1, ...vals);
    const span = maxV - minV || 1;

    const coords = points.map((p, i) => {
      const x = points.length === 1 ? W / 2 : padX + (i / (points.length - 1)) * (W - padX * 2);
      const y = padTop + (1 - (p.value - minV) / span) * (H - padTop - padBot);
      return { ...p, x: Math.round(x * 10) / 10, y: Math.round(y * 10) / 10 };
    });

    const dLine = buildSmoothSvgPath(coords);
    const baseLineY = H - padBot;
    const dArea = `${dLine} L ${coords[coords.length - 1].x} ${baseLineY} L ${coords[0].x} ${baseLineY} Z`;
    const gradId = `sp-grad-${accent}-${Math.random().toString(36).slice(2, 7)}`;

    const svgWrap = el('div', { class: `sp-curve-wrap is-${accent}` });
    svgWrap.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" class="sp-curve-svg" role="img" aria-label="${title}">
        <defs>
          <linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="currentColor" stop-opacity="0.28"/>
            <stop offset="100%" stop-color="currentColor" stop-opacity="0.0"/>
          </linearGradient>
        </defs>
        <line x1="${padX}" y1="${baseLineY}" x2="${W - padX}" y2="${baseLineY}" class="sp-curve-axis"/>
        <path d="${dArea}" fill="url(#${gradId})"/>
        <path d="${dLine}" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/>
      </svg>
    `;

    let selectedDot;
    const showPoint = (button, pt) => {
      selectedDot?.classList.remove('is-selected');
      selectedDot = button;
      selectedDot.classList.add('is-selected');
      activeReadout.replaceChildren(readoutStrong(pt.valueText), el('span', {}, formatReadoutSub(pt)));
    };
    const isDense = coords.length > 12;
    const hitLayer = el('div', { class: 'sp-curve-hits' },
      ...coords.map((pt, idx) => {
        const quiet = isDense && !pointActive(pt) && idx !== defaultIdx && idx !== coords.length - 1;
        return el('button', {
          type: 'button',
          class: `sp-curve-dot${quiet ? ' is-quiet' : ''}${idx === defaultIdx ? ' is-selected' : ''}`,
          'data-obs-focus': JSON.stringify([board, economyTrack, title, pt.ref?.kind, pt.ref?.id || pt.xLabel]),
          style: `left:${((pt.x / W) * 100).toFixed(2)}%;top:${((pt.y / H) * 100).toFixed(2)}%`,
          'aria-label': `${pt.xLabel} ${String(pt.valueText).replace(/\n/g, '、')}，点击核对原件`,
          onmouseenter: (e) => showPoint(e.currentTarget, pt),
          onfocus: (e) => showPoint(e.currentTarget, pt),
          onclick: () => openCellarSheet({
            kind: pt.ref?.kind || 'record',
            id: pt.ref?.id || pt.xLabel,
            label: `${title} · ${pt.xLabel}`,
            onAskNijika,
          }),
        });
      }),
    );
    selectedDot = typeof hitLayer.querySelector === 'function' ? hitLayer.querySelector('.is-selected') : null;
    svgWrap.append(hitLayer);

    // X 轴最多采样 6 个均匀刻度，杜绝 30 日长序列挤压重叠
    const tickCoords = (() => {
      if (coords.length <= 8) return coords;
      const picked = [];
      const slots = 5;
      for (let s = 0; s <= slots; s++) {
        const idx = Math.round((s / slots) * (coords.length - 1));
        picked.push(coords[idx]);
      }
      return picked;
    })();

    const xTicks = el('div', { class: 'sp-curve-xticks num' },
      ...tickCoords.map((pt) => el('span', {}, pt.xLabel)),
    );

    return el('section', { class: 'sp-glass-card sp-obs-chart-card' },
      el('div', { class: 'sp-chart-head' },
        el('div', {},
          el('h2', { class: 'sp-card-h2' }, title),
          el('p', { class: 'sp-chart-sub' }, subtitle),
        ),
        activeReadout,
      ),
      svgWrap,
      xTicks,
    );
  }

  function renderLatestSnapshot() {
    // 弹层开着：别整页重绘冲他正填的上下文观感；数据先收下，合层后再刷（ref）
    if (holdingObsDraft()) { pendingRender = true; return; }
    pendingRender = false;
    const nextSig = boardDataSignature(snapshot || {});
    if (nextSig && nextSig === lastRenderedSig && root.firstElementChild) {
      const asOfEl = root.querySelector?.('.sp-obs-asof');
      if (asOfEl) {
        const text = asOfText();
        const prefix = asOfEl.dataset?.prefix || '';
        const label = text ? `${prefix}${text}` : '';
        if (asOfEl.textContent !== label) asOfEl.textContent = label;
        if (snapshot?.generatedAt) asOfEl.title = formatWhen(snapshot.generatedAt);
      }
      return;
    }
    render();
  }

  render();
  notifyFocus();
  if (companionPulse === null) {
    refreshPulse();
  }

  function setBoard(next, opts = {}) {
    let nextBoard = BOARDS[next] ? next : board;
    if (nextBoard === 'mercari' || nextBoard === 'ledger') nextBoard = 'economy';
    const nextTrack = opts.track != null
      ? economyTrackFrom(opts.track, next)
      : (next === 'mercari' || next === 'ledger' ? economyTrackFrom('', next) : economyTrack);
    if (nextBoard === 'projects') t3ProjectsCard.syncStartDraft();
    if (nextBoard === board && nextTrack === economyTrack) {
      if (board === 'projects' && !root.isConnected) void goalsChaptersCard.refreshHeads();
      return true;
    }
    // 底册/记账弹层开着：切板先寄存，合上后再换（ref）
    if (holdingObsDraft()) {
      pendingBoard = { board: nextBoard, track: nextTrack };
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkObsPendingBoard = pendingBoard;
      }
      return false;
    }
    board = nextBoard;
    if (board === 'economy') economyTrack = nextTrack;
    render();
    notifyFocus();
    if (board === 'rhythm') refreshPulse();
    if (board === 'projects') {
      void t3ProjectsCard.refresh();
      void goalsChaptersCard.refresh();
    }
    return true;
  }

  return {
    root,
    refreshPulse,
    showFleet,
    hideFleet,
    setBoard,
    showProjects(...args) {
      if (projectView) projectView.show(...args);
      else pendingProjects = args;
    },
    hideProjects() {
      pendingProjects = null;
      projectView?.hide();
    },
    openTarget({ itemId = 0, project = '' } = {}) {
      setBoard('projects');
      if (Number(itemId) > 0) {
        openCellarSheet({ kind: 'goal', id: String(itemId), label: '目标脉络', onAskNijika });
        return true;
      }
      if (project) {
        openCellarSheet({ kind: 'project', id: String(project), label: String(project), onAskNijika });
        return true;
      }
      return false;
    },
    getTalkContext(posture = '') {
      const eff = BOARDS[posture] ? posture : board;
      if (eff === 'economy') {
        const tLabel = ECONOMY_TRACKS[economyTrack] || '个人生活';
        return {
          area: '经济',
          title: `经济 · ${tLabel}`,
          context: `当前正在看经济页面的「${tLabel}」轨道`,
          scope: { area: 'economy', object: `track:${economyTrack}` },
        };
      }
      if (eff === 'projects' && projectView?.current()) return projectView.context();
      const bLabel = BOARDS[eff] || '项目';
      return { area: bLabel, title: bLabel, scope: { area: eff, object: '' } };
    },
    setLens(nextLens, nextTrack) {      // 旧叫法，留着给还按「哪一块 + 哪本账」说话的地方用
      return setBoard(boardFromLegacy(nextLens, nextTrack), { track: nextTrack });
    },
    update(nextSnap, nextPulse) {
      if (board === 'projects' && root.isConnected && nextSnap !== snapshot) void goalsChaptersCard.refreshHeads();
      snapshot = nextSnap;
      if (nextPulse !== undefined) {
        pulseState = nextPulse ? normalizeCompanionPulse(nextPulse, { now: now || new Date() }) : null;
      } else if (board === 'rhythm') {
        refreshPulse();
      }
      renderLatestSnapshot();
    },
    /** 说话栏起来：丢掉切板寄存（弹层仍开着，不替他关）（ref） */
    hushForConverse() {
      if (!pendingBoard) return false;
      clearPendingBoard();
      return true;
    },
  };
}

function safeRatio(cur, target) {
  const c = Number(cur) || 0;
  const t = Number(target) || 1;
  // 按真实比例画：45 步对 6000 步就是一个点，不垫成五分之一圈；没有数据就不画
  return c <= 0 ? 0 : Math.max(0.012, Math.min(1, c / t));
}

function buildConcentricRingsSvg(rings, scorePct) {
  const box = el('div', { class: 'sp-rings-svg-wrap' });
  const circles = rings.map((r) => {
    const c = 2 * Math.PI * r.r;
    const off = c * (1 - r.ratio);
    return `
      <circle cx="72" cy="72" r="${r.r}" fill="none" stroke="currentColor" stroke-opacity="0.12" stroke-width="9.5"/>
      <circle cx="72" cy="72" r="${r.r}" fill="none" stroke="${r.color}" stroke-width="9.5"
        stroke-linecap="round" stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${off.toFixed(1)}"
        transform="rotate(-90 72 72)"/>
    `;
  }).join('');
  box.innerHTML = `
    <svg viewBox="0 0 144 144" class="sp-rings-svg" aria-hidden="true">
      ${circles}
    </svg>
    <div class="sp-rings-center num">
      <strong>${scorePct}</strong>
      <small>节律分</small>
    </div>
  `;
  return box;
}

function buildRingStatItem(cls, label, val, sub) {
  return el('div', { class: `sp-ring-stat ${cls}` },
    el('span', { class: 'sp-ring-dot', 'aria-hidden': 'true' }),
    el('div', { class: 'sp-ring-stat-body' },
      el('div', { class: 'sp-ring-stat-row' },
        el('span', {}, label),
        el('strong', { class: 'num' }, val),
      ),
      sub ? el('small', {}, sub) : null,
    ),
  );
}

function buildReal7dPulse(series = []) {
  const days = series.slice(-7);
  while (days.length < 7) days.unshift(0);
  const maxVal = Math.max(1, ...days);
  return el('span', { class: 'sp-7d-pulse', 'aria-hidden': 'true' },
    ...days.map((rawV) => {
      const v = Math.max(0, Number(rawV) || 0);
      const hPct = v > 0 ? Math.round(28 + (v / maxVal) * 72) : 12;
      return el('span', {
        class: `sp-7d-bar${v > 0 ? ' is-active' : ' is-zero'}`,
        style: `height:${hPct}%`,
      });
    }),
  );
}

function buildMachineTelemetryChart(node, onOpenMachineSheet) {
  const pts = Array.isArray(node?.samples) ? node.samples : [];
  const hasVram = pts.some((s) => s.vramPct != null);

  const fmtSampleSummary = (s) => {
    if (!s) return { main: node.statusLabel || '暂无采样', sub: node.specSummary || node.role || '' };
    const mainParts = [];
    if (s.cpuPct != null) mainParts.push(`CPU ${Math.round(s.cpuPct)}%`);
    if (s.memPct != null) mainParts.push(`内存 ${Math.round(s.memPct)}%`);
    if (s.vramPct != null) mainParts.push(`显存 ${Math.round(s.vramPct)}%`);
    const subParts = [];
    if (s.hm) subParts.push(s.hm);
    if (s.memUsedGb != null && s.memTotalGb != null) subParts.push(`${s.memUsedGb.toFixed(1)}/${Math.round(s.memTotalGb)}G`);
    if (s.gpuPct != null) subParts.push(`GPU ${Math.round(s.gpuPct)}%`);
    if (s.gpuTempC != null) subParts.push(`${Math.round(s.gpuTempC)}°C`);
    else if (s.load1m != null) subParts.push(`负载 ${s.load1m.toFixed(2)}`);
    return {
      main: mainParts.join(' · ') || '这个点没带读数',
      sub: subParts.join(' · '),
    };
  };

  const latest = pts.length ? pts[pts.length - 1] : node.latest;
  const initSummary = fmtSampleSummary(latest);
  // 最新那个点已经过期：读数旁写明是多久以前的（后端给的字），不让它看起来像现在的数
  if (latest && node.stale) initSummary.sub = [node.statusLabel, initSummary.sub].filter(Boolean).join(' · ');
  const readoutBox = el('div', { class: 'sp-mchart-readout num' },
    el('strong', {}, initSummary.main),
    initSummary.sub ? el('span', {}, initSummary.sub) : null,
  );

  const legendItems = [
    el('span', { class: 'sp-mchart-key is-cpu' }, 'CPU'),
    el('span', { class: 'sp-mchart-key is-mem' }, '内存'),
    hasVram ? el('span', { class: 'sp-mchart-key is-vram' }, '显存') : null,
  ].filter(Boolean);

  const head = el('div', { class: 'sp-mchart-head' },
    el('div', { class: 'sp-mchart-title-row' },
      el('strong', { class: 'sp-mchart-name' }, node.specSummary || node.name),
      el('button', {
        type: 'button',
        class: 'sp-ghost-link sp-mchart-sheet-btn',
        onclick: onOpenMachineSheet,
      }, '机器清单'),
    ),
    el('div', { class: 'sp-mchart-sub-row' },
      pts.length >= 2 ? el('div', { class: 'sp-mchart-legend', 'aria-hidden': 'true' }, ...legendItems) : el('span', {}),
      readoutBox,
    ),
  );

  if (pts.length === 0) {
    return el('div', { class: 'sp-machine-chart is-empty' },
      head,
      el('p', { class: 'sp-muted-note sp-mchart-empty' }, '近 24 小时没有负载采样。'),
    );
  }

  if (pts.length === 1) {
    return el('div', { class: 'sp-machine-chart is-single' },
      head,
      el('p', { class: 'sp-muted-note sp-mchart-empty' }, '近 24 小时只有一个采样点，还连不成曲线。'),
    );
  }

  const W = 420;
  const H = 118;
  const padL = 26;
  const padR = 10;
  const padTop = 10;
  const padBot = 16;
  const plotW = W - padL - padR;
  const plotH = H - padTop - padBot;

  const mapSeriesCoords = (getter) => pts
    .map((s, idx) => {
      const v = getter(s);
      if (v == null || Number.isNaN(Number(v))) return null;
      const clamped = Math.max(0, Math.min(100, Number(v)));
      const x = padL + (idx / (pts.length - 1)) * plotW;
      const y = padTop + (1 - clamped / 100) * plotH;
      return { x: Math.round(x * 10) / 10, y: Math.round(y * 10) / 10, idx };
    })
    .filter(Boolean);

  const cpuCoords = mapSeriesCoords((s) => s.cpuPct);
  const memCoords = mapSeriesCoords((s) => s.memPct);
  const vramCoords = hasVram ? mapSeriesCoords((s) => s.vramPct) : [];

  const baseY = padTop + plotH;
  const midY = Math.round((padTop + plotH * 0.5) * 10) / 10;
  const cpuLine = cpuCoords.length >= 2 ? buildSmoothSvgPath(cpuCoords) : '';
  const cpuArea = cpuLine
    ? `${cpuLine} L ${cpuCoords[cpuCoords.length - 1].x} ${baseY} L ${cpuCoords[0].x} ${baseY} Z`
    : '';
  const memLine = memCoords.length >= 2 ? buildSmoothSvgPath(memCoords) : '';
  const vramLine = vramCoords.length >= 2 ? buildSmoothSvgPath(vramCoords) : '';
  const gradId = `sp-mc-cpu-${Math.random().toString(36).slice(2, 7)}`;

  const svgStage = el('div', { class: 'sp-mchart-stage' });
  svgStage.innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" class="sp-mchart-svg" role="img" aria-label="${node.name} 系统资源波动曲线（0% 至 100%）">
      <defs>
        <linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="var(--sp-ring-1)" stop-opacity="0.26"/>
          <stop offset="100%" stop-color="var(--sp-ring-1)" stop-opacity="0.0"/>
        </linearGradient>
      </defs>
      <line x1="${padL}" y1="${padTop}" x2="${W - padR}" y2="${padTop}" class="sp-mchart-grid"/>
      <line x1="${padL}" y1="${midY}" x2="${W - padR}" y2="${midY}" class="sp-mchart-grid"/>
      <line x1="${padL}" y1="${baseY}" x2="${W - padR}" y2="${baseY}" class="sp-mchart-axis"/>
      ${cpuArea ? `<path d="${cpuArea}" fill="url(#${gradId})"/>` : ''}
      ${vramLine ? `<path d="${vramLine}" fill="none" stroke="var(--sp-ring-2)" stroke-width="1.9" stroke-dasharray="4 2.5" stroke-linecap="round"/>` : ''}
      ${memLine ? `<path d="${memLine}" fill="none" stroke="var(--sp-ring-3)" stroke-width="2.1" stroke-linecap="round"/>` : ''}
      ${cpuLine ? `<path d="${cpuLine}" fill="none" stroke="var(--sp-ring-1)" stroke-width="2.3" stroke-linecap="round"/>` : ''}
    </svg>
  `;

  // Keep labels outside the stretched SVG so only the curves scale with the plot.
  for (const [value, y] of [[100, padTop], [50, midY], [0, baseY]]) {
    svgStage.appendChild(el('span', {
      class: 'sp-mchart-ylabel num',
      'aria-hidden': 'true',
      style: `top:${(y / H * 100).toFixed(3)}%;width:${(padL / W * 100).toFixed(3)}%`,
    }, `${value}%`));
  }

  const cursorLine = el('span', {
    class: 'sp-mchart-cursor',
    'aria-hidden': 'true',
    style: `left:${(((padL + plotW) / W) * 100).toFixed(2)}%`,
  });

  const setActiveIdx = (idx) => {
    const s = pts[idx];
    if (!s) return;
    const xPct = ((padL + (idx / (pts.length - 1)) * plotW) / W) * 100;
    cursorLine.style.left = `${xPct.toFixed(2)}%`;
    const info = fmtSampleSummary(s);
    const nextNodes = [
      el('strong', {}, info.main),
      info.sub ? el('span', {}, info.sub) : null,
    ].filter(Boolean);
    readoutBox.replaceChildren(...nextNodes);
  };

  const hitCols = el('div', { class: 'sp-mchart-hits' },
    ...pts.map((s, idx) => {
      const info = fmtSampleSummary(s);
      const xCenterPct = ((padL + (idx / (pts.length - 1)) * plotW) / W) * 100;
      const colW = plotW / Math.max(1, pts.length);
      return el('button', {
        type: 'button',
        class: 'sp-mchart-hit',
        style: `left:${xCenterPct.toFixed(2)}%;width:${((colW / W) * 100).toFixed(2)}%`,
        'aria-label': `${s.hm || ''} ${info.main}，点击查看机器清单`.trim(),
        onmouseenter: () => setActiveIdx(idx),
        onfocus: () => setActiveIdx(idx),
        onclick: onOpenMachineSheet,
      });
    }),
  );

  svgStage.append(cursorLine, hitCols);

  const tickPts = (() => {
    if (pts.length <= 5) return pts;
    const picked = [];
    const slots = 4;
    for (let k = 0; k <= slots; k++) {
      picked.push(pts[Math.round((k / slots) * (pts.length - 1))]);
    }
    return picked;
  })();

  // 相邻两个刻度落在同一分钟时只写一次，不然横轴上并排两个一样的时间
  const xTicks = el('div', { class: 'sp-mchart-xticks num' },
    ...tickPts.map((s, i) => el('span', {}, (i > 0 && tickPts[i - 1].hm === s.hm) ? '\u00A0' : (s.hm || ''))),
  );

  return el('div', { class: 'sp-machine-chart' }, head, svgStage, xTicks);
}

function buildSmoothSvgPath(pts) {
  if (!pts.length) return '';
  if (pts.length === 1) return `M ${pts[0].x} ${pts[0].y}`;
  let d = `M ${pts[0].x} ${pts[0].y}`;
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[i];
    const p1 = pts[i + 1];
    const cx = ((p0.x + p1.x) / 2).toFixed(1);
    d += ` C ${cx} ${p0.y}, ${cx} ${p1.y}, ${p1.x} ${p1.y}`;
  }
  return d;
}
