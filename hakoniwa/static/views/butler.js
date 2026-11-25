// 管家在页面上的模块：早报简报、今天页的内嵌助手聊天（壳）、建议与历史动作、撤销。聊天本体在 chat-core.js。
import { el, api, clock, cleanPreview, humanizeText, longText, section, icon, toast, runScopedTransition, confirmDialog } from '../lib.js';
import { getActiveMoodPeriod, setManualMood, spawnBurst, mountComposerRimWalker, getButlerDisplayName, getSkinConfig, toggleSkinStudioPopover, FORM_MODES, FORM_ORDER, getActiveForm, setActiveForm } from '../spatial.js';
import { createChatCore, LABEL, actionText, waitRun, owuiIcon, OWUI_SVGS } from './chat-core.js';
import { sayCard } from './say-card.js';
export { actionText, waitRun, LABEL, OWUI_SVGS, owuiIcon, renderChatBody, renderOwuiStatusHistory, buildThreads } from './chat-core.js';

function butlerLabelSpan(cls, fmtFn) {
  const s = el('span', cls ? { class: cls } : {}, fmtFn(getButlerDisplayName()));
  window.addEventListener('hk-skin-change', () => {
    if (s.isConnected) s.textContent = fmtFn(getButlerDisplayName());
  });
  return s;
}

const post = (path, body) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });

function busy(box, on) { for (const b of box.querySelectorAll('button, textarea, input')) b.disabled = on; }

// 「提醒」类（续费、大额扣费……）不用拍板，只是要你知道或顺手去做：放在「要你亲手做」，只给「知道了」和「延后」
export const isReminder = (i) => i.kind === '提醒' && (!i.action || !i.action.type || i.action.type === 'none');

// 等你定的一件事：画法只有 views/say-card.js 的定事卡这一种；这里只包成列表里的一行，定完隔一会儿刷新
export function suggestionItem(i, onDone) {
  const later = (ms) => () => { if (onDone) setTimeout(onDone, ms); };
  return el('li', { class: 'say-li', 'data-cat': isReminder(i) ? 'do' : 'ask' }, sayCard(i, { onSettled: later(8000), onReopened: later(0) }));
}

// Closing a fact is not proof that the dispatched task met its acceptance criteria.
export function execText(x) {
  // 派出去的活现在怎样：只说人话，不拼编号（2026-11-09：没挂原待办时显示「原待办 #undefined」，
  // 其余也满是中台事件和年轮的编号）
  if (!x || !x.state) return null;
  if (x.state === 'unknown') return '早期派出去的活没有回执，结果还没核对';
  if (x.state === 'queued') return '已交给 agent，等它做完回来';
  if (x.state === 'sent') return '已交给 agent，做没做完看它的回报';
  if (x.state === 'needs_review' && x.reported_at) {   // 能力表里的手交回了报告（2026-11-08）
    const pc = x.precheck;
    const verdict = pc ? { done: '做到了', partial: '部分做到', failed: '没做到' }[pc.verdict] || pc.verdict : null;
    return `${x.hand || 'agent'} 交回了报告；${pc ? `助手预审：${verdict}（${pc.note}）` : '助手还没预审'}；等你核验`;
  }
  if (x.state === 'needs_review') {
    const reason = { superseded: '已被新的记录取代', changed: '改写过', expired: '过期了', retired: '撤下了', wrong: '被判定记错了' }[x.closure_kind || x.closure_event] || '有变动';
    return `原来那条待办${reason}，结果还要核实`;
  }
  if (x.verified_by) return { done: '已核验完成', cancelled: '已确认取消', failed: '已确认未完成' }[x.state] || null;
  return null;
}

export function dispatchReview(i, onDone) {
  // 2026-11-09 用户：查证完还停在「待核验」、要我点「我已核实」，看不出到底怎样。核实交给助手：她查完把一句话结论记到这条上；
  // 自己记录收进「我来定」，用来改判。
  const vf = i.action?.verification;
  const byButler = vf && vf.by === 'butler';
  const panel = el('details', { class: 'q-more' }, el('summary', {}, byButler ? `助手核实：${vf.summary}` : '核实'));
  const out = el('div', {});
  const lookup = el('button', { class: 'btn quiet sm', type: 'button', onclick: async () => {
    lookup.disabled = true;
    out.replaceChildren(el('p', { class: 'meta' }, '助手去核实了，结论会写在这一条上…'));
    try {
      const { run } = await post(`/api/butler/items/${i.id}/self-verify`, {});
      const r = await waitRun(run);
      if (r.status !== 'done') throw new Error(r.error || '核实没跑完');
      await onDone();
    } catch (err) { out.replaceChildren(el('p', { class: 'error' }, err.message)); lookup.disabled = false; }
  } }, byButler ? '再核实一次' : '让助手现在核实');
  panel.append(
    byButler ? (vf.evidence ? el('p', { class: 'meta' }, `依据：${vf.evidence}`) : null)
      : el('p', { class: 'meta' }, i.exec?.checked_at ? '助手查过一次还没查清，过两天会再查。' : '助手会自己去核实，不用你操心。'),
    lookup, out);
  if (i.exec?.reported_at) {   // 手交回的报告全文
    const report = el('div', {});
    const show = el('button', { class: 'btn quiet sm', type: 'button', onclick: async () => {
      show.disabled = true;
      try {
        const { reports } = await api(`/api/butler/items/${i.id}/reports`);
        report.replaceChildren(...(reports.length ? longText(reports[0].text) : [el('p', { class: 'meta' }, '还没有报告')]));
      } catch (err) { report.replaceChildren(el('p', { class: 'error' }, err.message)); }
      finally { show.disabled = false; }
    } }, '看报告');
    panel.append(show, report);
  }
  const manual = el('details', { class: 'q-more' }, el('summary', {}, '我来定（改判或自己记录）'));
  const evidence = el('textarea', { placeholder: '核验依据：结果、检查方式或取消原因', 'aria-label': '核验依据', maxlength: 1000 });
  const controls = el('div', { class: 'card-acts' });
  for (const [outcome, label] of [['done', '确认完成'], ['cancelled', '确认取消'], ['failed', '未完成']]) {
    controls.append(el('button', { class: 'btn quiet sm', type: 'button', onclick: async () => {
      if (!evidence.value.trim()) { toast('请填写核验依据', 'error'); return; }
      busy(controls, true);
      try {
        await post(`/api/butler/items/${i.id}/verify`, { outcome, evidence: evidence.value });
        await onDone();
      } catch (err) { toast(err.message, 'error'); busy(controls, false); }
    } }, label));
  }
  manual.append(evidence, controls);
  panel.append(manual);
  return panel;
}

