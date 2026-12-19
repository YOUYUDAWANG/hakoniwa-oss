// 新空间「等你定」（2026-11-15）。
// 设计约定：「我感觉老版的桌面里面的今天 那种卡片式的提案 请求确认之类的做的还挺好的看看 怎么给他重写一下放进新版界面」。
// 原话只说了想放进来；放在哪、长什么样是 agent 定的（可以改）：
// - 顶栏右上一颗「等你定 N」，把原来的「待验收」并进来，只留这一个入口（用户 2026-11-11：「合流到「今天」一个总入口」）。
//   台面归虹夏摆，这里不往台面上塞；也不自动弹出（ref：主页不自动弹窗口）。
// - 点开是新空间统一的二级浮层（sp-dialog：一整块薄暗纱和字影，没有毛玻璃，ref ref），里面一列没有底的卡片，卡与卡之间一条细线。
// - 提案和提问就是旧「今天」那张定事卡（views/say-card.js：来源和缓急 → 一句结论 → 她做了什么 → 依据 → 写明结果的选项 → 别的动作），
//   逻辑原样复用：点了先等服务器回话，成了收成一行「✓ 已定」（能撤销的带撤销），没成卡片原样留着并写明原因。只换了样式。
// - 别的 agent 来问的、等你点发送的信、来信要办的、答应别人快到期的、等你验收的改动，用同一个样子排在一起，轻重顺序照旧「今天」。
// - 全列只有最上面那张卡的主动作是实心琥珀色，其余都是淡底胶囊；先摆开 3 张，其余收进「还有 N 件不急的」。
import { el, api, clock, cleanPreview } from '../lib.js';
import { sayCard, sayLoopCard, sayDone } from '../views/say-card.js';
import { waitRun } from '../views/chat-core.js';
import { finalText } from './converse-core.js';
import { bodyText } from '../views/mailbox.js';
import { mountModalDialog } from './cellar-dialog.js';
import { spIcon } from './space-icons.js';
import { isFixtureMode, nameThen, formatRelativeSyncTime } from './space-api.js';

