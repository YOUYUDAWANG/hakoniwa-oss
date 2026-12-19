// 定事卡：虹夏带着结果请你定一件事（2026-11-10，设计稿 docs/plans/say-things-20261110.md）。
// butler_items 里等你定的事只有这一种画法：她窗口的「等你定」、经典页、今天里的提醒都用它。
// 从上到下：来源和缓急 → 一句结论 → 她做了什么 → 可展开的逐条依据 → 最多三个写明结果的选项 → 下面一行别的动作。
// 服务器确认之后才改界面：点了先等结果，成了收成一行「已定」（能撤销的带撤销），失败时卡片原样留着并说明原因。
// 样式在 static/ui/components.css 的 .say*（只用 tokens.css 的变量）。
import { el, api, cleanPreview, showInviteCode } from '../lib.js';
import { actionText } from './chat-core.js';

const post = (path, body) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
// Element.append 会把 null 写成字面的「null」，先滤掉
const add = (node, ...kids) => { node.append(...kids.flat(Infinity).filter((k) => k != null && k !== false)); return node; };
export const MUTE_REASON = '这类别再问';   // 和 brain/items.py 的 MUTE_REASON 一致
export const SHOWN = 3;                     // 「等你定」一次摆开几张，其余收成「还有 N 件不急的」

const SOURCE_BY_KEY = [['reach:', '想找你聊聊'], ['brought:', '她带给你的'], ['renew:', '订阅续费'], ['charge-big:', '大额扣费'], ['mail-todo:', '来信'], ['hands_on:', '要你亲手做'], ['commit:rec:', '录音里的约定'], ['commit:mail:', '来信里的约定'], ['commit:', '约定提炼']];
const SOURCE_BY_KIND = { 叩问: '想请你拿主意', 派活: '要交给别人办的', 结案: '待办收尾', 回填: '补记录时发现的', 整理: '整理时发现的', 联系: '联系人', 目标: '目标', 提醒: '提醒', 待办: '待办', 记录: '记录' };
const OUTCOME = { done: '做完了', drop: '不再做', rewrite: '改写剩下的' };

const isQuestion = (i) => i.action?.type === 'inquire';
const isBatch = (i) => ['close_nexts', 'write_facts'].includes(i.action?.type);
const md = (iso) => { const s = String(iso || ''); return s.length >= 10 ? `${Number(s.slice(5, 7))} 月 ${Number(s.slice(8, 10))} 日` : s; };
const dayDiff = (iso) => { const d = new Date(`${String(iso).slice(0, 10)}T00:00:00`); const t = new Date(); t.setHours(0, 0, 0, 0); return Math.round((d - t) / 864e5); };

function sourceText(i) {
  const key = String(i.key || '');
  for (const [prefix, text] of SOURCE_BY_KEY) if (key.startsWith(prefix)) return text;
  return SOURCE_BY_KIND[i.kind] || '';
}

// 期限：有期限的用发带红粗体，没有的写「不急」
function urgency(i) {
  if (!i.due) return el('span', {}, '不急');
  const n = dayDiff(i.due);
  const text = n < 0 ? `已经过了 ${-n} 天` : n === 0 ? '今天要定' : n === 1 ? '明天前要定' : `${md(i.due)}前要定`;
  return el('b', {}, text);
}

function thoughtAt(i) {
  if (!i.created_at) return null;
  const d = new Date(i.created_at);
  if (Number.isNaN(d.getTime())) return null;
  const hm = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
  return el('span', { class: 'num' }, dayDiff(i.created_at) === 0 ? `她 ${hm} 想过` : `她 ${d.getMonth() + 1} 月 ${d.getDate()} 日想过`);
}

