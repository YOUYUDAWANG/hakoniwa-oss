// ★ Hakoniwa OS 独立「邮件」窗口与诚实来信卡片（第 4 块）
// 职责：独立 mail 窗口（与「人」彻底拆开）、零票根装饰、诚实来信边界（human_only / 默认无代办动作绝不渲染代办按钮）、
// 原信抽屉顶部原始可点击链接区（links）+ 解密正文 + 沙箱安全 HTML 预览。
import { el, api, clock, cleanPreview } from '../lib.js';
import { skin } from './os-skin.js';
import { createHoldSealButton } from './os-motion.js';
import { bodyText } from './mailbox.js';
import {
  post, osDrawer, pill, act, nijikaBtn, toastOS, when, emptyState, errorLine,
} from './os-brain.js';
import {
  WIN_ICO, byWho, shownAddr, put, hasTyping, emitFocusContext,
  isMailTodoAgentActionable, canDraftMailReply, appInsightBanner,
} from './os-app-shared.js';

const URL_FALLBACK_RE = /https?:\/\/[^\s<>"')\]）】]+/gi;

export function extractMailLinks(m) {
  const out = [];
  const seen = new Set();
  const pushLink = (rawUrl, rawLabel = '') => {
    const url = String(rawUrl || '').trim().replace(/[.,;:!?。，；！）\]]+$/, '');
    if (!/^https?:\/\//i.test(url) || seen.has(url)) return;
    if (/unsubscribe|退订|配信停止|tracking\/pixel|\.gif(\?|$)|\.png(\?|$)/i.test(url + ' ' + rawLabel)) return;
    seen.add(url);
    let host = '';
    try { host = new URL(url).hostname.replace(/^www\./, ''); } catch { host = '外部链接'; }
    const label = String(rawLabel || '').trim() || host;
    out.push({ label: label.slice(0, 28), host, url });
  };

  if (Array.isArray(m?.links)) {
    for (const item of m.links) {
      if (typeof item === 'string') pushLink(item);
      else if (item && typeof item === 'object') pushLink(item.url || item.href, item.label || item.text || item.title);
    }
  }
  if (!out.length && m?.body) {
    const matches = String(m.body).match(URL_FALLBACK_RE) || [];
    for (const u of matches.slice(0, 6)) pushLink(u);
  }
  return out.slice(0, 6);
}

export function buildSafeHtmlFrame(rawHtml) {
  const doc = `<!doctype html><html><head><meta charset="utf-8"><base target="_blank"><style>
    html,body{margin:0;padding:12px 14px;font-family:-apple-system,BlinkMacSystemFont,"Hiragino Sans","PingFang SC",sans-serif;font-size:13.5px;line-height:1.6;color:#1c1917;background:#faf8f5;word-break:break-word;}
    img{max-width:100%;height:auto;border-radius:8px;}
    a{color:#b45309;text-decoration:underline;}
    table{max-width:100%!important;}
    pre,code{white-space:pre-wrap;word-break:break-all;}
  </style></head><body>${String(rawHtml || '')}</body></html>`;
  return el('iframe', {
    class: 'os-mail-safe-html-frame',
    sandbox: 'allow-popups allow-popups-to-escape-sandbox',
    referrerpolicy: 'no-referrer',
    title: '原信安全排版预览',
    srcdoc: doc,
  });
}

export function composer({ to = '', cc = '', subject = '', body = '', sendLabel = '发送', bodyFirst = false, onSend, onDraft = null, onCancel, senders = [], sender = '' }) {
  const toIn = el('input', { class: 'os-clean-input', type: 'text', value: to, placeholder: '收件人，多个用逗号隔开', autocomplete: 'off' });
  const ccIn = el('input', { class: 'os-clean-input', type: 'text', value: cc, placeholder: '抄送（可选）', autocomplete: 'off' });
  const subIn = el('input', { class: 'os-clean-input', type: 'text', value: subject, placeholder: '主题', autocomplete: 'off' });
  const bodyIn = el('textarea', { class: 'os-clean-input', rows: 8, placeholder: '正文' });
  bodyIn.value = body;
  const msg = el('span', { class: 'os-muted-count' });
  // 发件邮箱：能发信的邮箱不止一个时让你选。回信不传 senders：从收到那封信的邮箱发。
  const fromSel = senders.length > 1
    ? el('select', { class: 'os-clean-input', 'aria-label': '发件邮箱' }, senders.map((a) => el('option', { value: a.email }, `${a.email}（${a.label}）`)))
    : null;
  if (fromSel && senders.some((a) => a.email === sender)) fromSel.value = sender;
  const vals = () => ({ to: toIn.value, cc: ccIn.value, subject: subIn.value, body: bodyIn.value,
    ...(senders.length ? { account: fromSel ? fromSel.value : senders[0].email } : {}) });
  const run = async (fn, b) => {
    if (!toIn.value.trim()) { toIn.focus(); msg.textContent = '先填收件人'; return; }
    b.disabled = true; msg.textContent = '处理中…';
    try { await fn(vals()); msg.textContent = ''; } catch (err) { msg.textContent = err.message; b.disabled = false; }
  };
  const sendBtn = el('button', { type: 'button', class: 'os-ghost-pill is-primary', onclick: (e) => run(onSend, e.currentTarget) }, sendLabel);
  const draftBtn = onDraft ? el('button', { type: 'button', class: 'os-ghost-pill', onclick: (e) => run(onDraft, e.currentTarget) }, '先存草稿') : null;
  setTimeout(() => { const t = to || bodyFirst ? bodyIn : toIn; t.focus(); if (t === bodyIn) bodyIn.setSelectionRange(0, 0); }, 30);
  return el('div', { class: 'os-mini-form os-composer' },
    fromSel ? el('label', { class: 'os-mini-field is-wide' }, el('span', {}, '发件邮箱'), fromSel) : null,
    el('label', { class: 'os-mini-field is-wide' }, el('span', {}, '收件人'), toIn),
    el('label', { class: 'os-mini-field is-wide' }, el('span', {}, '抄送'), ccIn),
    el('label', { class: 'os-mini-field is-wide' }, el('span', {}, '主题'), subIn),
    el('label', { class: 'os-mini-field is-wide' }, el('span', {}, '正文'), bodyIn),
    el('div', { class: 'os-mini-acts' }, sendBtn, draftBtn, el('button', { type: 'button', class: 'os-ghost-pill', onclick: onCancel }, '取消'), msg));
}

// 等你点「发送」的航空信草稿：红蓝斜纹信封边 + 火漆封印按钮
export function draftCard(p, { hub, wm, winId = 'mail' }) {
  const card = el('article', { class: 'os-draft-card', 'data-obj': 'draft' });
  const refresh = () => hub.refresh(['outbox', 'today']);
  const send = async (payload) => {
    await post(`/api/mailbox/outbox/${p.id}/send`, payload || {});
    card.classList.add('is-resolved');
    put(card, el('p', { class: 'os-muted-count' }, `「${p.subject}」已盖火漆寄出 ✉️`));
    wm.celebrateOnWindow(winId, skin.line('celebrate.mail'));
    setTimeout(refresh, 700);
  };
  const paint = () => {
    const sealSendBtn = createHoldSealButton('发送', () => send());
    put(card,
      el('div', { class: 'os-airmail-trim', 'aria-hidden': 'true' }),
      el('div', { class: 'os-decide-head' },
        pill('等你点发送'),
        el('strong', {}, p.subject || '（无主题）'),
        el('span', { class: 'os-postmark-seal', 'aria-hidden': 'true' }, 'AIR MAIL')),
      el('p', { class: 'os-muted-count' }, `${byWho(p.created_by)}拟的 · ${p.account ? `从 ${p.account} 发` : ''}给 ${shownAddr(p.to)}${(p.cc || []).length ? `，抄送 ${shownAddr(p.cc)}` : ''}${p.created_at ? ` · ${clock(p.created_at)}` : ''}`),
      p.why ? el('p', { class: 'os-decide-why' }, `为什么发：${cleanPreview(p.why)}`) : null,
      el('details', { class: 'os-fold' }, el('summary', {}, '看正文'), bodyText(p.body || '')),
      el('div', { class: 'os-card-acts' },
        sealSendBtn,
        el('button', { type: 'button', class: 'os-ghost-pill', onclick: () => edit() }, '改一下'),
        act('不发', async () => {
          await post(`/api/mailbox/outbox/${p.id}/cancel`);
          card.classList.add('is-resolved');
          put(card, el('p', { class: 'os-muted-count' }, '这封不发了'));
          setTimeout(refresh, 600);
        })));
  };
  const edit = () => put(card,
    el('div', { class: 'os-airmail-trim', 'aria-hidden': 'true' }),
    el('div', { class: 'os-decide-head' }, pill('改好再发'), el('strong', {}, p.subject || '（无主题）')),
    composer({
      to: (p.to || []).join(', '),
      cc: (p.cc || []).join(', '),
      subject: p.subject,
      body: p.body,
      sendLabel: '改好了，发送',
      bodyFirst: true,
      onSend: (v) => send(v),
      onCancel: paint,
    }));
  paint();
  return card;
}

// 诚实来信提醒卡：human_only 或无把握代办时只干净展示截止日、说明、「看原信」与「处理了」
export function mailTodoCard(g, { hub, bridge, nav, wm, winId = 'mail' }) {
  const card = el('article', { class: 'os-item-card os-mailtodo-card', 'data-obj': 'mail' });
  const due = g.in_days != null ? when(g.in_days) : (g.due_date || '');
  const canAct = isMailTodoAgentActionable(g);
  const urgencyLabel = g.urgency === 'high' || g.important || (g.in_days != null && g.in_days <= 1) ? '紧急' : '';
  const summaryLine = cleanPreview(g.summary || g.action || g.subject || '来信提醒');

  const markDone = async () => {
    await post('/api/mail/info/done', { ids: g.ids || [g.id] });
    card.classList.add('is-resolved');
    put(card, el('p', { class: 'os-muted-count' }, '已记为处理了'));
    wm.celebrateOnWindow(winId, skin.line('celebrate.todo'));
    setTimeout(() => hub.refresh(['mailTodo', 'today']), 420);
  };

  put(
    card,
    el('div', { class: 'os-mailtodo-main' },
      el('div', { class: 'os-item-top' },
        g.domain ? pill(g.domain) : null,
        urgencyLabel ? pill(urgencyLabel, 'is-hot') : null,
        el('strong', {}, cleanPreview(g.action || g.subject || summaryLine)),
        due ? pill(due, g.in_days != null && g.in_days <= 1 ? 'is-hot' : 'is-due') : null,
        (g.count || 1) > 1 ? el('span', { class: 'num os-muted-count' }, `${g.count} 封`) : null),
      g.action && g.summary && cleanPreview(g.action) !== cleanPreview(g.summary)
        ? el('p', { class: 'os-item-sub' }, summaryLine)
        : null,
      el('div', { class: 'os-card-acts' },
        el('button', {
          type: 'button',
          class: 'os-ghost-pill',
          onclick: () => nav.openMessage((g.ids || [g.id])[0], g.account),
        }, '看原信'),
        act('处理了', markDone),
        canDraftMailReply(g) && bridge
          ? nijikaBtn('拟回信草稿', () => bridge.runIntent({ kind: 'mail_todo', id: g.id, ids: g.ids || [g.id] }, { display: `帮我拟这封信的回信草稿：${cleanPreview(g.subject || g.action || g.summary)}` }))
          : null)),
  );
  return card;
}

export function buildMailApp({ wm, hub, bridge, nav }) {
  const ctx = { hub, bridge, wm, nav, winId: 'mail' };
  const main = el('div', { class: 'os-contacts-content' });
  const root = el('div', { class: 'os-contacts-root' }, main);
  const drawer = osDrawer(root, main, {
    onClose: () => {
      emitFocusContext({
        app: 'mail',
        app_id: 'mail',
        app_label: '邮件',
        kind: 'mail_overview',
        id: null,
        title: '邮件',
      });
    },
  });

  // 连着不止一个邮箱时可以切换着看（Gmail、QQ、iCloud……）。主邮箱的收件箱在 hub 里，别的邮箱现取。
  let altBox = null;
  const boxNow = () => altBox || hub.get('mailbox');
  const pick = async (email) => {
    const mainBox = hub.get('mailbox');
    if (!mainBox || email === mainBox.account) { altBox = null; render(); return; }
    try { altBox = await api(`/api/mailbox?account=${encodeURIComponent(email)}`); }
    catch (err) { altBox = { ...mainBox, account: email, kind: 'imap', can_send: false, messages: [], error: err.message }; }
    render();
  };

  // 回信：从收到这封信的邮箱发（服务端按 reply_to 认），原文引在下面
  const reply = (m, id, account) => {
    const quoted = `\n\n${m.date ? new Date(m.date).toLocaleString('ja-JP', { dateStyle: 'medium', timeStyle: 'short' }) : ''} ${m.from || ''}:\n${(m.body || '').split('\n').slice(0, 40).map((l) => `> ${l}`).join('\n')}`;
    drawer.show('回信', composer({
      to: m.reply_to || m.from || '',
      subject: /^(re|回复|返信)\s*[:：]/i.test(m.subject || '') ? m.subject : `Re: ${m.subject || ''}`,
      body: quoted,
      onSend: async (v) => {
        await post('/api/mailbox/outbox', { ...v, reply_to: m.id, send: true });
        wm.celebrateOnWindow('mail', skin.line('celebrate.mail'));
        drawer.close();
        hub.refresh(['outbox']);
      },
      onDraft: async (v) => {
        await post('/api/mailbox/outbox', { ...v, reply_to: m.id, send: false });
        toastOS('已存进待发草稿，随时可检查寄出');
        drawer.close();
        hub.refresh(['outbox', 'today']);
      },
      onCancel: () => openMessage(id, account),
    }), { back: '回到邮件', kicker: m.account ? `从 ${m.account} 回信` : '回信' });
  };

  const openMessage = async (id, account) => {
    const body = el('div', { class: 'os-card-list' }, el('p', { class: 'os-muted-count' }, '正在读取并解密原信…'));
    drawer.show('原信', body, { back: '回到邮件', kicker: '原信全文' });
    const todo = ((hub.get('mailTodo') || {}).groups || []).find((g) => (g.ids || [g.id]).includes(id));
    const canAct = todo ? isMailTodoAgentActionable(todo) : false;
    try {
      const m = await api(`/api/mailbox/messages/${encodeURIComponent(id)}${account ? `?account=${encodeURIComponent(account)}` : ''}`);
      emitFocusContext({
        app: 'mail',
        app_id: 'mail',
        app_label: '邮件',
        kind: 'mail',
        collection: 'mail',
        id,
        title: m.subject || '来信',
        subtitle: [m.from_name || m.from, clock(m.date)].filter(Boolean).join(' · '),
        summary: cleanPreview(todo?.summary || m.snippet || ''),
        can_agent_act: canAct,
        action_kind: todo?.action_kind || (canAct ? 'reply_draft' : 'human_only'),
      });

      const links = extractMailLinks(m);
      const linksBox = links.length
        ? el('section', { class: 'os-mail-links-bar', 'aria-label': '原信快捷链接' },
            el('div', { class: 'os-mail-links-kicker' }, '原信直达链接'),
            el('div', { class: 'os-mail-links-pills' },
              ...links.map((lk) => el('a', {
                class: 'os-mail-link-pill',
                href: lk.url,
                target: '_blank',
                rel: 'noopener noreferrer',
                title: lk.url,
              },
              el('span', { class: 'os-mail-link-label' }, lk.label),
              el('span', { class: 'os-mail-link-arrow', 'aria-hidden': 'true' }, '↗')))))
        : null;

      const plainBodyEl = el('div', { class: 'os-mail-detail-body' }, bodyText(m.body || ''));
      const hasHtml = Boolean(String(m.html || '').trim());
      const htmlWrapEl = hasHtml ? el('div', { class: 'os-mail-html-wrap', hidden: true }) : null;
      let htmlMounted = false;

      const viewToggle = hasHtml ? (() => {
        const plainBtn = el('button', { type: 'button', class: 'os-ghost-pill is-active' }, '纯文本');
        const htmlBtn = el('button', { type: 'button', class: 'os-ghost-pill' }, '原版排版');
        plainBtn.onclick = () => {
          plainBtn.classList.add('is-active');
          htmlBtn.classList.remove('is-active');
          plainBodyEl.hidden = false;
          htmlWrapEl.hidden = true;
        };
        htmlBtn.onclick = () => {
          htmlBtn.classList.add('is-active');
          plainBtn.classList.remove('is-active');
          if (!htmlMounted) {
            htmlWrapEl.append(buildSafeHtmlFrame(m.html));
            htmlMounted = true;
          }
          plainBodyEl.hidden = true;
          htmlWrapEl.hidden = false;
        };
        return el('div', { class: 'os-inline-add-bar os-mail-format-switch' }, plainBtn, htmlBtn);
      })() : null;

      put(
        body,
        linksBox,
        el('h4', { class: 'os-mail-detail-title' }, m.subject || '（无主题）'),
        el('div', { class: 'os-mail-detail-meta num' }, [m.from_name || m.from, m.from_addr && m.from_addr !== m.from_name ? m.from_addr : null, clock(m.date)].filter(Boolean).join(' · ')),
        el('div', { class: 'os-mail-detail-meta' }, `给 ${m.to || ''}${m.cc ? `，抄送 ${m.cc}` : ''}`),
        (m.attachments || []).length ? el('div', { class: 'os-inline-add-bar' }, '附件：', ...m.attachments.map((a) => pill(a.name))) : null,
        viewToggle,
        plainBodyEl,
        htmlWrapEl,
        m.truncated ? el('p', { class: 'os-muted-count' }, '篇幅较长，已展示前段正文；完整内容可点下方在邮箱中查看。') : null,
        el('div', { class: 'os-card-acts' },
          todo ? act('标记处理了', async () => {
            await post('/api/mail/info/done', { ids: todo.ids || [todo.id] });
            wm.celebrateOnWindow('mail', skin.line('celebrate.todo'));
            drawer.close();
            hub.refresh(['mailTodo', 'today']);
          }) : null,
          canDraftMailReply(todo || {}) && todo && bridge
            ? nijikaBtn('拟回信草稿', () => bridge.runIntent({ kind: 'mail_todo', id: todo.id, ids: todo.ids || [todo.id] }, { display: `帮我拟这封信的回信草稿：${cleanPreview(m.subject || todo.summary)}` }))
            : null,
          m.can_reply ? el('button', { type: 'button', class: 'os-ghost-pill', onclick: () => reply(m, id, account) }, '回信') : null,
          m.gmail_url ? el('a', { class: 'os-ghost-pill', href: m.gmail_url, target: '_blank', rel: 'noopener noreferrer' }, '在 Gmail 里打开 ↗') : null),
      );
    } catch (err) {
      put(
        body,
        errorLine(err.message),
        todo ? el('div', { class: 'os-card-list' },
          el('p', { class: 'os-item-sub' }, `${skin.name()}此前记下的摘要：${cleanPreview(todo.summary)}`),
          el('div', { class: 'os-card-acts' },
            act('标记处理了', async () => {
              await post('/api/mail/info/done', { ids: todo.ids || [todo.id] });
              drawer.close();
              hub.refresh(['mailTodo', 'today']);
            }))) : null,
      );
    }
  };

  const write = () => {
    const box = boxNow();
    const senders = (box?.accounts || []).filter((a) => a.can_send);
    drawer.show('写信', box && !senders.length
      ? el('div', { class: 'os-card-list' }, errorLine('连着的邮箱都是只读的，发不了信；请去设置页重新授权发信权限。'))
      : composer({
          senders,
          sender: box?.can_send ? box.account : '',
          onSend: async (v) => {
            await post('/api/mailbox/outbox', { ...v, send: true });
            wm.celebrateOnWindow('mail', skin.line('celebrate.mail'));
            drawer.close();
            hub.refresh(['outbox']);
          },
          onDraft: async (v) => {
            await post('/api/mailbox/outbox', { ...v, send: false });
            toastOS('已存进待发草稿，随时可检查寄出');
            drawer.close();
            hub.refresh(['outbox', 'today']);
          },
          onCancel: () => drawer.close(),
        }), { back: '回到邮件', kicker: '新邮件' });
  };

  const sync = async () => {
    await post('/api/mail/sync');
    toastOS(`开始收信了，${skin.name()}会顺手筛出要紧的信`);
    setTimeout(() => { hub.refresh(['mailTodo', 'mailInfo', 'outbox', 'today']); if (altBox) pick(altBox.account); }, 4000);
  };

  const render = () => {
    if (hasTyping(root)) return;
    const out = hub.get('outbox') || {};
    const groups = (hub.get('mailTodo') || {}).groups || [];
    const info = ((hub.get('mailInfo') || {}).items || []).filter((x) => !x.action).slice(0, 6);
    const box = boxNow();
    const many = (box?.accounts || []).length > 1;
    const msgs = (box?.messages || []).slice(0, 10);

    put(
      main,
      appInsightBanner('mail'),
      errorLine(hub.error('outbox') || hub.error('mailTodo')),
      box && !box.account ? el('p', { class: 'os-err-line' }, '还没连邮箱：去设置页「邮箱」连接后即可同步。') : null,
      box?.needs_reauth ? el('p', { class: 'os-err-line' }, '邮箱授权已过期，请去设置页重新连接一次。') : null,
      (out.pending || []).length ? [
        el('div', { class: 'os-pane-head' }, el('strong', {}, '等你点发送'), el('span', { class: 'num os-muted-count' }, String(out.pending.length))),
        el('div', { class: 'os-card-list' }, out.pending.map((p) => draftCard(p, ctx))),
      ] : null,
      el('div', { class: 'os-pane-head' }, el('strong', {}, '要你处理的来信'), el('span', { class: 'num os-muted-count' }, String(groups.length))),
      groups.length
        ? el('div', { class: 'os-card-list' }, groups.map((g) => mailTodoCard(g, ctx)))
        : hub.get('mailTodo')
          ? emptyState('目前没有积压的要紧来信', { sub: '需要你留意的账单、通知和回信都会清晰列在这里', img: skin.asset('empty.mail') })
          : el('p', { class: 'os-muted-count' }, '正在读信…'),
      info.length ? el('details', { class: 'os-fold' },
        el('summary', {}, `近期通知摘要（${info.length}）`),
        el('div', { class: 'os-card-list' }, info.map((x) => el('button', {
          type: 'button',
          class: 'os-mail-card',
          onclick: () => openMessage(x.id, x.account),
        },
        el('div', { class: 'os-mail-card-top' },
          el('span', { class: 'os-soft-pill' }, x.domain || x.kind || '来信'),
          x.important ? pill('要紧', 'is-hot') : null,
          el('span', { class: 'num os-muted-count', style: 'margin-left:auto' }, clock(x.received_at))),
        el('p', { class: 'os-mail-snip' }, cleanPreview(x.summary)))))) : null,
      many ? el('div', { class: 'os-inline-add-bar', role: 'group', 'aria-label': '切换邮箱' },
        box.accounts.map((a) => el('button', {
          type: 'button',
          class: 'os-ghost-pill' + (a.email === box.account ? ' is-active' : ''),
          title: `${a.label}${a.can_send ? '' : '（只读）'}`,
          onclick: () => pick(a.email),
        }, a.email))) : null,
      box?.account ? el('details', { class: 'os-fold', open: !groups.length || Boolean(altBox) },
        el('summary', {}, box.error ? '收件箱（暂不可读）' : `${many ? `${box.account} · ` : ''}收件箱原信（${msgs.length}）`),
        box.error
          ? errorLine(box.error)
          : el('div', { class: 'os-card-list' }, msgs.map((m) => el('button', {
              type: 'button',
              class: 'os-mail-card' + (m.unread ? ' is-unread' : ''),
              onclick: () => openMessage(m.id, box.account),
            },
            el('div', { class: 'os-mail-card-top' },
              el('strong', { class: 'os-mail-subj' }, m.subject || '（无主题）'),
              el('span', { class: 'num os-muted-count', style: 'margin-left:auto' }, clock(m.date))),
            el('p', { class: 'os-mail-snip' }, `${m.from_name || m.from_addr || ''} · ${m.snippet || ''}`))))) : null,
    );
  };

  const headerBtns = el('div', { class: 'os-titlebar-btn-row' },
    el('button', {
      type: 'button',
      class: 'os-titlebar-icon-btn',
      title: '同步收信',
      onclick: (e) => {
        const b = e.currentTarget;
        b.disabled = true;
        sync().catch((err) => toastOS(err.message, true)).finally(() => { b.disabled = false; });
      },
    }, '↻'),
    el('button', { type: 'button', class: 'os-titlebar-icon-btn', title: '写信', onclick: () => write() }, '+'),
    el('button', { type: 'button', class: 'os-titlebar-icon-btn', title: '完整邮件后台', onclick: () => nav.go('#/mail') }, '⤢'),
    el('button', { type: 'button', class: 'os-titlebar-icon-btn', title: '关闭窗口 (⌘W)', onclick: () => wm.close('mail') }, '✕'));

  const winNode = wm.createWindow({
    id: 'mail',
    title: '邮件',
    iconSvg: WIN_ICO.mail,
    posClass: 'pos-studio-left',
    minWidth: 340,
    minHeight: 300,
    headerExtra: headerBtns,
    bodyNode: root,
    onOpen: () => ensure(),
  });

  const ensure = () => {
    hub.need(['outbox', 'mailTodo', 'mailInfo']).then(render);
    hub.load('mailbox').then(render);
  };
  hub.on(['outbox', 'mailTodo', 'mailInfo', 'mailbox'], render);
  render();

  return {
    winNode,
    ensure,
    openMail: () => { drawer.close(); wm.open('mail'); ensure(); },
    openMessage: (id, account) => { wm.open('mail'); ensure(); openMessage(id, account); },
  };
}