export function doneItem(i, onDone) {
  const what = actionText(i.action);
  const meta = el('p', { class: 'meta' }, el('span', {}, clock(i.decided_at || i.created_at)),
    i.result ? el('span', {}, i.result) : null,
    what && what !== i.result ? el('span', {}, what) : null,
    execText(i.exec) ? el('span', {}, execText(i.exec)) : null,
    i.mode === 'suggested' ? el('span', { class: 'pill' }, { accepted: '已采纳', partial: '部分办成', running: '执行中', rejected: '已忽略', later: '延后', failed: '未办成', undone: '已撤销', expired: '已作废' }[i.status] || i.status)
      : i.status === 'undone' ? el('span', { class: 'pill' }, '已撤销') : null);
  if (i.can_undo) {
    meta.append(el('button', { class: 'act-pill', type: 'button', onclick: async (e) => {
      e.target.disabled = true;
      try {
        const r = await post(`/api/butler/items/${i.id}/undo`);
        toast('已撤销');
        e.target.replaceWith(el('span', {}, r.item.result));
        if (onDone) setTimeout(onDone, 1000);
      } catch (err) { e.target.disabled = false; e.target.textContent = err.message; }
    } }, '撤销'));
  }
  return el('li', {}, el('p', { class: 'text' }, i.title), meta);
}

