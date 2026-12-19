// 「刚改了什么」条（2026-11-14，对话体验第二批）：虹夏在别处（气泡、整页对话、后台）写了日程或账本，
// 当前这一页浮出一行：改在哪、去看看、撤销。整页对话里本来就有同样的条，所以在那一页不重复。
// 只认服务端给的安全指针（页面名 + 日期），不带金额、备注；撤销用经典对话同一个接口，用户点了才执行。
import { el, api, post, toast } from '../lib.js';

// 虹夏刚改了哪一页：除日历/经济/节律外，台面/看图/放映厅/听歌/邮箱/画桌/自留地也要能「去看看」（ref）
export const PAGE_LABEL = {
  calendar: '日历', ledger: '经济', economy: '经济', rhythm: '身心节律',
  desk: '台面', gallery: '看图', cinema: '放映厅', books: '阅读', music: '听歌', talk: '对话',
  mail: '邮箱', atelier: '画桌',
  review: '复盘', projects: '项目', fleet: '机器',
  growth: '成长', workshop: '工坊',
};
const SHOW_MS = 14000;
const LEAVE_MS = 2500;

// 鼠标或键盘焦点还在条上时不收，离开以后再等一小会儿。
// 以前到点就收：他正要点「×」时条刚好没了，点到了下面那一行，一首歌就放起来了（交互账本 U20）。
export function armAutoHide(root, hide, ms = SHOW_MS, leaveMs = LEAVE_MS) {
  let timer = null;
  let inside = false;
  const engaged = () => inside || root.matches?.(':focus-within');
  const wait = (d) => {
    clearTimeout(timer);
    if (!engaged()) timer = setTimeout(() => { if (!engaged()) hide(); }, d);
  };
  root.addEventListener('pointerenter', () => { inside = true; clearTimeout(timer); });
  root.addEventListener('pointerleave', () => { inside = false; if (!root.hidden) wait(leaveMs); });
  root.addEventListener('focusin', () => clearTimeout(timer));
  root.addEventListener('focusout', (event) => {
    if (!root.hidden && !root.contains?.(event.relatedTarget)) {
      // During focusout the old element may still match :focus-within.
      queueMicrotask(() => { if (!root.hidden) wait(leaveMs); });
    }
  });
  return { start: () => wait(ms), stop: () => { clearTimeout(timer); inside = false; } };
}

/** 这一轮里还能撤的、落在这个页面的那几条。纯函数，node 可测。 */
export function undoableFor(items, ui) {
  const toPage = (it) => {
    const a = it?.action || {};
    // 改/删日程与加日程同一页；固定订阅落在经济（ledger 指针）
    if (a.type === 'schedule_add' || a.type === 'schedule_update' || a.type === 'schedule_delete') {
      return 'calendar';
    }
    return {
      transactions: 'ledger', accounts: 'ledger', balance_snapshots: 'ledger', budgets: 'ledger',
      manual_subscriptions: 'ledger',
      health_metrics: 'rhythm', health_records: 'rhythm',
    }[a.collection] || '';
  };
  return (Array.isArray(items) ? items : []).filter((it) => it && it.mode === 'done' && it.can_undo && it.status !== 'undone' && toPage(it) === ui?.page);
}

