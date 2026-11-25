// 邮箱：你和 agent 都能看的主 Gmail（2026-11-07）。看信每次现查 Gmail，「人生」不留副本。
//   你写的点「发送」直接发；agent 和管家拟的稿放在最上面「等你点发送」，看过没问题再发，也能先改。
//   #/mail 收件箱，#/mail?q=… 搜索，#/mail/<编号> 读一封。
import { el, api, clock, render, section, toast, confirmDialog } from '../lib.js';
import { isMailTodoAgentActionable, canDraftMailReply } from './os-app-shared.js';
import { extractMailLinks, buildSafeHtmlFrame } from './os-app-mail.js';

const post = (path, body) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
const STATUS = { pending: ['等你点发送', 'warn'], sending: ['发送中', ''], sent: ['已发送', ''], failed: ['没发成', 'bad'], cancelled: ['不发了', ''], unknown: ['说不准发没发', 'bad'] };

const shown = (list) => list.map((a) => a.replace(/^"([^"]*)"\s*</, '$1 <')).join('、');
export const byWho = (s = '') => {
  const str = String(s || 'butler:');
  return str.startsWith('owner:') ? '你' : str.startsWith('butler:') ? '管家' : str.replace(/^key:/, '');
};
const wrote = (s) => { const n = byWho(s); return /[a-z0-9]$/i.test(n) ? `${n} ` : n; };  // 英文名后面空一格再接中文

