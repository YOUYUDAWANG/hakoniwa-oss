// 箱庭新空间 · 专门邮箱界面（mail-view.js，2026-11-14）
// 设计说明：「邮箱界面还是得有 专门的邮箱界面留给我处理邮件」。
// 2026-11-14 续：「正文难以看清」「拉取太频繁要缓存策略」「默认聚合 + 有用/重要/单独给我/全部」。
// 骨架照 macOS 邮件；视觉透气透明干净；列表默认本地缓存，刷新才强制拉远端。
// 2026-11-15：聚合列表读的是后台收信收进来的信，点刷新是现在收一次信；页面写上次收信是什么时候、哪个邮箱没收成。
// 聚合里不知道读没读过，不加未读样式（单个邮箱的列表是现查的，照常有）。
// 2026-11-16 重做：头收成一行工具条（筛选 + 聚合下拉 + 可展开搜索 + 写信/刷新），列表/读信占满；去硬边与读信噪音（）。

import { el, api, clock, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { bodyText, byWho } from '../views/mailbox.js';
import { extractMailLinks, buildSafeHtmlFrame } from '../views/os-app-mail.js';
import { isFixtureMode } from './space-api.js';

const post = (path, body) => api(path, {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body || {}),
});

const FIXTURE_ACCOUNT = 'me@example.com';

const FILTERS = [
  { id: 'useful', label: '有用的' },
  { id: 'important', label: '重要的' },
  { id: 'direct', label: '单独给我' },
  { id: 'all', label: '全部' },
];

const CLIENT_TTL_MS = 60_000; // 本页 1 分钟内切回来不重复打接口

const FIXTURE_MESSAGES = [
  {
    id: 'seminar-1108',
    unread: true,
    from_name: '项目协调人',
    from_addr: 'coordinator@example.org',
    from: '项目协调人 <coordinator@example.org>',
    to: 'me@example.com',
    subject: '【周会】下周三分享顺序与投影设备确认',
    snippet: '请于周四前确认分享题目与连接线需求',
    date: '2026-11-08T16:20:00+09:00',
    body: '各位好：\n\n请确认下周三例会分享顺序，如需 USB-C 转接头请在周四前回复。\n\n项目协调人',
    can_reply: true,
    account: FIXTURE_ACCOUNT,
    labels: ['INBOX'],
    attachments: [],
    useful: true,
    important: true,
    direct: true,
    needs_action: true,
  },
  {
    id: 'order-shipped',
    unread: false,
    from_name: '示例商城',
    from_addr: 'no-reply@shop.example.com',
    from: '示例商城 <no-reply@shop.example.com>',
    to: 'me@example.com',
    subject: '订单已发货通知',
    snippet: '「参考书与笔记本套装」已发出',
    date: '2026-11-12T09:10:00+09:00',
    body: '您订购的商品已发出，预计明日送达。',
    can_reply: false,
    account: FIXTURE_ACCOUNT,
    labels: ['INBOX'],
    attachments: [],
    useful: true,
    important: false,
    direct: false,
    needs_action: true,
  },
  {
    id: 'cloud-receipt',
    unread: false,
    from_name: 'Cloud Storage',
    from_addr: 'billing@cloud.example.com',
    from: 'Cloud Storage <billing@cloud.example.com>',
    to: 'me@example.com',
    subject: 'Your monthly receipt',
    snippet: 'Cloud Storage 50GB ¥450',
    date: '2026-11-11T08:00:00+09:00',
    body: 'Thank you for your purchase.\nCloud Storage 50GB\n¥450',
    can_reply: false,
    account: FIXTURE_ACCOUNT,
    labels: ['INBOX'],
    attachments: [],
    useful: false,
    important: false,
    direct: false,
    needs_action: false,
  },
];

const FIXTURE_OUTBOX = {
  pending: [{
    id: 901,
    subject: 'Re: 【周会】分享题目确认',
    to: ['"项目协调人" <coordinator@example.org>'],
    cc: [],
    body: '你好，\n\n本次分享题目为「系统架构演进笔记」，会自备转接器。\n\n此致',
    created_by: 'butler:',
    created_at: '2026-11-14T02:00:00+09:00',
    why: '回复确认分享题目',
    status: 'pending',
  }],
  recent: [],
};

const FIXTURE_TODO = {
  groups: [{
    id: 'seminar-1108',
    ids: ['seminar-1108'],
    account: FIXTURE_ACCOUNT,
    domain: 'example.org',
    from: '项目协调人',
    action: '周四前确认周会分享题目与投影转接头',
    summary: '下周三例会安排',
    count: 1,
    due: '2026-11-13',
    received_at: '2026-11-08T16:20:00+09:00',
  }],
};

function shownAddrs(list) {
  return (list || []).map((a) => String(a).replace(/^"([^"]*)"\s*</, '$1 <')).join('、');
}

// 多久以前：一小时内按分钟，一天内按小时，再久写日期时间
function ago(iso) {
  const t = new Date(iso).getTime();
  if (!Number.isFinite(t)) return '';
  const min = Math.floor((Date.now() - t) / 60_000);
  if (min < 1) return '刚刚';
  if (min < 60) return `${min} 分钟前`;
  if (min < 24 * 60) return `${Math.floor(min / 60)} 小时前`;
  return clock(iso);
}

function applyFilter(messages, filt) {
  if (filt === 'all') return messages;
  if (filt === 'important') return messages.filter((m) => m.important);
  if (filt === 'direct') return messages.filter((m) => m.direct);
  return messages.filter((m) => m.useful || m.needs_action || m.important);
}