// 「我查过了：……」前半句加粗；没有冒号的补一个「我做了什么」
function didLine(did) {
  const s = cleanPreview(did);
  const cut = s.search(/[：:]/);
  if (cut > 0 && cut <= 8) return el('p', { class: 'say-did' }, el('b', {}, s.slice(0, cut + 1)), s.slice(cut + 1));
  return el('p', { class: 'say-did' }, el('b', {}, '我做了什么：'), s);
}

function batchList(a) {
  const rows = a.type === 'write_facts'
    ? (a.facts || []).map((f) => ({ value: f.n, head: `${f.project} · ${f.category}`, text: f.text }))
    : (a.items || []).map((it) => ({ value: it.id, head: OUTCOME[it.outcome] || it.outcome, text: it.text }));
  return el('ul', { class: 'say-batch' }, rows.map((r) => el('li', {},
    el('label', {}, el('input', { type: 'checkbox', value: String(r.value), checked: true }), el('b', {}, r.head)),
    el('p', {}, r.text))));
}

// 依据：一条一条的。新卡片的 evidence、点了会做什么、旧卡片的那一段文字，都收在这一个折叠里。
// foldTitle：别处嵌这张卡时（新空间台面主卡片，2026-11-15）把「她做了什么」也收进来，折叠换成那边的叫法
function evidenceFold(i, openIds, foldTitle = '') {
  const rows = [];
  if (i.why && i.did && !foldTitle) rows.push(['为什么提', cleanPreview(i.why)]);
  for (const e of i.evidence || []) rows.push([e.label, e.text]);
  const what = isBatch(i) ? '' : actionText(i.action);
  // 每个回答各自写了「选了之后」（2026-11-15）：按钮下面已经说了，不再要那一句笼统的「你回了以后」（常被写成背景）
  const perOption = (i.options || []).some((o) => o && (o.then || o.url));
  if (what && !(isQuestion(i) && perOption)) rows.push([isQuestion(i) ? '你回了以后' : '点了会做', what.replace(/^回答后：/, '')]);
  const did = foldTitle && i.did ? didLine(i.did) : null;
  if (!rows.length && !i.detail && !did) return null;
  const n = (i.evidence || []).length;
  const fold = el('details', { class: 'ui-disclosure say-fold', open: openIds?.has(i.id) || undefined },
    el('summary', {}, foldTitle || (String(i.key || '').startsWith('brought:') ? '看她带来的全文' : n ? `依据（${n} 条）` : '依据')),
    el('div', { class: 'say-evidence' },
      did,
      rows.length ? el('dl', {}, rows.flatMap(([k, v]) => [el('dt', {}, k), el('dd', {}, v)])) : null,
      i.detail ? el('p', { class: 'say-detail' }, i.detail) : null));
  if (openIds) fold.addEventListener('toggle', () => { if (fold.open) openIds.add(i.id); else openIds.delete(i.id); });
  return fold;
}

export function isOwnPage(url) {
  try { const u = new URL(url, location.href); return u.origin === location.origin && u.hash.startsWith('#/'); } catch { return false; }
}
function isOwnConnectPath(url) {
  try { const u = new URL(url, location.href); return u.origin === location.origin && u.pathname.startsWith('/api/connect/'); } catch { return false; }
}
// 要他自己去别家网站或箱庭设置动手的直达链接：区分站内设置、OAuth 授权与外部网站
export function goLabel(url) {
  if (isOwnConnectPath(url)) return '前往授权 ↗';
  if (isOwnPage(url)) {
    try {
      const h = new URL(url, location.href).hash;
      if (h.startsWith('#/settings')) return '去箱庭设置 ›';
      if (h.startsWith('#/space/workshop') || h.startsWith('#/space/t3')) return '去工坊看原会话 ›';
    } catch { /* ignore */ }
    return '去对应页面 ›';
  }
  try { return `打开 ${new URL(url).hostname.replace(/^www\./, '')} ↗`; } catch { return '打开网页 ↗'; }
}
const goLink = (url) => (isOwnPage(url)
  ? el('a', {
      class: 'say-go',
      href: new URL(url, location.href).hash,
      onclick: (e) => { try { e.currentTarget.closest('dialog')?.close(); } catch { /* ignore */ } },
    }, goLabel(url))
  : el('a', { class: 'say-go', href: url, target: '_blank', rel: 'noopener noreferrer' }, goLabel(url)));