export const SHOWN = 3;            // 一次摆开几张；和旧「今天」、定事卡板一样
const LINGER_MS = 8000;            // 定完那一行留多久（能撤销），然后重新取数
const POLL_MS = 90 * 1000;         // 顶栏件数多久刷新一次（只在页面看得见时）
export const DECIDE_SEEN_KEY = 'hk.space.decidePopup.seen.v1';
const DECIDE_SEEN_MAX = 200;
const AUTO_OPEN_KINDS = new Set(['say', 'ask', 'draft', 'dev']);
const MAIL_TRANSACTIONAL_KINDS = new Set([
  'order', 'receipt', 'shipping', 'bill', 'travel', 'appointment', 'promo', 'newsletter', 'social',
]);
const MAIL_RESEND_MARKER_RE = /(?:再送|再通知|再掲|リマインド|リマインダー|再度のご案内|再度のお知らせ|重发|再次提醒|提醒重发|\b(?:re-?send|reminder|follow[- ]?up\s+reminder)\b)/i;
const MAIL_REPLY_PREFIX_RE = /^\s*(?:(?:re|fw|fwd|aw|sv|reminder|re-?send|回复|回覆|转发|轉發|再送|再通知|提醒)\s*[:：]\s*)+/i;
const MAIL_LEAD_META_RE = /^\s*(?:【([^】]{1,40})】|\[([^\]]{1,40})\]|〔([^〕]{1,40})〕|《([^》]{1,40})》)\s*/;
const MAIL_META_TAG_RE = /^(?:再送|再通知|再掲|リマインド|リマインダー|再度のご案内|再度のお知らせ|重发|再次提醒|提醒重发|re-?send|reminder|follow[- ]?up|重要|至急|緊急|必読|お知らせ|ご案内|連絡|通知|重要なお知らせ|important|urgent|notice|info|(?:\d{1,4}年)?\d{1,2}[月/.-]\d{1,2}日?(?:まで|締切|〆切|期限|必着|截止)?|(?:締切|〆切|期限|截止)(?:間近|直前|迫る|のご案内|のお知らせ|[:：\s]*(?:\d{1,4}年)?\d{1,2}[月/.-]\d{1,2}日?(?:まで|必着)?)?|due|deadline)[\s!！?？・:：\-]*$/i;
const MAIL_TRAIL_RESEND_RE = /\s*[（(【\[][^）)】\]]{0,24}(?:再送|再通知|再掲|リマインド|リマインダー|re-?send|reminder)[^）)】\]]{0,24}[）)】\]]\s*$/i;
const MAIL_CORE_STRIP_RE = /[\s\-_|·・:：,，.。!！?？~～"'`「」『』()（）\[\]【】]+/g;

function normalizeDecideMailCore(text) {
  let s = String(text || '').normalize('NFKC').trim();
  if (!s) return '';
  for (let i = 0; i < 6; i += 1) {
    const prev = s;
    s = s.replace(MAIL_REPLY_PREFIX_RE, '').trim();
    const m = s.match(MAIL_LEAD_META_RE);
    if (m) {
      const inner = (m[1] || m[2] || m[3] || m[4] || '').trim();
      const rest = s.slice(m[0].length).trim();
      if (rest && inner && MAIL_META_TAG_RE.test(inner)) s = rest;
    }
    if (s === prev) break;
  }
  s = s.replace(MAIL_TRAIL_RESEND_RE, '').trim();
  return s.replace(MAIL_CORE_STRIP_RE, '').toLowerCase();
}

function mailEntryParts(entry) {
  const d = entry?.data && typeof entry.data === 'object' ? entry.data : {};
  const headId = String(d.id ?? (Array.isArray(d.ids) ? d.ids[0] : '') ?? '').trim();
  const memberIds = [];
  if (headId) memberIds.push(headId);
  if (Array.isArray(d.ids)) {
    for (const raw of d.ids) {
      const mid = String(raw ?? '').trim();
      if (mid && !memberIds.includes(mid)) memberIds.push(mid);
    }
  }
  const dom = String(d.domain || '').trim().toLowerCase();
  const ref = String(d.order_ref || '').trim().toLowerCase();
  const th = String(d.thread_key || '').trim();
  const mailKind = String(d.kind || '').trim().toLowerCase();
  const due = /^\d{4}-\d{2}-\d{2}/.test(String(d.due || '')) ? String(d.due).slice(0, 10) : '';
  const rawSubject = String(d.subject || '').normalize('NFKC');
  const core = normalizeDecideMailCore(rawSubject || d.action || '');
  const isResend = MAIL_RESEND_MARKER_RE.test(rawSubject);
  const stableMatch = [];
  const push = (arr, k) => { if (k && !arr.includes(k)) arr.push(k); };
  const isJmtyPostRef = ref.startsWith('jmty:');
  if (ref) push(stableMatch, `mail:order:${dom}:${ref}`);
  // ジモティー不同帖子共享同一 Gmail thread_id，有了帖子级 ref 时不得按泛用 thread_key 误吞另一帖子
  if (th && !isJmtyPostRef) push(stableMatch, `mail:thread:${th}`);
  if (due && dom && !MAIL_TRANSACTIONAL_KINDS.has(mailKind) && core.length >= 6) {
    push(stableMatch, `mail:matter:${dom}:${due}:${core.slice(0, 64)}`);
  }
  const coreKey = dom && core.length >= 6 ? `mail:core:${dom}:${due || 'nodue'}:${core.slice(0, 64)}` : '';
  // 显式带「再送/Reminder」标的邮件才按 coreKey 匹配历史原信，避免把无单号的两笔真实新订单误折叠
  if (isResend && coreKey) push(stableMatch, coreKey);
  return { headId, memberIds, stableMatch, coreKey };
}

/** 每条「等你定」事项写入已看过集合的稳定身份键：用于客户端自动提示/关窗去重，不改变服务端待办状态。 */
export function decideItemKeys(entry) {
  if (!entry || typeof entry !== 'object') return [];
  const kind = String(entry.kind || '').trim();
  const d = entry.data && typeof entry.data === 'object' ? entry.data : {};
  const keys = [];
  const push = (k) => { if (k && !keys.includes(k)) keys.push(k); };
  if (kind === 'mail') {
    const { memberIds, stableMatch, coreKey } = mailEntryParts(entry);
    for (const mid of memberIds) push(`mail:id:${mid}`);
    for (const k of stableMatch) push(k);
    if (coreKey) push(coreKey);
    if (!keys.length && entry.id != null) push(`mail:${String(entry.id)}`);
    return keys;
  }
  if (kind === 'dev') {
    const rawId = d.deliverableId ?? d.deliverable_id ?? d.id ?? entry.id;
    if (rawId != null && String(rawId).trim()) push(`dev:${String(rawId).trim()}`);
    return keys;
  }
  const rawId = d.id ?? entry.id;
  if (rawId != null && String(rawId).trim()) push(`${kind || 'item'}:${String(rawId).trim()}`);
  return keys;
}

/** 仅交互式待定项（提案/提问/待发草稿/待验收改动）允许在用户刚开口后自动弹全屏层；后台来信/续费扣费提醒/约定/画像只更新角标与轻提示。 */
export function shouldAutoOpenDecideEntry(entry) {
  if (!entry || !AUTO_OPEN_KINDS.has(String(entry.kind || ''))) return false;
  if (entry.kind === 'say') {
    const d = entry.data && typeof entry.data === 'object' ? entry.data : {};
    const key = String(d.key || '');
    if (isReminder(d) || isMailTodoReminder(d) || key.startsWith('renew:') || key.startsWith('charge-big:')) return false;
  }
  return true;
}

function defaultDecideStorages() {
  return [
    typeof localStorage !== 'undefined' ? localStorage : null,
    typeof sessionStorage !== 'undefined' ? sessionStorage : null,
  ].filter(Boolean);
}

export function readDecideSeen(storages = defaultDecideStorages()) {
  const merged = new Set();
  for (const store of storages) {
    if (!store) continue;
    try {
      const raw = JSON.parse(store.getItem(DECIDE_SEEN_KEY) || '[]');
      if (Array.isArray(raw)) {
        for (const k of raw) {
          const s = String(k || '').trim();
          if (s) merged.add(s);
        }
      }
    } catch { /* ignore */ }
  }
  return merged;
}

export function writeDecideSeen(keys, storages = defaultDecideStorages()) {
  const merged = readDecideSeen(storages);
  for (const k of keys || []) {
    const s = String(k || '').trim();
    if (s) {
      merged.delete(s);
      merged.add(s);
    }
  }
  const payload = JSON.stringify([...merged].slice(-DECIDE_SEEN_MAX));
  for (const store of storages) {
    if (!store) continue;
    try { store.setItem(DECIDE_SEEN_KEY, payload); } catch { /* ignore */ }
  }
  return merged;
}

export function filterUnseenDecideEntries(queue, seenSet) {
  const list = Array.isArray(queue) ? queue : [];
  const seen = seenSet instanceof Set ? seenSet : new Set(seenSet || []);
  return list.filter((entry) => {
    if (!entry || typeof entry !== 'object') return false;
    if (entry.kind === 'mail') {
      const { headId, memberIds, stableMatch } = mailEntryParts(entry);
      if (!memberIds.length) {
        const keys = decideItemKeys(entry);
        return keys.length > 0 && !keys.some((k) => seen.has(k));
      }
      const headSeen = (headId && seen.has(`mail:id:${headId}`)) || stableMatch.some((k) => seen.has(k));
      if (!headSeen) return true;
      // 组头已看过或命中同单/同线程/再送去重：仅当同组并入了尚未见过的新成员（如补同步的旧单）时仍视作有新事项
      return memberIds.some((mid) => mid !== headId && !seen.has(`mail:id:${mid}`));
    }
    const keys = decideItemKeys(entry);
    return keys.length > 0 && !keys.some((k) => seen.has(k));
  });
}

const post = (path, body) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });

// 和 views/os-app-shared.js 同一条筛法：纯提醒（没有动作的「提醒」）和来信待办生成的提醒不当成要你定的
const isMailTodoReminder = (i) => String(i?.key || '').startsWith('mail-todo:');
const isReminder = (i) => i?.kind === '提醒' && (!i.action || !i.action.type || i.action.type === 'none');

/** 等你验收的改动原本的事实摘要（谁改了几个文件、几项检查通过、复查情况）。原在 space-shell.js，那边转出口。 */
export function awaitingHandoffFacts(ws) {
  const hand = String(ws?.coderHand || '').trim();
  const files = Number(ws?.filesCount) || 0;
  return [
    files ? nameThen(hand || '编程手', `改了 ${files} 个文件`) : (hand ? nameThen(hand, '交回来的改动') : ''),
    String(ws?.checksText || '').trim(),
    ws?.reviewed ? String(ws?.reviewWords || '').trim() : '',
  ].filter(Boolean).join('，');
}

/** 「为什么还停着」：依据数据里已有的 stateShort 用平常话说清原因；没有该状态时返回空串，不新造状态。 */
export function awaitingHandoffWhy(ws) {
  const short = String((ws?.stateShort !== undefined ? ws.stateShort : ws?.state_short) ?? '').trim();
  if (!short) return '';
  const detail = String((ws?.whyWaiting !== undefined ? ws.whyWaiting : ws?.why_waiting) ?? '').trim();
  const full = String((ws?.stateWords !== undefined ? ws.stateWords : ws?.state_words) ?? '').trim();
  const extra = detail || (full !== short ? full : '');
  if (!extra) return short;
  return extra.includes(short) ? extra : `${short} · ${extra}`;
}

function dayDiff(iso, now = new Date()) {
  const d = new Date(`${String(iso).slice(0, 10)}T00:00:00`);
  if (Number.isNaN(d.getTime())) return null;
  const t = new Date(now);
  t.setHours(0, 0, 0, 0);
  return Math.round((d - t) / 864e5);
}