const ICON_SVGS = {
  sun: '<svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="5.5" fill="#F6C445" stroke="#B86B14" stroke-width="1.75"/><path d="M12 2.5v2.3M12 19.2v2.3M2.5 12h2.3M19.2 12h2.3M5.3 5.3l1.6 1.6M17.1 17.1l1.6 1.6M18.7 5.3l-1.6 1.6M6.9 17.1l-1.6 1.6" stroke="#D98218" stroke-width="1.8" stroke-linecap="round"/></svg>',
  tea: '<svg viewBox="0 0 24 24" fill="none"><path d="M4.5 9.5h11.5v5.2a5.3 5.3 0 0 1-5.3 5.3H9.8a5.3 5.3 0 0 1-5.3-5.3V9.5Z" fill="#FCE5B4" stroke="#8C4F19" stroke-width="1.75" stroke-linejoin="round"/><path d="M16 10.8h2a2.4 2.4 0 0 1 0 4.8h-2" stroke="#8C4F19" stroke-width="1.75" stroke-linecap="round"/><path d="M8 4.2c0 1.3 1.2 1.5 1.2 2.8M12 4.2c0 1.3 1.2 1.5 1.2 2.8" stroke="#D98218" stroke-width="1.6" stroke-linecap="round"/></svg>',
  moon: '<svg viewBox="0 0 24 24" fill="none"><path d="M19.2 14.6A7.6 7.6 0 0 1 9.4 4.8a7.6 7.6 0 1 0 9.8 9.8Z" fill="#F6C84C" stroke="#B86B14" stroke-width="1.75" stroke-linejoin="round"/><path d="M17.5 4.2l.6 1.6 1.6.6-1.6.6-.6 1.6-.6-1.6-1.6-.6 1.6-.6.6-1.6Z" fill="#F2B830"/></svg>',
  pen: '<svg viewBox="0 0 20 20" fill="none"><path d="M13.8 3.2a1.8 1.8 0 0 1 2.5 2.5L7.4 14.6l-3.6 .9 .9-3.6 8.9-8.7Z" fill="#FCE5B4" stroke="#9C5708" stroke-width="1.6" stroke-linejoin="round"/></svg>',
  chat: '<svg viewBox="0 0 22 22" fill="none"><path d="M11 3.2c4.9 0 8.5 3.1 8.5 7s-3.6 7-8.5 7c-1.3 0-2.5-.2-3.6-.7L3.5 18l1.1-3.3C3.3 13.5 2.5 11.9 2.5 10.2c0-3.9 3.6-7 8.5-7Z" fill="#FFF3D1" stroke="#6E4720" stroke-width="1.7" stroke-linejoin="round"/><circle cx="8" cy="10.2" r="1.1" fill="#6E4720"/><circle cx="11" cy="10.2" r="1.1" fill="#6E4720"/><circle cx="14" cy="10.2" r="1.1" fill="#6E4720"/></svg>',
  sparkle: '<svg viewBox="0 0 22 22" fill="none"><path d="M10.5 2.5l2 5.4 5.4 2-5.4 2-2 5.4-2-5.4-5.4-2 5.4-2 2-5.4Z" fill="#F6C445" stroke="#9C5708" stroke-width="1.6" stroke-linejoin="round"/><path d="M17.2 13.5l.8 2.1 2.1.8-2.1.8-.8 2.1-.8-2.1-2.1-.8 2.1-.8.8-2.1Z" fill="#E59A24"/></svg>',
  cup: '<svg viewBox="0 0 22 22" fill="none"><path d="M5 9.5h12v4.8a5.5 5.5 0 0 1-5.5 5.5h-1A5.5 5.5 0 0 1 5 14.3V9.5Z" fill="#DFEFE0" stroke="#3B6E45" stroke-width="1.7" stroke-linejoin="round"/><path d="M6.5 11.5h9" stroke="#3B6E45" stroke-width="1.4"/><path d="M8.5 4.2c0 1.2 1 1.4 1 2.6M13 4.2c0 1.2 1 1.4 1 2.6" stroke="#5A8F60" stroke-width="1.5" stroke-linecap="round"/></svg>',
  target: '<svg viewBox="0 0 22 22" fill="none"><circle cx="11" cy="11" r="7.8" fill="#FDE8E1" stroke="#B54832" stroke-width="1.7"/><circle cx="11" cy="11" r="4.3" fill="#FFFDF9" stroke="#D96B52" stroke-width="1.6"/><circle cx="11" cy="11" r="1.6" fill="#B54832"/></svg>',
  note: '<svg viewBox="0 0 22 22" fill="none"><rect x="4" y="3.2" width="14" height="15.6" rx="2.8" fill="#FFF3D1" stroke="#8C4F19" stroke-width="1.7"/><path d="M7.5 8h7M7.5 11.5h7M7.5 15h4.5" stroke="#8C4F19" stroke-width="1.5" stroke-linecap="round"/></svg>',
  bolt: '<svg viewBox="0 0 22 22" fill="none"><path d="M12.2 2.8L5.2 12h5.3l-.9 7.2 7.2-9.4h-5.3l.7-7Z" fill="#F6C445" stroke="#9C5708" stroke-width="1.65" stroke-linejoin="round"/></svg>',
  mail: '<svg viewBox="0 0 20 20" fill="none"><rect x="2.5" y="4.5" width="15" height="11" rx="2.2" fill="#E7F1E4" stroke="#3B6E45" stroke-width="1.6"/><path d="M3.2 5.5L10 10.6l6.8-5.1" stroke="#3B6E45" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  wallet: '<svg viewBox="0 0 20 20" fill="none"><rect x="2.5" y="4.5" width="15" height="11" rx="2.2" fill="#FCEFD2" stroke="#9C5708" stroke-width="1.6"/><path d="M2.5 8.2h15M6 12.2h3.2" stroke="#9C5708" stroke-width="1.6" stroke-linecap="round"/></svg>',
  goal: '<svg viewBox="0 0 20 20" fill="none"><circle cx="10" cy="10" r="6.8" fill="#EAF2E8" stroke="#3B6E45" stroke-width="1.6"/><circle cx="10" cy="10" r="3.2" stroke="#3B6E45" stroke-width="1.5"/><circle cx="10" cy="10" r="1.2" fill="#3B6E45"/></svg>',
  check: '<svg viewBox="0 0 20 20" fill="none"><rect x="3" y="3" width="14" height="14" rx="3.5" fill="#FCEFD2" stroke="#9C5708" stroke-width="1.6"/><path d="M6.6 10.2l2.3 2.3 4.6-4.8" stroke="#9C5708" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  clock: '<svg viewBox="0 0 16 16" fill="none"><circle cx="8" cy="8" r="6" stroke="currentColor" stroke-width="1.6"/><path d="M8 4.8v3.4l2.3 1.4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>',
};

export function hkIcon(name, cls = 'hk-svg-ico') {
  const span = el('span', { class: cls, 'aria-hidden': 'true' });
  span.innerHTML = ICON_SVGS[name] || ICON_SVGS.sparkle;
  return span;
}

export function nijikaAvatarSvg() {
  return el('span', { class: 'nijika-avatar', 'aria-hidden': 'true' },
    el('img', { src: '/static/icon.svg', alt: '', width: 34, height: 34, loading: 'lazy' }));
}

export function getTimeOfDayMood() {
  const period = getActiveMoodPeriod();
  if (period === 'night') {
    return {
      period: 'night',
      greeting: '晚上好',
      iconName: 'moon',
      badge: '🌙',
      sprite: '/static/icon.svg',
      placeholder: '睡前有什么想记在手账上？',
    };
  }
  if (period === 'afternoon') {
    return {
      period: 'afternoon',
      greeting: '下午好',
      iconName: 'tea',
      badge: '☕',
      sprite: '/static/icon.svg',
      placeholder: '泡了红茶，有什么想记一笔？',
    };
  }
  return {
    period: 'morning',
    greeting: '早上好',
    iconName: 'sun',
    badge: '☀️',
    sprite: '/static/icon.svg',
    placeholder: `和${getButlerDisplayName()}说句话，或随手记一笔…`,
  };
}