/** 定完以后的那一行：✓ 已定：……，能撤销的带撤销；要他自己去别家网站动手的，直达链接就放在这一行。 */
export function sayDone(text, { tone = 'ok', sub = '', undo = null, link = null, go = '' } = {}) {
  const row = el('div', { class: `say-done${tone === 'bad' ? ' is-bad' : ''}`, role: 'status' },
    el('span', { class: 'say-done-text' }, tone === 'bad' ? '' : el('span', { 'aria-hidden': 'true' }, '✓ '), text, sub ? el('small', {}, sub) : null));
  if (go) row.append(goLink(go));
  if (link) row.append(el('button', { type: 'button', class: 'say-link', onclick: link.fn }, link.label));
  if (undo) {
    const b = el('button', { type: 'button', class: 'say-link', onclick: async () => {
      b.disabled = true;
      try { await undo(); } catch (err) { b.disabled = false; row.append(el('small', { class: 'say-error', role: 'alert' }, `没撤成：${err.message || err}`)); }
    } }, '撤销');
    row.append(b);
  }
  return row;
}

/**
 * 一张定事卡。
 * @param {object} i butler_items 的一行（/api/butler 的 pending）
 * @param {object} o primary：推荐项画成主要按钮（全页只给最上面那张）；onReply(i)：「换个说法告诉她」交给谁（一般是切到聊天并带上引用）；
 *   onSettled(node, item, how)：服务器确认以后，卡片已经换成一行「已定」；onReopened(item)：撤销后放回来了；openIds：记住哪些卡的依据展开着；
 *   answerExtra()：回答提问时一并带上的字段（接着哪段对话）；onAnswered(item, run, text)：回答存好了、她接着办的那一轮的编号；
 *   head：false 时不画来源行和标题（嵌在别的卡里，那边自己有标题）；foldTitle：她做了什么和依据收进这个名字的折叠；
 *   followRun(runId, row)：回答以后她接着办的那一轮，办完把结果写回「已回答」那一行（不用再去聊天里找；2026-11-15）
 */