// 「明天截止」「截止已过 2 天」：verb 是「截止」或「到期」
function dueWords(n, verb) {
  if (n == null) return '';
  if (n < 0) return `${verb}已过 ${-n} 天`;
  if (n === 0) return `今天${verb}`;
  if (n === 1) return `明天${verb}`;
  return `${n} 天后${verb}`;
}

/**
 * 排成一列：快到期的约定、今明两天要定的提案、今明两天截止的来信最前；然后续费扣费类提案；再是普通提案、提问、待发的信；
 * 然后是还有几天才截止的来信、纯提醒；最后是等你验收的改动（和旧「今天」一样，开发改动一屏最多占 1 个名额）。
 * 和旧「今天」只差一处：旧的把「5 天后截止」的来信排在提案和提问前面。2026-11-15 线上一看，六封这样的信把她的提案和
 * 别的 agent 的提问全挤进了「不急的」里，而用户点名喜欢的正是提案和请求确认，所以不急的来信挪到它们后面（agent 定的）。
 * 数据形状同 /api/space/decide；handoffs 是台面数据里已经归一化好的 awaitingHandoffs。
 */
export function buildDecideQueue(data = {}, handoffs = [], { now = new Date() } = {}) {
  const out = [];
  let seq = 0;
  const add = (e) => out.push({ seq: seq++, hot: false, ...e });
  for (const p of data.promises || []) {
    if (p.direction === '对方答应的') continue;
    const days = p.in_days ?? null;
    add({ kind: 'promise', id: `p${p.id}`, rank: 0, urgent: days ?? 3, hot: days != null && days <= 1, data: p });
  }
  for (const i of data.pending || []) {
    if (isMailTodoReminder(i)) continue;
    if (isReminder(i)) { add({ kind: 'say', id: `i${i.id}`, rank: 4, urgent: 0, data: i }); continue; }
    const key = String(i.key || '');
    const due = i.due ? dayDiff(i.due, now) : null;
    let rank = 2;
    let urgent = due ?? 26;
    if (due != null && due <= 1) { rank = 0; urgent = due; }
    else if (key.startsWith('renew:') || key.startsWith('charge-big:')) { rank = 1; urgent = due ?? 20; }
    add({ kind: 'say', id: `i${i.id}`, rank, urgent, hot: due != null && due <= 1, data: i });
  }
  for (const c of data.cards || []) {
    if ((c.state && c.state !== 'open') || (c.kind && c.kind !== 'ask')) continue;
    add({ kind: 'ask', id: `c${c.id}`, rank: 2, urgent: 27, data: c });
  }
  for (const d of data.drafts || []) add({ kind: 'draft', id: `d${d.id}`, rank: 2, urgent: 34, data: d });
  for (const g of data.mail_todo || []) {
    const days = g.in_days != null ? g.in_days : (g.due ? dayDiff(g.due, now) : null);
    add({ kind: 'mail', id: `m${g.id ?? (g.ids || [])[0]}`, rank: days != null && days <= 1 ? 0 : 3, urgent: days ?? 30, hot: days != null && days <= 1, data: g });
  }
  for (const u of data.portrait || []) add({ kind: 'portrait', id: `u${u.id}`, rank: 3, urgent: 40, data: u });
  // 她已经就这份交付提了建议卡（采纳上线、重改……）的，交付单那张不再重复列一次（计划阶段 2.1）
  const proposed = new Set((data.pending || [])
    .filter((i) => /^dev_(merge|revise|revert|discard)$/.test(String(i.action?.type || '')) && i.action?.deliverable_id != null)
    .map((i) => Number(i.action.deliverable_id)));
  (handoffs || []).filter((w) => !proposed.has(Number(w.deliverableId)))
    .forEach((w, idx) => add({ kind: 'dev', id: `w${w.deliverableId ?? w.id}`, rank: 5, urgent: idx, data: w }));
  out.sort((a, b) => a.rank - b.rank || a.urgent - b.urgent || a.seq - b.seq);
  return out;
}

/** 先摆开前 shown 张，其余收起来；开发改动摆开的最多 1 张。 */
export function splitShown(queue, shown = SHOWN) {
  const top = [];
  const rest = [];
  let devShown = 0;
  for (const e of queue) {
    if (top.length < shown && !(e.kind === 'dev' && devShown >= 1)) {
      top.push(e);
      if (e.kind === 'dev') devShown += 1;
    } else rest.push(e);
  }
  return { top, rest };
}

/** 这件事自己何时到来。来信是收到的时刻，提案、提问、待发的信、对你的理解是它出现的时刻。
 *  不读 sampled_at：那是这次取数的时间，列表一刷新成功就会把每件事写成刚刚。 */
export function itemArrivedAt(data) {
  if (!data || typeof data !== 'object') return '';
  const raw = data.received_at || data.receivedAt || data.created_at || data.createdAt || '';
  return raw == null ? '' : String(raw);
}

/** 顶栏那句和浮层标题。时间跟队列最上面这件事的到来时刻，不跟取数时刻。 */
export function decideChromeText(queue, { failed = false, unavailable = false, count = null, now = new Date() } = {}) {
  const list = Array.isArray(queue) ? queue : [];
  const n = count == null ? list.length : count;
  const first = list[0];
  const arrived = itemArrivedAt(first?.data);
  const ago = arrived && Number.isFinite(Date.parse(arrived)) ? formatRelativeSyncTime(arrived, now) : '';
  let tip = '等你定的事';
  if (unavailable) tip = '等你定的事读不到，稍后再试';
  else if (n === 1) {
    const headline = cleanPreview(first?.data?.taskTitle || first?.data?.title || first?.data?.subject || first?.data?.what || first?.data?.action || '');
    tip = headline ? `有 1 件等你定：${headline}` : '有 1 件等你定';
  }
  else if (n) tip = `有 ${n} 件等你定`;
  if (!unavailable) {
    if (failed && n) tip += ' · 刚才没取到最新的';
    else if (ago && n) tip += ` · ${ago}`;
  }
  let kicker = '都定完了';
  if (unavailable) kicker = '读不到';
  else if (n) kicker = failed ? `${n} 件 · 刚才的` : (ago ? `${n} 件 · ${ago}` : `${n} 件`);
  return { tip, kicker };
}