async function fetchMailbox({
  account = 'all', q = '', page = '', filter = 'useful', fresh = false, view = 'aggregate',
} = {}) {
  if (isFixtureMode()) {
    let messages = FIXTURE_MESSAGES.filter((m) => {
      if ((m.box || 'inbox') === 'trash' || (!q && (m.box || 'inbox') !== 'inbox')) return false;   // 和后端一样：收件箱只列没归档的，搜得到归档的
      if (!q) return true;
      const hay = `${m.subject} ${m.from_name} ${m.snippet} ${m.body}`.toLowerCase();
      return hay.includes(String(q).toLowerCase());
    });
    const aggregate = view === 'aggregate' || account === 'all' || !account;
    if (aggregate && !q) messages = applyFilter(messages, filter);
    return {
      account: aggregate ? 'all' : (account || FIXTURE_ACCOUNT),
      kind: aggregate ? 'aggregate' : 'gmail',
      view: aggregate ? 'aggregate' : 'account',
      // 有搜词时与后端一致：不套 useful 筛选，filter 标 all
      filter: aggregate ? (q ? 'all' : filter) : 'all',
      can_send: true,
      needs_reauth: false,
      error: '',
      cached: !fresh,
      source: aggregate ? 'local' : 'live',
      accounts: [{ email: FIXTURE_ACCOUNT, label: '主邮箱', kind: 'gmail', can_send: true, can_modify: true }],
      ...(aggregate ? {
        unread_known: false,
        sync: {
          total: 1, oldest_sync: new Date(Date.now() - (fresh ? 0 : 3 * 60_000)).toISOString(),
          needs_reauth: [], never: [], errors: [],
        },
        ...(fresh ? { refresh: { ran: true, busy: false, new: 0, failed: [] } } : {}),
      } : {}),
      messages,
      next_page: null,
      estimate: messages.length,
    };
  }
  const p = new URLSearchParams();
  p.set('space', '1');
  if (view === 'aggregate' || account === 'all' || !account) {
    p.set('view', 'aggregate');
    p.set('account', 'all');
    if (filter) p.set('filter', filter);
  } else {
    p.set('view', 'account');
    p.set('account', account);
  }
  if (q) p.set('q', q);
  if (page) p.set('page', page);
  if (fresh) p.set('fresh', '1');
  return api(`/api/mailbox?${p}`);
}

async function fetchMessage(id, account = '') {
  if (isFixtureMode()) {
    const hit = FIXTURE_MESSAGES.find((m) => m.id === id) || FIXTURE_MESSAGES[0];
    return { ...hit, reply_to: hit.from, can_modify: true, modify_needs_reconnect: false, box: hit.box || 'inbox' };
  }
  const q = account ? `?account=${encodeURIComponent(account)}` : '';
  return api(`/api/mailbox/messages/${encodeURIComponent(id)}${q}`);
}

// 收拾一封信：archive 归档 / trash 删除（进 Gmail 废纸篓，可恢复）/ unread 标成未读，以及撤销 unarchive / untrash / read。Gmail 那边同步改
const BOX_AFTER = { archive: 'archived', unarchive: 'inbox', trash: 'trash', untrash: 'inbox' };
async function changeMessage(id, action, account = '') {
  if (isFixtureMode()) {
    const hit = FIXTURE_MESSAGES.find((m) => m.id === id);
    if (hit && BOX_AFTER[action]) hit.box = BOX_AFTER[action];
    if (hit && (action === 'unread' || action === 'read')) hit.unread = action === 'unread';
    return { ok: true, id, action, box: BOX_AFTER[action] || null };
  }
  const q = account ? `?account=${encodeURIComponent(account)}` : '';
  return api(`/api/mailbox/messages/${encodeURIComponent(id)}/${action}${q}`, { method: 'POST' });
}

async function fetchOutbox() {
  if (isFixtureMode()) return structuredClone(FIXTURE_OUTBOX);
  return api('/api/mailbox/outbox');
}

async function fetchTodo() {
  if (isFixtureMode()) return structuredClone(FIXTURE_TODO);
  return api('/api/mail/todo').catch(() => ({ groups: [] }));
}

function composerForm({
  to = '', cc = '', subject = '', body = '', title = '写信', sendLabel = '发送',
  account = '', senders = [], onSend, onCancel,
}) {
  const toIn = el('input', { type: 'text', class: 'sp-mail-input', value: to, placeholder: '收件人，多个用逗号隔开', autocomplete: 'off' });
  const ccIn = el('input', { type: 'text', class: 'sp-mail-input', value: cc, placeholder: '抄送（可选）', autocomplete: 'off' });
  const subIn = el('input', { type: 'text', class: 'sp-mail-input', value: subject, placeholder: '主题', autocomplete: 'off' });
  const bodyIn = el('textarea', { class: 'sp-mail-input', rows: '10', placeholder: '正文' });
  bodyIn.value = body;
  const msg = el('p', { class: 'sp-mail-meta' });
  const fromSel = senders.length > 1
    ? el('select', { class: 'sp-mail-input', 'aria-label': '发件邮箱' },
      senders.map((a) => el('option', { value: a.email }, a.email)))
    : null;
  if (fromSel && account) fromSel.value = account;

  const send = el('button', { type: 'submit', class: 'sp-mail-btn is-primary', title: '发送（⌘Enter）' }, sendLabel);
  const form = el('form', {
    class: 'sp-mail-compose',
    onkeydown: (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key === 'Enter' && !e.isComposing && !send.disabled) {
        e.preventDefault();
        form.requestSubmit();
      }
    },
    onsubmit: async (e) => {
      e.preventDefault();
      send.disabled = true;
      msg.textContent = '发送中…';
      try {
        await onSend({
          to: toIn.value,
          cc: ccIn.value,
          subject: subIn.value,
          body: bodyIn.value,
          account: fromSel ? fromSel.value : (account || (senders[0] && senders[0].email) || ''),
        });
      } catch (err) {
        msg.textContent = err.message || String(err);
        send.disabled = false;
      }
    },
  },
    el('button', { type: 'button', class: 'sp-mail-back', onclick: onCancel }, '‹ 返回'),
    el('h3', { class: 'sp-mail-compose-title' }, title),
    fromSel ? el('label', { class: 'sp-mail-field' }, el('span', {}, '发件邮箱'), fromSel) : null,
    el('label', { class: 'sp-mail-field' }, el('span', {}, '收件人'), toIn),
    el('label', { class: 'sp-mail-field' }, el('span', {}, '抄送'), ccIn),
    el('label', { class: 'sp-mail-field' }, el('span', {}, '主题'), subIn),
    el('label', { class: 'sp-mail-field' }, el('span', {}, '正文'), bodyIn),
    el('div', { class: 'sp-mail-compose-acts' },
      send,
      el('button', { type: 'button', class: 'sp-mail-btn', onclick: onCancel }, '取消'),
      msg),
  );
  setTimeout(() => (to ? bodyIn : toIn).focus(), 0);
  return form;
}

