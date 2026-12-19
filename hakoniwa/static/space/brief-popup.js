// 主页周期简报直出弹层（早报 / 周报 / 月报 / 年报，2026-12-01 用户决定）
// 1. 新鲜未读的周期简报直接在主页弹层里展示，支持看完标已读、稍后再看（本会话不再重复弹，主页留轻入口）和原地发反馈给虹夏。
// 2. 反馈提交时附带 collection='briefs' + id 焦点，虹夏可直接读到整篇简报全文并回复。
import { el, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { mountModalDialog } from './cellar-dialog.js';
import { fetchReviewBriefs, markReviewBriefSeen, isFixtureMode } from './space-api.js';
import { renderMakingMarkdown } from './review-briefs.js';

export const PERIODIC_BRIEF_WINDOWS = [
  ['早报', 2],
  ['周回顾', 7],
  ['月报', 14],
  ['年度回顾', 30],
];

const SHORT_LABELS = { '早报': '早报', '周回顾': '周报', '月报': '月报', '年度回顾': '年报' };
const QUICK_FEEDBACKS = ['写得挺准', '下次精简一点', '这里不太准：'];
const SNOOZE_KEY = 'hk.space.briefPopup.snoozed';

export function briefShortLabel(kind) {
  return SHORT_LABELS[kind] || String(kind || '简报');
}

export function tokyoDateStr(date = new Date()) {
  try {
    return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Tokyo' }).format(date);
  } catch {
    return date.toISOString().slice(0, 10);
  }
}

export function daysBetweenIso(fromIso, toIso) {
  const a = String(fromIso || '').slice(0, 10);
  const b = String(toIso || '').slice(0, 10);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(a) || !/^\d{4}-\d{2}-\d{2}$/.test(b)) return Number.POSITIVE_INFINITY;
  const ta = Date.parse(`${a}T00:00:00Z`);
  const tb = Date.parse(`${b}T00:00:00Z`);
  if (!Number.isFinite(ta) || !Number.isFinite(tb)) return Number.POSITIVE_INFINITY;
  return Math.round((tb - ta) / 86_400_000);
}

/** 挑出新鲜且未读的周期简报：每种类型只取最新 1 篇，按 早报 → 周报 → 月报 → 年报 排序。 */
export function selectFreshUnreadBriefs(briefs, { now = new Date(), snoozedIds = new Set() } = {}) {
  const list = Array.isArray(briefs) ? briefs : [];
  const today = tokyoDateStr(now);
  const byTimeDesc = (a, b) => (
    String(b.on_date || '').localeCompare(String(a.on_date || ''))
    || String(b.created_at || '').localeCompare(String(a.created_at || ''))
    || (Number(b.id) || 0) - (Number(a.id) || 0)
  );
  const all = [];
  for (const [kind, maxDays] of PERIODIC_BRIEF_WINDOWS) {
    const candidates = list.filter((b) => {
      if (!b || b.id == null || b.seen_at || b.kind !== kind) return false;
      const age = daysBetweenIso(b.on_date, today);
      return age >= -1 && age <= maxDays;
    }).sort(byTimeDesc);
    if (candidates[0]) all.push(candidates[0]);
  }
  const pendingAuto = all.filter((b) => !snoozedIds.has(String(b.id)));
  return { all, pendingAuto };
}

export function deskBriefPillLabel(briefs) {
  const list = Array.isArray(briefs) ? briefs : [];
  if (!list.length) return '';
  return `${list.map((b) => briefShortLabel(b.kind)).join(' / ')} · 未读`;
}

export function buildBriefFeedbackContext(brief, feedbackText) {
  const title = String(brief?.title || brief?.kind || '周期简报').trim();
  const date = String(brief?.on_date || '').trim();
  const text = String(feedbackText || '').trim();
  const prefix = date ? `关于《${title}》（${date}）的反馈：` : `关于《${title}》的反馈：`;
  return {
    area: brief?.kind || '简报',
    title,
    prompt: `${prefix}${text}`,
    autoSend: true,
    scope: { area: 'review', object: `brief:${brief?.id ?? ''}` },
    focus: {
      app_label: '简报',
      collection: 'briefs',
      id: String(brief?.id ?? ''),
      title,
    },
  };
}