// ---------- 夹具（?fixture=1 截图、验收用，不碰真数据） ----------
const FIXTURE = {
  pending: [
    {
      id: 9001, key: 'diary:dup-fixture', kind: '整理', title: '两篇重复的日记，建议留完整那篇', due: null,
      did: '比对过了：一篇写到第二段就断了，另一篇是五段完整版',
      evidence: [{ label: '两篇的对比', text: 'Obsidian 那篇 212 字，OneNote 那篇 1040 字，前两段一样。' }],
      options: [{ label: '留完整那篇', does: 'accept', recommended: true }, { label: '两篇都留', does: 'reject', recommended: false }],
      action: { type: 'none' }, created_at: new Date().toISOString(),
    },
    {
      id: 9002, key: 'ask:fixture', kind: '叩问', title: '导师问周四下午能不能见面，你还没回', due: new Date().toISOString().slice(0, 10),
      did: '查过了：周四下午日历是空的，三点以后没有课',
      evidence: [{ label: '来信', text: '问下午 2 点到 5 点哪段方便' }],
      options: [{ label: '能，三点见', does: 'answer', recommended: true }, { label: '时间让他定', does: 'answer', recommended: false }, { label: '这周不行', does: 'answer', recommended: false }],
      action: { type: 'inquire' }, created_at: new Date().toISOString(),
    },
  ],
  cards: [{ id: 134, kind: 'ask', state: 'open', title: '画图服务还没开，这张壁纸仍停着', text: '你刚才说会把本机画图服务打开。我这边再查过，服务仍没在运行。', options: ['我已经打开了，继续画', '这张先不做'], recommend: 0 }],
  drafts: [{ id: 77, subject: '周四面谈的时间', to: ['老师 <sensei@example.com>'], cc: [], account: 'me@example.com', created_by: 'butler:', why: '老师上周问过面谈时间，你说周四下午有空', body: '先生\n\n木曜日の15時からはいかがでしょうか。', created_at: new Date().toISOString() }],
  mail_todo: [{ id: 'oikawa-1108', ids: ['oikawa-1108'], thread_key: 'th-oikawa', domain: 'example.com', subject: '【及川研】11月19日ゼミ発表順・プロジェクター確認', action: '周四前确认ゼミ发表题目与投影转接头', summary: '及川研 11/19 ゼミ安排，需确认发表题目与连接线需求。', in_days: 5, count: 1, account: 'me@example.com' }],
  promises: [{ id: 5, person: '华维', what: '把上次拍的照片发过去', direction: '我答应的', in_days: 1, person_id: 3 }],
  // 她对你的理解：夹具里要能点「我改一句」护草稿（ref）
  portrait: [{ id: 55, text: '你周四下午通常有空', facet_label: '时间习惯', quotes: [{ quote: '周四下午见' }] }],
  sampled_at: new Date().toISOString(),
};

export async function fetchDecide() {
  if (isFixtureMode()) return JSON.parse(JSON.stringify(FIXTURE));
  return api('/api/space/decide');
}

// ---------- 一张卡 ----------
// 不是定事卡的几样（信、来信、约定、改动）也画成同一个样子：用 say-card 的那几个类，好让样式只写一套。

function cardShell(kind, data) {
  return el('article', { class: 'ui-card say sp-decide-card', 'data-obj': kind, 'data-id': String(data?.id ?? '') });
}

/** 点了以后：整张卡先禁用，等服务器回话；成了交给 settle，没成恢复原样并写明原因（和定事卡同一个规矩）。 */
function runner(card, error, ctx) {
  return async (btn, fn) => {
    if (card.dataset.busy) return;
    card.dataset.busy = '1';
    error.hidden = true;
    const controls = card.querySelectorAll('button, input, textarea');
    for (const c of controls) c.disabled = true;
    if (btn) btn.setAttribute('aria-busy', 'true');
    ctx.onBusy?.(true);
    try { await fn(); } catch (err) {
      for (const c of controls) c.disabled = false;
      error.textContent = `没办成：${err.message || err}。这张卡没有变，可以再点一次。`;
      error.hidden = false;
    } finally {
      delete card.dataset.busy;
      if (btn) btn.removeAttribute('aria-busy');
      ctx.onBusy?.(false);
    }
  };
}

function settleWith(card, node, ctx, how) {
  card.replaceWith(node);
  ctx.onSettled?.(node, how);
}

// Element.append 会把 null 写成字面的「null」：先滤掉（和 say-card.js 的 add 一样）
const add = (node, ...kids) => { node.append(...kids.flat(Infinity).filter((k) => k != null && k !== false)); return node; };
const eyebrow = (...bits) => el('div', { class: 'say-eyebrow' }, ...bits.filter(Boolean));
const btn = (label, onclick, solid) => el('button', { type: 'button', class: solid ? 'btn' : 'btn quiet', onclick }, label);
const link = (label, onclick) => el('button', { type: 'button', class: 'say-link', onclick }, label);
const errorLine = () => el('p', { class: 'say-error', role: 'alert', hidden: true });

// 谁拟的信：她拟的写她（新空间里她就是虹夏），你自己存的写「你」，别的 agent 写它的名字
function drafter(s) {
  const str = String(s || 'butler:');
  return str.startsWith('owner:') ? '你' : str.startsWith('butler:') ? '箱庭' : str.replace(/^key:/, '');
}

function shownAddrs(list) {
  return (list || []).map((a) => String(a).replace(/^"?([^"<]*)"?\s*<[^>]*>$/, '$1').trim() || String(a)).join('、');
}

function draftCard(p, primary, ctx) {
  const card = cardShell('draft', p);
  const error = errorLine();
  const run = runner(card, error, ctx);
  const subject = cleanPreview(p.subject || '（无主题）');
  const who = shownAddrs(p.to) || '对方';
  const send = (b) => run(b, async () => {
    if (!isFixtureMode()) await post(`/api/mailbox/outbox/${p.id}/send`, {});
    settleWith(card, sayDone(`已发出：${subject}`, { sub: `给 ${who}` }), ctx, 'sent');
  });
  const drop = (b) => run(b, async () => {
    if (!isFixtureMode()) await post(`/api/mailbox/outbox/${p.id}/cancel`, {});
    settleWith(card, sayDone(`这封不发了：${subject}`), ctx, 'cancelled');
  });
  add(card,
    eyebrow(el('span', {}, '等你点发送'), el('span', {}, `${drafter(p.created_by)}拟的`), p.created_at ? el('span', { class: 'num' }, clock(p.created_at)) : null),
    el('h3', { class: 'say-title' }, `给 ${who}：${subject}`),
    p.why ? el('p', { class: 'say-did' }, el('b', {}, '为什么发：'), cleanPreview(p.why)) : null,
    el('details', { class: 'ui-disclosure say-fold' },
      el('summary', {}, '看正文'),
      el('div', { class: 'say-evidence' },
        el('p', { class: 'say-note' }, `${p.account ? `从 ${p.account} 发，` : ''}给 ${shownAddrs(p.to)}${(p.cc || []).length ? `，抄送 ${shownAddrs(p.cc)}` : ''}`),
        bodyText(p.body || ''))),
    el('div', { class: 'say-opts' }, btn('发送', (e) => send(e.currentTarget), primary), btn('不发', (e) => drop(e.currentTarget), false)),
    el('div', { class: 'say-more' }, ctx.onOpenMail ? link('去邮箱改一下', () => ctx.onOpenMail({
      kind: 'draft',
      draftId: p.id,
      account: String(p.account || '').trim(),
      draft: p,
    })) : null),
    error,
  );
  return card;
}

