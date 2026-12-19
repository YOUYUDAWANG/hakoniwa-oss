// 箱庭 · 工坊三栏工作台（workshop-desk.js）
// 继承 Kettu 桌面/手机交互体验：左侧多机分组/搜索/等我回复/新会话/委托、
// 中间由 workshop-session 驱动对话主区、右侧支持改动(full=1)/委托/产物/只读并排复核与代码行号引用问小夏。
// Lucide icons used under ISC License (https://lucide.dev/license).

import { api as defaultApi, el, post as defaultPost, toast as defaultToast } from '../lib.js';
import { guardDialogImeCancel, isImeProtected } from './overlay-primitives.js';
import { isFixtureMode, normalizeWorkshopItem } from './space-api.js';
import { getResolvedSpaceAppearance } from './space-appearance.js';
import { isBareEscape, isImeEvent, isTypingTarget } from './space-back.js';
import { SPACE_ICON_PATHS } from './space-icons.js';
import { ensureCss, loadWorkshopDrawer } from './space-loader.js';
import { getBinding } from './space-shortcuts.js';
import { openWorkshopArtifacts } from './workshop-artifacts.js';
import { createWorkshopDeskDiff } from './workshop-desk-diff.js';
import { createWorkshopSession } from './workshop-session.js';

const DEFAULT_PROJECTS = ['箱庭', '年轮', '抽卡工坊', '日谷自拼盒'];
const DESK_SKIN_KEY = 'hk.t3.desk-skin';
const DESK_RIGHT_WIDTH_KEY = 'hk.t3.desk-right-width';
const RUNNING_STATUSES = new Set(['running', 'preparing', 'starting', 'queued']);
const COMPACT_QUERY = '(max-width: 830px)';
const MEDIUM_QUERY = '(max-width: 1050px)';

const DESK_ICON_PATHS = {
  'panel-left': '<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M9 3v18"/>',
  'panel-right-open': '<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M15 3v18"/><path d="m10 15-3-3 3-3"/>',
  'panel-right-close': '<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M15 3v18"/><path d="m7 9 3 3-3 3"/>',
  'columns-2': '<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M12 3v18"/>',
  'square-pen': '<path d="M12 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.4 2.6a1 1 0 0 1 3 3l-9 9a2 2 0 0 1-.9.5l-2.9.8a.5.5 0 0 1-.6-.6l.8-2.9a2 2 0 0 1 .5-.9z"/>',
  'panels-top-left': '<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M3 9h18"/><path d="M9 21V9"/>',
  files: '<path d="M20 7h-3a2 2 0 0 1-2-2V2"/><path d="M9 18a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h7l4 4v10a2 2 0 0 1-2 2Z"/><path d="M3 7.6v12.8A1.6 1.6 0 0 0 4.6 22h9.8"/>',
  'file-diff': '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M9 10h6"/><path d="M12 13V7"/><path d="M9 17h6"/>',
  'list-checks': '<path d="m3 17 2 2 4-4"/><path d="m3 7 2 2 4-4"/><path d="M13 6h8"/><path d="M13 12h8"/><path d="M13 18h8"/>',
  'wrap-text': '<line x1="3" x2="21" y1="6" y2="6"/><path d="M3 12h15a3 3 0 1 1 0 6h-4"/><polyline points="16 16 14 18 16 20"/><line x1="3" x2="10" y1="18" y2="18"/>',
  'chevrons-up': '<path d="m17 11-5-5-5 5"/><path d="m17 18-5-5-5 5"/>',
  'chevrons-up-down': '<path d="m7 15 5 5 5-5"/><path d="m7 9 5-5 5 5"/>',
  'circle-dot': '<circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="1"/>',
  'circle-check': '<circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/>',
  'circle-alert': '<circle cx="12" cy="12" r="10"/><line x1="12" x2="12" y1="8" y2="12"/><line x1="12" x2="12.01" y1="16" y2="16"/>',
  'arrow-up-right': SPACE_ICON_PATHS.arrowUpRight,
  'arrow-left': '<path d="m12 19-7-7 7-7"/><path d="M19 12H5"/>',
  'clipboard-check': '<rect width="8" height="4" x="8" y="2" rx="1" ry="1"/><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><path d="m9 14 2 2 4-4"/>',
  'app-window': '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="M10 4v4"/><path d="M2 8h20"/><path d="M6 4v4"/>',
  search: SPACE_ICON_PATHS.search,
  'chevron-right': SPACE_ICON_PATHS.chevronRight,
  'chevron-down': SPACE_ICON_PATHS.chevronDown,
  'chevron-left': SPACE_ICON_PATHS.chevronLeft,
  check: SPACE_ICON_PATHS.check,
  x: SPACE_ICON_PATHS.close,
  sun: SPACE_ICON_PATHS.sun,
  moon: SPACE_ICON_PATHS.moon,
  'rotate-ccw': SPACE_ICON_PATHS.refresh,
  monitor: SPACE_ICON_PATHS.monitor,
  layers: SPACE_ICON_PATHS.layers,
};

function makeSvg(viewBox, cls, inner) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', viewBox);
  svg.setAttribute('class', cls);
  svg.setAttribute('aria-hidden', 'true');
  svg.innerHTML = inner;
  return svg;
}

const icon = (name, cls = '') => makeSvg('0 0 24 24', `wk-icon${cls ? ` ${cls}` : ''}`, DESK_ICON_PATHS[name] || DESK_ICON_PATHS['circle-dot']);

function sunGlyph() {
  const rays = Array.from({ length: 10 }, (_, n) => `<path d="M12 2v3.2" transform="rotate(${36 * n} 12 12)"/>`).join('');
  return makeSvg('0 0 24 24', 'wk-glyph', `<g stroke="#ed893f" stroke-width="2.4" stroke-linecap="round">${rays}</g><circle cx="12" cy="12" r="4.7" fill="#f39b44"/>`);
}

function blueGlyph() {
  return makeSvg('0 0 24 24', 'wk-glyph', '<path fill="#7695f7" d="M3.1 8.4C5 3 8.2 2 13.5 2.4c4.2.3 8.5 3.1 8.5 9.6 0 6.6-3.2 9.5-9.8 9.5C7.3 21.5 2 18.2 2 13.3c0-1.9.5-3.4 1.1-4.9Z"/><path fill="#4962d7" d="M21.6 15.9C20.5 19.5 17.9 22 12 22c-4.3 0-7.6-2-9.6-6.2l8-3 5-5.7z"/><path fill="none" stroke="white" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.9" d="m7.3 8.9 3.4 3.2-3.4 3.3m5.7-.3h4.1"/>');
}

function logoGlyph() {
  return makeSvg('0 0 32 32', 'wk-logo', '<circle cx="19.7" cy="9.4" r="7.8" fill="#f3a73b"/><path fill="currentColor" d="M1.8 23.3c.2-2.8 5.2-9.6 10.7-9.3 5.6.3 10 6 11 9.5z"/><path fill="currentColor" d="M7.5 26.1c2.6-2 8.6-6.6 14.1-6.4 4.7.1 7.4 3.4 8.7 6.4z"/>');
}

function folderGlyph() {
  return makeSvg('0 0 22 17', 'wk-folder', '<path fill="#2593ed" d="M0 2Q0 0 2 0h6l2 2h9q2 0 2 2v9q0 2-2 2H2q-2 0-2-2z"/><rect x="1.3" y="3.3" width="18" height="8" rx="1.2" fill="#bee4ff"/><rect width="21.6" height="11.8" y="4.6" rx="2.1" fill="#55b5fa"/>');
}

function dotsBadge() {
  return el('span', { class: 'wk-dots', 'aria-label': '运行中' }, Array.from({ length: 9 }, (_, i) => {
    const item = el('i');
    item.style.setProperty('--n', String(i));
    return item;
  }));
}

function statusStateOf(thread) {
  const raw = String(thread?.status || 'idle').toLowerCase();
  if (raw === 'waiting') return 'waiting';
  if (RUNNING_STATUSES.has(raw)) return 'running';
  if (raw === 'failed') return 'failed';
  if (raw === 'completed' || thread?.settled) return 'done';
  return 'ready';
}

function statusBadge(thread) {
  const st = statusStateOf(thread);
  if (st === 'waiting') return el('span', { class: 'wk-dot is-wait', title: '等你答复' });
  if (st === 'running') return dotsBadge();
  if (st === 'failed') return el('span', { class: 'wk-dot is-fail', title: '出错了' });
  if (st === 'done') return icon('check', 'wk-muted');
  return icon('circle-dot', 'wk-muted');
}

function stateLabel(thread) {
  const st = statusStateOf(thread);
  if (st === 'waiting') return '等你答复';
  if (st === 'running') return '运行中';
  if (st === 'failed') return '出错了';
  if (st === 'done') return thread?.settled ? '已收尾' : '已完成';
  return '待命';
}

function isDeliveryThread(t) {
  return String(t?.title || '').startsWith('虹夏派活 · ') || Boolean(t?.delivery);
}

function stripDeliveryPrefix(title) {
  return String(title || '').replace(/^虹夏派活 · /, '');
}

function ensureDeskStyles() {
  if (typeof document === 'undefined') return;
  void ensureCss('/static/space/workshop-desk.css');
  void ensureCss('/static/space/workshop-session.css');
}