export function sayCard(i, { primary = false, onReply = null, onOpenChat = null, onAnswered = null, answerExtra = null, onSettled = null, onReopened = null, onBusy = null, openIds = null, head = true, foldTitle = '', followRun = null } = {}) {
  const question = isQuestion(i);
  const batch = isBatch(i) ? batchList(i.action) : null;
  const options = Array.isArray(i.options) ? i.options : [];
  const title = cleanPreview(i.title);
  const error = el('p', { class: 'say-error', role: 'alert', hidden: true });
  const card = el('article', { class: 'ui-card say', 'data-item-id': i.id, 'data-obj': 'decision' });

  const controls = () => card.querySelectorAll('button, input, textarea');
  const fail = (msg) => { error.textContent = msg; error.hidden = false; };
  // 点了以后：整张卡先禁用，等服务器回话。成了交给 settle，没成恢复原样并写明原因
  const run = async (btn, fn) => {
    if (card.dataset.busy) return;
    card.dataset.busy = '1';
    error.hidden = true;
    for (const c of controls()) c.disabled = true;
    if (btn) btn.setAttribute('aria-busy', 'true');
    if (onBusy) onBusy(true);
    try { await fn(); } catch (err) {
      for (const c of controls()) c.disabled = false;
      fail(`没办成：${err.message || err}。这张卡没有变，可以再点一次。`);
    } finally {
      delete card.dataset.busy;
      if (btn) btn.removeAttribute('aria-busy');
      if (onBusy) onBusy(false);
    }
  };

  const reopen = (item) => async () => {
    const r = await post(`/api/butler/items/${item.id}/undo`);
    if (onReopened) onReopened(r.item || item);
  };
  const settle = (node, item, how) => {
    card.replaceWith(node);
    if (onSettled) onSettled(node, item, how);
  };
  const canUndo = (item) => (item.can_undo || item.can_reopen ? reopen(item) : null);

  const chosen = (label) => options.find((o) => o.label === label) || {};
  const nextLine = (label) => (chosen(label).then ? `接下来：${cleanPreview(chosen(label).then)}` : '');
  const decide = (label, decision, extra = {}) => async () => {
    const only = batch && decision === 'accept' ? [...batch.querySelectorAll('input:checked')].map((x) => Number(x.value)) : undefined;
    if (only && !only.length) throw new Error('一项都没勾；都不要就选不办的那个');
    const r = await post(`/api/butler/items/${i.id}/decide`, { decision, ...(only ? { only } : {}), ...extra });
    showInviteCode(r);
    const it = r.item || {};
    const result = it.result ? cleanPreview(it.result) : '';
    if (it.status === 'failed') settle(sayDone(`没办成：${title}`, { tone: 'bad', sub: result }), it, 'failed');
    else if (it.status === 'later') settle(sayDone(`以后再说：${title}`, { sub: it.snooze_until ? `${md(it.snooze_until)}再问你` : '', undo: canUndo(it) }), it, 'later');
    else if (it.muted_kind) settle(sayDone(`不办：${title}`, { sub: `「${sourceText(i) || i.kind}」这类事 90 天内不再问你`, undo: canUndo(it) }), it, 'muted');
    else if (it.status === 'rejected') settle(sayDone(`已定：${label}`, { sub: nextLine(label) || title, undo: canUndo(it), go: chosen(label).url || '' }), it, 'rejected');
    else {
      settle(sayDone(`${it.status === 'partial' ? '部分办成' : it.status === 'running' ? '在办了' : '已定'}：${label}`, { sub: [nextLine(label) || title, result].filter(Boolean).join(' · '), undo: canUndo(it), go: chosen(label).url || '' }), it, 'accepted');
      const go = chosen(label).url || '';
      if (decision === 'accept' && isOwnPage(go)) {
        location.hash = new URL(go, location.href).hash;
      } else if (decision === 'accept' && isOwnConnectPath(go)) {
        window.open(go, '_blank', 'noopener,noreferrer');
      }
    }
  };
  const answer = (text) => async () => {
    const r = await post(`/api/butler/items/${i.id}/reply`, { answer: text, ...(answerExtra ? answerExtra() : {}), ...(i.revision ? { expected_revision: i.revision } : {}) });
    if (onAnswered) onAnswered(r.item || i, r.run, text);
    const after = r.run ? (followRun ? '' : '她接着办，结果在聊天里') : '回答存好了，她这会儿没接着办（管家没开）';
    const row = sayDone(`已回答：${text}`, {
      sub: [nextLine(text), after].filter(Boolean).join(' · '),
      go: chosen(text).url || '',
      // r.thread：回答接进了哪段对话（2026-11-15 起接回她提问的那段，不再每答一次新开一段）
      link: onOpenChat && Number.isSafeInteger(r.thread) && r.thread > 0 ? { label: r.run && followRun ? '去聊天看全文' : '去聊天看', fn: () => onOpenChat(r.item || i, r.run, r.thread) } : null,
    });
    // 只认这次回答的正式回执。看全文仍是纯导航，接着聊不会代发。
    if (onOpenChat && followRun && r.processing === 'started' && r.item?.id === i.id &&
        r.item.status === 'accepted' && r.item.action?.type === 'inquire' && r.item.action.answer === text.trim() &&
        [i.id, r.thread, r.run, r.message_id].every(n => Number.isSafeInteger(n) && n > 0)) {
      const ctx = {itemId: i.id, messageId: r.message_id, title: cleanPreview(r.item.title), answer: r.item.action.answer};
      row.append(link('就这条接着聊', () => onOpenChat(r.item, r.run, r.thread, ctx)));
    }
    settle(row, r.item || i, 'answered');
    if (r.run && followRun) followRun(r.run, row);
  };
  // 「没看懂」不算拒绝：她把这张卡改写成大白话；改两次还不懂就先收起来（只给没写「做了什么」的旧卡片留着）
  const unclear = async () => {
    const r = await post(`/api/butler/items/${i.id}/unclear`, {});
    const it = r.item || {};
    if (it.status === 'unclear') settle(sayDone(`先收起来了：${title}`, { sub: '不算拒绝，她以后换个说法再提', undo: canUndo(it) }), it, 'unclear');
    else settle(sayCard(it, { primary, onReply, onOpenChat, onAnswered, answerExtra, onSettled, onReopened, onBusy, openIds, head, foldTitle }), it, 'reworded');
  };

  const does = (o) => (o.does === 'answer' ? answer(o.label) : decide(o.label, o.does));
  const optionBtn = (o) => {
    const solid = primary && o.recommended;
    const b = el('button', { type: 'button', class: solid ? 'btn' : 'btn quiet', title: o.recommended ? '她建议这个' : null, onclick: () => run(b, does(o)) }, o.label);
    const pick = o.recommended && !solid ? el('span', { class: 'say-pick' }, '她建议这个') : null;
    if (!stacked) return pick ? [b, pick] : [b];
    // 每个按钮下面一行：他选了这个以后她做什么；要他自己去别家网站动手的，带直达链接（2026-11-15）
    return [el('div', { class: 'say-opt' },
      el('div', { class: 'say-opt-row' }, b, pick),
      o.then || o.url ? el('p', { class: 'say-then' }, o.then ? cleanPreview(o.then) : '', o.url ? goLink(o.url) : null) : null)];
  };
  const stacked = options.some((o) => o.then || o.url);
  const hasLater = options.some((o) => o.does === 'later');
  const link = (label, fn, attrs = {}) => { const b = el('button', { type: 'button', class: 'say-link', ...attrs, onclick: () => fn(b) }, label); return b; };

  // 提问（inquire）一律走 /reply 就地回答并结案，不被跳去自由聊天的 onReply 劫持；
  // 非提问卡（提案）的「换个说法告诉她」仍交给 onReply 唤出对话。
  let inlineBox = null;
  const makeInlineReply = ({ solid = false } = {}) => {
    const input = el('input', { type: 'text', class: 'ui-input', placeholder: '用你自己的话回她', 'aria-label': '用你自己的话回她' });
    const send = el('button', { type: 'button', class: solid ? 'btn' : 'btn sm quiet', onclick: () => { const v = input.value.trim(); if (!v) { input.focus(); return; } run(send, answer(v)); } }, '回她');
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); send.click(); } });
    return { box: el('div', { class: 'say-reply' }, input, send), input };
  };
  const openInlineReply = () => {
    if (!inlineBox) {
      inlineBox = makeInlineReply();
      more.after(inlineBox.box);
    }
    inlineBox.input.focus();
  };
  const directReply = question && !options.length ? makeInlineReply({ solid: primary }) : null;
  const reply = question ? openInlineReply : (onReply ? () => onReply(i) : null);

  const opener = /^(reach|brought):/.test(String(i.key || ''));   // 她先开口、她带来的东西：是聊天的话头，回她一句就好
  const more = el('div', { class: 'say-more' },
    reply && options.length ? link('换个说法告诉她', reply) : null,
    !i.did && !question ? link('没看懂', (b) => run(b, unclear)) : null,
    hasLater ? null : link('以后再说', (b) => run(b, decide('以后再说', 'later'))),
    opener ? link('不用回了', (b) => run(b, decide('不用回了', 'reject'))) : link('这类事别再问我', (b) => run(b, decide('不办', 'reject', { reason: MUTE_REASON })), { title: `「${sourceText(i) || i.kind || '这一类'}」这类事 90 天内不再问你；点了可以撤销` }));

  const optsRow = options.length
    ? el('div', { class: stacked ? 'say-opts is-stacked' : 'say-opts' }, options.flatMap(optionBtn))
    : directReply
      ? directReply.box
      : reply
        ? el('div', { class: 'say-opts' }, el('button', { type: 'button', class: primary ? 'btn' : 'btn quiet', onclick: (e) => reply(e.currentTarget) }, '回她一句'))
        : null;

  add(card,
    head ? el('div', { class: 'say-eyebrow' }, sourceText(i) ? el('span', {}, sourceText(i)) : null, urgency(i), thoughtAt(i)) : null,
    head ? el('h3', { class: 'say-title' }, title) : null,
    foldTitle && i.did ? null : i.did ? didLine(i.did) : i.why && head ? el('p', { class: 'say-did' }, cleanPreview(i.why)) : null,
    evidenceFold(i, openIds, foldTitle),
    batch ? el('details', { class: 'ui-disclosure say-fold', open: true }, el('summary', {}, `勾选要办的（${batch.children.length} 项）`), batch) : null,
    (i.changed || []).length ? el('p', { class: 'say-note' }, `提出以后，有 ${i.changed.length} 条相关记录更新过`) : null,
    optsRow,
    more,
    error);
  return card;
}