export function createMoodSwitcherPill() {
  const modes = [
    { id: 'morning', label: '晨光', icon: 'sun', title: '切换为早安斜射窗光与晨间迎宾' },
    { id: 'afternoon', label: '午茶', icon: 'tea', title: '切换为午后红茶暖光与茶歇陪伴' },
    { id: 'night', label: '星夜', icon: 'moon', title: '切换为星夜追光与护眼暗色' },
  ];
  const wrap = el('div', { class: 'spatial-mood-switcher', role: 'group', 'aria-label': '空间光影与皮肤切换' });
  const renderBtns = () => {
    const cur = getActiveMoodPeriod();
    const skin = getSkinConfig();
    const curForm = getActiveForm();
    wrap.replaceChildren(
      ...FORM_ORDER.map((fid) => {
        const fm = FORM_MODES[fid];
        return el('button', {
          type: 'button',
          class: 'mood-switch-btn form-switch-btn' + (curForm === fid ? ' is-active' : ''),
          title: fm.desc,
          onclick: () => setActiveForm(fid),
        }, el('span', {}, fm.name));
      }),
      el('span', { class: 'mood-sep-dot', 'aria-hidden': 'true' }, '｜'),
      ...modes.map((m) => el('button', {
        type: 'button',
        class: 'mood-switch-btn' + (cur === m.id ? ' is-active' : ''),
        title: m.title,
        onclick: () => setManualMood(m.id),
      }, hkIcon(m.icon, 'q-chip-ico'), el('span', {}, m.label))),
      el('button', {
        type: 'button',
        class: 'mood-switch-btn skin-pill-trigger',
        title: '切换主题皮肤与网页形态（原皮 / 助手 / STARRY / 唐纸）',
        onclick: (e) => {
          e.stopPropagation();
          toggleSkinStudioPopover(e.currentTarget);
        },
      }, el('span', { class: 'skin-pill-dot', 'aria-hidden': 'true' }), el('span', {}, `皮肤 · ${skin.shortName}`)),
    );
  };
  renderBtns();
  window.addEventListener('hk-mood-change', renderBtns);
  window.addEventListener('hk-theme-change', renderBtns);
  window.addEventListener('hk-skin-change', renderBtns);
  window.addEventListener('hk-form-change', renderBtns);
  return wrap;
}

function tidyStatusInfo(item) {
  const t = String(item.title || '') + String(item.result || '');
  const col = item.action?.collection || '';
  if (col === 'transactions' || col === 'balance_snapshots' || /支出|记账|账单|¥|JPY|扣费/.test(t)) {
    return { tag: '✓ 已记账', icon: 'wallet', tone: 'amber' };
  }
  if (/邮件|归档|收件|信/.test(t)) {
    return { tag: '✓ 已归档', icon: 'mail', tone: 'sage' };
  }
  if (col === 'goals' || col === 'goal_logs' || /目标|重点|主线|步骤/.test(t)) {
    return { tag: '✓ 标为重点', icon: 'goal', tone: 'sage' };
  }
  return { tag: '✓ 已理顺', icon: 'check', tone: 'amber' };
}


export function organizedCard(doneList, onDone, runOrganize) {
  if (!doneList || !doneList.length) return null;
  const topItems = doneList.slice(0, 3);
  const moreItems = doneList.slice(3, 12);

  const renderTidyRow = (i) => {
    const info = tidyStatusInfo(i);
    const rowEl = el('li', { class: 'bento-tidy-item' },
      el('span', { class: `bento-tidy-badge ${info.tone}` }, hkIcon(info.icon, 'tidy-badge-svg')),
      el('span', { class: 'bento-tidy-text' }, cleanPreview(i.title)),
      el('span', { class: 'bento-tidy-right' },
        el('span', { class: `bento-status-pill ${info.tone}` }, info.tag),
        i.can_undo ? el('button', {
          type: 'button',
          class: 'bento-undo-btn',
          onclick: async (e) => {
            e.currentTarget.disabled = true;
            try {
              await post(`/api/butler/items/${i.id}/undo`);
              toast('已撤销');
              if (onDone) setTimeout(onDone, 600);
            } catch (err) {
              e.currentTarget.disabled = false;
              toast(err.message, 'error');
            }
          },
        }, '撤销') : null));
    return rowEl;
  };

  return el('section', { class: 'bento-card nijika-organized-bento' },
    el('div', { class: 'bento-card-bar' },
      el('div', { class: 'bento-card-title' },
        hkIcon('sparkle', 'bento-svg-ico'),
        butlerLabelSpan('bento-title-text', (name) => `${name}已帮你整理好`)),
      runOrganize ? el('button', { class: 'bento-bar-link', type: 'button', onclick: runOrganize }, '整理一轮 ↻') : null),
    el('ul', { class: 'bento-tidy-list' }, topItems.map(renderTidyRow)),
    moreItems.length ? el('details', { class: 'q-more bento-tidy-more' },
      el('summary', {}, `更多 ${moreItems.length} 项记录`),
      el('ul', { class: 'bento-tidy-list', style: 'margin-top:6px;' }, moreItems.map(renderTidyRow))) : null,
    el('div', { class: 'bento-corner-stage', 'aria-hidden': 'true' },
      el('img', { class: 'nijika-sticker-badge companion-only', src: '/static/icon.svg', alt: '', width: 58, height: 42, loading: 'lazy' }),
      el('img', { class: 'bento-corner-chibi', src: '/static/icon.svg', alt: '', width: 96, height: 132, loading: 'lazy' })));
}

