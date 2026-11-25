// ★ Hakoniwa OS 工作台共享基础层（第 4 块模块化拆分）
// 职责：统一提供事项过滤、焦点随行事件广播、领域顺手建议条（对接 /api/offers/act 与 /api/offers/undo）、
// 全站缓存洞察横条（对接 /api/os/insights）及纯 DOM 辅助函数。严禁硬编码角色名或静态角色路径。
import { el, api } from '../lib.js';
import { skin } from './os-skin.js';
import { buildOffer } from './nijika-offer.js';
import { post, toastOS } from './os-brain.js';

export function authorName(id) {
  const s = String(id || '').toLowerCase();
  if (!s) return '';
  if (s.startsWith('claude-code')) return 'Claude Code';
  if (s.startsWith('cursor')) return 'Cursor';
  if (s.startsWith('codex')) return 'Codex';
  if (s.startsWith('grok')) return 'Grok';
  if (s.startsWith('hakoniwa') || s.startsWith('alife') || s === '人生' || s === '箱庭') return '箱庭';
  if (s.startsWith('astrbot')) return 'AstrBot';
  if (s === 'web' || s.startsWith('owner')) return '你';
  return '';
};

export const WIN_ICO = {
  people: '<span class="os-win-icon-badge" style="--badge-bg:linear-gradient(145deg,#F0FDF4,#DCFCE7);color:#15803D;"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="9" cy="8" r="3.2"/><path d="M3.5 19c.8-3.1 2.9-4.8 5.5-4.8s4.7 1.7 5.5 4.8"/><path d="M15.5 5.2a3 3 0 0 1 0 5.6M17.5 13.6c1.6.7 2.6 2.2 3 4.4"/></svg></span>',
  mail: '<span class="os-win-icon-badge" style="--badge-bg:linear-gradient(145deg,#F0F9FF,#E0F2FE);color:#0284C7;"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/></svg></span>',
  goals: '<span class="os-win-icon-badge" style="--badge-bg:linear-gradient(145deg,#F0FDF4,#DCFCE7);color:#15803D;"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4"/><path d="M12 3v2M12 19v2M3 12h2M19 12h2"/></svg></span>',
  projects: '<span class="os-win-icon-badge" style="--badge-bg:linear-gradient(145deg,#EEF2FF,#E0E7FF);color:#4338CA;"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4 20 8l-8 4-8-4z"/><path d="m4 12 8 4 8-4"/><path d="m4 16 8 4 8-4"/></svg></span>',
  health: '<span class="os-win-icon-badge" style="--badge-bg:linear-gradient(145deg,#FFF1F2,#FFE4E6);color:#BE123C;"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19.5s-7.5-4.4-7.5-9.6A4.1 4.1 0 0 1 12 7.6a4.1 4.1 0 0 1 7.5 2.3c0 5.2-7.5 9.6-7.5 9.6z"/></svg></span>',
  devices: '<span class="os-win-icon-badge" style="--badge-bg:linear-gradient(145deg,#F4F4F5,#E4E4E7);color:#3F3F46;"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3.5" y="4.5" width="17" height="11" rx="2"/><path d="M9 19.5h6M12 15.5v4"/></svg></span>',
};

export const isReminder = (i) => i.kind === '提醒' && (!i.action || !i.action.type || i.action.type === 'none');
export const isMailTodoReminder = (i) => String(i.key || '').startsWith('mail-todo:');
export const decisionItems = (b) => (b?.pending || []).filter((i) => !isMailTodoReminder(i) && !isReminder(i));
export const reminderItems = (b) => (b?.pending || []).filter((i) => !isMailTodoReminder(i) && isReminder(i));
export const byWho = (s = '') => {
  const t = String(s || 'butler:');
  return t.startsWith('owner:') ? '你' : t.startsWith('butler:') ? skin.name() : t.replace(/^key:/, '');
};
export const shownAddr = (list) => (list || []).map((a) => String(a).replace(/^"([^"]*)"\s*</, '$1 <')).join('、');

export const cleanKids = (kids) => kids.flat(Infinity).filter((k) => k != null && k !== false);
export const put = (node, ...kids) => node.replaceChildren(...cleanKids(kids));
export const add = (node, ...kids) => node.append(...cleanKids(kids));
export const hasTyping = (root) => {
  const a = document.activeElement;
  return Boolean(a && root.contains(a) && ['INPUT', 'TEXTAREA', 'SELECT'].includes(a.tagName));
};

export function emitFocusContext(detail) {
  try {
    window.dispatchEvent(new CustomEvent('hk-focus-context', { detail }));
  } catch { /* ignore */ }
}

// 诚实判断一条邮件待办是否真的能由伴侣代拟草稿或代办（本人还款/实名认证/取件码等一律返回 false）
export { canDraftMailReply } from '../lib.js';

export function isMailTodoAgentActionable(g) {
  if (!g || typeof g !== 'object') return false;
  if (g.can_agent_act === false) return false;
  const ak = String(g.action_kind || '').trim().toLowerCase();
  if (ak === 'human_only') return false;
  if (g.can_agent_act === true) return true;
  if (['draft_reply', 'reply_draft', 'agent_draft', 'file_record', 'lookup_verify', 'schedule_remind', 'agent'].includes(ak)) return true;
  return false;
}

// ---------- 全站缓存洞察读取（0ms /api/os/insights） ----------
let insightsCache = null;
let insightsInflight = null;
let insightsFetchedAt = 0;