// 她对你的一条理解、等你确认（计划阶段 2.1）：对 / 别记，或者自己改一句。和旧桌面「对你的理解」是同一个接口
function portraitCard(u, primary, ctx) {
  const card = cardShell('portrait', u);
  const error = errorLine();
  const run = runner(card, error, ctx);
  const text = cleanPreview(u.text || '');
  const send = (b, body, done) => run(b, async () => {
    if (!isFixtureMode()) await post(`/api/portrait/${u.id}`, body);
    settleWith(card, sayDone(done), ctx, body.verdict);
  });
  const fix = el('form', { class: 'say-reply', hidden: true },
    el('input', { type: 'text', class: 'ui-input', name: 'words', maxlength: 200, placeholder: '其实是……', 'aria-label': '改成怎么说' }),
    btn('就这么记', (e) => {
      e.preventDefault();
      const words = fix.querySelector('input').value.trim();
      if (!words) { error.textContent = '写一句其实是怎样'; error.hidden = false; return; }
      send(e.currentTarget, { verdict: 'correct', words }, `改好了：${cleanPreview(words)}`);
    }, false));
  fix.addEventListener('submit', (e) => { e.preventDefault(); fix.querySelector('button')?.click(); });
  add(card,
    eyebrow(el('span', {}, '她对你的理解'), u.facet_label ? el('span', {}, u.facet_label) : null),
    el('h3', { class: 'say-title' }, text),
    (u.quotes || []).length ? el('p', { class: 'say-note' }, '依据：', (u.quotes || []).map((q) => `「${cleanPreview(q.quote || q)}」`).join(' ')) : null,
    el('div', { class: 'say-opts' },
      btn('对', (e) => send(e.currentTarget, { verdict: 'confirm' }, `记下了：${text}`), primary),
      btn('不对，别记', (e) => send(e.currentTarget, { verdict: 'drop' }, `不记这条：${text}`), false),
      btn('我改一句', () => { fix.hidden = false; fix.querySelector('input').focus(); }, false)),
    fix,
    error,
  );
  return card;
}

function mailCard(g, primary, ctx) {
  const card = cardShell('mail', g);
  const error = errorLine();
  const run = runner(card, error, ctx);
  const days = g.in_days ?? null;
  const title = cleanPreview(g.action || g.subject || g.summary || '来信要你办的事');
  const summary = cleanPreview(g.summary || '');
  const ids = Array.isArray(g.ids) && g.ids.length ? [...g.ids] : [g.id];
  const grouped = ids.length > 1;
  const done = (b) => run(b, async () => {
    let receipt;
    try {
      receipt = isFixtureMode() ? { done: ids.length }
        : await post('/api/mail/info/done', grouped ? { ids, scope: 'group' } : { ids });
    } catch (err) {
      if (err.code !== 'mail_no_change') throw err;
      settleWith(card, el('p', { class: 'say-note', role: 'status' }, err.message), ctx, 'unchanged');
      return;
    }
    const message = receipt.detail || (Number.isInteger(receipt.done) ? '本次标记 ' + receipt.done + ' 封' : '请刷新核对处理结果');
    const row = receipt.unavailable > 0 ? el('p', { class: 'say-note', role: 'status' }, message) : sayDone(message);
    settleWith(card, row, ctx, 'done');
  });
  const mailTarget = {
    kind: 'mail',
    messageId: String(g.id || (Array.isArray(g.ids) ? g.ids[0] : '') || '').trim(),
    threadKey: String(g.thread_key || '').trim(),
    account: String(g.account || '').trim(),
    subject: cleanPreview(g.subject || g.action || ''),
    ids: Array.isArray(g.ids) ? g.ids.map((x) => String(x || '').trim()).filter(Boolean) : [],
  };
  add(card,
    eyebrow(el('span', {}, g.domain ? `来信 · ${g.domain}` : '来信'),
      days != null
        ? el(days <= 1 ? 'b' : 'span', {}, grouped ? '组内最早：' : '', dueWords(days, '截止'))
        : el('span', {}, '不急'),
      grouped ? el('span', { class: 'num' }, `${ids.length} 封`) : null),
    el('h3', { class: 'say-title' }, title),
    summary && summary !== title ? el('p', { class: 'say-did' }, summary) : null,
    el('div', { class: 'say-opts' }, btn(grouped ? `这 ${ids.length} 封都处理了` : '处理了', (e) => done(e.currentTarget), primary)),
    el('div', { class: 'say-more' },
      ctx.onOpenMail ? link('去邮箱看原信', () => ctx.onOpenMail(mailTarget)) : null,
      ctx.onAskNijika && g.can_draft_reply ? link('起草回信', () => ctx.onAskNijika({ area: '来信', title, prompt: `帮我拟这封信的回信草稿：${title}`, focusInput: true })) : null),
    error,
  );
  return card;
}

function promiseCard(p, primary, ctx) {
  const card = cardShell('promise', p);
  const error = errorLine();
  const run = runner(card, error, ctx);
  const days = p.in_days ?? null;
  const what = cleanPreview(p.what || '');
  const done = (b) => run(b, async () => {
    if (!isFixtureMode()) await post(`/api/c/promises/${p.id}`, { done: true });
    settleWith(card, sayDone(`做到了：${what}`, { sub: p.person ? `答应${p.person}的` : '' }), ctx, 'done');
  });
  add(card,
    eyebrow(el('span', {}, p.person ? `答应${p.person}的` : '你答应的'),
      days != null ? (days <= 1 ? el('b', {}, dueWords(days, '到期')) : el('span', {}, dueWords(days, '到期'))) : null),
    el('h3', { class: 'say-title' }, what),
    el('div', { class: 'say-opts' }, btn('做到了', (e) => done(e.currentTarget), primary)),
    el('div', { class: 'say-more' },
      ctx.onAskNijika ? link('协助准备', () => ctx.onAskNijika({ area: '约定', title: what, prompt: `帮我准备兑现：${what}`, focusInput: true })) : null),
    error,
  );
  return card;
}

function devCard(w, primary, ctx) {
  const card = cardShell('dev', w);
  const facts = awaitingHandoffFacts(w);
  const why = awaitingHandoffWhy(w);
  const changed = (w.changeNotes?.changed || []).filter(Boolean).slice(0, 2);
  card.classList.add('sp-decide-dev');
  add(card,
    // 停着的原因（有冲突、没上成、等你点头）在下面那行里说，这里不重复
    eyebrow(el('span', {}, '等你验收的改动'), w.project ? el('span', {}, w.project) : null),
    el('h3', { class: 'say-title' }, cleanPreview(w.taskTitle || w.title || '一份交回来的改动')),
    w.nijikaNote ? el('p', { class: 'say-did' }, cleanPreview(w.nijikaNote)) : null,
    changed.length ? el('ul', { class: 'sp-decide-changes' }, ...changed.map((t) => el('li', {}, t))) : null,
    facts ? el('p', { class: 'say-note' }, facts) : null,
    why ? el('p', { class: 'say-note sp-decide-why' }, why) : null,
    el('div', { class: 'say-opts' },
      el('button', { type: 'button', class: primary ? 'btn' : 'btn quiet', onclick: () => ctx.onOpenHandoff?.(w) }, '去看看再定', spIcon('chevronRight'))),
  );
  return card;
}

