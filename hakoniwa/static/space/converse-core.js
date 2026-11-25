// 新空间对话的纯逻辑（不碰 DOM，node 可以直接测）。
// 2026-11-12：/api/butler/run 返回的是 {run: 编号}，旧代码把它当成对象读，取不到回复就落到写死的
// 「已经替你办妥啦！」，助手的真回复被丢掉。这里把「这一轮的编号」「跑着时显示什么」「跑完显示什么」分开，
// 并且不留假成功：没有回复就照实说没有，失败就说失败。

/** 从 /api/butler/run 的返回里取这一轮的编号；取不到返回 null。 */
export function runIdOf(started) {
  const ok = (v) => Number.isInteger(v) && v > 0;
  if (ok(started)) return started;
  if (!started || typeof started !== 'object') return null;
  if (ok(started.run)) return started.run;
  if (started.run && typeof started.run === 'object' && ok(started.run.id)) return started.run.id;
  if (ok(started.id)) return started.id;
  return null;
}

// 兜底的、旧的黑话标签不拿来说「正在做什么」
const VAGUE_TOOL_LABELS = new Set(['处理记录', '处理了一下', '编排活态书桌与跨源卷宗', '调度工程执行手与核验回执', '撰写简报与投递书房制物']);

/** 她这一步在做什么（服务端给的人话标签，去掉「· 摘要」那半截）；说不清就返回空串。 */
export function toolNow(active) {
  const label = String(active?.label || '').split(' · ')[0].replace(/^正在/, '').replace(/[…。.]+$/, '').trim();
  if (!label || VAGUE_TOOL_LABELS.has(label) || !/[\u4e00-\u9fff]/.test(label)) return '';
  return label.slice(0, 24);
}

/** 执行中的模型文字可能只是工具前播报，不能冒充正式回答。
 * 等的时候说清她在做哪一步、已经查了几步（2026-11-15 体验审查：就地气泡 2 分半只有「正在想…」，
 * 看不出她在连查 16 个工具）。最近一步没做成时，这句先写明，不用等整轮结束，也不必点开步骤。
 * 和 plain_chat.nijika_status 同一句话。 */
export function liveText(run) {
  const answer = String(run?.live?.partial_text || '').trim();
  if (answer && ['responding', 'streaming'].includes(run?.live?.phase)) return answer;
  const log = Array.isArray(run?.tool_log) ? run.tool_log : [];
  const steps = log.length;
  const lastEntry = steps ? log[steps - 1] : null;
  const last = steps ? toolNow(lastEntry) : '';
  const failed = Boolean(lastEntry && typeof lastEntry === 'object' && lastEntry.ok === false);
  const showed = failed ? '' : last;
  const phase = run?.live?.phase;
  // 她调工具前说的那句（「我先看一下账本」）放在前面：等的时候看到的是她的话，不是一行状态
  const said = String(run?.live?.said || '').trim();
  const lead = said ? `${said}\n\n` : '';
  let head;
  if (phase === 'tool') {
    const now = toolNow(run?.live?.active_tool);
    head = now ? `正在${now}…` : '正在查证…';
  } else if (phase === 'responding') {
    head = '正在整理回复…';
  } else {
    head = '正在想…';
  }
  const tail = phase === 'responding' || !steps ? '' : `（${showed ? `刚${showed}，` : ''}已经查了 ${steps} 步）`;
  if (!failed) return `${lead}${head}${tail}`;
  const what = last ? `${last}没做成` : '这一步没做成';
  return `${lead}${what}，${head}${tail}`;
}

// 与 hakoniwa/brain/llm.py 的 PUBLIC_REPLY_UNAVAILABLE 同文：混入思考草稿时的占位，前端据此给出「再说一次」
export const PUBLIC_REPLY_UNAVAILABLE = '这段回复有问题，没显示，重新生成一次。';