export async function loadAppInsights(force = false) {
  const now = Date.now();
  if (!force && insightsCache && now - insightsFetchedAt < 25000) {
    return insightsCache;
  }
  if (insightsInflight) return insightsInflight;
  insightsInflight = api('/api/os/insights')
    .then((res) => {
      insightsCache = res?.items || {};
      insightsFetchedAt = Date.now();
      return insightsCache;
    })
    .catch(() => insightsCache || {})
    .finally(() => { insightsInflight = null; });
  return insightsInflight;
}

export function appInsightBanner(appId) {
  const host = el('div', { class: 'os-app-insight-banner', hidden: true });
  loadAppInsights().then((items) => {
    const entry = items?.[appId];
    const line = String(entry?.line || '').trim();
    if (!line) {
      host.hidden = true;
      return;
    }
    put(
      host,
      el('img', { class: 'os-app-insight-avatar', src: skin.asset('avatar.smile'), alt: '' }),
      el('p', { class: 'os-app-insight-line' }, line),
    );
    host.hidden = false;
  });
  return host;
}

// ---------- 领域顺手建议条（对接 /api/offers/context + /api/offers/act + /api/offers/undo） ----------
let activeDomainOffer = null;
let lastDomainUndoState = null;

export function settleOfferOutcome(offerId, body) {
  if (!offerId) return Promise.resolve(null);
  return fetch(`/api/offers/${offerId}`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify(body),
  }).catch(() => null);
}

export function settleActiveDomainOffer(outcome = null) {
  const cur = activeDomainOffer;
  activeDomainOffer = null;
  if (!cur) return;
  cur.disposed = true;
  cur.view.release();
  if (outcome && cur.id && !cur.settled) {
    cur.settled = true;
    settleOfferOutcome(cur.id, { outcome });
  }
}

export function mountContextOfferStrip(domain, targetId, { bridge = null, onMutated = null, contextTitle = '' } = {}) {
  const sameUndo = lastDomainUndoState
    && lastDomainUndoState.domain === domain
    && String(lastDomainUndoState.targetId) === String(targetId);
  const preservedUndo = sameUndo ? lastDomainUndoState : null;
  lastDomainUndoState = null;

  settleActiveDomainOffer();

  const host = el('div', { class: 'os-domain-offer-strip', hidden: true });
  const entry = { id: preservedUndo?.offerId || 0, settled: Boolean(preservedUndo), disposed: false, view: null, host };
  const domainLabel = { goal: '目标', event: '经历', person: '联系人', finance: '账本' }[domain] || '记录';

  const view = buildOffer({
    slotOwner: 'focus-domain-offer',
    slotPriority: 3,
    can: (action) => typeof action === 'string' && action.startsWith(`${domain}.`),
    act: async (action, arg, confirmed = false) => {
      if (!entry.id) return null;
      const r = await post('/api/offers/act', {
        offer_id: entry.id,
        action,
        arg: arg ?? '',
        confirmed: Boolean(confirmed),
      });
      if (r && r.needs_confirm) return r;
      entry.settled = true;
      const undoSpec = {
        domain,
        targetId,
        offerId: r.offer_id || entry.id,
        result: r.summary || r.result || '已处理',
        canRestore: Boolean(r.undoable ?? r.can_undo),
      };
      lastDomainUndoState = undoSpec;
      host.hidden = false;
      view.update({ result: undoSpec.result, canRestore: undoSpec.canRestore });
      if (onMutated) await onMutated(r);
      if (host.isConnected) lastDomainUndoState = null;
      return r;
    },
    restore: async () => {
      if (!entry.id) return;
      const r = await post('/api/offers/undo', { offer_id: entry.id });
      lastDomainUndoState = {
        domain,
        targetId,
        offerId: entry.id,
        result: r.summary || r.result || '已撤销刚才的改动',
        canRestore: false,
      };
      host.hidden = false;
      view.update({ result: lastDomainUndoState.result, canRestore: false });
      if (onMutated) await onMutated(r);
      if (host.isConnected) lastDomainUndoState = null;
    },
    dismiss: async () => {
      const id = entry.id;
      entry.settled = true;
      view.update({});
      host.hidden = true;
      if (id) await settleOfferOutcome(id, { outcome: 'rejected', action: 'dismiss' });
    },
    mute: async () => {
      const id = entry.id;
      entry.settled = true;
      view.update({});
      host.hidden = true;
      if (id) await settleOfferOutcome(id, { outcome: 'rejected', action: 'mute', mute: true });
      toastOS('好，这类顺手建议先不提了');
    },
    onChat: bridge ? (offer) => {
      entry.settled = true;
      if (entry.id) settleOfferOutcome(entry.id, { outcome: 'adopted', action: 'chat' });
      view.update({});
      host.hidden = true;
      bridge.reply({
        area: domainLabel,
        title: contextTitle || offer.line,
        context: `${skin.name()}刚才看着「${contextTitle || domainLabel}」顺口提了一句：「${offer.line}」。`,
      });
    } : null,
  });

  entry.view = view;
  host.append(view.root);
  activeDomainOffer = entry;

  if (preservedUndo) {
    view.update({ result: preservedUndo.result, canRestore: preservedUndo.canRestore });
    host.hidden = view.root.hidden;
    return host;
  }

  post('/api/offers/context', { domain, target_id: targetId }).then((r) => {
    if (entry.disposed || activeDomainOffer !== entry) {
      return;
    }
    if (!r?.offer) {
      view.update({});
      host.hidden = true;
      return;
    }
    entry.id = r.offer.id;
    view.update({ offer: r.offer });
    host.hidden = view.root.hidden;
  }).catch(() => {
    if (!entry.disposed) {
      view.update({});
      host.hidden = true;
    }
  });

  return host;
}