export function createMailView({ onAskNijika = null, onPresenceChange = null } = {}) {
  const root = el('section', {
    class: 'sp-mail-posture',
    'aria-label': '邮箱',
  });

  let account = 'all';          // 默认聚合
  let filter = 'useful';         // 默认「有用的」
  let query = '';
  let searchOpen = false;       // 搜信默认收成图标，有词或点开才展开
  let selectedId = '';
  let nextPage = null;
  let box = null;
  let outbox = { pending: [], recent: [] };
  let todo = { groups: [] };
  let busy = false;
  let lastFetchAt = 0;
  let keepComposeOnLoad = false;

  const head = el('header', { class: 'sp-mail-head' });
  const listPane = el('div', { class: 'sp-mail-list-pane', role: 'list', 'aria-label': '邮件列表' });
  const readPane = el('div', { class: 'sp-mail-read-pane', 'aria-live': 'polite' });
  const body = el('div', { class: 'sp-mail-split' }, listPane, readPane);
  root.append(head, body);

  function reportPresence(label) {
    if (typeof onPresenceChange === 'function') onPresenceChange({ label });
  }

  function openSettingsHint() {
    readPane.replaceChildren(
      el('div', { class: 'sp-mail-empty' },
        el('h2', {}, '还没连邮箱'),
        el('p', {}, '到设置里连上 Gmail 或别的邮箱，就能在这里看信、回信。'),
        el('button', {
          type: 'button',
          class: 'sp-mail-btn is-primary',
          onclick: () => {
            document.querySelector('.sp-settings-link')?.click();
          },
        }, '打开设置')),
    );
  }

  function isAggregate() {
    return account === 'all' || box?.view === 'aggregate' || box?.kind === 'aggregate';
  }

  // 单个邮箱：列表是现查邮箱服务商的，有 15 分钟缓存
  function cacheHint() {
    if (!box) return '';
    if (box.cached || box.source === 'local') {
      const age = box.cache_age_sec != null ? ` · ${Math.max(0, Math.round(box.cache_age_sec / 60))} 分钟前` : '';
      return `本地缓存${age} · 点刷新才拉远端`;
    }
    return '刚从邮箱服务商拉取';
  }

  // 聚合：列表是后台收信收进来的信。照实写上次收信是什么时候、哪个邮箱没收成；点「刷新」是现在收一次。
  // 返回几行小字（2026-11-15 以前这里写「本地缓存 · 点刷新才拉远端」，而刷新对聚合列表其实没有作用）
  function syncHints() {
    const s = box?.sync;
    if (!s) return [];
    const r = box.refresh;
    const first = [s.oldest_sync ? `上次收信 ${ago(s.oldest_sync)}` : '还没收过信'];
    if (r?.busy) first.push('后台正在收信，这次没有另外再收');
    // 刚收到的信要等抽完信息才知道有没有用、重不重要：这两个筛选下先不会出现，照实说
    else if (r?.ran) first.push(r.new > 0
      ? `新到 ${r.new} 封${['useful', 'important'].includes(filter) ? '，还在整理，先到「全部」里看' : ''}`
      : '没有新信');
    if (box.unread_known === false) first.push('聚合里不标未读');
    const lines = [first.join(' · ')];
    const reauth = s.needs_reauth || [];
    if (reauth.length) lines.push(`${s.total} 个邮箱里 ${reauth.length} 个需要重新登录：${reauth.join('、')}`);
    const never = (s.never || []).filter((e) => !(s.errors || []).some((x) => x.email === e));
    if (never.length && s.oldest_sync) lines.push(`还没收过信：${never.join('、')}`);
    for (const e of s.errors || []) lines.push(`${e.email} 最近一次没收成：${e.error}`);
    return lines;
  }

  function scopeLabel() {
    if (isAggregate()) return '聚合';
    const email = String(box?.account || account || '');
    if (!email || email === 'all') return '聚合';
    const at = email.indexOf('@');
    if (at > 0 && email.length > 22) return `${email.slice(0, Math.min(at, 10))}…`;
    return email;
  }

  function pickScope(next) {
    account = next;
    selectedId = '';
    searchOpen = false;
    reload({ fresh: false });
  }

  function renderHead() {
    const accounts = box?.accounts || [];
    const expanded = searchOpen || Boolean(query);

    const filterBar = isAggregate() && !query
      ? el('div', { class: 'sp-mail-filters', role: 'group', 'aria-label': '筛选' },
        ...FILTERS.map((f) => el('button', {
          type: 'button',
          class: `sp-mail-chip${filter === f.id ? ' is-on' : ''}`,
          onclick: () => {
            filter = f.id;
            selectedId = '';
            reload({ fresh: false });
          },
        }, f.label)))
      : null;

    const scopeMenu = el('div', { class: 'sp-mail-scope-menu', role: 'listbox', 'aria-label': '邮箱范围' },
      el('button', {
        type: 'button',
        role: 'option',
        class: `sp-mail-scope-opt${isAggregate() ? ' is-on' : ''}`,
        'aria-selected': isAggregate() ? 'true' : 'false',
        onclick: () => pickScope('all'),
      }, '聚合'),
      ...accounts.map((a) => el('button', {
        type: 'button',
        role: 'option',
        class: `sp-mail-scope-opt${!isAggregate() && a.email === box.account ? ' is-on' : ''}`,
        'aria-selected': (!isAggregate() && a.email === box.account) ? 'true' : 'false',
        onclick: () => pickScope(a.email),
      }, a.email)));

    const scope = el('details', { class: 'sp-mail-scope sp-mail-accounts' },
      el('summary', {
        class: 'sp-mail-scope-sum',
        title: isAggregate() ? '聚合邮箱' : (box?.account || account || ''),
      }, scopeLabel()),
      scopeMenu);

    let searchInput = null;
    const searchSlot = expanded
      ? (() => {
        searchInput = el('input', {
          type: 'search',
          class: 'sp-mail-search',
          value: query,
          placeholder: isAggregate() || box?.kind === 'imap' ? '搜信' : '搜信 · from:老师 subject:发表',
          'aria-label': '搜索邮件',
          onkeydown: (e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              query = searchInput.value.trim();
              selectedId = '';
              reload({ fresh: true });
            } else if (e.key === 'Escape') {
              e.preventDefault();
              if (!query) {
                searchOpen = false;
                renderHead();
              } else {
                searchInput.blur();
              }
            }
          },
        });
        return el('div', { class: 'sp-mail-search-slot is-open' }, searchInput);
      })()
      : el('button', {
        type: 'button',
        class: 'sp-mail-btn sp-mail-search-toggle',
        title: '搜信',
        'aria-label': '搜信',
        onclick: () => {
          searchOpen = true;
          renderHead();
          head.querySelector('.sp-mail-search')?.focus();
        },
      }, spIcon('search'));

    const acts = el('div', { class: 'sp-mail-head-acts' },
      ...(box?.can_send ? [el('button', {
        type: 'button',
        class: 'sp-mail-btn is-primary',
        onclick: () => showCompose(),
      }, spIcon('mail'), el('span', {}, '写信'))] : []),
      el('button', {
        type: 'button',
        class: 'sp-mail-btn',
        title: isAggregate() ? '现在收一次信' : '强制从邮箱服务商拉取并更新缓存',
        // 写信中刷新只刷列表，别冲草稿（）
        onclick: () => reload({ fresh: true, keepCompose: true }),
      }, '刷新'));

    const hints = box
      ? (isAggregate() && box.sync ? syncHints() : [cacheHint()]).map((t) => el('p', { class: 'sp-mail-cache-hint' }, t))
      : [];

    // 一行工具条：筛选 · 范围 · 搜索 · 动作；状态小字贴在下面，不另占大块
    head.replaceChildren(...[
      el('div', { class: 'sp-mail-toolbar' },
        ...[filterBar, scope, searchSlot, acts].filter(Boolean)),
      hints.length ? el('div', { class: 'sp-mail-hints' }, ...hints) : null,
    ].filter(Boolean));

    if (expanded && searchInput) setTimeout(() => searchInput.focus(), 0);
  }

  function isComposing() {
    return Boolean(readPane.querySelector('.sp-mail-compose'));
  }

  function searchInputEl() {
    return head.querySelector('.sp-mail-search');
  }

  /** 搜信框有焦点：她 reveal/reload 和说话栏别冲正在打的字（，对齐曲库 ） */
  function holdingSearchDraft() {
    const inp = searchInputEl();
    return Boolean(inp && document.activeElement === inp);
  }

  function holdingMailDraft() {
    return isComposing() || holdingSearchDraft();
  }

  function captureSearchDraft() {
    if (!holdingSearchDraft()) return null;
    return { value: searchInputEl()?.value || '', open: true };
  }

  function restoreSearchDraft(cap) {
    if (!cap) return;
    searchOpen = true;
    const inp = searchInputEl();
    if (!inp) return;
    inp.value = cap.value;
    inp.focus();
  }

  function cancelCompose() {
    keepComposeOnLoad = false;
    if (!isComposing()) return false;
    if (selectedId) void openMessage(selectedId);
    else {
      readPane.replaceChildren(el('div', { class: 'sp-mail-empty' }, el('p', {}, '选左边一封信，或点写信。')));
    }
    return true;
  }

  function resolveSendAccount() {
    return (box?.account && box.account !== 'all' ? box.account : null) || box?.primary || (box?.accounts?.[0]?.email) || '';
  }

  function showCompose(seed = {}) {
    // 写信起来：先收起说话栏，别叠两套输入（）
    try { window.dispatchEvent(new CustomEvent('hakoniwa:dismiss-speak-bar')); } catch { /* ignore */ }
    readPane.replaceChildren(composerForm({
      ...seed,
      account: resolveSendAccount(),
      senders: (box?.accounts || []).filter((a) => a.can_send !== false),
      onCancel: () => { cancelCompose(); },
      onSend: async (v) => {
        if (isFixtureMode()) {
          toast('夹具里假装发出去了');
          await reload();
          return;
        }
        await post('/api/mailbox/outbox', {
          ...v,
          account: v.account || resolveSendAccount(),
          send: true,
          ...(seed.reply_to ? { reply_to: seed.reply_to } : {}),
        });
        toast('发出去了');
        await reload();
      },
    }));
  }

  function renderPending() {
    if (!outbox.pending?.length) return null;
    return el('div', { class: 'sp-mail-pending-block' },
      el('div', { class: 'sp-mail-rail-label' }, `等你点发送 · ${outbox.pending.length}`),
      ...outbox.pending.map((p) => {
        const sendBtn = el('button', {
          type: 'button',
          class: 'sp-mail-btn is-tonal',
          onclick: async (e) => {
            const btn = e.currentTarget;
            btn.disabled = true;
            try {
              if (isFixtureMode()) {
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
                `${byWho(p.created_by)}拟的 · 给 ${shownAddrs(p.to)}${p.why ? ` · ${p.why}` : ''}`)),
            el('div', { class: 'sp-mail-line-acts' },
              sendBtn,
              el('button', {
                type: 'button',
                class: 'sp-mail-btn',
                onclick: () => {
                  showCompose({
                    to: (p.to || []).join(', '),
                    cc: (p.cc || []).join(', '),
                    subject: p.subject,
                    body: p.body,
                    title: '改好再发',
                    sendLabel: '改好了，发送',
                  });
                },
              }, '改一下'),
              el('button', {
                type: 'button',
                class: 'sp-mail-btn',
                onclick: async (e) => {
                  const btn = e.currentTarget;
                  btn.disabled = true;
                  try {
                    if (isFixtureMode()) {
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

  function renderTodo() {
    if (!todo.groups?.length || query) return null;
    return el('div', { class: 'sp-mail-todo-block' },
      el('div', { class: 'sp-mail-rail-label' }, `需要处理 · ${todo.groups.length}`),
      ...todo.groups.map((g) => {
        const openTodoMsg = () => {
          account = g.account || account;
          openMessage(g.id);
        };
        return el('article', { class: 'sp-mail-todo' },
        el('div', { class: 'sp-mail-line' },
          el('div', {
            class: 'sp-mail-line-main is-clickable',
            role: 'button',
            tabindex: '0',
            title: '点开阅读原信',
            onclick: openTodoMsg,
            onkeydown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openTodoMsg(); } },
          },
            el('strong', { class: 'sp-mail-line-title' }, g.action || g.summary || '来信'),
            el('span', { class: 'sp-mail-meta' },
              [g.domain || g.from, g.due ? `${g.due} 截止` : '', clock(g.received_at)].filter(Boolean).join(' · '))),
          el('div', { class: 'sp-mail-line-acts' },
            el('button', {
              type: 'button',
              class: 'sp-mail-btn',
              onclick: openTodoMsg,
            }, '看原信'),
            el('button', {
              type: 'button',
              class: 'sp-mail-btn is-tonal',
              onclick: async (e) => {
                const btn = e.currentTarget;
                btn.disabled = true;
                try {
                  if (isFixtureMode()) {
                    todo.groups = todo.groups.filter((x) => x.id !== g.id);
                    toast('记成处理了');
                    paintList();
                    return;
                  }
                  await post('/api/mail/info/done', { ids: g.ids || [g.id] });
                  toast('记成处理了');
                  await reload();
                } catch (err) {
                  btn.disabled = false;
                  toast(err.message, 'error');
                }
              },
            }, g.count > 1 ? `${g.count} 封都处理了` : '处理了'),
            typeof onAskNijika === 'function' ? el('button', {
              type: 'button',
              class: 'sp-mail-btn',
              onclick: () => onAskNijika({
                area: '邮箱',
                title: g.action || g.summary || '来信',
                prompt: `帮我拟这封信的回信草稿：${g.action || g.summary || g.subject || ''}`,
              }),
            }, '拟回信') : null)),
      );
      }),
    );
  }

  function paintList() {
    const msgs = box?.messages || [];
    const rows = msgs.map((m, idx) => el('button', {
      type: 'button',
      role: 'listitem',
      // 聚合列表不知道读没读过（unread 是 null）：不加未读样式，也不当成读过
      class: `sp-mail-row${m.unread === true && box?.unread_known !== false ? ' is-unread' : ''}${m.id === selectedId ? ' is-selected' : ''}`,
      onclick: () => openMessage(m.id, m.account),
      onkeydown: (e) => {
        if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
        const all = [...listPane.querySelectorAll('.sp-mail-row')];
        const nextIdx = e.key === 'ArrowDown' ? Math.min(all.length - 1, idx + 1) : Math.max(0, idx - 1);
        if (nextIdx === idx) return;
        e.preventDefault();
        all[nextIdx]?.focus();
        const nextMsg = msgs[nextIdx];
        if (nextMsg) void openMessage(nextMsg.id, nextMsg.account);
      },
      oncontextmenu: (e) => {
        if (!canTidy(m)) return;   // 不能收拾的邮箱：留给浏览器自己的菜单
        e.preventDefault();
        openRowMenu(m, e.clientX, e.clientY);
      },
    },
      el('span', { class: 'sp-mail-row-from' }, m.from_name || m.from_addr || m.from || '未知发件人'),
      el('span', { class: 'sp-mail-row-subj' }, m.subject || '（无主题）'),
      el('span', { class: 'sp-mail-row-snip' }, m.snippet || m.action || ''),
      el('span', { class: 'sp-mail-row-date num' }, clock(m.date)),
    ));

    const more = nextPage && !isAggregate() ? el('button', {
      type: 'button',
      class: 'sp-mail-btn',
      onclick: async (e) => {
        const btn = e.currentTarget;
        btn.disabled = true;
        try {
          const moreBox = await fetchMailbox({
            account: box.account, q: query, page: nextPage, filter, view: 'account',
          });
          box.messages = [...(box.messages || []), ...(moreBox.messages || [])];
          nextPage = moreBox.next_page || null;
          paintList();
        } catch (err) {
          toast(err.message, 'error');
          btn.disabled = false;
        }
      },
    }, '再看一批') : null;

    // 读不到 ≠ 没搜到：单邮箱接口失败时回包带 error + 空列表（HTTP 仍 200），只写失败，不落成「没搜到」
    const trouble = isAggregate() ? '' : String(box?.error || (box?.needs_reauth ? '这个邮箱的授权失效了，到设置里重新连接一次' : ''));
    const truncated = isAggregate() && query && box?.search_truncated;
    const empty = query
      ? (truncated
        ? `在已扫的 ${box.search_scanned || '一批'} 封里没找到「${query}」。更旧的还没扫到，可换个词或稍后再搜。`
        : `没搜到和「${query}」有关的信。`)
      : (isAggregate()
        ? (filter === 'all' ? '还没有收进来的信。点刷新收一次。' : `这一类暂时没有。可切「全部」或点刷新。`)
        : '收件箱是空的。');
    // 有搜索词时标一下，否则不再重复写「聚合 · 有用的」（工具条已说明）
    const searchLabel = query ? el('div', { class: 'sp-mail-rail-label' }, `搜「${query}」`) : null;
    const truncatedNote = truncated && rows.length
      ? el('p', { class: 'sp-mail-meta', role: 'status' }, `只扫了最近 ${box.search_scanned} 封，更旧的可能还有。`)
      : null;

    listPane.replaceChildren(...[
      renderPending(),
      (!isAggregate() || filter === 'useful') ? renderTodo() : null,
      searchLabel,
      trouble ? el('p', { class: 'sp-mail-meta', role: 'status' }, query ? `信搜不到：${trouble}` : `没读到：${trouble}`) : null,
      truncatedNote,
      rows.length ? el('div', { class: 'sp-mail-rows' }, ...rows) : (trouble ? null : el('p', { class: 'sp-mail-empty-inline' }, empty)),
      more,
    ].filter(Boolean));
  }

  function showEmptyReader() {
    readPane.replaceChildren(el('div', { class: 'sp-mail-empty' },
      el('p', {}, '选左边一封信阅读，或点「写信」。'),
      outbox.pending?.length
        ? el('p', { class: 'sp-mail-meta' }, `还有 ${outbox.pending.length} 封等你点发送。`)
        : null));
    reportPresence('邮箱');
  }
  // 窄屏（手机）上信占满一屏，信头上这一个回到列表（docs/ux-ledger.md U24）；宽屏列表一直在左边，这个按钮藏着
  function closeMessage() {
    selectedId = '';
    paintList();
    showEmptyReader();
  }

  // 收拾一封：归档、删除先从列表里拿掉（提示条能撤销），标成未读回到列表、这一行变粗（聚合列表不标未读，就只说一声）
  const UNDO = { archive: 'unarchive', trash: 'untrash', unread: 'read', unarchive: 'archive', untrash: 'trash' };
  const DONE_WORDS = { archive: '归档了', trash: '删了，在 Gmail 的废纸篓里，30 天内能恢复', unread: '标成未读了', unarchive: '放回收件箱了', untrash: '从废纸篓拿回来了' };
  async function tidyMessage(msg, action) {
    try {
      await changeMessage(msg.id, action, msg.account || '');
    } catch (err) {
      toast(err?.message || '没改成，稍后再试', 'error');
      return;
    }
    const list = box?.messages || [];
    const at = list.findIndex((x) => x.id === msg.id);
    const row = at >= 0 ? list[at] : null;
    if (action === 'archive' || action === 'trash') {
      if (at >= 0) list.splice(at, 1);
      if (selectedId === msg.id) closeMessage(); else paintList();
    } else if (action === 'unread') {
      if (row) row.unread = true;
      if (selectedId === msg.id) closeMessage(); else paintList();
    } else if (selectedId === msg.id) {
      void openMessage(msg.id, msg.account || '');
    }
    const undo = UNDO[action];
    toast(`「${(msg.subject || '这封信').slice(0, 24)}」${DONE_WORDS[action] || '改好了'}`, 'ok', undo ? {
      action: {
        label: '撤销',
        run: async () => {
          try { await changeMessage(msg.id, undo, msg.account || ''); } catch (err) { toast(err?.message || '没撤销成', 'error'); return; }
          if ((action === 'archive' || action === 'trash') && row && !list.some((x) => x.id === row.id)) list.splice(Math.max(0, at), 0, row);
          if (action === 'unread' && row) row.unread = false;
          paintList();
        },
      },
    } : {});
  }

  // 列表里右键（手机长按）一封：归档、删除、标成未读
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
    if (e.key === 'Escape') { e.preventDefault(); e.stopImmediatePropagation(); closeRowMenu(); return; }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      const btns = [...rowMenu.querySelectorAll('button[role="menuitem"]:not(:disabled)')];
      if (!btns.length) return;
      e.preventDefault();
      const cur = btns.indexOf(document.activeElement);
      const next = e.key === 'ArrowDown' ? (cur + 1) % btns.length : (cur <= 0 ? btns.length - 1 : cur - 1);
      btns[next]?.focus();
    }
  }
  function canTidy(m) {
    const acct = (box?.accounts || []).find((a) => a.email === (m.account || box?.account));
    return Boolean(acct?.can_modify);
  }
  function openRowMenu(m, x, y) {
    closeRowMenu();
    const item = (label, action) => el('button', { type: 'button', role: 'menuitem', onclick: () => { closeRowMenu(); void tidyMessage(m, action); } }, label);
    rowMenu = el('div', { class: 'sp-mail-menu', role: 'menu', 'aria-label': `「${m.subject || '这封信'}」的操作` },
      item('归档', 'archive'), item('删除', 'trash'), item('标成未读', 'unread'));
    document.body.append(rowMenu);
    const r = rowMenu.getBoundingClientRect();
    rowMenu.style.left = `${Math.round(Math.min(Math.max(8, x), window.innerWidth - r.width - 8))}px`;
    rowMenu.style.top = `${Math.round(Math.min(Math.max(8, y), window.innerHeight - r.height - 8))}px`;
    setTimeout(() => { if (rowMenu) document.addEventListener('pointerdown', onRowMenuOutside, true); }, 0);
    document.addEventListener('keydown', onRowMenuKey, true);
    rowMenu.querySelector('button')?.focus();
  }

  async function openMessage(id, msgAccount = '') {
    selectedId = id;
    paintList();
    readPane.replaceChildren(el('p', { class: 'sp-mail-meta' }, '正在打开…'));
    try {
      const owner = msgAccount || (box?.account !== 'all' ? box?.account : '') || account;
      const m = await fetchMessage(id, owner === 'all' ? '' : owner);
      reportPresence(m.subject || '读信');
      const links = extractMailLinks(m);
      const htmlContent = String(m.html || m.html_body || '').trim();
      let viewMode = 'text';
      const bodySlot = el('div', { class: 'sp-mail-body-slot' }, bodyText(m.body || '（正文为空）'));
      const renderBody = () => {
        bodySlot.replaceChildren(
          viewMode === 'html' && htmlContent
            ? buildSafeHtmlFrame(htmlContent)
            : bodyText(m.body || '（正文为空）'),
        );
      };
      const msgOwner = m.account || (owner === 'all' ? '' : owner);
      const tidy = (action) => tidyMessage({ id: m.id, subject: m.subject, account: msgOwner }, action);
      const tidyBtns = m.can_modify
        ? (m.box === 'trash'
          ? [el('button', { type: 'button', class: 'sp-mail-btn', onclick: () => tidy('untrash') }, '从废纸篓拿回来')]
          : [
            m.box === 'archived'
              ? el('button', { type: 'button', class: 'sp-mail-btn', onclick: () => tidy('unarchive') }, '放回收件箱')
              : el('button', { type: 'button', class: 'sp-mail-btn', title: '归档：离开收件箱，搜得到', onclick: () => tidy('archive') }, '归档'),
            el('button', { type: 'button', class: 'sp-mail-btn', title: '删除：进 Gmail 的废纸篓，30 天内能恢复', onclick: () => tidy('trash') }, '删除'),
            el('button', { type: 'button', class: 'sp-mail-btn', onclick: () => tidy('unread') }, '标成未读'),
          ])
        : m.modify_needs_reconnect
          ? [el('a', {
            class: 'sp-mail-btn', href: '/api/connect/gmail/start',
            title: '归档、删除、标未读要先给这个 Gmail「修改邮件」的权限：去 Google 的同意页重新连一次（选这个邮箱）',
          }, '要归档删除：重新连接这个 Gmail')]
          : [];
      const reply = () => {
        const quoted = `${m.date ? new Date(m.date).toLocaleString('ja-JP', { dateStyle: 'medium', timeStyle: 'short' }) : ''} ${m.from}:\n${(m.body || '').split('\n').slice(0, 40).map((l) => `> ${l}`).join('\n')}`;
        showCompose({
          to: m.reply_to || m.from,
          subject: /^(re|回复|返信)\s*[:：]/i.test(m.subject || '') ? m.subject : `Re: ${m.subject || ''}`,
          body: `\n\n${quoted}`,
          title: '回信',
          reply_to: m.id,
        });
      };

      const textBtn = el('button', {
        type: 'button',
        class: 'sp-mail-chip is-on',
        onclick: () => {
          viewMode = 'text';
          textBtn.classList.add('is-on');
          htmlBtn?.classList.remove('is-on');
          renderBody();
        },
      }, '纯文本');
      const htmlBtn = htmlContent
        ? el('button', {
          type: 'button',
          class: 'sp-mail-chip',
          onclick: () => {
            viewMode = 'html';
            htmlBtn.classList.add('is-on');
            textBtn.classList.remove('is-on');
            renderBody();
          },
        }, '原信版式')
        : null;

      readPane.replaceChildren(
        el('article', { class: 'sp-mail-letter' },
          el('header', { class: 'sp-mail-letter-head' },
            el('button', { type: 'button', class: 'sp-mail-back', onclick: closeMessage }, '‹ 收件箱'),
            el('h2', { class: 'sp-mail-letter-subj' }, m.subject || '（无主题）'),
            el('p', { class: 'sp-mail-letter-from' },
              el('strong', {}, m.from_name || m.from || ''),
              m.from_addr && m.from_addr !== m.from_name ? el('span', {}, ` ${m.from_addr}`) : null,
              el('span', { class: 'num' }, clock(m.date))),
            el('p', { class: 'sp-mail-meta' },
              el('span', {}, `给 ${m.to || ''}`),
              m.cc ? el('span', {}, ` · 抄送 ${m.cc}`) : null),
            (m.attachments || []).length
              ? el('p', { class: 'sp-mail-meta' }, '附件：', ...(m.attachments || []).map((a) => el('span', { class: 'sp-mail-chip is-quiet' }, a.name || '附件')))
              : null,
            el('div', { class: 'sp-mail-letter-acts' },
              m.can_reply
                ? el('button', { type: 'button', class: 'sp-mail-btn is-primary', onclick: reply }, '回信')
                : el('span', { class: 'sp-mail-meta' }, '这个邮箱是只读连的，这里回不了信'),
              typeof onAskNijika === 'function'
                ? el('button', {
                  type: 'button',
                  class: 'sp-mail-btn',
                  onclick: () => onAskNijika({
                    area: '邮箱',
                    title: m.subject || '这封信',
                    prompt: `帮我拟这封信的回信草稿（来自 ${m.from_name || m.from || '发件人'}，主题「${m.subject || '无主题'}」）：\n${String(m.body || m.snippet || '').slice(0, 280)}`,
                  }),
                }, '拟回信')
                : null,
              ...tidyBtns,
              m.gmail_url
                ? el('a', { class: 'sp-mail-btn', href: m.gmail_url, target: '_blank', rel: 'noopener' }, '在 Gmail 打开')
                : null,
              typeof onAskNijika === 'function'
                ? el('button', {
                  type: 'button',
                  class: 'sp-mail-btn',
                  onclick: () => onAskNijika({
                    area: '邮箱',
                    title: m.subject || '这封信',
                    prompt: `帮我看看这封信该怎么回：「${m.subject || ''}」`,
                  }),
                }, '带去对话')
                : null)),
          links.length
            ? el('details', { class: 'sp-mail-links-fold' },
              el('summary', {}, `链接 · ${links.length}`),
              el('div', { class: 'sp-mail-links' },
                ...links.map((lk) => el('a', {
                  class: 'sp-mail-link',
                  href: lk.url,
                  target: '_blank',
                  rel: 'noopener noreferrer',
                }, `${lk.label} ↗`))))
            : null,
          el('div', { class: 'sp-mail-body-wrap' },
            htmlContent
              ? el('div', { class: 'sp-mail-body-tools' }, textBtn, htmlBtn)
              : null,
            bodySlot),
          m.truncated ? el('p', { class: 'sp-mail-meta' }, '太长了，后面没显示；完整的到邮箱服务商网页里看。') : null,
        ),
      );
    } catch (err) {
      readPane.replaceChildren(el('p', { class: 'sp-mail-error', role: 'alert' }, err.message || String(err)));
    }
  }

  async function reload({ fresh = false, keepCompose = false, keepSearch = false } = {}) {
    if (busy) return;
    const holdCompose = keepCompose && isComposing();
    const searchCap = keepSearch ? captureSearchDraft() : null;
    if (searchCap) searchOpen = true;
    busy = true;
    try {
      renderHead();
      listPane.replaceChildren(el('p', { class: 'sp-mail-meta' },
        // 聚合点刷新是现在收一次信；单个邮箱点刷新是现查邮箱服务商
        fresh ? ((account === 'all' || !account) && !query ? '正在收信…' : '正在从邮箱服务商拉取…') : '正在打开本地缓存…'));
      const view = (account === 'all' || !account) ? 'aggregate' : 'account';
      const [nextBox, nextOut, nextTodo] = await Promise.all([
        fetchMailbox({ account, q: query, filter, fresh, view }),
        fetchOutbox(),
        fetchTodo(),
      ]);
      box = nextBox;
      outbox = nextOut || { pending: [], recent: [] };
      todo = nextTodo || { groups: [] };
      if (box.view === 'aggregate' || box.account === 'all') account = 'all';
      else if (box.account) account = box.account;
      nextPage = box.next_page || null;
      lastFetchAt = Date.now();
      if (searchCap) searchOpen = true;
      renderHead();
      restoreSearchDraft(searchCap);

      const preserveCompose = (holdCompose || keepComposeOnLoad) && isComposing();
      keepComposeOnLoad = false;
      if (!(box.accounts || []).length && !box.account) {
        listPane.replaceChildren();
        if (!preserveCompose) openSettingsHint();
        reportPresence(preserveCompose ? '邮箱 · 写信' : '邮箱');
        return;
      }
      // 授权失效、没读到：聚合写在上面那几行小字里，单个邮箱写在列表里（原来写在这里，下一行重画列表就盖掉了）
      paintList();
      // 她改了邮箱触发 reveal/reload 或刚从全局搜索切来写信时：别冲掉正在写的信（）
      if (preserveCompose && isComposing()) {
        reportPresence('邮箱 · 写信');
        return;
      }
      if (selectedId) {
        const hit = (box.messages || []).find((m) => m.id === selectedId);
        await openMessage(selectedId, hit?.account || '');
      } else {
        showEmptyReader();
      }
      // openMessage / 空态可能又画过头栏：搜信草稿再护一次（）
      if (searchCap) {
        searchOpen = true;
        renderHead();
        restoreSearchDraft(searchCap);
      }
    } catch (err) {
      listPane.replaceChildren(el('p', { class: 'sp-mail-error', role: 'alert' }, err.message || String(err)));
      toast(err.message || String(err), 'error');
    } finally {
      busy = false;
    }
  }

  return {
    root,
    reveal() {
      // 写信中：只刷列表，不碰读信栏；TTL 过了也 keepCompose（）
      if (isComposing()) {
        if (box && Date.now() - lastFetchAt < CLIENT_TTL_MS) {
          const searchCap = captureSearchDraft();
          if (searchCap) searchOpen = true;
          renderHead();
          restoreSearchDraft(searchCap);
          paintList();
          return;
        }
        void reload({ fresh: false, keepCompose: true, keepSearch: true });
        return;
      }
      // 搜信打字中：别冲未提交的搜词（）
      if (holdingSearchDraft()) {
        if (box && Date.now() - lastFetchAt < CLIENT_TTL_MS) {
          const searchCap = captureSearchDraft();
          searchOpen = true;
          renderHead();
          restoreSearchDraft(searchCap);
          paintList();
          return;
        }
        void reload({ fresh: false, keepSearch: true });
        return;
      }
      // 拉取策略：短时间内切回本页复用上次结果，不反复打接口
      if (box && Date.now() - lastFetchAt < CLIENT_TTL_MS) {
        renderHead();
        paintList();
        return;
      }
      reload({ fresh: false });
    },
    /** 写信/搜信开着时说话栏应被挡住（ / ）；不再 cancelCompose */
    hushForConverse() { return false; },
    openCompose(seed = {}) {
      keepComposeOnLoad = true;
      showCompose(seed);
    },
    reload,
  };
}