function readSnoozed() {
  const merged = new Set();
  for (const store of [typeof localStorage !== 'undefined' ? localStorage : null, typeof sessionStorage !== 'undefined' ? sessionStorage : null]) {
    if (!store) continue;
    try {
      const raw = JSON.parse(store.getItem(SNOOZE_KEY) || '[]');
      if (Array.isArray(raw)) {
        for (const id of raw) merged.add(String(id));
      }
    } catch { /* ignore */ }
  }
  return merged;
}

function writeSnoozed(set, { removeIds = [] } = {}) {
  const merged = readSnoozed();
  for (const id of set) merged.add(String(id));
  for (const rid of removeIds) merged.delete(String(rid));
  const payload = JSON.stringify([...merged].slice(-120));
  let persisted = false;
  if (typeof localStorage !== 'undefined') {
    try { localStorage.setItem(SNOOZE_KEY, payload); persisted = true; } catch { /* ignore */ }
  }
  if (typeof sessionStorage !== 'undefined') {
    try { sessionStorage.setItem(SNOOZE_KEY, payload); } catch { /* ignore */ }
  }
  return persisted;
}

function fixtureBriefPopupEnabled() {
  try {
    if (typeof window !== 'undefined' && window.__hkBriefPopup === true) return true;
    const raw = `${location.search || ''}&${(location.hash || '').split('?')[1] || ''}`;
    return new URLSearchParams(raw).get('brief_popup') === '1';
  } catch { return false; }
}