// 今天页的内嵌聊天壳：迎宾立绘 + 输入舱 + 可收起的对话托盘。聊天本体在 chat-core.js。
export function askBox(onChange, stats = {}) {
  const chatTray = el('div', { class: 'nijika-chat-tray', hidden: true });
  const pendingSlot = el('div', { class: 'askbox-pending-slot', hidden: true });
  let chatOpen = false;
  const chatToggleBtn = el('button', { type: 'button', class: 'owui-cap-pill pill-chip-btn', title: '展开或收起与助手的对话视窗', onclick: () => setChatOpen(!chatOpen) }, hkIcon('chat', 'q-chip-ico'), '对话');
  const organizeBtn = el('button', { type: 'button', class: 'owui-cap-pill pill-chip-btn gold hide-xs', title: '让助手主动整理近期记录并梳理缺口', onclick: () => core.go('organize', 'deep') }, '✦ 整理桌面');
  const fullLink = el('a', { href: '#/chat', class: 'owui-cap-pill pill-chip-btn hide-xs', style: 'text-decoration:none;', title: '打开全屏聊天页' }, '全屏');
  const drawerEl = el('div', { class: 'nijika-thread-drawer', hidden: true });
  const threadBtn = el('button', { type: 'button', class: 'btn quiet sm', onclick: () => { renderThreadDrawer(); drawerEl.hidden = !drawerEl.hidden; } }, '历史');

  const core = createChatCore({
    turns: stats.chatTurns || [], pendingItems: stats.pendingItems || [], onChange, reloadPage: onChange,
    pendingHost: pendingSlot,
    extraLeft: [organizeBtn, chatToggleBtn, fullLink],
    onThreadsChange: () => { renderThreadDrawer(); syncThreadBtn(); },
    onRunningChange: (on) => { if (on) setChatOpen(true); wrap.dataset.running = on ? 'true' : ''; },
  });

  const setChatOpen = (open) => {
    chatOpen = Boolean(open);
    chatTray.hidden = !chatOpen;
    wrap.classList.toggle('is-chat-open', chatOpen);
    chatToggleBtn.classList.toggle('is-active', chatOpen);
    if (chatOpen) core.scrollToLatest(false);
  };
  const syncThreadBtn = () => {
    const cur = core.getActiveThread();
    threadBtn.textContent = cur ? `会话（${cur.turns.length}）` : `历史（${core.getThreads().length}）`;
  };
  const renderThreadDrawer = () => {
    const threads = core.getThreads(), active = core.getActiveRootId();
    drawerEl.replaceChildren(
      el('div', { class: 'nijika-drawer-head' },
        el('strong', {}, `历史对话（${threads.length} 组）`),
        el('div', { style: 'display:flex;gap:6px;' },
          el('button', { type: 'button', class: 'btn quiet sm', onclick: () => { core.switchThread(null); drawerEl.hidden = true; } }, '+ 新对话'),
          el('button', { type: 'button', class: 'btn ghost sm', onclick: () => { drawerEl.hidden = true; } }, '收起'))),
      threads.length ? el('ul', { class: 'nijika-thread-list' }, threads.map((th) => el('li', { class: 'nijika-thread-item' + (th.rootId === active ? ' active' : '') },
        el('button', { type: 'button', class: 'nijika-thread-btn', onclick: () => { core.switchThread(th.rootId); drawerEl.hidden = true; } },
          el('span', { class: 'nijika-thread-title' }, th.title),
          el('span', { class: 'nijika-thread-meta num' }, `${th.turns.length} 轮 · ${clock(th.updatedAt)}`)))))
        : el('p', { class: 'meta', style: 'margin:6px 0 0;' }, '还没有历史对话，直接跟助手说第一句话吧！'));
  };

  const mood = getTimeOfDayMood();
  const greetTextNode = document.createTextNode(mood.greeting);

  const stageBackdropImg = el('img', { class: 'nijika-stage-backdrop-img', src: '/static/icon.svg', alt: '', width: 1536, height: 1024, fetchpriority: 'high' });
  // 舞台两侧的 Q 版小人热点卡已撤（2026-11-09 苹果化第 3 批）：去各页走侧栏或手机标签栏，聊天就用下面的输入框
  const magEditorialRibbon = el('div', { class: 'magazine-only-masthead companion-only' },
    el('span', { class: 'mag-issue-no num' }, 'ISSUE NO. 30 · AUTUMN / WINTER'),
    el('span', { class: 'mag-issue-title' }, 'HAKONIWA · 暮らしと靴下とリズム'),
    el('span', { class: 'mag-issue-note' }, 'FEATURE: WHITE RIBBED SOCKS, LOAFERS & SUNLIT ROOM'));

  const syncMood = () => {
    const m = getTimeOfDayMood();
    greetTextNode.nodeValue = m.greeting;
    core.syncModeUI();
  };
  window.addEventListener('hk-theme-change', syncMood);
  window.addEventListener('hk-mood-change', syncMood);
  window.addEventListener('hk-skin-change', syncMood);

  const peekStage = el('div', { class: 'nijika-peek-stage nijika-immersive-stage', style: '--stage-ambient-url: url("/static/icon.svg")' },
    magEditorialRibbon,
    el('div', { class: 'nijika-stage-top-bar' },
      el('div', { class: 'nijika-greeting-minimal' },
        el('div', { class: 'nijika-meta-slot', id: 'today-meta-slot' }),
        el('div', { class: 'nijika-hero-title-row' },
          el('h1', { class: 'nijika-greeting-h1' }, greetTextNode)))),
    el('div', { class: 'nijika-stage-art-frame companion-only' },
      stageBackdropImg));

  const trayToolbar = el('div', { class: 'nijika-tray-toolbar' },
    el('div', { class: 'nijika-tray-left' },
      threadBtn,
      el('button', { type: 'button', class: 'btn quiet sm', onclick: () => core.go('intake') }, '+ 随手记'),
      el('button', { type: 'button', class: 'btn quiet sm', onclick: () => core.go('mentor', 'deep') }, '理清思绪'),
      el('button', { type: 'button', class: 'btn quiet sm', onclick: () => core.runIntent({ kind: 'triage_chat' }, { display: '聊聊待办' }) }, '聊聊待办')),
    el('div', { class: 'nijika-tray-right' },
      el('a', { href: '#/chat', class: 'btn quiet sm', style: 'text-decoration:none;' }, '全屏打开'),
      el('button', { type: 'button', class: 'btn ghost sm', onclick: () => setChatOpen(false) }, '收起')));
  chatTray.append(trayToolbar, drawerEl, core.streamEl);

  const form = el('form', { class: 'askbox nijika-peek-form', onsubmit: (e) => { e.preventDefault(); core.go(); } }, peekStage, core.composerPod, pendingSlot, chatTray);
  const wrap = el('section', { class: 'nijika-peek-zone nijika-chat-shell askbox-wrap' }, form);
  mountComposerRimWalker(core.composerPod, core.input, wrap);
  syncThreadBtn();
  wrap.runPrompt = (text, job = 'ask', depth = 'auto') => { wrap.scrollIntoView({ behavior: 'smooth', block: 'center' }); setChatOpen(true); core.runPrompt(text, job, depth); };
  wrap.runIntent = (intent, o = {}) => { wrap.scrollIntoView({ behavior: 'smooth', block: 'center' }); setChatOpen(true); return core.runIntent(intent, o); };
  wrap.runOrganize = () => { wrap.scrollIntoView({ behavior: 'smooth', block: 'center' }); setChatOpen(true); core.go('organize', 'deep'); };
  wrap.focusReply = (target, prefill = '') => { wrap.scrollIntoView({ behavior: 'smooth', block: 'center' }); core.setReplyTarget(target, prefill); };
  wrap.dispose = () => { window.removeEventListener('hk-theme-change', syncMood); window.removeEventListener('hk-mood-change', syncMood); window.removeEventListener('hk-skin-change', syncMood); core.dispose(); };
  if (core.hasRunningTurn()) setChatOpen(true);
  return wrap;
}