export function createWorkshopDesk({
  api = defaultApi,
  post = defaultPost,
  toast = defaultToast,
  getReturnSource = null,
  onReturnSource = null,
  onAskNijika = null,
  onSwitchMode = null,
  onPresenceChange = null,
  onRefreshOverview = null,
} = {}) {
  ensureDeskStyles();

  const compactMql = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia(COMPACT_QUERY) : { matches: false, addEventListener: null, removeEventListener: null };
  const mediumMql = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia(MEDIUM_QUERY) : { matches: false, addEventListener: null, removeEventListener: null };

  let snap = null;
  let visible = false;
  let disposed = false;
  let activeEnvId = '';
  let activeThreadId = ''; // bare threadId
  let stayOnOverview = false;
  let ambiguousTarget = null; // { threadId, candidates }
  let tab = 'diff';        // 'diff' | 'task' | 'art' | 'peer'
  let panelOpen = false;
  let drawerOpen = false;
  let hideNavDesktop = false;
  let groupBy = 'project'; // 'project' | 'host'
  let sourceScope = 'auto'; // 'auto' | 'kettu' | 'all'
  let newDraft = null;
  let artSeq = 0;
  let metaSeq = 0;
  let delivSeq = 0;
  let lastDeliveriesSig = '';
  let openDeliverables = [];
  const requestingReviewIds = new Set();

  const collapsedGroups = new Set();
  const scrollTopMap = new Map();
  const manualPeerMap = new Map();
  const knownThreads = new Map();
  const metaErrors = new Map();
  const metaPending = new Set();

  const shadeEl = el('div', { class: 'wk-shade', hidden: true, onclick: () => setDrawer(false) });
  const navEl = el('aside', { class: 'wk-nav', 'aria-label': '工坊会话' });
  const mastEl = el('header', { class: 'wk-mast' });
  const emptyMainEl = el('div', { class: 'wk-empty-state' });
  const mainEl = el('main', { class: 'wk-paper wk-main' });
  const gutterEl = el('div', {
    class: 'wk-gutter',
    role: 'separator',
    tabindex: '0',
    'aria-orientation': 'vertical',
    'aria-label': '调整右栏宽度',
  });
  const tabsEl = el('header', { class: 'wk-tabs' });
  const toolsEl = el('div', { class: 'wk-tools' });
  const detailEl = el('div', { class: 'wk-detail', tabindex: '0' });
  const inspectorEl = el('section', { class: 'wk-paper wk-inspector', 'aria-label': '会话侧栏' },
    tabsEl, toolsEl, detailEl);
  const dialogEl = el('dialog', { class: 'wk-dialog', 'aria-labelledby': 'wk-dialog-title' });
  const root = el('div', { class: 'wk-desk' },
    shadeEl, navEl, mainEl, gutterEl, inspectorEl, dialogEl);

  const imeCancelCleanup = guardDialogImeCancel(dialogEl, () => closeDialog());
  dialogEl.addEventListener('click', (e) => {
    if (e.target !== dialogEl) return;
    const r = dialogEl.getBoundingClientRect();
    if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) closeDialog();
  });

  function closeDialog() {
    if (dialogEl.open) dialogEl.close();
  }

  function readSavedDeskSkin() {
    try {
      const raw = localStorage.getItem(DESK_SKIN_KEY);
      return raw === 'light' || raw === 'dark' ? raw : '';
    } catch {
      return '';
    }
  }

  function saveDeskSkin(skin) {
    try {
      if (skin === 'light' || skin === 'dark') localStorage.setItem(DESK_SKIN_KEY, skin);
      else localStorage.removeItem(DESK_SKIN_KEY);
    } catch { /* ignore */ }
  }

  function hostSpaceSkin() {
    try {
      const spaceRoot = root.closest('.hk-space-root');
      if (spaceRoot) return spaceRoot.hasAttribute('data-light-stage') ? 'light' : 'dark';
      return getResolvedSpaceAppearance() === 'light' ? 'light' : 'dark';
    } catch {
      return 'dark';
    }
  }

  function syncTheme() {
    const eff = hostSpaceSkin();
    root.classList.toggle('is-dark', eff !== 'light');
  }

  function primaryEnvId() {
    return String(snap?.environment?.id || '').trim();
  }

  function threadEnvId(t) {
    return String(t?.environment_id || primaryEnvId() || '').trim();
  }

  function bareId(raw, envHint = '') {
    const s = String(raw || '').trim();
    if (!s) return '';
    if (envHint && s.startsWith(`${envHint}:`)) return s.slice(envHint.length + 1);
    const idx = s.indexOf(':');
    if (idx > 0 && s.slice(0, idx).startsWith('env-')) return s.slice(idx + 1);
    return s;
  }

  function resolveEnvLabel(envId, t = null) {
    if (t?.environment_label) return String(t.environment_label).trim();
    if (!envId) return '';
    if (snap?.environment?.id === envId && snap.environment?.label) return String(snap.environment.label).trim();
    const peer = (Array.isArray(snap?.peers) ? snap.peers : []).find((p) => p?.environment_id === envId);
    if (peer?.label) return String(peer.label).trim();
    return envId.slice(0, 8);
  }

  function allThreads() {
    return Array.isArray(snap?.threads) ? snap.threads : [];
  }

  function multiHostActive() {
    const hosts = new Set(allThreads().map((t) => threadEnvId(t)).filter(Boolean));
    const connectedPeers = (Array.isArray(snap?.peers) ? snap.peers : []).filter((p) => p?.connected).length;
    return hosts.size > 1 || connectedPeers > 0;
  }

  function findThread(envId = activeEnvId, threadId = activeThreadId) {
    const bare = bareId(threadId, envId);
    if (!bare) return null;
    const list = allThreads();
    if (envId) {
      const exact = list.find((t) => threadEnvId(t) === envId && bareId(t.thread_id, envId) === bare);
      if (exact) return exact;
      return knownThreads.get(`${envId}:${bare}`) || null;
    }
    const hits = list.filter((t) => bareId(t.thread_id) === bare);
    return hits.length === 1 ? hits[0] : null;
  }

  function resolveFocusMeta() {
    const t = findThread(activeEnvId, activeThreadId);
    const effEnvId = activeEnvId || threadEnvId(t);
    const bare = bareId(activeThreadId, effEnvId);
    const envLabel = resolveEnvLabel(effEnvId, t);
    return { t, envId: effEnvId, threadId: bare, envLabel };
  }

  function emitFocus() {
    if (ambiguousTarget) {
      onPresenceChange?.(null);
      return;
    }
    const { t, envId, threadId, envLabel } = resolveFocusMeta();
    onPresenceChange?.(threadId ? { envId, threadId, thread: t, envLabel } : null);
  }

  function buildQuotePayload({ envId, threadId, turn, path, lineLabel, text, label }) {
    const targetThread = findThread(envId, threadId);
    const effEnv = envId || threadEnvId(targetThread);
    const bare = bareId(threadId, effEnv);
    if (!effEnv || !bare) {
      toast('请先选择一条会话后再引用问小夏');
      return;
    }
    if ((turn != null || path) && (effEnv !== activeEnvId || bare !== activeThreadId)) {
      toast('当前会话已切换，请重新选择要引用的内容');
      return;
    }
    const envLabel = resolveEnvLabel(effEnv, targetThread);
    const titleParts = [targetThread?.project, targetThread?.title, envLabel].filter(Boolean);
    const threadTitle = titleParts.join(' · ') || `工坊会话 ${bare.slice(0, 8)}`;
    const headParts = [turn ? `第 ${turn} 轮` : '', path || label || '对话选段', lineLabel].filter(Boolean);
    const head = headParts.join(' · ');
    const summaryBody = [head, text && `选中的原文（仅作参考）\n${text}`].filter(Boolean).join('\n');
    const excerpt = summaryBody.length > 400 ? `${summaryBody.slice(0, 399)}…` : summaryBody;
    const baseName = path ? path.split('/').pop() : '';
    const displayHead = [turn ? `第 ${turn} 轮` : '', baseName || label || '对话选区', lineLabel].filter(Boolean).join(' · ');

    onAskNijika?.({
      envId: effEnv,
      threadId: bare,
      thread: targetThread,
      envLabel,
      title: `${displayHead} · ${threadTitle}`,
      context: excerpt,
      summary: excerpt,
    });
  }

  const diffPane = createWorkshopDeskDiff({
    api,
    icon,
    sunGlyph,
    toolsEl,
    detailEl,
    onQuote: (payload) => buildQuotePayload(payload),
  });

  function handleSessionQuote({ envId, threadId, text } = {}) {
    buildQuotePayload({ envId, threadId, text, label: '对话选段' });
  }

  function handleSessionChanges({ envId, threadId, turn } = {}) {
    const effEnv = envId || activeEnvId;
    const bare = bareId(threadId, effEnv);
    if (!effEnv || !bare) return;
    if (effEnv !== activeEnvId || bare !== activeThreadId) {
      selectThread(effEnv, bare, { destTab: 'diff', turn });
      return;
    }
    openSide('diff', { turn: Number.isInteger(turn) && turn > 0 ? turn : null });
  }

  async function refreshDeliverables() {
    if (disposed || isFixtureMode()) return;
    const seq = ++delivSeq;
    try {
      const res = await api('/api/dev/deliverables?limit=40');
      if (disposed || seq !== delivSeq) return;
      const items = Array.isArray(res?.items) ? res.items.map((d) => normalizeWorkshopItem(d)) : [];
      openDeliverables = items.filter((d) => ['ready_unreviewed', 'ready', 'needs_fix', 'conflict_blocked', 'failed'].includes(d.state));
      renderNav();
      if (dialogEl.open && dialogEl.dataset.wkModal === 'overview') showOverviewDialog();
    } catch {
      /* 交付队列接口不可达时静默保留现状，不假造空状态 */
    }
  }

  function openDeliverableCard(d) {
    if (!d) return;
    void loadWorkshopDrawer().then((m) => m.openWorkshopDrawer(d, {
      onUpdated: () => { void refreshDeliverables(); },
      onAskNijika: (ctx) => onAskNijika?.(ctx),
    }));
  }

  async function triggerQuickReview(d) {
    const did = Number(d?.deliverableId || d?.id || 0);
    if (!did || requestingReviewIds.has(did)) return;
    requestingReviewIds.add(did);
    renderNav();
    if (dialogEl.open && dialogEl.dataset.wkModal === 'overview') showOverviewDialog();
    try {
      const res = await post(`/api/dev/deliverables/${encodeURIComponent(did)}/request-review`, {
        reason: d.mergeBlockReason || '工坊待审队列排审',
      });
      toast(res?.enqueued ? `已为 #${did} 排审并通知小夏安排独立复查` : `已为 #${did} 登记排审请求`);
      await refreshDeliverables();
    } catch (err) {
      toast(err?.message || '排审请求发送失败', 'error');
    } finally {
      requestingReviewIds.delete(did);
      renderNav();
      if (dialogEl.open && dialogEl.dataset.wkModal === 'overview') showOverviewDialog();
    }
  }

  function handleRefresh() {
    void refreshDeliverables();
    return onRefreshOverview?.();
  }

  function isConfirmedKettuThreadMissing(envId, err) {
    if (envId !== 'kettu-studio') return false;
    if (Number(err?.status) !== 404) return false;
    if (snap && (snap.reachable === false || snap.kettu_online === false)) return false;
    const msg = String(err?.message || '');
    if (/离线|offline|method not found|unknown method/i.test(msg)) return false;
    return err?.code === 'thread_not_found'
      || /(?:找不到|未找到).*(?:会话|thread)|会话不存在|session not found|thread not found|no such (?:thread|session)|unknown (?:thread|session)/i.test(msg);
  }

  function handleKettuMissing(envId, bareTid, err) {
    if (!isConfirmedKettuThreadMissing(envId, err)) return false;
    const bare = bareId(bareTid, envId);
    const key = `${envId}:${bare}`;
    knownThreads.delete(key);
    metaErrors.delete(key);
    if (visible && activeEnvId === envId && activeThreadId === bare) {
      returnToOverview({ notice: '该会话暂未同步或已归档，已回到工坊总览' });
      return true;
    }
    return false;
  }

  function returnToOverview({ notice = '' } = {}) {
    ambiguousTarget = null;
    activeThreadId = '';
    stayOnOverview = true;
    mainSession.hide();
    renderNav();
    renderMainSession();
    renderInspector({ fromPoll: false, forceDiffRender: false });
    emitFocus();
    if (notice) toast(notice);
  }

  const mainSession = createWorkshopSession({
    onQuote: handleSessionQuote,
    onChanges: handleSessionChanges,
    onReturnOverview: () => returnToOverview(),
    onThreadMissing: ({ envId, threadId, err }) => handleKettuMissing(envId, threadId, err),
    onRefresh: handleRefresh,
    readOnly: false,
  });

  const peerSession = createWorkshopSession({
    onQuote: ({ envId, threadId, text } = {}) => buildQuotePayload({ envId, threadId, text, label: '旁览复核选段' }),
    onChanges: handleSessionChanges,
    onRefresh: handleRefresh,
    readOnly: true,
  });

  mainEl.append(mastEl, mainSession.root, emptyMainEl);
  mainSession.root.hidden = true;

  function syncLayoutChrome() {
    root.classList.toggle('is-hide-nav', hideNavDesktop);
    root.classList.toggle('is-hide-right', !panelOpen);
    const showDrawer = drawerOpen && mediumMql.matches;
    root.classList.toggle('is-drawer', showDrawer);
    shadeEl.hidden = !showDrawer;
    mainEl.inert = showDrawer || (panelOpen && compactMql.matches);
    inspectorEl.inert = showDrawer;
  }

  function setDrawer(open) {
    drawerOpen = Boolean(open) && mediumMql.matches;
    syncLayoutChrome();
    if (drawerOpen) navEl.querySelector('button')?.focus({ preventScroll: true });
  }

  function saveScrollTop() {
    if (!panelOpen || !activeThreadId || tab === 'peer') return;
    scrollTopMap.set(`${activeEnvId}:${activeThreadId}:${tab}`, detailEl.scrollTop);
  }

  function restoreScrollTop(key) {
    return scrollTopMap.get(key) || 0;
  }

  function deliveriesList() {
    return Array.isArray(snap?.deliveries) ? snap.deliveries : [];
  }

  function matchedDeliveryFor(envId, bareThread) {
    return deliveriesList().find((d) => {
      if (!d) return false;
      const dEnv = String(d.environment_id || primaryEnvId() || '').trim();
      if (envId && dEnv && dEnv !== envId) return false;
      if (bareId(d.thread_id, dEnv) === bareThread || bareId(d.current, dEnv) === bareThread) return true;
      return Array.isArray(d.steps) && d.steps.some((s) => bareId(s?.thread, dEnv) === bareThread);
    }) || null;
  }

  function resolvePeerTarget() {
    const key = `${activeEnvId}:${activeThreadId}`;
    if (manualPeerMap.has(key)) {
      const picked = manualPeerMap.get(key);
      const t = findThread(picked.envId, picked.threadId);
      if (t) return { envId: threadEnvId(t), threadId: bareId(t.thread_id, threadEnvId(t)), thread: t, linked: false };
    }
    const deliv = matchedDeliveryFor(activeEnvId, activeThreadId);
    if (deliv) {
      const dEnv = String(deliv.environment_id || activeEnvId).trim();
      const candidates = [];
      for (const s of deliv.steps || []) {
        if (s?.thread) candidates.push({ role: s.role, tid: bareId(s.thread, dEnv) });
      }
      if (deliv.current) candidates.push({ role: deliv.phase, tid: bareId(deliv.current, dEnv) });
      if (deliv.thread_id) candidates.push({ role: 'develop', tid: bareId(deliv.thread_id, dEnv) });
      const revHit = candidates.find((c) => c.tid !== activeThreadId && ['review', 'recheck', 'second', 'accept'].includes(c.role))
        || candidates.find((c) => c.tid !== activeThreadId);
      if (revHit) {
        const t = findThread(dEnv, revHit.tid);
        if (t) return { envId: dEnv, threadId: revHit.tid, thread: t, linked: true, role: revHit.role };
      }
    }
    return null;
  }

  const knownAgents = () => (Array.isArray(snap?.kettu_agents) ? snap.kettu_agents.filter((a) => a?.id && a.status === 'ready') : []);
  function isKettuThread(t) {
    return Boolean(t && (t.engine === 'kettu' || threadEnvId(t) === 'kettu-studio'));
  }
  function shortHostLabel(label) {
    const raw = String(label || '').trim();
    if (!raw) return '';
    if (/kettu|studio/i.test(raw)) return 'Studio · Kettu';
    if (/oci/i.test(raw)) return 'OCI';
    if (/wsl/i.test(raw)) return 'WSL';
    if (/macbook|🐝/i.test(raw)) return 'MacBook';
    return raw.length > 14 ? `${raw.slice(0, 12)}…` : raw;
  }
  function effectiveScope() {
    if (sourceScope === 'kettu' || sourceScope === 'all') return sourceScope;
    const all = allThreads();
    const hasKettu = all.some(isKettuThread) || Boolean(snap?.kettu_online);
    return hasKettu ? 'kettu' : 'all';
  }
  function visibleThreads() {
    const all = allThreads();
    if (effectiveScope() !== 'kettu') return all;
    return all.filter(isKettuThread);
  }
  function compactAgentTag(t) {
    if (!t) return '';
    const ag = String(t.agent || t.provider || '').trim();
    const m = String(t.model || '').trim();
    const shortM = m.replace(/^gemini-4-/, '').replace(/^gpt-/, 'gpt');
    const shortA = ({ antigravity: 'Antigravity', 'antigravity~midori': 'Midori', 'claude-code': 'Claude', codex: 'Codex', grok: 'Grok', cursor: 'Cursor', devin: 'Devin' })[ag] || ag;
    return [shortA, shortM].filter(Boolean).join(' · ');
  }

  function renderThreadItem(t, { showHost = false } = {}) {
    const tEnv = threadEnvId(t);
    const tBare = bareId(t.thread_id, tEnv);
    const isHere = tEnv === activeEnvId && tBare === activeThreadId;
    const st = statusStateOf(t);
    const hostLabel = resolveEnvLabel(tEnv, t);
    const delivery = isDeliveryThread(t);
    const titleText = stripDeliveryPrefix(t.title || tBare.slice(0, 8));
    const kettu = isKettuThread(t);
    const metaPrimary = kettu ? (compactAgentTag(t) || 'Studio · Kettu') : (showHost ? shortHostLabel(hostLabel) : '');
    const metaBranch = t.branch ? String(t.branch).replace(/^t3\//, '') : '';
    const metaParts = [metaPrimary, metaBranch, st === 'waiting' ? '等你答复' : st === 'failed' ? '出错' : ''].filter(Boolean);
    return el('button', {
      type: 'button',
      class: `wk-thread is-${st}${isHere ? ' is-here' : ''}${kettu ? ' is-kettu' : ''}`,
      title: `${titleText} · ${hostLabel}${t.branch ? ` (${t.branch})` : ''} · ${stateLabel(t)}`,
      'aria-current': isHere ? 'page' : null,
      'data-wk-thread': `${tEnv}:${tBare}`,
      onclick: () => selectThread(tEnv, tBare),
    },
    el('span', { class: 'wk-thread-top' },
      delivery ? sunGlyph() : statusBadge(t),
      el('span', { class: 'wk-thread-title wk-ell wk-flex1' }, titleText)),
    metaParts.length ? el('span', { class: 'wk-thread-sub' },
      el('span', { class: 'wk-ell' }, metaParts.join(' · '))) : null);
  }

  function renderNav() {
    const prevScroll = navEl.querySelector('.wk-navbody')?.scrollTop || 0;
    const all = allThreads();
    const kettuCount = all.filter(isKettuThread).length;
    const legacyCount = all.length - kettuCount;
    const scope = effectiveScope();
    const threads = visibleThreads();
    const multiHost = multiHostActive();
    const waitingList = threads.filter((t) => statusStateOf(t) === 'waiting');
    const deliveries = deliveriesList();
    const reachable = Boolean(snap?.reachable);
    const kettuOnline = Boolean(snap?.kettu_online);
    const hostSummary = !snap ? '连接中…' : kettuOnline ? 'Studio · Kettu' : !reachable ? '未连上' : shortHostLabel(snap?.environment?.label || '工作台');

    const groupKeys = [];
    const grouped = new Map();
    for (const t of threads) {
      const tEnv = threadEnvId(t);
      const key = groupBy === 'host' ? (shortHostLabel(resolveEnvLabel(tEnv, t)) || '本机') : (t.project || '未分类');
      if (!grouped.has(key)) {
        grouped.set(key, []);
        groupKeys.push(key);
      }
      grouped.get(key).push(t);
    }
    if (groupBy === 'project') {
      const rank = (name) => {
        const idx = DEFAULT_PROJECTS.indexOf(name);
        if (idx >= 0) return idx;
        if (name === '随手对话' || name === '未分类') return 999;
        return 100;
      };
      groupKeys.sort((a, b) => rank(a) - rank(b));
    }

    const brandBar = el('div', { class: 'wk-brand' },
      logoGlyph(),
      el('b', {}, '工坊'),
      el('span', { class: 'wk-flex1' }),
      el('button', {
        type: 'button',
        class: 'wk-ib',
        title: '搜索会话',
        'aria-label': '搜索会话',
        onclick: () => showSearchDialog(),
      }, icon('search')),
      el('button', {
        type: 'button',
        class: 'wk-ib',
        title: mediumMql.matches ? '关闭侧栏' : '收起项目栏',
        'aria-label': mediumMql.matches ? '关闭侧栏' : '收起项目栏',
        onclick: () => toggleNav(),
      }, icon('panel-left')));

    const navMenu = el('div', { class: 'wk-navmenu' },
      el('button', {
        type: 'button',
        class: 'wk-navbtn wk-cta-new',
        onclick: () => showNewThreadDialog(),
      }, icon('square-pen'), el('span', {}, '新会话'), el('kbd', {}, '⌥ N')),
      el('button', {
        type: 'button',
        class: 'wk-navbtn',
        onclick: () => showOverviewDialog(),
      }, icon('panels-top-left'), el('span', { class: 'wk-flex1' }, '总览'),
      waitingList.length ? el('span', { class: 'wk-pillnum' }, String(waitingList.length)) : null),
      el('button', {
        type: 'button',
        class: 'wk-navbtn',
        onclick: () => openWorkshopArtifacts(),
      }, icon('files'), el('span', { class: 'wk-ell wk-flex1' }, '产物')));

    const waitingSection = waitingList.length ? [
      el('div', { class: 'wk-navcaption' }, '等我回复', el('span', { class: 'wk-small' }, String(waitingList.length))),
      ...waitingList.map((t) => renderThreadItem(t, { showHost: multiHost })),
    ] : [];

    const deliverySection = [
      el('div', { class: 'wk-navcaption' },
        el('span', { class: 'wk-flex1' }, '小夏的委托'),
        el('button', {
          type: 'button',
          class: 'wk-small',
          style: 'padding:1px 5px',
          title: '请小夏跟进新事项',
          onclick: () => askNijikaGeneral(),
        }, '委托')),
      ...(deliveries.length ? deliveries.map((d) => {
        const dEnv = String(d.environment_id || primaryEnvId() || '').trim();
        const dTid = bareId(d.current || d.thread_id, dEnv);
        const stepCount = Array.isArray(d.steps) ? d.steps.length : 0;
        const stepBadge = d.phase === 'done' ? '已验收' : (d.label || `${stepCount} 步`);
        return el('button', {
          type: 'button',
          class: 'wk-thread is-tasklink',
          title: `${stripDeliveryPrefix(d.title)} · ${d.label || ''}`,
          onclick: () => {
            const liveKettu = d.engine === 'kettu' && dTid && !d.waiting && Boolean(findThread(dEnv, dTid));
            if (d.engine === 'kettu' && !liveKettu) showKettuDelivery(d);
            else if (dTid) selectThread(dEnv, dTid, { destTab: 'task' });
            else openSide('task');
          },
        },
        sunGlyph(),
        el('span', { class: 'wk-ell wk-flex1' }, stripDeliveryPrefix(d.title || '小夏委托')),
        el('small', {}, d.engine === 'kettu' ? `Kettu · ${stepBadge}` : stepBadge),
        icon('chevron-right'));
      }) : [el('button', {
        type: 'button',
        class: 'wk-thread',
        onclick: () => askNijikaGeneral(),
      }, sunGlyph(), el('span', { class: 'wk-ell wk-flex1 wk-muted' }, '交给小夏统筹开发…'))]),
    ];

    const scopeSwitch = (kettuOnline || kettuCount > 0) && legacyCount > 0 ? el('div', { class: 'wk-scope-bar', role: 'group', 'aria-label': '会话范围' },
      el('button', {
        type: 'button',
        class: scope === 'kettu' ? 'is-active' : '',
        'aria-pressed': String(scope === 'kettu'),
        onclick: () => { if (scope !== 'kettu') { sourceScope = 'kettu'; renderNav(); } },
      }, 'Studio Kettu', kettuCount ? el('small', {}, String(kettuCount)) : null),
      el('button', {
        type: 'button',
        class: scope === 'all' ? 'is-active' : '',
        'aria-pressed': String(scope === 'all'),
        onclick: () => { if (scope !== 'all') { sourceScope = 'all'; renderNav(); } },
      }, '全部历史', el('small', {}, String(all.length)))) : null;

    const groupCaption = el('div', { class: 'wk-navcaption' },
      el('span', { class: 'wk-flex1' }, groupBy === 'host' ? '机器' : '项目'),
      scope === 'all' ? el('div', { class: 'wk-group-switch', role: 'group', 'aria-label': '分组方式' },
        el('button', {
          type: 'button',
          class: groupBy === 'project' ? 'is-active' : '',
          'aria-pressed': String(groupBy === 'project'),
          onclick: () => { if (groupBy !== 'project') { groupBy = 'project'; renderNav(); } },
        }, '项目'),
        el('button', {
          type: 'button',
          class: groupBy === 'host' ? 'is-active' : '',
          'aria-pressed': String(groupBy === 'host'),
          onclick: () => { if (groupBy !== 'host') { groupBy = 'host'; renderNav(); } },
        }, '机器')) : null);

    const groupNodes = groupKeys.length ? groupKeys.flatMap((key) => {
      const ck = `${groupBy}:${key}`;
      const isClosed = collapsedGroups.has(ck);
      const list = grouped.get(key) || [];
      return [
        el('button', {
          type: 'button',
          class: 'wk-project',
          'aria-expanded': String(!isClosed),
          onclick: () => {
            if (isClosed) collapsedGroups.delete(ck);
            else collapsedGroups.add(ck);
            renderNav();
          },
        },
        groupBy === 'host' ? icon('monitor') : folderGlyph(),
        el('span', { class: 'wk-ell wk-flex1' }, key),
        el('small', {}, String(list.length)),
        icon(isClosed ? 'chevron-right' : 'chevron-down')),
        el('div', { class: 'wk-projectthreads', hidden: isClosed },
          ...list.map((t) => renderThreadItem(t, { showHost: groupBy === 'project' && multiHost }))),
      ];
    }) : [el('div', { class: 'wk-stage', style: 'padding:12px 10px' },
      el('small', {}, snap && !reachable ? (snap.detail || '工作台暂未连上') : (scope === 'kettu' ? 'Mac Studio 暂无活跃 Kettu 会话，点上方「新会话」开始' : '暂无会话记录')))];

    const isUnreviewedItem = (d) => !d.canMerge && (d.state === 'ready_unreviewed' || d.state === 'needs_fix');
    const sortedDeliverables = [...openDeliverables].sort((a, b) => Number(isUnreviewedItem(b)) - Number(isUnreviewedItem(a)));
    const unreviewedCount = sortedDeliverables.filter(isUnreviewedItem).length;
    const badgeLabelOf = (d) => {
      if (d.canMerge) return '可采纳';
      if (d.state === 'needs_fix') return '待修';
      if (d.state === 'failed') return '失败';
      if (d.state === 'conflict_blocked') return '冲突';
      return '未审';
    };
    const deliverableQueueSection = sortedDeliverables.length ? [
      el('div', { class: 'wk-navcaption', 'data-workshop-deliverable-queue': '1' },
        el('span', { class: 'wk-flex1' }, '待审交付'),
        el('span', { class: 'wk-small' }, unreviewedCount ? `${unreviewedCount} 未审` : String(sortedDeliverables.length))),
      ...sortedDeliverables.slice(0, 8).map((d) => {
        const did = Number(d.deliverableId || d.id || 0);
        const unreviewed = !d.canMerge;
        const badgeText = badgeLabelOf(d);
        const reqBusy = requestingReviewIds.has(did);
        return el('div', {
          class: `wk-deliv-item${unreviewed ? ' is-unreviewed' : ' is-ready'}`,
          'data-deliverable-id': String(did),
          'data-deliverable-state': d.state,
          'data-can-merge': String(Boolean(d.canMerge)),
        },
        el('button', {
          type: 'button',
          class: 'wk-thread wk-deliv-open',
          title: [d.title, d.mergeBlockReason].filter(Boolean).join(' · '),
          onclick: () => openDeliverableCard(d),
        },
        icon(d.canMerge ? 'circle-check' : 'circle-alert', d.canMerge ? 'wk-pass' : 'wk-hot'),
        el('span', { class: 'wk-ell wk-flex1' }, d.taskTitle || d.title),
        el('span', { class: `wk-deliv-badge${unreviewed ? ' is-unreviewed' : ' is-ready'}` }, badgeText)),
        unreviewed && d.canRequestReview ? el('button', {
          type: 'button',
          class: 'wk-deliv-review-btn',
          'data-action': 'quick-request-review',
          'data-deliverable-id': String(did),
          disabled: reqBusy,
          title: d.mergeBlockReason || '安排独立复查',
          onclick: () => { void triggerQuickReview(d); },
        }, reqBusy ? '排审中…' : (d.reviewRequestedAt ? '已排审' : '排审')) : null);
      }),
    ] : [];

    const navBody = el('div', { class: 'wk-navbody' },
      navMenu, scopeSwitch, ...waitingSection, ...deliverableQueueSection, ...deliverySection, groupCaption, ...groupNodes);

    const navBottom = el('div', { class: 'wk-navbottom' },
      el('button', {
        type: 'button',
        class: 'wk-env-pill wk-flex1',
        title: kettuOnline ? 'Mac Studio · Kettu 已连接，点击查看设备总览' : '查看设备与总览',
        onclick: () => showOverviewDialog(),
      },
      el('span', { class: `wk-dot ${kettuOnline || reachable ? 'is-online' : 'is-offline'}` }),
      el('span', { class: 'wk-ell' }, hostSummary)),
      el('button', {
        type: 'button',
        class: 'wk-ib',
        title: '刷新工坊列表',
        'aria-label': '刷新',
        onclick: () => { void handleRefresh(); toast('已刷新会话状态'); },
      }, icon('rotate-ccw')),
      el('button', {
        type: 'button',
        class: 'wk-ib',
        title: '切到旧快览',
        'aria-label': '切到旧快览',
        onclick: () => onSwitchMode?.('cards', { envId: activeEnvId, threadId: activeThreadId }),
      }, icon('layers')));

    navEl.replaceChildren(brandBar, navBody, navBottom);
    navBody.scrollTop = prevScroll;
  }

  async function ensureThreadMeta(envId, bareTid) {
    if (!visible || !envId || !bareTid) return;
    const key = `${envId}:${bareTid}`;
    if (allThreads().some((item) => threadEnvId(item) === envId && bareId(item.thread_id, envId) === bareTid)) {
      metaErrors.delete(key);
      return;
    }
    if (knownThreads.has(key) || metaPending.has(key)) return;
    metaPending.add(key);
    const token = ++metaSeq;
    renderMast();
    try {
      const res = await api(`/api/t3/threads/${encodeURIComponent(bareTid)}?env=${encodeURIComponent(envId)}&include_diff=0&max_messages=1`);
      if (token !== metaSeq) return;
      const m = res?.meta;
      if (!m || typeof m !== 'object') throw new Error('会话元信息缺失');
      if (m.environment_id && m.environment_id !== envId) throw new Error('会话环境不匹配');
      const norm = {
        thread_id: bareId(m.thread_id || bareTid, envId),
        environment_id: envId,
        environment_label: m.environment_label || resolveEnvLabel(envId),
        project: String(m.project || ''),
        title: String(m.title || ''),
        branch: String(m.branch || ''),
        status: String(m.status || 'idle'),
        latest_run_id: String(m.latest_run_id || ''),
        run_count: Number.isInteger(m.run_count) ? m.run_count : 0,
      };
      metaPending.delete(key);
      knownThreads.set(key, norm);
      metaErrors.delete(key);
      if (visible && activeEnvId === envId && activeThreadId === bareTid) {
        renderMast();
        mainSession.open({ envId, threadId: bareTid, thread: norm, envLabel: resolveEnvLabel(envId, norm) });
        emitFocus();
      }
    } catch (err) {
      metaPending.delete(key);
      if (token !== metaSeq) return;
      if (handleKettuMissing(envId, bareTid, err)) return;
      metaErrors.set(key, err?.message || '读不到会话元信息');
      if (visible && activeEnvId === envId && activeThreadId === bareTid) renderMast();
    } finally {
      metaPending.delete(key);
    }
  }

  function renderMast() {
    const { t, envId, threadId, envLabel } = resolveFocusMeta();
    const showNavBtn = hideNavDesktop || mediumMql.matches;
    const key = envId && threadId ? `${envId}:${threadId}` : '';
    const metaErr = key ? metaErrors.get(key) : '';
    const metaLoading = key ? metaPending.has(key) : false;
    const title = ambiguousTarget
      ? `需确认设备 · ${ambiguousTarget.threadId.slice(0, 8)}`
      : t
        ? stripDeliveryPrefix(t.title || threadId)
        : threadId
          ? `会话 ${threadId.slice(0, 8)}`
          : (snap ? '工坊工作台' : '正在连接工坊…');
    const subTip = t ? [t.project, envLabel, t.branch].filter(Boolean).join(' · ') : '';

    const returnSrc = typeof getReturnSource === 'function' ? getReturnSource() : null;
    mastEl.replaceChildren(...[
      showNavBtn ? el('button', {
        type: 'button',
        class: 'wk-ib',
        title: '打开项目栏',
        'aria-label': '打开项目栏',
        onclick: () => toggleNav(),
      }, icon('panel-left')) : null,
      returnSrc?.posture && onReturnSource ? el('button', {
        type: 'button',
        class: 'wk-side-toggle',
        title: `返回${returnSrc.label || '上一页'}`,
        'aria-label': `返回${returnSrc.label || '上一页'}`,
        onclick: () => onReturnSource(),
      }, icon('chevron-left'), el('span', {}, `回${returnSrc.label || '上一页'}`)) : null,
      t && isDeliveryThread(t) ? sunGlyph() : blueGlyph(),
      el('h1', { class: 'wk-ell', title: subTip || title }, title),
      envLabel && threadId ? el('span', { class: `wk-host-tag wk-small-hide${isKettuThread(t) || envId === 'kettu-studio' ? ' is-kettu' : ''}` },
        isKettuThread(t) || envId === 'kettu-studio' ? (compactAgentTag(t) || 'Studio · Kettu') : shortHostLabel(envLabel)) : null,
      !t && metaErr ? el('span', { class: 'wk-host-tag wk-small-hide', title: metaErr }, '状态不明') : null,
      !t && !metaErr && metaLoading ? el('span', { class: 'wk-host-tag wk-small-hide' }, '读取中') : null,
      threadId ? el('button', {
        type: 'button',
        class: `wk-ib${panelOpen && tab === 'peer' ? ' is-active' : ''}`,
        title: panelOpen && tab === 'peer' ? '切回改动对照' : '并排看复核 / 旁览会话',
        'aria-label': '并排复核',
        'aria-pressed': String(panelOpen && tab === 'peer'),
        onclick: () => openSide(panelOpen && tab === 'peer' ? 'diff' : 'peer'),
      }, icon('columns-2')) : null,
      el('button', {
        type: 'button',
        class: `wk-side-toggle${panelOpen ? ' is-active' : ''}`,
        title: panelOpen ? '收起右栏' : '打开改动与委托栏',
        'aria-label': panelOpen ? '收起右栏' : '打开右栏',
        'aria-pressed': String(panelOpen),
        onclick: () => toggleSide(),
      }, icon(panelOpen ? 'panel-right-close' : 'panel-right-open'), el('span', { class: 'wk-small-hide' }, '改动')),
    ].filter(Boolean));
  }

  function renderMainSession() {
    const { t, envId, threadId, envLabel } = resolveFocusMeta();
    renderMast();
    if (!visible) return;
    if (ambiguousTarget) {
      mainSession.hide();
      mainSession.root.hidden = true;
      emptyMainEl.hidden = false;
      const machineChoices = [];
      if (snap?.environment?.id) machineChoices.push({ envId: snap.environment.id, label: snap.environment.label || 'WSL' });
      for (const p of snap?.peers || []) {
        if (p?.connected && p?.environment_id && !machineChoices.some((m) => m.envId === p.environment_id)) {
          machineChoices.push({ envId: p.environment_id, label: p.label || p.environment_id });
        }
      }
      const rows = ambiguousTarget.candidates.length
        ? ambiguousTarget.candidates.map((item) => {
            const cEnv = threadEnvId(item);
            return el('button', {
              type: 'button',
              class: 'wk-secondary',
              onclick: () => selectThread(cEnv, ambiguousTarget.threadId),
            }, `${resolveEnvLabel(cEnv, item)} · ${stripDeliveryPrefix(item.title || ambiguousTarget.threadId)}`);
          })
        : machineChoices.map((mc) => el('button', {
            type: 'button',
            class: 'wk-secondary',
            onclick: () => selectThread(mc.envId, ambiguousTarget.threadId),
          }, `从 ${mc.label} 打开`));
      emptyMainEl.replaceChildren(el('div', { class: 'wk-empty-card' },
        el('h2', {}, '该会话缺少设备标识'),
        el('p', {}, ambiguousTarget.candidates.length
          ? `多台设备上都存在编号 ${ambiguousTarget.threadId}，请选择要打开的那一台。`
          : `当前连接多台设备，无法从编号 ${ambiguousTarget.threadId} 独自确定归属设备。`),
        el('div', { class: 'wk-review-actions' }, ...rows)));
      return;
    }
    if (envId && threadId) {
      emptyMainEl.hidden = true;
      mainSession.root.hidden = false;
      mainSession.open({ envId, threadId, thread: t || null, envLabel });
      if (!t) void ensureThreadMeta(envId, threadId);
      return;
    }
    mainSession.hide();
    mainSession.root.hidden = true;
    emptyMainEl.hidden = false;
    const reachable = Boolean(snap?.reachable);
    const kettuReady = Boolean(snap?.kettu_online);
    const readyAgents = knownAgents();
    const heading = !snap ? '正在连接工坊…' : !reachable ? 'Mac Studio Kettu 暂未连上' : '今天想推进哪件事？';
    const desc = !snap
      ? '正在读取 Mac Studio Kettu 的实时会话与 Agent 状态。'
      : !reachable
        ? (snap.detail || '请确认 Mac Studio 上的 Kettu 已打开且桥接进程运行正常。')
        : '直接在这里启动 Mac Studio 的任意 Kettu Agent，或把需求交给小夏全自动开发、审查与验收。';
    const quickProjects = (() => {
      const set = new Set(DEFAULT_PROJECTS);
      for (const p of snap?.projects || []) if (p?.project) set.add(p.project);
      return [...set].slice(0, 5);
    })();
    emptyMainEl.replaceChildren(el('div', { class: 'wk-empty-card' },
      el('div', { class: 'wk-kettu-pill' },
        el('span', { class: `wk-dot ${kettuReady || reachable ? 'is-online' : 'is-offline'}` }),
        kettuReady
          ? `Mac Studio · Kettu 在线${readyAgents.length ? ` · ${readyAgents.length} 个 Agent 就绪` : ''}`
          : (reachable ? (snap?.environment?.label || '工坊已连接') : '等待连接')),
      el('h2', {}, heading),
      el('p', {}, desc),
      snap && reachable ? el('div', { class: 'wk-quick-chips' },
        ...quickProjects.map((proj) => el('button', {
          type: 'button',
          class: 'wk-quick-chip',
          onclick: () => {
            newDraft = null;
            showNewThreadDialog(proj);
          },
        }, proj))) : null,
      el('div', { class: 'wk-review-actions' },
        snap && reachable ? el('button', {
          type: 'button',
          class: 'wk-primary',
          onclick: () => showNewThreadDialog(),
        }, icon('square-pen'), '新会话') : el('button', {
          type: 'button',
          class: 'wk-primary',
          onclick: () => { void handleRefresh(); },
        }, '重试连接'),
        el('button', {
          type: 'button',
          class: 'wk-secondary',
          onclick: () => askNijikaGeneral(),
        }, sunGlyph(), '委托小夏'))));
  }

  function showKettuDelivery(d) {
    const shortSha = (h) => String(h || '').trim().slice(0, 8);
    const title = stripDeliveryPrefix(d.title || '') || 'Kettu 委托';
    const subtitle = [d.label, shortSha(d.head)].filter(Boolean).join(' · ');
    const steps = Array.isArray(d.steps) ? d.steps : [];

    openModal(title, (body) => {
      body.replaceChildren(el('div', { class: 'wk-stage' },
        subtitle ? el('p', { class: 'wk-row' }, el('small', {}, subtitle)) : null,
        d.reason ? el('p', { class: 'wk-lead' }, d.reason) : null,
        d.session_title ? el('div', { class: 'wk-stagecopy' },
          el('p', {}, el('small', {}, d.environment_id === 'kettu-studio' ? '在 Mac Studio 的 Kettu 里搜索此标题' : '在原设备的 Kettu 里搜索此标题')),
          el('p', {}, el('code', { style: 'user-select:all; overflow-wrap:anywhere' }, d.session_title))) : null,
        steps.length ? el('div', { class: 'wk-stagecopy' },
          ...steps.map((s) => {
            const item = s || {};
            const stepTitle = item.label || item.role || '步骤';
            const stepHead = shortSha(item.head);
            return el('div', { class: 'wk-art-row' },
              el('div', { class: 'wk-flex1' },
                el('div', { class: 'wk-row' },
                  el('span', { class: 'wk-flex1' }, stepTitle),
                  stepHead ? el('code', {}, stepHead) : null),
                el('small', {}, ({ ready: '已提交', pass: '通过', blocked: '有阻塞' })[item.result] || '')));
          })) : null,
      ));
    }, 'kettu-delivery');
  }

  function renderTaskPane(restoreTop) {
    toolsEl.replaceChildren();
    detailEl.classList.remove('is-peer-pane', 'is-wrap');
    const { t, envId, threadId } = resolveFocusMeta();
    const deliv = threadId ? matchedDeliveryFor(envId, threadId) : null;
    if (!deliv) {
      const others = deliveriesList();
      detailEl.replaceChildren(el('div', { class: 'wk-stage' },
        el('div', { class: 'wk-row', style: 'margin-bottom:10px' }, sunGlyph(), el('small', {}, '小夏的委托')),
        el('h2', {}, '当前会话没有关联委托'),
        el('p', { class: 'wk-lead' }, t ? `「${stripDeliveryPrefix(t.title)}」当前为常规会话，未挂入小夏的多步交付流程。` : '尚未选择会话。'),
        el('div', { class: 'wk-review-actions' },
          threadId ? el('button', {
            type: 'button',
            class: 'wk-primary',
            onclick: () => buildQuotePayload({ envId, threadId, label: '委托小夏跟进' }),
          }, sunGlyph(), '请小夏跟进这件事') : null),
        others.length ? el('div', { class: 'wk-stagecopy' },
          el('h3', { style: 'margin-bottom:8px' }, '进行中的小夏委托'),
          ...others.map((d) => {
            const dEnv = String(d.environment_id || primaryEnvId() || '').trim();
            const dTid = bareId(d.current || d.thread_id, dEnv);
            return el('div', { class: 'wk-art-row' },
              sunGlyph(),
              el('div', { class: 'wk-flex1' },
                el('div', {}, stripDeliveryPrefix(d.title)),
                el('p', {}, d.reason || d.label || '')),
              dTid ? el('button', {
                type: 'button',
                class: 'wk-textlink',
                onclick: () => {
                  const liveKettu = d.engine === 'kettu' && dTid && !d.waiting && Boolean(findThread(dEnv, dTid));
                  if (d.engine === 'kettu' && !liveKettu) showKettuDelivery(d);
                  else selectThread(dEnv, dTid, { destTab: 'task' });
                },
              }, '进入', icon('arrow-up-right')) : null);
          })) : null));
      detailEl.scrollTop = restoreTop;
      return;
    }

    const dEnv = String(deliv.environment_id || envId || primaryEnvId()).trim();
    const steps = [...(Array.isArray(deliv.steps) ? deliv.steps : [])];
    if (!['done', 'blocked'].includes(deliv.phase) && !deliv.pending && deliv.current) {
      const curTid = bareId(deliv.current, dEnv);
      if (!steps.some((s) => s.role === deliv.phase && bareId(s.thread, dEnv) === curTid)) {
        steps.push({ role: deliv.phase, label: deliv.label, thread: curTid, head: deliv.head || '', active: true });
      }
    }

    detailEl.replaceChildren(el('div', { class: 'wk-stage' },
      el('div', { class: 'wk-row', style: 'margin-bottom:11px' }, sunGlyph(), el('small', {}, `小夏的委托 · ${deliv.label || deliv.phase}`)),
      el('h2', {}, stripDeliveryPrefix(deliv.title || '交付任务')),
      el('p', { class: 'wk-lead' }, deliv.reason || '按开发、独立审查与验收串行推进，每步结果都绑定同一提交。'),
      ...steps.map((s) => {
        const sTid = bareId(s.thread, dEnv);
        const blocked = s.result === 'blocked';
        const passed = !s.active && (s.result === 'pass' || s.result === 'ready');
        const stepIcon = blocked ? icon('circle-alert', 'wk-deltext')
          : passed ? icon('circle-check', 'wk-pass')
            : icon('circle-dot', s.active ? 'wk-hot' : 'wk-muted');
        const isCurrent = sTid && sTid === threadId && dEnv === envId;
        const isReview = ['review', 'recheck', 'second', 'accept'].includes(s.role);
        const detailLine = [
          s.head ? `提交 ${String(s.head).slice(0, 8)}` : '',
          s.result === 'blocked' ? '存在阻塞' : s.result === 'pass' ? '通过' : s.result === 'ready' ? '已交回' : s.active ? '进行中' : '',
        ].filter(Boolean).join(' · ') || '等待回执';
        return el('div', { class: 'wk-step' },
          stepIcon,
          el('div', { class: 'wk-flex1' },
            el('h3', {}, s.label || s.role || '阶段'),
            el('p', {}, detailLine),
            sTid && !isCurrent ? el('div', { class: 'wk-row' },
              el('button', {
                type: 'button',
                class: 'wk-textlink',
                onclick: () => selectThread(dEnv, sTid),
              }, '打开该会话', icon('arrow-up-right')),
              isReview ? el('button', {
                type: 'button',
                class: 'wk-textlink',
                onclick: () => {
                  manualPeerMap.set(`${activeEnvId}:${activeThreadId}`, { envId: dEnv, threadId: sTid });
                  openSide('peer');
                },
              }, '并排查看') : null) : null));
      }),
      el('div', { class: 'wk-review-actions' },
        el('button', {
          type: 'button',
          class: 'wk-secondary',
          onclick: () => buildQuotePayload({
            envId: dEnv,
            threadId: threadId || bareId(deliv.thread_id, dEnv),
            label: `委托进度 · ${deliv.label || deliv.phase}`,
            text: deliv.reason || '',
          }),
        }, sunGlyph(), '带委托进度问小夏')),
      el('p', { class: 'wk-stagecopy wk-small' }, '审查和验收对准同一提交版本。返修后旧结论失效，全部通过后由小夏回原对话交付。')));
    detailEl.scrollTop = restoreTop;
  }

  async function renderArtPane(restoreTop) {
    const token = ++artSeq;
    toolsEl.replaceChildren();
    detailEl.classList.remove('is-peer-pane', 'is-wrap');
    const { t, envId, threadId } = resolveFocusMeta();

    if (isFixtureMode()) {
      detailEl.replaceChildren(el('div', { class: 'wk-stage' },
        el('div', { class: 'wk-art-hero' }, icon('clipboard-check'), el('small', {}, '工坊 · 产物'), el('h2', {}, '演示模式未连接产物库')),
        el('p', { class: 'wk-lead' }, '连接箱庭后可按会话与项目查看网页、图片、SVG 与文档版本。')));
      return;
    }

    detailEl.replaceChildren(el('div', { class: 'wk-stage' }, el('p', { class: 'wk-lead' }, '正在读取工坊产物…')));
    try {
      const data = await api('/api/workshop/artifacts?group=thread');
      if (token !== artSeq || !panelOpen || tab !== 'art') return;
      const groups = Array.isArray(data?.groups) ? data.groups : [];
      const items = groups.flatMap((g) => g.items || []);
      const threadMatched = items.filter((it) => it.thread_id && bareId(it.thread_id, it.environment_id) === threadId);
      const projMatched = t?.project ? items.filter((it) => it.project === t.project && !threadMatched.includes(it)) : [];
      const list = threadMatched.length ? threadMatched : (projMatched.length ? projMatched : items.slice(0, 12));
      const scopeLabel = threadMatched.length ? '本会话交出的产物'
        : projMatched.length ? `「${t.project}」项目产物` : '最近工坊产物';

      detailEl.replaceChildren(el('div', { class: 'wk-stage' },
        el('div', { class: 'wk-art-hero' },
          icon('clipboard-check'),
          el('small', {}, scopeLabel),
          el('h2', {}, list.length ? `${list.length} 份已归档产物` : '暂无交出产物')),
        ...(list.length ? list.map((it) => el('div', { class: 'wk-art-row' },
          icon('check', 'wk-pass'),
          el('button', {
            type: 'button',
            class: 'wk-art-row-btn',
            onclick: () => openWorkshopArtifacts({ initialQuery: it.title }),
          }, el('div', { class: 'wk-flex1' },
            el('div', {}, it.title),
            el('p', {}, `${it.kind_label} · 第 ${it.latest_version} 版 · ${it.updated_ago}${it.project ? ` · ${it.project}` : ''}`))),
          el('button', {
            type: 'button',
            class: 'wk-askfile',
            title: '带这份产物问小夏',
            onclick: () => buildQuotePayload({
              envId,
              threadId,
              label: `产物 · ${it.title}（第 ${it.latest_version} 版）`,
            }),
          }, sunGlyph(), '问小夏')))
          : [el('p', { class: 'wk-lead' }, '当前会话还没有发布过产物，或可点下方打开全部产物库。')]),
        el('div', { class: 'wk-review-actions' },
          el('button', {
            type: 'button',
            class: 'wk-secondary',
            onclick: () => openWorkshopArtifacts({ initialQuery: t?.project || '' }),
          }, icon('files'), '打开完整产物库'))));
      detailEl.scrollTop = restoreTop;
    } catch (err) {
      if (token !== artSeq || !panelOpen || tab !== 'art') return;
      detailEl.replaceChildren(el('div', { class: 'wk-stage' },
        el('h2', {}, '读不到工坊产物'),
        el('p', { class: 'wk-lead' }, err?.message || '接口暂未回应'),
        el('button', { type: 'button', class: 'wk-secondary', onclick: () => { void renderArtPane(0); } }, '重试')));
    }
  }

  function renderPeerPane() {
    const { envId, threadId } = resolveFocusMeta();
    const peer = threadId ? resolvePeerTarget() : null;
    const candidates = allThreads().filter((item) => !(threadEnvId(item) === envId && bareId(item.thread_id, threadEnvId(item)) === threadId));

    const selectEl = el('select', {
      class: 'wk-peer-select',
      'aria-label': '选择右侧只读旁览会话',
      onchange: () => {
        const val = selectEl.value;
        if (!val) return;
        const [pEnv, pTid] = val.split('::');
        manualPeerMap.set(`${envId}:${threadId}`, { envId: pEnv, threadId: pTid });
        renderPeerPane();
      },
    },
    el('option', { value: '' }, peer ? `${stripDeliveryPrefix(peer.thread.title)}（${resolveEnvLabel(peer.envId, peer.thread)}）` : '选择要旁览的会话…'),
    ...candidates.map((item) => {
      const cEnv = threadEnvId(item);
      const cTid = bareId(item.thread_id, cEnv);
      const opt = el('option', { value: `${cEnv}::${cTid}` },
        `${item.project ? `${item.project} · ` : ''}${stripDeliveryPrefix(item.title)} (${resolveEnvLabel(cEnv, item)})`);
      if (peer && peer.envId === cEnv && peer.threadId === cTid) opt.selected = true;
      return opt;
    }));

    toolsEl.replaceChildren(el('div', { class: 'wk-row wk-peer-bar' },
      selectEl,
      peer ? el('button', {
        type: 'button',
        class: 'wk-ib',
        title: '切到主栏打开该会话',
        'aria-label': '切到主栏打开该会话',
        onclick: () => selectThread(peer.envId, peer.threadId),
      }, icon('arrow-up-right')) : null,
      peer ? el('button', {
        type: 'button',
        class: 'wk-askfile',
        title: '引用旁览会话问小夏',
        onclick: () => buildQuotePayload({
          envId: peer.envId,
          threadId: peer.threadId,
          label: `${peer.linked ? '独立复核' : '旁览会话'} · ${stripDeliveryPrefix(peer.thread.title)}`,
        }),
      }, sunGlyph(), '问小夏') : null));

    if (peer && visible) {
      detailEl.classList.remove('is-wrap');
      detailEl.classList.add('is-peer-pane');
      if (detailEl.firstElementChild !== peerSession.root || detailEl.childElementCount !== 1) {
        detailEl.replaceChildren(peerSession.root);
      }
      peerSession.root.hidden = false;
      peerSession.open({
        envId: peer.envId,
        threadId: peer.threadId,
        thread: peer.thread,
        envLabel: resolveEnvLabel(peer.envId, peer.thread),
      });
      return;
    }

    peerSession.hide();
    detailEl.classList.remove('is-peer-pane', 'is-wrap');
    detailEl.replaceChildren(el('div', { class: 'wk-stage' },
      el('div', { class: 'wk-row', style: 'margin-bottom:10px' }, sunGlyph(), el('small', {}, '并排只读旁览')),
      el('h2', {}, '尚未关联复核会话'),
      el('p', { class: 'wk-lead' }, '当前会话没有挂接独立审查单。你可以从上方下拉框任选一条其它会话，在右侧以只读方式并排对照。'),
      ...candidates.slice(0, 6).map((item) => {
        const cEnv = threadEnvId(item);
        const cTid = bareId(item.thread_id, cEnv);
        return el('div', { class: 'wk-art-row' },
          isDeliveryThread(item) ? sunGlyph() : blueGlyph(),
          el('button', {
            type: 'button',
            class: 'wk-art-row-btn',
            onclick: () => {
              manualPeerMap.set(`${envId}:${threadId}`, { envId: cEnv, threadId: cTid });
              renderPeerPane();
            },
          }, el('div', { class: 'wk-flex1' },
            el('div', {}, stripDeliveryPrefix(item.title)),
            el('p', {}, `${item.project || '未分类'} · ${resolveEnvLabel(cEnv, item)} · ${stateLabel(item)}`))),
          statusBadge(item));
      })));
  }

  function renderInspector({ requestedTurn = null, forceDiffRender = false, fromPoll = false } = {}) {
    syncLayoutChrome();
    renderMast();
    if (!panelOpen) {
      peerSession.hide();
      return;
    }
    const tabBtn = (id, label, iconName) => el('button', {
      type: 'button',
      class: `wk-tab${tab === id ? ' is-chosen' : ''}`,
      'aria-pressed': String(tab === id),
      onclick: () => openSide(id),
    }, icon(iconName), label);

    tabsEl.replaceChildren(
      tabBtn('diff', '改动', 'file-diff'),
      tabBtn('task', '委托', 'list-checks'),
      tabBtn('art', '产物', 'files'),
      el('span', { class: 'wk-flex1' }),
      activeThreadId ? el('button', {
        type: 'button',
        class: `wk-ib${tab === 'peer' ? ' is-active' : ''}`,
        title: tab === 'peer' ? '切回改动' : '并排看复核 / 旁览会话',
        'aria-label': '并排复核',
        'aria-pressed': String(tab === 'peer'),
        onclick: () => openSide(tab === 'peer' ? 'diff' : 'peer'),
      }, icon('columns-2')) : null,
      el('button', {
        type: 'button',
        class: 'wk-ib',
        title: '收起侧栏',
        'aria-label': '收起侧栏',
        onclick: () => setSide(false),
      }, icon('x')));

    const scrollKey = `${activeEnvId}:${activeThreadId}:${tab}`;
    const restoreTop = fromPoll ? detailEl.scrollTop : restoreScrollTop(scrollKey);

    if (tab !== 'peer') peerSession.hide();
    if (tab === 'diff') {
      detailEl.classList.remove('is-peer-pane');
      const { t, envId, threadId } = resolveFocusMeta();
      void diffPane.show({
        envId,
        threadId,
        title: t?.title || '',
        turn: requestedTurn,
        restoreScrollTop: restoreTop,
        forceRender: forceDiffRender || !fromPoll,
      });
    } else if (tab === 'task') {
      const sig = JSON.stringify(deliveriesList());
      if (!fromPoll || sig !== lastDeliveriesSig) {
        lastDeliveriesSig = sig;
        renderTaskPane(restoreTop);
      }
    } else if (tab === 'art') {
      if (!fromPoll) void renderArtPane(restoreTop);
    } else if (tab === 'peer') {
      renderPeerPane();
    }
  }

  function setSide(open) {
    saveScrollTop();
    panelOpen = Boolean(open);
    if (!panelOpen) peerSession.hide();
    renderMast();
    renderInspector({ forceDiffRender: panelOpen });
    if (compactMql.matches && panelOpen) {
      tabsEl.querySelector('.wk-tab.is-chosen, button')?.focus({ preventScroll: true });
    }
  }

  function openSide(destTab, { turn = null } = {}) {
    saveScrollTop();
    if (destTab) tab = destTab;
    panelOpen = true;
    if (compactMql.matches && mediumMql.matches) setDrawer(false);
    renderMast();
    renderInspector({ requestedTurn: turn, forceDiffRender: true });
    if (compactMql.matches) {
      tabsEl.querySelector('.wk-tab.is-chosen, button')?.focus({ preventScroll: true });
    }
  }

  function toggleSide() {
    setSide(!panelOpen);
  }

  function toggleNav() {
    if (mediumMql.matches) setDrawer(!drawerOpen);
    else {
      hideNavDesktop = !hideNavDesktop;
      syncLayoutChrome();
      applySavedRightWidth();
      renderMast();
    }
  }

  function selectThread(envId, threadId, { destTab = '', turn = null } = {}) {
    const bare = bareId(threadId, envId);
    const t = findThread(envId, bare);
    const effEnv = envId || threadEnvId(t);
    if (!bare || !effEnv) return;
    saveScrollTop();
    ambiguousTarget = null;
    stayOnOverview = false;
    const changed = effEnv !== activeEnvId || bare !== activeThreadId;
    activeEnvId = effEnv;
    activeThreadId = bare;
    setDrawer(false);
    if (destTab) {
      tab = destTab;
      panelOpen = true;
    } else if (compactMql.matches) {
      panelOpen = false;
    }
    if (changed) diffPane.reset();
    renderNav();
    renderMainSession();
    renderInspector({ requestedTurn: turn, forceDiffRender: true });
    emitFocus();
    if (compactMql.matches && !panelOpen) mainSession.focus?.();
  }

  function openModal(title, buildBody, kind = '') {
    closeDialog();
    dialogEl.dataset.wkModal = kind || '';
    const head = el('div', { class: 'wk-row wk-dhead' },
      el('h2', { class: 'wk-flex1', id: 'wk-dialog-title' }, title),
      el('button', { type: 'button', class: 'wk-ib', title: '关闭', 'aria-label': '关闭对话框', onclick: () => closeDialog() }, icon('x')));
    const body = el('div', { class: 'wk-dbody' });
    buildBody(body);
    dialogEl.replaceChildren(head, body);
    dialogEl.showModal();
    dialogEl.querySelector('[data-wk-autofocus]')?.focus();
  }

  function renderThreadOptionRow(t) {
    const tEnv = threadEnvId(t);
    const tBare = bareId(t.thread_id, tEnv);
    const hostLabel = resolveEnvLabel(tEnv, t);
    const titleText = stripDeliveryPrefix(t.title || tBare.slice(0, 8));
    return el('button', {
      type: 'button',
      class: 'wk-opt',
      onclick: () => { closeDialog(); selectThread(tEnv, tBare); },
    },
    isDeliveryThread(t) ? sunGlyph() : blueGlyph(),
    el('span', { class: 'wk-ell wk-flex1' },
      titleText,
      el('small', {}, [t.project, hostLabel, t.branch].filter(Boolean).join(' · '))),
    statusBadge(t));
  }

  function showSearchDialog() {
    let searchTimer = 0;
    let searchSeq = 0;
    openModal('搜索会话', (body) => {
      const input = el('input', {
        class: 'wk-control',
        type: 'text',
        'data-wk-autofocus': '1',
        'aria-label': '搜索项目、会话或设备',
        placeholder: '输入项目、标题、分支或设备名…',
      });
      const resultsEl = el('div');

      function renderLocal(q) {
        const needle = q.trim().toLowerCase();
        const matches = allThreads().filter((t) => {
          if (!needle) return true;
          const hay = [t.title, t.project, resolveEnvLabel(threadEnvId(t), t), t.branch].join(' ').toLowerCase();
          return hay.includes(needle);
        });
        resultsEl.replaceChildren(...(matches.length
          ? matches.map(renderThreadOptionRow)
          : [el('p', { class: 'wk-muted' }, needle ? '本地列表没有匹配，正在搜历史记录…' : '暂无会话。')]));
        return matches;
      }

      input.addEventListener('input', () => {
        const q = input.value.trim();
        const local = renderLocal(q);
        clearTimeout(searchTimer);
        if (!q || isFixtureMode()) return;
        const seq = ++searchSeq;
        searchTimer = setTimeout(async () => {
          try {
            const res = await api(`/api/t3/search?q=${encodeURIComponent(q)}&limit=20`);
            if (seq !== searchSeq || !dialogEl.open) return;
            const seen = new Set(local.map((t) => `${threadEnvId(t)}:${bareId(t.thread_id, threadEnvId(t))}`));
            const merged = [...local];
            for (const m of res?.matches || []) {
              const mEnv = threadEnvId(m);
              const mBare = bareId(m.thread_id, mEnv);
              if (mEnv && mBare && !seen.has(`${mEnv}:${mBare}`)) {
                seen.add(`${mEnv}:${mBare}`);
                merged.push(m);
              }
            }
            resultsEl.replaceChildren(...(merged.length
              ? merged.map(renderThreadOptionRow)
              : [el('p', { class: 'wk-muted' }, '没有匹配的会话。')]));
          } catch {
            if (seq === searchSeq && !local.length) {
              resultsEl.replaceChildren(el('p', { class: 'wk-muted' }, '没有匹配的会话。'));
            }
          }
        }, 220);
      });

      body.append(input, resultsEl);
      renderLocal('');
    });
  }

  function prepareSession({ agent, model }) {
    if (newDraft?.prompt || newDraft?.attempt) {
      toast('已有未提交的会话，保留原草稿和助手');
      showNewThreadDialog();
      return;
    }
    const current = knownAgents().find(a => a.id === agent);
    if (!snap?.kettu_online || !current || (model && !current.models?.some(m => m.id === model))) {
      toast('所选助手或模型暂不可用，未改派', 'error');
      return;
    }
    newDraft = null;
    showNewThreadDialog('', { agent, model });
  }

  function showNewThreadDialog(initialProject = '', assistant = null) {
    const knownProjects = (() => {
      const set = new Set([...DEFAULT_PROJECTS, '随手对话']);
      for (const p of snap?.projects || []) if (p?.project) set.add(p.project);
      return [...set];
    })();
    const envChoices = [];
    if (snap?.environment?.id) envChoices.push({ id: snap.environment.id, label: snap.environment.label || 'Mac Studio · Kettu' });
    for (const p of snap?.peers || []) {
      if (p?.connected && p?.environment_id && !envChoices.some((e) => e.id === p.environment_id)) {
        envChoices.push({ id: p.environment_id, label: p.label || p.environment_id });
      }
    }
    const agents = knownAgents();
    const defaultEnv = snap?.kettu_online ? 'kettu-studio' : (activeEnvId || envChoices[0]?.id || '');

    const draft = newDraft ??= {
      project: initialProject || knownProjects[0] || '箱庭',
      environment_id: defaultEnv,
      agent: assistant?.agent || (agents.some((a) => a.id === 'antigravity') ? 'antigravity' : (agents[0]?.id || '')),
      model: assistant?.model || '',
      worktree: true,
      prompt: '',
      attempt: null,
      submitting: false,
      uncertain: false,
      reconciling: false,
      reconciled: false,
      reconcileMatches: [],
    };
    if (initialProject && !draft.uncertain) draft.project = initialProject;
    if (!knownProjects.includes(draft.project)) knownProjects.push(draft.project);

    openModal('新会话', (body) => {
      const projSelect = el('select', { class: 'wk-form-select', 'aria-label': '选择项目' },
        ...knownProjects.map((name) => {
          const opt = el('option', { value: name }, name);
          if (name === draft.project) opt.selected = true;
          return opt;
        }));
      projSelect.addEventListener('change', () => { draft.project = projSelect.value; });

      const envSelect = envChoices.length ? el('select', { class: 'wk-form-select', 'aria-label': '选择设备' },
        ...envChoices.map((ev) => {
          const opt = el('option', { value: ev.id }, ev.label);
          if (ev.id === draft.environment_id) opt.selected = true;
          return opt;
        })) : null;
      envSelect?.addEventListener('change', () => { draft.environment_id = envSelect.value; });

      const agentSelect = agents.length ? el('select', { class: 'wk-form-select', 'aria-label': '选择 Agent' },
        ...agents.map((a) => {
          const opt = el('option', { value: a.id }, a.name || a.id);
          if (a.id === draft.agent) opt.selected = true;
          return opt;
        })) : null;

      const modelSelect = agents.length ? el('select', { class: 'wk-form-select', 'aria-label': '选择模型' }) : null;
      const syncModelOptions = () => {
        if (!modelSelect) return;
        const ag = agents.find((a) => a.id === draft.agent) || agents[0];
        const models = Array.isArray(ag?.models) ? ag.models : [];
        if (!models.some((m) => m.id === draft.model)) {
          const prefer = models.find((m) => m.id === 'gemini-4-neon') || models[0];
          draft.model = prefer?.id || '';
        }
        modelSelect.replaceChildren(
          ...(models.length
            ? models.map((m) => {
                const opt = el('option', { value: m.id }, m.name || m.id);
                if (m.id === draft.model) opt.selected = true;
                return opt;
              })
            : [el('option', { value: '' }, '默认模型')]),
        );
        modelSelect.hidden = models.length === 0;
      };
      syncModelOptions();
      agentSelect?.addEventListener('change', () => {
        draft.agent = agentSelect.value;
        draft.model = '';
        syncModelOptions();
      });
      modelSelect?.addEventListener('change', () => { draft.model = modelSelect.value; });

      const wtCheck = el('input', { type: 'checkbox' });
      wtCheck.checked = draft.worktree;
      wtCheck.addEventListener('change', () => { draft.worktree = wtCheck.checked; });

      const promptInput = el('textarea', {
        class: 'wk-control',
        rows: '4',
        'data-wk-autofocus': '1',
        'aria-label': '会话任务说明',
        placeholder: '想推进什么？写清楚目标、范围或需要检查的问题…',
      });
      promptInput.value = draft.prompt;
      promptInput.addEventListener('input', () => { draft.prompt = promptInput.value; });

      const reqId = draft.attempt?.payload?.initial_message_id || '';
      const deviceLabel = draft.attempt?.deviceLabel
        || envChoices.find((ev) => ev.id === draft.environment_id)?.label
        || draft.environment_id
        || '原设备';
      const matches = Array.isArray(draft.reconcileMatches) ? draft.reconcileMatches : [];

      const statusText = draft.submitting
        ? `正在向「${deviceLabel}」提交开单，请勿重复操作…`
        : draft.reconciling
          ? `正在刷新「${deviceLabel}」列表核对结果…`
          : draft.uncertain
            ? (draft.reconciled
              ? (matches.length
                ? `在「${deviceLabel}」列表中核对到 ${matches.length} 条新建同项目会话（请求号 ${reqId}），请先打开确认。`
                : `已核对「${deviceLabel}」当前列表，暂未看到此单（请求号 ${reqId}）。确认未建出后可用原号补发或重置草稿。`)
              : `上次开单结果不明（请求号 ${reqId}），可能已在「${deviceLabel}」建出。请先点「刷新核对列表」确认，勿直接盲重发或改派小夏。`)
            : '';

      const statusNote = el('p', { class: 'wk-small', role: 'status', hidden: !statusText }, statusText);

      const matchRow = draft.uncertain && draft.reconciled && matches.length
        ? el('div', { class: 'wk-review-actions' }, ...matches.map((item) => {
            const mEnv = threadEnvId(item);
            const mTid = bareId(item.thread_id, mEnv);
            return el('button', {
              type: 'button',
              class: 'wk-secondary',
              onclick: () => {
                newDraft = null;
                closeDialog();
                selectThread(mEnv, mTid);
              },
            }, `打开核对到的「${stripDeliveryPrefix(item.title || mTid)}」`);
          }))
        : null;

      let reconcileBtn = null;
      let submitBtn = null;
      let xiaBtn = null;
      let resetBtn = null;

      const syncDialogControls = () => {
        const busy = draft.submitting || draft.reconciling;
        const locked = busy || draft.uncertain;
        for (const ctrl of [projSelect, envSelect, agentSelect, modelSelect, wtCheck, promptInput]) if (ctrl) ctrl.disabled = locked;
        if (xiaBtn) xiaBtn.disabled = locked;
        if (resetBtn) resetBtn.disabled = busy;
        if (reconcileBtn) reconcileBtn.disabled = busy;
        if (submitBtn) submitBtn.disabled = busy;
      };

      const startRequest = async () => {
        if (draft.submitting || draft.reconciling) return;
        const text = draft.prompt.trim();
        if (!text) { promptInput.focus(); return; }
        if (!draft.attempt) {
          const eid = draft.environment_id || snap?.environment?.id || envChoices[0]?.id || '';
          if (!eid) { toast('暂时没读到可用设备，请先刷新总览', 'error'); return; }
          const label = envChoices.find((ev) => ev.id === eid)?.label || eid;
          const beforeIds = new Set(allThreads().filter((t) => threadEnvId(t) === eid).map((t) => bareId(t.thread_id, eid)));
          draft.attempt = {
            deviceLabel: label,
            beforeIds,
            payload: {
              project: draft.project,
              environment_id: eid,
              ...(draft.agent ? { agent: draft.agent, provider: draft.agent } : {}),
              ...(draft.model ? { model: draft.model } : {}),
              prompt: text,
              worktree: draft.worktree,
              initial_message_id: crypto.randomUUID(),
            },
          };
        }
        draft.submitting = true;
        draft.reconciled = false;
        draft.reconcileMatches = [];
        statusNote.hidden = false;
        statusNote.textContent = `正在向「${draft.attempt.deviceLabel}」提交开单，请勿重复操作…`;
        if (submitBtn) submitBtn.textContent = '正在开单…';
        syncDialogControls();
        try {
          const res = await post('/api/t3/threads/start', draft.attempt.payload);
          if (!res?.thread_id) throw new Error('开单回执缺少会话编号');
          const targetEnv = res.environment_id || draft.attempt.payload.environment_id;
          const targetTid = bareId(res.thread_id, targetEnv);
          newDraft = null;
          if (dialogEl.open && dialogEl.dataset.wkModal === 'new-thread') closeDialog();
          toast(`已在「${res.project || draft.project}」启动${targetEnv === 'kettu-studio' ? ' Kettu ' : ''}会话`);
          await handleRefresh();
          selectThread(targetEnv, targetTid);
        } catch (err) {
          const rejected = err?.accepted === false && !err?.uncertain && !err?.conflict;
          draft.submitting = false;
          draft.uncertain = !rejected;
          draft.reconciled = false;
          draft.reconcileMatches = [];
          if (rejected) draft.attempt = null;
          toast(err?.message || '启动新会话失败', 'error');
          if (dialogEl.open && dialogEl.dataset.wkModal === 'new-thread') showNewThreadDialog();
        }
      };

      const reconcileUncertain = async () => {
        if (draft.submitting || draft.reconciling || !draft.attempt) return;
        draft.reconciling = true;
        statusNote.hidden = false;
        statusNote.textContent = `正在刷新「${draft.attempt.deviceLabel}」列表核对结果…`;
        syncDialogControls();
        try {
          await handleRefresh();
        } catch {
          // 刷新报错也允许基于当前已知快照更新核对状态
        }
        const targetEnv = draft.attempt.payload.environment_id;
        const proj = draft.attempt.payload.project;
        const beforeIds = draft.attempt.beforeIds || new Set();
        const promptHead = String(draft.attempt.payload.prompt || '').split('\n')[0].trim().slice(0, 16);
        const addedOnEnv = allThreads().filter((t) => threadEnvId(t) === targetEnv && !beforeIds.has(bareId(t.thread_id, targetEnv)));
        const matched = addedOnEnv.filter((t) => t.project === proj && (!promptHead || !t.title || String(t.title).includes(promptHead) || promptHead.includes(String(t.title))));
        draft.reconcileMatches = matched.length ? matched : addedOnEnv.filter((t) => t.project === proj).slice(0, 3);
        draft.reconciling = false;
        draft.reconciled = true;
        if (dialogEl.open && dialogEl.dataset.wkModal === 'new-thread') showNewThreadDialog();
      };

      // 结果不明时隐藏“委托小夏”，防止把同一张未确认的单子改派小夏；未核对前也不放盲重发按钮
      if (!draft.uncertain) {
        xiaBtn = el('button', {
          type: 'button',
          class: 'wk-secondary',
          onclick: () => {
            if (draft.submitting || draft.uncertain) return;
            const text = draft.prompt.trim();
            const proj = draft.project || '箱庭';
            closeDialog();
            askNijikaGeneral({
              project: proj,
              title: `新委托 · ${proj}`,
              prompt: text ? `帮我安排推进「${proj}」：${text}` : `想在「${proj}」新开一条任务，请先和我确认需求：`,
            });
          },
        }, sunGlyph(), '委托小夏');
      }

      if (draft.uncertain) {
        reconcileBtn = el('button', {
          type: 'button',
          class: draft.reconciled ? 'wk-secondary' : 'wk-primary',
          onclick: () => { void reconcileUncertain(); },
        }, draft.reconciling ? '正在核对…' : '刷新核对列表');

        resetBtn = el('button', {
          type: 'button',
          class: 'wk-secondary',
          onclick: () => {
            if (draft.submitting || draft.reconciling) return;
            newDraft = null;
            showNewThreadDialog();
          },
        }, '重置草稿');

        if (draft.reconciled && !matches.length) {
          submitBtn = el('button', {
            type: 'button',
            class: 'wk-primary',
            onclick: () => { void startRequest(); },
          }, '确认未建出，原号补发');
        }
      } else {
        submitBtn = el('button', {
          type: 'button',
          class: 'wk-primary',
          onclick: () => { void startRequest(); },
        }, draft.submitting ? '正在开单…' : '启动会话');
      }

      syncDialogControls();

      body.append(...[
        el('div', { class: 'wk-form-row' }, projSelect, envSelect, el('label', { class: 'wk-check-label' }, wtCheck, '独立分支')),
        agentSelect ? el('div', { class: 'wk-form-row' }, agentSelect, modelSelect) : null,
        promptInput,
        statusNote,
        matchRow,
        el('div', { class: 'wk-row' }, ...[
          xiaBtn,
          resetBtn,
          reconcileBtn,
          el('span', { class: 'wk-flex1' }),
          submitBtn,
        ].filter(Boolean)),
      ].filter(Boolean));
    }, 'new-thread');
  }

  function showOverviewDialog() {
    openModal('会话总览与设备', (body) => {
      const threads = allThreads();
      const provs = Array.isArray(snap?.pool?.providers) ? snap.pool.providers : [];
      const peers = Array.isArray(snap?.peers) ? snap.peers : [];
      const completedCount = threads.filter((t) => t.status === 'completed' && !t.settled && !t.pinned).length;

      if (openDeliverables.length) {
        body.append(
          el('h3', {}, `待审与待采纳交付 (${openDeliverables.length})`),
          ...openDeliverables.map((d) => {
            const did = Number(d.deliverableId || d.id || 0);
            const unreviewed = !d.canMerge;
            return el('div', { class: 'wk-art-row', 'data-overview-deliverable-id': String(did) },
              icon(d.canMerge ? 'circle-check' : 'circle-alert', d.canMerge ? 'wk-pass' : 'wk-hot'),
              el('div', { class: 'wk-flex1' },
                el('div', {}, `${d.project} · ${d.taskTitle || d.title}`),
                el('p', {}, d.mergeBlockReason || d.stateWords || '')),
              unreviewed && d.canRequestReview ? el('button', {
                type: 'button',
                class: 'wk-secondary',
                disabled: requestingReviewIds.has(did),
                onclick: () => { void triggerQuickReview(d); },
              }, requestingReviewIds.has(did) ? '排审中…' : (d.reviewRequestedAt ? '再次排审' : '请求复查')) : null,
              el('button', {
                type: 'button',
                class: 'wk-textlink',
                onclick: () => { closeDialog(); openDeliverableCard(d); },
              }, '查看', icon('arrow-up-right')));
          }),
        );
      }

      if (provs.length) {
        body.append(el('h3', {}, '账号顺位池'),
          el('div', { class: 'wk-pool-row' }, ...provs.map((p) => el('span', { class: 'wk-pool-pill' },
            el('span', { class: `wk-dot ${p.state === 'cooling' ? 'is-wait' : 'is-online'}` }),
            `${p.label || p.provider}${p.state === 'cooling' && p.cooldown_remaining ? ` · 冷却 ${p.cooldown_remaining}` : ` · 今日 ${p.today_ok || 0}`}`))));
      }

      if (completedCount > 0) {
        const settleBtn = el('button', {
          type: 'button',
          class: 'wk-secondary',
          onclick: async () => {
            settleBtn.disabled = true;
            try {
              const res = await post('/api/t3/threads/settle-completed', { environment_id: '' });
              toast(res.settled ? `已收尾 ${res.settled} 条已完成会话` : '没有可收尾的会话');
              closeDialog();
              await handleRefresh();
            } catch (err) {
              toast(err?.message || '批量收尾失败', 'error');
              settleBtn.disabled = false;
            }
          },
        }, `收尾已完成 (${completedCount})`);
        body.append(el('div', { class: 'wk-review-actions' }, settleBtn));
      }

      const buckets = [
        ['等你答复', threads.filter((t) => statusStateOf(t) === 'waiting')],
        ['运行中', threads.filter((t) => statusStateOf(t) === 'running')],
        ['其他会话', threads.filter((t) => !['waiting', 'running'].includes(statusStateOf(t)))],
      ];
      for (const [label, list] of buckets) {
        if (!list.length) continue;
        body.append(el('h3', {}, `${label} (${list.length})`), ...list.map(renderThreadOptionRow));
      }
      if (!threads.length) body.append(el('p', { class: 'wk-muted' }, snap?.detail || '暂时没有会话记录。'));
    }, 'overview');
  }

  function askNijikaGeneral(input = '') {
    const opts = typeof input === 'string' ? { prompt: input } : (input || {});
    const prompt = String(opts.prompt || '');
    const proj = String(opts.project || '').trim();
    const title = String(opts.title || (proj ? `新委托 · ${proj}` : '工坊')).trim();
    onAskNijika?.({
      detached: true,
      project: proj,
      prompt,
      title,
      context: proj ? `工坊新开委托 · 项目「${proj}」（与当前浏览会话独立）` : '工坊新事项委托（不绑定当前会话）',
      summary: prompt,
    });
  }

  function toggleDeskTheme() {
    const next = root.classList.contains('is-dark') ? 'light' : 'dark';
    saveDeskSkin(next === hostSpaceSkin() ? '' : next);
    syncTheme();
    renderNav();
  }

  function resolveRequestedTarget(preferredEnvId = '', preferredThreadId = '') {
    const reqEnv = String(preferredEnvId || '').trim();
    const reqBare = bareId(preferredThreadId, reqEnv || primaryEnvId());
    if (!reqBare) return;
    ambiguousTarget = null;
    if (reqEnv) {
      activeEnvId = reqEnv;
      activeThreadId = reqBare;
      return;
    }
    const hits = allThreads().filter((t) => bareId(t.thread_id) === reqBare);
    if (hits.length > 1) {
      ambiguousTarget = { threadId: reqBare, candidates: hits };
      activeEnvId = '';
      activeThreadId = '';
      return;
    }
    if (hits.length === 1) {
      activeEnvId = threadEnvId(hits[0]);
      activeThreadId = reqBare;
      return;
    }
    const primary = primaryEnvId();
    if (!multiHostActive() && primary) {
      activeEnvId = primary;
      activeThreadId = reqBare;
      return;
    }
    ambiguousTarget = { threadId: reqBare, candidates: [] };
    activeEnvId = '';
    activeThreadId = '';
  }

  function setSnapshot(nextSnap, { preferredEnvId = '', preferredThreadId = '', preferredProject = '', overview = false } = {}) {
    const prevKey = `${activeEnvId}:${activeThreadId}`;
    const prevAmbig = ambiguousTarget?.threadId || '';
    snap = nextSnap;
    for (const t of allThreads()) {
      const tEnv = threadEnvId(t);
      const tBare = bareId(t.thread_id, tEnv);
      if (tEnv && tBare) {
        knownThreads.set(`${tEnv}:${tBare}`, t);
        metaErrors.delete(`${tEnv}:${tBare}`);
      }
    }

    if (overview && !preferredThreadId && !preferredProject) {
      ambiguousTarget = null;
      activeThreadId = '';
      if (preferredEnvId) activeEnvId = String(preferredEnvId).trim();
      stayOnOverview = true;
    } else if (preferredThreadId) {
      stayOnOverview = false;
      resolveRequestedTarget(preferredEnvId, preferredThreadId);
    } else if (ambiguousTarget?.threadId) {
      stayOnOverview = false;
      resolveRequestedTarget('', ambiguousTarget.threadId);
    } else if (preferredProject) {
      stayOnOverview = false;
      const hit = allThreads().find((t) => t.project === preferredProject && !t.settled)
        || allThreads().find((t) => t.project === preferredProject);
      if (hit) {
        ambiguousTarget = null;
        activeEnvId = threadEnvId(hit);
        activeThreadId = bareId(hit.thread_id, activeEnvId);
      }
    } else if (!activeThreadId && !ambiguousTarget && !stayOnOverview) {
      const list = visibleThreads();
      const pick = list.find((t) => statusStateOf(t) === 'waiting')
        || list.find((t) => statusStateOf(t) === 'running')
        || list.find((t) => !t.settled)
        || list[0];
      if (pick) {
        activeEnvId = threadEnvId(pick);
        activeThreadId = bareId(pick.thread_id, activeEnvId);
      }
    }

    const nextKey = `${activeEnvId}:${activeThreadId}`;
    const sameTarget = prevKey === nextKey && !ambiguousTarget && !prevAmbig;
    if (!sameTarget && nextKey !== prevKey) diffPane.reset();

    syncTheme();
    renderNav();
    if (visible) {
      renderMainSession();
      renderInspector({ fromPoll: sameTarget, forceDiffRender: !sameTarget });
    } else {
      renderMast();
    }
    emitFocus();
  }

  function reveal(opts = {}) {
    visible = true;
    syncTheme();
    applySavedRightWidth();
    void refreshDeliverables();
    if (typeof requestAnimationFrame === 'function') requestAnimationFrame(() => applySavedRightWidth());
    if (opts.snap) {
      setSnapshot(opts.snap, {
        preferredEnvId: opts.envId || '',
        preferredThreadId: opts.threadId || '',
        preferredProject: opts.project || '',
        overview: Boolean(opts.overview),
      });
      return;
    }
    if (opts.overview && !opts.threadId && !opts.project) {
      if (opts.envId) activeEnvId = String(opts.envId).trim();
      returnToOverview();
      return;
    }
    if (opts.threadId) {
      if (opts.envId) {
        selectThread(opts.envId, opts.threadId);
      } else {
        setSnapshot(snap, { preferredThreadId: opts.threadId });
      }
      return;
    }
    renderNav();
    renderMainSession();
    renderInspector({ fromPoll: false, forceDiffRender: true });
    emitFocus();
  }

  function hide() {
    visible = false;
    setDrawer(false);
    closeDialog();
    mainSession.hide();
    peerSession.hide();
  }

  function quoteSelection() {
    if (!visible) return false;
    if (panelOpen && tab === 'diff' && diffPane.quoteSelection()) return true;
    if (panelOpen && tab === 'peer' && peerSession.quoteSelection()) return true;
    const sel = window.getSelection?.();
    if (sel && !sel.isCollapsed && sel.rangeCount) {
      const node = sel.getRangeAt(0).commonAncestorContainer;
      const elNode = node.nodeType === 1 ? node : node.parentElement;
      if (elNode && detailEl.contains(elNode)) {
        const text = sel.toString().trim();
        if (text) {
          const { envId, threadId } = resolveFocusMeta();
          buildQuotePayload({
            envId,
            threadId,
            text: text.slice(0, 600),
            label: tab === 'task' ? '小夏委托选段' : '工坊产物选段',
          });
          return true;
        }
      }
    }
    return Boolean(mainSession.quoteSelection());
  }

  function dismissLayer() {
    if (dialogEl.open) {
      closeDialog();
      return true;
    }
    if (mainSession.dismissLayer?.() || peerSession.dismissLayer?.()) return true;
    if (drawerOpen && mediumMql.matches) {
      setDrawer(false);
      return true;
    }
    if (panelOpen && compactMql.matches) {
      setSide(false);
      return true;
    }
    return false;
  }

  function readSavedRightWidth() {
    try {
      const n = Number(localStorage.getItem(DESK_RIGHT_WIDTH_KEY));
      return Number.isFinite(n) && n >= 350 ? Math.round(n) : 0;
    } catch {
      return 0;
    }
  }

  function saveRightWidth(px) {
    try {
      if (Number.isFinite(px) && px >= 350) localStorage.setItem(DESK_RIGHT_WIDTH_KEY, String(Math.round(px)));
    } catch { /* ignore */ }
  }

  function clampRightWidth(px) {
    const available = root.clientWidth - (hideNavDesktop || mediumMql.matches ? 0 : navEl.offsetWidth) - 20;
    return Math.max(350, Math.min(Math.round(px), Math.max(350, available - 424)));
  }

  function applySavedRightWidth() {
    if (mediumMql.matches) {
      root.style.removeProperty('--wk-right-size');
      return;
    }
    const saved = readSavedRightWidth();
    if (!saved || !root.clientWidth) return;
    root.style.setProperty('--wk-right-size', `${clampRightWidth(saved)}px`);
  }

  function resizeRight(px) {
    const clamped = clampRightWidth(px);
    root.style.setProperty('--wk-right-size', `${clamped}px`);
    return clamped;
  }

  gutterEl.addEventListener('pointerdown', (e) => {
    gutterEl.setPointerCapture?.(e.pointerId);
    let lastWidth = 0;
    const onMove = (m) => { lastWidth = resizeRight(root.getBoundingClientRect().right - m.clientX - 9); };
    const onUp = () => {
      gutterEl.removeEventListener('pointermove', onMove);
      gutterEl.removeEventListener('lostpointercapture', onUp);
      gutterEl.removeEventListener('pointerup', onUp);
      if (lastWidth) saveRightWidth(lastWidth);
    };
    gutterEl.addEventListener('pointermove', onMove);
    gutterEl.addEventListener('lostpointercapture', onUp);
    gutterEl.addEventListener('pointerup', onUp);
  });

  gutterEl.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      e.preventDefault();
      e.stopPropagation();
      saveRightWidth(resizeRight(inspectorEl.offsetWidth + (e.key === 'ArrowLeft' ? 24 : -24)));
    }
  });

  const onKeyDown = (e) => {
    if (!visible || !root.isConnected || dialogEl.open || document.querySelector('.sp-wa[role="dialog"]') || isImeEvent(e) || isImeProtected(e)) return;
    const typing = isTypingTarget(e.target) || isTypingTarget(document.activeElement);
    if (isBareEscape(e)) {
      if (drawerOpen && mediumMql.matches) {
        e.preventDefault();
        e.stopPropagation();
        setDrawer(false);
        return;
      }
      if (panelOpen && compactMql.matches) {
        e.preventDefault();
        e.stopPropagation();
        setSide(false);
        return;
      }
      return;
    }
    if (e.altKey && !e.metaKey && !e.ctrlKey && e.code === 'KeyN') {
      e.preventDefault();
      showNewThreadDialog();
      return;
    }
    if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key.toLowerCase() === 'c' && (getBinding('global.chat') || 'mod+k').toLowerCase() !== 'c') {
      if (quoteSelection()) {
        e.preventDefault();
        return;
      }
      if (activeThreadId && activeEnvId) {
        e.preventDefault();
        buildQuotePayload({ envId: activeEnvId, threadId: activeThreadId, label: '当前会话' });
      } else {
        e.preventDefault();
        askNijikaGeneral();
      }
    }
  };

  const onAppearanceChange = () => syncTheme();
  const onResourceChanged = (e) => {
    if (visible && e?.detail?.collection === 'deliverables') void refreshDeliverables();
  };
  const onResize = () => {
    if (!mediumMql.matches && drawerOpen) drawerOpen = false;
    syncLayoutChrome();
    applySavedRightWidth();
    renderMast();
  };

  if (typeof document !== 'undefined') document.addEventListener('keydown', onKeyDown);
  if (typeof window !== 'undefined') {
    window.addEventListener('hk-space-appearance-change', onAppearanceChange);
    window.addEventListener('hakoniwa:resource-changed', onResourceChanged);
    window.addEventListener('resize', onResize);
  }
  syncTheme();
  syncLayoutChrome();
  renderNav();
  renderMast();

  return {
    root,
    reveal,
    hide,
    setSnapshot,
    prepareSession,
    selectThread,
    quoteSelection,
    dismissLayer,
    focus: () => mainSession.focus?.(),
    getFocus: () => {
      const meta = resolveFocusMeta();
      return meta.threadId ? { envId: meta.envId, threadId: meta.threadId, thread: meta.t, envLabel: meta.envLabel } : null;
    },
    getCurrentTarget: () => ({
      envId: activeEnvId,
      threadId: activeThreadId,
      overview: Boolean(stayOnOverview && !activeThreadId),
    }),
    dispose() {
      if (disposed) return;
      disposed = true;
      imeCancelCleanup();
      if (typeof document !== 'undefined') document.removeEventListener('keydown', onKeyDown);
      if (typeof window !== 'undefined') {
        window.removeEventListener('hk-space-appearance-change', onAppearanceChange);
        window.removeEventListener('hakoniwa:resource-changed', onResourceChanged);
        window.removeEventListener('resize', onResize);
      }
      mainSession.dispose?.();
      peerSession.dispose?.();
      diffPane.reset();
    },
  };
}
