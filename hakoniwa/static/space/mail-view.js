// 箱庭新空间 · 专门邮箱界面（mail-view.js · 箱庭邮局 v3 全量重做）
// 三栏桌面工作室（204px 左轨视图与多账号 + 344px 会话/平台聚合流 + 阅读台），响应式平滑降级至平板与 390px 手机单栏下钻；
// 内置智能门卫「读过即筛」、平台自动聚合簇（煤炉/佩佩等一键折叠与归档）、智能自适应高度暗/亮 HTML 渲染、
// 超长会话中间折叠、可折叠 44px 快回胶囊、多选批量悬浮条、护盾抽屉与完整键盘流。

import { confirmDialog, el, api, clock, toast } from '../lib.js';
import { applyHeldAction, requestThreadList } from './mail-held-action.js';
import { spIcon } from './space-icons.js';
import { bodyText, wrote } from '../views/mailbox.js';
import { extractMailLinks, shouldAutoHtml } from '../views/os-app-mail.js';
import { isFixtureMode } from './space-api.js';
import { openCellarSheet, openFinanceCreateDialog } from './cellar-dialog.js';
import {
  buildIcsCard,
  buildPhishingBanner,
  buildPlainBodyWithFold,
  buildSafeMailReader,
  buildSummaryStrip,
  confirmExternalLink,
  fmtMailMoney,
  formatThreadSnippet,
  rowFinancePrefix,
} from './mail-reader.js';
import {
  buildComposerForm,
  buildForwardSeed,
  buildReplyAllSeed,
} from './mail-compose.js';
import {
  ROUTE_LABELS,
  buildClusterRow,
  buildScreenerBar,
  highlightNodes,
  isLightStage,
  openAccountEditPopover,
  openShieldDrawer,
  openShortcutsModal,
  timeGroupLabel,
} from './mail-studio.js';
import { FIXTURE, FIXTURE_ACCOUNT, fixtureMatchesTab } from './mail-fixture.js';

const post = (path, body) => api(path, {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body || {}),
});

const CORE_VIEWS = [
  { id: 'todo', label: '值得看', icon: 'inbox' },
  { id: 'unread', label: '未读', icon: 'mailUnread' },
  { id: 'waiting', label: '等回复', icon: 'clock' },
  { id: 'snoozed', label: '已延后', icon: 'moon' },
];

const SMART_VIEWS = [
  { id: 'bundle', label: '自动聚合', icon: 'layers' },
  { id: 'finance', label: '账单物流', icon: 'wallet' },
  { id: 'school', label: '学校日程', icon: 'graduationCap' },
  { id: 'archived_noise', label: '分流存档', icon: 'folderArchive' },
  { id: 'sent', label: '已发送', icon: 'send' },
  { id: 'spam', label: '垃圾箱', icon: 'shield' },
  { id: 'all', label: '全部收件', icon: 'mail' },
];

const ALL_VIEW_META = new Map([...CORE_VIEWS, ...SMART_VIEWS].map((v) => [v.id, v]));
const CLIENT_TTL_MS = 60_000;
const PAGE_SIZE = 60;


function shownAddrs(list) {
  return (list || []).map((a) => String(a).replace(/^"([^"]*)"\s*</, '$1 <')).join('、');
}

function ago(iso) {
  const t = new Date(iso).getTime();
  if (!Number.isFinite(t)) return '';
  const min = Math.floor((Date.now() - t) / 60_000);
  if (min < 1) return '刚刚';
  if (min < 60) return `${min} 分钟前`;
  if (min < 24 * 60) return `${Math.floor(min / 60)} 小时前`;
  return clock(iso);
}

function formatSnoozeLabel(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (!Number.isFinite(d.getTime())) return '';
  return d.toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false });
}

function formatWaitingBadge(t) {
  if (!t?.waiting_reply_since) return '';
  if (!t.waiting_reply_due) return '等回复';
  const diffMs = new Date(t.waiting_reply_due).getTime() - Date.now();
  const days = Math.ceil(diffMs / 86_400_000);
  if (days <= 0) return `已逾期 ${Math.max(1, Math.abs(days))} 天`;
  return `等回复 · 还剩 ${days} 天`;
}

async function fetchThreads({
  held = null, account = 'all', q = '', tab = 'todo', fresh = false,
  unreadOnly = false, hasAttachment = false, domain = '', grouped = false, offset = 0, limit = PAGE_SIZE,
} = {}) {
  if (isFixtureMode()) {
    const scopeOk = (t) => account === 'all' || !account || t.account === account;
    const allScoped = FIXTURE.threads.filter(scopeOk);
    const perAcctUnread = {};
    for (const a of FIXTURE.accounts) {
      perAcctUnread[a.email] = FIXTURE.threads.filter((t) => t.account === a.email && t.box === 'inbox' && t.unread && t.lane !== 'archive').length;
      a.unread_count = perAcctUnread[a.email];
    }
    const bundleItems = allScoped.filter((t) => fixtureMatchesTab(t, 'bundle', ''));
    const bundleDomains = new Set(bundleItems.map((t) => t.sender_domain));
    const counts = {
      todo: allScoped.filter((t) => fixtureMatchesTab(t, 'todo', '')).length,
      unread: allScoped.filter((t) => fixtureMatchesTab(t, 'unread', '')).length,
      waiting: allScoped.filter((t) => fixtureMatchesTab(t, 'waiting', '')).length,
      snoozed: allScoped.filter((t) => fixtureMatchesTab(t, 'snoozed', '')).length,
      bundle: bundleItems.length,
      bundle_platforms: bundleDomains.size,
      finance: allScoped.filter((t) => fixtureMatchesTab(t, 'finance', '')).length,
      school: allScoped.filter((t) => fixtureMatchesTab(t, 'school', '')).length,
      archived_noise: allScoped.filter((t) => fixtureMatchesTab(t, 'archived_noise', '')).length,
      all: allScoped.filter((t) => fixtureMatchesTab(t, 'all', '')).length,
      pending_outbox: FIXTURE.outbox.pending.length,
      shield_rules: FIXTURE.senderRoutes.length + FIXTURE.attentionRules.length,
    };
    const matched = allScoped.filter((t) => fixtureMatchesTab(t, tab, q, { unreadOnly, hasAttachment, domain }));
    const pageSlice = matched.slice(offset, offset + limit);

    let clusters = [];
    if (tab === 'bundle' && grouped && !domain && !q) {
      const byDom = new Map();
      for (const t of matched) {
        const g = byDom.get(t.sender_domain) || {
          domain: t.sender_domain,
          display_name: t.platform_name || t.sender_domain,
          thread_count: 0,
          message_count: 0,
          unread_count: 0,
          latest_at: t.date,
          latest_subject: t.subject,
          latest_snippet: t.snippet,
          route: 'bundle',
        };
        g.thread_count += 1;
        g.message_count += t.message_count || 1;
        if (t.unread) g.unread_count += 1;
        if (t.date > g.latest_at) { g.latest_at = t.date; g.latest_subject = t.subject; g.latest_snippet = t.snippet; }
        byDom.set(t.sender_domain, g);
      }
      clusters = [...byDom.values()].sort((a, b) => (b.unread_count - a.unread_count) || (b.thread_count - a.thread_count));
    }

    const aggregate = account === 'all' || !account;
    return {
      account: aggregate ? 'all' : account,
      kind: aggregate ? 'aggregate' : 'gmail',
      view: aggregate ? 'aggregate' : 'account',
      tab,
      counts,
      per_account_unread: perAcctUnread,
      clusters,
      has_more: matched.length > offset + limit,
      can_send: true,
      needs_reauth: false,
      error: '',
      cached: !fresh,
      source: 'local',
      primary: FIXTURE_ACCOUNT,
      accounts: FIXTURE.accounts.map((a) => ({ ...a })),
      unread_known: true,
      sync: {
        total: FIXTURE.accounts.length,
        oldest_sync: new Date(Date.now() - (fresh ? 0 : 3 * 60_000)).toISOString(),
        needs_reauth: [],
        never: [],
        errors: [],
      },
      ...(fresh ? { refresh: { ran: true, busy: false, new: 0, failed: [] } } : {}),
      ...(q ? { q, search_indexed: true, search_truncated: false, search_scanned: 0 } : {}),
      threads: pageSlice,
      messages: pageSlice,
    };
  }
  return requestThreadList(api, {
    held, account, q, tab, fresh, unreadOnly, hasAttachment, domain, grouped, offset, limit,
  });
}

async function fetchThreadDetail(threadKey, account = '', { showImages = false, messageId = '' } = {}) {
  if (isFixtureMode()) {
    const wantKey = String(threadKey || '').trim();
    const wantMid = String(messageId || '').trim();
    const wantAcct = account && account !== 'all' ? String(account).trim().toLowerCase() : '';
    const hit = FIXTURE.threads.find((t) => {
      if (wantAcct && String(t.account || '').toLowerCase() !== wantAcct) return false;
      if (wantKey && (t.thread_key === wantKey || t.id === wantKey || t.latest_msg_id === wantKey)) return true;
      if (wantMid && (t.id === wantMid || t.latest_msg_id === wantMid)) return true;
      return (t.timeline || []).some((m) => (wantKey && m.id === wantKey) || (wantMid && m.id === wantMid));
    });
    if (!hit) {
      throw new Error(wantAcct ? `在 ${account} 里找不到这封原信（可能已删除或尚未同步）` : '找不到这封原信（可能已删除或尚未同步）');
    }
    hit.reviewed = true;
    const msgs = (hit.timeline || []).map((m) => ({
      ...m,
      reply_to: m.from,
      has_remote_images: Boolean(m.has_remote_images),
      images_loaded: Boolean(m.has_remote_images && showImages),
    }));
    const matchedMsg = msgs.find((m) => (wantMid && m.id === wantMid) || (wantKey && m.id === wantKey));
    const domThreads = FIXTURE.threads.filter((x) => x.box === 'inbox' && x.sender_domain === hit.sender_domain);
    const curRoute = FIXTURE.senderRoutes.find((r) => r.match_value === hit.sender_domain || r.match_value === hit.from_addr) || null;
    const isAuto = ['mercari.jp', 'mail.yahoo.co.jp', 'email.apple.com'].includes(hit.sender_domain);
    return {
      thread: {
        thread_key: hit.thread_key,
        account: hit.account,
        account_label: hit.account_label,
        account_color: hit.account_color,
        subject: hit.subject,
        summary: hit.summary || hit.snippet || '',
        latest_msg_id: hit.latest_msg_id,
        target_msg_id: matchedMsg?.id || hit.latest_msg_id,
        box: hit.box,
        lane: hit.lane,
        sender_domain: hit.sender_domain,
        primary_kind: hit.kind,
        message_count: msgs.length,
        unread_count: hit.unread_count,
        has_action: hit.has_action,
        is_important: hit.is_important,
        action: hit.action,
        can_reply: hit.can_reply,
        can_modify: hit.can_modify,
        modify_needs_reconnect: false,
        snoozed_until: hit.snoozed_until,
        is_snoozed: Boolean(hit.snoozed_until && new Date(hit.snoozed_until).getTime() > Date.now()),
        waiting_reply_since: hit.waiting_reply_since,
        waiting_reply_due: hit.waiting_reply_due,
        waiting_overdue: hit.waiting_overdue,
        has_unsubscribe: hit.has_unsubscribe,
        one_click_unsubscribe: hit.one_click_unsubscribe,
      },
      sender_profile: {
        domain: hit.sender_domain,
        base_domain: hit.sender_domain,
        sender_email: hit.from_addr,
        sender_name: hit.from_name,
        platform_name: hit.platform_name || hit.from_name,
        inbox_thread_count: domThreads.length,
        inbox_message_count: domThreads.reduce((s, x) => s + (x.message_count || 1), 0),
        unread_thread_count: domThreads.filter((x) => x.unread).length,
        action_thread_count: domThreads.filter((x) => x.has_action).length,
        current_route: curRoute,
        effective_lane: hit.lane,
        is_automated: isAuto,
        reviewed: true,
        recommended_route: isAuto ? 'archive' : 'focus',
        recommended_reason: isAuto ? `${hit.platform_name} 自动平台消息，读过即可归类存档` : '学校或真人来信，建议留在「值得看」',
      },
      messages: msgs,
    };
  }
  const p = new URLSearchParams();
  if (account && account !== 'all') p.set('account', account);
  if (messageId) p.set('message_id', String(messageId));
  if (showImages) p.set('show_images', '1');
  const qs = p.toString();
  return api(`/api/mailbox/threads/${encodeURIComponent(threadKey)}${qs ? `?${qs}` : ''}`);
}

async function inlineLocalApiImages(rawHtml) {
  const src = String(rawHtml || '');
  const urls = [...new Set([...src.matchAll(/src="(\/api\/mailbox\/(?:img-proxy|messages\/[^"]+\/cid\/)[^"]*)"/g)].map((m) => m[1]))];
  if (!urls.length) return src;
  const map = new Map();
  await Promise.all(urls.slice(0, 24).map(async (rawUrl) => {
    const u = rawUrl.replace(/&amp;/g, '&');
    try {
      const r = await fetch(u, { credentials: 'same-origin' });
      if (!r.ok) return;
      const blob = await r.blob();
      const dataUrl = await new Promise((resolve) => {
        const fr = new FileReader();
        fr.onload = () => resolve(typeof fr.result === 'string' ? fr.result : '');
        fr.onerror = () => resolve('');
        fr.readAsDataURL(blob);
      });
      if (dataUrl) map.set(rawUrl, dataUrl);
    } catch { /* ignore */ }
  }));
  let out = src;
  for (const [k, v] of map.entries()) out = out.split(`src="${k}"`).join(`src="${v}"`);
  return out;
}

const BOX_AFTER = { archive: 'archived', unarchive: 'inbox', trash: 'trash', untrash: 'inbox' };

async function runThreadAction(threadKey, action, { account = '', preset = '', until = '', days = 3 } = {}) {
  if (isFixtureMode()) {
    const hit = FIXTURE.threads.find((t) => t.thread_key === threadKey || t.id === threadKey);
    if (hit) {
      if (BOX_AFTER[action]) {
        hit.box = BOX_AFTER[action];
        if (action === 'archive' || action === 'trash') hit.snoozed_until = null;
      }
      if (action === 'to_focus') hit.lane = 'focus';
      if (action === 'to_bundle') hit.lane = 'bundle';
      if (action === 'to_archive') { hit.lane = 'archive'; hit.unread = false; hit.unread_count = 0; }
      if (action === 'unread') { hit.unread = true; hit.unread_count = Math.max(1, hit.unread_count); }
      if (action === 'read') { hit.unread = false; hit.unread_count = 0; }
      if (action === 'snooze') {
        const dt = until ? new Date(until) : new Date(Date.now() + (preset === 'tonight' ? 4 : preset === 'next_week' ? 144 : 18) * 3_600_000);
        hit.snoozed_until = dt.toISOString();
        hit.is_snoozed = true;
      }
      if (action === 'unsnooze') { hit.snoozed_until = null; hit.is_snoozed = false; }
      if (action === 'wait_reply') {
        hit.waiting_reply_since = new Date().toISOString();
        hit.waiting_reply_due = new Date(Date.now() + (days || 3) * 86_400_000).toISOString();
      }
      if (action === 'clear_wait') { hit.waiting_reply_since = null; hit.waiting_reply_due = null; }
    }
    return { ok: true, thread_key: threadKey, action, box: BOX_AFTER[action] || null, snoozed_until: hit?.snoozed_until || null };
  }
  return post(`/api/mailbox/threads/${encodeURIComponent(threadKey)}/${action}`, {
    ...(account && account !== 'all' ? { account } : {}),
    ...(preset ? { preset } : {}),
    ...(until ? { until } : {}),
    ...(days ? { days } : {}),
  });
}

async function fetchOutbox() {
  if (isFixtureMode()) return structuredClone(FIXTURE.outbox);
  return api('/api/mailbox/outbox');
}