const JOB_OF = { 早报: 'morning', 晚间整理: 'evening', 周回顾: 'weekly', 月报: 'monthly', 年度回顾: 'yearly' };

export function changedText(changed) {
  return `${changed.length} 条年轮记录有更新`;
}

// 把简报正文渲染成结构化段落与列表，并自动剔除与标题重复的首行
// 简报卡片顶上那句话按种类说（2026-11-09：原来写死「早安！」，下午 4 点的晚间整理也在说早安）
const BRIEF_MOTTO = {
  早报: '「早安！一起把今天也过成，充实又开心的一天吧！♪」',
  晚间整理: '「今天辛苦啦！看看今天留下了些什么吧♪」',
  周回顾: '「这一周也走过来啦，回头看一眼吧♪」',
  月报: '「一个月过去啦，看看走了多远吧♪」',
  年度回顾: '「这一年辛苦啦，一起翻翻这一整年吧♪」',
};

function renderFormattedBrief(body, title) {
  if (!body) return null;
  const lines = String(body).trim().split('\n');
  const blocks = [];
  let curList = null;
  let cutNote = null;
  const cleanTitle = cleanPreview(title || '');

  for (let idx = 0; idx < lines.length; idx += 1) {
    const line = cleanPreview(lines[idx]);
    if (!line) {
      curList = null;
      continue;
    }
    if (idx === 0 && cleanTitle && (line === cleanTitle || line.startsWith(cleanTitle))) {
      continue;
    }
    const bulletMatch = line.match(/^[-•*]\s+(.*)$/);
    if (bulletMatch) {
      if (!curList) {
        curList = el('ul', { class: 'brief-list' });
        blocks.push(curList);
      }
      curList.append(el('li', {}, cleanPreview(bulletMatch[1])));
    } else if (/^（这份.+提前收尾写的.*）$/.test(line)) {   // 程序在提前收尾时附的说明（runner.cut_note）：单独显示，不折进「展开其余内容」
      curList = null;
      cutNote = el('p', { class: 'brief-cut' }, icon('alert'), el('span', {}, line.slice(1, -1)));
    } else {
      curList = null;
      blocks.push(el('p', { class: 'brief-p' }, line));
    }
  }

  if (blocks.length <= 5) return el('div', { class: 'brief-body' }, blocks, cutNote);
  return el('div', { class: 'brief-body' },
    blocks.slice(0, 4),
    el('details', { class: 'q-more' },
      el('summary', {}, '展开其余内容'),
      blocks.slice(4)),
    cutNote);
}