// 正文里的网址变成能点的链接（只认 http/https），其余原样当文字
export function bodyText(text) {
  const box = el('div', { class: 'mail-body' });
  const re = /https?:\/\/[^\s<>（）()「」"'，。]+/g;
  let last = 0;
  for (const m of text.matchAll(re)) {
    if (m.index > last) box.append(document.createTextNode(text.slice(last, m.index)));
    box.append(el('a', { href: m[0], target: '_blank', rel: 'noopener noreferrer' }, m[0].length > 80 ? m[0].slice(0, 77) + '…' : m[0]));
    last = m.index + m[0].length;
  }
  box.append(document.createTextNode(text.slice(last)));
  return box;
}

// 写信 / 回信 / 改 agent 拟的稿：同一个表单。onSend(payload) 返回 Promise。
function composer({ to = '', cc = '', subject = '', body = '', title = '写信', sendLabel = '发送', bodyFirst = false, onSend, onCancel }) {
  const toIn = el('input', { type: 'text', value: to, placeholder: '收件人，几个就用逗号隔开', autocomplete: 'off' });
  const ccIn = el('input', { type: 'text', value: cc, placeholder: '抄送（可选）', autocomplete: 'off' });
  const subIn = el('input', { type: 'text', value: subject, placeholder: '主题', autocomplete: 'off' });
  const bodyIn = el('textarea', { rows: '10', placeholder: '正文' });
  bodyIn.value = body;
  const msg = el('p', { class: 'meta' });
  const send = el('button', { class: 'btn sm', type: 'submit' }, sendLabel);
  const form = el('form', { class: 'dform mail-compose', onsubmit: async (e) => {
    e.preventDefault();
    send.disabled = true; msg.textContent = '发送中…';
    try { await onSend({ to: toIn.value, cc: ccIn.value, subject: subIn.value, body: bodyIn.value }); }
    catch (err) { msg.textContent = err.message; send.disabled = false; }
  } },
    el('p', { class: 'fld wide' }, el('b', {}, title)),
    el('label', { class: 'fld wide' }, '收件人', toIn), el('label', { class: 'fld wide' }, '抄送', ccIn),
    el('label', { class: 'fld wide' }, '主题', subIn), el('label', { class: 'fld wide' }, '正文', bodyIn),
    el('div', { class: 'fld wide' }, el('div', { class: 'card-acts' }, send, el('button', { class: 'btn quiet sm', type: 'button', onclick: onCancel }, '取消'), msg)));
  setTimeout(() => {  // 有收件人就把光标放在正文最前面（回信时引用的原文在下面）
    const target = to || bodyFirst ? bodyIn : toIn;
    target.focus();
    if (target === bodyIn) { bodyIn.setSelectionRange(0, 0); bodyIn.scrollTop = 0; }
  }, 0);
  return form;
}

// 一封等你点发送的信。邮箱页是完整卡片、正文展开；首页（compact）嵌在「要你定」那一行里、正文先收起。
export function pendingCard(p, reload, compact = false) {
  const card = el(compact ? 'div' : 'article', { class: compact ? 'mail-pending compact' : 'mcard mail-pending outbox-airmail-card' });
  const paint = () => card.replaceChildren(...[
    compact ? el('p', { class: 'q-title' }, p.subject)
      : el('header', {},
        el('span', { class: 'pill warn' }, '等你点发送'),
        el('h3', {}, p.subject),
        el('img', { class: 'outbox-postmark companion-only', src: '/static/icon.svg', alt: '', width: 38, height: 38, loading: 'lazy', 'aria-hidden': 'true' }),
        el('img', { class: 'outbox-wax-seal companion-only', src: '/static/icon.svg', alt: '', width: 42, height: 42, loading: 'lazy', 'aria-hidden': 'true' })),
    el('p', { class: 'meta' }, `${wrote(p.created_by)}拟的，给 ${shown(p.to || [])}${(p.cc || []).length ? `，抄送 ${shown(p.cc)}` : ''}${p.created_at ? ` · ${clock(p.created_at)}` : ''}`),
    p.why ? el('p', { class: 'meta' }, `为什么发：${p.why}`) : null,
    el('details', { class: 'more', open: !compact || null }, el('summary', {}, compact ? '看正文' : '正文'), bodyText(p.body || '')),
    el('div', { class: 'card-acts' },
      el('button', { class: 'btn sm', type: 'button', onclick: async (e) => {
        e.currentTarget.disabled = true;
        try { await post(`/api/mailbox/outbox/${p.id}/send`); toast('发出去了'); reload(); } catch (err) { e.currentTarget.disabled = false; toast(err.message, 'error'); }
      } }, '发送'),
      el('button', { class: 'btn quiet sm', type: 'button', onclick: () => card.replaceChildren(composer({
        to: p.to.join(', '), cc: (p.cc || []).join(', '), subject: p.subject, body: p.body, title: '改好再发', sendLabel: '改好了，发送', bodyFirst: true,
        onSend: async (v) => { await post(`/api/mailbox/outbox/${p.id}/send`, v); toast('发出去了'); reload(); }, onCancel: paint })) }, '改一下'),
      el('button', { class: 'btn ghost sm', type: 'button', onclick: async (e) => {
        e.currentTarget.disabled = true;
        try { await post(`/api/mailbox/outbox/${p.id}/cancel`); toast('这封不发了'); reload(); } catch (err) { e.currentTarget.disabled = false; toast(err.message, 'error'); }
      } }, '不发')),
  ].filter(Boolean));
  paint();
  return card;
}

function recentList(recent, reload) {
  if (!recent.length) return null;
  return el('details', { class: 'more' }, el('summary', {}, `发件记录（${recent.length} 封）`),
    el('ul', { class: 'others' }, recent.map((r) => {
      const [label, cls] = STATUS[r.status] || [r.status, ''];
      return el('li', {},
        el('p', { class: 'text' }, r.subject, el('small', {}, ` → ${shown(r.to)}`)),
        el('p', { class: 'meta' }, el('span', { class: 'pill ' + cls }, label), el('span', {}, `${wrote(r.created_by)}写的`),
          el('span', { class: 'num' }, clock(r.sent_at || r.created_at)), r.error ? el('span', {}, r.error) : null,
          ['failed', 'unknown'].includes(r.status) ? el('button', { class: 'act-pill', type: 'button', onclick: async (e) => {
            const btn = e.currentTarget;
            if (r.status === 'unknown' && !await confirmDialog('重发这封信？', { detail: '先到 Gmail「已发送」里看过、确定没发出去再重发，不然对方会收到两封。', confirm: '重发' })) return;
            btn.disabled = true;
            try { await post(`/api/mailbox/outbox/${r.id}/send`); toast('发出去了'); reload(); } catch (err) { btn.disabled = false; toast(err.message, 'error'); }
          } }, '重发') : null,
          ['failed', 'unknown'].includes(r.status) ? el('button', { class: 'act-pill', type: 'button', onclick: async (e) => {
            e.currentTarget.disabled = true;
            try { await post(`/api/mailbox/outbox/${r.id}/cancel`); toast('收起来了'); reload(); } catch (err) { e.currentTarget.disabled = false; toast(err.message, 'error'); }
          } }, r.status === 'unknown' ? '已经发了 / 不发' : '不发') : null));
    })));
}

// 信里要你做的（所有连上的 Gmail），同一发件方的同类信并成一组
function todoList(groups, reload) {
  const total = groups.reduce((n, g) => n + g.count, 0);
  return el('details', { class: 'more mail-todo-box', open: groups.length <= 6 || null },
    el('summary', {}, `需要处理的来信 · ${groups.length} 组 / ${total} 封`),
    el('ul', { class: 'others mail-todo-grid' }, groups.map((g) => {
      const canAct = isMailTodoAgentActionable(g);
      const canDraft = canDraftMailReply(g);
      return el('li', { class: 'mail-todo-card' },
        el('div', { class: 'mail-todo-top' },
          el('span', { class: 'pill mail-domain-pill' }, g.domain || g.from),
          g.due ? el('span', { class: 'pill warn' }, `${g.due} 截止`) : null,
          el('span', { class: 'num meta', style: 'margin-left:auto' }, clock(g.received_at))),
        el('p', { class: 'text mail-todo-action' }, g.action || g.summary, g.count > 1 ? el('small', {}, `（同类 ${g.count} 封）`) : null),
        g.action && g.summary && g.action !== g.summary ? el('p', { class: 'meta mail-todo-summary' }, g.summary) : null,
        el('div', { class: 'card-acts', style: 'margin-top:8px' },
          el('a', { class: 'btn quiet sm', href: `#/mail/${encodeURIComponent(g.id)}?account=${encodeURIComponent(g.account)}` }, '看原信'),
          el('button', { class: 'btn sm', type: 'button', onclick: async (e) => {
            e.currentTarget.disabled = true;
            try { await post('/api/mail/info/done', { ids: g.ids }); toast('记成处理了'); reload(); } catch (err) { e.currentTarget.disabled = false; toast(err.message, 'error'); }
          } }, g.count > 1 ? `${g.count} 封都处理了` : '处理了'),
          canDraft ? el('button', {
            class: 'btn ghost sm',
            type: 'button',
            onclick: () => {
              try {
                sessionStorage.setItem('nijika-chat-handoff', JSON.stringify({
                  intent: { kind: 'mail_todo', id: g.id, ids: g.ids || [g.id] },
                  display: `帮我拟这封信的回信草稿：${g.action || g.summary}`,
                }));
              } catch { /* ignore */ }
              location.hash = '#/chat';
            },
          }, '拟回信草稿') : null));
    })));
}

async function readView(host, id, account) {
  const m = await api(`/api/mailbox/messages/${encodeURIComponent(id)}${account ? `?account=${encodeURIComponent(account)}` : ''}`);
  const slot = el('div');
  const links = extractMailLinks(m);
  const htmlContent = String(m.html || m.html_body || '').trim();
  let viewMode = 'text';
  const bodySlot = el('div', { class: 'mail-read-body-slot' }, bodyText(m.body || ''));
  const renderBodyMode = () => {
    bodySlot.replaceChildren(
      viewMode === 'html' && htmlContent
        ? buildSafeHtmlFrame(htmlContent)
        : bodyText(m.body || '（正文为空）'),
    );
  };
  const reply = () => slot.replaceChildren(composer({
    to: m.reply_to || m.from, subject: /^(re|回复|返信)\s*[:：]/i.test(m.subject) ? m.subject : `Re: ${m.subject}`, title: '回信',
    body: `\n\n${m.date ? new Date(m.date).toLocaleString('ja-JP', { dateStyle: 'medium', timeStyle: 'short' }) : ''} ${m.from}:\n${(m.body || '').split('\n').slice(0, 40).map((l) => `> ${l}`).join('\n')}`,
    onSend: async (v) => { await post('/api/mailbox/outbox', { ...v, reply_to: m.id, send: true }); toast('发出去了'); slot.replaceChildren(); },
    onCancel: () => slot.replaceChildren() }));
  render(host,
    el('p', {}, el('a', { class: 'linkish', href: `#/mail${m.account ? `?account=${encodeURIComponent(m.account)}` : ''}` }, '← 回收件箱')),
    el('div', { class: 'head' }, el('h1', { class: 'mail-subject' }, m.subject)),
    el('div', { class: 'panel-card' },
      el('p', { class: 'meta' }, el('b', {}, m.from_name), m.from_addr && m.from_addr !== m.from_name ? el('span', {}, m.from_addr) : null, el('span', { class: 'num' }, clock(m.date))),
      el('p', { class: 'meta' }, el('span', {}, `给 ${m.to}`), m.cc ? el('span', {}, `抄送 ${m.cc}`) : null, ...(m.labels || []).map((l) => el('span', { class: 'pill' }, l))),
      (m.attachments || []).length ? el('p', { class: 'meta' }, '附件：', m.attachments.map((a) => el('span', { class: 'pill' }, a.name))) : null,
      links.length ? el('div', { class: 'os-mail-links-bar' },
        el('div', { class: 'os-side-kicker' }, `信中链接（${links.length}）`),
        el('div', { class: 'os-mail-links-list' },
          links.map((lk) => el('a', {
            class: 'os-mail-link-pill',
            href: lk.url,
            target: '_blank',
            rel: 'noopener noreferrer',
            title: lk.url,
          }, `${lk.label} ↗`)))) : null,
      htmlContent ? el('div', { class: 'card-acts', style: 'margin:8px 0;' },
        el('button', { type: 'button', class: 'btn quiet sm', onclick: () => { viewMode = 'text'; renderBodyMode(); } }, '纯文本正文'),
        el('button', { type: 'button', class: 'btn quiet sm', onclick: () => { viewMode = 'html'; renderBodyMode(); } }, '原信版式预览')) : null,
      bodySlot,
      m.truncated ? el('p', { class: 'hint' }, '太长了，后面没显示；完整的到邮箱里看。') : null,
      el('div', { class: 'card-acts' },
        m.can_reply ? el('button', { class: 'btn sm', type: 'button', onclick: reply }, '回信') : el('span', { class: 'meta' }, `${m.account} 是只读连的，在这里回不了信`),
        m.gmail_url ? el('a', { class: 'btn quiet sm', href: m.gmail_url, target: '_blank', rel: 'noopener' }, '在 Gmail 里打开') : null)),
    slot);
}

export default async function mailboxView(host) {
  const [path, query] = location.hash.replace(/^#\/mail\/?/, '').split('?');
  const qs = new URLSearchParams(query || '');
  if (path) return readView(host, decodeURIComponent(path), qs.get('account') || '');
  const q = qs.get('q') || '';
  const acct = qs.get('account') || '';   // 看哪个邮箱；不写就是主邮箱
  const params = (extra = {}) => {
    const p = new URLSearchParams();
    for (const [k, v] of Object.entries({ account: acct, q, ...extra })) if (v) p.set(k, v);
    const s = p.toString();
    return s ? `?${s}` : '';
  };
  const reload = () => mailboxView(host);
  const [box, out, todo] = await Promise.all([api(`/api/mailbox${params()}`), api('/api/mailbox/outbox'),
    api('/api/mail/todo').catch(() => ({ groups: [] }))]);
  if (!box.account) {
    render(host, el('div', { class: 'head' }, el('h1', {}, '邮箱')),
      el('div', { class: 'panel-card' }, el('p', { class: 'hint' }, '还没连邮箱。到设置页「邮箱」里连接 Gmail，或者加 QQ、iCloud 等别的邮箱。'),
        el('div', { class: 'card-acts' }, el('a', { class: 'btn sm', href: '#/settings' }, '去设置'))));
    return;
  }
  const searchIn = el('input', { type: 'search', value: q, placeholder: box.kind === 'imap' ? '搜信：直接写要找的词' : '搜信：from:老师 subject:中間発表 newer_than:7d is:unread', 'aria-label': '搜索邮件' });
  const slot = el('div');
  const list = el('ul', { class: 'mail-list' });
  const addRows = (msgs) => list.append(...msgs.map((m) => el('li', { class: m.unread ? 'unread' : null },
    el('a', { href: `#/mail/${encodeURIComponent(m.id)}?account=${encodeURIComponent(box.account)}` },
      el('span', { class: 'mail-from' }, m.from_name || m.from_addr),
      el('span', { class: 'mail-subj' }, m.subject, el('small', { class: 'mail-snip' }, ` ${m.snippet}`)),
      el('small', { class: 'mail-date num' }, clock(m.date))))));
  addRows(box.messages);
  let next = box.next_page;
  const moreBtn = el('button', { class: 'btn quiet sm', type: 'button', hidden: !next, onclick: async () => {
    moreBtn.disabled = true;
    try {
      const j = await api(`/api/mailbox${params({ page: next })}`);
      addRows(j.messages); next = j.next_page; moreBtn.hidden = !next;
    } catch (err) { toast(err.message, 'error'); } finally { moreBtn.disabled = false; }
  } }, '再看 25 封');
  const write = () => slot.replaceChildren(composer({
    onSend: async (v) => { await post('/api/mailbox/outbox', { ...v, account: box.account, send: true }); toast('发出去了'); slot.replaceChildren(); reload(); },
    onCancel: () => slot.replaceChildren() }));
  render(host,
    el('div', { class: 'panel-card nijika-companion-banner mail-banner' },
      el('div', { class: 'companion-scene-art companion-only', 'aria-hidden': 'true' },
        el('img', { src: '/static/icon.svg', alt: '', loading: 'lazy' })),
      el('div', { class: 'companion-main' },
        el('div', { class: 'nijika-ribbon-tag companion-only' }, '📮 街角露天咖啡座 · 邮件整理与火漆拟稿台'),
        el('div', { class: 'head', style: 'margin:0' },
          el('h1', {}, '信箱'),
          el('span', { class: 'meta' }, box.account),
          box.can_send ? el('button', { class: 'btn sm act', type: 'button', onclick: write }, '✎ 写信') : null),
        el('p', { class: 'q-sub companion-only', style: 'margin-top:4px' }, '重要信件自动提炼截止日与待办动作；拟好的草稿经你确认后才会加盖火漆寄出 ♪')),
      el('img', { class: 'companion-chibi-sub companion-only', src: '/static/icon.svg', alt: '', width: 74, height: 74, loading: 'lazy' }),
      el('img', { class: 'companion-sprite', src: '/static/icon.svg', alt: '', width: 136, height: 152, loading: 'lazy' })),
    (box.accounts || []).length > 1 ? el('p', { class: 'card-acts', role: 'group', 'aria-label': '切换邮箱' },
      box.accounts.map((a) => el('a', { class: 'btn sm' + (a.email === box.account ? '' : ' quiet'), href: `#/mail?account=${encodeURIComponent(a.email)}` }, a.email))) : null,
    box.needs_reauth ? el('p', { class: 'error' }, 'Gmail 的授权失效了，到设置页「邮箱」里重新连接一次。', el('a', { href: '#/settings' }, ' 去设置')) : null,
    // 读不到 ≠ 没搜到：接口 200 + error + 空列表时只写失败，不并排再写「没搜到」
    box.error && !box.needs_reauth ? el('p', { class: 'error' }, q ? `信搜不到：${box.error}` : box.error) : null,
    box.kind !== 'imap' && !box.can_send && !box.needs_reauth ? el('p', { class: 'hint' }, '这个 Gmail 是只读连的，发不了信。到设置页点「重新连接」，同意页里勾上「代你发送邮件」。') : null,
    slot,
    out.pending.length ? [section('等你点发送', out.pending.length), el('p', { class: 'meta sec-rule' }, 'agent 和管家拟的信，你看过点「发送」才会发出去。'),
      el('div', { class: 'mgrid one' }, out.pending.map((p) => pendingCard(p, reload)))] : null,
    todo.groups.length && !q ? todoList(todo.groups, reload) : null,
    section(q ? `搜「${q}」` : '收件箱', box.estimate != null && q ? box.estimate : null,
      el('form', { class: 'mail-search act', onsubmit: (e) => { e.preventDefault(); location.hash = `#/mail${params({ q: searchIn.value.trim() })}`; } },
        searchIn)),
    box.messages.length ? list : (box.error || box.needs_reauth ? null : el('div', { class: 'panel-card' }, el('p', { class: 'hint' }, q ? `没搜到和「${q}」有关的信。` : '收件箱是空的。'))),
    el('div', { class: 'card-acts' }, moreBtn),
    recentList(out.recent, reload));
}