/** 这一轮跑完：返回 {text, tone}。tone 是 'ok' | 'cut' | 'failed' | 'cancelled' | 'empty' | 'blocked'。 */
export function finalText(run) {
  const rawAnswer = String(run?.answer || '').trim();
  const answer = /^[(（]\s*empty\s*[)）]$/i.test(rawAnswer) ? '' : rawAnswer;   // 字面的「(empty)」等于没有回复
  const status = String(run?.status || '');
  const error = String(run?.error || '').trim();
  if (status === 'failed') {
    return { text: `这一轮没跑通：${error || '原因不明'}。你的话已经收到，可以再说一遍。`, tone: 'failed' };
  }
  if (status === 'cancelled') {
    return { text: answer || '这一轮已停止。已完成的操作不会自动撤销。', tone: 'cancelled' };
  }
  if (!answer) {
    return { text: '这一轮没留下回复，再问一遍。', tone: 'empty' };
  }
  // 服务端挡住的内部草稿：不是真回复，给「再说一次」，别让人干瞪着占位句
  if (answer === PUBLIC_REPLY_UNAVAILABLE || answer.includes('内部草稿，暂未展示')) {
    return { text: PUBLIC_REPLY_UNAVAILABLE, tone: 'blocked' };
  }
  if (status === 'done' && error) {
    return { text: `${answer}\n\n（${error}，上面的回答可能不完整。）`, tone: 'cut' };
  }
  return { text: answer, tone: 'ok' };
}

const OWNER_CHAT_JOBS = ['ask', 'intake', 'mentor'];

function ownerChatRows(rawTurns) {
  return (Array.isArray(rawTurns) ? rawTurns : [])
    // 只算你本人在网页上说的（trigger=owner）；别的 agent 经 MCP 问她的、定时任务跑的不算你的对话
    .filter((t) => t && Number.isInteger(t.id) && t.trigger === 'owner' && OWNER_CHAT_JOBS.includes(t.job)
      && (t.display_input || t.input || t.answer || (Array.isArray(t.attachments) && t.attachments.length)))
    .sort((a, b) => a.id - b.id);
}

function mapOwnerTurn(t) {
  const running = t.status === 'running';
  const shown = running ? { text: liveText(t), tone: 'pending' } : finalText(t);
  return {
    id: t.id,
    run: t,
    rootId: t.root_id || t.id,
    parentId: t.thread_id || null,   // 这一轮接在哪一轮后面；改某一句另开的分支就是同一个父亲的第二个孩子
    scope:t.chat_scope || null,
    focus:t.focus_context || null,
    said: String(t.display_input || t.input || '').trim(),
    reply: shown.text,
    tone: shown.tone,
    pending: running,
    attachments: (Array.isArray(t.attachments) ? t.attachments : []).map((a) => String(a?.name || '附件')).slice(0, 4),
    at: t.started_at || null,
  };
}

/** 侧栏临时占位：LLM 标题落地前用首句短标签；正式名走 chat_titles / thread_title。 */
export function shortThreadTitle(text, { max = 10, fallback = '新对话' } = {}) {
  const raw = String(text || '').replace(/\s+/g, ' ').trim();
  if (!raw) return fallback;
  const chars = [...raw];
  if (chars.length <= max) return raw;
  const marks = new Set(['，', '。', '、', '：', '；', '？', '！', ',', '.', ';', ':', '!', '?', ' ']);
  let end = max;
  for (let i = max - 1; i >= 2; i -= 1) {
    if (marks.has(chars[i])) { end = i; break; }
  }
  while (end > 0 && marks.has(chars[end - 1])) end -= 1;
  return chars.slice(0, Math.max(end, 2)).join('') || chars.slice(0, max).join('');
}

function threadTitle(turns) {
  const first = turns.find((t) => t.said) || turns[0];
  return shortThreadTitle(first?.said);
}

/** agent 借对话框验收的话（【验收】开头或旧验收话术），不当成用户本人的会话。 */
function isProbeSaid(text) {
  const s = String(text || '').trim();
  if (!s) return false;
  if (s.startsWith('【验收】')) return true;
  return /^(?:这是.{0,12}上线验收|做一个上线验收用的)|[a-z0-9]-acceptance-[a-z0-9]|printf chat-ui-ok/.test(s.slice(0, 400));
}