/** 别的 agent 经中台来问你的卡片（/api/cards）：同一个样子，选项点了就回。 */
export function sayLoopCard(c, { primary = false, onSettled = null, onBusy = null } = {}) {
  const error = el('p', { class: 'say-error', role: 'alert', hidden: true });
  const card = el('article', { class: 'ui-card say', 'data-card-id': c.id });
  const send = async (btn, payload, label) => {
    if (card.dataset.busy) return;
    card.dataset.busy = '1';
    error.hidden = true;
    for (const x of card.querySelectorAll('button, input')) x.disabled = true;
    if (onBusy) onBusy(true);
    try {
      await post(`/api/cards/${c.id}/answer`, payload);
      const done = sayDone(`已回复：${label}`, { sub: cleanPreview(c.title) });
      card.replaceWith(done);
      if (onSettled) onSettled(done, c, 'answered');
    } catch (err) {
      for (const x of card.querySelectorAll('button, input')) x.disabled = false;
      error.textContent = `没发出去：${err.message || err}。这张卡没有变，可以再点一次。`;
      error.hidden = false;
    } finally {
      delete card.dataset.busy;
      if (onBusy) onBusy(false);
    }
  };
  const free = el('input', { type: 'text', class: 'ui-input', placeholder: '或者写一句别的回复', 'aria-label': '写一句别的回复' });
  const freeBtn = el('button', { type: 'button', class: 'btn sm quiet', onclick: () => { const v = free.value.trim(); if (!v) { free.focus(); return; } send(freeBtn, { text: v }, v); } }, '回复');
  free.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); freeBtn.click(); } });
  add(card,
    el('div', { class: 'say-eyebrow' }, el('span', {}, '别的 agent 在等你回话')),
    el('h3', { class: 'say-title' }, cleanPreview(c.title)),
    c.text ? el('p', { class: 'say-did' }, cleanPreview(c.text)) : null,
    el('div', { class: 'say-opts' }, (c.options || []).slice(0, 4).flatMap((o, idx) => {
      const rec = idx === c.recommend;
      const b = el('button', { type: 'button', class: primary && rec ? 'btn' : 'btn quiet', onclick: () => send(b, { choice: idx }, o) }, o);
      return rec && !primary ? [b, el('span', { class: 'say-pick' }, '它建议这个')] : [b];
    })),
    el('div', { class: 'say-reply' }, free, freeBtn),
    error);
  return card;
}

