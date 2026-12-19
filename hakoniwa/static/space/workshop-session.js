// 工坊 · 长对话与实时插话组件（workshop-session.js）
// 严格遵循并行契约：仅使用 .wk-s-* 类名，消费外层 .wk-desk 提供的 --wk-* 变量，
// 零全局样式污染，不直接拼装危险 DOM 字符串或读写浏览器本地持久化存储。

import { api, post, toast } from '../lib.js';
import { readSseResponse } from './chat-sse.js';
import { isBareEscape, isImeEvent } from './space-back.js';
import {
  STATUS_TEXT,
  bareThreadId,
  buildMessageNode,
  buildPlanNode,
  buildStepsNode,
  buildSubagentNode,
  buildTurnFilesNode,
  compactModelName,
  folderGlyph,
  formatDurationMs,
  h,
  ico,
  isRunningStatus,
  liveDots,
  prefersReducedMotion,
  runDurationLabel,
  setChildren,
  sunGlyph,
} from './workshop-session-render.js';
import {
  buildTimelineItems,
  computeItemSignature,
  mergeActivities,
  mergeBridgedMessages,
  mergeMessagesWindow,
  mergeSingleMessage,
  normalizeMessage,
  syncChildren,
} from './workshop-session-timeline.js';

const MAX_QUOTE_CHARS = 600;
const MAX_GAP_PAGES = 5;
const DETAIL_PAGE_SIZE = 60;
const SCROLL_TOP_TRIGGER_PX = 120;
const SCROLL_BOTTOM_EPSILON_PX = 48;