export function createDeskBriefCenter({
  canAutoOpen = () => true,
  onAskNijika = null,
  onOpenArchive = null,
  onUnreadChange = null,
} = {}) {
  let unread = [];
  let activeModal = null;
  let refreshing = null;
  let lastFetchedAt = 0;
  let disposed = false;
  const snoozed = readSnoozed();

  const notifyUnread = () => {
    try { onUnreadChange?.(unread.slice()); } catch { /* ignore */ }
  };

  function snoozeRemaining(list) {
    let changed = false;
    for (const b of list) {
      const k = String(b.id);
      if (!snoozed.has(k)) { snoozed.add(k); changed = true; }
    }
    if (changed) writeSnoozed(snoozed);
  }

  function removeReadFromUnread(id) {
    unread = unread.filter((x) => String(x.id) !== String(id));
    notifyUnread();
  }

  function open(initialId = null, sourceList = null) {
    const items = (Array.isArray(sourceList) ? sourceList : unread).slice();
    if (!items.length || disposed) return null;
    const sessionSeen = new Set();
    const draftsByBrief = new Map();
    let idx = initialId != null ? items.findIndex((b) => String(b.id) === String(initialId)) : 0;
    if (idx < 0) idx = 0;
    let busy = false;
    let skipSnoozeOnClose = false;

    const tabsBar = el('div', { class: 'sp-brief-tabs', role: 'tablist', 'aria-label': '未读简报' });
    const articleWrap = el('div', { class: 'sp-brief-article' });
    const bodyWrap = el('div', { class: 'sp-brief-wrap' }, tabsBar, articleWrap);

    let composing = false;
    let recentComposeAt = 0;
    const input = el('input', {
      type: 'text',
      class: 'sp-brief-input',
      placeholder: '写一句反馈，发给小夏…',
      autocomplete: 'off',
    });
    const sendBtn = el('button', { type: 'submit', class: 'sp-brief-send', disabled: true, 'aria-label': '发送反馈给小夏' }, spIcon('send'), el('span', {}, '发送'));
    const syncSendState = () => { sendBtn.disabled = busy || !input.value.trim(); };
    input.addEventListener('input', syncSendState);
    input.addEventListener('compositionstart', () => { composing = true; });
    input.addEventListener('compositionend', () => { composing = false; recentComposeAt = performance.now(); });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && (composing || e.isComposing || e.keyCode === 229 || (performance.now() - recentComposeAt) < 50)) {
        e.preventDefault();
      }
    });

    const quickRow = el('div', { class: 'sp-brief-chips', 'aria-label': '快捷反馈' },
      ...QUICK_FEEDBACKS.map((phrase) => el('button', {
        type: 'button',
        class: 'sp-brief-chip',
        onclick: () => {
          input.value = phrase;
          syncSendState();
          input.focus();
          input.setSelectionRange(input.value.length, input.value.length);
        },
      }, phrase)),
    );

    const feedbackForm = el('form', { class: 'sp-brief-feedback' }, input, sendBtn);
    const laterBtn = el('button', { type: 'button', class: 'sp-brief-link', onclick: () => modal.close() }, '稍后再看');
    const archiveBtn = onOpenArchive ? el('button', {
      type: 'button',
      class: 'sp-brief-link',
      onclick: () => {
        snoozeRemaining(items.filter((b) => !sessionSeen.has(String(b.id))));
        skipSnoozeOnClose = true;
        modal.close();
        onOpenArchive();
      },
    }, '看往期') : null;
    const primaryBtn = el('button', { type: 'button', class: 'sp-brief-primary' }, '看完了');

    const footNode = el('div', { class: 'sp-brief-foot' },
      onAskNijika ? quickRow : null,
      onAskNijika ? feedbackForm : null,
      el('div', { class: 'sp-brief-actions' },
        el('div', { class: 'sp-brief-actions-left' }, laterBtn, archiveBtn),
        primaryBtn,
      ),
    );

    const modal = mountModalDialog({
      title: items[idx].title || items[idx].kind,
      kicker: `${briefShortLabel(items[idx].kind)} · ${items[idx].on_date || ''}`,
      wide: true,
      className: 'sp-brief-dialog',
      bodyNode: bodyWrap,
      footerNode: footNode,
      onClose: () => {
        if (activeModal === modal) activeModal = null;
        if (!skipSnoozeOnClose && !modal.dialog.dataset.hkSwitchedPosture) {
          const left = items.filter((b) => !sessionSeen.has(String(b.id)));
          if (left.length) snoozeRemaining(left);
        }
      },
    });
    // 打开时不把焦点落到右上角 × 上（避免首次弹出出现橙色焦点圈），键盘 Tab 仍正常遍历内部控件
    modal.dialog.tabIndex = -1;
    modal.dialog.focus({ preventScroll: true });
    activeModal = modal;

    async function markCurrentSeen(brief) {
      const key = String(brief.id);
      if (sessionSeen.has(key)) return true;
      await markReviewBriefSeen(brief.id);
      sessionSeen.add(key);
      if (snoozed.delete(key)) writeSnoozed(snoozed, { removeIds: [key] });
      removeReadFromUnread(brief.id);
      return true;
    }

    function switchBrief(next, focusTab = false) {
      if (next === idx || !items[next]) return;
      draftsByBrief.set(String(items[idx].id), input.value);
      idx = next;
      input.value = draftsByBrief.get(String(items[idx].id)) || '';
      renderCurrent();
      if (focusTab) tabButtons[idx]?.button.focus({preventScroll: true});
    }

    const tabButtons = items.length <= 1 ? [] : items.map((b, i) => {
      const dot = el('span', { class: 'sp-brief-dot', 'aria-hidden': 'true' });
      const button = el('button', {
        type: 'button', role: 'tab', class: 'sp-brief-tab',
        onclick: () => { if (!busy) switchBrief(i, true); },
        onkeydown: (e) => {
          if (busy) return;
          const step = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0;
          if (!step && e.key !== 'Home' && e.key !== 'End') return;
          e.preventDefault();
          const next = step ? (i + step + items.length) % items.length : e.key === 'Home' ? 0 : items.length - 1;
          switchBrief(next, true);
        },
      }, dot, el('span', {}, briefShortLabel(b.kind)),
        b.on_date ? el('span', { class: 'sp-brief-tab-date num' }, String(b.on_date).slice(5)) : null);
      tabsBar.append(button);
      return {button, dot};
    });

    function renderCurrent() {
      const cur = items[idx];
      const titleNode = modal.dialog.querySelector('.sp-dialog-title');
      const tagNode = modal.dialog.querySelector('.sp-pill-tag');
      if (titleNode) titleNode.textContent = cur.title || cur.kind || '周期简报';
      if (tagNode) {
        tagNode.hidden = items.length > 1;
        tagNode.textContent = [briefShortLabel(cur.kind), cur.on_date].filter(Boolean).join(' · ');
      }

      tabsBar.hidden = items.length <= 1;
      for (let i = 0; i < tabButtons.length; i++) {
        const { button, dot } = tabButtons[i];
        const isRead = sessionSeen.has(String(items[i].id));
        button.classList.toggle('is-active', i === idx);
        button.classList.toggle('is-read', isRead);
        button.setAttribute('aria-selected', String(i === idx));
        button.tabIndex = i === idx ? 0 : -1;
        dot.hidden = isRead;
      }

      const mdNode = renderMakingMarkdown(cur.clean_body || cur.body || '');
      mdNode.classList.add('sp-brief-prose');
      const waiting = Array.isArray(cur.waiting) ? cur.waiting.filter(Boolean) : [];
      const waitNode = waiting.length ? el('section', { class: 'sp-brief-waiting' },
        el('h3', { class: 'sp-brief-waiting-head' }, '还在等的事'),
        el('ul', { class: 'sp-brief-waiting-list' }, ...waiting.map((w) => el('li', {}, String(w)))),
      ) : null;
      articleWrap.replaceChildren(mdNode, ...(waitNode ? [waitNode] : []));
      modal.content.scrollTop = 0;

      const curRead = sessionSeen.has(String(cur.id));
      const nextUnread = items.findIndex((b, i) => i !== idx && !sessionSeen.has(String(b.id)));
      primaryBtn.textContent = curRead ? (nextUnread >= 0 ? '看下一篇' : '关闭') : (nextUnread >= 0 ? '看完了 · 下一篇' : '看完了');
      primaryBtn.disabled = busy;
      syncSendState();
    }

    primaryBtn.addEventListener('click', async () => {
      if (busy) return;
      const cur = items[idx];
      const nextUnread = items.findIndex((b, i) => i !== idx && !sessionSeen.has(String(b.id)));
      if (sessionSeen.has(String(cur.id))) {
        if (nextUnread >= 0) switchBrief(nextUnread);
        else { skipSnoozeOnClose = true; modal.close(); }
        return;
      }
      busy = true;
      primaryBtn.disabled = true;
      syncSendState();
      try {
        await markCurrentSeen(cur);
        const afterNext = items.findIndex((b) => !sessionSeen.has(String(b.id)));
        if (afterNext >= 0) {
          busy = false;
          switchBrief(afterNext);
        } else {
          skipSnoozeOnClose = true;
          modal.close();
        }
      } catch {
        busy = false;
        primaryBtn.disabled = false;
        syncSendState();
        toast('已读没存上，稍后再试', 'error');
      }
    });

    feedbackForm.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      if (busy || !onAskNijika) return;
      const text = input.value.trim();
      if (!text) return;
      const cur = items[idx];
      busy = true;
      primaryBtn.disabled = true;
      syncSendState();
      try {
        await markCurrentSeen(cur);
      } catch { /* 即使标已读慢了也不阻断用户发反馈 */ }
      skipSnoozeOnClose = true;
      const ctx = buildBriefFeedbackContext(cur, text);
      modal.close();
      onAskNijika(ctx);
    });

    renderCurrent();
    return modal;
  }

  let wantAuto = false;
  async function refresh({ auto = false, force = false } = {}) {
    if (disposed) return unread;
    if (isFixtureMode() && !fixtureBriefPopupEnabled()) return unread;
    if (auto) wantAuto = true;
    if (!force && lastFetchedAt && Date.now() - lastFetchedAt < 25_000 && !auto) return unread;
    if (!refreshing) {
      refreshing = (async () => {
        try {
          const res = await fetchReviewBriefs({ kind: '周期简报', limit: 20 });
          lastFetchedAt = Date.now();
          if (disposed) return unread;
          for (const sid of readSnoozed()) snoozed.add(sid);
          const { all, pendingAuto } = selectFreshUnreadBriefs(res?.briefs || [], { snoozedIds: snoozed });
          unread = all;
          notifyUnread();
          const shouldOpen = wantAuto;
          wantAuto = false;
          if (shouldOpen && pendingAuto.length && !activeModal && canAutoOpen()) {
            open(pendingAuto[0].id, all);
          }
        } catch { wantAuto = false; /* 访客/网络抖动静默忽略，不打扰主页 */ }
        return unread;
      })().finally(() => { refreshing = null; });
    }
    return refreshing;
  }

  return {
    refresh,
    open,
    getUnread: () => unread.slice(),
    isOpen: () => Boolean(activeModal?.dialog?.open),
    dispose() {
      disposed = true;
      if (activeModal?.dialog?.open) {
        try { activeModal.dialog.close(); } catch { /* ignore */ }
      }
      activeModal = null;
    },
  };
}