// ---------- 一列 ----------

/**
 * 「等你定」这一列：最要紧的在上，先摆开 SHOWN 张，其余收成「还有 N 件不急的」。
 * 定完的那一行留一会儿（能撤销），然后重新取数。正在等服务器回话、正在打字时不重画。
 */
export function createDecideBoard({ getQueue, refresh = () => {}, onCount = null, actions = {}, isStale = () => false, linger = LINGER_MS }) {
  const root = el('div', { class: 'say-board sp-decide-board' });
  const openIds = new Set();
  const settled = new Map();
  let restOpen = false;
  let busy = 0;
  let stale = false;

  const typing = () => {
    const a = document.activeElement;
    return Boolean(a && root.contains(a) && ['INPUT', 'TEXTAREA'].includes(a.tagName) && a.value);
  };
  const count = () => getQueue().filter((e) => !settled.has(e.id)).length;
  const following = new Set();   // 回答以后她在办、结果还没写回来的：那一行先不收

  function ctxFor(e, primary) {
    return {
      ...actions,
      primary,
      openIds,
      onBusy: (on) => { busy += on ? 1 : -1; if (!busy && stale) render(); },
      onSettled: (node, how) => {
        if (how === 'reworded') { refresh(); return; }
        settled.set(e.id, node);
        onCount?.(count());
        refresh();   // 马上重新取数，顶栏件数跟着变；这一行在原处多留一会儿
        const drop = () => {
          if (following.has(e.id)) return;
          if (settled.get(e.id) === node) { settled.delete(e.id); render(); onCount?.(count()); }
        };
        ctxRefs.set(e.id, drop);
        setTimeout(drop, linger);
      },
      onReopened: () => { settled.delete(e.id); refresh(); },
    };
  }

  const ctxRefs = new Map();   // id → 收起那一行的函数（她办完以后再收）
  const followFor = (e) => (runId, row) => {
    following.add(e.id);
    return followInto(row, runId, { itemId: e.data.id, onApproval: refresh }).finally(() => {
      following.delete(e.id);
      setTimeout(() => ctxRefs.get(e.id)?.(), linger);
    });
  };

  function draw(e, primary) {
    const hit = settled.get(e.id);
    if (hit) return hit;
    const ctx = ctxFor(e, primary);
    if (e.kind === 'say') {
      return sayCard(e.data, {
        primary,
        openIds,
        onReply: actions.onAskNijika ? (i) => actions.onAskNijika({ area: i.kind || '等你定', title: cleanPreview(i.title), focusInput: true }) : null,
        onOpenChat: actions.onOpenChat ? (_item, _run, thread, card) => actions.onOpenChat(thread, card) : null,
        onBusy: ctx.onBusy,
        onSettled: (node, _item, how) => ctx.onSettled(node, how),
        onReopened: ctx.onReopened,
        followRun: followFor(e),
      });
    }
    if (e.kind === 'ask') {
      return sayLoopCard(e.data, { primary, onBusy: ctx.onBusy, onSettled: (node, _c, how) => ctx.onSettled(node, how) });
    }
    if (e.kind === 'draft') return draftCard(e.data, primary, ctx);
    if (e.kind === 'mail') return mailCard(e.data, primary, ctx);
    if (e.kind === 'promise') return promiseCard(e.data, primary, ctx);
    if (e.kind === 'portrait') return portraitCard(e.data, primary, ctx);
    return devCard(e.data, primary, ctx);
  }

  function render() {
    if (busy || typing()) { stale = true; return; }
    stale = false;
    const all = getQueue();
    const live = new Set(all.map((e) => e.id));
    const staleNote = isStale() ? el('p', { class: 'say-error sp-decide-stale', role: 'status' }, '刚才没取到最新的，下面是上一次看到的。') : null;
    const gone = [...settled.entries()].filter(([id]) => !live.has(id)).map(([, node]) => node);
    if (!all.length && !gone.length) {
      root.replaceChildren(...(staleNote ? [staleNote] : []), el('div', { class: 'ui-empty sp-decide-empty' },
        el('p', {}, '现在没有要你定的事。'),
        el('p', { class: 'say-note' }, '要你拿主意的事都会先到这里。')));
      return;
    }
    const { top, rest } = splitShown(all);
    const fold = rest.length ? el('details', { class: 'ui-disclosure say-rest', open: restOpen || undefined },
      el('summary', {}, `还有 ${rest.length} 件不急的`),
      el('div', { class: 'say-rest-list' }, ...rest.map((e) => draw(e, false)))) : null;
    if (fold) fold.addEventListener('toggle', () => { restOpen = fold.open; });
    // 全列只有还没定的第一张的主动作是实心的（刚定完留着的那几行不算）
    root.replaceChildren(...(staleNote ? [staleNote] : []), ...gone, ...top.map((e, n) => draw(e, n === 0)), ...(fold ? [fold] : []));
  }

  return { root, render, count };
}

// ---------- 她办完的结果写回卡上 ----------