/** 按 root 分组的会话列表（新在前）。用户 2026-11-14：对话要管理，不能全局共用一个。
 *  archived：/api/butler 的 chat_archived（root id 字符串列表）；有则标 archived，侧栏进归档区。
 *  默认不列纯验收会话（2026-11-16 ）；includeProbe=true 才保留。 */
export function ownerThreads(rawTurns, { rootLimit = 40, titles = null, archived = null, includeProbe = false } = {}) {
  const archivedSet = new Set((archived || []).map((x) => String(x)));
  const groups = new Map();
  for (const t of ownerChatRows(rawTurns)) {
    const row = mapOwnerTurn(t);
    if (!groups.has(row.rootId)) groups.set(row.rootId, []);
    groups.get(row.rootId).push(row);
  }
  const threads = [...groups.entries()].map(([rootId, turns]) => ({
    rootId,
    lastId: turns[turns.length - 1].id,
    title: (titles && titles[rootId]) || threadTitle(turns),
    customTitle: Boolean(titles && titles[rootId]),
    archived: archivedSet.has(String(rootId)),
    turns,
    updatedAt: turns[turns.length - 1].at,
  })).filter((th) => {
    if (includeProbe || th.archived) return true;
    const userSaid = th.turns.map((t) => t.said).filter(Boolean);
    return !userSaid.length || !userSaid.every((s) => isProbeSaid(s));
  });
  threads.sort((a, b) => b.lastId - a.lastId);
  return threads.slice(0, rootLimit);
}

/** 一段对话里可能有分支（改了某一句另开的）：当前显示哪一条路。
 *  turns 是这段对话全部的轮；picks 是 Map(父轮编号 → 选中的孩子编号)，没选过的取最新的孩子。
 *  父轮找不到的（记录被截掉）接在前一轮后面，不让它们消失。返回 {turns: 路径上的轮, leafId}；
 *  路径上有兄弟分支的轮会带 branch: {index, total, ids, parent}（1 起算），没有就是 null。
 *  直接在原来的轮对象上写 branch，调用方能继续用同一个对象。 */
export function visiblePath(turns, { rootId = null, picks = new Map() } = {}) {
  const sorted = [...(turns || [])].sort((a, b) => (a.id ?? Infinity) - (b.id ?? Infinity));
  if (!sorted.length) return { turns: [], leafId: null };
  const ids = new Set(sorted.map((t) => t.id).filter(Boolean));
  const keyOf = (t) => t.id ?? `local:${t.at}`;
  const first = sorted.find((t) => t.id === rootId) || sorted[0];
  const kids = new Map();
  sorted.forEach((t, i) => {
    if (t === first) return;
    const parent = t.parentId && ids.has(t.parentId) ? t.parentId : (i > 0 ? keyOf(sorted[i - 1]) : keyOf(first));
    if (!kids.has(parent)) kids.set(parent, []);
    kids.get(parent).push(t);
  });
  const path = [first];
  first.branch = null;
  for (let cur = first, guard = 0; guard < 500; guard += 1) {
    const list = kids.get(keyOf(cur));
    if (!list?.length) break;
    const want = picks.get(keyOf(cur));
    const chosen = list.find((t) => t.id === want) || list[list.length - 1];
    chosen.branch = list.length > 1 ? { index: list.indexOf(chosen) + 1, total: list.length, ids: list.map((t) => t.id), parent: keyOf(cur) } : null;
    path.push(chosen);
    cur = chosen;
  }
  const withId = [...path].reverse().find((t) => t.id);
  return { turns: path, leafId: withId ? withId.id : null };
}