export function createWorkshopSession({
  onQuote = null,
  onChanges = null,
  onNative = null,
  onReturnOverview = null,
  onThreadMissing = null,
  onRefresh = null,
  readOnly = false,
} = {}) {
  let disposed = false;
  let isHidden = false;
  let activeKey = '';
  let streamAbort = null;
  let readAbort = null;
  let reconnectTimer = 0;
  let reconnectAttempt = 0;
  let liveTickTimer = 0;
  let noticeTimer = 0;
  let scrollingToBottom = false;
  let scrollBottomTimer = 0;
  let settleRaf = 0;
  let lastKnownScrollTop = 0;
  let modelPopoverOpen = false;
  let stopConfirmTarget = null; // { key, runId }
  let capabilitiesCache = new Map(); // envId -> { at, providers, loading, error }
  let activePopoverSelection = null; // { provider, model, options }

  const sessions = new Map();
  const drafts = new Map();
  const domNodes = new Map(); // key -> { node, sig, kind, deferredUpdate }

  // 根容器：严格只用 wk-s-* 类名，填充外层 flex:1 min-height:0 区域
  const root = h('div', {
    class: `wk-s-root${readOnly ? ' wk-s-is-readonly' : ''}`,
    'aria-label': readOnly ? '会话只读视图' : '工坊会话',
  });
  const historyEl = h('div', {
    class: 'wk-s-history',
    tabindex: '0',
    role: 'region',
    'aria-label': '会话消息记录',
  });
  const logEl = h('div', { class: 'wk-s-log', role: 'log', 'aria-live': 'off' });
  historyEl.append(logEl);

  const floatingBtn = h('button', {
    type: 'button',
    class: 'wk-s-floating',
    hidden: true,
    'aria-label': '滚到最新消息',
    onclick: () => jumpToLatest(),
  }, ico('arrow-down'), h('span', { class: 'wk-s-floating-label' }, '最新消息'));

  const noticeEl = h('div', { class: 'wk-s-notice', role: 'status', 'aria-live': 'polite', hidden: true });
  const composeHost = readOnly ? null : h('div', { class: 'wk-s-compose' });
  const readonlyFoot = readOnly ? h('div', { class: 'wk-s-ro-foot', hidden: true }) : null;

  if (readOnly) {
    root.append(historyEl, floatingBtn, readonlyFoot, noticeEl);
  } else {
    composeHost.append(floatingBtn);
    root.append(historyEl, composeHost, noticeEl);
  }

  function clearNotice() {
    clearTimeout(noticeTimer);
    noticeTimer = 0;
    if (!disposed) {
      noticeEl.hidden = true;
      noticeEl.textContent = '';
    }
  }

  function showSessionNotice(targetKey, msg, kind = 'info') {
    if (disposed || isHidden) return;
    if (targetKey && targetKey !== activeKey) return;
    noticeEl.textContent = String(msg || '');
    noticeEl.dataset.kind = kind;
    noticeEl.hidden = !msg;
    clearTimeout(noticeTimer);
    if (msg) {
      noticeTimer = setTimeout(() => {
        if (!disposed) noticeEl.hidden = true;
      }, 3200);
      noticeTimer?.unref?.();
    }
    if (typeof toast === 'function' && kind === 'error') {
      try { toast(msg, 'error'); } catch { /* headless fallback */ }
    }
  }

  function getSession(envId, threadId, thread = null, envLabel = '') {
    const eid = String(envId || '').trim();
    const tid = String(threadId || '').trim();
    const bare = bareThreadId(eid, tid);
    const key = `${eid}\0${bare}`;
    let sess = sessions.get(key);
    if (!sess) {
      sess = {
        key,
        envId: eid,
        threadId: bare,
        bareId: bare,
        envLabel: String(envLabel || thread?.environment_label || eid).trim(),
        threadMeta: thread || null,
        detailLoaded: false,
        liveEpoch: 0,
        meta: null,
        messagesOrder: [],
        messagesById: new Map(),
        hasMore: false,
        nextBefore: '',
        loadingInitial: false,
        loadingMore: false,
        loadError: '',
        olderError: '',
        gapWarning: '',
        runs: [],
        runsById: new Map(),
        activities: [],
        activitiesById: new Map(),
        turns: [],
        turnsByRunId: new Map(),
        plans: [],
        subagents: [],
        pendingRequests: [],
        resolvedRequestIds: new Set(),
        resolvedRequests: {},
        queuedMessages: [],
        git: null,
        streamState: 'idle',
        streamError: '',
        autoFollow: true,
        hasUnread: false,
        savedAnchor: null,
        expandedSteps: new Set(),
        expandedActDetails: new Set(),
        expandedPlans: new Set(),
        fullTextFetchedFor: new Set(),
        fullTextInFlight: false,
        fullTextQueued: false,
        fullTextTimer: 0,
        requestSelections: new Map(), // requestKey -> Map(qId -> string | Set)
        requestBusy: new Set(),
      };
      sessions.set(key, sess);
    } else {
      if (thread) sess.threadMeta = thread;
      if (envLabel) sess.envLabel = String(envLabel).trim();
    }
    return sess;
  }

  function getDraft(key, envId = '', threadId = '') {
    let d = drafts.get(key);
    if (!d) {
      d = {
        key,
        envId,
        threadId,
        text: '',
        editVersion: 0,
        attachments: [],
        quote: '',
        runningIntent: 'steer', // 'steer' | 'queue'
        boundTarget: null,
        targetDrift: null,
        composerMode: 'normal', // 'normal' | 'answer'
        answerText: '',
        answerVersion: 0,
        answerBound: null,
        answerDrift: null,
        submitting: false,
        failedSubmission: null,
        failedAnswer: null,
      };
      drafts.set(key, d);
    }
    return d;
  }

  function hasNormalDraftContent(d) {
    return Boolean(d && (d.text.length > 0 || d.attachments.length > 0));
  }

  function describeCurrentNormalTarget(sess, d) {
    if (!sess?.detailLoaded) {
      return {
        sig: 'unhydrated',
        kind: 'unhydrated',
        mode: 'pending',
        runId: '',
        latestRunId: '',
        label: '会话初始状态核对中',
      };
    }
    const status = String(sess.meta?.status || 'idle').toLowerCase();
    const isLive = isRunningStatus(status);
    const activeRunId = String(sess.meta?.active_run_id || '');
    const latestRunId = String(sess.meta?.latest_run_id || '');
    const pendingReqs = Array.isArray(sess.pendingRequests) ? sess.pendingRequests : [];
    const isWaiting = pendingReqs.length > 0 || status === 'waiting';
    if (isWaiting) {
      const reqSig = pendingReqs.map((r) => `${r.request_id}:${r.request_version || ''}`).join(',');
      return {
        sig: `waiting:${reqSig}`,
        kind: 'waiting',
        mode: 'waiting',
        runId: activeRunId,
        latestRunId,
        label: '等待答复上方问题',
      };
    }
    if (isLive) {
      const intent = d?.runningIntent === 'queue' ? 'queue' : 'steer';
      return {
        sig: `run:${activeRunId}:${intent}`,
        kind: 'running',
        mode: intent,
        runId: activeRunId,
        latestRunId,
        label: intent === 'steer'
          ? (activeRunId ? `立即插话到当前轮 (${activeRunId})` : '立即插话到当前轮')
          : (activeRunId ? `排队到当前轮 (${activeRunId}) 之后` : '排队到下一轮'),
      };
    }
    return {
      sig: `idle:${latestRunId}`,
      kind: 'idle',
      mode: 'auto',
      runId: '',
      latestRunId,
      label: '作为新消息发送',
    };
  }

  function formatTargetDriftReason(fromTarget, curTarget) {
    if (!fromTarget || !curTarget) return '发送目标已变化，原草稿和附件已保留，不会自动改投';
    if (fromTarget.kind === 'unhydrated') {
      return `会话初读已完成（当前：${curTarget.label}），原草稿未自动投递，请确认发送目标`;
    }
    if (fromTarget.kind === 'running' && curTarget.kind === 'idle') {
      return `原定「${fromTarget.label}」的运行轮次已结束，原稿已保留，未自动改投为普通消息`;
    }
    if (fromTarget.kind === 'running' && curTarget.kind === 'running' && fromTarget.runId !== curTarget.runId) {
      return `原运行轮次 (${fromTarget.runId || '上一轮'}) 已切换为 (${curTarget.runId || '新一轮'})，原稿已保留，未自动改投`;
    }
    if (curTarget.kind === 'waiting') {
      return `原定「${fromTarget.label}」，当前会话正在等你答复问题，原草稿已保留`;
    }
    return `原定「${fromTarget.label}」，当前已变为「${curTarget.label}」，原草稿已保留，不会自动改投`;
  }

  function syncDraftBindingOnEdit(sess, d) {
    if (!sess || !d) return;
    if (!hasNormalDraftContent(d)) {
      d.boundTarget = null;
      d.targetDrift = null;
      return;
    }
    if (!d.boundTarget) {
      d.boundTarget = describeCurrentNormalTarget(sess, d);
      d.targetDrift = null;
    }
  }

  function reconcileDraftBinding(sess, d) {
    if (!sess || !d) return;
    if (!hasNormalDraftContent(d)) {
      d.boundTarget = null;
      d.targetDrift = null;
    } else if (d.boundTarget) {
      const cur = describeCurrentNormalTarget(sess, d);
      if (d.boundTarget.sig !== cur.sig) {
        const origin = d.targetDrift?.fromTarget || d.boundTarget;
        d.targetDrift = {
          fromTarget: origin,
          curTarget: cur,
          reason: formatTargetDriftReason(origin, cur),
        };
      }
    }

    if (d.composerMode === 'answer' && d.answerBound && sess.detailLoaded) {
      const exactLive = (sess.pendingRequests || []).some(
        (r) => r.request_id === d.answerBound.request_id
          && String(r.request_version || '') === String(d.answerBound.request_version || ''),
      );
      if (!exactLive) {
        const sameIdNewReq = (sess.pendingRequests || []).find((r) => r.request_id === d.answerBound.request_id) || null;
        if (d.answerText.length > 0) {
          d.answerDrift = {
            fromBound: d.answerDrift?.fromBound || { ...d.answerBound },
            updatedReq: sameIdNewReq,
            reason: sameIdNewReq
              ? '原提问已更新为新版本，原答复草稿已保留，不会自动投递给新版本'
              : '原待答提问已结束或已被处理，原答复草稿已保留，未自动改投',
          };
        } else {
          d.composerMode = 'normal';
          d.answerBound = null;
          d.answerDrift = null;
        }
      }
    }
  }

  function currentSess() {
    return activeKey ? sessions.get(activeKey) || null : null;
  }

  function hasSelectionInLog() {
    const sel = typeof window !== 'undefined' ? window.getSelection?.() : null;
    if (!sel || sel.isCollapsed || !sel.rangeCount) return false;
    const range = sel.getRangeAt(0);
    const node = range.commonAncestorContainer;
    const elNode = node?.nodeType === 1 ? node : node?.parentElement;
    return Boolean(elNode && logEl.contains(elNode));
  }

  function readSelectedTextInLog() {
    if (!hasSelectionInLog()) return '';
    const txt = window.getSelection()?.toString()?.trim() || '';
    return txt.slice(0, MAX_QUOTE_CHARS);
  }

  function isNearBottom(el = historyEl) {
    if (!el) return true;
    return el.scrollHeight - el.clientHeight - el.scrollTop <= SCROLL_BOTTOM_EPSILON_PX;
  }

  function captureTopVisibleAnchor() {
    const histRect = historyEl.getBoundingClientRect();
    const candidates = [...logEl.children].filter((n) => n.dataset?.wkMsgId || n.dataset?.wkKey);
    const first = candidates.find((n) => n.getBoundingClientRect().bottom > histRect.top + 1);
    return {
      node: first || null,
      msgId: first?.dataset?.wkMsgId || '',
      key: first?.dataset?.wkKey || '',
      prevTop: first ? first.getBoundingClientRect().top : 0,
      histTop: histRect.top,
      prevScrollHeight: historyEl.scrollHeight,
      prevScrollTop: historyEl.scrollTop,
    };
  }

  function resolveAnchorNode(anchor) {
    if (!anchor) return null;
    if (anchor.node && anchor.node.isConnected) return anchor.node;
    if (anchor.msgId) {
      for (const n of logEl.children) {
        if (n.dataset?.wkMsgId === anchor.msgId) return n;
      }
    }
    if (anchor.key) {
      const recNode = domNodes.get(anchor.key)?.node;
      if (recNode && recNode.isConnected) return recNode;
      for (const n of logEl.children) {
        if (n.dataset?.wkKey === anchor.key) return n;
      }
    }
    return null;
  }

  function restoreAnchorAfterPrepend(anchor) {
    if (!anchor) return;
    const node = resolveAnchorNode(anchor);
    if (node && node.isConnected) {
      const nextTop = node.getBoundingClientRect().top;
      const histTop = historyEl.getBoundingClientRect().top;
      const delta = (nextTop - histTop) - (anchor.prevTop - anchor.histTop);
      if (Math.abs(delta) > 0.5) {
        historyEl.scrollTop += delta;
        lastKnownScrollTop = historyEl.scrollTop;
      }
      return;
    }
    // 仅锚点彻底失效时才用总高度差值回退
    const diff = historyEl.scrollHeight - anchor.prevScrollHeight;
    if (diff > 0) {
      historyEl.scrollTop = anchor.prevScrollTop + diff;
      lastKnownScrollTop = historyEl.scrollTop;
    }
  }

  function saveCurrentViewAnchor(sess) {
    if (!sess) return;
    if (sess.autoFollow && isNearBottom(historyEl)) {
      sess.savedAnchor = { atBottom: true, scrollTop: historyEl.scrollTop };
      return;
    }
    const anchor = captureTopVisibleAnchor();
    sess.savedAnchor = {
      atBottom: false,
      msgId: anchor.msgId,
      key: anchor.key,
      offsetFromTop: anchor.node ? (anchor.prevTop - anchor.histTop) : 0,
      scrollTop: historyEl.scrollTop,
    };
  }

  function restoreViewAnchor(sess) {
    if (!sess) return;
    const saved = sess.savedAnchor;
    if (!saved || saved.atBottom) {
      sess.autoFollow = true;
      scrollToBottomImmediate();
      scheduleAutoFollowSettle(sess);
      return;
    }
    sess.autoFollow = false;
    let target = null;
    if (saved.msgId) {
      target = [...logEl.children].find((n) => n.dataset?.wkMsgId === saved.msgId) || null;
    }
    if (!target && saved.key) {
      target = [...logEl.children].find((n) => n.dataset?.wkKey === saved.key) || null;
    }
    if (target) {
      const targetRect = target.getBoundingClientRect();
      const histRect = historyEl.getBoundingClientRect();
      const currentOffset = targetRect.top - histRect.top;
      historyEl.scrollTop += (currentOffset - saved.offsetFromTop);
    } else {
      historyEl.scrollTop = saved.scrollTop || 0;
    }
    lastKnownScrollTop = historyEl.scrollTop;
    updateFloatingPill(sess);
  }

  function scrollToBottomImmediate() {
    historyEl.scrollTop = historyEl.scrollHeight;
    lastKnownScrollTop = historyEl.scrollTop;
    updateFloatingPill(currentSess());
  }

  function scheduleAutoFollowSettle(sess) {
    if (typeof requestAnimationFrame !== 'function' || !sess) return;
    cancelAnimationFrame(settleRaf);
    settleRaf = requestAnimationFrame(() => {
      settleRaf = 0;
      if (disposed || isHidden || sess.key !== activeKey) return;
      if (historyEl.scrollTop < lastKnownScrollTop - 2 && !isNearBottom(historyEl)) {
        sess.autoFollow = false;
        lastKnownScrollTop = historyEl.scrollTop;
        updateFloatingPill(sess);
        return;
      }
      if (sess.autoFollow && !hasSelectionInLog()) {
        scrollToBottomImmediate();
      } else {
        updateFloatingPill(sess);
      }
    });
  }

  function jumpToLatest() {
    const sess = currentSess();
    if (!sess) return;
    sess.autoFollow = true;
    sess.hasUnread = false;
    updateFloatingPill(sess);
    scrollingToBottom = true;
    clearTimeout(scrollBottomTimer);
    scrollBottomTimer = setTimeout(() => { scrollingToBottom = false; }, 1500);
    if (prefersReducedMotion() || typeof historyEl.scrollTo !== 'function') {
      scrollToBottomImmediate();
      scrollingToBottom = false;
    } else {
      historyEl.scrollTo({ top: historyEl.scrollHeight, behavior: 'smooth' });
      lastKnownScrollTop = historyEl.scrollTop;
    }
  }

  function updateFloatingPill(sess = currentSess()) {
    if (!sess) {
      floatingBtn.hidden = true;
      return;
    }
    const awayFromBottom = !sess.autoFollow || (historyEl.scrollHeight - historyEl.clientHeight - historyEl.scrollTop >= SCROLL_BOTTOM_EPSILON_PX);
    floatingBtn.hidden = !awayFromBottom;
    if (!awayFromBottom) {
      sess.hasUnread = false;
      floatingBtn.classList.remove('wk-s-is-unread');
      return;
    }
    const labelEl = floatingBtn.querySelector('.wk-s-floating-label');
    if (labelEl) labelEl.textContent = sess.hasUnread ? '新进展' : '最新消息';
    floatingBtn.classList.toggle('wk-s-is-unread', Boolean(sess.hasUnread));
  }

  function verifyDetailTarget(sess, data) {
    const m = data?.meta;
    if (!m || typeof m !== 'object') return true;
    if (m.environment_id && String(m.environment_id) !== sess.envId) return false;
    if (m.thread_id && bareThreadId(sess.envId, m.thread_id) !== sess.bareId) return false;
    return true;
  }

  async function fetchThreadDetailPage(sess, { fullText = true, before = '', signal } = {}) {
    const qs = new URLSearchParams({
      env: sess.envId,
      include_diff: '0',
      full_text: fullText ? '1' : '0',
      max_messages: String(DETAIL_PAGE_SIZE),
    });
    if (before) qs.set('before', before);
    return api(`/api/t3/threads/${encodeURIComponent(sess.bareId)}?${qs.toString()}`, { signal });
  }

  function scheduleFullTextBackfill(sess) {
    if (!sess || disposed || sess.fullTextInFlight) {
      if (sess?.fullTextInFlight) sess.fullTextQueued = true;
      return;
    }
    clearTimeout(sess.fullTextTimer);
    const delay = isRunningStatus(sess.meta?.status) ? 260 : 20;
    sess.fullTextTimer = setTimeout(() => { void runFullTextBackfill(sess); }, delay);
  }

  async function runFullTextBackfill(sess) {
    if (disposed || isHidden || sess.key !== activeKey || sess.fullTextInFlight) return;
    sess.fullTextInFlight = true;
    sess.fullTextQueued = false;
    try {
      const res = await fetchThreadDetailPage(sess, { fullText: true, signal: readAbort?.signal });
      if (disposed || sess.key !== activeKey || !verifyDetailTarget(sess, res)) return;
      for (const raw of res?.messages || []) {
        if (raw?.id && !raw.text_truncated) {
          sess.fullTextFetchedFor.add(`${raw.id}:${String(raw.text || '').length}`);
        }
      }
      applyDetailSnapshot(sess, res, { mode: 'backfill', fromBackfill: true });
      // 若仍有更早的分页截断消息不在最新 60 条窗口内，用 before 补一次
      const stillTruncated = sess.messagesOrder
        .map((id) => sess.messagesById.get(id))
        .filter((m) => m && m.text_truncated && !sess.fullTextFetchedFor.has(`${m.id}:${m.text.length}`));
      for (const tm of stillTruncated.slice(0, 2)) {
        const idx = sess.messagesOrder.indexOf(tm.id);
        const afterId = idx >= 0 ? sess.messagesOrder[idx + 1] : '';
        if (!afterId) break;
        const page = await fetchThreadDetailPage(sess, { fullText: true, before: afterId, signal: readAbort?.signal });
        if (disposed || sess.key !== activeKey || !verifyDetailTarget(sess, page)) break;
        for (const raw of page?.messages || []) {
          if (raw?.id) sess.fullTextFetchedFor.add(`${raw.id}:${String(raw.text || '').length}`);
        }
        mergeMessagesWindow(sess, page?.messages || [], { mode: 'backfill' });
        renderSessionView(sess, { preserveReading: true });
      }
    } catch {
      // 回补失败时保留已有截断预览，不破坏时间线
    } finally {
      sess.fullTextInFlight = false;
      if (sess.fullTextQueued && !disposed && !isHidden && sess.key === activeKey) {
        scheduleFullTextBackfill(sess);
      }
    }
  }

  async function bridgeGap(sess, latestIncoming) {
    if (!sess || disposed || !Array.isArray(latestIncoming) || !latestIncoming.length) return;
    const anchorIds = latestIncoming.map((m) => m.id).filter(Boolean);
    if (!anchorIds.length) return;
    const anchorSet = new Set(anchorIds);
    const hasPreGap = sess.messagesOrder.some((id) => !anchorSet.has(id));
    if (!hasPreGap) return;
    let cursor = String(anchorIds[0] || '');
    const bridged = [];
    let foundOverlap = false;
    try {
      for (let pageNo = 0; pageNo < MAX_GAP_PAGES && cursor; pageNo += 1) {
        const page = await fetchThreadDetailPage(sess, { fullText: true, before: cursor, signal: readAbort?.signal });
        if (disposed || sess.key !== activeKey || !verifyDetailTarget(sess, page)) return;
        const msgs = (page?.messages || []).map((r, i) => normalizeMessage(r, i)).filter(Boolean);
        if (!msgs.length) break;
        for (const m of msgs) {
          if (!m.text_truncated) {
            sess.fullTextFetchedFor.add(`${m.id}:${m.text.length}`);
          }
        }
        // 使用实时有序序列中的非锚点历史（涵盖回填期间上翻新加入的更早消息）判定衔接
        const curAnchorIdx = sess.messagesOrder.findIndex((id) => anchorSet.has(id));
        const livePreGapIds = curAnchorIdx >= 0 ? sess.messagesOrder.slice(0, curAnchorIdx) : sess.messagesOrder;
        const livePreGapSet = new Set(livePreGapIds.filter((id) => !anchorSet.has(id)));
        const overlapAt = msgs.findIndex((m) => livePreGapSet.has(m.id));
        if (overlapAt >= 0) {
          foundOverlap = true;
          bridged.unshift(...msgs.slice(overlapAt + 1));
          break;
        }
        bridged.unshift(...msgs);
        if (!page.has_more || !page.next_before || page.next_before === cursor) break;
        cursor = String(page.next_before);
      }
      if (disposed || sess.key !== activeKey) return;
      if (foundOverlap && bridged.length) {
        const merged = mergeBridgedMessages(sess, anchorIds, bridged);
        if (merged) {
          sess.gapWarning = '';
          renderSessionView(sess, { preserveReading: true });
        }
      } else if (!foundOverlap) {
        sess.gapWarning = '断线期间新增消息较多，部分中间记录可能需要重新载入。';
        renderSessionView(sess, { preserveReading: true });
      }
    } catch {
      // 缺口回补失败时不丢当前显示
    }
  }

  function applyDetailSnapshot(sess, detail, { mode = 'live', fromBackfill = false } = {}) {
    if (!detail || typeof detail !== 'object' || !verifyDetailTarget(sess, detail)) return;
    if (!fromBackfill && !sess.loadingInitial && (detail.meta || Array.isArray(detail.messages))) {
      sess.detailLoaded = true;
    }
    if (!fromBackfill) {
      if (detail.meta && typeof detail.meta === 'object') {
        sess.meta = detail.meta;
        if (detail.meta.environment_label) sess.envLabel = String(detail.meta.environment_label);
      }
      if (detail.git !== undefined) sess.git = detail.git;
      if (Array.isArray(detail.runs)) {
        sess.runs = detail.runs;
        sess.runsById = new Map(detail.runs.filter((r) => r?.id).map((r) => [String(r.id), r]));
      }
      if (Array.isArray(detail.plans)) sess.plans = detail.plans;
      if (Array.isArray(detail.subagents)) sess.subagents = detail.subagents;
      if (Array.isArray(detail.pending_requests)) sess.pendingRequests = detail.pending_requests;
      if (Array.isArray(detail.resolved_request_ids)) {
        sess.resolvedRequestIds = new Set(detail.resolved_request_ids.map(String));
      }
      if (detail.resolved_requests && typeof detail.resolved_requests === 'object') {
        sess.resolvedRequests = detail.resolved_requests;
      }
      if (Array.isArray(detail.queued_messages)) sess.queuedMessages = detail.queued_messages;
      if (Array.isArray(detail.activities)) mergeActivities(sess, detail.activities);
    }

    const hasMore = typeof detail.has_more === 'boolean' ? detail.has_more : undefined;
    const nextBefore = typeof detail.next_before === 'string' ? detail.next_before : undefined;
    const res = mergeMessagesWindow(sess, detail.messages || [], { mode, hasMore, nextBefore });

    if (!fromBackfill && res.needFullTextIds.length) {
      scheduleFullTextBackfill(sess);
    }
    if (!fromBackfill && res.gapDetected && Array.isArray(detail.messages) && detail.messages.length) {
      void bridgeGap(sess, detail.messages.map((r, i) => normalizeMessage(r, i)).filter(Boolean));
    }

    // 同步当前草稿（普通草稿与答复草稿）的目标绑定失效/版本变更检查
    const d = getDraft(sess.key, sess.envId, sess.bareId);
    reconcileDraftBinding(sess, d);

    if (sess.key === activeKey && !isHidden && !disposed) {
      const follow = sess.autoFollow && !hasSelectionInLog();
      if (!follow && res.hasNewTail) sess.hasUnread = true;
      renderSessionView(sess, { preserveReading: !follow });
      if (follow) {
        scrollToBottomImmediate();
        scheduleAutoFollowSettle(sess);
      }
      updateFloatingPill(sess);
      updateLiveTicker();
    }
  }

  async function loadInitialDetail(sess, { force = false } = {}) {
    if (!sess || disposed || isHidden) return;
    if (sess.loadingInitial && !force) return;
    const reqSeq = (sess.detailSeq = (sess.detailSeq || 0) + 1);
    const wasDetailLoaded = sess.detailLoaded;
    sess.loadingInitial = true;
    sess.loadError = '';
    const startLiveEpoch = sess.liveEpoch;
    if (sess.key === activeKey) renderSessionView(sess);
    try {
      const data = await fetchThreadDetailPage(sess, { fullText: true, signal: readAbort?.signal });
      if (disposed || sess.detailSeq !== reqSeq || sess.key !== activeKey || !verifyDetailTarget(sess, data)) {
        if (sess.detailSeq === reqSeq) sess.loadingInitial = false;
        return;
      }
      sess.loadingInitial = false;
      sess.detailLoaded = true;
      for (const raw of data?.messages || []) {
        if (raw?.id && !raw.text_truncated) {
          sess.fullTextFetchedFor.add(`${raw.id}:${String(raw.text || '').length}`);
        }
      }
      const staleDuringFetch = wasDetailLoaded && sess.liveEpoch !== startLiveEpoch && sess.messagesOrder.length > 0;
      applyDetailSnapshot(sess, data, {
        mode: staleDuringFetch ? 'backfill' : (sess.messagesOrder.length ? 'live' : 'initial'),
        fromBackfill: staleDuringFetch,
      });
      if ((!sess.savedAnchor || sess.savedAnchor.atBottom) && !hasSelectionInLog()) {
        sess.autoFollow = true;
        scrollToBottomImmediate();
        scheduleAutoFollowSettle(sess);
      } else if (sess.savedAnchor && !sess.savedAnchor.atBottom) {
        restoreViewAnchor(sess);
      }
    } catch (err) {
      if (sess.detailSeq === reqSeq) sess.loadingInitial = false;
      if (err?.name === 'AbortError' || disposed || sess.detailSeq !== reqSeq || sess.key !== activeKey) return;
      if (onThreadMissing?.({ envId: sess.envId, threadId: sess.bareId, err }) === true) {
        sess.loadError = '';
        return;
      }
      sess.loadError = err?.message || '读取会话详情失败';
      renderSessionView(sess);
    }
  }

  async function loadOlderPage(sess) {
    if (!sess || disposed || isHidden) return;
    if (sess.loadingMore || !sess.hasMore || !sess.nextBefore) return;
    sess.loadingMore = true;
    sess.olderError = '';
    const preBarAnchor = sess.autoFollow ? null : captureTopVisibleAnchor();
    updateOlderBar(sess);
    if (preBarAnchor) restoreAnchorAfterPrepend(preBarAnchor);
    const cursor = sess.nextBefore;
    try {
      const data = await fetchThreadDetailPage(sess, { fullText: true, before: cursor, signal: readAbort?.signal });
      if (disposed || sess.key !== activeKey || !verifyDetailTarget(sess, data)) return;
      sess.loadingMore = false;
      const anchor = captureTopVisibleAnchor();
      for (const raw of data?.messages || []) {
        if (raw?.id && !raw.text_truncated) {
          sess.fullTextFetchedFor.add(`${raw.id}:${String(raw.text || '').length}`);
        }
      }
      mergeActivities(sess, data?.activities);
      mergeMessagesWindow(sess, data?.messages || [], {
        mode: 'prepend',
        hasMore: Boolean(data?.has_more),
        nextBefore: String(data?.next_before || ''),
      });
      renderSessionView(sess, { preserveReading: true });
      restoreAnchorAfterPrepend(anchor);
      updateFloatingPill(sess);
    } catch (err) {
      if (err?.name === 'AbortError' || disposed || sess.key !== activeKey) return;
      sess.loadingMore = false;
      sess.olderError = err?.message || '更早的记录游标已失效或读取失败';
      renderSessionView(sess, { preserveReading: true });
    }
  }

  function stopStream() {
    clearTimeout(reconnectTimer);
    reconnectTimer = 0;
    if (streamAbort) {
      streamAbort.abort();
      streamAbort = null;
    }
  }

  function scheduleReconnect(sess, immediate = false) {
    if (disposed || isHidden || sess.key !== activeKey) return;
    clearTimeout(reconnectTimer);
    const delays = [600, 1500, 3000, 6000, 12000];
    const wait = immediate ? 450 : delays[Math.min(reconnectAttempt, delays.length - 1)];
    reconnectAttempt += 1;
    sess.streamState = 'reconnecting';
    updateStatuslineNode(sess);
    reconnectTimer = setTimeout(() => {
      if (!disposed && !isHidden && sess.key === activeKey) {
        void startStream(sess);
      }
    }, wait);
    reconnectTimer?.unref?.();
  }

  async function startStream(sess) {
    if (!sess || disposed || isHidden || sess.key !== activeKey) return;
    stopStream();
    const ac = new AbortController();
    streamAbort = ac;
    sess.streamState = 'connecting';
    sess.streamError = '';
    updateStatuslineNode(sess);
    const url = `/api/t3/threads/${encodeURIComponent(sess.bareId)}/stream?env=${encodeURIComponent(sess.envId)}`;
    try {
      const res = await fetch(url, {
        method: 'GET',
        credentials: 'same-origin',
        headers: { Accept: 'text/event-stream' },
        signal: ac.signal,
      });
      if (ac.signal.aborted || disposed || isHidden || sess.key !== activeKey) return;
      await readSseResponse(res, (eventName, payload) => {
        if (ac.signal.aborted || disposed || isHidden || sess.key !== activeKey) return;
        if (eventName === 'detail' && payload && typeof payload === 'object') {
          reconnectAttempt = 0;
          sess.streamState = 'live';
          sess.streamError = '';
          sess.liveEpoch += 1;
          applyDetailSnapshot(sess, payload, { mode: 'live' });
        } else if (eventName === 'error') {
          sess.streamState = 'reconnecting';
          sess.streamError = String(payload?.detail || '实时流暂时不可用');
          updateStatuslineNode(sess);
        }
      });
      if (!ac.signal.aborted && !disposed && !isHidden && sess.key === activeKey) {
        // 服务端 300s 周期正常收尾后无缝重连
        reconnectAttempt = 0;
        scheduleReconnect(sess, true);
      }
    } catch (err) {
      if (ac.signal.aborted || err?.name === 'AbortError' || disposed || isHidden || sess.key !== activeKey) return;
      const status = Number(err?.status || 0);
      sess.streamError = err?.message || '实时流连接中断';
      if (status === 401 || status === 403 || status === 404) {
        sess.streamState = 'error';
        updateStatuslineNode(sess);
        return;
      }
      scheduleReconnect(sess, false);
    }
  }

  const olderBarEl = h('div', { class: 'wk-s-older-bar', hidden: true });
  function updateOlderBar(sess) {
    if (!sess || (!sess.hasMore && !sess.loadingMore && !sess.olderError && !sess.gapWarning)) {
      olderBarEl.hidden = true;
      olderBarEl.replaceChildren();
      return;
    }
    olderBarEl.hidden = false;
    const parts = [];
    if (sess.gapWarning) {
      parts.push(h('div', { class: 'wk-s-older-err', role: 'status' },
        h('span', {}, sess.gapWarning),
        h('button', {
          type: 'button',
          class: 'wk-s-link-btn',
          onclick: () => {
            sess.gapWarning = '';
            sess.messagesOrder = [];
            sess.messagesById.clear();
            void loadInitialDetail(sess, { force: true });
          },
        }, '重新载入最新')));
    }
    if (sess.olderError) {
      parts.push(h('div', { class: 'wk-s-older-err', role: 'alert' },
        h('span', {}, sess.olderError),
        sess.nextBefore ? h('button', {
          type: 'button',
          class: 'wk-s-link-btn',
          onclick: () => void loadOlderPage(sess),
        }, '重试') : null,
        h('button', {
          type: 'button',
          class: 'wk-s-link-btn',
          onclick: () => {
            sess.olderError = '';
            sess.messagesOrder = [];
            sess.messagesById.clear();
            sess.hasMore = false;
            sess.nextBefore = '';
            void loadInitialDetail(sess, { force: true });
          },
        }, '重新载入最新')));
    } else if (sess.loadingMore) {
      parts.push(h('div', { class: 'wk-s-older-loading', role: 'status' }, '正在加载更早的对话…'));
    } else if (sess.hasMore) {
      parts.push(h('button', {
        type: 'button',
        class: 'wk-s-older-btn',
        onclick: () => void loadOlderPage(sess),
      }, '加载更早的对话'));
    }
    setChildren(olderBarEl, ...parts);
  }



  async function submitDecision(sess, req, payload, { customDraftText = '' } = {}) {
    if (readOnly || !sess || disposed) return;
    const reqKey = `${req.request_id}:${req.request_version || ''}`;
    if (sess.requestBusy.has(reqKey)) return;
    const targetKey = sess.key;
    // 提交前核对持有时的原 request_id + request_version 仍存在，绝不借新版本猜答
    const exactLive = (sess.pendingRequests || []).find(
      (r) => r.request_id === req.request_id
        && String(r.request_version || '') === String(req.request_version || ''),
    );
    if (!exactLive) {
      showSessionNotice(targetKey, '原提问版本已变化或已结束，未发送，请先核对当前问题', 'error');
      return;
    }
    const targetDraft = getDraft(targetKey, sess.envId, sess.bareId);
    const boundEditVer = targetDraft.answerVersion;
    sess.requestBusy.add(reqKey);
    if (sess.key === activeKey) renderSessionView(sess, { preserveReading: true });
    try {
      await post(`/api/t3/threads/${encodeURIComponent(sess.bareId)}/respond`, {
        environment_id: sess.envId,
        request_id: req.request_id,
        request_version: req.request_version || '',
        ...payload,
      });
      if (customDraftText && targetDraft.composerMode === 'answer'
          && targetDraft.answerVersion === boundEditVer
          && targetDraft.answerText.trim() === customDraftText) {
        targetDraft.answerText = '';
        targetDraft.composerMode = 'normal';
        targetDraft.answerBound = null;
        targetDraft.answerDrift = null;
      }
      targetDraft.failedAnswer = null;
      showSessionNotice(targetKey, '已回复给当前会话');
      onRefresh?.();
      if (!disposed && sess.key === activeKey && !isHidden) {
        void loadInitialDetail(sess, { force: true });
      }
    } catch (err) {
      const errStatus = Number(err?.status || 0);
      const rejected = err?.accepted === false || errStatus === 400 || errStatus === 404 || errStatus === 409 || errStatus === 422;
      const uncertain = !rejected || err?.code === 'uncertain_delivery';
      const msg = uncertain
        ? (err?.message || '答复送达结果未确认，请先刷新核对当前提问状态')
        : (err?.message || '回复没送过去，请先核对当前提问');
      if (customDraftText) {
        targetDraft.failedAnswer = {
          text: customDraftText,
          requestId: req.request_id,
          requestVersion: String(req.request_version || ''),
          questionId: req.questions?.[0]?.id || '',
          error: msg,
          uncertain,
        };
      }
      showSessionNotice(targetKey, msg, 'error');
      if ((errStatus === 409 || uncertain) && !disposed && sess.key === activeKey && !isHidden) {
        void loadInitialDetail(sess, { force: true });
      }
    } finally {
      sess.requestBusy.delete(reqKey);
      if (!disposed && sess.key === activeKey && !isHidden) {
        renderSessionView(sess, { preserveReading: true });
        renderComposer();
      }
    }
  }

  function buildPendingRequestNode(sess, req) {
    const reqKey = `${req.request_id}:${req.request_version || ''}`;
    const busy = sess.requestBusy.has(reqKey);
    const isApproval = Boolean(req.is_approval);
    const questions = Array.isArray(req.questions) ? req.questions : [];
    const whoLabel = [sess.meta?.provider_label || sess.meta?.model || (sess.meta?.engine === 'kettu' ? 'Kettu' : '工坊'), sess.envLabel].filter(Boolean).join(' · ');
    const titleText = req.prompt || req.title || questions[0]?.question || (isApproval ? '需要你确认操作' : '等你答复');

    const top = h('div', { class: 'wk-s-req-top' },
      ico('circle-dot', 'wk-s-req-icon'),
      h('div', { class: 'wk-s-flex1' },
        h('h2', { class: 'wk-s-req-title' }, titleText),
        h('div', { class: 'wk-s-req-meta' },
          h('span', { class: 'wk-s-wait-badge' }, h('span', { class: 'wk-s-dot' }), readOnly ? '等待处理（只读）' : '等你答复'),
          whoLabel ? h('small', {}, whoLabel) : null)));

    const bodyKids = [];
    if (req.detail) {
      bodyKids.push(h('pre', { class: 'wk-s-req-detail' }, req.detail));
    }

    const needsFullForm = !req.request_id
      || (!isApproval && !req.request_version)
      || (!isApproval && questions.some((q) => q.requires_full_form));

    if (readOnly) {
      // 只读视图：展示提问内容和选项预览，绝不提供可操作的审批/答题按钮
      if (!isApproval && questions.length) {
        bodyKids.push(h('div', { class: 'wk-s-answers wk-s-is-readonly' },
          ...questions.map((q) => {
            const opts = Array.isArray(q.option_items) && q.option_items.length
              ? q.option_items
              : (q.options || []).map((o) => ({ label: o, value: o, description: '' }));
            return h('div', { class: 'wk-s-q-block' },
              questions.length > 1 ? h('div', { class: 'wk-s-q-heading' }, q.question) : null,
              ...opts.map((opt, idx) => h('div', { class: 'wk-s-answer wk-s-is-static' },
                h('span', { class: 'wk-s-idx' }, String(idx + 1)),
                h('span', { class: 'wk-s-answer-text' }, opt.label,
                  opt.description ? h('small', {}, opt.description) : null))));
          })));
      }
      return h('section', {
        class: 'wk-s-request wk-s-is-readonly',
        'aria-label': '待处理提问',
        dataset: { wkKey: `req:${reqKey}` },
      }, top, ...bodyKids);
    }

    if (needsFullForm) {
      bodyKids.push(h('div', { class: 'wk-s-req-base' },
        h('span', { class: 'wk-s-choice-label wk-s-flex1' }, '此问题包含完整表单或重名选项，请打开原版 T3 作答'),
        h('button', {
          type: 'button',
          class: 'wk-s-btn wk-s-btn-primary',
          onclick: () => onNative?.({ envId: sess.envId, threadId: sess.bareId }),
        }, '打开原版')));
      return h('section', {
        class: 'wk-s-request',
        'aria-label': '待你答复',
        dataset: { wkKey: `req:${reqKey}` },
      }, top, ...bodyKids);
    }

    if (isApproval) {
      const decs = Array.isArray(req.decisions) && req.decisions.length
        ? req.decisions
        : [
            { decision: 'accept', label: '批准继续' },
            { decision: 'decline', label: '拒绝' },
          ];
      bodyKids.push(h('div', { class: 'wk-s-req-base wk-s-approval-acts' },
        ...decs.map((d, idx) => h('button', {
          type: 'button',
          class: d.decision === 'decline' || d.decision === 'cancel' ? 'wk-s-btn wk-s-btn-danger' : (idx === 0 ? 'wk-s-btn wk-s-btn-yes' : 'wk-s-btn'),
          disabled: busy,
          onclick: () => void submitDecision(sess, req, { decision: d.decision }),
        }, d.label || d.decision))));
      return h('section', {
        class: 'wk-s-request',
        'aria-label': '待你审批',
        dataset: { wkKey: `req:${reqKey}` },
      }, top, ...bodyKids);
    }

    // 单题单选：沿用 ux-lab 清晰的数字序号列表 + 底部「自己写」切换输入器答复模式
    if (questions.length === 1 && !questions[0].multi_select) {
      const q = questions[0];
      const opts = Array.isArray(q.option_items) && q.option_items.length
        ? q.option_items
        : (q.options || []).map((o) => ({ label: o, value: o, description: '' }));
      if (opts.length) {
        bodyKids.push(h('div', { class: 'wk-s-answers' },
          ...opts.map((opt, idx) => h('button', {
            type: 'button',
            class: 'wk-s-answer',
            disabled: busy,
            onclick: () => void submitDecision(sess, req, { answers: { [q.id]: opt.value } }),
          }, h('span', { class: 'wk-s-idx' }, String(idx + 1)),
          h('span', { class: 'wk-s-answer-text' }, opt.label,
            opt.description ? h('small', {}, opt.description) : null)))));
      }
      bodyKids.push(h('div', { class: 'wk-s-req-base' },
        h('span', { class: 'wk-s-choice-label wk-s-flex1' }, opts.length ? '选择一项，或补充你的做法' : '请填写你的答复'),
        q.allow_custom_answer !== false ? h('button', {
          type: 'button',
          class: 'wk-s-btn',
          disabled: busy,
          onclick: () => {
            const d = getDraft(sess.key, sess.envId, sess.bareId);
            d.composerMode = 'answer';
            d.answerDrift = null;
            d.answerBound = {
              request_id: req.request_id,
              request_version: String(req.request_version || ''),
              question_id: q.id,
              prompt: q.question || titleText,
            };
            renderComposer(true);
          },
        }, '自己写') : null));
    } else {
      // 多选或多题表单：每个题目独立选值，统一提交 answers
      if (!sess.requestSelections.has(reqKey)) sess.requestSelections.set(reqKey, new Map());
      const selMap = sess.requestSelections.get(reqKey);
      const formBox = h('div', { class: 'wk-s-answers' });
      const submitBtn = h('button', {
        type: 'button',
        class: 'wk-s-btn wk-s-btn-yes',
        disabled: busy,
        onclick: () => {
          const answers = {};
          for (const q of questions) {
            const val = selMap.get(q.id);
            if (q.multi_select) {
              const arr = val instanceof Set ? [...val] : [];
              if (q.required !== false && arr.length < (q.min_selections || 1)) {
                showSessionNotice(sess.key, `请完成「${q.question}」`, 'error');
                return;
              }
              answers[q.id] = arr;
            } else {
              if (q.required !== false && (val == null || String(val).trim() === '')) {
                showSessionNotice(sess.key, `请回答「${q.question}」`, 'error');
                return;
              }
              if (val != null) answers[q.id] = String(val);
            }
          }
          void submitDecision(sess, req, { answers });
        },
      }, '提交回答');

      for (const q of questions) {
        const opts = Array.isArray(q.option_items) && q.option_items.length
          ? q.option_items
          : (q.options || []).map((o) => ({ label: o, value: o, description: '' }));
        const qBlock = h('div', { class: 'wk-s-q-block' },
          h('div', { class: 'wk-s-q-heading' }, q.question));
        if (q.multi_select) {
          if (!(selMap.get(q.id) instanceof Set)) selMap.set(q.id, new Set());
          const set = selMap.get(q.id);
          for (const opt of opts) {
            const chk = h('input', { type: 'checkbox', checked: set.has(opt.value), disabled: busy });
            chk.addEventListener('change', () => {
              if (chk.checked) set.add(opt.value);
              else set.delete(opt.value);
            });
            qBlock.append(h('label', { class: 'wk-s-check-opt' },
              chk,
              h('span', { class: 'wk-s-answer-text' }, opt.label,
                opt.description ? h('small', {}, opt.description) : null)));
          }
        } else {
          for (const opt of opts) {
            const curVal = selMap.get(q.id);
            const radio = h('input', {
              type: 'radio',
              name: `wk-s-${reqKey}-${q.id}`,
              checked: curVal === opt.value,
              disabled: busy,
            });
            radio.addEventListener('change', () => { if (radio.checked) selMap.set(q.id, opt.value); });
            qBlock.append(h('label', { class: 'wk-s-check-opt' },
              radio,
              h('span', { class: 'wk-s-answer-text' }, opt.label,
                opt.description ? h('small', {}, opt.description) : null)));
          }
          if (q.allow_custom_answer !== false) {
            const curVal = selMap.get(q.id);
            const customInput = h('input', {
              type: 'text',
              class: 'wk-s-q-custom',
              placeholder: '或输入自定义回答…',
              value: opts.some((o) => o.value === curVal) ? '' : String(curVal || ''),
              disabled: busy,
            });
            customInput.addEventListener('input', () => {
              selMap.set(q.id, customInput.value);
            });
            qBlock.append(customInput);
          }
        }
        formBox.append(qBlock);
      }
      bodyKids.push(formBox, h('div', { class: 'wk-s-req-base' },
        h('span', { class: 'wk-s-choice-label wk-s-flex1' }, '完成后统一提交'),
        submitBtn));
    }

    return h('section', {
      class: 'wk-s-request',
      'aria-label': '待你答复',
      dataset: { wkKey: `req:${reqKey}` },
    }, top, ...bodyKids);
  }

  async function handleQueueAction(sess, action, queuedRunId, boundActiveRunId = '') {
    if (readOnly || !sess || disposed) return;
    const targetKey = sess.key;
    if (action === 'promote_to_steer' && !boundActiveRunId) {
      showSessionNotice(targetKey, '缺少目标运行轮次编号，无法转为立即插话', 'error');
      return;
    }
    try {
      await post(`/api/t3/threads/${encodeURIComponent(sess.bareId)}/queue`, {
        environment_id: sess.envId,
        action,
        queued_run_id: queuedRunId,
        ...(action === 'promote_to_steer' ? { target_run_id: boundActiveRunId } : {}),
      });
      showSessionNotice(targetKey, action === 'promote_to_steer' ? '已转为立即插话' : '已取消排队消息');
      onRefresh?.();
      if (!disposed && sess.key === activeKey && !isHidden) {
        void loadInitialDetail(sess, { force: true });
      }
    } catch (err) {
      showSessionNotice(targetKey, err?.message || '队列操作未成功', 'error');
    }
  }

  function buildQueuedNode(sess) {
    const items = sess.queuedMessages || [];
    if (!items.length) return null;
    const activeRunId = String(sess.meta?.active_run_id || '');
    return h('div', { class: 'wk-s-queued', dataset: { wkKey: 'queue' }, role: 'region', 'aria-label': '排队中的消息' },
      h('div', { class: 'wk-s-queued-head' },
        ico('queue'),
        h('span', {}, `排队待发（${items.length}）`)),
      ...items.map((q) => h('div', { class: 'wk-s-queued-row' },
        h('span', { class: 'wk-s-queued-text' }, q.text || '（待发送消息）'),
        !readOnly ? h('div', { class: 'wk-s-queued-acts' },
          activeRunId ? h('button', {
            type: 'button',
            class: 'wk-s-link-btn',
            onclick: () => void handleQueueAction(sess, 'promote_to_steer', q.run_id, activeRunId),
          }, '立即插话') : null,
          h('button', {
            type: 'button',
            class: 'wk-s-link-btn wk-s-is-danger',
            onclick: () => void handleQueueAction(sess, 'cancel', q.run_id),
          }, '取消')) : null)));
  }

  const statuslineEl = h('div', { class: 'wk-s-statusline', dataset: { wkKey: 'statusline' } });
  function updateStatuslineNode(sess) {
    if (!sess) {
      statuslineEl.replaceChildren();
      return;
    }
    const status = String(sess.meta?.status || sess.threadMeta?.status || 'idle').toLowerCase();
    const isLive = isRunningStatus(status);
    const isWaiting = status === 'waiting' || (sess.pendingRequests?.length > 0 && status !== 'failed' && status !== 'cancelled');
    const effStatus = isWaiting ? 'waiting' : status;

    let badge;
    if (effStatus === 'waiting') badge = h('span', { class: 'wk-s-dot wk-s-is-wait' });
    else if (isLive) badge = liveDots();
    else if (effStatus === 'failed') badge = ico('alert', 'wk-s-deltext');
    else if (effStatus === 'completed') badge = ico('check', 'wk-s-pass');
    else badge = ico('circle-dot', 'wk-s-muted');

    let durStr = '';
    if (isLive && sess.meta?.active_run_started_at) {
      const started = Date.parse(sess.meta.active_run_started_at);
      if (Number.isFinite(started)) durStr = formatDurationMs(Date.now() - started);
    } else if (!isLive && sess.runs.length) {
      durStr = runDurationLabel(sess.runs[sess.runs.length - 1], false);
    }

    const parts = [];
    if (durStr) parts.push(durStr);
    const statusWord = STATUS_TEXT[effStatus] || '待命';
    if (effStatus === 'failed' && sess.meta?.last_error) {
      parts.push(`出错：${sess.meta.last_error}`);
    } else {
      parts.push(statusWord);
    }
    if (sess.streamState === 'reconnecting') {
      parts.push('连接重连中…');
    } else if (sess.streamState === 'error' && sess.streamError) {
      parts.push(sess.streamError);
    }

    const retryLink = (sess.streamState === 'reconnecting' || sess.streamState === 'error')
      ? h('button', {
          type: 'button',
          class: 'wk-s-link-btn',
          onclick: () => {
            reconnectAttempt = 0;
            void loadInitialDetail(sess, { force: true });
            void startStream(sess);
          },
        }, '立即重连')
      : null;

    setChildren(
      statuslineEl,
      badge,
      h('span', { class: 'wk-s-flex1' }, parts.join(' · ')),
      retryLink,
    );
  }

  function updateLiveTicker() {
    clearInterval(liveTickTimer);
    liveTickTimer = 0;
    const sess = currentSess();
    if (!sess || disposed || isHidden) return;
    const status = String(sess.meta?.status || sess.threadMeta?.status || '').toLowerCase();
    if (!isRunningStatus(status) || !sess.meta?.active_run_started_at) return;
    liveTickTimer = setInterval(() => {
      if (disposed || isHidden || sess.key !== activeKey) {
        clearInterval(liveTickTimer);
        liveTickTimer = 0;
        return;
      }
      updateStatuslineNode(sess);
    }, 1000);
    liveTickTimer?.unref?.();
  }

  function nodeContainsSelection(node) {
    if (!node) return false;
    const sel = typeof window !== 'undefined' ? window.getSelection?.() : null;
    if (!sel || sel.isCollapsed || !sel.rangeCount) return false;
    const range = sel.getRangeAt(0);
    return node.contains(range.startContainer) || node.contains(range.endContainer);
  }

  function buildNodeForItem(sess, item) {
    const onCopyCode = () => showSessionNotice(sess.key, '已复制代码');
    const onToggle = (nowOpen) => {
      if (nowOpen && !isNearBottom(historyEl)) {
        sess.autoFollow = false;
      }
      updateFloatingPill(sess);
    };
    switch (item.kind) {
      case 'user':
      case 'assistant':
        return buildMessageNode(sess, item, { onCopyCode });
      case 'steps':
        return buildStepsNode(sess, item, { onToggle });
      case 'plan':
        return buildPlanNode(sess, item, { onCopyCode, onToggle });
      case 'subagent':
        return buildSubagentNode(item);
      case 'turn_files':
        return buildTurnFilesNode(sess, item, { onChanges });
      case 'request':
        return buildPendingRequestNode(sess, item.req);
      case 'queue':
        return buildQueuedNode(sess);
      default:
        return null;
    }
  }

  function flushDeferredUpdates() {
    const sess = currentSess();
    if (!sess) return;
    let changed = false;
    for (const [k, rec] of domNodes.entries()) {
      if (rec.deferredItem && !nodeContainsSelection(rec.node)) {
        const fresh = buildNodeForItem(sess, rec.deferredItem);
        if (fresh) {
          rec.node.replaceWith(fresh);
          rec.node = fresh;
          rec.sig = rec.deferredSig;
          rec.deferredItem = null;
          rec.deferredSig = '';
          changed = true;
        }
      }
    }
    if (changed && sess.autoFollow && !hasSelectionInLog()) {
      scrollToBottomImmediate();
    }
  }

  function renderSessionView(sess, { preserveReading = false } = {}) {
    if (disposed || !sess || sess.key !== activeKey) return;
    if (sess.loadingInitial && !sess.messagesOrder.length && !sess.activities.length) {
      domNodes.clear();
      olderBarEl.hidden = true;
      logEl.replaceChildren(h('div', { class: 'wk-s-empty', role: 'status' }, '正在读取会话记录…'));
      renderReadonlyFoot(sess);
      renderComposer();
      return;
    }
    if (sess.loadError && !sess.messagesOrder.length && !sess.activities.length) {
      domNodes.clear();
      olderBarEl.hidden = true;
      logEl.replaceChildren(h('div', { class: 'wk-s-error-box', role: 'alert' },
        h('p', {}, sess.loadError),
        h('div', { class: 'wk-s-error-acts' },
          h('button', {
            type: 'button',
            class: 'wk-s-btn wk-s-btn-primary',
            onclick: () => void loadInitialDetail(sess, { force: true }),
          }, '重试'),
          onNative ? h('button', {
            type: 'button',
            class: 'wk-s-btn',
            onclick: () => onNative({ envId: sess.envId, threadId: sess.bareId }),
          }, '打开原版') : null,
          onReturnOverview ? h('button', {
            type: 'button',
            class: 'wk-s-btn',
            onclick: () => onReturnOverview({ envId: sess.envId, threadId: sess.bareId }),
          }, '回到总览') : null)));
      renderReadonlyFoot(sess);
      renderComposer();
      return;
    }

    const anchor = preserveReading ? captureTopVisibleAnchor() : null;
    updateOlderBar(sess);
    const items = buildTimelineItems(sess);
    for (const req of sess.pendingRequests || []) {
      const rk = `${req.request_id}:${req.request_version || ''}`;
      items.push({ key: `req:${rk}`, kind: 'request', req });
    }
    if ((sess.queuedMessages || []).length) {
      items.push({ key: 'queue', kind: 'queue' });
    }

    const desiredNodes = [];
    if (!olderBarEl.hidden) desiredNodes.push(olderBarEl);

    if (!items.length) {
      domNodes.clear();
      desiredNodes.push(h('div', { class: 'wk-s-empty' }, '这条会话暂时还没有可展示的对话内容。'));
    } else {
      const activeKeys = new Set();
      for (const item of items) {
        activeKeys.add(item.key);
        const sig = computeItemSignature(sess, item, readOnly);
        const prev = domNodes.get(item.key);
        if (prev && prev.sig === sig && prev.node.isConnected !== undefined) {
          desiredNodes.push(prev.node);
          continue;
        }
        if (prev && prev.node && nodeContainsSelection(prev.node)) {
          // 选区保护：用户正拖动选择该流式消息，先保留节点不打断选区
          prev.deferredItem = item;
          prev.deferredSig = sig;
          desiredNodes.push(prev.node);
          continue;
        }
        const nextNode = buildNodeForItem(sess, item);
        if (nextNode) {
          domNodes.set(item.key, { node: nextNode, sig, deferredItem: null, deferredSig: '' });
          desiredNodes.push(nextNode);
        }
      }
      for (const k of [...domNodes.keys()]) {
        if (!activeKeys.has(k)) domNodes.delete(k);
      }
    }

    updateStatuslineNode(sess);
    desiredNodes.push(statuslineEl);

    syncChildren(logEl, desiredNodes);
    if (preserveReading && anchor && !sess.autoFollow) {
      // 确保上方内容变动不会抢走阅读锚点；节点被替换时优先按原 msgId/key 找回
      const node = resolveAnchorNode(anchor);
      if (node && node.isConnected) {
        const nextTop = node.getBoundingClientRect().top;
        const histTop = historyEl.getBoundingClientRect().top;
        const delta = (nextTop - histTop) - (anchor.prevTop - anchor.histTop);
        if (Math.abs(delta) > 1 && Math.abs(delta) < 1200) {
          historyEl.scrollTop += delta;
          lastKnownScrollTop = historyEl.scrollTop;
        }
      }
    }

    renderReadonlyFoot(sess);
    renderComposer();
    if (stopConfirmTarget) renderPopover();
    updateFloatingPill(sess);
  }

  function renderReadonlyFoot(sess) {
    if (!readOnly || !readonlyFoot) return;
    if (!sess) {
      readonlyFoot.hidden = true;
      readonlyFoot.replaceChildren();
      return;
    }
    const meta = sess.meta || sess.threadMeta || {};
    const branch = meta.branch || '';
    const project = meta.project || '';
    readonlyFoot.hidden = false;
    setChildren(
      readonlyFoot,
      h('div', { class: 'wk-s-statusbar' },
        ico('laptop'),
        h('span', { class: 'wk-s-host-label' }, sess.envLabel || sess.envId || '设备'),
        project ? folderGlyph() : null,
        project ? h('span', { class: 'wk-s-proj-label' }, project) : null,
        branch ? ico('git-branch') : null,
        branch ? h('span', { class: 'wk-s-ell wk-s-flex1', title: branch }, branch) : h('span', { class: 'wk-s-flex1' }),
        onQuote ? h('button', {
          type: 'button',
          class: 'wk-s-quick wk-s-ask-xia',
          onmousedown: (e) => e.preventDefault(),
          onclick: () => {
            onQuote({ envId: sess.envId, threadId: sess.bareId, text: readSelectedTextInLog() });
          },
        }, sunGlyph(), h('span', { class: 'wk-s-ask-label' }, '问小夏')) : null,
        onNative ? h('button', {
          type: 'button',
          class: 'wk-s-quick',
          onclick: () => onNative({ envId: sess.envId, threadId: sess.bareId }),
        }, ico('expand'), h('span', {}, '原版')) : null),
    );
  }

  // 持久化的输入器节点（避免实时流刷新重建 <textarea> 导致 IME 组字或焦点丢失）
  let textareaEl = null;
  let fileInputEl = null;
  let chipsHost = null;
  let actionsHost = null;
  let statusbarHost = null;
  let popoverHost = null;
  let composerInitialized = false;

  function ensureComposerShell() {
    if (readOnly || composerInitialized) return;
    composerInitialized = true;
    chipsHost = h('div', { class: 'wk-s-chips' });
    textareaEl = h('textarea', {
      class: 'wk-s-input',
      rows: '2',
      placeholder: '继续这条会话…',
      'aria-label': '输入消息',
    });
    fileInputEl = h('input', { type: 'file', multiple: true, hidden: true });
    actionsHost = h('div', { class: 'wk-s-actions' });
    statusbarHost = h('div', { class: 'wk-s-statusbar' });
    popoverHost = h('div', { class: 'wk-s-popover-host' });

    const autoResize = () => {
      textareaEl.style.height = '';
      const targetH = Math.min(126, Math.max(42, textareaEl.scrollHeight || 42));
      textareaEl.style.height = `${targetH}px`;
    };

    textareaEl.addEventListener('input', () => {
      const sess = currentSess();
      if (!sess) return;
      const d = getDraft(sess.key, sess.envId, sess.bareId);
      if (d.composerMode === 'answer') {
        const hadDrift = Boolean(d.answerDrift);
        d.answerText = textareaEl.value;
        d.answerVersion += 1;
        if (hadDrift && !d.answerText.length) {
          reconcileDraftBinding(sess, d);
          renderComposer();
        }
      } else {
        const prevSig = d.boundTarget?.sig || '';
        const hadDrift = Boolean(d.targetDrift);
        d.text = textareaEl.value;
        d.editVersion += 1;
        syncDraftBindingOnEdit(sess, d);
        const nextSig = d.boundTarget?.sig || '';
        if (hadDrift && !d.targetDrift) {
          renderComposer();
        } else if (prevSig !== nextSig) {
          syncSendButtonState();
        }
      }
      autoResize();
      syncSendButtonState();
    });

    textareaEl.addEventListener('keydown', (e) => {
      if (isImeEvent(e)) return;
      if (e.key === 'Enter' && !e.shiftKey && !e.metaKey && !e.ctrlKey && !e.altKey) {
        e.preventDefault();
        void submitComposer();
      } else if (isBareEscape(e)) {
        if (dismissLayer()) {
          e.preventDefault();
          e.stopPropagation();
        }
      }
    });

    textareaEl.addEventListener('paste', (e) => {
      const files = [...(e.clipboardData?.files || [])];
      if (files.length) {
        e.preventDefault();
        void uploadAttachments(files);
      }
    });

    fileInputEl.addEventListener('change', () => {
      const files = [...(fileInputEl.files || [])];
      fileInputEl.value = '';
      if (files.length) void uploadAttachments(files);
    });

    const writeBox = h('div', { class: 'wk-s-write' }, chipsHost, textareaEl, actionsHost);
    const composerBox = h('div', { class: 'wk-s-composer' }, writeBox, statusbarHost);
    const footBox = h('div', { class: 'wk-s-foot' }, popoverHost, composerBox);
    composeHost.append(footBox, fileInputEl);
  }

  function syncSendButtonState() {
    if (readOnly || !composerInitialized) return;
    const sendBtn = actionsHost.querySelector('.wk-s-send');
    if (!sendBtn) return;
    const sess = currentSess();
    if (!sess) { sendBtn.disabled = true; return; }
    const d = getDraft(sess.key, sess.envId, sess.bareId);
    const rawVal = d.composerMode === 'answer' ? d.answerText : d.text;
    const hasReadyAtts = d.composerMode === 'normal' && d.attachments.some((a) => a.status === 'ready');
    const uploading = d.composerMode === 'normal' && d.attachments.some((a) => a.status === 'uploading');
    const isWaiting = d.composerMode === 'normal' && (sess.pendingRequests?.length > 0 || String(sess.meta?.status || '').toLowerCase() === 'waiting');
    const curTarget = describeCurrentNormalTarget(sess, d);
    const hasNormalDrift = d.composerMode === 'normal' && (
      Boolean(d.targetDrift)
      || (hasNormalDraftContent(d) && Boolean(d.boundTarget) && d.boundTarget.sig !== curTarget.sig)
    );
    const hasAnswerDrift = d.composerMode === 'answer' && Boolean(d.answerDrift);
    const notHydrated = !sess.detailLoaded;
    const missingSteerRun = d.composerMode === 'normal'
      && curTarget.kind === 'running'
      && curTarget.mode === 'steer'
      && !curTarget.runId;
    sendBtn.disabled = d.submitting
      || uploading
      || isWaiting
      || notHydrated
      || hasNormalDrift
      || hasAnswerDrift
      || missingSteerRun
      || (!rawVal.trim() && !hasReadyAtts);
  }

  async function uploadAttachments(files) {
    if (readOnly || disposed) return;
    const sess = currentSess();
    if (!sess) return;
    const targetKey = sess.key;
    const targetEnv = sess.envId;
    const targetDraft = getDraft(targetKey, targetEnv, sess.bareId);
    for (const file of files) {
      if (targetDraft.attachments.length >= 8) {
        showSessionNotice(targetKey, '单条消息最多附带 8 个附件', 'error');
        break;
      }
      const localId = `att-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
      const entry = {
        localId,
        name: file.name || 'attachment.bin',
        mimeType: file.type || 'application/octet-stream',
        sizeBytes: file.size || 0,
        status: 'uploading',
        attachment: null,
        error: '',
      };
      targetDraft.attachments.push(entry);
      // 含附件的非空稿在加入附件时立即固定目标与轮次版本
      syncDraftBindingOnEdit(sess, targetDraft);
      if (activeKey === targetKey && !isHidden && !disposed) renderComposer();
      try {
        const qs = new URLSearchParams({ env: targetEnv, name: entry.name });
        const resp = await fetch(`/api/t3/attachments?${qs.toString()}`, {
          method: 'POST',
          credentials: 'same-origin',
          headers: {
            Accept: 'application/json',
            'Content-Type': entry.mimeType,
          },
          body: file,
        });
        const j = await resp.json().catch(() => ({}));
        if (!resp.ok || !j?.attachment) {
          throw new Error(j?.detail || j?.error || `上传失败（HTTP ${resp.status}）`);
        }
        entry.status = 'ready';
        entry.attachment = j.attachment;
      } catch (err) {
        entry.status = 'error';
        entry.error = err?.message || '上传失败';
        showSessionNotice(targetKey, entry.error, 'error');
      } finally {
        if (activeKey === targetKey && !isHidden && !disposed) renderComposer();
      }
    }
  }

  async function submitComposer({ retrySubmission = null } = {}) {
    if (readOnly || disposed) return;
    const sess = currentSess();
    if (!sess) return;
    const targetKey = sess.key;
    const targetEnv = sess.envId;
    const targetTid = sess.bareId;
    const targetDraft = getDraft(targetKey, targetEnv, targetTid);
    if (targetDraft.submitting) return;

    if (!sess.detailLoaded) {
      showSessionNotice(targetKey, '正在读取会话最新状态，核对确认后再发送', 'error');
      return;
    }

    if (!retrySubmission && targetDraft.composerMode === 'answer' && targetDraft.answerBound) {
      reconcileDraftBinding(sess, targetDraft);
      if (targetDraft.answerDrift) {
        showSessionNotice(targetKey, targetDraft.answerDrift.reason || '原提问已更新或失效，确认新目标前不可发送', 'error');
        renderComposer();
        return;
      }
      const ansText = targetDraft.answerText.trim();
      if (!ansText) { textareaEl?.focus(); return; }
      const req = sess.pendingRequests.find(
        (r) => r.request_id === targetDraft.answerBound.request_id
          && String(r.request_version || '') === String(targetDraft.answerBound.request_version || ''),
      );
      if (!req) {
        reconcileDraftBinding(sess, targetDraft);
        showSessionNotice(targetKey, '当前提问版本已变化或失效，未发送，请先核对', 'error');
        renderComposer();
        return;
      }
      await submitDecision(sess, req, { answers: { [targetDraft.answerBound.question_id]: ansText } }, { customDraftText: ansText });
      return;
    }

    const status = String(sess.meta?.status || 'idle').toLowerCase();
    const isWaiting = sess.pendingRequests?.length > 0 || status === 'waiting';
    if (!retrySubmission && isWaiting) {
      showSessionNotice(targetKey, '当前会话正在等你答复上方问题，补充草稿已保留', 'error');
      return;
    }

    const isRetry = Boolean(retrySubmission);
    if (!isRetry) {
      reconcileDraftBinding(sess, targetDraft);
      const curTarget = describeCurrentNormalTarget(sess, targetDraft);
      if (targetDraft.targetDrift || (hasNormalDraftContent(targetDraft) && targetDraft.boundTarget && targetDraft.boundTarget.sig !== curTarget.sig)) {
        showSessionNotice(targetKey, '原绑定目标已变化，请先明确确认新目标或清空改写后再发送', 'error');
        renderComposer();
        return;
      }
    }

    const rawText = isRetry ? retrySubmission.text : targetDraft.text;
    const text = String(rawText || '').trim();
    const readyAttItems = isRetry
      ? []
      : targetDraft.attachments.filter((a) => a.status === 'ready' && a.attachment);
    const readyAtts = isRetry
      ? (retrySubmission.attachments || [])
      : readyAttItems.map((a) => a.attachment);
    const boundAttLocalIds = new Set(
      isRetry ? (retrySubmission.attLocalIds || []) : readyAttItems.map((a) => a.localId),
    );
    if (!isRetry && targetDraft.attachments.some((a) => a.status === 'uploading')) {
      showSessionNotice(targetKey, '附件仍在上传，请稍等片刻');
      return;
    }
    if (!text && !readyAtts.length) {
      textareaEl?.focus();
      return;
    }

    const isLive = isRunningStatus(status);
    const curActiveRunId = String(sess.meta?.active_run_id || '');
    if (isRetry) {
      // 重试明确失败的原请求时，仍须核对目标未失效，绝不向已切换的轮次盲投
      if (retrySubmission.intent === 'steer' && (!isLive || curActiveRunId !== retrySubmission.activeRunId)) {
        showSessionNotice(targetKey, '原轮次已变化或结束，请恢复草稿并确认新目标后发送', 'error');
        return;
      }
      if (isWaiting) {
        showSessionNotice(targetKey, '当前会话正在等你答复上方问题，未发送', 'error');
        return;
      }
    }

    const boundIntent = isRetry ? retrySubmission.intent : (isLive ? targetDraft.runningIntent : 'auto');
    const boundRunId = isRetry ? String(retrySubmission.activeRunId || '') : curActiveRunId;
    if (boundIntent === 'steer' && !boundRunId) {
      showSessionNotice(targetKey, '缺少当前运行轮次编号，不可隐式发送插话，请等待状态同步', 'error');
      return;
    }
    const boundEditVer = targetDraft.editVersion;
    const boundTargetSnap = isRetry ? retrySubmission.boundTarget : (targetDraft.boundTarget ? { ...targetDraft.boundTarget } : describeCurrentNormalTarget(sess, targetDraft));
    const clientMsgId = (typeof crypto !== 'undefined' && crypto.randomUUID)
      ? crypto.randomUUID()
      : `msg-${Date.now()}-${Math.random().toString(36).slice(2, 9)}`;

    const payload = {
      message: text,
      mode: boundIntent,
      environment_id: targetEnv,
      client_msg_id: clientMsgId,
      ...(boundIntent === 'steer' ? { active_run_id: boundRunId } : {}),
      ...(readyAtts.length ? { attachments: readyAtts } : {}),
    };

    targetDraft.submitting = true;
    if (activeKey === targetKey && !isHidden && !disposed) renderComposer();
    try {
      await post(`/api/t3/threads/${encodeURIComponent(targetTid)}/send`, payload);
      if (boundAttLocalIds.size) {
        targetDraft.attachments = targetDraft.attachments.filter((a) => !boundAttLocalIds.has(a.localId));
      }
      if (isRetry) {
        targetDraft.failedSubmission = null;
        if (targetDraft.text.trim() === retrySubmission.text) {
          targetDraft.text = '';
          targetDraft.editVersion += 1;
        }
        if (!hasNormalDraftContent(targetDraft)) {
          targetDraft.boundTarget = null;
          targetDraft.targetDrift = null;
        } else {
          targetDraft.boundTarget = describeCurrentNormalTarget(sess, targetDraft);
          targetDraft.targetDrift = null;
        }
      } else {
        // 晚到响应绝不抹掉用户在发送期间新输入的内容与新上传的附件
        if (targetDraft.editVersion === boundEditVer && targetDraft.text.trim() === text) {
          targetDraft.text = '';
        }
        if (targetDraft.failedSubmission
            && (targetDraft.failedSubmission.clientMsgId === clientMsgId
                || targetDraft.failedSubmission.text === text)) {
          targetDraft.failedSubmission = null;
        }
        if (!hasNormalDraftContent(targetDraft)) {
          targetDraft.boundTarget = null;
          targetDraft.targetDrift = null;
        } else {
          targetDraft.boundTarget = describeCurrentNormalTarget(sess, targetDraft);
          targetDraft.targetDrift = null;
        }
      }
      showSessionNotice(targetKey, boundIntent === 'steer' ? '已立即插话到当前轮' : (boundIntent === 'queue' ? '已加入排队' : '已发送'));
      onRefresh?.();
      if (!disposed && activeKey === targetKey && !isHidden) {
        sess.autoFollow = true;
        void loadInitialDetail(sess, { force: true });
      }
    } catch (err) {
      const errStatus = Number(err?.status || 0);
      const rejected = err?.accepted === false || errStatus === 400 || errStatus === 404 || errStatus === 409 || errStatus === 422;
      const uncertain = !rejected || err?.code === 'uncertain_delivery';
      const hint = uncertain
        ? (err?.message || '送达结果未确认，请先核对上方记录，勿盲目重发')
        : (err?.message || '未能发送，原草稿和意图已保留');
      // 严禁改投：保留原稿与原操作意图，区分不确定送达与明确拒绝
      if (!isRetry) {
        targetDraft.failedSubmission = {
          text,
          attachments: readyAtts,
          attItems: readyAttItems,
          attLocalIds: [...boundAttLocalIds],
          intent: boundIntent,
          activeRunId: boundRunId,
          boundTarget: boundTargetSnap,
          error: hint,
          status: errStatus,
          uncertain,
          clientMsgId,
        };
      } else {
        targetDraft.failedSubmission = { ...retrySubmission, error: hint, status: errStatus, uncertain };
      }
      showSessionNotice(targetKey, hint, 'error');
      if ((errStatus === 409 || uncertain) && !disposed && activeKey === targetKey && !isHidden) {
        void loadInitialDetail(sess, { force: true });
      }
    } finally {
      targetDraft.submitting = false;
      if (activeKey === targetKey && !isHidden && !disposed) renderComposer();
    }
  }

  async function confirmAndInterrupt(sess, boundRunId) {
    if (readOnly || !sess || disposed) return;
    const targetKey = sess.key;
    stopConfirmTarget = null;
    renderPopover();
    if (!boundRunId) {
      showSessionNotice(targetKey, '缺少原运行轮次编号，不可隐式停止，已取消操作', 'error');
      return;
    }
    const curRunId = String(sess.meta?.active_run_id || '');
    const curStatus = String(sess.meta?.status || '').toLowerCase();
    if (!isRunningStatus(curStatus) || curRunId !== boundRunId) {
      showSessionNotice(targetKey, '原运行轮次已结束或已切换，停止请求已取消，未影响新轮次', 'error');
      return;
    }
    try {
      await post(`/api/t3/threads/${encodeURIComponent(sess.bareId)}/interrupt`, {
        environment_id: sess.envId,
        active_run_id: boundRunId,
      });
      showSessionNotice(targetKey, '已向原运行轮次发出停止请求');
      onRefresh?.();
      if (!disposed && activeKey === targetKey && !isHidden) {
        void loadInitialDetail(sess, { force: true });
      }
    } catch (err) {
      showSessionNotice(targetKey, err?.message || '停止操作未成功', 'error');
      if (err?.status === 409 && !disposed && activeKey === targetKey && !isHidden) {
        void loadInitialDetail(sess, { force: true });
      }
    }
  }

  async function loadCapabilities(envId) {
    if (!envId || disposed) return;
    const cached = capabilitiesCache.get(envId);
    if (cached && cached.loading) return;
    capabilitiesCache.set(envId, { at: Date.now(), providers: cached?.providers || [], loading: true, error: '' });
    renderPopover();
    try {
      const res = await api(`/api/t3/capabilities?env=${encodeURIComponent(envId)}`);
      if (disposed) return;
      capabilitiesCache.set(envId, {
        at: Date.now(),
        providers: Array.isArray(res?.providers) ? res.providers : [],
        loading: false,
        error: '',
      });
    } catch (err) {
      if (disposed) return;
      capabilitiesCache.set(envId, {
        at: Date.now(),
        providers: [],
        loading: false,
        error: err?.message || '读取可用模型列表失败',
      });
    } finally {
      if (!disposed) renderPopover();
    }
  }

  async function applyModelSelection(sess, provider, model, options) {
    if (readOnly || !sess || disposed) return;
    const targetKey = sess.key;
    try {
      await post(`/api/t3/threads/${encodeURIComponent(sess.bareId)}/configure`, {
        environment_id: sess.envId,
        provider,
        model,
        ...(options && Object.keys(options).length ? { model_options: options } : {}),
      });
      if (sess.meta) {
        sess.meta.provider = provider;
        sess.meta.model = model;
        if (options) sess.meta.model_options = { ...options };
      }
      modelPopoverOpen = false;
      showSessionNotice(targetKey, `已切换模型为 ${model}`);
      renderPopover();
      renderComposer();
      onRefresh?.();
      if (!disposed && activeKey === targetKey && !isHidden) {
        void loadInitialDetail(sess, { force: true });
      }
    } catch (err) {
      showSessionNotice(targetKey, err?.message || '切换模型未成功', 'error');
    }
  }

  function renderPopover() {
    if (readOnly || !popoverHost) return;
    const sess = currentSess();
    if (!sess || (!stopConfirmTarget && !modelPopoverOpen)) {
      popoverHost.replaceChildren();
      return;
    }
    if (stopConfirmTarget) {
      const boundRunId = stopConfirmTarget.runId;
      const curStatus = String(sess.meta?.status || '').toLowerCase();
      const curRunId = String(sess.meta?.active_run_id || '');
      const sameAliveRun = stopConfirmTarget.key === sess.key
        && Boolean(boundRunId)
        && isRunningStatus(curStatus)
        && curRunId === boundRunId;
      popoverHost.replaceChildren(
        h('div', { class: 'wk-s-popover wk-s-confirm-pop', role: 'dialog', 'aria-label': '确认停止当前轮次' },
          h('span', { class: 'wk-s-flex1' }, sameAliveRun
            ? `确定停止当前正在运行的这一轮（${boundRunId}）吗？`
            : `原轮次（${boundRunId || '未知'}）已结束或已切换，停止确认已失效，未操作新轮次。`),
          h('button', {
            type: 'button',
            class: 'wk-s-btn',
            onclick: () => { stopConfirmTarget = null; renderPopover(); },
          }, sameAliveRun ? '取消' : '关闭'),
          sameAliveRun ? h('button', {
            type: 'button',
            class: 'wk-s-btn wk-s-btn-danger',
            onclick: () => void confirmAndInterrupt(sess, boundRunId),
          }, '确认停止') : null));
      return;
    }

    const cap = capabilitiesCache.get(sess.envId);
    const curProv = String(sess.meta?.provider || sess.threadMeta?.provider || '');
    const curModel = String(sess.meta?.model || sess.threadMeta?.model || '');
    const curOpts = sess.meta?.model_options && typeof sess.meta.model_options === 'object' ? sess.meta.model_options : {};
    if (!activePopoverSelection) {
      activePopoverSelection = { provider: curProv, model: curModel, options: { ...curOpts } };
    }

    const body = [];
    if (!cap || cap.loading) {
      body.push(h('p', { class: 'wk-s-muted' }, '正在读取可用模型…'));
    } else if (cap.error) {
      body.push(h('p', { class: 'wk-s-deltext' }, cap.error),
        h('button', { type: 'button', class: 'wk-s-btn', onclick: () => void loadCapabilities(sess.envId) }, '重试'));
    } else if (!cap.providers.length) {
      body.push(h('p', { class: 'wk-s-muted' }, '当前设备暂无可选模型。'));
    } else {
      for (const prov of cap.providers) {
        body.push(h('div', { class: 'wk-s-pop-group' },
          h('div', { class: 'wk-s-pop-gtitle' }, prov.label || prov.id),
          ...prov.models.map((m) => {
            const selected = activePopoverSelection.provider === prov.id && activePopoverSelection.model === m.id;
            return h('button', {
              type: 'button',
              class: `wk-s-pop-item${selected ? ' wk-s-is-chosen' : ''}`,
              onclick: () => {
                if (!m.options?.length) {
                  void applyModelSelection(sess, prov.id, m.id, {});
                } else {
                  const nextOpts = {};
                  for (const o of m.options) {
                    nextOpts[o.id] = activePopoverSelection.options?.[o.id] && o.values.includes(activePopoverSelection.options[o.id])
                      ? activePopoverSelection.options[o.id]
                      : o.default;
                  }
                  activePopoverSelection = { provider: prov.id, model: m.id, options: nextOpts };
                  void applyModelSelection(sess, prov.id, m.id, nextOpts);
                }
              },
            }, h('span', { class: 'wk-s-ell wk-s-flex1' }, m.label || m.id),
            selected ? ico('check') : null);
          })));
      }
      // 展示当前选中模型的思考档位等 options
      const matchedProv = cap.providers.find((p) => p.id === activePopoverSelection.provider);
      const matchedModel = matchedProv?.models?.find((m) => m.id === activePopoverSelection.model);
      if (matchedModel?.options?.length) {
        for (const opt of matchedModel.options) {
          body.push(h('div', { class: 'wk-s-pop-opts' },
            h('span', { class: 'wk-s-muted' }, opt.label || opt.id),
            h('div', { class: 'wk-s-opt-pills' },
              ...opt.values.map((val) => {
                const active = (activePopoverSelection.options?.[opt.id] || opt.default) === val;
                return h('button', {
                  type: 'button',
                  class: `wk-s-opt-pill${active ? ' wk-s-is-chosen' : ''}`,
                  onclick: () => {
                    activePopoverSelection.options = { ...(activePopoverSelection.options || {}), [opt.id]: val };
                    void applyModelSelection(sess, matchedProv.id, matchedModel.id, activePopoverSelection.options);
                  },
                }, val);
              }))));
        }
      }
    }

    popoverHost.replaceChildren(
      h('div', { class: 'wk-s-popover wk-s-model-pop', role: 'dialog', 'aria-label': '选择模型与档位' },
        h('div', { class: 'wk-s-pop-head' },
          h('strong', {}, '模型与档位'),
          h('button', {
            type: 'button',
            class: 'wk-s-ib',
            'aria-label': '关闭模型选择',
            onclick: () => { modelPopoverOpen = false; renderPopover(); },
          }, ico('x'))),
        h('div', { class: 'wk-s-pop-body' }, ...body)));
  }

  function renderComposer(forceFocus = false) {
    if (readOnly || !composeHost) return;
    ensureComposerShell();
    const sess = currentSess();
    if (!sess) {
      composeHost.hidden = true;
      return;
    }
    composeHost.hidden = false;
    const d = getDraft(sess.key, sess.envId, sess.bareId);
    reconcileDraftBinding(sess, d);
    const status = String(sess.meta?.status || (sess.detailLoaded ? 'idle' : sess.threadMeta?.status) || '').toLowerCase();
    const isLive = isRunningStatus(status);
    const activeRunId = String(sess.meta?.active_run_id || '');
    const isWaiting = sess.pendingRequests?.length > 0 || status === 'waiting';
    const isAnswer = d.composerMode === 'answer' && Boolean(d.answerBound);
    const curTarget = describeCurrentNormalTarget(sess, d);
    const hasNormalDrift = !isAnswer && (
      Boolean(d.targetDrift)
      || (hasNormalDraftContent(d) && Boolean(d.boundTarget) && d.boundTarget.sig !== curTarget.sig)
    );

    // 1) Chips 区：答复提示条 / 目标变动确认条 / 失败保留原稿恢复条 / 附件列表
    const chips = [];
    if (isAnswer) {
      chips.push(h('div', { class: 'wk-s-info-chip wk-s-is-answer' },
        ico('text-quote'),
        h('span', { class: 'wk-s-ell wk-s-flex1', title: d.answerBound.prompt }, `正在答复：${d.answerBound.prompt}`),
        h('button', {
          type: 'button',
          class: 'wk-s-ib',
          'aria-label': '取消自定义答复',
          onclick: () => {
            if (d.answerDrift && d.answerText.trim()) {
              d.failedAnswer = {
                text: d.answerText,
                requestId: d.answerBound?.request_id || '',
                requestVersion: String(d.answerBound?.request_version || ''),
                questionId: d.answerBound?.question_id || '',
                error: d.answerDrift.reason || '原提问已变化，草稿保留于此',
                uncertain: false,
              };
              d.answerText = '';
            }
            d.composerMode = 'normal';
            d.answerBound = null;
            d.answerDrift = null;
            renderComposer(true);
          },
        }, ico('x'))));
      if (d.answerDrift) {
        const ad = d.answerDrift;
        const canRebindNew = Boolean(
          ad.updatedReq
          && !ad.updatedReq.is_approval
          && Array.isArray(ad.updatedReq.questions)
          && ad.updatedReq.questions.length === 1
          && !ad.updatedReq.questions[0].multi_select
          && !ad.updatedReq.questions[0].requires_full_form
          && ad.updatedReq.questions[0].allow_custom_answer !== false,
        );
        chips.push(h('div', { class: 'wk-s-fail-chip wk-s-is-warn', role: 'status' },
          h('span', { class: 'wk-s-chip-msg', title: ad.reason }, ad.reason),
          canRebindNew ? h('button', {
            type: 'button',
            class: 'wk-s-link-btn',
            onclick: () => {
              const q0 = ad.updatedReq.questions[0];
              d.answerBound = {
                request_id: ad.updatedReq.request_id,
                request_version: String(ad.updatedReq.request_version || ''),
                question_id: q0.id,
                prompt: q0.question || ad.updatedReq.prompt || '当前提问',
              };
              d.answerDrift = null;
              showSessionNotice(sess.key, '已确认改答当前新版提问，核对后可发送');
              renderComposer(true);
            },
          }, '确认改答新版') : null,
          h('button', {
            type: 'button',
            class: 'wk-s-link-btn',
            onclick: () => {
              d.answerText = '';
              d.answerVersion += 1;
              d.answerDrift = null;
              if (!ad.updatedReq) {
                d.composerMode = 'normal';
                d.answerBound = null;
              }
              renderComposer(true);
            },
          }, '清空另写')));
      }
    }
    if (hasNormalDrift) {
      const driftInfo = d.targetDrift || {
        fromTarget: d.boundTarget,
        curTarget,
        reason: formatTargetDriftReason(d.boundTarget, curTarget),
      };
      const canConfirmTarget = curTarget.kind !== 'unhydrated' && curTarget.kind !== 'waiting';
      const confirmLabel = curTarget.kind === 'running'
        ? (curTarget.mode === 'steer' ? '确认切到当前轮插话' : '确认切到当前轮排队')
        : '确认改为发送新消息';
      chips.push(h('div', { class: 'wk-s-fail-chip wk-s-is-warn wk-s-drift-chip', role: 'status' },
        h('span', { class: 'wk-s-chip-msg', title: driftInfo.reason }, driftInfo.reason),
        canConfirmTarget ? h('button', {
          type: 'button',
          class: 'wk-s-link-btn',
          onclick: () => {
            d.boundTarget = describeCurrentNormalTarget(sess, d);
            d.targetDrift = null;
            showSessionNotice(sess.key, '已重新确认发送目标，核对后可发送');
            renderComposer(true);
          },
        }, confirmLabel) : null,
        h('button', {
          type: 'button',
          class: 'wk-s-link-btn',
          onclick: () => {
            d.text = '';
            d.attachments = [];
            d.editVersion += 1;
            d.boundTarget = null;
            d.targetDrift = null;
            renderComposer(true);
          },
        }, '清空草稿')));
    } else if (!isAnswer && hasNormalDraftContent(d) && !sess.detailLoaded) {
      chips.push(h('div', { class: 'wk-s-fail-chip wk-s-is-warn', role: 'status' },
        h('span', { class: 'wk-s-chip-msg' }, '会话状态尚在初读中，核对确认完成前不会发送')));
    }
    if (d.failedAnswer) {
      const fa = d.failedAnswer;
      const prefix = fa.uncertain ? '答复送达未确认' : '答复未送达';
      chips.push(h('div', { class: 'wk-s-fail-chip', role: 'status' },
        h('span', { class: 'wk-s-chip-msg', title: fa.error }, `${prefix}：${fa.error}`),
        fa.uncertain ? h('button', {
          type: 'button',
          class: 'wk-s-link-btn',
          onclick: () => void loadInitialDetail(sess, { force: true }),
        }, '刷新核对') : null,
        h('button', {
          type: 'button',
          class: 'wk-s-link-btn',
          onclick: () => {
            const req = sess.pendingRequests.find(
              (r) => r.request_id === fa.requestId
                && String(r.request_version || '') === String(fa.requestVersion || ''),
            );
            if (req) {
              d.composerMode = 'answer';
              d.answerText = fa.text;
              d.answerVersion += 1;
              d.answerDrift = null;
              d.answerBound = {
                request_id: req.request_id,
                request_version: String(req.request_version || ''),
                question_id: req.questions?.[0]?.id || fa.questionId,
                prompt: req.questions?.[0]?.question || req.prompt || '当前提问',
              };
            } else {
              d.text = d.text ? `${d.text}\n${fa.text}` : fa.text;
              d.editVersion += 1;
              syncDraftBindingOnEdit(sess, d);
            }
            d.failedAnswer = null;
            renderComposer(true);
          },
        }, '取回草稿'),
        h('button', {
          type: 'button',
          class: 'wk-s-ib',
          'aria-label': '关闭失败提示',
          onclick: () => { d.failedAnswer = null; renderComposer(); },
        }, ico('x'))));
    }
    if (d.failedSubmission) {
      const fs = d.failedSubmission;
      const intentWord = fs.intent === 'steer' ? '立即插话' : (fs.intent === 'queue' ? '排队' : '发送');
      const differsFromCurrent = d.text.trim() !== fs.text;
      const sameRetryTargetStillValid = !fs.uncertain
        && !hasNormalDrift
        && !(fs.intent === 'steer' && (!isLive || activeRunId !== fs.activeRunId))
        && !isWaiting;
      chips.push(h('div', { class: 'wk-s-fail-chip', role: 'status' },
        h('span', { class: 'wk-s-chip-msg', title: fs.error }, fs.uncertain
          ? `${intentWord}送达未确认：${fs.error}（请先刷新核对，勿盲目重发）`
          : `${intentWord}未成功：${fs.error}`),
        fs.uncertain ? h('button', {
          type: 'button',
          class: 'wk-s-link-btn',
          onclick: () => void loadInitialDetail(sess, { force: true }),
        }, '刷新核对') : null,
        differsFromCurrent ? h('button', {
          type: 'button',
          class: 'wk-s-link-btn',
          onclick: () => {
            d.text = fs.text;
            d.editVersion += 1;
            const existingIds = new Set(d.attachments.map((a) => a.localId));
            for (const item of fs.attItems || []) {
              if (item && !existingIds.has(item.localId)) d.attachments.push(item);
            }
            if (fs.boundTarget) d.boundTarget = { ...fs.boundTarget };
            d.targetDrift = null;
            reconcileDraftBinding(sess, d);
            d.failedSubmission = null;
            renderComposer(true);
          },
        }, '恢复原稿') : (sameRetryTargetStillValid ? h('button', {
          type: 'button',
          class: 'wk-s-link-btn',
          onclick: () => void submitComposer({ retrySubmission: fs }),
        }, '重发原意图') : null),
        h('button', {
          type: 'button',
          class: 'wk-s-ib',
          'aria-label': '关闭失败提示',
          onclick: () => { d.failedSubmission = null; renderComposer(); },
        }, ico('x'))));
    }
    if (!isAnswer && d.attachments.length) {
      chips.push(h('div', { class: 'wk-s-att-chips' },
        ...d.attachments.map((att) => h('span', { class: `wk-s-att-chip wk-s-is-${att.status}` },
          ico('paperclip'),
          h('span', { class: 'wk-s-ell' }, att.name),
          att.status === 'uploading' ? h('small', {}, '上传中…') : (att.status === 'error' ? h('small', { class: 'wk-s-deltext' }, '失败') : null),
          h('button', {
            type: 'button',
            class: 'wk-s-att-rm',
            'aria-label': `移除 ${att.name}`,
            onclick: () => {
              d.attachments = d.attachments.filter((x) => x.localId !== att.localId);
              syncDraftBindingOnEdit(sess, d);
              renderComposer();
            },
          }, ico('x'))))));
    }
    setChildren(chipsHost, ...chips);

    // 2) 同步 <textarea>（同一会话且值相同绝不覆盖，保护光标和 IME 组字）
    const targetValue = isAnswer ? d.answerText : d.text;
    if (textareaEl.dataset.boundKey !== sess.key || textareaEl.dataset.boundMode !== d.composerMode || textareaEl.value !== targetValue) {
      textareaEl.dataset.boundKey = sess.key;
      textareaEl.dataset.boundMode = d.composerMode;
      textareaEl.value = targetValue;
      textareaEl.style.height = '';
      textareaEl.style.height = `${Math.min(126, Math.max(42, textareaEl.scrollHeight || 42))}px`;
    }
    textareaEl.disabled = false;
    textareaEl.placeholder = isAnswer
      ? '写下你的回答…'
      : isWaiting
        ? '可先写草稿，答复请点上方…'
        : isLive
          ? (d.runningIntent === 'steer' ? '立即插话到当前这一轮…' : '排到下一轮发送…')
          : '继续这条会话…';
    textareaEl.setAttribute('aria-label', isAnswer ? '回答当前提问' : '给工坊会话发消息');

    // 3) 工具栏按钮
    const rawModel = sess.meta?.model || sess.threadMeta?.model || sess.meta?.provider_label || '模型';
    const compactName = compactModelName(sess, rawModel, capabilitiesCache);
    const optVals = Object.values(sess.meta?.model_options || {}).filter(Boolean);
    const fullModelTitle = optVals.length ? `${rawModel} · ${optVals.join(' ')}` : rawModel;
    const modelLabel = optVals.length ? `${compactName} · ${optVals.join(' ')}` : compactName;

    const intentSeg = isLive && !isAnswer ? h('div', { class: 'wk-s-intent-seg', role: 'group', 'aria-label': '发送方式' },
      h('button', {
        type: 'button',
        class: `wk-s-intent-btn${d.runningIntent === 'steer' ? ' wk-s-is-active' : ''}`,
        'aria-pressed': String(d.runningIntent === 'steer'),
        onclick: () => {
          d.runningIntent = 'steer';
          if (d.boundTarget && !d.targetDrift && d.boundTarget.kind === 'running' && d.boundTarget.runId === activeRunId) {
            d.boundTarget = describeCurrentNormalTarget(sess, d);
          }
          renderComposer();
        },
      }, '立即插话'),
      h('button', {
        type: 'button',
        class: `wk-s-intent-btn${d.runningIntent === 'queue' ? ' wk-s-is-active' : ''}`,
        'aria-pressed': String(d.runningIntent === 'queue'),
        onclick: () => {
          d.runningIntent = 'queue';
          if (d.boundTarget && !d.targetDrift && d.boundTarget.kind === 'running' && d.boundTarget.runId === activeRunId) {
            d.boundTarget = describeCurrentNormalTarget(sess, d);
          }
          renderComposer();
        },
      }, '排队')) : null;

    const canRequestStop = sess.detailLoaded && Boolean(activeRunId);
    const stopBtn = isLive ? h('button', {
      type: 'button',
      class: 'wk-s-quick wk-s-stop-btn',
      disabled: !canRequestStop,
      title: canRequestStop ? `停止当前这一轮 (${activeRunId})` : '正在等待当前轮次编号同步，暂时无法停止',
      onclick: () => {
        if (!sess.detailLoaded || !activeRunId) {
          showSessionNotice(sess.key, '缺少当前运行轮次编号，不可隐式停止，请等待状态同步', 'error');
          return;
        }
        modelPopoverOpen = false;
        const alreadySame = stopConfirmTarget && stopConfirmTarget.key === sess.key && stopConfirmTarget.runId === activeRunId;
        stopConfirmTarget = alreadySame ? null : { key: sess.key, runId: activeRunId };
        renderPopover();
      },
    }, ico('stop'), h('span', {}, '停止')) : null;

    const sendLabel = isAnswer
      ? '提交回答'
      : isLive
        ? (d.runningIntent === 'steer' ? '立即插话' : '加入排队')
        : '发送';

    setChildren(
      actionsHost,
      !isAnswer ? h('button', {
        type: 'button',
        class: 'wk-s-ib wk-s-attach-btn',
        title: '添加图片或文件附件',
        'aria-label': '添加附件',
        onclick: () => fileInputEl?.click(),
      }, ico('plus')) : null,
      onQuote ? h('button', {
        type: 'button',
        class: 'wk-s-quick wk-s-ask-xia',
        title: '带着当前会话或选中内容问小夏',
        onmousedown: (e) => e.preventDefault(),
        onclick: () => onQuote({ envId: sess.envId, threadId: sess.bareId, text: readSelectedTextInLog() }),
      }, sunGlyph(), h('span', { class: 'wk-s-ask-label' }, '问小夏')) : null,
      intentSeg,
      stopBtn,
      h('span', { class: 'wk-s-flex1' }),
      h('button', {
        type: 'button',
        class: 'wk-s-quick wk-s-model-btn',
        title: `当前模型：${fullModelTitle}`,
        'aria-expanded': String(modelPopoverOpen),
        onclick: () => {
          stopConfirmTarget = null;
          modelPopoverOpen = !modelPopoverOpen;
          if (modelPopoverOpen) {
            activePopoverSelection = null;
            void loadCapabilities(sess.envId);
          } else {
            renderPopover();
          }
        },
      }, h('span', { class: 'wk-s-ell' }, modelLabel), ico('chevron-down')),
      h('button', {
        type: 'button',
        class: 'wk-s-send',
        title: sendLabel,
        'aria-label': sendLabel,
        onclick: () => void submitComposer(),
      }, ico('arrow-up')),
    );
    syncSendButtonState();

    // 4) 底部状态栏（设备 / 项目 / 分支 / 原版入口）
    const meta = sess.meta || sess.threadMeta || {};
    const branch = meta.branch || '';
    const project = meta.project || '';
    setChildren(
      statusbarHost,
      ico('laptop'),
      h('span', { class: 'wk-s-host-label' }, sess.envLabel || sess.envId || '设备'),
      project ? folderGlyph() : null,
      project ? h('span', { class: 'wk-s-proj-label' }, project) : null,
      branch ? ico('git-branch') : null,
      branch ? h('span', { class: 'wk-s-ell wk-s-flex1', title: branch }, branch) : h('span', { class: 'wk-s-flex1' }),
      onNative && sess.envId !== 'kettu-studio' ? h('button', {
        type: 'button',
        class: 'wk-s-native-btn',
        title: '在原版 T3 中打开同一条会话',
        onclick: () => onNative({ envId: sess.envId, threadId: sess.bareId }),
      }, '原版') : null,
    );

    if (forceFocus && textareaEl) {
      textareaEl.focus({ preventScroll: true });
      textareaEl.setSelectionRange(textareaEl.value.length, textareaEl.value.length);
    }
  }

  // ---- 滚动、防抢、选区与自动分页监听 ----
  const pauseFollowByUser = () => {
    const sess = currentSess();
    if (!sess) return;
    scrollingToBottom = false;
    if (!isNearBottom(historyEl) || hasSelectionInLog()) {
      sess.autoFollow = false;
      updateFloatingPill(sess);
    }
  };

  historyEl.addEventListener('wheel', (e) => {
    if (e.deltaY < 0) pauseFollowByUser();
  }, { passive: true });
  historyEl.addEventListener('touchstart', () => {
    scrollingToBottom = false;
  }, { passive: true });
  historyEl.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    scrollingToBottom = false;
    const sess = currentSess();
    if (sess && e.target === historyEl) {
      // 点击滚动条区域立即暂停跟随
      sess.autoFollow = false;
      updateFloatingPill(sess);
    }
  });
  historyEl.addEventListener('scroll', () => {
    const sess = currentSess();
    if (!sess || disposed || isHidden) return;
    const curTop = historyEl.scrollTop;
    const distFromBottom = Math.max(0, historyEl.scrollHeight - historyEl.clientHeight - curTop);
    if (!scrollingToBottom) {
      if (isNearBottom(historyEl) && !hasSelectionInLog()) {
        sess.autoFollow = true;
        sess.hasUnread = false;
      } else if (distFromBottom > SCROLL_BOTTOM_EPSILON_PX) {
        // 只有用户真实往上滚（scrollTop 减小）才暂停跟随；内容异步增高或容器缩窄导致的滞后继续贴底
        if (curTop < lastKnownScrollTop - 2) {
          sess.autoFollow = false;
        } else if (sess.autoFollow && !hasSelectionInLog()) {
          scrollToBottomImmediate();
          return;
        }
      }
    } else if (isNearBottom(historyEl)) {
      scrollingToBottom = false;
    }
    lastKnownScrollTop = historyEl.scrollTop;
    updateFloatingPill(sess);
    if (historyEl.scrollTop <= SCROLL_TOP_TRIGGER_PX && sess.hasMore && !sess.loadingMore && !sess.olderError) {
      void loadOlderPage(sess);
    }
  }, { passive: true });

  const onMediaLoadCapture = () => {
    if (disposed || isHidden) return;
    const sess = currentSess();
    if (!sess) return;
    if (historyEl.scrollTop < lastKnownScrollTop - 2 && !isNearBottom(historyEl)) {
      sess.autoFollow = false;
      lastKnownScrollTop = historyEl.scrollTop;
      updateFloatingPill(sess);
      return;
    }
    if (sess.autoFollow && !hasSelectionInLog()) {
      scrollToBottomImmediate();
    }
  };
  historyEl.addEventListener('load', onMediaLoadCapture, true);

  let layoutObserver = null;
  if (typeof ResizeObserver === 'function') {
    layoutObserver = new ResizeObserver(() => {
      if (disposed || isHidden) return;
      const sess = currentSess();
      if (!sess) return;
      if (historyEl.scrollTop < lastKnownScrollTop - 2 && !isNearBottom(historyEl)) {
        sess.autoFollow = false;
        lastKnownScrollTop = historyEl.scrollTop;
        updateFloatingPill(sess);
        return;
      }
      if (sess.autoFollow && !hasSelectionInLog()) {
        scrollToBottomImmediate();
      } else {
        updateFloatingPill(sess);
      }
    });
    layoutObserver.observe(historyEl);
    layoutObserver.observe(logEl);
  }

  const onSelectionChange = () => {
    if (disposed || isHidden) return;
    const sess = currentSess();
    if (!sess) return;
    if (hasSelectionInLog()) {
      if (sess.autoFollow) {
        sess.autoFollow = false;
        updateFloatingPill(sess);
      }
    } else {
      flushDeferredUpdates();
    }
  };
  document.addEventListener('selectionchange', onSelectionChange);

  const onOutsidePointerDown = (e) => {
    if (disposed || (!modelPopoverOpen && !stopConfirmTarget)) return;
    if (popoverHost && !popoverHost.contains(e.target) && !actionsHost?.contains(e.target)) {
      modelPopoverOpen = false;
      stopConfirmTarget = null;
      renderPopover();
    }
  };
  document.addEventListener('pointerdown', onOutsidePointerDown);

  const onVisibilityChange = () => {
    if (disposed || isHidden) return;
    const sess = currentSess();
    if (!sess) return;
    if (document.visibilityState === 'visible') {
      if (sess.streamState !== 'live') void startStream(sess);
    }
  };
  document.addEventListener('visibilitychange', onVisibilityChange);

  // ---- 对外公开接口 ----
  function open({ envId = '', threadId = '', thread = null, envLabel = '' } = {}) {
    if (disposed) return;
    const eid = String(envId || '').trim();
    const bare = bareThreadId(eid, threadId);
    if (!eid || !bare) {
      stopStream();
      if (readAbort) { readAbort.abort(); readAbort = null; }
      clearNotice();
      activeKey = '';
      isHidden = false;
      domNodes.clear();
      logEl.replaceChildren(h('div', { class: 'wk-s-empty' }, '从左侧选一条会话开始查看。'));
      renderReadonlyFoot(null);
      renderComposer();
      updateFloatingPill(null);
      return;
    }

    const nextKey = `${eid}\0${bare}`;
    const sameActive = nextKey === activeKey;

    if (sameActive && !isHidden) {
      // 同一会话重复 open：绝不重置历史、草稿、滚动位置或重建流
      const sess = getSession(eid, bare, thread, envLabel);
      if (readOnly) renderReadonlyFoot(sess);
      else renderComposer();
      updateStatuslineNode(sess);
      return;
    }

    if (!sameActive) {
      const prev = currentSess();
      if (prev) saveCurrentViewAnchor(prev);
      stopStream();
      if (readAbort) { readAbort.abort(); readAbort = null; }
      clearNotice();
      domNodes.clear();
      modelPopoverOpen = false;
      stopConfirmTarget = null;
      renderPopover();
    }

    isHidden = false;
    root.hidden = false;
    activeKey = nextKey;
    const sess = getSession(eid, bare, thread, envLabel);
    readAbort = new AbortController();

    renderSessionView(sess);
    if (sameActive) {
      // 从 hide() 恢复：保留阅读位置与草稿，并静默校验一次最新详情（处理关闭期间会话归档/404或上次加载被中止）
      restoreViewAnchor(sess);
      void loadInitialDetail(sess, { force: true });
      void startStream(sess);
    } else if (sess.messagesOrder.length) {
      // 切回已打开过的会话：先恢复原位置，再静默校验最新
      restoreViewAnchor(sess);
      void loadInitialDetail(sess, { force: true });
      void startStream(sess);
    } else {
      void loadInitialDetail(sess);
      void startStream(sess);
    }
    updateLiveTicker();
  }

  function hide() {
    if (disposed || isHidden) return;
    const sess = currentSess();
    if (sess) saveCurrentViewAnchor(sess);
    isHidden = true;
    clearNotice();
    stopStream();
    if (readAbort) { readAbort.abort(); readAbort = null; }
    clearInterval(liveTickTimer);
    liveTickTimer = 0;
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    isHidden = true;
    stopStream();
    if (readAbort) { readAbort.abort(); readAbort = null; }
    clearInterval(liveTickTimer);
    clearTimeout(noticeTimer);
    clearTimeout(scrollBottomTimer);
    if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(settleRaf);
    layoutObserver?.disconnect();
    layoutObserver = null;
    historyEl.removeEventListener('load', onMediaLoadCapture, true);
    for (const s of sessions.values()) {
      clearTimeout(s.fullTextTimer);
    }
    document.removeEventListener('selectionchange', onSelectionChange);
    document.removeEventListener('pointerdown', onOutsidePointerDown);
    document.removeEventListener('visibilitychange', onVisibilityChange);
    domNodes.clear();
    root.replaceChildren();
  }

  function quoteSelection() {
    if (disposed || isHidden) return false;
    const sess = currentSess();
    if (!sess) return false;
    const text = readSelectedTextInLog();
    if (!text) return false;
    onQuote?.({ envId: sess.envId, threadId: sess.bareId, text });
    return true;
  }

  function focus() {
    if (disposed || isHidden) return;
    if (!readOnly && textareaEl && !composeHost?.hidden) {
      textareaEl.focus({ preventScroll: true });
    } else {
      historyEl.focus({ preventScroll: true });
    }
  }

  function dismissLayer() {
    if (disposed || isHidden) return false;
    if (modelPopoverOpen || stopConfirmTarget) {
      modelPopoverOpen = false;
      stopConfirmTarget = null;
      renderPopover();
      return true;
    }
    const sess = currentSess();
    if (!sess) return false;
    const d = getDraft(sess.key, sess.envId, sess.bareId);
    if (d.composerMode === 'answer') {
      if (d.answerDrift && d.answerText.trim()) {
        d.failedAnswer = {
          text: d.answerText,
          requestId: d.answerBound?.request_id || '',
          requestVersion: String(d.answerBound?.request_version || ''),
          questionId: d.answerBound?.question_id || '',
          error: d.answerDrift.reason || '原提问已变化，草稿保留于此',
          uncertain: false,
        };
        d.answerText = '';
      }
      d.composerMode = 'normal';
      d.answerBound = null;
      d.answerDrift = null;
      renderComposer(true);
      return true;
    }
    return false;
  }

  return { root, open, hide, dispose, quoteSelection, focus, dismissLayer };
}