/** 她回复里的第一段话，去掉 Markdown 记号，最多 max 字。 */
export function firstLine(text, max = 140) {
  const plain = String(text || '')
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/[*_`#>]+/g, '')
    .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
    .split(/\n\s*\n/)
    .map((p) => p.replace(/\s+/g, ' ').trim())
    .find(Boolean) || '';
  return plain.length > max ? `${plain.slice(0, max - 1)}…` : plain;
}

/**
 * 回答以后她接着办的那一轮：等它跑完，把结果写回「已回答」那一行（2026-11-15）。
 * 原来只写「她接着办，结果在聊天里」，看结果还得去聊天里找。返回的 Promise 在写好以后结束。
 */
export function followInto(row, runId, { wait = waitRun, itemId, onApproval } = {}) {
  const host = row?.querySelector?.('.say-done-text') || row;
  const line = el('small', { class: 'say-follow', role: 'status' }, '她在办……');
  host?.append(line);
  let generation = 0;
  const show = (run, returning = false) => {
    if (run?.id !== runId) throw new Error('回执不匹配');
    const { text, tone } = finalText(run);
    const said = firstLine(text);
    const receipt = run.card_followup;
    const progress = receipt?.item_id === itemId && receipt?.line;
    if (returning && !progress) throw new Error('暂时无法核实');
    // Only an actual open approval from this turn can ask for a decision.
    const approval = run.items?.find(i => i.run_id === runId && i.status === 'open' &&
      run.inline_cards?.some(c => c.type === 'approval' && c.item_id === i.id));
    const decision = approval ? '这轮还有一项等你确认：' + cleanPreview(approval.title) : '';
    if (progress || decision) line.textContent = [progress, decision].filter(Boolean).join(' ');
    else if (tone === 'cancelled') line.textContent = '这轮回复已停止，已执行的操作不会自动撤销。';
    else if (tone === 'failed' || tone === 'blocked' || tone === 'empty' || !said) {
      line.textContent = '回答已保存，这轮没收到可核实的结果。';
    } else line.textContent = (tone === 'cut' ? '回复不完整：' : '小夏回复：') + said;
    if (approval && !returning) onApproval?.();  // 新的待定项可能晚于刚答完时那次取数
    line.classList.add(!progress && !decision && tone !== 'ok' ? 'is-bad' : 'is-done');
    if (!returning && progress) {
      const plan = host.querySelector('small:not(.say-follow)');
      if (plan) plan.textContent = plan.textContent.replace(/^接下来：/, '原计划：');
      rechecks.set(line, async () => {
        const current = ++generation;
        line.textContent = '正在核对进展……';
        line.classList.remove('is-done', 'is-bad');
        try {
          const updated = await api(`/api/butler/runs/${runId}`);
          if (current === generation) show(updated, true);
        } catch { if (current === generation) unavailable(); }
      });
    }
  };
  const unavailable = () => {
    line.textContent = '回答已保存，暂时查不到进展。';
    line.classList.add('is-bad');
  };
  return wait(runId).then(run => show(run)).catch(unavailable);
}

// Returning to the desk: only recheck still-mounted, previously verified replies.
const rechecks = new WeakMap();
export function recheckDeskReplies(root) {
  for (const line of root.querySelectorAll('.say-follow')) void rechecks.get(line)?.();
}

// ---------- 嵌在台面卡片里 ----------

/**
 * 台面主卡片关联了一件还在等你定的提案时，把那张定事卡的「做了什么 + 选项」嵌进去（2026-11-15）。
 * 设计约定：「点击拍板是去是留竟然是对话 我觉得这种就完全没有智能」。所以二选一的事就地给选项，点了就算定了，
 * 和顶栏「等你定」里是同一张卡、同一套逻辑；她问你一句话的，就地回一句，不跳对话。
 * 来源行和标题不画（台面卡片自己有她起的标题）；她做了什么、两种选法的后果收进「虹夏先做了的」。
 */
export function embedDecision(item, { primary = false, foldTitle = '已提前准备', openIds = null, onOpenChat = null, onSettled = null, onReopened = null, onFollow = null, onApproval = null } = {}) {
  return el('div', { class: 'say-board sp-decide-board sp-decide-embed' },
    sayCard(item, {
      primary,
      head: false,
      foldTitle,
      openIds,
      onOpenChat,
      onSettled: (node, it, how) => onSettled?.(node, it, how),
      onReopened: (it) => onReopened?.(it),
      // 她接着办的结果写回这张卡；台面据此先不收这张卡，等他看过结果自己点「做完了」
      followRun: (runId, row) => { const p = followInto(row, runId, { itemId: item.id, onApproval }); onFollow?.(p); return p; },
    }));
}

// ---------- 顶栏入口 + 浮层 ----------

/**
 * 顶栏「等你定 N」和点开的那一层。
 * getHandoffs()：台面数据里等你验收的改动；actions：onAskNijika、onOpenChat、onOpenMail、onOpenHandoff（都会先关掉这一层）。
 */
export function createDecideCenter({ getHandoffs = () => [], refreshHandoffs = null, actions = {}, poll = POLL_MS, onChange = null } = {}) {
  let data = null;
  let loading = null;
  let failed = false;          // 最近一次取数失败（规范 1：读不到就说读不到，不把件数假装刚刷新）
  let dialog = null;
  let board = null;
  let timer = null;
  let shownWhileOpen = [];
  const seen = readDecideSeen();

  const queue = () => buildDecideQueue(data || {}, getHandoffs() || []);
  const syncSeenFromStorage = () => {
    for (const k of readDecideSeen()) seen.add(k);
  };
  const acknowledgeKeys = (keys) => {
    const added = [];
    for (const raw of keys || []) {
      const k = String(raw || '').trim();
      if (k && !seen.has(k)) {
        seen.add(k);
        added.push(k);
      }
    }
    if (added.length) writeDecideSeen(added);
    return added;
  };
  const acknowledge = (entries = queue()) => {
    const list = Array.isArray(entries) ? entries : [];
    const keys = [];
    for (const e of list) {
      for (const k of decideItemKeys(e)) keys.push(k);
    }
    return acknowledgeKeys(keys);
  };
  const unseenEntries = (entries = queue()) => {
    syncSeenFromStorage();
    const list = Array.isArray(entries) ? entries : [];
    const unseen = filterUnseenDecideEntries(list, seen);
    // 命中同单/同线程/再送去重而被拦下的邮件组头，把其新 message_id 同步写入已看过，防止后续再进新信时沦为未见成员
    const suppressedHeadIds = [];
    for (const e of list) {
      if (e?.kind !== 'mail' || unseen.includes(e)) continue;
      const { headId } = mailEntryParts(e);
      if (headId && !seen.has(`mail:id:${headId}`)) suppressedHeadIds.push(`mail:id:${headId}`);
    }
    if (suppressedHeadIds.length) acknowledgeKeys(suppressedHeadIds);
    return unseen;
  };

  // api.open 可被外壳包装（说话中点开后清寄存）；顶栏也走同一入口（ref）
  const api = {
    pill: null,
    refresh: null,
    open: null,
    sync: null,
    start: null,
    stop: null,
    queue,
    findPending: null,
    acknowledge,
    acknowledgeKeys,
    unseenEntries,
    isInitialized: () => Boolean(data),
    isOpen: () => Boolean(dialog),
  };
  const badge = el('sup', { class: 'sp-top-badge num' }, '');
  const pill = el('button', {
    type: 'button',
    class: 'sp-top-pill is-quiet sp-decide-pill',
    style: 'display: none',
    'aria-label': '等你定的事',
    onclick: () => api.open?.(),
  }, spIcon('layers'), badge, el('span', {}, '等你定'));
  api.pill = pill;

  function syncPill() {
    const q = queue();
    const n = board ? board.count() : q.length;
    // 读不到且一件都没有：也露出入口，写明读不到（否则用户以为「0 件、刚刷新」）
    const showUnavailable = failed && !n && !data;
    pill.style.display = (n || showUnavailable) ? '' : 'none';
    badge.textContent = n ? String(n) : (showUnavailable ? '·' : '');
    pill.classList.toggle('is-hot', q.some((e) => e.hot));
    pill.classList.toggle('is-stale', failed);
    const { tip, kicker } = decideChromeText(q, { failed, unavailable: showUnavailable, count: n });
    pill.dataset.tip = tip;
    pill.setAttribute('aria-label', tip);
    const kickerEl = dialog?.dialog?.querySelector('.sp-dialog-titles .sp-pill-tag');
    if (kickerEl) kickerEl.textContent = kicker;
  }

  let again = false;
  async function refresh() {
    // 正在取的那一趟可能是点确认之前发出去的：记一笔，取完再取一趟，免得「已定」那行消失后旧数据把卡画回来
    if (loading) { again = true; return loading; }
    loading = (async () => {
      let lastOk = false;
      do {
        again = false;
        try {
          const [nextData] = await Promise.all([
            fetchDecide(),
            typeof refreshHandoffs === 'function' ? Promise.resolve(refreshHandoffs()).catch(() => {}) : null,
          ]);
          data = nextData;
          failed = false;
          lastOk = true;
        } catch {
          failed = true;   // 读不到就留着上一次的；第一次就读不到，入口照旧按待验收的改动算，并标明 unavailable
          lastOk = false;
        }
      } while (again);
      loading = null;
      if (dialog) {
        shownWhileOpen = queue();
        acknowledge(shownWhileOpen);
      }
      board?.render();
      syncPill();
      const count = board ? board.count() : queue().length;
      onChange?.({ ok: lastOk, initialized: Boolean(data), dialogOpen: Boolean(dialog), count });   // 台面主卡片关联的提案也跟着变（在这里定了，台面那张就收起来）
    })();
    return loading;
  }

  /** 还在等你定的那件提案（按编号）；还没取到数据时返回 undefined，取到了但已经不在待定里返回 null。 */
  function findPending(id) {
    if (!data) return undefined;
    return (data.pending || []).find((i) => String(i.id) === String(id)) || null;
  }

  const closeThen = (fn) => (...args) => { dialog?.close(); return fn?.(...args); };
  const boardActions = {
    onAskNijika: actions.onAskNijika ? closeThen(actions.onAskNijika) : null,
    onOpenChat: actions.onOpenChat ? closeThen(actions.onOpenChat) : null,
    onOpenMail: actions.onOpenMail ? closeThen(actions.onOpenMail) : null,
    onOpenHandoff: actions.onOpenHandoff ? closeThen(actions.onOpenHandoff) : null,
  };

  function open() {
    // 已开着：只刷新板子，别叠第二层（她又提一件时要立刻看见）（ref）
    if (dialog) {
      shownWhileOpen = queue();
      acknowledge(shownWhileOpen);
      board?.render();
      syncPill();
      refresh();
      return dialog;
    }
    shownWhileOpen = queue();
    acknowledge(shownWhileOpen);
    board = createDecideBoard({ getQueue: queue, refresh, onCount: () => syncPill(), actions: boardActions, isStale: () => failed });
    board.render();
    const n = board.count();
    const { kicker } = decideChromeText(queue(), { failed, unavailable: failed && !n && !data, count: n });
    dialog = mountModalDialog({
      title: '等你定',
      kicker,
      bodyNode: board.root,
      onClose: () => {
        // 关闭只收弹层并记为本地已看过（不标服务端处理），防止关窗后 refresh / 重连把同一事项再次弹出
        if (shownWhileOpen.length) acknowledge(shownWhileOpen);
        shownWhileOpen = [];
        dialog = null;
        board = null;
        syncPill();
        refresh();
      },
    });
    dialog.dialog.classList.add('sp-decide-dialog');
    refresh();
    return dialog;
  }

  function start() {
    stop();
    timer = setInterval(() => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
      if (dialog) return;   // 开着的时候不在背后换内容，关上会再取
      refresh();
    }, poll);
  }
  function stop() { if (timer) clearInterval(timer); timer = null; }

  api.refresh = refresh;
  api.open = open;
  api.close = () => { try { dialog?.close(); } catch { /* ignore */ } };
  api.sync = syncPill;
  api.start = start;
  api.stop = stop;
  api.findPending = findPending;

  return api;
}

/**
 * 「等你定」新增事项到达策略：按事项身份键去重，首轮成功拉取只记基线不误报；失败态不污染基线；
 * 后台来信/约定/画像只更新角标并轻提示一次，不强弹全屏层；对话中寄存带过期时间且仅对仍未看过的项生效。
 */
export function createDecideArrivalPolicy({
  decide,
  askedRecently,
  isConversing,
  onPresence = null,
  onToast = null,
  onPendingChange = null,
  pendingMs = 90_000,
  now = () => Date.now(),
} = {}) {
  let baselineReady = false;
  let pending = null; // { at, keys: Set<string> }

  const clearPending = ({ acknowledge = true } = {}) => {
    const cur = pending;
    pending = null;
    onPendingChange?.(false);
    // 切去别处、收起气泡、手动打开设置/搜索或超时放弃寄存时，一并记为已看过，防止下一次刷新在别页补弹全屏层（ref）
    if (acknowledge && cur?.keys?.size) decide?.acknowledgeKeys?.(cur.keys);
  };

  function handleChange(meta = {}) {
    if (meta && meta.ok === false) return;
    if (!decide?.isInitialized?.()) return;
    const currentQueue = decide.queue();
    if (!baselineReady) {
      baselineReady = true;
      decide.acknowledge(currentQueue);
      return;
    }
    const unseen = decide.unseenEntries(currentQueue);
    if (!unseen.length) return;
    if (meta?.dialogOpen || decide.isOpen()) {
      decide.acknowledge(unseen);
      return;
    }
    const autoOpenable = unseen.filter(shouldAutoOpenDecideEntry);
    const passiveOnly = unseen.filter((e) => !shouldAutoOpenDecideEntry(e));
    if (askedRecently?.() && autoOpenable.length && isConversing?.()) {
      if (passiveOnly.length) decide.acknowledge(passiveOnly);
      const prevKeys = pending?.keys || new Set();
      const freshAuto = autoOpenable.filter((e) => !decideItemKeys(e).some((k) => prevKeys.has(k)));
      if (!freshAuto.length) return;
      const mergedKeys = new Set(prevKeys);
      for (const e of freshAuto) {
        for (const k of decideItemKeys(e)) mergedKeys.add(k);
      }
      pending = { at: now(), keys: mergedKeys };
      onPendingChange?.(true);
      onPresence?.();
      return;
    }
    decide.acknowledge(unseen);
    onPresence?.();
    if (!askedRecently?.() || !autoOpenable.length) {
      onToast?.('有新的事等你定，在右上角');
    } else {
      try { decide.open(); } catch { /* ignore */ }
      onToast?.('有新的待确认事项');
    }
  }

  function flushPending() {
    const cur = pending;
    if (!cur) return;
    if (isConversing?.()) return;
    clearPending({ acknowledge: false });
    if (now() - cur.at > pendingMs) {
      decide?.acknowledgeKeys?.(cur.keys);
      return;
    }
    const stillUnseen = decide.unseenEntries().filter(
      (e) => shouldAutoOpenDecideEntry(e) && decideItemKeys(e).some((k) => cur.keys.has(k)),
    );
    decide?.acknowledgeKeys?.(cur.keys);
    if (!stillUnseen.length) return;
    decide.acknowledge(stillUnseen);
    try { decide.open(); } catch { /* ignore */ }
    onToast?.('你说话时她提了等你定的事');
  }

  return { handleChange, flushPending, clearPending, hasPending: () => Boolean(pending) };
}