export function createMailView({ onAskNijika = null, onPresenceChange = null } = {}) {
  const root = el('section', {
    class: 'sp-mail-posture',
    'aria-label': '邮箱',
  });

  let account = 'all';
  let tab = 'todo';
  let query = '';
  let unreadOnly = false;
  let hasAttachment = false;
  let bundleGrouped = true;
  let activeClusterDomain = '';
  let activeClusterName = '';
  let railDrawerOpen = false;
  let selectedKey = '';
  let selectedAccount = '';
  let selectedMsgId = '';
  const checkedKeys = new Set();
  const quickReplyDrafts = new Map();
  let lastCheckedIdx = -1;
  let box = null, listScope = null;
  const listScopeKey = () => JSON.stringify([account, tab, query, unreadOnly, hasAttachment, activeClusterDomain, bundleGrouped]);
  let outbox = { pending: [], recent: [] };
  let busy = false;
  let reloadSeq = 0;
  let inFlightReloads = 0;
  let loadingMore = null;
  let lastFetchAt = 0;
  let keepComposeOnLoad = false;
  let currentDetail = null;
  let lastOpenTargetSig = '';
  let lastOpenTargetAt = 0;

  const mobileBar = el('div', { class: 'sp-mail-mobile-bar' });
  const railBackdrop = el('div', {
    class: 'sp-mail-rail-backdrop',
    onclick: () => { railDrawerOpen = false; syncRailDrawer(); },
  });
  const railPane = el('aside', { class: 'sp-mail-rail', 'aria-label': '邮箱视图与账号' });
  const listHead = el('div', { class: 'sp-mail-list-head' });
  const listScroll = el('div', { class: 'sp-mail-list-scroll', role: 'list', 'aria-label': '邮件会话列表' });
  const batchBar = el('div', { class: 'sp-mail-batch-bar', hidden: true });
  const reloadNotice = el('div', { class: 'sp-mail-reload-notice', hidden: true });
  const listPane = el('div', { class: 'sp-mail-list-pane' }, listHead, reloadNotice, listScroll, batchBar);
  const readPane = el('div', { class: 'sp-mail-read-pane', 'aria-live': 'polite' });
  const undoStack = el('div', { class: 'sp-mail-undo-stack', 'aria-live': 'polite' });
  const studio = el('div', { class: 'sp-mail-studio sp-mail-split' }, railBackdrop, railPane, listPane, readPane);
  root.append(mobileBar, undoStack, studio);

  function syncRailDrawer() {
    studio.classList.toggle('is-rail-open', railDrawerOpen);
  }

  function reportPresence(label, focusCard = null) {
    if (typeof onPresenceChange === 'function') onPresenceChange({ label, focusCard });
  }

  function isAggregate() {
    return account === 'all' || box?.view === 'aggregate' || box?.kind === 'aggregate';
  }

  function scopeLabel() {
    if (isAggregate()) return '全部邮箱';
    const email = String(box?.account || account || '');
    const am = (box?.accounts || []).find((a) => a.email === email);
    if (am?.badge_label) return am.badge_label;
    return email || '全部邮箱';
  }

  function threadTalkContext(th, latestIn = null, extra = {}) {
    const msgId = String(latestIn?.id || th?.latest_msg_id || '').trim();
    const subj = th?.subject || '无主题';
    const from = String(latestIn?.from_name || latestIn?.from || '').trim();
    return {
      area: '邮箱',
      title: subj,
      context: `当前正在看邮件会话 thread=${th?.thread_key || ''}${msgId ? `（最新 id=${msgId}${from ? `，来自 ${from}` : ''}）` : ''}，主题「${subj}」`,
      scope: { area: 'mail', object: `mail:${msgId || th?.thread_key || ''}` },
      focus: {
        app_label: '邮箱',
        ...(msgId ? { collection: 'mail', id: msgId } : {}),
        title: subj,
        ...(from ? { subtitle: from } : {}),
      },
      ...extra,
    };
  }

  function syncHintLine() {
    const s = box?.sync;
    if (!s) return '正在检查收信状态…';
    const r = box.refresh;
    const parts = [s.oldest_sync ? `上次收信 ${ago(s.oldest_sync)}` : '还没收过信'];
    if (r?.busy) parts.push('后台正在收信');
    else if (r?.ran) parts.push(r.new > 0 ? `新到 ${r.new} 封` : '没有新信');
    if ((s.needs_reauth || []).length) parts.push(`${s.needs_reauth.length} 个需重连`);
    else if ((s.errors || []).length) parts.push(`${s.errors.length} 个收信异常`);
    return parts.join(' · ');
  }

  function openSettingsHint() {
    readPane.replaceChildren(
      el('div', { class: 'sp-mail-empty' },
        el('h2', {}, '还没连邮箱'),
        el('p', {}, '到设置里连上 Gmail 或别的邮箱，就能在这里看信、智能分流、回信。'),
        el('button', {
          type: 'button',
          class: 'sp-mail-btn is-primary',
          onclick: () => { document.querySelector('.sp-settings-link')?.click(); },
        }, '打开设置')),
    );
  }

  // ---------- 浮层管理（延后 / 右键 / 阅读页更多菜单） ----------
  let snoozePopover = null;
  function closeSnoozePopover() {
    snoozePopover?.remove();
    snoozePopover = null;
    document.removeEventListener('pointerdown', onSnoozeOutside, true);
    document.removeEventListener('keydown', onSnoozeKey, true);
  }
  function onSnoozeOutside(e) { if (snoozePopover && !snoozePopover.contains(e.target)) closeSnoozePopover(); }
  function onSnoozeKey(e) {
    if (!snoozePopover) return;
    if (e.key === 'Escape') { e.preventDefault(); e.stopImmediatePropagation(); closeSnoozePopover(); }
  }
  function openSnoozePopover(targetThread, anchorEl = null, { onCustomPick = null } = {}) {
    closeRowMenu();
    closeMoreMenu();
    closeSnoozePopover();
    const pick = async (payload, label) => {
      closeSnoozePopover();
      if (onCustomPick) { await onCustomPick(payload, label); return; }
      await tidyThread(targetThread, 'snooze', { ...payload, customToast: `已延后至 ${label}` });
    };
    const customInput = el('input', { type: 'datetime-local', class: 'sp-mail-snooze-dt', 'aria-label': '自定义延后时间' });
    const tomorrow = new Date(Date.now() + 24 * 3_600_000);
    tomorrow.setMinutes(0, 0, 0);
    customInput.value = new Date(tomorrow.getTime() - tomorrow.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
    snoozePopover = el('div', { class: 'sp-mail-snooze-pop', role: 'dialog', 'aria-label': '延后提醒' },
      el('div', { class: 'sp-mail-snooze-title' }, onCustomPick ? '批量延后所选会话' : '延后这组邮件'),
      el('button', { type: 'button', class: 'sp-mail-snooze-opt', onclick: () => void pick({ preset: 'tonight' }, '今晚 20:00') },
        el('span', {}, '今晚'), el('span', { class: 'num sp-mail-snooze-sub' }, '20:00')),
      el('button', { type: 'button', class: 'sp-mail-snooze-opt', onclick: () => void pick({ preset: 'tomorrow' }, '明早 09:00') },
        el('span', {}, '明早'), el('span', { class: 'num sp-mail-snooze-sub' }, '09:00')),
      el('button', { type: 'button', class: 'sp-mail-snooze-opt', onclick: () => void pick({ preset: 'next_week' }, '下周一 09:00') },
        el('span', {}, '下周一'), el('span', { class: 'num sp-mail-snooze-sub' }, '09:00')),
      el('div', { class: 'sp-mail-snooze-custom' },
        customInput,
        el('button', {
          type: 'button',
          class: 'sp-mail-btn is-tonal',
          onclick: () => {
            if (!customInput.value) return;
            const d = new Date(customInput.value);
            if (!Number.isFinite(d.getTime())) return;
            void pick({ until: d.toISOString() }, formatSnoozeLabel(d.toISOString()));
          },
        }, '定下')),
    );
    document.body.append(snoozePopover);
    const pr = snoozePopover.getBoundingClientRect();
    let left = Math.round((window.innerWidth - pr.width) / 2);
    let top = Math.round(Math.min(180, (window.innerHeight - pr.height) / 3));
    if (anchorEl?.getBoundingClientRect) {
      const ar = anchorEl.getBoundingClientRect();
      left = Math.round(Math.min(Math.max(10, ar.left), window.innerWidth - pr.width - 10));
      top = Math.round(Math.min(Math.max(10, ar.bottom + 6), window.innerHeight - pr.height - 10));
    }
    snoozePopover.style.left = `${left}px`;
    snoozePopover.style.top = `${top}px`;
    setTimeout(() => { if (snoozePopover) document.addEventListener('pointerdown', onSnoozeOutside, true); }, 0);
    document.addEventListener('keydown', onSnoozeKey, true);
    snoozePopover.querySelector('.sp-mail-snooze-opt')?.focus();
  }

  let rowMenu = null;
  function closeRowMenu() {
    rowMenu?.remove();
    rowMenu = null;
    document.removeEventListener('pointerdown', onRowMenuOutside, true);
    document.removeEventListener('keydown', onRowMenuKey, true);
  }
  function onRowMenuOutside(e) { if (rowMenu && !rowMenu.contains(e.target)) closeRowMenu(); }
  function onRowMenuKey(e) {
    if (!rowMenu) return;
    if (e.key === 'Escape') { e.preventDefault(); e.stopImmediatePropagation(); closeRowMenu(); }
  }
  function openRowMenu(t, x, y) {
    closeSnoozePopover();
    closeMoreMenu();
    closeRowMenu();
    const item = (label, fn) => el('button', { type: 'button', role: 'menuitem', onclick: () => { closeRowMenu(); fn(); } }, label);
    const muteLabel = t.one_click_unsubscribe ? '静音并退订' : '静音此发件人';
    rowMenu = el('div', { class: 'sp-mail-menu', role: 'menu', 'aria-label': `「${t.subject || '这组邮件'}」的操作` },
      item('归档', () => void tidyThread(t, 'archive')),
      item('延后…', () => openSnoozePopover(t)),
      item('删除', () => void tidyThread(t, 'trash')),
      item('标成未读', () => void tidyThread(t, 'unread')),
      t.lane !== 'archive' ? item('归入分流存档', () => void tidyThread(t, 'to_archive', { customToast: '已归入「分流存档」' })) : item('移回值得看', () => void tidyThread(t, 'to_focus', { customToast: '已移回「值得看」' })),
      item(muteLabel, () => void muteSenderForThread(t, { unsubscribe: Boolean(t.one_click_unsubscribe) })));
    document.body.append(rowMenu);
    const r = rowMenu.getBoundingClientRect();
    rowMenu.style.left = `${Math.round(Math.min(Math.max(8, x), window.innerWidth - r.width - 8))}px`;
    rowMenu.style.top = `${Math.round(Math.min(Math.max(8, y), window.innerHeight - r.height - 8))}px`;
    setTimeout(() => { if (rowMenu) document.addEventListener('pointerdown', onRowMenuOutside, true); }, 0);
    document.addEventListener('keydown', onRowMenuKey, true);
    rowMenu.querySelector('button')?.focus();
  }

  let moreMenu = null;
  function closeMoreMenu() {
    moreMenu?.remove();
    moreMenu = null;
    document.removeEventListener('pointerdown', onMoreMenuOutside, true);
    document.removeEventListener('keydown', onMoreMenuKey, true);
  }
  function onMoreMenuOutside(e) { if (moreMenu && !moreMenu.contains(e.target)) closeMoreMenu(); }
  function onMoreMenuKey(e) {
    if (!moreMenu) return;
    if (e.key === 'Escape') { e.preventDefault(); e.stopImmediatePropagation(); closeMoreMenu(); }
  }
  function openMoreMenu(items, anchorEl) {
    closeRowMenu();
    closeSnoozePopover();
    closeMoreMenu();
    const entries = items.filter(Boolean).map((it) => (it.href
      ? el('a', { role: 'menuitem', href: it.href, target: '_blank', rel: 'noopener', onclick: () => closeMoreMenu() }, it.label)
      : el('button', { type: 'button', role: 'menuitem', onclick: () => { closeMoreMenu(); it.run(); } }, it.label)));
    if (!entries.length) return;
    moreMenu = el('div', { class: 'sp-mail-menu sp-mail-more-menu', role: 'menu', 'aria-label': '更多操作' }, ...entries);
    document.body.append(moreMenu);
    const r = moreMenu.getBoundingClientRect();
    const ar = anchorEl?.getBoundingClientRect?.();
    const left = ar ? Math.min(Math.max(8, ar.right - r.width), window.innerWidth - r.width - 8) : 200;
    const top = ar ? Math.min(Math.max(8, ar.bottom + 6), window.innerHeight - r.height - 8) : 120;
    moreMenu.style.left = `${Math.round(left)}px`;
    moreMenu.style.top = `${Math.round(top)}px`;
    setTimeout(() => { if (moreMenu) document.addEventListener('pointerdown', onMoreMenuOutside, true); }, 0);
    document.addEventListener('keydown', onMoreMenuKey, true);
    moreMenu.querySelector('button, a')?.focus();
  }

  // ---------- 视图切换与左轨渲染 ----------
  function switchView(nextTab) {
    tab = nextTab;
    activeClusterDomain = '';
    activeClusterName = '';
    selectedKey = '';
    selectedAccount = '';
    selectedMsgId = '';
    lastOpenTargetSig = '';
    remoteHits = null;
    remoteSearchSeq += 1;
    checkedKeys.clear();
    railDrawerOpen = false;
    syncRailDrawer();
    void reload({ fresh: false });
  }

  function switchAccount(nextAcct) {
    account = nextAcct;
    activeClusterDomain = '';
    activeClusterName = '';
    selectedKey = '';
    selectedAccount = '';
    selectedMsgId = '';
    lastOpenTargetSig = '';
    remoteHits = null;
    remoteSearchSeq += 1;
    checkedKeys.clear();
    railDrawerOpen = false;
    syncRailDrawer();
    void reload({ fresh: false });
  }

  function renderMobileBar() {
    const viewMeta = ALL_VIEW_META.get(tab) || { label: '邮箱' };
    const titleTxt = activeClusterName || (isAggregate() ? viewMeta.label : `${scopeLabel()} · ${viewMeta.label}`);
    mobileBar.replaceChildren(...[
      el('button', {
        type: 'button',
        class: 'sp-mail-icon-btn sp-mail-rail-toggle',
        'aria-label': '展开视图与账号栏',
        onclick: () => { railDrawerOpen = !railDrawerOpen; syncRailDrawer(); },
      }, spIcon('menu')),
      el('span', { class: 'sp-mail-mobile-title' }, titleTxt),
      el('div', { class: 'sp-mail-mobile-acts' },
        el('button', {
          type: 'button',
          class: 'sp-mail-icon-btn',
          'aria-label': '刷新收信',
          disabled: busy || null,
          onclick: () => void reload({ fresh: true, keepCompose: true, preserveOpen: Boolean(selectedKey && currentDetail) }),
        }, spIcon('refresh')),
        box?.can_send
          ? el('button', {
            type: 'button',
            class: 'sp-mail-icon-btn is-accent',
            'aria-label': '写信',
            onclick: () => showCompose(),
          }, spIcon('edit'))
          : null),
    ].filter(Boolean));
  }

  function renderRail() {
    const accounts = box?.accounts || [];
    const counts = box?.counts || {};
    const shieldN = Number(counts.shield_rules || 0);
    const hasSyncWarn = Boolean((box?.sync?.needs_reauth || []).length || (box?.sync?.errors || []).length);

    const viewBtn = (v) => {
      let badge = '';
      if (v.id === 'bundle') {
        const pn = Number(counts.bundle_platforms || 0);
        const tn = Number(counts.bundle || 0);
        badge = pn > 0 ? `${pn} 平台` : (tn > 0 ? String(tn) : '');
      } else if (v.id !== 'all') {
        const n = Number(counts[v.id] || 0);
        if (n > 0) badge = String(n);
      }
      const isOn = !query && tab === v.id;
      return el('button', {
        type: 'button',
        role: 'tab',
        'aria-selected': isOn ? 'true' : 'false',
        'data-tab': v.id,
        class: `sp-mail-nav-item${isOn ? ' is-on' : ''}`,
        onclick: () => switchView(v.id),
      },
        spIcon(v.icon, 'sp-ico sp-mail-nav-ico'),
        el('span', { class: 'sp-mail-nav-label' }, v.label),
        badge ? el('span', { class: `sp-mail-nav-cnt num${v.id === 'todo' ? ' is-focus' : ''}` }, badge) : null);
    };

    const acctRows = [
      el('button', {
        type: 'button',
        class: `sp-mail-acct-item${isAggregate() ? ' is-on' : ''}`,
        'data-account': 'all',
        onclick: () => switchAccount('all'),
      },
        el('span', { class: 'sp-mail-acct-all-dot', 'aria-hidden': 'true' }),
        el('span', { class: 'sp-mail-nav-label' }, `全部邮箱 (${accounts.length})`),
        Number(counts.unread || 0) > 0 ? el('span', { class: 'sp-mail-nav-cnt num' }, String(counts.unread)) : null),
      ...accounts.map((a) => {
        const on = !isAggregate() && a.email === (box?.account || account);
        const u = Number(a.unread_count || 0);
        return el('div', { class: `sp-mail-acct-row${on ? ' is-on' : ''}`, 'data-account-email': a.email },
          el('button', {
            type: 'button',
            class: 'sp-mail-acct-item',
            title: a.email,
            onclick: () => switchAccount(a.email),
          },
            el('span', { class: 'sp-mail-acct-dot', 'data-color': a.color_tag || 'amber' }),
            el('span', { class: 'sp-mail-nav-label' }, a.badge_label || a.email),
            u > 0 ? el('span', { class: 'sp-mail-nav-cnt num is-unread' }, String(u)) : null),
          el('button', {
            type: 'button',
            class: 'sp-mail-acct-edit',
            title: `自定义 ${a.email} 名称与颜色`,
            'aria-label': `编辑 ${a.badge_label || a.email}`,
            onclick: (e) => {
              e.stopPropagation();
              openAccountEditPopover(a, e.currentTarget, {
                onSaved: async (patch) => {
                  if (isFixtureMode()) {
                    const hit = FIXTURE.accounts.find((x) => x.email === patch.email);
                    if (hit) {
                      hit.display_label = patch.display_label;
                      hit.badge_label = patch.display_label || hit.badge_label;
                      hit.color_tag = patch.color_tag;
                    }
                  }
                  await reload({ fresh: false, keepCompose: true, keepSearch: true });
                },
              });
            },
          }, spIcon('edit', 'sp-ico')));
      }),
    ];

    railPane.replaceChildren(
      el('div', { class: 'sp-mail-rail-top' },
        box?.can_send !== false
          ? el('button', {
            type: 'button',
            class: 'sp-mail-btn is-primary sp-mail-compose-cta',
            title: '写新邮件（C）',
            onclick: () => { railDrawerOpen = false; syncRailDrawer(); showCompose(); },
          }, spIcon('edit'), el('span', {}, '写信'))
          : null,
        el('button', {
          type: 'button',
          class: 'sp-mail-icon-btn',
          disabled: busy || null,
          title: '现在收一次信',
          'aria-label': '刷新收信',
          onclick: () => void reload({ fresh: true, keepCompose: true, preserveOpen: Boolean(selectedKey && currentDetail) }),
        }, spIcon('refresh'))),
      el('div', { class: 'sp-mail-rail-scroll' },
        el('div', { class: 'sp-mail-nav-group sp-mail-filters', role: 'tablist', 'aria-label': '核心视图' },
          ...CORE_VIEWS.map(viewBtn)),
        el('div', { class: 'sp-mail-rail-sec' }, '智能分流'),
        el('div', { class: 'sp-mail-nav-group', role: 'tablist', 'aria-label': '分流与分类' },
          ...SMART_VIEWS.map(viewBtn)),
        accounts.length
          ? el('div', { class: 'sp-mail-rail-sec' }, '邮箱账号')
          : null,
        accounts.length
          ? el('div', { class: 'sp-mail-acct-list' }, ...acctRows)
          : null),
      el('div', { class: 'sp-mail-rail-foot' },
        el('button', {
          type: 'button',
          class: 'sp-mail-shield-btn',
          onclick: () => {
            railDrawerOpen = false;
            syncRailDrawer();
            void openShieldDrawer({ fixtureState: FIXTURE, onChanged: () => reload({ fresh: false }) });
          },
        },
          spIcon('shield', 'sp-ico'),
          el('span', {}, '护盾与筛查'),
          shieldN > 0 ? el('span', { class: 'sp-mail-nav-cnt num' }, String(shieldN)) : null),
        el('button', {
          type: 'button',
          class: `sp-mail-sync-line${hasSyncWarn ? ' is-warn' : ''}`,
          title: '点击立即收信',
          onclick: () => void reload({ fresh: true, keepCompose: true, preserveOpen: Boolean(selectedKey && currentDetail) }),
        },
          el('span', { class: `sp-mail-sync-dot${busy ? ' is-busy' : hasSyncWarn ? ' is-warn' : ''}` }),
          el('span', { class: 'sp-mail-cache-hint' }, syncHintLine())),
        el('button', {
          type: 'button',
          class: 'sp-mail-kbd-btn',
          title: '查看键盘快捷键（?）',
          onclick: () => openShortcutsModal(),
        }, '? 快捷键')),
    );
    renderMobileBar();
  }

  // ---------- 中栏顶部搜索与筛选条 ----------
  function renderListHead() {
    const searchInput = el('input', {
      type: 'search',
      class: 'sp-mail-search',
      value: query,
      placeholder: '搜全历史（主题/发件人/摘要）· /',
      'aria-label': '搜索邮件',
      onkeydown: (e) => {
        if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229) {
          e.preventDefault();
          query = searchInput.value.trim();
          remoteHits = null;
          remoteSearchSeq += 1;
          selectedKey = '';
          checkedKeys.clear();
          void reload({ fresh: false });
        } else if (e.key === 'Escape') {
          e.preventDefault();
          e.stopPropagation();
          if (searchInput.value.trim() || query) {
            searchInput.value = '';
            if (query) {
              query = '';
              remoteHits = null;
              remoteSearchSeq += 1;
              selectedKey = '';
              void reload({ fresh: false });
            }
          }
          searchInput.blur();
        }
      },
    });

    const clearSearchBtn = query
      ? el('button', {
        type: 'button',
        class: 'sp-mail-search-clear',
        'aria-label': '清除搜索',
        onclick: () => { query = ''; remoteHits = null; remoteSearchSeq += 1; selectedKey = ''; void reload({ fresh: false }); },
      }, spIcon('close', 'sp-ico'))
      : null;

    const hasActiveFilter = Boolean(unreadOnly || hasAttachment || query || activeClusterDomain);
    const resetListFilters = () => {
      unreadOnly = false;
      hasAttachment = false;
      query = '';
      remoteHits = null;
      remoteSearchSeq += 1;
      activeClusterDomain = '';
      selectedKey = '';
      void reload({ fresh: false });
    };

    const filterChips = el('div', { class: 'sp-mail-chip-row' },
      el('button', {
        type: 'button',
        class: `sp-mail-chip${unreadOnly ? ' is-on' : ''}`,
        'aria-pressed': unreadOnly ? 'true' : 'false',
        onclick: () => { unreadOnly = !unreadOnly; selectedKey = ''; void reload({ fresh: false }); },
      }, '仅未读'),
      el('button', {
        type: 'button',
        class: `sp-mail-chip${hasAttachment ? ' is-on' : ''}`,
        'aria-pressed': hasAttachment ? 'true' : 'false',
        onclick: () => { hasAttachment = !hasAttachment; selectedKey = ''; void reload({ fresh: false }); },
      }, '有附件'),
      hasActiveFilter
        ? el('button', {
          type: 'button',
          class: 'sp-mail-chip',
          onclick: resetListFilters,
        }, '恢复默认')
        : null,
      tab === 'bundle' && !activeClusterDomain && !query
        ? el('button', {
          type: 'button',
          class: `sp-mail-chip${bundleGrouped ? ' is-on' : ''}`,
          onclick: () => { bundleGrouped = !bundleGrouped; void reload({ fresh: false }); },
        }, bundleGrouped ? '按平台聚合' : '按时间平铺')
        : null,
      (tab === 'bundle' || tab === 'todo') && !query
        ? el('button', {
          type: 'button',
          class: 'sp-mail-chip sp-mail-chip-right',
          onclick: () => void openShieldDrawer({ fixtureState: FIXTURE, onChanged: () => reload({ fresh: false }) }),
        }, spIcon('sparkles', 'sp-ico'), el('span', {}, '一键筛查'))
        : null);

    // 若已钻进单个平台聚合簇，展示平台头部与 1-click 动作条
    const clusterBar = (tab === 'bundle' && activeClusterDomain && !query)
      ? el('div', { class: 'sp-mail-cluster-drill' },
        el('div', { class: 'sp-mail-cluster-drill-top' },
          el('button', {
            type: 'button',
            class: 'sp-mail-chip',
            onclick: () => { activeClusterDomain = ''; activeClusterName = ''; selectedKey = ''; void reload({ fresh: false }); },
          }, '‹ 全部平台'),
          el('strong', { class: 'sp-mail-cluster-drill-name' }, activeClusterName || activeClusterDomain)),
        el('div', { class: 'sp-mail-cluster-drill-acts' },
          el('button', {
            type: 'button',
            class: 'sp-mail-chip',
            onclick: () => void runBundleAction({ domain: activeClusterDomain, display_name: activeClusterName }, 'read_all'),
          }, '全部已读'),
          el('button', {
            type: 'button',
            class: 'sp-mail-chip',
            onclick: () => void runBundleAction({ domain: activeClusterDomain, display_name: activeClusterName }, 'screen_smart'),
          }, '留要紧·其余存档'),
          el('button', {
            type: 'button',
            class: 'sp-mail-chip',
            onclick: () => void runBundleAction({ domain: activeClusterDomain, display_name: activeClusterName }, 'archive_all'),
          }, '全归存档'),
          el('button', {
            type: 'button',
            class: 'sp-mail-chip',
            onclick: () => void runBundleAction({ domain: activeClusterDomain, display_name: activeClusterName }, 'to_focus'),
          }, '移回值得看')))
      : null;

    listHead.replaceChildren(...[
      el('div', { class: 'sp-mail-search-box' },
        spIcon('search', 'sp-ico sp-mail-search-ico'),
        searchInput,
        clearSearchBtn),
      filterChips,
      clusterBar,
    ].filter(Boolean));
  }

  function isComposing() { return Boolean(readPane.querySelector('.sp-mail-compose')); }
  function searchInputEl() { return listHead.querySelector('.sp-mail-search'); }
  function holdingSearchDraft() {
    const inp = searchInputEl();
    return Boolean(inp && document.activeElement === inp);
  }
  function captureSearchDraft() {
    if (!holdingSearchDraft()) return null;
    return { value: searchInputEl()?.value || '' };
  }
  function restoreSearchDraft(cap) {
    if (!cap) return;
    const inp = searchInputEl();
    if (!inp) return;
    inp.value = cap.value;
    inp.focus();
  }

  let pendingOpenMsg = null;
  function cancelCompose() {
    keepComposeOnLoad = false;
    if (!isComposing()) return false;
    readPane.querySelector('.sp-mail-compose')?._dispose?.();
    readPane.replaceChildren();
    const deferred = pendingOpenMsg;
    pendingOpenMsg = null;
    if (deferred?.id) {
      void openTarget({
        kind: 'mail',
        messageId: deferred.messageId || deferred.id,
        account: deferred.account || '',
        subject: deferred.subject || '',
      });
    } else if (selectedKey) {
      void openThread(selectedKey, selectedAccount || '', { targetMessageId: selectedMsgId });
    } else {
      showEmptyReader();
    }
    return true;
  }

  const translationCache = new Map();
  let remoteHits = null;
  let remoteSearching = false;
  let remoteSearchSeq = 0;
  const undoJobs = new Map();
  let lastQuickReceiveAt = 0;

  function resolveSendAccount() {
    return (box?.account && box.account !== 'all' ? box.account : null) || box?.primary || (box?.accounts?.[0]?.email) || '';
  }

  function removeUndoJob(oid) {
    const job = undoJobs.get(oid);
    if (!job) return;
    clearInterval(job.timer);
    job.banner.remove();
    undoJobs.delete(oid);
  }

  function showUndoSendBanner(queuedItem, origSeed = {}) {
    if (!queuedItem || queuedItem.id == null) return;
    const oid = queuedItem.id;
    if (undoJobs.has(oid)) return;
    const sendAfterMs = queuedItem.send_after ? Date.parse(queuedItem.send_after) : (Date.now() + 10_000);
    const computeLeft = () => Math.max(0, Math.ceil((sendAfterMs - Date.now()) / 1000));
    let left = Math.max(1, computeLeft() || 10);
    const label = el('span', { class: 'sp-mail-undo-label' }, `正在发出「${queuedItem.subject || '无主题'}」(${left}s)…`);
    const banner = el('div', { class: 'sp-mail-undo-bar', role: 'status', 'data-outbox-id': String(oid) },
      label,
      el('div', { class: 'sp-mail-undo-acts' },
        el('button', {
          type: 'button',
          class: 'sp-mail-btn is-primary',
          onclick: async () => {
            removeUndoJob(oid);
            try {
              const reverted = await post(`/api/mailbox/outbox/${oid}/undo`, {});
              toast('已撤回，退回草稿继续编辑');
              showCompose({
                ...origSeed,
                outbox_id: reverted.id,
                to: (reverted.to || []).join(', '),
                cc: (reverted.cc || []).join(', '),
                bcc: (reverted.bcc || []).join(', '),
                subject: reverted.subject || '',
                body: reverted.body || '',
                attachments: reverted.attachments || [],
                account: reverted.account || origSeed.account,
              });
            } catch (err) {
              toast(err?.message || '已进入发送流程，来不及撤回', 'error');
              await reload({ keepCompose: true });
            }
          },
        }, '撤回'),
        el('button', {
          type: 'button',
          class: 'sp-mail-btn',
          onclick: async () => {
            removeUndoJob(oid);
            try {
              await post(`/api/mailbox/outbox/${oid}/send`, { undo_seconds: 0 });
              toast('已立即发出');
            } catch (err) {
              toast(err?.message || '发送失败', 'error');
            }
            await reload({ keepCompose: true, preserveOpen: true });
          },
        }, '立即发出'),
      ),
    );
    undoStack.append(banner);
    const timer = setInterval(async () => {
      left = computeLeft();
      if (left > 0) {
        label.textContent = `正在发出「${queuedItem.subject || '无主题'}」(${left}s)…`;
        return;
      }
      removeUndoJob(oid);
      try {
        const res = await post('/api/mailbox/outbox/flush', { outbox_id: oid });
        if ((res?.count || 0) > 0) toast('邮件已发出');
      } catch { /* 后台 1 分钟 timer 兜底 */ }
      await reload({ keepCompose: true, preserveOpen: true });
    }, 500);
    undoJobs.set(oid, { timer, banner, sendAfterMs });
  }

  function syncQueuedUndoBanners(queuedList) {
    const aliveIds = new Set();
    for (const q of (queuedList || [])) {
      if (!q || q.id == null) continue;
      aliveIds.add(q.id);
      if (!undoJobs.has(q.id)) {
        showUndoSendBanner(q, { account: q.account || '', reply_to: q.reply_to || '' });
      }
    }
    for (const oid of [...undoJobs.keys()]) {
      if (!aliveIds.has(oid)) removeUndoJob(oid);
    }
  }

  function showCompose(seed = {}) {
    try { window.dispatchEvent(new CustomEvent('hakoniwa:dismiss-speak-bar')); } catch { /* ignore */ }
    readPane.querySelector('.sp-mail-compose')?._dispose?.();
    const sendAccount = seed.account || resolveSendAccount();
    readPane.replaceChildren(buildComposerForm({
      ...seed,
      account: sendAccount,
      senders: (box?.accounts || []).filter((a) => a.can_send !== false),
      onCancel: () => { cancelCompose(); },
      onDraftSaved: () => { void fetchOutbox().then((o) => { outbox = o || outbox; }).catch(() => {}); },
      onSend: async (v) => {
        if (isFixtureMode()) {
          toast('夹具里假装发出去了');
          readPane.replaceChildren();
          await reload();
          return;
        }
        let res;
        const oid = v.outbox_id || seed.outbox_id;
        if (oid) {
          res = await post(`/api/mailbox/outbox/${oid}/send`, {
            ...v,
            account: v.account || sendAccount,
          });
        } else {
          res = await post('/api/mailbox/outbox', {
            ...v,
            account: v.account || sendAccount,
            send: true,
            ...(seed.reply_to ? { reply_to: seed.reply_to } : {}),
          });
        }
        keepComposeOnLoad = false;
        readPane.querySelector('.sp-mail-compose')?._dispose?.();
        readPane.replaceChildren();
        if (res?.status === 'queued') {
          showUndoSendBanner(res, seed);
          await reload({ keepCompose: false });
        } else {
          toast(v.wait_reply_days ? '发出去了，已记入等回复' : '发出去了');
          await reload();
        }
      },
    }));
  }

  function renderPending() {
    if (!outbox.pending?.length || query || (tab !== 'todo' && tab !== 'all')) return null;
    return el('div', { class: 'sp-mail-pending-block' },
      el('div', { class: 'sp-mail-time-group' }, `等你点发送 · ${outbox.pending.length}`),
      ...outbox.pending.map((p) => {
        const sendBtn = el('button', {
          type: 'button',
          class: 'sp-mail-btn is-tonal',
          onclick: async (e) => {
            const btn = e.currentTarget;
            btn.disabled = true;
            try {
              if (isFixtureMode()) {
                FIXTURE.outbox.pending = FIXTURE.outbox.pending.filter((x) => x.id !== p.id);
                outbox.pending = outbox.pending.filter((x) => x.id !== p.id);
                toast('夹具里记成已发送');
                paintList();
                return;
              }
              await post(`/api/mailbox/outbox/${p.id}/send`);
              toast('发出去了');
              await reload();
            } catch (err) {
              btn.disabled = false;
              toast(err.message, 'error');
            }
          },
        }, '发送');
        return el('article', { class: 'sp-mail-pending' },
          el('div', { class: 'sp-mail-line' },
            el('div', { class: 'sp-mail-line-main' },
              el('strong', { class: 'sp-mail-line-title' }, p.subject || '（无主题）'),
              el('span', { class: 'sp-mail-meta' },
                [`${wrote(p.created_by)}拟的`, shownAddrs(p.to) ? `给 ${shownAddrs(p.to)}` : '', p.why || ''].filter(Boolean).join(' · '))),
            el('div', { class: 'sp-mail-line-acts' },
              sendBtn,
              el('button', {
                type: 'button',
                class: 'sp-mail-btn',
                onclick: () => showCompose({
                  outbox_id: p.id,
                  reply_to: p.reply_to || '',
                  to: (p.to || []).join(', '),
                  cc: (p.cc || []).join(', '),
                  subject: p.subject,
                  body: p.body,
                  account: p.account || '',
                  title: '改好再发',
                  sendLabel: '改好了，发送',
                }),
              }, '改一下'),
              el('button', {
                type: 'button',
                class: 'sp-mail-btn',
                onclick: async (e) => {
                  const btn = e.currentTarget;
                  btn.disabled = true;
                  try {
                    if (isFixtureMode()) {
                      FIXTURE.outbox.pending = FIXTURE.outbox.pending.filter((x) => x.id !== p.id);
                      outbox.pending = outbox.pending.filter((x) => x.id !== p.id);
                      toast('这封不发了');
                      paintList();
                      return;
                    }
                    await post(`/api/mailbox/outbox/${p.id}/cancel`);
                    toast('这封不发了');
                    await reload();
                  } catch (err) {
                    btn.disabled = false;
                    toast(err.message, 'error');
                  }
                },
              }, '不发'))),
          el('details', { class: 'sp-mail-pending-body' },
            el('summary', {}, '看正文'),
            bodyText(p.body || '')));
      }),
    );
  }

  // ---------- 平台簇一键动作 ----------
  async function runBundleAction(cluster, action) {
    try {
      let res;
      if (isFixtureMode()) {
        if (action === 'read_all') {
          let n = 0;
          for (const t of FIXTURE.threads) {
            if (t.sender_domain === cluster.domain && t.unread) { t.unread = false; t.unread_count = 0; n += 1; }
          }
          res = { ok: true, updated: n };
        } else if (action === 'archive_all') {
          res = FIXTURE.applyRoute({ match_type: 'domain', match_value: cluster.domain, display_name: cluster.display_name, route: 'archive', allow_urgent: false });
        } else if (action === 'screen_smart') {
          res = FIXTURE.applyRoute({ match_type: 'domain', match_value: cluster.domain, display_name: cluster.display_name, route: 'archive', allow_urgent: true });
        } else {
          res = FIXTURE.applyRoute({ match_type: 'domain', match_value: cluster.domain, display_name: cluster.display_name, route: 'focus', allow_urgent: true });
        }
      } else {
        const curAcct = (box?.account && box.account !== 'all') ? box.account : '';
        res = await post('/api/mailbox/bundles/action', {
          domain: cluster.domain,
          action,
          ...(curAcct ? { account: curAcct } : {}),
        });
      }
      const label = cluster.display_name || cluster.domain;
      if (action === 'read_all') {
        if (res?.remote_failed) {
          toast(`${label} 已更新本地已读，但有 ${res.remote_failed} 封远端同步失败`, 'error');
        } else {
          toast(`已将 ${label} 全部标为已读`);
        }
      } else if (action === 'archive_all' || action === 'screen_smart') {
        const msgTxt = action === 'screen_smart'
          ? `已筛选 ${label}：保留 ${res.kept_focus || 0} 组需处理，${res.archived_noise || 0} 组常规通知归入「分流存档」`
          : `已将 ${label}（${res.archived_noise || 0} 组）归入「分流存档」，以后不再打扰`;
        if (activeClusterDomain === cluster.domain) { activeClusterDomain = ''; activeClusterName = ''; }
        toast(msgTxt, 'ok', res?.rule?.id ? {
          action: {
            label: '撤销',
            run: async () => {
              if (isFixtureMode()) FIXTURE.deleteRoute(res.rule.id);
              else await api(`/api/mailbox/sender-routes/${res.rule.id}`, { method: 'DELETE' });
              await reload({ fresh: false });
            },
          },
        } : {});
      } else {
        toast(`已将 ${label} 移回「值得看」`);
        if (activeClusterDomain === cluster.domain) { activeClusterDomain = ''; activeClusterName = ''; }
      }
      await reload({ fresh: false });
    } catch (err) {
      toast(err?.message || '操作失败', 'error');
    }
  }

  // ---------- 多选批量操作条 ----------
  function renderBatchBar() {
    const n = checkedKeys.size;
    batchBar.hidden = n === 0;
    if (!n) { batchBar.replaceChildren(); return; }
    const runBatch = async (action, extra = {}) => {
      const threads = box?.threads || [];
      const items = [...checkedKeys].map((tk) => {
        const hit = threads.find((x) => x.thread_key === tk);
        return { thread_key: tk, account: hit?.account || '' };
      });
      try {
        const words = { archive: '归档', read: '标已读', trash: '移入废纸篓', snooze: '延后', to_archive: '移入分流存档' };
        if (isFixtureMode()) {
          for (const it of items) await runThreadAction(it.thread_key, action, { account: it.account, ...extra });
          checkedKeys.clear();
          toast(`已批量${words[action] || '处理'} ${items.length} 组会话`);
        } else {
          const res = await post('/api/mailbox/threads/batch', { items, action, ...extra });
          const failedList = Array.isArray(res?.failed) ? res.failed : [];
          const failedSet = new Set(failedList.map((f) => f?.thread_key).filter(Boolean));
          for (const it of items) {
            if (!failedSet.has(it.thread_key)) checkedKeys.delete(it.thread_key);
          }
          const okCount = Number(res?.succeeded ?? (items.length - failedList.length));
          if (failedList.length && okCount <= 0) {
            toast(`批量${words[action] || '处理'}失败（${failedList.length} 组未完成）`, 'error');
          } else if (failedList.length) {
            toast(`已${words[action] || '处理'} ${okCount} 组，另有 ${failedList.length} 组失败`, 'error');
          } else {
            checkedKeys.clear();
            toast(`已批量${words[action] || '处理'} ${okCount} 组会话`);
          }
        }
        await reload({ fresh: false });
      } catch (err) {
        toast(err?.message || '批量操作失败', 'error');
      }
    };
    batchBar.replaceChildren(
      el('span', { class: 'sp-mail-batch-cnt num' }, `已选 ${n}`),
      el('button', { type: 'button', class: 'sp-mail-chip', onclick: () => void runBatch('archive') }, '归档'),
      el('button', { type: 'button', class: 'sp-mail-chip', onclick: () => void runBatch('read') }, '已读'),
      el('button', { type: 'button', class: 'sp-mail-chip', onclick: () => void runBatch('to_archive') }, '存档'),
      el('button', {
        type: 'button',
        class: 'sp-mail-chip',
        onclick: (e) => openSnoozePopover(null, e.currentTarget, { onCustomPick: (p) => runBatch('snooze', p) }),
      }, '延后'),
      el('button', { type: 'button', class: 'sp-mail-chip is-danger', onclick: () => void runBatch('trash') }, '删除'),
      el('button', {
        type: 'button',
        class: 'sp-mail-chip',
        onclick: () => { checkedKeys.clear(); syncListSelection(); renderBatchBar(); },
      }, '取消'),
    );
  }

  function syncListSelection() {
    listScroll.classList.toggle('has-checked', checkedKeys.size > 0);
    for (const row of listScroll.querySelectorAll('.sp-mail-row')) {
      const tk = row.dataset.threadKey || '';
      const isSel = tk === String(selectedKey || '');
      const isChk = checkedKeys.has(tk);
      row.classList.toggle('is-selected', isSel);
      row.classList.toggle('is-checked', isChk);
      const chk = row.querySelector('.sp-mail-row-chk');
      if (chk) chk.checked = isChk;
      if (isSel) row.setAttribute('aria-current', 'true');
      else row.removeAttribute('aria-current');
    }
  }

  function canTidy(t) {
    if (typeof t?.can_modify === 'boolean') return t.can_modify;
    const acct = (box?.accounts || []).find((a) => a.email === (t.account || box?.account));
    return Boolean(acct?.can_modify);
  }

  function buildThreadRow(t, idx, { multiAcct, acctMap }) {
    const am = acctMap.get(t.account);
    const acctLabel = t.account_label || am?.badge_label || '';
    const acctColor = t.account_color || am?.color_tag || 'amber';
    const rightMeta = tab === 'snoozed' && t.snoozed_until
      ? el('span', { class: 'sp-mail-status-pill is-snooze' }, `延后至 ${formatSnoozeLabel(t.snoozed_until)}`)
      : tab === 'waiting' && t.waiting_reply_since
        ? el('span', { class: `sp-mail-status-pill${t.waiting_overdue ? ' is-warn' : ''}` }, formatWaitingBadge(t))
        : clock(t.date);

    const chk = el('input', {
      type: 'checkbox',
      class: 'sp-mail-row-chk',
      'aria-label': `选择「${t.subject || '会话'}」`,
      checked: checkedKeys.has(t.thread_key) || null,
      onclick: (e) => {
        e.stopPropagation();
        const threads = box?.threads || [];
        if (e.shiftKey && lastCheckedIdx >= 0 && lastCheckedIdx !== idx) {
          const lo = Math.min(lastCheckedIdx, idx);
          const hi = Math.max(lastCheckedIdx, idx);
          for (let i = lo; i <= hi; i += 1) {
            const k = threads[i]?.thread_key;
            if (k) checkedKeys.add(k);
          }
        } else if (chk.checked) {
          checkedKeys.add(t.thread_key);
        } else {
          checkedKeys.delete(t.thread_key);
        }
        lastCheckedIdx = idx;
        syncListSelection();
        renderBatchBar();
      },
    });

    const quickActs = canTidy(t)
      ? el('span', { class: 'sp-mail-row-quick', onclick: (e) => e.stopPropagation() },
        tab === 'snoozed'
          ? el('button', { type: 'button', class: 'sp-mail-qbtn', title: '取消延后', onclick: () => void tidyThread(t, 'unsnooze') }, '恢复')
          : el('button', { type: 'button', class: 'sp-mail-qbtn', title: '归档（E）', onclick: () => void tidyThread(t, 'archive') }, spIcon('archive', 'sp-ico')),
        tab === 'waiting'
          ? el('button', { type: 'button', class: 'sp-mail-qbtn', title: '结束等回复', onclick: () => void tidyThread(t, 'clear_wait') }, '不再等')
          : el('button', { type: 'button', class: 'sp-mail-qbtn', title: '延后（H）', onclick: (e) => openSnoozePopover(t, e.currentTarget) }, spIcon('clock', 'sp-ico')),
        t.lane !== 'archive'
          ? el('button', { type: 'button', class: 'sp-mail-qbtn', title: '移入分流存档', onclick: () => void tidyThread(t, 'to_archive', { customToast: '已移入「分流存档」' }) }, spIcon('folderArchive', 'sp-ico'))
          : null)
      : null;

    return el('div', {
      role: 'listitem',
      tabindex: '0',
      'data-thread-key': String(t.thread_key),
      'data-msg-id': String(t.latest_msg_id || t.id || t.thread_key),
      class: `sp-mail-row${t.unread === true ? ' is-unread' : ''}${t.thread_key === selectedKey ? ' is-selected' : ''}${checkedKeys.has(t.thread_key) ? ' is-checked' : ''}`,
      ...(t.thread_key === selectedKey ? { 'aria-current': 'true' } : {}),
      onclick: () => void openThread(t.thread_key, t.account),
      onkeydown: (e) => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); void openThread(t.thread_key, t.account); }
      },
      oncontextmenu: (e) => {
        if (!canTidy(t)) return;
        e.preventDefault();
        openRowMenu(t, e.clientX, e.clientY);
      },
    },
      el('span', { class: 'sp-mail-row-from' },
        chk,
        el('span', { class: 'sp-mail-row-sender' }, ...highlightNodes(t.from_name || t.from_addr || t.from || '未知发件人', query)),
        t.message_count > 1 ? el('span', { class: 'sp-mail-thread-count num', title: `共 ${t.message_count} 封往来` }, String(t.message_count)) : null,
        t.has_attachments ? spIcon('clip', 'sp-ico sp-mail-att-ico') : null),
      el('span', { class: 'sp-mail-row-right' },
        el('span', { class: 'sp-mail-row-date num' },
          multiAcct && acctLabel
            ? el('span', { class: 'sp-mail-acct-tag', title: t.account || '' },
              el('span', { class: 'sp-mail-acct-dot', 'data-color': acctColor }),
              acctLabel)
            : null,
          rightMeta),
        quickActs),
      el('span', { class: 'sp-mail-row-subj', title: t.subject || '' }, ...highlightNodes(t.subject || '（无主题）', query)),
      (() => {
        const fullSnip = formatThreadSnippet(t, rowFinancePrefix(t));
        return el('span', { class: 'sp-mail-row-snip', title: fullSnip },
          t.has_action ? el('span', { class: 'sp-mail-act-dot', title: '待处理事项' }) : null,
          ...highlightNodes(fullSnip, query));
      })());
  }

  function paintList() {
    const focusedKey = document.activeElement?.closest?.('.sp-mail-row')?.dataset?.threadKey || '';
    const focusedMore = listScroll.contains(document.activeElement) && document.activeElement?.closest?.('.sp-mail-more-wrap');
    const threads = box?.threads || [];
    const clusters = box?.clusters || [];
    const multiAcct = (box?.accounts || []).length > 1 && isAggregate();
    const acctMap = new Map((box?.accounts || []).map((a) => [a.email, a]));

    // 1) 「自动聚合」平台簇视图
    if (tab === 'bundle' && bundleGrouped && !activeClusterDomain && !query) {
      const clusterNodes = clusters.map((c) => buildClusterRow(c, {
        onOpenDomain: (cl) => {
          activeClusterDomain = cl.domain;
          activeClusterName = cl.display_name || cl.domain;
          selectedKey = '';
          void reload({ fresh: false });
        },
        onQuickAction: (cl, act) => runBundleAction(cl, act),
      }));
      listScroll.replaceChildren(
        clusterNodes.length
          ? el('div', { class: 'sp-mail-clusters' },
            el('div', { class: 'sp-mail-time-group' }, `高频自动通知平台 · ${clusterNodes.length} 个（点开或一键归档）`),
            ...clusterNodes)
          : el('div', { class: 'sp-mail-empty-inline' },
            el('p', {}, '自动聚合已清空，没有堆积的平台自动消息。'),
            el('button', { type: 'button', class: 'sp-mail-btn', onclick: () => switchView('todo') }, '回到值得看')),
      );
      renderBatchBar();
      return;
    }

    // 2) 时间分组会话流
    const groupedNodes = [];
    let lastGroup = '';
    threads.forEach((t, idx) => {
      if (!query && tab !== 'waiting' && tab !== 'snoozed') {
        const grp = timeGroupLabel(t.date);
        if (grp !== lastGroup) {
          lastGroup = grp;
          groupedNodes.push(el('div', { class: 'sp-mail-time-group' }, grp));
        }
      }
      groupedNodes.push(buildThreadRow(t, idx, { multiAcct, acctMap }));
    });

    const trouble = isAggregate() ? '' : String(box?.error || (box?.needs_reauth ? '这个邮箱的授权失效了，到设置里重新连接一次' : ''));
    const truncated = Boolean(query && box?.search_truncated);
    const emptyText = query
      ? (truncated ? `在已扫的 ${box.search_scanned || '一批'} 封里没找到「${query}」。` : `没搜到和「${query}」有关的信。`)
      : tab === 'waiting'
        ? '目前没有在等对方回复的邮件。回信时勾选「等回复」就会出现在这里。'
        : tab === 'snoozed'
          ? '没有已延后的邮件。按 H 或点「延后」可暂存到指定时间再弹出。'
          : tab === 'archived_noise'
            ? '「分流存档」目前是空的。读信时点「全归存档」或「留要紧·其余存档」就会收在这里。'
            : tab === 'todo'
              ? '「值得看」已清空，自动平台消息已收进「自动聚合」。'
              : '这个分类下暂无邮件。';

    const emptyAct = (query || unreadOnly || hasAttachment || activeClusterDomain)
      ? el('button', {
        type: 'button',
        class: 'sp-mail-btn',
        onclick: () => {
          query = '';
          unreadOnly = false;
          hasAttachment = false;
          activeClusterDomain = '';
          remoteHits = null;
          remoteSearchSeq += 1;
          selectedKey = '';
          void reload({ fresh: false });
        },
      }, '恢复默认列表')
      : (tab === 'todo'
        ? el('button', { type: 'button', class: 'sp-mail-btn', onclick: () => switchView('bundle') }, '看看自动聚合')
        : el('button', { type: 'button', class: 'sp-mail-btn', onclick: () => void reload({ fresh: true }) }, '刷新收信'));

    const loadMoreBtn = box?.has_more
      ? el('div', { class: 'sp-mail-more-wrap' },
        el('button', {
          type: 'button',
          class: 'sp-mail-btn',
          'aria-disabled': loadingMore ? 'true' : null,
          onclick: () => void loadMoreThreads(),
        }, loadingMore ? '正在加载…' : '再看一批'))
      : null;

    const userDrafts = (outbox.drafts || []);
    const draftBlock = userDrafts.length && !query && (tab === 'todo' || tab === 'all' || tab === 'sent')
      ? el('div', { class: 'sp-mail-pending-block sp-mail-drafts-block' },
        el('div', { class: 'sp-mail-time-group' }, `草稿箱 · ${userDrafts.length}`),
        ...userDrafts.map((d) => el('article', { class: 'sp-mail-pending sp-mail-draft-row' },
          el('div', { class: 'sp-mail-line' },
            el('strong', {}, d.subject || '（无主题草稿）'),
            el('span', { class: 'sp-mail-meta' }, (d.to || []).join(', ') || '未填收件人')),
          el('div', { class: 'sp-mail-pending-acts' },
            el('button', {
              type: 'button',
              class: 'sp-mail-btn',
              onclick: () => showCompose({
                outbox_id: d.id, to: (d.to || []).join(', '), cc: (d.cc || []).join(', '), bcc: (d.bcc || []).join(', '),
                subject: d.subject || '', body: d.body || '', attachments: d.attachments || [],
                account: d.account || resolveSendAccount(), title: '继续写草稿',
              }),
            }, '继续写'),
            el('button', {
              type: 'button',
              class: 'sp-mail-btn',
              onclick: async () => {
                if (!isFixtureMode()) await post(`/api/mailbox/outbox/${d.id}/cancel`, {});
                toast('已删除草稿');
                await reload();
              },
            }, '删掉')))))
      : null;

    const remoteSearchBar = query
      ? el('div', { class: 'sp-mail-remote-bar' },
        el('button', {
          type: 'button',
          class: 'sp-mail-btn',
          disabled: remoteSearching || null,
          onclick: async () => {
            if (remoteSearching) return;
            const myReqSeq = ++remoteSearchSeq;
            const reqQ = query;
            remoteSearching = true;
            paintList();
            try {
              const p = new URLSearchParams({ q: reqQ, limit: '20' });
              if (account && account !== 'all') p.set('account', account);
              const res = isFixtureMode() ? { query: reqQ, messages: [], errors: [] } : await api(`/api/mailbox/remote-search?${p}`);
              if (myReqSeq !== remoteSearchSeq || query !== reqQ) return;
              remoteHits = res;
              if (!res?.messages?.length) {
                if (res?.errors?.length) {
                  toast(`远端检索失败：${res.errors.map((e) => `${e.account}: ${e.error}`).join('；')}`, 'error');
                } else {
                  toast('远端历史邮件里也没找到匹配项');
                }
              }
            } catch (err) {
              if (myReqSeq !== remoteSearchSeq) return;
              toast(err?.message || '远端检索失败', 'error');
            } finally {
              if (myReqSeq === remoteSearchSeq) {
                remoteSearching = false;
                paintList();
              }
            }
          },
        }, remoteSearching ? '正在穿透检索远端历史…' : '穿透搜远端全历史邮件'),
        remoteHits?.query === query && remoteHits?.errors?.length && !remoteHits?.messages?.length
          ? el('p', { class: 'sp-mail-meta sp-mail-remote-err', role: 'alert' },
            `远端检索出错：${remoteHits.errors.map((e) => `${e.account}（${e.error}）`).join('；')}`)
          : null,
        remoteHits?.query === query && remoteHits?.messages?.length
          ? el('div', { class: 'sp-mail-remote-hits' },
            el('div', { class: 'sp-mail-time-group' }, `远端全历史命中 · ${remoteHits.messages.length}`),
            ...remoteHits.messages.map((rm) => el('button', {
              type: 'button',
              class: 'sp-mail-remote-row',
              onclick: () => void openTarget({ kind: 'mail', messageId: rm.id, account: rm.account }),
            },
              el('strong', {}, rm.subject || '（无主题）'),
              el('span', { class: 'sp-mail-meta' }, `${rm.from || rm.account} · ${ago(rm.date || '')}`))))
          : null)
      : null;

    listScroll.replaceChildren(...[
      renderPending(),
      draftBlock,
      trouble ? el('p', { class: 'sp-mail-meta', role: 'status' }, query ? `信搜不到：${trouble}` : `没读到：${trouble}`) : null,
      truncated && groupedNodes.length ? el('p', { class: 'sp-mail-meta', role: 'status' }, `部分未建索引的旧信仅扫了最近 ${box.search_scanned} 封。`) : null,
      groupedNodes.length ? el('div', { class: 'sp-mail-rows' }, ...groupedNodes) : (trouble ? null : el('div', { class: 'sp-mail-empty-inline' }, el('p', {}, emptyText), emptyAct)),
      loadMoreBtn,
      remoteSearchBar,
    ].filter(Boolean));

    renderBatchBar();

    if (focusedMore) (loadMoreBtn?.querySelector('button') || listScroll.querySelector('.sp-mail-rows .sp-mail-row:last-child'))?.focus({ preventScroll: true });
    if (focusedKey) {
      const keep = [...listScroll.querySelectorAll('.sp-mail-row')].find((r) => r.dataset.threadKey === focusedKey);
      keep?.focus?.({ preventScroll: true });
    }
  }

  async function loadMoreThreads() {
    if (busy || loadingMore || !box?.has_more) return;
    const target = box;
    const opts = { account, q: query, tab, unreadOnly, hasAttachment, domain: activeClusterDomain };
    const request = {};
    const ownsList = () => loadingMore === request && box === target
      && opts.account === account && opts.q === query && opts.tab === tab
      && opts.unreadOnly === unreadOnly && opts.hasAttachment === hasAttachment && opts.domain === activeClusterDomain;
    loadingMore = request;
    paintList();
    try {
      const more = await fetchThreads({
        ...opts, fresh: false, grouped: false,
        offset: (target.threads || []).length, limit: PAGE_SIZE,
      });
      if (!ownsList()) return;
      const seen = new Set((target.threads || []).map((x) => x.thread_key));
      for (const t of more.threads || []) {
        if (!seen.has(t.thread_key)) { seen.add(t.thread_key); target.threads.push(t); }
      }
      target.has_more = Boolean(more.has_more);
    } catch (err) {
      if (ownsList()) toast(err?.message || '加载更多失败', 'error');
    } finally {
      const repaint = ownsList();
      if (loadingMore === request) loadingMore = null;
      if (repaint) paintList();
    }
  }

  function showEmptyReader() {
    currentDetail = null;
    readPane.replaceChildren(el('div', { class: 'sp-mail-empty' },
      el('p', { class: 'sp-mail-empty-lead' }, tab === 'bundle' && !activeClusterDomain
        ? '高频自动消息已按平台折叠在左侧，点开查看或一键归入「分流存档」。'
        : '选左侧一组会话阅读，或按 C 写信。'),
      el('p', { class: 'sp-mail-meta sp-mail-kbd-hint' }, 'J/K 上下 · E 归档 · H 延后 · # 删除 · R 快回 · / 搜索 · ? 快捷键'),
      outbox.pending?.length ? el('p', { class: 'sp-mail-meta' }, `还有 ${outbox.pending.length} 封等你点发送。`) : null));
    reportPresence('邮箱', null);
  }

  function closeMessage() {
    selectedKey = '';
    selectedAccount = '';
    selectedMsgId = '';
    lastOpenTargetSig = '';
    paintList();
    showEmptyReader();
  }

  function renderOpenError({ title = '打不开这封原信', detail = '', accountHint = '', subjectHint = '', retryFn = null } = {}) {
    currentDetail = null;
    pendingOpenMsg = null;
    const hints = [
      accountHint && accountHint !== 'all' ? `所属邮箱：${accountHint}` : '',
      subjectHint ? `相关主题：${subjectHint}` : '',
    ].filter(Boolean).join(' · ');
    readPane.replaceChildren(
      el('div', { class: 'sp-mail-error-state', role: 'alert' },
        el('button', { type: 'button', class: 'sp-mail-back', onclick: closeMessage }, '‹ 收件箱'),
        el('h2', { class: 'sp-mail-error-title' }, title),
        el('p', { class: 'sp-mail-error', 'data-mail-open-error': '1' }, detail || '未能找到对应的原信。'),
        hints ? el('p', { class: 'sp-mail-meta' }, hints) : null,
        el('div', { class: 'sp-mail-error-acts' },
          el('button', { type: 'button', class: 'sp-mail-btn', onclick: closeMessage }, '回到收件箱'),
          typeof retryFn === 'function'
            ? el('button', { type: 'button', class: 'sp-mail-btn is-tonal', onclick: retryFn }, '重试')
            : null)),
    );
    reportPresence(`邮箱 · ${title}`, null);
  }

  const UNDO = { archive: 'unarchive', trash: 'untrash', unread: 'read', unarchive: 'archive', untrash: 'trash', snooze: 'unsnooze' };
  const DONE_WORDS = {
    archive: '归档了',
    trash: '删了，已移到废纸篓，30 天内能恢复',
    unread: '标成未读了',
    unarchive: '放回收件箱了',
    untrash: '从废纸篓拿回来了',
    snooze: '已延后',
    unsnooze: '已恢复到收件箱',
    clear_wait: '已结束等回复',
    wait_reply: '已加入等回复',
    to_focus: '已移入「值得看」',
    to_bundle: '已移入「自动聚合」',
    to_archive: '已移入「分流存档」',
  };
  const tidyingKeys = new Set();

  async function tidyThread(t, action, opts = {}) {
    const tk = t.thread_key || t.id;
    if (!tk || tidyingKeys.has(tk)) return;
    tidyingKeys.add(tk);
    if (opts.triggerBtn) opts.triggerBtn.disabled = true;
    let res = null;
    try {
      res = await runThreadAction(tk, action, {
        account: t.account || '',
        preset: opts.preset || '',
        until: opts.until || '',
        days: opts.days || 3,
      });
    } catch (err) {
      toast(err?.message || '没改成，稍后再试', 'error');
      return;
    } finally {
      tidyingKeys.delete(tk);
      if (opts.triggerBtn) opts.triggerBtn.disabled = false;
    }

    const list = box?.threads || [];
    const at = list.findIndex((x) => x.thread_key === tk);
    const row = at >= 0 ? list[at] : null;
    const removesRow = (action === 'archive' || action === 'trash' || action === 'snooze')
      || (action === 'unsnooze' && tab === 'snoozed')
      || (action === 'clear_wait' && tab === 'waiting')
      || (action === 'to_archive' && tab !== 'archived_noise' && tab !== 'all')
      || (action === 'to_focus' && tab === 'archived_noise');

    if (removesRow) {
      if (at >= 0) list.splice(at, 1);
      checkedKeys.delete(tk);
      if (box?.counts) {
        if (action === 'snooze') box.counts.snoozed = (box.counts.snoozed || 0) + 1;
        if (action === 'unsnooze') box.counts.snoozed = Math.max(0, (box.counts.snoozed || 0) - 1);
        if (action === 'clear_wait') box.counts.waiting = Math.max(0, (box.counts.waiting || 0) - 1);
        if (action === 'to_archive') box.counts.archived_noise = (box.counts.archived_noise || 0) + 1;
        if (tab === 'todo') box.counts.todo = list.length;
      }
      renderRail();
      if (selectedKey === tk) closeMessage();
      else paintList();
    } else if (action === 'unread') {
      if (row) { row.unread = true; row.unread_count = Math.max(1, row.unread_count || 0); }
      if (selectedKey === tk) closeMessage();
      else paintList();
    } else if (selectedKey === tk) {
      void openThread(tk, t.account || '');
    } else {
      void reload({ fresh: false, keepCompose: true, keepSearch: true });
    }

    const undo = UNDO[action];
    const doneMsg = opts.customToast || res?.note || `「${(t.subject || '这组邮件').slice(0, 24)}」${DONE_WORDS[action] || '改好了'}`;
    toast(doneMsg, 'ok', undo ? {
      action: {
        label: '撤销',
        run: async () => {
          try { await runThreadAction(tk, undo, { account: t.account || '' }); }
          catch (err) { toast(err?.message || '没撤销成', 'error'); return; }
          if (removesRow && row && !list.some((x) => x.thread_key === row.thread_key)) {
            list.splice(Math.max(0, at), 0, row);
            if (box?.counts) {
              if (action === 'snooze') box.counts.snoozed = Math.max(0, (box.counts.snoozed || 0) - 1);
              if (tab === 'todo') box.counts.todo = list.length;
            }
          }
          if (action === 'unread' && row) { row.unread = false; row.unread_count = 0; }
          renderRail();
          paintList();
        },
      },
    } : {});
  }

  async function muteSenderForThread(t, { unsubscribe = false } = {}) {
    const mid = t.latest_msg_id || t.id || '';
    if (!mid) return;
    const oneClick = Boolean(unsubscribe && t.one_click_unsubscribe);
    const title = oneClick
      ? `静音 ${t.from_name || t.from_addr || '此发件人'} 并发送一键退订？`
      : `静音 ${t.from_name || t.from_addr || '此发件人'}？`;
    const detail = oneClick
      ? '将写入静音规则、归档其历史收件，并向发件方发送 RFC 8058 一键退订请求（不含你的 Cookie）。'
      : '将写入静音规则并归档其收件箱来信，之后不再提醒（可随时在护盾中撤销）。';
    if (!await confirmDialog(title, { detail, confirm: oneClick ? '静音并退订' : '静音并归档', destructive: true })) return;
    try {
      let res;
      if (isFixtureMode()) {
        const hit = FIXTURE.threads.find((x) => x.thread_key === (t.thread_key || t.id));
        if (hit) { hit.box = 'archived'; hit.lane = 'archive'; }
        res = { ok: true, archived_count: 1, unsubscribed: oneClick, unsubscribe_error: '' };
      } else {
        res = await post(`/api/mailbox/messages/${encodeURIComponent(mid)}/mute-sender`, {
          archive_existing: true,
          unsubscribe: oneClick,
        });
      }
      const list = box?.threads || [];
      const at = list.findIndex((x) => x.thread_key === (t.thread_key || t.id));
      if (at >= 0) list.splice(at, 1);
      if (selectedKey === (t.thread_key || t.id)) closeMessage();
      else paintList();
      if (box?.counts && tab === 'todo') box.counts.todo = list.length;
      renderRail();
      const parts = [`已静音并归档 ${res.archived_count || 1} 封`];
      if (oneClick) parts.push(res.unsubscribed ? '已发送一键退订' : (res.unsubscribe_error || '未支持一键退订'));
      toast(parts.join(' · '));
    } catch (err) {
      toast(err?.message || '静音失败', 'error');
    }
  }

  let openSeq = 0;

  function buildMessageCard(m, { expanded, isLatest, isTarget = false, thread, seq, onReloadImages }) {
    const isOut = m.direction === 'outbound';
    const msgOwner = m.account || thread.account || '';
    const htmlContent = String(m.html || m.html_body || '').trim();
    const links = isOut ? [] : extractMailLinks(m);

    const card = el('section', {
      class: `sp-mail-msg-item${expanded ? ' is-expanded' : ' is-collapsed'}${isOut ? ' is-outbound' : ''}${isTarget ? ' is-target-msg' : ''}`,
      'data-msg-id': String(m.id || ''),
      ...(isTarget ? { 'data-target-msg': '1' } : {}),
    });

    const renderExpandedBody = () => {
      // 智能 HTML：高保真 Shadow DOM 隔离排版（无双滚动条）+ 引文折叠 + 原排版双语对照
      const autoHtml = shouldAutoHtml(m);
      let viewMode = htmlContent && (onReloadImages?.initialViewMode === 'html' || (onReloadImages?.initialViewMode !== 'text' && autoHtml))
        ? 'html'
        : 'text';
      let paperOverride = false;
      let trMode = 'original';
      let trBusy = false;
      const bodySlot = el('div', { class: 'sp-mail-body-slot' }, viewMode === 'html' ? el('p', { class: 'sp-mail-meta' }, '正在排版原信…') : buildPlainBodyWithFold(m.body || '（正文为空）'));

      const paintBody = async () => {
        const trMap = translationCache.get(m.id) || null;
        if (viewMode === 'html' && htmlContent) {
          const resolved = await inlineLocalApiImages(htmlContent);
          if (seq !== openSeq || viewMode !== 'html') return;
          const frameTheme = (!isLightStage() && !paperOverride) ? 'dark' : 'paper';
          bodySlot.replaceChildren(buildSafeMailReader(resolved, {
            theme: frameTheme,
            senderDomain: (m.from_addr || '').split('@')[1] || thread.sender_domain || '',
            translationMap: trMap,
            translationMode: trMode,
          }));
        } else {
          bodySlot.replaceChildren(buildPlainBodyWithFold(m.body || '（正文为空）', {
            translationMap: trMap,
            translationMode: trMode,
          }));
        }
      };
      if (viewMode === 'html') void paintBody();

      const trBtn = el('button', {
        type: 'button',
        class: 'sp-mail-chip',
        title: '走箱庭模型网关一键原排版双语对照翻译',
        onclick: async () => {
          if (trBusy) return;
          if (trMode === 'bilingual') {
            trMode = 'translated';
            trBtn.textContent = '仅译文（切原文）';
            trBtn.classList.add('is-on');
            void paintBody();
            return;
          }
          if (trMode === 'translated') {
            trMode = 'original';
            trBtn.textContent = '双语对照';
            trBtn.classList.remove('is-on');
            void paintBody();
            return;
          }
          if (!translationCache.has(m.id)) {
            trBusy = true;
            trBtn.textContent = '翻译中…';
            try {
              const res = isFixtureMode()
                ? { segments: [] }
                : await post(`/api/mailbox/messages/${encodeURIComponent(m.id)}/translate`, { target_lang: 'zh-CN', account: msgOwner });
              const map = new Map();
              for (const seg of res?.segments || []) {
                if (seg.src && seg.dst) map.set(seg.src, seg.dst);
              }
              translationCache.set(m.id, map);
              if (res?.partial_error) toast(res.partial_error, 'info');
            } catch (err) {
              if (seq === openSeq) {
                toast(err?.message || '翻译失败', 'error');
                trBtn.textContent = '双语对照';
              }
              trBusy = false;
              return;
            }
            trBusy = false;
            if (seq !== openSeq) return;
          }
          trMode = 'bilingual';
          trBtn.textContent = '双语中（切仅译文）';
          trBtn.classList.add('is-on');
          void paintBody();
        },
      }, '双语对照');

      const secBanner = buildPhishingBanner(m.security);
      const icsCard = buildIcsCard(m.ics_invite, {
        onRespond: async (act) => {
          if (isFixtureMode()) { toast('夹具里已响应日程'); return { ok: true, replied: false }; }
          const r = await post(`/api/mailbox/messages/${encodeURIComponent(m.id)}/ics-rsvp`, {
            status: act, account: msgOwner, send_reply: true,
          });
          if (r?.calendar_updated === false) {
            toast(r.calendar_note || '这场是 Google 上的重复日程，日历没有改');
          } else if (r?.reply_error) {
            toast(`已写入箱庭日历，但回执邮件未发出：${r.reply_error}`, 'error');
          } else {
            toast(r?.replied ? '已更新箱庭日历并发送回执' : '已更新箱庭日历');
          }
          return r;
        },
      });

      const htmlBtn = htmlContent
        ? el('button', {
          type: 'button',
          class: `sp-mail-chip${viewMode === 'html' ? ' is-on' : ''}`,
          onclick: () => {
            viewMode = 'html';
            htmlBtn.classList.add('is-on');
            textBtn.classList.remove('is-on');
            if (paperBtn) paperBtn.hidden = isLightStage();
            void paintBody();
          },
        }, '智能排版')
        : null;
      const textBtn = el('button', {
        type: 'button',
        class: `sp-mail-chip${viewMode === 'text' ? ' is-on' : ''}`,
        onclick: () => {
          viewMode = 'text';
          textBtn.classList.add('is-on');
          htmlBtn?.classList.remove('is-on');
          if (paperBtn) paperBtn.hidden = true;
          void paintBody();
        },
      }, '纯文本');
      const paperBtn = htmlContent
        ? el('button', {
          type: 'button',
          class: `sp-mail-chip${paperOverride ? ' is-on' : ''}`,
          hidden: (viewMode !== 'html' || isLightStage()) || null,
          title: '切换暖白纸底色（适合黑字透明 Logo 邮件）',
          onclick: () => {
            paperOverride = !paperOverride;
            paperBtn.classList.toggle('is-on', paperOverride);
            void paintBody();
          },
        }, '白纸原色')
        : null;

      const imgBanner = m.has_remote_images && !m.images_loaded && htmlContent
        ? el('div', { class: 'sp-mail-img-banner' },
          el('span', {}, '已隐藏外部图片（防追踪）'),
          el('button', {
            type: 'button',
            class: 'sp-mail-btn',
            onclick: () => void openThread(thread.thread_key, msgOwner, { showImages: true, initialViewMode: 'html' }),
          }, '加载图片'),
          m.from_addr
            ? el('button', {
              type: 'button',
              class: 'sp-mail-btn',
              onclick: async () => {
                try {
                  if (!isFixtureMode()) await post('/api/mailbox/image-trust', { sender: m.from_addr });
                  toast(`以后自动显示 ${m.from_addr} 的图片`);
                  void openThread(thread.thread_key, msgOwner, { showImages: true, initialViewMode: 'html' });
                } catch (err) { toast(err?.message || '设置失败', 'error'); }
              },
            }, '信任此发件人')
            : null)
        : null;

      const finTxs = (m.finance_links?.transactions || []).filter((t) => !t.voided);
      const finSubs = m.finance_links?.subscriptions || [];
      const finBars = [];
      for (const tx of finTxs) {
        const sign = tx.direction === '支出' ? '-' : (tx.direction === '收入' ? '+' : '');
        const stageTag = tx.auth_stage === 'preauth' ? ' · 预授权' : '';
        finBars.push(el('div', { class: 'sp-mail-fin-strip' },
          el('span', { class: 'sp-mail-fin-text' },
            `已记入${tx.book || '个人收支'} · ${tx.merchant || tx.category} ${sign}${fmtMailMoney(tx.amount, tx.currency)}（${tx.category || '日常'}${stageTag}）`),
          el('button', {
            type: 'button',
            class: 'sp-mail-btn',
            onclick: () => openCellarSheet({
              kind: tx.sheet_kind || 'personal_finance',
              id: String(tx.tx_id),
              label: tx.merchant || '账单核对',
              onAskNijika,
              onChanged: () => { void reload({ keepSearch: true }); void openThread(thread.thread_key, msgOwner); },
            }),
          }, '核对账单')));
      }
      if (finSubs.length) {
        const subNames = finSubs.map((s) => `${s.service} ${fmtMailMoney(s.amount, s.currency)}`).join('、');
        const sched = finSubs[0]?.scheduled_on ? `（${finSubs[0].scheduled_on} 扣款）` : '';
        finBars.push(el('div', { class: 'sp-mail-fin-strip' },
          el('span', { class: 'sp-mail-fin-text' }, `已核对固定消费 · ${subNames}${sched}`),
          el('button', {
            type: 'button',
            class: 'sp-mail-btn',
            onclick: () => openCellarSheet({
              kind: finSubs[0].sheet_kind || 'personal_finance',
              id: 'subscriptions',
              label: '固定消费',
              onAskNijika,
              onChanged: () => { void reload({ keepSearch: true }); void openThread(thread.thread_key, msgOwner); },
            }),
          }, '查看固定消费')));
      }

      const outTag = isOut
        ? el('span', { class: 'sp-mail-out-tag' }, m.status === 'pending' ? '待发送' : m.status === 'sent' ? '已发送' : m.status || '发件')
        : null;

      const attsRow = (m.attachments || []).length
        ? el('p', { class: 'sp-mail-meta sp-mail-atts' }, '附件：', ...(m.attachments || []).map((a) => {
          const sz = a.size ? ` (${Math.max(1, Math.round(a.size / 1024))} KB)` : '';
          const pid = a.part_id || '';
          if (!pid || isFixtureMode()) return el('span', { class: 'sp-mail-chip is-quiet' }, `${a.name || '附件'}${sz}`);
          const baseHref = `/api/mailbox/messages/${encodeURIComponent(m.id)}/attachments/${encodeURIComponent(pid)}${msgOwner ? `?account=${encodeURIComponent(msgOwner)}` : ''}`;
          const previewable = /^(image\/(?!svg)|application\/pdf)/.test(a.type || a.mime || '');
          return el('span', { class: 'sp-mail-att-group' },
            el('a', { class: 'sp-mail-chip sp-mail-att-link', href: baseHref, download: a.name || 'attachment' }, `${a.name || '附件'}${sz} ↓`),
            previewable ? el('a', { class: 'sp-mail-chip sp-mail-att-link', href: `${baseHref}${baseHref.includes('?') ? '&' : '?'}inline=1`, target: '_blank', rel: 'noopener' }, '预览') : null);
        }))
        : null;

      return [
        el('div', {
          class: `sp-mail-msg-head${!isLatest ? ' is-collapsible' : ''}`,
          ...(isLatest ? {} : {
            role: 'button',
            tabindex: '0',
            title: '点击收起这封历史往来',
            onclick: () => paintCollapsed(),
            onkeydown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); paintCollapsed(); } },
          }),
        },
          el('p', { class: 'sp-mail-letter-from' },
            outTag,
            el('strong', {}, m.from_name || m.from || ''),
            !isOut && m.from_addr && m.from_addr !== m.from_name ? el('span', { class: 'sp-mail-from-addr' }, m.from_addr) : null,
            el('span', { class: 'num' }, clock(m.date)))),
        (m.to || m.cc)
          ? el('p', { class: 'sp-mail-meta' },
            m.to ? el('span', {}, `给 ${m.to}`) : null,
            m.cc ? el('span', {}, `${m.to ? ' · ' : ''}抄送 ${m.cc}`) : null)
          : null,
        attsRow,
        ...finBars,
        links.length
          ? el('details', { class: 'sp-mail-links-fold' },
            el('summary', {}, `链接 · ${links.length}`),
            el('div', { class: 'sp-mail-links' },
              ...links.map((lk) => el('button', {
                type: 'button',
                class: 'sp-mail-link',
                onclick: () => void confirmExternalLink(lk.url, (m.from_addr || '').split('@')[1] || thread.sender_domain || ''),
              }, `${lk.label} ↗`))))
          : null,
        el('div', { class: 'sp-mail-body-wrap' },
          secBanner,
          icsCard,
          imgBanner,
          el('div', { class: 'sp-mail-body-tools' }, ...(htmlContent ? [htmlBtn, textBtn, paperBtn, trBtn] : [trBtn])),
          bodySlot),
        m.truncated ? el('p', { class: 'sp-mail-meta' }, '太长了，后面没显示；完整的到邮箱服务商网页里看。') : null,
      ].filter(Boolean);
    };

    const paintExpanded = () => {
      card.classList.remove('is-collapsed');
      card.classList.add('is-expanded');
      card.replaceChildren(...renderExpandedBody());
    };

    const paintCollapsed = () => {
      card.classList.remove('is-expanded');
      card.classList.add('is-collapsed');
      const snip = m.snippet || String(m.body || '').replace(/\s+/g, ' ').slice(0, 120);
      card.replaceChildren(
        el('button', {
          type: 'button',
          class: 'sp-mail-msg-collapsed-row',
          onclick: () => paintExpanded(),
        },
          isOut ? el('span', { class: 'sp-mail-out-tag' }, m.status === 'pending' ? '待发' : '已发') : null,
          el('strong', { class: 'sp-mail-msg-collapsed-from' }, m.from_name || m.from || '发件人'),
          el('span', { class: 'sp-mail-msg-collapsed-snip' }, snip),
          el('span', { class: 'sp-mail-msg-collapsed-date num' }, clock(m.date))),
      );
    };

    if (expanded) paintExpanded();
    else paintCollapsed();
    return card;
  }

  async function openThread(threadKey, msgAccount = '', {
    showImages = false,
    initialViewMode = '',
    targetMessageId = '',
    targetSubject = '',
    strictTarget = false,
  } = {}) {
    const seq = ++openSeq;
    const reqKey = String(threadKey || '').trim();
    const wantAcct = msgAccount && msgAccount !== 'all' ? String(msgAccount).trim() : '';
    const wantMid = String(targetMessageId || '').trim();
    selectedKey = reqKey;
    selectedAccount = wantAcct;
    selectedMsgId = wantMid;
    currentDetail = null;
    if (listScroll.querySelector('.sp-mail-row')) syncListSelection();
    else paintList();
    if (!isComposing()) {
      readPane.replaceChildren(
        el('div', { class: 'sp-mail-loading-state' },
          el('p', { class: 'sp-mail-meta sp-mail-loading' }, '正在打开原信…')),
      );
    }

    try {
      const owner = wantAcct || (strictTarget ? '' : ((box?.account !== 'all' ? box?.account : '') || account));
      const detail = await fetchThreadDetail(reqKey, owner === 'all' ? '' : owner, {
        showImages,
        messageId: wantMid,
      });
      if (seq !== openSeq || isComposing()) return;
      currentDetail = detail;
      const th = detail.thread;
      const msgs = detail.messages || [];
      const latestIn = [...msgs].reverse().find((x) => x.direction === 'inbound') || msgs[msgs.length - 1];
      const msgOwner = th.account || (owner === 'all' ? '' : owner);
      selectedKey = String(th.thread_key || reqKey);
      selectedAccount = String(msgOwner || '');
      const focusMsgId = String(th.target_msg_id || wantMid || '').trim();
      selectedMsgId = focusMsgId;

      if (strictTarget && msgOwner && account !== 'all' && account.toLowerCase() !== msgOwner.toLowerCase()) {
        account = msgOwner;
        void reload({ fresh: false, preserveOpen: true });
      }
      if (listScroll.querySelector('.sp-mail-row')) {
        syncListSelection();
        const rowEl = listScroll.querySelector(`.sp-mail-row[data-thread-key="${CSS.escape(selectedKey)}"]`);
        rowEl?.scrollIntoView?.({ block: 'nearest' });
      }

      reportPresence(th.subject || '无主题', {
        kind: 'mail',
        id: String(focusMsgId || th.latest_msg_id || th.thread_key),
        title: '邮箱 · 读信',
      });

      const listHit = (box?.threads || []).find((x) => x.thread_key === th.thread_key);
      if ((th.unread_count > 0 || listHit?.unread === true) && th.can_modify) {
        if (listHit) { listHit.unread = false; listHit.unread_count = 0; }
        th.unread_count = 0;
        listScroll.querySelector(`.sp-mail-row[data-thread-key="${CSS.escape(String(th.thread_key))}"]`)?.classList.remove('is-unread');
        void runThreadAction(th.thread_key, 'read', { account: msgOwner }).catch(() => {});
      }

      const tidy = (action, e) => tidyThread({ thread_key: th.thread_key, subject: th.subject, account: msgOwner }, action, { triggerBtn: e?.currentTarget || null });

      const openFullReply = (draftBody = '') => {
        const m = latestIn || {};
        const quoted = `${m.date ? new Date(m.date).toLocaleString('ja-JP', { dateStyle: 'medium', timeStyle: 'short' }) : ''} ${m.from || ''}:\n${(m.body || '').split('\n').slice(0, 40).map((l) => `> ${l}`).join('\n')}`;
        showCompose({
          to: m.reply_to || m.from || '',
          subject: /^(re|回复|返信)\s*[:：]/i.test(th.subject || '') ? th.subject : `Re: ${th.subject || ''}`,
          body: draftBody ? `${draftBody}\n\n${quoted}` : `\n\n${quoted}`,
          title: '回信',
          account: msgOwner,
          lockAccount: true,
          reply_to: latestIn?.direction === 'inbound' ? latestIn.id : '',
        });
      };
      const openReplyAll = () => {
        if (!latestIn) return;
        showCompose(buildReplyAllSeed({ ...latestIn, subject: th.subject || latestIn.subject }, msgOwner));
      };
      const openForward = () => {
        const srcMsg = latestIn || msgs[msgs.length - 1];
        if (!srcMsg) return;
        showCompose(buildForwardSeed({ ...srcMsg, subject: th.subject || srcMsg.subject }, msgOwner));
      };

      // 顶部克制动作（归档 / 延后 / 删除 / 标未读 / 更多···含完整回信、全部回复、转发）
      const hasFin = msgs.some((m) => (m.finance_links?.transactions || []).some((t) => !t.voided) || (m.finance_links?.subscriptions || []).length);
      const moreItems = [
        th.can_reply ? { label: '完整回信…', run: () => openFullReply() } : null,
        (th.can_reply && latestIn) ? { label: '全部回复…', run: () => openReplyAll() } : null,
        th.can_reply ? { label: '转发此信…', run: () => openForward() } : null,
        (!hasFin && latestIn) ? {
          label: '记入账本…',
          run: () => openFinanceCreateDialog({
            book: '个人收支',
            seed: {
              merchant: latestIn.from_name || '',
              on_date: (latestIn.date || '').slice(0, 10) || undefined,
              note: th.subject ? `${th.subject}（来信 #${latestIn.id}）` : `来信 #${latestIn.id}`,
            },
            onSaved: () => { void reload({ keepSearch: true }); },
          }),
        } : null,
        (typeof onAskNijika === 'function' && latestIn) ? {
          label: '加入日历',
          run: () => onAskNijika(threadTalkContext(th, latestIn, {
            prompt: `请按这封主题「${th.subject || '无主题'}」的邮件直接帮我在日历建一条日程并附原信备注`,
            autoSend: true,
          })),
        } : null,
        (typeof onAskNijika === 'function' && latestIn) ? {
          label: '交小夏盯件 / 带去对话',
          run: () => onAskNijika(threadTalkContext(th, latestIn, {
            prompt: `帮我看看这封来自 ${latestIn.from_name || latestIn.from || '发件人'} 的邮件「${th.subject || '无主题'}」`,
            focusInput: true,
          })),
        } : null,
        latestIn ? {
          label: th.one_click_unsubscribe ? '静音并一键退订' : '静音此发件人',
          run: () => void muteSenderForThread({
            ...th,
            latest_msg_id: latestIn.id,
            from_name: latestIn.from_name,
            from_addr: latestIn.from_addr,
          }, { unsubscribe: Boolean(th.one_click_unsubscribe) }),
        } : null,
        th.gmail_url ? { label: '在 Gmail 打开 ↗', href: th.gmail_url } : null,
      ].filter(Boolean);

      const actionBtns = th.can_modify
        ? (th.box === 'trash'
          ? [el('button', { type: 'button', class: 'sp-mail-btn', onclick: (e) => tidy('untrash', e) }, '从废纸篓拿回来')]
          : [
            th.box === 'archived'
              ? el('button', { type: 'button', class: 'sp-mail-btn', onclick: (e) => tidy('unarchive', e) }, spIcon('inbox'), el('span', {}, '放回收件箱'))
              : el('button', { type: 'button', class: 'sp-mail-btn', title: '归档（E）', onclick: (e) => tidy('archive', e) }, spIcon('archive'), el('span', {}, '归档')),
            th.is_snoozed
              ? el('button', { type: 'button', class: 'sp-mail-btn', onclick: (e) => tidy('unsnooze', e) }, spIcon('clock'), el('span', {}, '取消延后'))
              : el('button', { type: 'button', class: 'sp-mail-btn', title: '延后（H）', onclick: (e) => openSnoozePopover(th, e.currentTarget) }, spIcon('clock'), el('span', {}, '延后')),
            el('button', { type: 'button', class: 'sp-mail-btn', title: '删除（#）', onclick: (e) => tidy('trash', e) }, spIcon('trash'), el('span', {}, '删除')),
            el('button', { type: 'button', class: 'sp-mail-btn', title: '标成未读（U）', onclick: (e) => tidy('unread', e) }, spIcon('mailUnread'), el('span', {}, '标成未读')),
          ])
        : th.modify_needs_reconnect
          ? [el('a', { class: 'sp-mail-btn', href: '/api/connect/gmail/start' }, '要归档删除：重新连接 Gmail')]
          : [];

      const moreBtn = moreItems.length
        ? el('button', {
          type: 'button',
          class: 'sp-mail-btn sp-mail-more-btn',
          'aria-label': '更多操作',
          title: '更多操作（记账 / 日历 / 退订 / 完整回信）',
          onclick: (e) => openMoreMenu(moreItems, e.currentTarget),
        }, spIcon('more'))
        : null;

      // 上下文状态条 + 完整摘要条（绝不截断，让阅读台一眼看完摘要与待办）
      // 只允许处理摘要所指的原信。已办、缺失或指向另一封时，不能从列表补回旧待办。
      const actionMsg = msgs.find((m) => m.direction === 'inbound' && m.id && m.id === th.action_msg_id
        && (!wantMid || m.id === wantMid));
      const threadAction = String((isFixtureMode() ? th.action || listHit?.action : actionMsg?.action) || '').trim();
      const threadSummary = String(th.summary ?? latestIn?.summary ?? listHit?.summary ?? '').trim();
      const threadDue = th.due || '';

      let statusStrip = null;
      if (th.is_snoozed) {
        statusStrip = el('div', { class: 'sp-mail-state-bar' },
          el('span', {}, `已延后至 ${formatSnoozeLabel(th.snoozed_until)}`),
          el('button', { type: 'button', class: 'sp-mail-btn', onclick: (e) => tidy('unsnooze', e) }, '立刻恢复'));
      } else if (th.waiting_reply_since) {
        statusStrip = el('div', { class: `sp-mail-state-bar${th.waiting_overdue ? ' is-warn' : ''}` },
          el('span', {}, formatWaitingBadge(th)),
          el('button', { type: 'button', class: 'sp-mail-btn', onclick: (e) => tidy('clear_wait', e) }, '结束等待'));
      } else if (th.has_action && threadAction) {
        statusStrip = el('div', { class: 'sp-mail-state-bar is-action' },
          el('span', {}, `待办：${threadAction}`),
          el('button', {
            type: 'button',
            class: 'sp-mail-btn is-tonal',
            onclick: async (e) => {
              const btn = e.currentTarget;
              btn.disabled = true;
              try {
                if (isFixtureMode()) { if (listHit) listHit.has_action = false; }
                else await post('/api/mail/info/done', { ids: [actionMsg.id] });
                toast('记成处理了');
                await reload();
              } catch (err) {
                btn.disabled = false;
                toast(err?.message || '操作失败', 'error');
                if (err.code === 'mail_no_change') await reload();
              }
            },
          }, '标为已处理'));
      }

      const summaryStrip = (threadSummary && (!statusStrip || threadSummary !== threadAction))
        ? buildSummaryStrip(threadSummary, { due: threadDue })
        : null;

      const screenerBar = buildScreenerBar({
        profile: detail.sender_profile,
        onApplyRoute: async (payload, label) => {
          const res = isFixtureMode()
            ? FIXTURE.applyRoute(payload)
            : await post('/api/mailbox/sender-routes', { ...payload, apply_existing: true });
          const summary = payload.route === 'archive' && payload.allow_urgent
            ? `已筛选 ${payload.display_name}：保留 ${res.kept_focus || 0} 组需处理，${res.archived_noise || 0} 组常规通知归入「分流存档」`
            : `已为 ${payload.display_name} 设为「${label}」（影响 ${res.affected || 1} 组会话）`;
          toast(summary, 'ok', res?.rule?.id ? {
            action: {
              label: '撤销',
              run: async () => {
                if (isFixtureMode()) FIXTURE.deleteRoute(res.rule.id);
                else await api(`/api/mailbox/sender-routes/${res.rule.id}`, { method: 'DELETE' });
                await reload({ fresh: false });
              },
            },
          } : {});
          if (payload.route === 'archive' && tab !== 'archived_noise' && tab !== 'all') selectedKey = '';
          await reload({ fresh: false });
        },
        onDeleteRoute: async (routeId, name) => {
          if (isFixtureMode()) FIXTURE.deleteRoute(routeId);
          else await api(`/api/mailbox/sender-routes/${routeId}`, { method: 'DELETE' });
          toast(`已撤销 ${name} 的分流规则`);
          await reload({ fresh: false });
        },
      });

      // 超长会话中间折叠（>3 封时首封 + 「展开更早 N 封历史往来」 + 末 2 封，81 封长链一秒直达最新一封）；
      // 若指定打开的是历史中的某一封原信，直接展开目标原信，绝不折叠藏起。
      const timelineEl = el('div', { class: 'sp-mail-timeline' });
      let targetIdx = focusMsgId ? msgs.findIndex((m) => String(m.id) === focusMsgId) : -1;
      const hasExplicitTarget = Boolean(wantMid && targetIdx >= 0);
      if (targetIdx < 0) targetIdx = Math.max(0, msgs.length - 1);
      const mkCard = (m, idx) => {
        const isLatest = idx === msgs.length - 1;
        const isTarget = hasExplicitTarget && idx === targetIdx;
        return buildMessageCard(m, {
          expanded: hasExplicitTarget ? (isTarget || isLatest) : isLatest,
          isLatest,
          isTarget,
          thread: th,
          seq,
          onReloadImages: { initialViewMode },
        });
      };

      const targetInMiddle = msgs.length > 3 && targetIdx > 0 && targetIdx < msgs.length - 2;
      if (msgs.length > 3 && !targetInMiddle) {
        const middleMsgs = msgs.slice(1, msgs.length - 2);
        const foldSlot = el('div', { class: 'sp-mail-fold-slot' });
        const foldBtn = el('button', {
          type: 'button',
          class: 'sp-mail-fold-pill',
          onclick: () => {
            foldSlot.replaceChildren(...middleMsgs.map((m, i) => mkCard(m, i + 1)));
          },
        }, el('span', {}, `展开更早 ${middleMsgs.length} 封历史往来`));
        foldSlot.append(foldBtn);
        timelineEl.append(
          mkCard(msgs[0], 0),
          foldSlot,
          mkCard(msgs[msgs.length - 2], msgs.length - 2),
          mkCard(msgs[msgs.length - 1], msgs.length - 1),
        );
      } else {
        msgs.forEach((m, idx) => timelineEl.append(mkCard(m, idx)));
      }

      // 底部可折叠 44px 快回胶囊（默认不挤正文，点击或按 R 展开）
      let quickReplyWrap = null;
      if (th.can_reply && latestIn) {
        const draftKey = msgOwner && th.thread_key && latestIn.id
          ? JSON.stringify([msgOwner, th.thread_key, latestIn.id])
          : '';
        const oldDraft = quickReplyDrafts.get(draftKey);
        let qrExpanded = Boolean(oldDraft?.body);
        let waitOn = Boolean(oldDraft?.waitOn);
        const qrInput = el('textarea', {
          class: 'sp-mail-qr-input',
          rows: '3',
          placeholder: `回给 ${latestIn.from_name || latestIn.from || '对方'}…（⌘Enter 发送，Esc 收起）`,
          'aria-label': '快速回复正文',
        });
        qrInput.value = oldDraft?.body || '';
        const rememberQuickReply = () => {
          if (!draftKey) return;
          quickReplyDrafts.delete(draftKey);
          if (!qrInput.value.trim()) return;
          if (quickReplyDrafts.size >= 20) quickReplyDrafts.delete(quickReplyDrafts.keys().next().value);
          quickReplyDrafts.set(draftKey, { body: qrInput.value, waitOn });
        };
        qrInput.addEventListener('input', rememberQuickReply);
        const clearSentDraft = (text) => {
          if (quickReplyDrafts.get(draftKey)?.body.trim() === text) quickReplyDrafts.delete(draftKey);
        };
        const waitBtn = el('button', {
          type: 'button',
          class: `sp-mail-chip${waitOn ? ' is-on' : ''}`,
          'aria-pressed': String(waitOn),
          onclick: () => {
            waitOn = !waitOn;
            waitBtn.classList.toggle('is-on', waitOn);
            waitBtn.setAttribute('aria-pressed', waitOn ? 'true' : 'false');
            rememberQuickReply();
          },
        }, '等回复（3天）');
        const qrSend = el('button', {
          type: 'button',
          class: 'sp-mail-btn is-tonal',
          onclick: async () => {
            const text = qrInput.value.trim();
            if (!text || qrSend.disabled) { qrInput.focus(); return; }
            qrSend.disabled = true;
            qrSend.textContent = '发送中…';
            try {
              if (isFixtureMode()) {
                const hit = FIXTURE.threads.find((x) => x.thread_key === th.thread_key);
                if (hit) {
                  hit.timeline.push({
                    id: `outbox:${Date.now()}`,
                    direction: 'outbound',
                    status: 'sent',
                    account: msgOwner,
                    from: msgOwner,
                    from_name: '我',
                    to: latestIn.from || '',
                    subject: `Re: ${th.subject}`,
                    body: text,
                    snippet: text.slice(0, 100),
                    date: new Date().toISOString(),
                    created_by: 'owner:fixture',
                  });
                  hit.message_count = hit.timeline.length;
                  if (waitOn) {
                    hit.waiting_reply_since = new Date().toISOString();
                    hit.waiting_reply_due = new Date(Date.now() + 3 * 86_400_000).toISOString();
                  }
                }
                clearSentDraft(text);
                toast(waitOn ? '已发送并加入等回复' : '发出去了');
                await reload({ fresh: false });
                return;
              }
              const qrRes = await post('/api/mailbox/outbox', {
                to: latestIn.reply_to || latestIn.from,
                subject: /^(re|回复|返信)\s*[:：]/i.test(th.subject || '') ? th.subject : `Re: ${th.subject || ''}`,
                body: text,
                account: msgOwner,
                reply_to: latestIn.direction === 'inbound' ? latestIn.id : undefined,
                send: true,
                undo_seconds: 10,
                ...(waitOn ? { wait_reply_days: 3 } : {}),
              });
              clearSentDraft(text);
              qrInput.value = '';
              qrSend.disabled = false;
              qrSend.textContent = '发送';
              setQrExpanded(false);
              if (qrRes?.status === 'queued') {
                showUndoSendBanner(qrRes, {
                  account: msgOwner,
                  reply_to: latestIn.direction === 'inbound' ? latestIn.id : '',
                  title: '回信',
                });
              } else {
                toast(waitOn ? '发出去了，已记入等回复' : '发出去了');
              }
              await reload({ fresh: false, preserveOpen: true });
            } catch (err) {
              toast(err?.message || '发送失败', 'error');
              qrSend.disabled = false;
              qrSend.textContent = '发送';
            }
          },
        }, '发送');

        const setQrExpanded = (open) => {
          qrExpanded = open;
          quickReplyWrap.classList.toggle('is-expanded', qrExpanded);
          if (qrExpanded) setTimeout(() => qrInput.focus(), 0);
        };

        qrInput.addEventListener('keydown', (e) => {
          if ((e.metaKey || e.ctrlKey) && e.key === 'Enter' && !e.isComposing && e.keyCode !== 229) {
            e.preventDefault();
            qrSend.click();
          } else if (e.key === 'Escape' && !qrInput.value.trim()) {
            e.preventDefault();
            e.stopPropagation();
            qrInput.blur();
            setQrExpanded(false);
          }
        });

        const askDraftBtn = typeof onAskNijika === 'function'
          ? el('button', {
            type: 'button',
            class: 'sp-mail-chip',
            onclick: (e) => {
              e.stopPropagation();
              const text = String(latestIn.body || latestIn.snippet || '');
              const excerpt = text.slice(0, 280).replace(/[\uD800-\uDBFF]$/, '');
              const caveat = !excerpt.trim() ? '这里没有正文，请先核对原信，读不到就问我。'
                : !latestIn.body || latestIn.truncated || excerpt.length < text.length
                  ? '以下仅为节选，请先核对原信，读不到就问我。\n' : '';
              onAskNijika(threadTalkContext(th, latestIn, {
                prompt: `帮我拟这封信的回信草稿（来自 ${latestIn.from_name || latestIn.from || '发件人'}，主题「${th.subject || '无主题'}」）：\n${caveat}${excerpt}`,
              }));
            },
          }, '让小夏拟一句')
          : null;

        quickReplyWrap = el('div', { class: `sp-mail-quick-reply${qrExpanded ? ' is-expanded' : ''}` },
          el('div', {
            class: 'sp-mail-qr-collapsed',
            role: 'button',
            tabindex: '0',
            onclick: () => setQrExpanded(true),
            onkeydown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setQrExpanded(true); } },
          },
            spIcon('reply', 'sp-ico sp-mail-qr-ico'),
            el('span', { class: 'sp-mail-qr-from' },
              el('span', { class: 'sp-mail-acct-dot', 'data-color': th.account_color || 'amber' }),
              `回自 ${msgOwner} · 给 ${latestIn.from_name || latestIn.from || '对方'}`),
            el('div', { class: 'sp-mail-qr-head-acts' },
              askDraftBtn,
              el('span', { class: 'sp-mail-qr-kbd' }, 'R'))),
          el('div', { class: 'sp-mail-qr-editor' },
            el('div', { class: 'sp-mail-qr-head' },
              el('span', { class: 'sp-mail-qr-from' },
                el('span', { class: 'sp-mail-acct-dot', 'data-color': th.account_color || 'amber' }),
                `回自 ${msgOwner} · 给 ${latestIn.from_name || latestIn.from || '对方'}`),
              el('div', { class: 'sp-mail-qr-head-acts' },
                el('button', { type: 'button', class: 'sp-mail-chip', onclick: () => openFullReply(qrInput.value.trim()) }, '完整写信'),
                el('button', { type: 'button', class: 'sp-mail-chip', onclick: () => setQrExpanded(false) }, '收起'))),
            qrInput,
            el('div', { class: 'sp-mail-qr-foot' }, waitBtn, qrSend)));
        quickReplyWrap._expandReply = () => setQrExpanded(true);
      }

      const scrollBody = el('div', { class: 'sp-mail-thread-scroll' },
        el('header', { class: 'sp-mail-letter-head' },
          el('button', { type: 'button', class: 'sp-mail-back', onclick: closeMessage }, '‹ 收件箱'),
          el('div', { class: 'sp-mail-letter-top' },
            el('div', { class: 'sp-mail-letter-title-row' },
              el('h2', { class: 'sp-mail-letter-subj' }, th.subject || '（无主题）'),
              th.account_label
                ? el('span', { class: 'sp-mail-acct-tag', title: msgOwner },
                  el('span', { class: 'sp-mail-acct-dot', 'data-color': th.account_color || 'amber' }),
                  th.account_label)
                : null,
              msgs.length > 1 ? el('span', { class: 'sp-mail-thread-count num' }, `${msgs.length} 封`) : null),
            el('div', { class: 'sp-mail-letter-acts' }, ...actionBtns, moreBtn)),
          statusStrip,
          summaryStrip,
          screenerBar),
        timelineEl);

      readPane.replaceChildren(
        el('article', {
          class: 'sp-mail-letter',
          'data-thread-key': String(th.thread_key || ''),
          'data-account': String(msgOwner || ''),
          ...(focusMsgId ? { 'data-target-msg-id': focusMsgId } : {}),
        }, scrollBody, quickReplyWrap),
      );
      if (hasExplicitTarget) {
        const targetNode = readPane.querySelector('.sp-mail-msg-item[data-target-msg="1"]');
        targetNode?.scrollIntoView?.({ block: 'nearest' });
      }
    } catch (err) {
      if (seq !== openSeq || isComposing()) return;
      const errMsg = err?.message || String(err) || '未能读取这封邮件';
      const isMissing = /找不到|没有这封|删了|已删除|不存在|编号不对|缺少邮件编号/.test(errMsg);
      renderOpenError({
        title: isMissing ? '找不到这封原信' : '打不开这封原信',
        detail: errMsg,
        accountHint: wantAcct || selectedAccount || '',
        subjectHint: targetSubject,
        retryFn: () => void openThread(reqKey, wantAcct, {
          showImages,
          initialViewMode,
          targetMessageId: wantMid,
          targetSubject,
          strictTarget,
        }),
      });
    }
  }

  async function reload({ fresh = false, keepCompose = false, keepSearch = false, preserveOpen = false } = {}) {
    const mySeq = ++reloadSeq;
    loadingMore = null;
    reloadNotice.hidden = true;
    const scopeChanged = listScope !== null && listScope !== listScopeKey();
    if (scopeChanged && box) {
      box = { ...box, threads: [], clusters: [], has_more: false };
      checkedKeys.clear(); lastCheckedIdx = -1; renderBatchBar();
      if (!preserveOpen && !selectedKey && !isComposing()) { ++openSeq; showEmptyReader(); }
    }
    const holdCompose = keepCompose && isComposing();
    const searchCap = keepSearch ? captureSearchDraft() : null;
    inFlightReloads += 1;
    busy = true;
    try {
      renderRail();
      if (!box?.threads?.length && !box?.clusters?.length) {
        listScroll.replaceChildren(el('p', { class: 'sp-mail-meta sp-mail-loading' }, fresh ? '正在收信…' : '正在加载会话…'));
      }
      const reqAccount = account;
      const held = preserveOpen ? currentDetail?.thread : null;
      const [nextBox, nextOut] = await Promise.all([
        fetchThreads({
          held, account: reqAccount, q: query, tab, fresh,
          unreadOnly, hasAttachment,
          domain: activeClusterDomain,
          grouped: tab === 'bundle' && bundleGrouped && !activeClusterDomain && !query,
          offset: 0, limit: PAGE_SIZE,
        }),
        fetchOutbox(),
      ]);
      if (mySeq !== reloadSeq) return;
      applyHeldAction(nextBox, held, currentDetail, readPane);
      box = nextBox;
      outbox = nextOut || { pending: [], recent: [] };
      syncQueuedUndoBanners(outbox.queued);
      if (!preserveOpen) {
        if (box.view === 'aggregate' || box.account === 'all') account = 'all';
        else if (box.account) account = box.account;
      } else if (box.account && box.account !== 'all') {
        account = box.account;
      }
      listScope = listScopeKey();
      lastFetchAt = Date.now();
      renderRail();
      renderListHead();
      restoreSearchDraft(searchCap);

      const preserveCompose = isComposing() || ((holdCompose || keepComposeOnLoad) && isComposing());
      keepComposeOnLoad = false;
      if (!(box.accounts || []).length && !box.account) {
        listScroll.replaceChildren();
        if (!preserveCompose && !preserveOpen) openSettingsHint();
        if (!preserveOpen) reportPresence(preserveCompose ? '邮箱 · 写信' : '邮箱');
        return;
      }
      paintList();
      if (preserveOpen) {
        if (selectedKey && listScroll.querySelector('.sp-mail-row')) {
          syncListSelection();
          const rowEl = listScroll.querySelector(`.sp-mail-row[data-thread-key="${CSS.escape(selectedKey)}"]`);
          rowEl?.scrollIntoView?.({ block: 'nearest' });
        }
        if (searchCap) restoreSearchDraft(searchCap);
        return;
      }
      if (isComposing()) {
        reportPresence('邮箱 · 写信');
        return;
      }
      if (selectedKey) {
        const hit = (box.threads || []).find((t) => t.thread_key === selectedKey || t.id === selectedKey);
        await openThread(hit ? hit.thread_key : selectedKey, hit?.account || selectedAccount || '', {
          targetMessageId: selectedMsgId,
        });
      } else {
        showEmptyReader();
      }
      if (searchCap) restoreSearchDraft(searchCap);
    } catch (err) {
      if (mySeq !== reloadSeq) return;
      if (!box?.threads?.length && !box?.clusters?.length) listScroll.replaceChildren();
      reloadNotice.replaceChildren(
        el('p', { class: 'sp-mail-error', role: 'alert' }, err.message || String(err)),
        el('button', { type: 'button', class: 'sp-mail-btn', onclick: () => void reload({ fresh: true, keepCompose, keepSearch, preserveOpen }) }, '重试'),
      );
      reloadNotice.hidden = false;
    } finally {
      inFlightReloads = Math.max(0, inFlightReloads - 1);
      busy = inFlightReloads > 0;
      if (mySeq === reloadSeq) renderRail();
    }
  }

  function stepSelection(delta) {
    const threads = box?.threads || [];
    if (!threads.length) return false;
    const curIdx = threads.findIndex((t) => t.thread_key === selectedKey);
    const nextIdx = curIdx < 0
      ? (delta > 0 ? 0 : threads.length - 1)
      : Math.max(0, Math.min(threads.length - 1, curIdx + delta));
    const next = threads[nextIdx];
    if (!next) return false;
    void openThread(next.thread_key, next.account);
    const rowEl = listScroll.querySelector(`.sp-mail-row[data-thread-key="${CSS.escape(String(next.thread_key))}"]`);
    rowEl?.scrollIntoView?.({ block: 'nearest' });
    return true;
  }

  function activeThread() {
    if (currentDetail?.thread) return currentDetail.thread;
    return (box?.threads || []).find((t) => t.thread_key === selectedKey) || null;
  }

  function composeHasUnsavedText() {
    const form = readPane.querySelector('.sp-mail-compose');
    if (!form) return false;
    return [...form.querySelectorAll('input, textarea')].some((node) => String(node.value || '').trim().length > 0);
  }

  async function confirmLeaveCompose(actionLabel = '打开这封原信', confirmLabel = '继续') {
    if (!isComposing()) return true;
    if (composeHasUnsavedText()) {
      const ok = await confirmDialog('正在写信', `${actionLabel}会离开当前未保存的写信内容，确定继续吗？`, confirmLabel);
      if (!ok) {
        lastOpenTargetSig = '';
        return false;
      }
    }
    keepComposeOnLoad = false;
    readPane.querySelector('.sp-mail-compose')?._dispose?.();
    readPane.replaceChildren();
    return true;
  }

  async function openTarget(target = {}) {
    const t = target && typeof target === 'object' ? target : {};
    const kind = String(t.kind || '').trim();
    const mid = String(t.messageId || t.message_id || '').trim();
    const tk = String(t.threadKey || t.thread_key || '').trim();
    const rawAcct = String(t.account || '').trim();
    const wantAcct = rawAcct && rawAcct !== 'all' ? rawAcct : '';
    const subj = String(t.subject || '').trim();
    const draftId = t.draftId ?? t.draft_id ?? null;

    const sig = `${kind}|${mid}|${tk}|${wantAcct}|${draftId ?? ''}`;
    if (sig && sig === lastOpenTargetSig && Date.now() - lastOpenTargetAt < 250) {
      return true;
    }
    lastOpenTargetSig = sig;
    lastOpenTargetAt = Date.now();

    if (kind === 'draft' || draftId != null) {
      if (!(await confirmLeaveCompose('打开这份待发草稿', '切换草稿'))) {
        return false;
      }
      if (wantAcct) account = wantAcct;
      query = '';
      unreadOnly = false;
      hasAttachment = false;
      activeClusterDomain = '';
      activeClusterName = '';
      railDrawerOpen = false;
      syncRailDrawer();
      const seedDraft = t.draft && typeof t.draft === 'object'
        ? t.draft
        : (outbox.pending || []).find((d) => String(d.id) === String(draftId));
      if (seedDraft) {
        keepComposeOnLoad = true;
        showCompose({
          outbox_id: seedDraft.id,
          reply_to: seedDraft.reply_to || '',
          to: (seedDraft.to || []).join(', '),
          cc: (seedDraft.cc || []).join(', '),
          subject: seedDraft.subject || '',
          body: seedDraft.body || '',
          account: seedDraft.account || wantAcct || '',
          title: '改好再发',
          sendLabel: '改好了，发送',
        });
        void reload({ fresh: false, keepCompose: true, preserveOpen: true });
        return true;
      }
      await reload({ fresh: false });
      const fetched = (outbox.pending || []).find((d) => String(d.id) === String(draftId));
      if (fetched) {
        showCompose({
          outbox_id: fetched.id,
          reply_to: fetched.reply_to || '',
          to: (fetched.to || []).join(', '),
          cc: (fetched.cc || []).join(', '),
          subject: fetched.subject || '',
          body: fetched.body || '',
          account: fetched.account || wantAcct || '',
          title: '改好再发',
          sendLabel: '改好了，发送',
        });
        return true;
      }
      toast('这封待发草稿已不在队列里', 'info');
      return false;
    }

    const lookupKey = mid || tk;
    if (!lookupKey) {
      if (!(await confirmLeaveCompose('查看这封原信', '继续'))) {
        return false;
      }
      if (wantAcct) account = wantAcct;
      query = '';
      unreadOnly = false;
      hasAttachment = false;
      activeClusterDomain = '';
      activeClusterName = '';
      railDrawerOpen = false;
      syncRailDrawer();
      tab = 'all';
      renderRail();
      renderListHead();
      renderOpenError({
        title: '找不到这封原信',
        detail: '这条待办缺少邮件编号，无法定位对应原信。',
        accountHint: wantAcct,
        subjectHint: subj,
      });
      void reload({ fresh: false, preserveOpen: true });
      return false;
    }

    if (!(await confirmLeaveCompose('打开这封原信', '打开原信'))) {
      pendingOpenMsg = { id: lookupKey, account: wantAcct, messageId: mid, subject: subj };
      return false;
    }

    pendingOpenMsg = null;
    if (wantAcct) account = wantAcct;
    else if (account && account !== 'all') account = 'all';
    tab = 'all';
    query = '';
    unreadOnly = false;
    hasAttachment = false;
    activeClusterDomain = '';
    activeClusterName = '';
    railDrawerOpen = false;
    syncRailDrawer();
    renderRail();
    renderListHead();
    void openThread(lookupKey, wantAcct, {
      targetMessageId: mid,
      targetSubject: subj,
      strictTarget: true,
    });
    void reload({ fresh: false, preserveOpen: true });
    return true;
  }

  return {
    root,
    reveal(extra = {}) {
      const hasMailTarget = Boolean(
        extra && typeof extra === 'object'
        && (extra.messageId || extra.message_id || extra.threadKey || extra.thread_key || extra.draftId != null || extra.draft_id != null || extra.kind === 'mail' || extra.kind === 'draft'),
      );
      if (hasMailTarget) {
        void openTarget(extra);
        return;
      }
      if (isComposing()) {
        if (box && Date.now() - lastFetchAt < CLIENT_TTL_MS) {
          renderRail();
          renderListHead();
          paintList();
          return;
        }
        void reload({ fresh: false, keepCompose: true, keepSearch: true });
        return;
      }
      if (holdingSearchDraft()) {
        if (box && Date.now() - lastFetchAt < CLIENT_TTL_MS) {
          const cap = captureSearchDraft();
          renderRail();
          renderListHead();
          restoreSearchDraft(cap);
          paintList();
          return;
        }
        void reload({ fresh: false, keepSearch: true });
        return;
      }
      if (box && Date.now() - lastFetchAt < CLIENT_TTL_MS) {
        renderRail();
        renderListHead();
        paintList();
        const receive = Date.now() - lastQuickReceiveAt > 20_000;
        if (!isFixtureMode() && (receive || currentDetail?.thread?.action_msg_id)) {
          if (receive) lastQuickReceiveAt = Date.now();
          void reload({ fresh: receive, keepCompose: true, keepSearch: true, preserveOpen: Boolean(selectedKey && currentDetail) });
        }
        return;
      }
      lastQuickReceiveAt = Date.now();
      void reload({ fresh: !isFixtureMode(), preserveOpen: Boolean(selectedKey && currentDetail) });
    },
    focusSearch() {
      const inp = searchInputEl();
      if (inp) { inp.focus(); inp.select?.(); return true; }
      return false;
    },
    key(e) {
      if (e.metaKey || e.ctrlKey || e.altKey || e.isComposing) return false;
      const k = e.key;
      if (k === '?') { openShortcutsModal(); return true; }
      if (k === 'j' || k === 'J' || k === 'ArrowDown') return stepSelection(1);
      if (k === 'k' || k === 'K' || k === 'ArrowUp') return stepSelection(-1);
      if (k === 'c' || k === 'C') {
        if (box?.can_send !== false) { showCompose(); return true; }
        return false;
      }
      const cur = activeThread();
      if (!cur) return false;
      if (k === 'x' || k === 'X') {
        if (checkedKeys.has(cur.thread_key)) checkedKeys.delete(cur.thread_key);
        else checkedKeys.add(cur.thread_key);
        syncListSelection();
        renderBatchBar();
        return true;
      }
      if ((k === 'e' || k === 'E') && canTidy(cur)) { void tidyThread(cur, 'archive'); return true; }
      if (k === '#' && canTidy(cur)) { void tidyThread(cur, 'trash'); return true; }
      if ((k === 'u' || k === 'U') && canTidy(cur)) { void tidyThread(cur, 'unread'); return true; }
      if ((k === 'h' || k === 'H') && canTidy(cur)) { openSnoozePopover(cur); return true; }
      if (k === 'r' || k === 'R') {
        const qr = readPane.querySelector('.sp-mail-quick-reply');
        if (qr?._expandReply) { qr._expandReply(); return true; }
        return false;
      }
      return false;
    },
    hasBackLayer() {
      return Boolean(
        snoozePopover || rowMenu || moreMenu || railDrawerOpen
        || document.querySelector('.sp-mail-acct-pop')
        || checkedKeys.size > 0
        || isComposing(),
      );
    },
    dismissBackLayer() {
      if (snoozePopover) { closeSnoozePopover(); return true; }
      if (rowMenu) { closeRowMenu(); return true; }
      if (moreMenu) { closeMoreMenu(); return true; }
      const acctPop = document.querySelector('.sp-mail-acct-pop');
      if (acctPop) { acctPop.remove(); return true; }
      if (railDrawerOpen) { railDrawerOpen = false; syncRailDrawer(); return true; }
      if (checkedKeys.size > 0) { checkedKeys.clear(); syncListSelection(); renderBatchBar(); return true; }
      if (isComposing()) { void readPane.querySelector('.sp-mail-compose')?._safeCancel?.(); return true; }
      return false;
    },
    hushForConverse() { return false; },
    openCompose(seed = {}) {
      keepComposeOnLoad = true;
      showCompose(seed);
    },
    openTarget,
    openMessageById(mid, acct = '') {
      if (!mid) return false;
      void openTarget({ kind: 'mail', messageId: String(mid), account: String(acct || '') });
      return true;
    },
    getTalkContext() {
      if (currentDetail?.thread && selectedKey) {
        const th = currentDetail.thread;
        const latestIn = [...(currentDetail.messages || [])].reverse().find((x) => x.direction === 'inbound');
        return threadTalkContext(th, latestIn);
      }
      const pendN = outbox.pending?.length || 0;
      return {
        area: '邮箱',
        title: pendN ? `邮箱 · ${pendN} 封待发草稿` : `邮箱 · ${scopeLabel()}`,
        scope: { area: 'mail', object: isAggregate() ? `tab:${tab}` : String(account || '') },
      };
    },
    refresh: () => reload({ fresh: false, keepCompose: true, keepSearch: true, preserveOpen: Boolean(selectedKey && currentDetail) }),
    reload,
  };
}