export function briefCard(b, more, onRewrite) {
  const timeStr = clock(b.created_at).split(' ').pop() || b.on_date || '';
  const dateLabel = [b.on_date, timeStr && timeStr !== b.on_date ? timeStr : ''].filter(Boolean).join(' ');
  let staleFoot = null;
  if ((b.changed || []).length) {
    const out = el('span', {});
    const btn = onRewrite ? el('button', { class: 'linkish', type: 'button', onclick: async () => {
      btn.disabled = true; out.textContent = ' 重写中…';
      try {
        const { run } = await post('/api/butler/run', { job: JOB_OF[b.kind] });
        const r = await waitRun(run, (n) => { out.textContent = ` 重写中${'.'.repeat((n % 3) + 1)}`; });
        if (r.status !== 'done') throw new Error(r.error || '未完成');
        onRewrite();
      } catch (e) { btn.disabled = false; out.textContent = ` ${e.message}`; }
    } }, '重新生成') : null;
    staleFoot = el('div', { class: 'brief-foot' },
      el('span', {}, `撰写后有 ${b.changed.length} 条记录已更新`),
      btn,
      out);
  }
  const waitingList = Array.isArray(b.waiting) ? b.waiting.filter((w) => w && w.title) : [];
  const waitingNode = waitingList.length ? el('div', { class: 'brief-waiting-box', style: 'margin:8px 0 10px;' },
    el('strong', {}, `今天等你的 ${waitingList.length} 件事：`),
    el('ol', { style: 'margin:4px 0 0 18px;padding:0;' }, waitingList.map((w) => el('li', {},
      `${w.title}${w.did ? `（${w.did}）` : ''}${w.ask ? ` → ${w.ask}` : ''}`)))) : null;
  const runItemsNode = (b.items || []).length ? el('details', { class: 'q-more', style: 'margin-top:8px' },
    el('summary', {}, `本轮管家同步产出 ${b.items.length} 项记录与建议`),
    el('ul', { class: 'others', style: 'margin-top:6px' }, b.items.map((it) => el('li', {},
      el('span', { class: 'pill', style: 'margin-right:6px' }, it.mode === 'done' ? '直接记录' : '建议'),
      el('span', {}, cleanPreview(it.title)),
      it.result ? el('span', { class: 'meta', style: 'margin-left:6px' }, `（${cleanPreview(it.result)}）`) : null)))) : null;
  let markedBriefSeen = Boolean(b.seen_at);
  const markBriefSeen = () => {
    if (markedBriefSeen || !b.id) return;
    markedBriefSeen = true;
    post(`/api/briefs/${b.id}/seen`, {}).catch(() => {});
  };
  const fullBodyNode = waitingNode
    ? el('details', { class: 'q-more', ontoggle: (e) => { if (e.currentTarget.open) markBriefSeen(); } },
        el('summary', {}, '展开全文'), renderFormattedBrief(b.body, b.title))
    : renderFormattedBrief(b.body, b.title);
  return el('article', { class: 'brief nijika-brief-card', onclick: markBriefSeen },
    el('header', {},
      el('span', { class: 'brief-badge' }, hkIcon('note', 'brief-svg-ico'), butlerLabelSpan('', (name) => `${name}的${b.kind || '简报'}`)),
      el('small', { class: 'num' }, dateLabel),
      el('a', { class: 'linkish act', href: '#/reviews' }, '历史回顾 →'),
      el('img', { class: 'brief-postmark-img companion-only', src: '/static/icon.svg', alt: '', width: 52, height: 36, loading: 'lazy', 'aria-hidden': 'true' }),
      el('img', { class: 'brief-wax-img companion-only', src: '/static/icon.svg', alt: '', width: 42, height: 48, loading: 'lazy', 'aria-hidden': 'true', title: 'HAKONIWA · MORNING BRIEF' })),
    el('div', { class: 'brief-polaroid-layout' },
      el('div', { class: 'brief-polaroid-main' },
        el('p', { class: 'brief-nijika-motto companion-only' }, BRIEF_MOTTO[b.kind] || BRIEF_MOTTO.早报),
        el('h3', {}, cleanPreview(b.title)),
        waitingNode,
        fullBodyNode,
        runItemsNode,
        staleFoot),
      el('div', { class: 'brief-polaroid-aside companion-only', 'aria-hidden': 'true' },
        el('img', { class: 'brief-polaroid-img brief-clean-snap', src: '/static/icon.svg', alt: '', width: 136, height: 112, loading: 'lazy' }))),
    more || null);
}