/** 从 /api/butler 的 turns 里取某一会话的最后几轮。rootId 缺省时跟最近一条所在会话；rootId 显式为 null 表示新会话（空）。 */
export function recentTurns(rawTurns, limit = 8, rootId = undefined) {
  if (rootId === null) return { threadId: null, rootId: null, turns: [] };
  const list = ownerChatRows(rawTurns);
  if (!list.length) return { threadId: null, rootId: null, turns: [] };
  const rootOf = (t) => t.root_id || t.id;
  const want = rootId != null ? rootId : rootOf(list[list.length - 1]);
  const same = list.filter((t) => rootOf(t) === want).slice(-limit);
  if (!same.length) return { threadId: null, rootId: want, turns: [] };
  const turns = [];
  for (const t of same) {
    const said = String(t.display_input || t.input || '').trim();
    if (said) turns.push({ role: 'user', text: said });
    if (t.status === 'running') turns.push({ role: 'nijika', text: liveText(t) });
    else turns.push({ role: 'nijika', text: finalText(t).text });
  }
  return { threadId: same[same.length - 1].id, rootId: want, turns };
}

/** 整页对话用：把 /api/butler 的 chat_turns 里你本人说的每一轮按时间排好。
 *  返回 [{id, rootId, said, reply, tone, pending, attachments:[名字], at}]；tone 多一种 'pending'（还在跑）。 */
export function ownerTurns(rawTurns, limit = 80) {
  return ownerChatRows(rawTurns).slice(-limit).map(mapOwnerTurn);
}

/** 与经典页 #/chat 共用：当前打开的是哪一条会话（'new' = 新开的空会话）。 */
export const ACTIVE_THREAD_KEY = 'nijika-active-thread';

export function readActiveRootId() {
  try {
    const raw = sessionStorage.getItem(ACTIVE_THREAD_KEY);
    if (raw === 'new') return null;
    if (raw && /^\d+$/.test(raw)) return Number(raw);
  } catch { /* ignore */ }
  return undefined;   // 还没选过：调用方再定默认
}

export function writeActiveRootId(rootId) {
  try {
    sessionStorage.setItem(ACTIVE_THREAD_KEY, rootId == null ? 'new' : String(rootId));
  } catch { /* ignore */ }
}

/** 等回复时告诉人已经等了多久：头几秒不说，之后说秒数，过了一分钟说分和秒。 */
export function waitedWords(ms) {
  const s = Math.floor(Math.max(0, Number(ms) || 0) / 1000);
  if (s < 5) return '';
  if (s < 60) return `已经 ${s} 秒`;
  return `已经 ${Math.floor(s / 60)} 分 ${s % 60} 秒`;
}

/** 气泡开着时，台面上哪几块真被「气泡 + 输入栏」这块矩形压到了（要退掉的）。
 *  只看有没有重叠：在输入栏下面的播放器、在气泡右边或上面的东西都不算。
 *  很高的（占了舞台一半以上，是一整栏）和自己会滚动的（歌词）往里再找，只退碰到的那几行；其余的碰到就整块退。
 *  @param stage 舞台节点；box {top,bottom,left,right}；scrolls(node) 说这个节点自己会不会滚动 */
export function blocksUnder(stage, box, { stageHeight = 1, scrolls = () => false } = {}) {
  const hit = [];
  const visit = (node, depth) => {
    for (const kid of node?.children || []) {
      const r = kid.getBoundingClientRect();
      // 不占位置的包装层（display: contents，宽高是 0）：往里找，别把里面的东西整个漏掉。
      // 听歌曲库左栏的导航就包在这样一层里，原来气泡压在「曲库 / 专辑 / 歌曲」上它们也不退（docs/ux-ledger.md U06）
      if ((r.height < 8 || r.width < 8)) {
        if (depth < 6 && kid.children?.length && r.height === 0 && r.width === 0) visit(kid, depth + 1);
        continue;
      }
      if (r.bottom <= box.top || r.top >= box.bottom || r.right <= box.left || r.left >= box.right) continue;   // 没被压到
      const openUp = depth < 6 && kid.children?.length > 0 && (r.height > stageHeight * 0.5 || scrolls(kid));
      if (openUp) visit(kid, depth + 1);
      else hit.push(kid);
    }
  };
  visit(stage, 0);
  return hit;
}