/** 聊天流里指向「等你定」的一行：不把整张卡塞进气泡之间。 */
export function sayRef(text, onOpen) {
  return el('button', { type: 'button', class: 'say-ref', onclick: onOpen }, el('span', { 'aria-hidden': 'true' }, '→ '), text, el('span', { 'aria-hidden': 'true' }, ' ›'));
}

/**
 * 「等你定」这一列：最要紧的在上，先摆开 SHOWN 张，其余收成「还有 N 件不急的」。全列只有最上面那张卡的推荐项是主要按钮。
 * getItems() 给 butler_items 里等你定的（服务器已经按期限、新旧排好），getCards() 给中台来问的卡片。
 * 定完的那一行留一会儿（能撤销），然后调 refresh() 重新取数；件数变了调 onCount()（页签上的角标用）。
 */
export function createSayBoard({ getItems, getCards = () => [], onReply = null, onOpenChat = null, onAnswered = null, answerExtra = null, refresh = () => {}, onCount = null, empty = null, linger = 8000 } = {}) {
  const root = el('div', { class: 'say-board' });
  const openIds = new Set();
  const settled = new Map();   // 刚定完的：id → 那一行。留在原处一会儿
  let restOpen = false;
  let busy = 0;
  let stale = false;

  const typing = () => { const a = document.activeElement; return Boolean(a && root.contains(a) && ['INPUT', 'TEXTAREA'].includes(a.tagName) && a.value); };
  const idOf = (e) => `${e.loop ? 'c' : 'i'}${e.data.id}`;
  const entries = () => [...getItems().map((data) => ({ data })), ...getCards().map((data) => ({ data, loop: true }))];

  const ctx = (e, primary) => ({
    primary, onReply, onOpenChat, onAnswered, answerExtra, openIds,
    onBusy: (on) => { busy += on ? 1 : -1; if (!busy && stale) render(); },
    onSettled: (node, item, how) => {
      if (how === 'reworded') { refresh(); return; }
      settled.set(idOf(e), node);
      if (onCount) onCount();
      setTimeout(() => { if (settled.get(idOf(e)) === node) { settled.delete(idOf(e)); refresh(); } }, linger);
    },
    onReopened: () => { settled.delete(idOf(e)); if (onCount) onCount(); refresh(); },
  });
  const draw = (e, primary) => settled.get(idOf(e)) || (e.loop ? sayLoopCard(e.data, ctx(e, primary)) : sayCard(e.data, ctx(e, primary)));

  function render() {
    if (busy || typing()) { stale = true; return; }   // 正在等服务器回话、正在打字时不重画，免得把手上的东西冲掉
    stale = false;
    const all = entries();
    const live = new Set(all.map(idOf));
    const top = all.slice(0, SHOWN);
    const rest = all.slice(SHOWN);
    // 刚定完、已经不在待定列表里的那几行：留在最上面一会儿
    const gone = [...settled.entries()].filter(([id]) => !live.has(id)).map(([, node]) => node);
    if (!all.length && !gone.length) {
      root.replaceChildren(empty ? empty() : el('div', { class: 'ui-empty' }, el('p', {}, '现在没有要你定的事。')));
      return;
    }
    const fold = rest.length ? el('details', { class: 'ui-disclosure say-rest', open: restOpen || undefined },
      el('summary', {}, `还有 ${rest.length} 件不急的`),
      el('div', { class: 'say-rest-list' }, rest.map((e) => draw(e, false)))) : null;
    if (fold) fold.addEventListener('toggle', () => { restOpen = fold.open; });
    root.replaceChildren(...gone, ...top.map((e, n) => draw(e, n === 0)), ...(fold ? [fold] : []));
  }

  // 件数不算刚定完、还留着那一行的
  return { root, render, count: () => entries().filter((e) => !settled.has(idOf(e))).length, openRest() { restOpen = true; render(); } };
}