export function createRecentChange({ openPage, getPosture, isConversing = null, onUndone = null } = {}) {
  const root = el('div', { class: 'sp-recent-change', role: 'status', 'aria-live': 'polite', hidden: true });
  let auto = null;
  // 说话中「去看看 / 撤销」先寄存，离开后再放（ref）
  let pendingShow = null;
  let lastShowPayload = null; // 已露出时再开说话：收起并寄存，离开后还能去看看（ref）
  const hide = () => { auto?.stop(); root.hidden = true; root.replaceChildren(); };
  auto = armAutoHide(root, hide);
  // 整页对话或气泡说话栏：不叠浮条（ref / ref）
  const quiet = () => {
    if (typeof isConversing === 'function') return Boolean(isConversing());
    return getPosture?.() === 'talk';
  };

  async function show(payload) {
    const ui = payload?.ui;
    if (!ui || ui.kind !== 'page' || !PAGE_LABEL[ui.page]) return;
    // 说话中不叠：寄存，收起后再放出（撤销也要还在）（ref）
    if (quiet()) {
      pendingShow = payload;
      lastShowPayload = payload;
      hide();
      return;
    }
    pendingShow = null;
    lastShowPayload = payload;
    const label = PAGE_LABEL[ui.page];
    const curPosture = getPosture?.();
    // ledger/economy、rhythm/review 是同一块表面的不同叫法
    const here = curPosture === ui.page
      || (ui.page === 'rhythm' && curPosture === 'review')
      || ((ui.page === 'ledger' || ui.page === 'economy') && curPosture === 'economy');
    // 同一页里指到了具体的一件（某幅画、某天、某个小工具）：也给「去看看」，点了才换过去
    const pointsAt = Boolean(ui.work_id || ui.slug || ui.date || ui.id);
    const undoBtn = el('button', { type: 'button', class: 'sp-recent-btn', hidden: true }, '撤销');
    const said = String(payload.text || '').trim();
    root.replaceChildren(...[
      el('span', { class: 'sp-recent-text' }, said || (here ? '这一页的内容刚刚更新' : `「${label}」刚刚更新`)),
      here && !pointsAt ? null : el('button', { type: 'button', class: 'sp-recent-btn', onclick: () => { hide(); openPage?.(ui); } }, '去看看'),
      undoBtn,
      el('button', { type: 'button', class: 'sp-recent-x', 'aria-label': '知道了', onclick: hide }, '×'),
    ].filter(Boolean));   // replaceChildren 会把 null 当成文字「null」显示出来
    root.hidden = false;
    auto.start();
    if (!Number.isInteger(payload.run)) return;
    try {   // 这一轮有能撤的才露出「撤销」；取不到就只剩「去看看」
      const run = await api(`/api/butler/runs/${payload.run}`);
      const items = undoableFor(run?.items, ui);
      if (!items.length || root.hidden || !root.contains(undoBtn)) return;
      undoBtn.hidden = false;
      undoBtn.onclick = async () => {
        undoBtn.disabled = true;
        try {
          for (const it of items) await post(`/api/butler/items/${it.id}/undo`, {});
          toast('已撤销');
          if (root.contains(undoBtn)) hide();
          onUndone?.(ui);
        } catch (e) { undoBtn.disabled = false; toast(`没撤销成：${e.message || '稍后再试'}`); }
      };
      auto.start();
    } catch { /* 没拿到这一轮的明细：不给撤销 */ }
  }

  const flushShow = () => {
    if (!pendingShow) return;
    if (quiet()) return;
    const p = pendingShow;
    pendingShow = null;
    show(p);
  };

  // 他自己点去别处：别之后再叠「去看看」（与拍板寄存同口径）（ref）
  const clearPendingShow = () => { pendingShow = null; lastShowPayload = null; };

  // 开说话栏 / 进整页对话：收起已露浮条；有「去看看」内容就寄存（ref）
  const hushForConverse = () => {
    if (!root.hidden && lastShowPayload) pendingShow = lastShowPayload;
    hide();
  };

  /** 自定义一句话 + 动作（如本地壁纸挡着时「用她的背景」）（ref） */
  function showOffer({ text, actionLabel, onAction } = {}) {
    if (quiet()) return;
    lastShowPayload = null; // 自定义浮条不走去看看寄存
    const msg = String(text || '').trim();
    const label = String(actionLabel || '').trim();
    if (!msg || !label || typeof onAction !== 'function') return;
    const actBtn = el('button', {
      type: 'button',
      class: 'sp-recent-btn',
      onclick: async () => {
        actBtn.disabled = true;
        try {
          await onAction();
          if (root.contains(actBtn)) hide();
        } catch (e) {
          actBtn.disabled = false;
          toast(e?.message ? `没做成：${e.message}` : '没做成，再试一次', 'error');
        }
      },
    }, label);
    root.replaceChildren(
      el('span', { class: 'sp-recent-text' }, msg),
      actBtn,
      el('button', { type: 'button', class: 'sp-recent-x', 'aria-label': '知道了', onclick: hide }, '×'),
    );
    root.hidden = false;
    auto.start();
  }

  return {
    root, show, showOffer, hide, flushShow, clearPendingShow, hushForConverse,
    hasPendingShow: () => Boolean(pendingShow),
    dispose: hide,
  };
}
