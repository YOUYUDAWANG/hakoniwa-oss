// 新空间对话的纯逻辑（不碰 DOM，node 可以直接测）。
// 2026-11-12：/api/butler/run 返回的是 {run: 编号}，旧代码把它当成对象读，取不到回复就落到写死的
// 「已经替你办妥啦！」，虹夏的真回复被丢掉。这里把「这一轮的编号」「跑着时显示什么」「跑完显示什么」分开，
// 并且不留假成功：没有回复就照实说没有，失败就说失败。

// 旧版附件、画桌图曾按原地址长期缓存。普通链接会绕过灯箱；仅展示时换一次缓存键，原消息不改。
/** @param {string} href */
export const attachmentHref = href =>
  /^\/api\/(?:chat\/files\/[\w-]+|atelier\/images\/[1-9]\d*\/image(?:\?thumb=1)?)$/.test(href)
    ? href + (href.includes('?') ? '&' : '?') + 'protected=09' : href;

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
 *  默认不列纯验收会话（2026-11-16 ref）；includeProbe=true 才保留。 */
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
  const indexOf = new Map(sorted.map((t, i) => [t, i]));
  const keyOf = (t) => t.id ?? `local:${indexOf.get(t) ?? 0}:${t.at}`;
  const first = sorted.find((t) => t.id === rootId) || sorted[0];
  const kids = new Map();
  sorted.forEach((t, i) => {
    if (t === first) return;
    const selfKey = keyOf(t);
    const candidate = t.parentId && ids.has(t.parentId) && t.parentId !== selfKey
      ? t.parentId
      : (i > 0 ? keyOf(sorted[i - 1]) : keyOf(first));
    const parent = candidate === selfKey ? keyOf(first) : candidate;
    if (!kids.has(parent)) kids.set(parent, []);
    kids.get(parent).push(t);
  });
  const path = [first];
  const visited = new Set([first]);
  first.branch = null;
  for (let cur = first, guard = 0; guard < 500; guard += 1) {
    const rawList = kids.get(keyOf(cur));
    const list = rawList?.filter((t) => !visited.has(t));
    if (!list?.length) break;
    const want = picks.get(keyOf(cur));
    const chosen = list.find((t) => t.id === want) || list[list.length - 1];
    chosen.branch = list.length > 1 ? { index: list.indexOf(chosen) + 1, total: list.length, ids: list.map((t) => t.id), parent: keyOf(cur) } : null;
    visited.add(chosen);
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
 *  很高的（占了舞台一半以上）、会滚动的、横向多列分栏、以及部分被压的多项列表容器会继续往里钻，
 *  只退真正被压到的子块；边缘轻擦或大部分露出在气泡外的巨块（如经济主图表、MV 画幅）绝不整块藏成空白。
 *  @param stage 舞台节点；box {top,bottom,left,right}；scrolls(node) 说这个节点自己会不会滚动 */
export function blocksUnder(stage, box, { stageHeight = 1, scrolls = () => false } = {}) {
  const hit = [];
  const boxW = Math.max(1, (box.right || 0) - (box.left || 0));
  const hasSideBySideKids = (node) => {
    const rects = [];
    for (const ch of node?.children || []) {
      const cr = ch?.getBoundingClientRect?.();
      if (!cr || cr.width < 8 || cr.height < 8) continue;
      for (const prev of rects) {
        const horizGap = cr.left >= prev.right - 4 || prev.left >= cr.right - 4;
        const vertOverlap = Math.min(cr.bottom, prev.bottom) - Math.max(cr.top, prev.top) > 16;
        if (horizGap && vertOverlap) return true;
      }
      rects.push(cr);
      if (rects.length >= 6) break;
    }
    return false;
  };
  const visit = (node, depth) => {
    for (const kid of node?.children || []) {
      const r = kid.getBoundingClientRect();
      // 不占位置的包装层（display: contents，宽高是 0）：往里找，别把里面的东西整个漏掉。
      // 听歌曲库左栏的导航就包在这样一层里，原来气泡压在「曲库 / 专辑 / 歌曲」上它们也不退（docs/ux-ledger.md U06）
      if ((r.height < 8 || r.width < 8)) {
        if (depth < 12 && kid.children?.length && r.height === 0 && r.width === 0) visit(kid, depth + 1);
        continue;
      }
      if (r.bottom <= box.top || r.top >= box.bottom || r.right <= box.left || r.left >= box.right) continue;   // 没被压到
      const ovW = Math.min(r.right, box.right) - Math.max(r.left, box.left);
      const ovH = Math.min(r.bottom, box.bottom) - Math.max(r.top, box.top);
      const kidsLen = kid.children?.length || 0;
      const tallContainer = r.height > stageHeight * 0.5;
      const splitContainer = kidsLen >= 2 && r.width > boxW * 1.15 && hasSideBySideKids(kid);
      const partialList = kidsLen >= 3 && r.height > Math.max(180, stageHeight * 0.25) && ovH < r.height * 0.65;
      const openUp = kidsLen > 0 && (
        tallContainer
        || (depth < 12 && (scrolls(kid) || splitContainer || partialList))
      );
      if (openUp) {
        visit(kid, depth + 1);
        continue;
      }
      // 不可再拆的巨型画幅/大图表卡（如 MV 视频框、经济页主图表）仅边角微擦或大部分露出时，不整块抹成空白
      const areaRatio = (ovW * ovH) / Math.max(1, r.width * r.height);
      const edgeGraze = r.height >= 240 && ovH < 18 && ovH / r.height < 0.08;
      const giantMostlyOutside = r.height > stageHeight * 0.38 && areaRatio < 0.35;
      if (edgeGraze || giantMostlyOutside) continue;
      hit.push(kid);
    }
  };
  visit(stage, 0);
  return hit;
}

// 两个对话入口共用同一张待定卡。只认本次读到的卡片，不从预览猜动作。
export function currentDecision(item, id) {
  if (item?.id !== id || !item.status) throw new Error('没能核对这张卡，请重新打开');
  return item;
}

export function decisionState(item) {
  if (item.status === 'failed' && (item.exec?.effect_state === 'unknown' || item.exec?.state === 'uncertain')) return 'uncertain';
  return item.status === 'accepted' && item.action?.type === 'inquire' ? 'answered' : item.status;
}

export function decisionLabel(state) {
  switch (state) {
    case 'uncertain': return '结果待核对';
    case 'failed': return '没办成';
    case 'partial': return '部分办成';
    case 'running': return '正在办';
    case 'later': return '以后再说';
    case 'answered': return '已回答';
    case 'accepted': return '已拍板';
    case 'rejected': return '已拒绝';
    case 'expired': case 'unclear': return '已收起';
    default: return '状态待核对';
  }
}

export function savedInquiryAnswer(item) {
  const answer = item?.action?.answer;
  return item && decisionState(item) === 'answered' && typeof answer === 'string' ? answer.trim() : '';
}

// 按钮只是意向。即使 HTTP 200，也要按回执区分延后、失败和已回答。
export function decisionReceipt(res, id, label) {
  const item = currentDecision(res?.item, id);
  const state = decisionState(item);
  const result = ['accepted', 'answered', 'rejected'].includes(state) ? (savedInquiryAnswer(item) || label) : '';
  let next = '';
  if (state === 'answered') {
    if (res.processing === 'not_started') next = '；后续未开始，不用重复回答';
    else if (res.processing === 'queued_offline') next = '；等待小夏上线后处理';
    else if (res.processing === 'failed') next = '；后续处理未完成，不用重复回答';
  }
  return {state, result, text: decisionLabel(state) + (result ? '：' + result : '') + next};
}


// 跨表单、气泡、整页，只用本人看见的选项文字做临时回显，不把选项的内部编号当答案。
export function ordinaryChoice(card) {
  return !card?.t3_target && !card?.relayed_consent_id;
}

export function visibleMultiChoice(options, values, ordinary) {
  return values.map((v) => {
    const option = options.find((o) => o?.value === v);
    if (!option) return v;
    const description = ordinary && typeof option.description === 'string' ? option.description.trim() : '';
    return description ? `${option.label}〔选项说明：${description}〕` : option.label || v;
  }).join('、');
}

export function boundedChoiceDisplay(text, limit, fallback) {
  return Array.from(text).length > limit ? fallback : text;
}