// 今天页上管家那一块。返回分块节点以便桌面端双栏排布。
export async function butlerSection(reload) {
  let j;
  try { j = await api('/api/butler'); } catch (e) {
    const errNode = el('p', { class: 'error' }, `管家：${e.message}`);
    return { nodes: [errNode], briefNodes: [errNode], askNode: null, historyNode: null, pending: 0, coveredNextIds: new Set() };
  }
  if (!j.config.ready) {
    const hintNodes = [el('div', { class: 'panel-card' }, el('p', { class: 'hint' }, '管家尚未配置。', el('a', { href: '#/settings' }, '前往设置'), '填写模型网关后即可启用早报、问答与随手记。'))];
    return { ready: false, pending: j.pending.length, nodes: hintNodes, briefNodes: hintNodes, askNode: null, inflight: j.inflight || [], goalsUnsynced: j.goals_unsynced || [], historyNode: null, coveredNextIds: new Set() };
  }
  const [first, ...rest] = j.briefs;
  const briefNodes = [
    first ? briefCard(first, rest.length ? el('details', { class: 'q-more', style: 'margin-top:10px' }, el('summary', {}, `更多简报（${rest.map((b) => b.kind).join('、')}）`), rest.map((b) => briefCard(b, null, reload))) : null, reload)
      : el('div', { class: 'panel-card' }, el('p', { class: 'hint' }, '今日早报尚未生成（每天 08:00 自动撰写）。')),
  ];
  const infoGaps = Array.isArray(j.info_gaps) ? j.info_gaps : [];
  const gapItems = infoGaps.map((g, idx) => ({
    id: g.key || `gap-${idx}`,
    isGap: true,
    status: 'open',
    kind: g.area || '确认',
    title: cleanPreview(g.title),
    why: cleanPreview(g.why || ''),
    action: { type: 'inquire', options: Array.isArray(g.options) ? g.options : [] },
  }));
  const doneDirectly = (j.recent || []).filter((i) => i.mode === 'done' && i.status !== 'undone');
  const allNonReminders = j.pending.filter((i) => !isReminder(i));
  const askNode = askBox(reload, { chatTurns: j.chat_turns || [], pendingItems: [...allNonReminders, ...gapItems] });
  const organizedNode = organizedCard(doneDirectly, reload, () => askNode.runOrganize && askNode.runOrganize());
  const coveredNextIds = new Set();
  for (const i of j.pending) {
    if (i.action?.type === 'close_nexts') for (const it of i.action.items || []) coveredNextIds.add(it.id);
    else if (i.action?.type === 'nenrin_fact' && i.action.supersedes) coveredNextIds.add(i.action.supersedes);
  }
  const recent = j.recent.filter((i) => i.mode === 'done' || i.status !== 'open');
  const jobLabel = Object.fromEntries((j.jobs || []).map((x) => [x.job, x.label]));
  const runningRuns = (j.runs || []).filter((r) => r.status === 'running').map((r) => ({ ...r, label: jobLabel[r.job] || r.job }));
  const historyNode = recent.length
    ? el('details', { class: 'more' }, el('summary', {}, `近期全部已处理记录（${recent.length} 条）`), el('ul', { class: 'others' }, recent.map((i) => doneItem(i, reload))))
    : null;
  return {
    nodes: [askNode, ...briefNodes, historyNode].filter(Boolean), briefNodes, askNode, organizedNode, historyNode,
    reminderItems: j.pending.filter(isReminder).map((i) => suggestionItem(i, reload)),
    inflight: j.inflight || [], goalsUnsynced: j.goals_unsynced || [], runningRuns, missed: j.missed || [], pending: j.pending.length, coveredNextIds,
  };
}

// 「等你处理」里年轮的待办：在别处处理完了，在这里关掉。
export function closeNext(n, onDone) {
  const box = el('div', { class: 'close-next', hidden: true });
  const note = el('textarea', { rows: 2, placeholder: '补充结案说明（留空则直接整条结案）', 'aria-label': '处理说明' });
  const out = el('div', {});
  const finish = (msg) => { toast(msg); box.replaceChildren(el('p', { class: 'meta' }, msg)); if (onDone) setTimeout(onDone, 1000); };
  const write = async (payload) => {
    busy(box, true);
    try {
      const r = await post(`/api/nexts/${n.id}/close`, { version: n.version, ...payload });
      finish(r.category === 'next' ? '已更新剩余待办' : '已结案');
    } catch (e) { busy(box, false); out.replaceChildren(el('p', { class: 'error' }, e.message)); }
  };
  const whole = el('button', { class: 'btn sm', type: 'button', onclick: () => {
    write({ done: note.value.trim() });
  } }, '整条结案');
  const part = el('button', { class: 'btn quiet sm', type: 'button', onclick: async () => {
    if (!note.value.trim()) { note.focus(); return; }
    busy(box, true); out.replaceChildren(el('p', { class: 'meta' }, '管家正在起草剩余待办…'));
    try {
      const d = await post(`/api/nexts/${n.id}/draft`, { note: note.value.trim() });
      busy(box, false);
      out.replaceChildren(
        el('p', { class: 'meta' }, d.remaining ? '起草剩余内容：' : `已完成：${d.done}`),
        d.remaining ? el('p', { class: 'text draft' }, d.remaining) : '',
        el('div', { class: 'card-acts' },
          el('button', { class: 'btn sm', type: 'button', onclick: () => write({ remaining: d.remaining, done: d.done }) }, '确认写入'),
          el('button', { class: 'btn quiet sm', type: 'button', onclick: () => out.replaceChildren() }, '取消')));
    } catch (e) { busy(box, false); out.replaceChildren(el('p', { class: 'error' }, e.message)); }
  } }, '部分完成');
  const cancelBtn = el('button', { class: 'btn ghost sm', type: 'button', onclick: () => { box.hidden = true; } }, '收起');
  box.append(note, el('div', { class: 'card-acts' }, whole, part, cancelBtn), out);
  const open = el('button', { class: 'btn quiet sm', type: 'button', onclick: () => { box.hidden = !box.hidden; if (!box.hidden) note.focus(); } }, '结案');
  return { trigger: open, drawer: box };
}

export function triageButton(onDone) {
  const out = el('span', { class: 'meta' });
  const btn = el('button', { class: 'act-pill act', type: 'button', onclick: async () => {
    btn.disabled = true; out.textContent = '梳理中…';
    try {
      const { run } = await post('/api/butler/run', { job: 'triage' });
      const r = await waitRun(run, (n) => { out.textContent = `梳理中${'.'.repeat((n % 3) + 1)}`; });
      if (r.status !== 'done') throw new Error(r.error || '未完成');
      sessionStorage.setItem('triage-answer', r.answer || '');
      onDone();
    } catch (e) { btn.disabled = false; out.textContent = e.message; }
  } }, '清点待办');
  return [btn, out];
}

export function triageAnswer() {
  let t = '';
  try { t = sessionStorage.getItem('triage-answer') || ''; sessionStorage.removeItem('triage-answer'); } catch { /* 隐私模式 */ }
  return t ? el('div', { class: 'ask-out' }, el('div', { class: 'answer' }, longText(t))) : null;
}
