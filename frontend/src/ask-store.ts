// 新对话页的状态：会话列表、每段对话的消息树、虹夏正在答的那一轮。
// 界面只读快照、调方法；和服务端怎么对话都收在这里。
import { ApiError, OFFLINE_WORDS, ResumeHeaderTimeout, chatApi, readEvents } from './ask-api';
import { ordinaryChoice } from '../../hakoniwa/static/space/converse-core.js';
import type { DefaultModelMeta, Effort, Mark, Msg, OpItem, Part, Step, StreamEvent, ThreadInfo, UploadedFile } from './ask-api';

/** 树上的一条消息。key 从本地先画出来到服务端落库都不变，界面不会因为换了编号重画一遍。 */
export type Node = {
  key: string;
  id: number | null;            // 服务端编号；还没拿到时是 null
  parentKey: string | null;
  dispatchCheck?: string;
  cardFollowup?: string;  // 只随服务端这一次核对显示，不进开屏缓存
  rawParentId?: number | null;  // 分页窗口顶部的父消息若尚未加载，记下原始 parent_id 以便加载更早消息后重连
  role: 'user' | 'assistant';
  model: string;                // 她答这一条时用的模型
  parts: Part[];
  status: Msg['status'];
  error: string;
  createdAt: Date;
  awaitingServer?: boolean;
  hasTime?: boolean;            // 是否有真实时间戳（区分夹具假消息与真实落库消息）
  /** 虹夏还在答的时候：实时思考、调工具前说的那句、多拍播报、在做哪一步、做过的步骤、你插的话、她已经做了什么。 */
  live?: {thinking?: string; said: string; beats?: string[]; status: string; steps: Step[]; steers: string[]; ops: Part[]};
  note?: string;                // 一句过程话，比如「连接断了，正在重连…」
  /** 失败后「重试」做什么：resend 原话再发一次（没送到）；sync 回服务端对一遍（送到了但没收完）；没有就是重新生成 */
  retry?: 'resend' | 'sync';
  draft?: OutgoingDraft;   // resend 用
  mark?: Mark | null;           // 他在她这句话上点的：懂我 / 没懂 / 别发这种
  author?: string;              // 钥匙说的话，例如 agent:grokbot
};

export type ThreadView = {
  persona?: {id: string; name: string};
  uid: string;                  // 这段对话在本页的稳定标识（新对话落库前后不变），界面按它整段重挂
  id: number | null;            // 服务端编号；null = 还没发过话的新对话
  nodes: Node[];                // 整棵树，父在前
  headKey: string | null;       // 当前看的这条路的最后一条
  loading: boolean;
  hasMore: boolean;             // 是否还有更早的历史消息可按需加载
  loadingEarlier: boolean;
  error: string;                // 这段对话没取到时的一句话
  running: boolean;
  receiptEpoch?: number;
  pendingFollowup?: boolean;    // 后台潜意识查办中，稍后自动追发第二条消息
  voiceEligible?: boolean;      // 已核验属于本人私聊且未归档的小夏对话（门禁耳机语音入口）
  threadInfo?: ThreadInfo;      // 当前对话元信息（含 task 次对话专才/状态/交付物）
};

/** 从别的页面带进整页对话的那一页（计划阶段 2.2/2.6）：输入框上一个「在看：日历 11-18」，能去掉。
 * 带着它发的那一句照旧按页面话题隔离（用户 11-16：「同一段，那句照旧隔离」），所以一定要看得见、能去掉。 */
type OutgoingDraft = {text: string; files: UploadedFile[]; page?: {focus: Topic['focus']; scope: Topic['scope']; kit_snapshot?: unknown}};

type AnsweredCard = {itemId: number; messageId: number; answer: string; title: string};
export type Topic = {working?: boolean; cardHead?: string; readKitSnapshot?: () => unknown; label: string; focus: Record<string, unknown>; scope: {area: string; object: string}};

export type AskSnapshot = {
  threads: ThreadInfo[];
  threadsState: 'loading' | 'ready' | 'failed';
  more: boolean;
  query: string;
  searching: boolean;
  archived: ThreadInfo[] | null;   // null = 还没展开看过
  archivedMore: boolean;
  active: ThreadView;
  models: string[];
  modelsState: 'loading' | 'ready' | 'partial' | 'failed';   // partial：网关的列表没取到，只有默认的那一个
  defaultModel: string;
  defaultMeta: DefaultModelMeta | null;
  draft: string | null;         // 从别处带进来、还没放进输入框的字（台面气泡的「整页」）；输入框拿走后是 null
  draftFiles: UploadedFile[];   // 从台面气泡无缝带进来的已上传附件
  model: string;
  effort: Effort;               // 思考挡位：auto 自动 / fast 快答 / deep 深想
  away: string;   // 她不在线时那一行字；在线是空串
  localOffline: boolean;   // 本机网络已断开或连不上箱庭（优先于远端 away 排队提示）
  cardCheck?: 'pending' | 'unresolved';
  topic: Topic | null;
  pinned: ThreadInfo[];   // 顶置唯一常驻主对话：「虹夏」（pin='main'）
  pageActive: boolean;    // 当前是否停留在对话页（切走时暂停后台空轮询）
};

type ThreadData = {
  persona?: ThreadView['persona'];
  uid: string;
  id: number | null;
  nodes: Map<string, Node>;
  picks: Map<string, string>;   // 父 key（根是 ''）→ 当前选的那个孩子
  loaded: boolean;
  loading: boolean;
  hasMore: boolean;
  loadingEarlier: boolean;
  earliestId: number | null;
  error: string;
  receiptEpoch?: number;
  pendingFollowup?: boolean;
  presentationPending?: boolean;
  voiceEligible?: boolean;
  threadInfo?: ThreadInfo;
  syncAbort?: AbortController | null;
  syncStartedAt?: number;
};

type Run = {
  data: ThreadData;
  key: string;                  // 正在生成的那条回复
  abort: AbortController;
  seq: number;                  // 收到的最后一个事件号，断了从这里接
  userKey?: string;             // 这一轮本地先画的那句话
  checkFinal?: () => Promise<void>;      // 回到前台时只读核对这条已编号的回复
  stopWanted?: boolean;         // 还没拿到编号就点了停止：拿到后补发
  fromStart?: boolean;          // 从头接（after=0）：第一段增量来之前先清掉已有的半截文字，不然会重复
};

const THREAD_KEY = 'hk.ask.thread';
const EFFORT_KEY = 'hk.ask.effort';
const DRAFTS_KEY = 'hk.ask.drafts';
const DRAFT_MAX = 20;
const PAGE_MSG_LIMIT = 120;
const draftKeyOf = (id: number | null) => (id == null ? 'new' : `t${id}`);
function saveFallbackDraft(id: number | null, text: string) {
  const clean = text.trim();
  if (!clean) return;
  try {
    const raw = JSON.parse(localStorage.getItem(DRAFTS_KEY) || '[]');
    const list: Array<[string, string]> = Array.isArray(raw)
      ? raw.filter((x): x is [string, string] => Array.isArray(x) && typeof x[0] === 'string' && typeof x[1] === 'string')
      : [];
    const key = draftKeyOf(id);
    if (list.some(([k, v]) => k === key && v.trim())) return; // 已有更新的草稿，不覆盖
    const next: Array<[string, string]> = [[key, text] as [string, string], ...list.filter(([k]) => k !== key)].slice(0, DRAFT_MAX);
    localStorage.setItem(DRAFTS_KEY, JSON.stringify(next));
  } catch { /* 无痕窗口或存满：忽略 */ }
}
function clearMatchingFallbackDraft(id: number | null, text: string) {
  try {
    const raw = JSON.parse(localStorage.getItem(DRAFTS_KEY) || '[]');
    if (!Array.isArray(raw)) return;
    const key = draftKeyOf(id);
    const next = raw.filter((x) => !(Array.isArray(x) && x[0] === key && x[1] === text));
    if (next.length !== raw.length) {
      if (next.length) localStorage.setItem(DRAFTS_KEY, JSON.stringify(next));
      else localStorage.removeItem(DRAFTS_KEY);
    }
  } catch { /* ignore */ }
}
// 这一页最后一次由他自己定下「看哪一段」的时刻（点开一段、点新对话、在这里发话）。比它更晚他在气泡里说过话，
// 这一页就跟到那一段去（两个入口认同一个「当前这一段」，2026-11-22）；他自己后点开的不被抢走
const THREAD_AT_KEY = 'hk.ask.thread.at';
const pickedNow = () => remember(THREAD_AT_KEY, String(Date.now()));
const readEffort = (): Effort => {
  const raw = recall(EFFORT_KEY);
  return raw === 'fast' || raw === 'deep' ? raw : 'auto';
};
// 这一页早先的版本在本机记过「上次用的模型」和「虹夏开关」：现在她用哪个模型只有服务端设置里那一份，开关也没有了。start() 里把旧的清掉
const STALE_KEYS = ['hk.ask.model', 'hk.ask.nijika'];
const BOOT_CACHE_KEY = 'hk.ask.cache.v1';
const BOOT_CACHE_TTL_MS = 7 * 24 * 3600_000;
const BOOT_CACHE_MAX_BYTES = 180_000;
const RETRY_MS = [1000, 2000, 4000];

type BootCache = {
  v: 1;
  at: number;
  pinned: ThreadInfo[];
  threads: ThreadInfo[];
  model: string;
  defaultModel: string;
  defaultMeta: DefaultModelMeta | null;
  active?: {
    id: number;
    hasMore: boolean;
    earliestId: number | null;
    messages: Msg[];
  };
};

function readBootCache(): BootCache | null {
  try {
    const raw = localStorage.getItem(BOOT_CACHE_KEY);
    if (!raw) return null;
    const obj = JSON.parse(raw) as Partial<BootCache> | null;
    if (!obj || obj.v !== 1 || typeof obj.at !== 'number' || Date.now() - obj.at > BOOT_CACHE_TTL_MS) return null;
    return {
      v: 1,
      at: obj.at,
      pinned: Array.isArray(obj.pinned) ? obj.pinned : [],
      threads: Array.isArray(obj.threads) ? obj.threads : [],
      model: typeof obj.model === 'string' ? obj.model : '',
      defaultModel: typeof obj.defaultModel === 'string' ? obj.defaultModel : '',
      defaultMeta: obj.defaultMeta ?? null,
      ...(obj.active && typeof obj.active.id === 'number' && Array.isArray(obj.active.messages) ? {active: obj.active} : {}),
    };
  } catch { return null; }
}

function clearBootCache() {
  try { localStorage.removeItem(BOOT_CACHE_KEY); } catch { /* ignore */ }
}

const remember = (key: string, value: string | null) => {
  try { if (value == null) localStorage.removeItem(key); else localStorage.setItem(key, value); } catch { /* 隐私模式下记不住就算了 */ }
};
const recall = (key: string) => { try { return localStorage.getItem(key); } catch { return null; } };
const sleep = (ms: number, signal: AbortSignal) => new Promise<void>((resolve) => {
  const timer = setTimeout(resolve, ms);
  signal.addEventListener('abort', () => { clearTimeout(timer); resolve(); }, {once: true});
});

export const textOf = (parts: Part[]) => parts.filter((p): p is {type: 'text'; text: string} => p.type === 'text').map(p => p.text).join('');

export function createAskStore({toast = (_msg: string, _kind?: string) => {}, onRunFinished = (_parts?: Part[]) => {}, pins = false}: {
  toast?: (msg: string, kind?: string) => void;
  /** 常驻对话（计划阶段 2.5）：列表顶上单独一组 */
  pins?: boolean;
  /** 她答完一轮：带上这一轮的部件（goto 等），壳可「说了就能看见」；撤销时不带 parts */
  onRunFinished?: (parts?: Part[]) => void;
} = {}) {
  let seq = 0;
  const nextKey = (prefix: string) => `${prefix}${++seq}`;
  const listeners = new Set<() => void>();

  let threads: ThreadInfo[] = [];
  let pinned: ThreadInfo[] = [];
  let threadsState: AskSnapshot['threadsState'] = 'loading';
  let more = false;
  let query = '';
  let searching = false;
  let archived: ThreadInfo[] | null = null;
  let archiveCursor: ThreadInfo | undefined;
  let archiveAbort: AbortController | undefined;
  let models: string[] = [];
  let modelsState: AskSnapshot['modelsState'] = 'loading';
  let defaultModel = '';
  let defaultMeta: DefaultModelMeta | null = null;
  let away = '';
  let localOffline = typeof navigator !== 'undefined' && navigator.onLine === false;
  const markNetOk = () => {
    if (localOffline && (typeof navigator === 'undefined' || navigator.onLine !== false)) {
      localOffline = false;
    }
  };
  const isLocalNetError = (e: any) =>
    (typeof navigator !== 'undefined' && navigator.onLine === false) || e?.message === OFFLINE_WORDS;
  // 打开过的那段什么时候看的：列表刷新拿回来的「未读」要是早于这个时刻，是服务端清标记之前取的旧状态，不算（2026-11-16 线上验收看到）
  const seenAt = new Map<number, number>();
  const seenNow = (list: ThreadInfo[]) => list.map(t => (t.unread && (seenAt.get(t.id) ?? 0) >= Date.parse(t.updated_at || '') ? {...t, unread: false} : t));
  let awayTimer: ReturnType<typeof setInterval> | undefined;
  let followupTimer: ReturnType<typeof setTimeout> | undefined;
  let followupTicks = 0;
  let model = '';       // 胶囊里现在显示的：她用哪个模型。真源是服务端设置里的「虹夏对话模型」，这里不另记一份
  let picked = false;   // 刚在胶囊里换过、还没随一句话发出去（发出去时服务端才把它存成她的对话模型）
  let effort: Effort = readEffort();
  let draft: string | null = null;
  let draftFiles: UploadedFile[] = [];
  let topic: Topic | null = null;
  let explicitBlank = false;   // 用户主动点了「+ 新开话题」时留在新次对话，不被默认主对话覆盖
  let rejectedCard = -1;
  let checkingCard = -1;       // 只在核对本次显式卡片期间，暂停自动选择默认对话
  let explicitOpenSeq = 0;     // 显式打开某段（含气泡「整页」交接）的序号，避免并发 adoptCurrent 覆盖回去
  let pageActive = true;       // 当前是否在对话页（切走时暂停后台空轮询）
  let listAbort: AbortController | null = null;
  let listStartedAt = 0;
  let modelsAbort: AbortController | null = null;
  let herAbort: AbortController | null = null;
  let disposed = false;

  // 迟到的插话拒绝：本人已改写输入框时才暂留原稿。只在本实例，不进消息、启动缓存或草稿箱。
  let steerEpoch = 0;
  let retained: Array<{uid: string; id: number; text: string; priorCount: number}> = [];
  const steerCount = (node: Node, text: string) => node.live
    ? node.live.steers.filter(t => t === text).length
    : node.parts.filter(p => p.type === 'steer' && p.text === text).length;
  function forgetSteers() {
    if (topic?.cardHead) topic = null;
    steerEpoch++;
    retained = [];
  }
  function localSteers(node: Node) {
    if (!pageActive || !node.id || active.nodes.get(node.key)?.id !== node.id) return [];
    // 只在这轮可读的同文原话确实增加时省去副本；前一次说过同一句不算。
    return retained.filter(s => s.uid === active.uid && s.id === node.id
      && steerCount(node, s.text.trim()) <= s.priorCount).map(s => s.text);
  }
  const cache = new Map<number, ThreadData>();   // 打开过的对话留在内存里，切回来不用等
  const runs = new Map<ThreadData, Run>();
  const following = new Set<Run>();   // 还开着的流（含回复已结束、在等标题的），离开时一并关掉
  const blank = (): ThreadData => ({
    uid: nextKey('t'), id: null, nodes: new Map(), picks: new Map(),
    loaded: true, loading: false, hasMore: false, loadingEarlier: false, earliestId: null, error: '',
  });
  let active: ThreadData = blank();

  // ---- 快照 ----
  const childrenOf = (data: ThreadData, parentKey: string | null) => {
    const out: Node[] = [];
    for (const n of data.nodes.values()) if (n.parentKey === parentKey) out.push(n);
    return out;
  };
  /** 从给定节点往下走默认路径到叶子：未手动选分支时沿叶子编号最新的一支走，不因旧旁支截断新消息与图片 */
  const walkLeaf = (data: ThreadData, startKey: string): Node => {
    let cur = data.nodes.get(startKey)!;
    for (;;) {
      const kids = childrenOf(data, cur.key);
      if (!kids.length) return cur;
      const picked = data.picks.get(cur.key);
      const chosen = kids.find(k => k.key === picked);
      if (chosen) { cur = chosen; continue; }
      if (kids.length === 1) { cur = kids[0]; continue; }
      let bestLeaf = walkLeaf(data, kids[0].key);
      let bestRank = bestLeaf.id ?? Number.MAX_SAFE_INTEGER;
      for (let i = 1; i < kids.length; i++) {
        const leaf = walkLeaf(data, kids[i].key);
        const rank = leaf.id ?? Number.MAX_SAFE_INTEGER;
        if (rank >= bestRank) { bestLeaf = leaf; bestRank = rank; }
      }
      return bestLeaf;
    }
  };
  /** 当前看的这条路：每一层用选过的那个孩子；顶层未选且分页截断产生多个假根时，跟到叶子消息编号最新的一支（不误跳旧旁支） */
  const headOf = (data: ThreadData): string | null => {
    const roots = childrenOf(data, null);
    if (!roots.length) return null;
    const pickedRoot = data.picks.get('');
    const chosenRoot = roots.find(r => r.key === pickedRoot);
    if (chosenRoot) return walkLeaf(data, chosenRoot.key).key;
    if (roots.length === 1) return walkLeaf(data, roots[0].key).key;
    let bestLeaf = walkLeaf(data, roots[0].key);
    let bestRank = bestLeaf.id ?? Number.MAX_SAFE_INTEGER;
    for (let i = 1; i < roots.length; i++) {
      const leaf = walkLeaf(data, roots[i].key);
      const rank = leaf.id ?? Number.MAX_SAFE_INTEGER;
      if (rank >= bestRank) { bestLeaf = leaf; bestRank = rank; }
    }
    return bestLeaf.key;
  };
  let snapshot: AskSnapshot;
  // 消息没变时沿用同一个数组：列表、模型这些别的变化不该让整棵消息树重新对一遍
  let lastNodes: Node[] = [];
  let lastUid = '';
  const nodesOf = (data: ThreadData) => {
    const next = [...data.nodes.values()];
    if (data.uid === lastUid && next.length === lastNodes.length && next.every((n, i) => n === lastNodes[i])) return lastNodes;
    lastUid = data.uid;
    lastNodes = next;
    return next;
  };
  const cardCheck = () => checkingCard === explicitOpenSeq ? 'pending' : rejectedCard === explicitOpenSeq ? 'unresolved' : undefined;
  const build = (): AskSnapshot => ({
    cardCheck: cardCheck(),
    threads, threadsState, more, query, searching, archived, archivedMore: Boolean(archiveCursor), models, modelsState, defaultModel, defaultMeta, model, effort, draft, draftFiles, away, localOffline, topic, pinned, pageActive,
    active: {
      uid: active.uid, id: active.id, persona: active.persona, nodes: nodesOf(active), headKey: headOf(active),
      loading: active.loading, hasMore: active.hasMore, loadingEarlier: active.loadingEarlier,
      receiptEpoch: active.receiptEpoch, error: active.error, running: runs.has(active), pendingFollowup: Boolean(active.pendingFollowup),
      voiceEligible: Boolean(active.voiceEligible),
      threadInfo: active.threadInfo,
    },
  });
  snapshot = build();
  const emit = () => {
    if (disposed) return;
    // 网络恢复不等于这条回复有新进展。标在已收妥的原轮，切走再回来仍等它自己的快照或终态清除。
    if (localOffline && !snapshot.localOffline) {
      for (const {data, key} of runs.values()) {
        const reply = data.nodes.get(key);
        if (reply?.status === 'streaming' && reply.id != null && !reply.note) {
          patchNode(data, key, {note: '已确认送达，进度待核对。'});
        }
      }
    }
    snapshot = build();
    // 切支、重新生成、其他设备发来新一轮，都不能把尚未发出的引用移到另一个落点。
    if (topic?.cardHead && topic.cardHead !== snapshot.active.headKey) snapshot.topic = topic = null;
    listeners.forEach(fn => fn());
  };

  const patchNode = (data: ThreadData, key: string, patch: Partial<Node>) => {
    const cur = data.nodes.get(key);
    if (cur) data.nodes.set(key, {...cur, ...patch});
  };
  const keyOfId = (data: ThreadData, id: number | null) => {
    if (id == null) return null;
    for (const n of data.nodes.values()) if (n.id === id) return n.key;
    return String(id);
  };
  const fromMsg = (data: ThreadData, m: Msg, key = keyOfId(data, m.id)!): Node => ({
    key, id: m.id, parentKey: keyOfId(data, m.parent_id), rawParentId: m.parent_id, role: m.role, model: m.model || '',
    parts: Array.isArray(m.parts) ? m.parts : [], status: m.status, error: m.error || '',
    createdAt: m.created_at ? new Date(m.created_at) : new Date(),
    hasTime: Boolean(m.created_at),
    ...(m.mark ? {mark: m.mark} : {}),
    ...(m.dispatch_check ? {dispatchCheck: m.dispatch_check} : {}),
    ...(m.card_followup ? {cardFollowup: m.card_followup} : {}),
    ...(m.author ? {author: m.author} : {}),
  });

  // ---- 会话列表 ----
  const upsertThread = (t: ThreadInfo, {toTop = false} = {}) => {
    if (t.thread_kind === 'task') {
      threads = threads.filter(x => x.id !== t.id);
      return;
    }
    if (pins && t.pin) {
      if (t.archived) {
        pinned = pinned.filter(x => x.id !== t.id);
        if (archived) archived = [t, ...archived.filter(x => x.id !== t.id)];
      } else {
        if (archived) archived = archived.filter(x => x.id !== t.id);
        pinned = pinned.some(x => x.id === t.id)
          ? pinned.map(x => (x.id === t.id ? {...x, ...t} : x))
          : [...pinned, t];
      }
      return;
    }   // 常驻主对话与自定义常驻频道留在 pinned，归档时移入已归档
    if (t.archived) {
      threads = threads.filter(x => x.id !== t.id);
      if (archived) archived = [t, ...archived.filter(x => x.id !== t.id)];
      return;
    }
    if (archived) archived = archived.filter(x => x.id !== t.id);
    const at = threads.findIndex(x => x.id === t.id);
    if (at < 0) threads = [t, ...threads];
    else if (toTop) threads = [t, ...threads.filter(x => x.id !== t.id)];
    else threads = threads.map(x => (x.id === t.id ? t : x));
  };
  const touchThread = (id: number, patch: Partial<ThreadInfo>, opts?: {toTop?: boolean}) => {
    if (patch.thread_kind === 'task' || (active.id === id && active.threadInfo?.thread_kind === 'task') || cache.get(id)?.threadInfo?.thread_kind === 'task') {
      threads = threads.filter(x => x.id !== id);
      return;
    }
    const cur = threads.find(x => x.id === id) ?? archived?.find(x => x.id === id);
    upsertThread({...(cur ?? {id, title: ''}), ...patch}, opts);
  };

  const toCachedMsg = (n: Node): Msg | null => {
    if (n.id == null || n.status === 'streaming') return null;
    return {
      id: n.id,
      parent_id: n.rawParentId ?? null,
      role: n.role,
      model: n.model || undefined,
      parts: n.parts,
      status: n.status,
      error: n.error || undefined,
      created_at: n.hasTime ? n.createdAt.toISOString() : undefined,
      mark: n.mark ?? undefined,
    };
  };

  function saveBootCache() {
    if (disposed || query) return;
    const base: BootCache = {
      v: 1,
      at: Date.now(),
      pinned: pinned.slice(0, 24),
      threads: threads.slice(0, 30),
      model,
      defaultModel,
      defaultMeta,
    };
    const buildPayload = (msgCap: number): BootCache => {
      if (active.id == null || !active.nodes.size) return base;
      const msgs = [...active.nodes.values()].map(toCachedMsg).filter((m): m is Msg => m !== null).slice(-msgCap);
      if (!msgs.length) return base;
      return {...base, active: {id: active.id, hasMore: active.hasMore, earliestId: active.earliestId, messages: msgs}};
    };
    try {
      for (const cap of [40, 16, 0]) {
        const raw = JSON.stringify(cap > 0 ? buildPayload(cap) : base);
        if (raw.length <= BOOT_CACHE_MAX_BYTES || cap === 0) {
          localStorage.setItem(BOOT_CACHE_KEY, raw);
          break;
        }
      }
    } catch { /* 无痕窗口或存满：忽略 */ }
  }

  function hydrateThreadFromMessages(id: number, msgs: Msg[], hasMore: boolean, earliestId: number | null): ThreadData {
    const data: ThreadData = {
      uid: nextKey('t'), id, nodes: new Map(), picks: new Map(),
      loaded: false, loading: false, hasMore, loadingEarlier: false, earliestId, error: '',
    };
    const sorted = [...msgs].sort((a, b) => a.id - b.id);
    const keyById = new Map<number, string>();
    for (const m of sorted) keyById.set(m.id, String(m.id));
    for (const m of sorted) {
      const key = keyById.get(m.id)!;
      const pKey = m.parent_id == null || !keyById.has(m.parent_id) ? null : keyById.get(m.parent_id)!;
      data.nodes.set(key, {...fromMsg(data, m, key), parentKey: pKey, rawParentId: m.parent_id, awaitingServer: true});
    }
    cache.set(id, data);
    return data;
  }

  async function loadThreads({silent = false} = {}) {
    listAbort?.abort();
    const ctl = (listAbort = new AbortController());
    listStartedAt = Date.now();
    if (!silent && !threads.length && !pinned.length) threadsState = 'loading';
    if (query) searching = true;
    emit();
    try {
      const got = await chatApi.threads({q: query || undefined, pins: pins && !query, signal: ctl.signal});
      if (ctl.signal.aborted || listAbort !== ctl) return;
      markNetOk();
      threads = seenNow(got.threads || []);
      if (got.pinned) {
        pinned = seenNow(got.pinned);
        const mainPin = pinned.find(t => t.pin === 'main') ?? pinned[0];
        if (chatVisible() && mainPin && checkingCard !== explicitOpenSeq && active.id == null && !active.nodes.size && !explicitBlank && !runs.has(active) && !draft && !draftFiles.length) {
          open(mainPin.id, {userPicked: false});
        }
      }
      more = Boolean(got.more);
      threadsState = 'ready';
      saveBootCache();
    } catch (e: any) {
      if (e?.name === 'AbortError' || listAbort !== ctl) return;
      if (isLocalNetError(e)) localOffline = true;
      if (e?.status === 401 || e?.status === 403) { forgetSteers(); emit(); }
      if (e?.status === 401) {
        clearBootCache();
        hideArchived();
        threads = [];
        pinned = [];
      }
      if (!threads.length && !pinned.length) threadsState = 'failed';
      // 网关短暂重启/更新（offline）不弹「箱庭正在更新」小红条骚扰用户
      if (!silent && !e?.offline) toast(`对话列表没取到：${e.message}`, 'error');
    } finally {
      if (listAbort === ctl) { searching = false; listAbort = null; listStartedAt = 0; }
      emit();
    }
  }

  let loadingMore = false;
  async function loadMore() {
    if (loadingMore) return;
    const last = threads[threads.length - 1];
    if (!last?.updated_at || !more) return;
    loadingMore = true;
    try {
      const got = await chatApi.threads({q: query || undefined, before: last.updated_at});
      const seen = new Set(threads.map(t => t.id));
      threads = [...threads, ...(got.threads || []).filter(t => !seen.has(t.id))];
      more = Boolean(got.more);
    } catch (e: any) { toast(`更早的对话没取到：${e.message}`, 'error'); }
    finally { loadingMore = false; }
    emit();
  }

  let searchTimer: ReturnType<typeof setTimeout> | undefined;
  function search(text: string) {
    query = text.trim();
    clearTimeout(searchTimer);
    searching = Boolean(query);
    emit();
    searchTimer = setTimeout(() => { void loadThreads({silent: true}); }, query ? 220 : 0);   // 打字时不要每个字都去搜
  }

  async function loadArchived() {
    if (archiveAbort || (archived && !archiveCursor)) return;
    const ctl = (archiveAbort = new AbortController());
    try {
      // 找回某一行后也沿服务端最后一行翻页，不能用当下可见的末行（可能已被找回）。
      const got = await chatApi.threads({archived: true, limit: 100, before: archiveCursor?.updated_at,
        beforeId: archiveCursor?.id, signal: ctl.signal});
      if (ctl.signal.aborted) return;
      const seen = new Set(archived?.map(t => t.id));
      archived = [...(archived || []), ...got.threads.filter(t => !seen.has(t.id))];
      archiveCursor = got.more ? got.threads.at(-1) : undefined;
    } catch (e: any) {
      if (ctl.signal.aborted) return;
      if (e?.status === 401 || e?.status === 403) { forgetSteers(); hideArchived(); }
      toast(`归档的对话没取到：${e.message}`, 'error');
    } finally {
      if (archiveAbort === ctl) archiveAbort = undefined;
    }
    emit();
  }
  function hideArchived() {
    archiveAbort?.abort();
    archiveAbort = undefined;
    archiveCursor = undefined;
    archived = null;
    emit();
  }

  async function rename(id: number, title: string) {
    const clean = title.replace(/\s+/g, ' ').trim().slice(0, 80);   // 留空 = 恢复成没起名，下次回复后会自动再起
    const cur = pinned.find(t => t.id === id) ?? threads.find(t => t.id === id) ?? archived?.find(t => t.id === id);
    if (!cur || clean === cur.title) return;
    try { upsertThread((await chatApi.patchThread(id, {title: clean})).thread); }
    catch (e: any) { toast(`没改成：${e.message}`, 'error'); }
    emit();
  }

  async function setArchived(id: number, value: boolean) {
    try {
      const got = (await chatApi.patchThread(id, {archived: value})).thread;
      upsertThread({...got, archived: value}, {toTop: !value});
      const cached = cache.get(id);
      if (cached) cached.voiceEligible = !value && Boolean(!got.by && (!got.persona_id || got.persona_id === 'nijika'));
      if (value && active.id === id) open(pinned[0]?.id ?? null);
    } catch (e: any) { toast(`没${value ? '归档' : '找回'}：${e.message}`, 'error'); }
    emit();
  }

  // ---- 打开一段对话 ----
  function open(id: number | null, {userPicked = true, synced = false}: {userPicked?: boolean; synced?: boolean} = {}) {
    if (userPicked) explicitOpenSeq += 1;
    topic = null;   // 换一段对话：从别的页面带进来的那一页不跟着走
    if (active.id !== id) draftFiles = [];   // 换到别的对话时清掉上一段未发出的交接附件，防止误发串段
    if (id == null) {
      explicitBlank = true;
      if (active.id == null && !active.nodes.size) { if (userPicked) pickedNow(); emit(); return; }   // 已经是空的新对话
      active = blank();
      remember(THREAD_KEY, null);
      if (userPicked) pickedNow();
      emit();
      return;
    }
    explicitBlank = false;
    // 打开就算看过：她先开口的那段不再标未读（服务端取这段对话时也清掉）
    seenAt.set(id, Date.now());
    if (threads.some(t => t.id === id && t.unread)) threads = threads.map(t => (t.id === id ? {...t, unread: false} : t));
    if (pinned.some(t => t.id === id && t.unread)) pinned = pinned.map(t => (t.id === id ? {...t, unread: false} : t));
    if (active.id === id) {   // 已经开着（比如点推送或再点同一行）：如果之前卡在加载中，允许直接打断重拉
      if (!runs.has(active)) void sync(active, {silent: active.nodes.size > 0, force: userPicked});
      if (userPicked) pickedNow();
      emit();
      return;
    }
    let data = cache.get(id);
    if (!data) {
      data = {
        uid: nextKey('t'), id, nodes: new Map(), picks: new Map(),
        loaded: false, loading: false, hasMore: false, loadingEarlier: false, earliestId: null, error: '',
      };
      cache.set(id, data);
    }
    active = data;
    runs.get(data)?.checkFinal?.();
    remember(THREAD_KEY, String(id));
    if (userPicked) pickedNow();
    emit();
    if (!synced) void sync(data, {silent: data.nodes.size > 0, force: userPicked && data.loading});
  }

  // 仅当本机已有停留时刻，且用户近 30 分钟内在气泡主动发过言（cur.fresh）晚于本页记录时才跟过去；
  // 全新冷启动或无近期主动发言时绝不抢走 pin='main' 主对话「虹夏」（对齐 iOS openMainThread）
  const RECENT_SPOKEN_MS = 30 * 60_000;
  async function adoptCurrent() {
    if (cardCheck()) return;
    const prevAt = Number(recall(THREAD_AT_KEY));
    if (!(prevAt > 0)) return;
    const seqAtStart = explicitOpenSeq;
    try {
      const cur = await chatApi.current();
      if (!chatVisible() || explicitOpenSeq !== seqAtStart) return;
      const spoken = cur.thread && cur.spoken_at ? Date.parse(cur.spoken_at) : NaN;
      if (!cur.thread || !cur.fresh || !Number.isFinite(spoken) || Date.now() - spoken > RECENT_SPOKEN_MS || !(spoken > prevAt)) return;
      if (active.id === cur.thread.id || runs.has(active)) return;
      open(cur.thread.id);
    } catch { /* 取不到就留在原来那一段 */ }
  }

  // 最新页 GET 会清原话题的未读。缓存着对话页不等于本人还在看。
  function chatVisible() {
    return !disposed && pageActive && (typeof document === 'undefined' || document.visibilityState !== 'hidden');
  }

  function scheduleFollowupSync(data: ThreadData, reset = false) {
    if (disposed || data.id == null) return;
    if (reset) followupTicks = 0;
    clearTimeout(followupTimer);
    if ((!data.pendingFollowup && !data.presentationPending) || followupTicks >= 40) return;
    followupTimer = setTimeout(() => {
      if (!chatVisible() || active !== data || data.id == null) return;
      followupTicks += 1;
      void sync(data, {silent: true});
    }, 2500);
  }

  // 原段明确拒绝访问：撤下已展示的只读回执，保留原消息、正在进行的回复和输入框。
  function invalidateReceipts(data: ThreadData) {
    data.receiptEpoch = (data.receiptEpoch ?? 0) + 1;
    for (const [key, node] of data.nodes) {
      if (!node.dispatchCheck && !node.cardFollowup) continue;
      // 失败的回答原来须先查回执，不能因撤掉回执反而出现重新派发按钮。
      const awaitingServer = node.status === 'failed' && node.cardFollowup ? true : node.awaitingServer;
      data.nodes.set(key, {...node, awaitingServer, dispatchCheck: undefined, cardFollowup: undefined});
    }
    emit();
  }

  /** 和服务端对一遍这段对话：取最新一页窗口，发现还在生成的那条就接上；支持打断挂死的旧请求重拉 */
  async function sync(data: ThreadData, {silent = false, force = false, card}: {silent?: boolean; force?: boolean; card?: AnsweredCard} = {}) {
    if (data.id == null || runs.has(data)) return;
    if (data.syncAbort) {
      const age = Date.now() - (data.syncStartedAt || 0);
      if (!force && (silent || age < 3000)) return;
      data.syncAbort.abort();
    }
    const ctl = new AbortController();
    data.syncAbort = ctl;
    data.syncStartedAt = Date.now();
    const cardSeq = explicitOpenSeq;
    const showLoading = !silent || !data.nodes.size;
    if (showLoading) {
      data.loading = true; data.error = '';
      emit();
    }
    let changed = showLoading;
    try {
      const got = await chatApi.thread(data.id, {limit: PAGE_MSG_LIMIT, signal: ctl.signal});
      if (ctl.signal.aborted || data.syncAbort !== ctl || runs.has(data) || (card && cardSeq !== explicitOpenSeq)) return;   // 被新请求取代或刚发了话
      if (localOffline && (typeof navigator === 'undefined' || navigator.onLine !== false)) {
        localOffline = false;
        changed = true;
      }
      if (got.thread) {
        const id = got.thread.persona_id || 'nijika';
        const name = got.thread.persona_name || (id === 'nijika' ? '小夏' : got.thread.title);
        if (data.persona?.id !== id || data.persona.name !== name) {
          data.persona = {id, name};
          changed = true;
        }
      }
      const sorted = [...(got.messages || [])].sort((a, b) => a.id - b.id);
      const cardRoom = got.thread?.id === data.id && got.thread.archived === false && !got.thread.by && !got.thread.persona_id;
      if (got.thread) {
        data.threadInfo = got.thread;
      }
      const nextVoiceEligible = Boolean(
        got.thread?.id === data.id
        && got.thread.archived === false
        && got.thread.thread_kind !== 'task'
        && !got.thread.by
        && (!got.thread.persona_id || got.thread.persona_id === 'nijika'),
      );
      if (Boolean(data.voiceEligible) !== nextVoiceEligible) {
        data.voiceEligible = nextVoiceEligible;
        changed = true;
      }
      if (card && !cardRoom) return false;
      if (!cardRoom && data === active && topic?.cardHead) { topic = null; changed = true; }
      if (card && data !== active && sorted.some(m => m.status === 'streaming')) return false;
      const verified = !card || (() => {
        const reply = sorted.find(m => m.id === card.messageId && m.role === 'assistant' && m.speaker === 'nijika' && m.status === 'done');
        const owner = sorted.find(m => m.id === reply?.parent_id && m.role === 'user' && m.speaker === 'user' && !m.author && m.status === 'done');
        const text = owner?.parts.length === 1 ? owner.parts[0] : null;
        return text?.type === 'text' && text.text === card.answer;
      })();
      const nextPending = Boolean(got.pending_followup);
      data.presentationPending = Boolean(got.presentation_pending);
      if (Boolean(data.pendingFollowup) !== nextPending) {
        data.pendingFollowup = nextPending;
        changed = true;
      }
      const widgetSig = (parts: readonly Part[]) => parts
        .filter(p => p.type === 'widget' || p.type === 'page' || p.type === 'task_card')
        .map(p => p.type === 'page' && 'slug' in p ? `page:${p.slug}` : p.type === 'task_card'
          ? `task:${(p as any).task_thread_id}:${(p as any).status || ''}:${(p as any).progress_label || ''}:${(p as any).generation || 0}`
          : 'id' in p ?
          `${p.id}:${p.state || 'open'}:${p.chosen || ''}:${p.discussed ? 1 : 0}:${p.delivery_detail || ''}` : '')
        .join(';');
      // 本地断流与服务端失败都显示 failed，仍须用服务端的最终原因替换断流提示。
      const prevIds = [...data.nodes.values()].filter(n => n.id != null).map(n => `${n.id}:${n.retry || n.status}:${n.mark || ''}:${n.cardFollowup || ''}:${n.dispatchCheck || ''}:${widgetSig(n.parts)}`).join(',');
      const nextIds = sorted.map(m => `${m.id}:${m.status}:${m.mark || ''}:${m.card_followup || ''}:${m.dispatch_check || ''}:${widgetSig(m.parts || [])}`).join(',');
      const hasLiveStreaming = sorted.some(m => m.role === 'assistant' && m.status === 'streaming');
      if (card || !silent || !data.loaded || prevIds !== nextIds || (hasLiveStreaming && !runs.has(data))) {
        changed = true;
        const winEarliest = got.earliest_id ?? (sorted[0]?.id ?? null);
        // 保留用户此前往前翻页加载过的更早消息（id < winEarliest），刷新最新窗口时不丢已展开的上文与父链
        const keptOlder: Node[] = [];
        if (winEarliest != null) {
          for (const old of data.nodes.values()) {
            if (old.id != null && old.id < winEarliest) keptOlder.push(old);
          }
        }
        const keyById = new Map<number, string>();
        for (const n of data.nodes.values()) if (n.id != null) keyById.set(n.id, n.key);
        for (const m of sorted) if (!keyById.has(m.id)) keyById.set(m.id, String(m.id));
        // 保留尚未送到服务端的断网失败本地消息对（retry === 'resend'），防止后台 sync/切页回来静默丢消息
        const pendingResends: Array<{user: Node | null; reply: Node}> = [];
        for (const old of data.nodes.values()) {
          if (old.id == null && old.role === 'assistant' && old.retry === 'resend' && old.draft) {
            const pUser = old.parentKey ? data.nodes.get(old.parentKey) ?? null : null;
            pendingResends.push({user: pUser && pUser.id == null ? pUser : null, reply: old});
          }
        }
        const next = new Map<string, Node>();
        for (const old of keptOlder) next.set(old.key, old);
        for (const m of sorted) {
          const key = keyById.get(m.id)!;
          const pKey = m.parent_id == null || !keyById.has(m.parent_id) ? null : keyById.get(m.parent_id)!;
          next.set(key, {...fromMsg(data, m, key), parentKey: pKey, rawParentId: m.parent_id});
        }
        if (pendingResends.length) {
          const fallbackParentKey = sorted.length ? keyById.get(sorted[sorted.length - 1].id)! : (keptOlder[keptOlder.length - 1]?.key ?? null);
          for (const {user, reply} of pendingResends) {
            if (user) {
              const pKey = user.parentKey && next.has(user.parentKey) ? user.parentKey : fallbackParentKey;
              next.set(user.key, {...user, parentKey: pKey});
              next.set(reply.key, {...reply, parentKey: user.key});
              data.picks.set(pKey ?? '', user.key);
            } else {
              const pKey = reply.parentKey && next.has(reply.parentKey) ? reply.parentKey : fallbackParentKey;
              next.set(reply.key, {...reply, parentKey: pKey});
            }
          }
        }
        data.nodes = next;
        data.loaded = true;
        if (!keptOlder.length) {
          data.hasMore = Boolean(got.has_more);
          data.earliestId = winEarliest;
        }
        if (got.thread) touchThread(got.thread.id, got.thread);
        const streaming = [...next.values()].filter(n => n.role === 'assistant' && n.status === 'streaming' && n.id != null);
        const last = streaming[streaming.length - 1];
        if (last) {
          const run: Run = {data, key: last.key, abort: new AbortController(), seq: 0, fromStart: true};
          runs.set(data, run);
          void follow(run, () => chatApi.events(last.id!, 0, run.abort.signal));
        }
        if (active === data) saveBootCache();
      }
      if ((data.pendingFollowup || data.presentationPending) && active === data) scheduleFollowupSync(data);
      return verified;
    } catch (e: any) {
      if (e?.name === 'AbortError' || data.syncAbort !== ctl) return;
      if (isLocalNetError(e) && !localOffline) {
        localOffline = true;
        changed = true;
      }
      if (e?.status === 401 || e?.status === 403) { forgetSteers(); invalidateReceipts(data); }
      if (e?.status === 401) {
        clearBootCache();
        data.nodes = new Map();
        data.loaded = false;
        data.error = e.message || '登录过期了，刷新页面重新登录';
        changed = true;
      } else if (e?.status === 404) {   // 记着的那段已经不在了：回到主对话或新对话，不停在一页错误上
        changed = true;
        cache.delete(data.id);
        threads = threads.filter(t => t.id !== data.id);
        if (active === data && !card) {
          if (pinned[0] && pinned[0].id !== data.id) open(pinned[0].id, {userPicked: false});
          else { active = blank(); remember(THREAD_KEY, null); }
        }
        saveBootCache();
      } else if (!silent || !data.nodes.size) {
        changed = true;
        data.error = e.message || OFFLINE_WORDS;
      }
    } finally {
      if (data.syncAbort === ctl) {
        data.syncAbort = null;
        data.syncStartedAt = 0;
        data.loading = false;
        if (changed || showLoading) emit();
      }
    }
  }

  /** 长主对话按需往前翻更早的消息窗口 */
  async function loadEarlierMessages() {
    const data = active;
    if (data.id == null || !data.hasMore || data.loadingEarlier || data.earliestId == null) return;
    data.loadingEarlier = true;
    emit();
    try {
      const got = await chatApi.thread(data.id, {limit: PAGE_MSG_LIMIT, beforeId: data.earliestId});
      const older = [...(got.messages || [])].sort((a, b) => a.id - b.id);
      if (older.length) {
        const keyById = new Map<number, string>();
        for (const n of data.nodes.values()) if (n.id != null) keyById.set(n.id, n.key);
        for (const m of older) if (!keyById.has(m.id)) keyById.set(m.id, String(m.id));
        const merged = new Map<string, Node>();
        for (const m of older) {
          const key = keyById.get(m.id)!;
          const pKey = m.parent_id != null && keyById.has(m.parent_id) ? keyById.get(m.parent_id)! : null;
          merged.set(key, {...fromMsg(data, m, key), parentKey: pKey, rawParentId: m.parent_id});
        }
        for (const [k, existing] of data.nodes.entries()) {
          if (merged.has(k)) continue;
          const relinked = existing.parentKey == null && existing.rawParentId != null && keyById.has(existing.rawParentId)
            ? {...existing, parentKey: keyById.get(existing.rawParentId)!}
            : existing;
          merged.set(k, relinked);
        }
        data.nodes = merged;
      }
      data.hasMore = Boolean(got.has_more);
      data.earliestId = got.earliest_id ?? (older[0]?.id ?? data.earliestId);
    } catch (e: any) {
      toast(`更早的消息没取到：${e.message}`, 'error');
    } finally {
      data.loadingEarlier = false;
      emit();
    }
  }

  // ---- 她答的这一轮 ----
  function apply(run: Run, ev: StreamEvent) {
    const {data} = run;
    if (ev.seq) run.seq = Math.max(run.seq, ev.seq);
    if (ev.name === 'start') {
      const {thread, user, assistant} = ev.data;
      if (thread) {
        if (data.id == null) { data.id = thread.id; cache.set(thread.id, data); if (active === data) remember(THREAD_KEY, String(thread.id)); }
        data.voiceEligible = Boolean(!thread.archived && !thread.by && (!thread.persona_id || thread.persona_id === 'nijika'));
        // 标题要等第一条回复结束才起：这之前列表里先用你的第一句顶着
        const said = user ? textOf(user.parts).slice(0, 60) : '';
        touchThread(thread.id, {...thread, ...(!thread.preview && said ? {preview: said} : {})}, {toTop: true});
      }
      if (user && run.userKey) {
        let effParentKey = data.nodes.get(run.userKey)?.parentKey ?? null;
        if (user.parent_id != null) {
          for (const [nk, nv] of data.nodes) {
            if (nv.id === user.parent_id) {
              if (nk !== effParentKey) {
                effParentKey = nk;
                data.picks.set(nk, run.userKey);
              }
              break;
            }
          }
        }
        data.nodes.set(run.userKey, {...fromMsg(data, user, run.userKey), parentKey: effParentKey});
      }
      const mine = data.nodes.get(run.key);
      // 断流时启动缓存也须知道这条回答接在哪一问后；内容仍由后面的快照来写。
      patchNode(data, run.key, {id: assistant.id, rawParentId: assistant.parent_id ?? mine?.rawParentId, model: assistant.model || mine?.model || '', createdAt: assistant.created_at ? new Date(assistant.created_at) : mine?.createdAt ?? new Date()});
      if (run.fromStart) { patchNode(data, run.key, {parts: []}); run.fromStart = false; }
      if (run.stopWanted) {
        run.stopWanted = false;
        void chatApi.stop(assistant.id)
          .then(reportStopOutcome)
          .catch((e: any) => toast(`没停下来：${e?.message || '请重试'}`, 'error'));
      }
      picked = false;   // 这一句送到了：选的模型服务端已经存成她的对话模型，往后以它那边为准
    } else if (ev.name === 'nijika') {
      // 整份快照：正文、实时思考、她说的那句、状态、步骤、你插的话、她做了什么都照它的换，不往上叠
      const {thinking = '', said = '', beats, status = '', text = '', steps, steers, ops} = ev.data;
      run.fromStart = false;
      patchNode(data, run.key, {
        parts: text ? [{type: 'text', text}] : [], note: '',
        live: {
          ...(thinking ? {thinking} : {}),
          said,
          ...(Array.isArray(beats) && beats.length ? {beats} : {}),
          status,
          steps: Array.isArray(steps) ? steps : [],
          steers: Array.isArray(steers) ? steers : [],
          ops: Array.isArray(ops) ? ops : [],
        },
      });
    } else if (ev.name === 'title') {
      touchThread(ev.data.thread_id, {title: ev.data.title});
    } else if (ev.name === 'done' || ev.name === 'error') {
      const final = ev.data.message;
      const cur = data.nodes.get(run.key);
      data.nodes.set(run.key, {
        ...fromMsg(data, final, run.key), parentKey: cur?.parentKey ?? null,
        // 服务端没给说法时也要有一句人话，不能只剩一个「重试」
        error: ev.name === 'error' ? (final.error || '这次没答出来') : '',
        status: ev.name === 'error' ? 'failed' : final.status,
      });
      if (data.id != null) touchThread(data.id, {updated_at: new Date().toISOString(), ...(final.model ? {model: final.model} : {})}, {toTop: true});
      data.presentationPending = ev.name === 'done' && Boolean(ev.data.presentation_pending);
      if (ev.name === 'done' && ev.data.pending_followup) data.pendingFollowup = true;
      if (data.pendingFollowup || data.presentationPending) {
        scheduleFollowupSync(data, true);
      }
    }
  }

  // 回到前台时，原有小窗 GET 也可能已核到此前报告的进展。只更新本支已显示的核验行；
  // 绝不拿旧页正文、卡片、同名旁支或客户端缓存替换消息。服务端不再披露时撤下旧判断。
  function refreshDispatchChecks(run: Run, messages: Msg[]) {
    const {data} = run;
    if (active !== data || !chatVisible() || localOffline || snapshot.active.headKey !== run.key) return false;
    const page = new Map(messages.map(m => [m.id, m]));
    if (page.size !== messages.length) return false;
    let changed = false;
    let n = data.nodes.get(run.key);
    while (n?.id != null && page.has(n.id)) {
      const m = page.get(n.id)!;
      if (n.awaitingServer || n.role !== m.role || n.rawParentId !== m.parent_id) break;
      page.delete(n.id);
      if (n.key !== run.key && n.role === 'assistant' && n.status === 'done' && n.dispatchCheck) {
        const check = m.status === 'done' && m.speaker === 'nijika' && !m.card_followup ? m.dispatch_check : undefined;
        if (check !== n.dispatchCheck) {
          patchNode(data, n.key, {dispatchCheck: check});
          changed = true;
        }
      }
      n = n.parentKey ? data.nodes.get(n.parentKey) : undefined;
    }
    return changed;
  }

  /** 读一条事件流直到结束；中途断了就从断的地方接，接不上再说人话 */
  async function follow(run: Run, connect: () => Promise<Response>) {
    const {data} = run;
    let finished = false;
    let attempt = 0;
    let next = connect;
    let checkedTimeout = false;
    following.add(run);
    // 回复一结束这一轮就算完（可以接着发下一句）；流还开着是在等标题，标题在 done 之后才来
    const settle = () => {
      finished = true;
      if (runs.get(data) === run) runs.delete(data);
      const parts = active === data ? data.nodes.get(run.key)?.parts : undefined;
      try { onRunFinished(parts); } catch { /* 壳那边刷新出错不该影响这一页 */ }
    };
    // 切走时原连接可能连响应头都没回来，读流超时还没开始。只查该条，不清整段未读。
    // 正常在答、查不到或断网时不打断原流，也绝不重提请求。
    let probe: AbortController | undefined;
    run.checkFinal = async () => {
      const id = data.nodes.get(run.key)?.id;
      if (id == null || data.id == null || !chatVisible() || localOffline) return;
      probe?.abort();
      const ctl = probe = new AbortController(), epoch = steerEpoch;
      const got = await chatApi.thread(data.id, {limit: 20, beforeId: id + 1, signal: ctl.signal}).catch(err => {
        if ((err?.status === 401 || err?.status === 403) && !ctl.signal.aborted &&
            data === active && runs.get(data) === run && data.nodes.get(run.key)?.id === id) invalidateReceipts(data);
        return null;
      });
      if (!got || ctl.signal.aborted || runs.get(data) !== run || got.thread?.id !== data.id || data.nodes.get(run.key)?.id !== id) return;
      const message = got.messages?.find(m => m.id === id && m.role === 'assistant');
      if (!message) return;
      const changed = epoch === steerEpoch && refreshDispatchChecks(run, got.messages);
      if (!['done', 'failed', 'stopped'].includes(message.status)) {
        if (changed) emit();
        return;
      }
      apply(run, message.status === 'failed' ? {seq: 0, name: 'error', data: {message}}
        : {seq: 0, name: 'done', data: {message, pending_followup: got.pending_followup, presentation_pending: got.presentation_pending}});
      settle();
      run.abort.abort();
      emit();
    };
    try {
      for (;;) {
        try {
          const res = await next();
          for await (const ev of readEvents(res)) {
            attempt = 0;
            if (finished) { if (ev.name === 'title') { apply(run, ev); emit(); } continue; }
            apply(run, ev);
            if (ev.name === 'done' || ev.name === 'error') settle();
            emit();
          }
          if (finished) break;
          throw new ApiError(OFFLINE_WORDS, 0, true);   // 流自己关了但没说完
        } catch (e: any) {
          if (finished || run.abort.signal.aborted) return;
          // 首次续流没拿到响应头时只补核一次原回答；仍在答才按原有节奏接流。
          if (e instanceof ResumeHeaderTimeout && !checkedTimeout && active === data && chatVisible() && !localOffline) {
            checkedTimeout = true;
            // 核对本身也可能卡在响应正文。让它和原有退避并行，先到的终态收尾。
            const checking = run.checkFinal();
            if (attempt >= RETRY_MS.length) { // 已无下次重连，仍给最后这次核对一个有限窗口。
              await Promise.race([checking, sleep(RETRY_MS[0], run.abort.signal)]);
              if (finished || run.abort.signal.aborted) return;
            }
          }
          const node = data.nodes.get(run.key);
          const started = node?.id != null;
          // 已有回答编号时，被拒的是续流 GET，不是执行失败。「重试」只对原回答，不重新生成。
          if (e instanceof ApiError && !e.offline && e.status) { fail(run, e.message, started ? 'sync' : 'resend'); return; }
          if (!started) { fail(run, e instanceof ApiError ? e.message : OFFLINE_WORDS, 'resend'); return; }
          if (attempt >= RETRY_MS.length) { fail(run, '网络断了，这条回复没收完', 'sync'); return; }
          patchNode(data, run.key, {note: '连接断了，正在重连…'});
          emit();
          await sleep(RETRY_MS[attempt++], run.abort.signal);
          if (run.abort.signal.aborted) return;
          // 新续流要重新鉴权，不能让旧核对在 401/403 已回头、错误正文尚未到齐时交付旧结果。
          probe?.abort();
          const id = node!.id!;
          next = () => chatApi.events(id, run.seq, run.abort.signal);
        }
      }
    } finally {
      probe?.abort();
      following.delete(run);
      if (runs.get(data) === run) runs.delete(data);
      emit();
      // 标题没等到（连接先断了，或这一轮是接着读的）：过一会儿对一下列表
      const info = data.id != null ? threads.find(t => t.id === data.id) : null;
      if (finished && info && !info.title && !disposed) setTimeout(() => { if (!disposed) void loadThreads({silent: true}); }, 1500);
    }
  }

  function fail(run: Run, message: string, retry?: Node['retry']) {
    const cur = run.data.nodes.get(run.key);
    patchNode(run.data, run.key, {status: 'failed', error: message, retry, note: ''});
    if (retry === 'resend' && cur?.draft?.text) saveFallbackDraft(run.data.id, cur.draft.text);
  }

  type Outgoing = OutgoingDraft & {parentKey: string | null};
  async function post(data: ThreadData, out: Outgoing) {
    if (runs.has(data)) return;
    // 建新会话要等接口；这次发送用点击发送时的选择。
    const sentModel = model;
    const sentEffort = effort;
    if (out.parentKey) {
      const pNode = data.nodes.get(out.parentKey);
      if (pNode && pNode.parts.some(p => (p.type === 'widget' || p.type === 'suggestions') && (p.state ?? 'open') === 'open' && p.dismiss_on_move_on !== false)) {
        patchNode(data, out.parentKey, {
          parts: pNode.parts.map(p => ((p.type === 'widget' || p.type === 'suggestions') && (p.state ?? 'open') === 'open' && p.dismiss_on_move_on !== false ? {...p, state: 'dismissed'} : p)),
        });
      }
    }
    const userKey = nextKey('m');
    const replyKey = nextKey('m');
    const parts: Part[] = [
      ...(out.text ? [{type: 'text', text: out.text} as Part] : []),
      ...out.files.map((f): Part => f.kind === 'image' ? {type: 'image', file_id: f.id, name: f.name} : {type: 'file', file_id: f.id, name: f.name, chars: f.chars}),
    ];
    const now = new Date();
    data.nodes.set(userKey, {key: userKey, id: null, parentKey: out.parentKey, role: 'user', model: '', parts, status: 'done', error: '', createdAt: now, hasTime: true});
    data.nodes.set(replyKey, {key: replyKey, id: null, parentKey: userKey, role: 'assistant', model: sentModel, parts: [], status: 'streaming', error: '', createdAt: now, hasTime: true,
      draft: {text: out.text, files: out.files, page: out.page}});
    data.picks.set(out.parentKey ?? '', userKey);
    const run: Run = {data, key: replyKey, userKey, abort: new AbortController(), seq: 0};
    runs.set(data, run);
    emit();
    void follow(run, async () => {
      if (data.id == null) {
        const made = (await chatApi.createThread()).thread;
        data.id = made.id;
        cache.set(made.id, data);
        if (active === data) remember(THREAD_KEY, String(made.id));
      }
      // 若父节点是本地未落库的失败占位（id === null），顺着父链找到最近一条真实服务端消息，避免发成 parent_id: null 孤立根
      let pKey = out.parentKey;
      while (pKey && data.nodes.get(pKey)?.id == null) pKey = data.nodes.get(pKey)?.parentKey ?? null;
      const parent = pKey ? data.nodes.get(pKey)?.id ?? null : null;
      return chatApi.send(
        data.id!,
        {parent_id: parent, text: out.text, file_ids: out.files.map(f => f.id), model: sentModel, ...(sentEffort !== 'auto' ? {effort: sentEffort} : {}), ...out.page},
        run.abort.signal,
      );
    });
  }

  function send(text: string, files: UploadedFile[]) {
    if (cardCheck()) return;
    pickedNow();
    const allFiles = draftFiles.length ? [...draftFiles, ...files] : files;
    if (draftFiles.length) draftFiles = [];
    const clean = text.trim();
    if (!clean && !allFiles.length) return;
    const page = topic ? {focus: topic.focus, scope: topic.scope, kit_snapshot: topic.readKitSnapshot?.()} : undefined;
    if (topic?.cardHead) topic = null;
    void post(active, {text: clean, files: allFiles, parentKey: headOf(active), page});
  }

  /** 改写自己的一句：接在它的父节点下面另开一条分支，原来那条还在 */
  function edit(key: string, text: string) {
    const node = active.nodes.get(key);
    const clean = text.trim();
    if (!node || node.role !== 'user' || !clean) return;
    void post(active, {text: clean, files: filesOf(node), parentKey: node.parentKey});
  }

  const filesOf = (node: Node): UploadedFile[] => node.parts.flatMap((p): UploadedFile[] => {
    if (p.type === 'image' || p.type === 'file') {
      const q = p as {file_id: string; name?: string; chars?: number};
      return [{id: q.file_id, name: q.name || '', mime: '', size: 0, kind: p.type, chars: q.chars}];
    }
    return [];
  });

  function regenerate(key: string) {
    const data = active;
    const node = data.nodes.get(key);
    if (!node || node.role !== 'assistant' || node.id == null || runs.has(data)) return;
    const replyKey = nextKey('m');
    data.nodes.set(replyKey, {key: replyKey, id: null, parentKey: node.parentKey, role: 'assistant', model, parts: [], status: 'streaming', error: '', createdAt: new Date()});
    data.picks.set(node.parentKey ?? '', replyKey);
    const run: Run = {data, key: replyKey, abort: new AbortController(), seq: 0};
    runs.set(data, run);
    emit();
    const sourceId = node.id;
    const sentEffort = effort;
    void follow(run, () => chatApi.regenerate(sourceId, model, run.abort.signal, sentEffort)).then(() => {
      // 没开始就失败的那条本地占位不留着当一条分支：回到原来那条，错误用提示说
      const made = data.nodes.get(replyKey);
      if (made && made.id == null && made.status === 'failed') {
        data.nodes.delete(replyKey);
        data.picks.set(node.parentKey ?? '', key);
        toast(`没能重新生成：${made.error}`, 'error');
        emit();
      }
    });
  }

  function retry(key: string) {
    const data = active;
    const node = data.nodes.get(key);
    if (!node || runs.has(data)) return;
    if (node.retry === 'resend' && node.draft) {
      const user = node.parentKey ? data.nodes.get(node.parentKey) : null;
      if (node.draft.text) clearMatchingFallbackDraft(data.id, node.draft.text);
      data.nodes.delete(key);
      if (user) data.nodes.delete(user.key);
      void post(data, {...node.draft, parentKey: user?.parentKey ?? null});
    } else if (node.retry === 'sync') {
      // 先前的后台同步可能卡住或只含旧进度，手动重试时改用新读。
      void sync(data, {force: true});
    } else regenerate(key);
  }

  /** 插话：她还在答的时候又说一句，插进当前这一轮（用户 2026-11-14：「和她对话的时候默认就是要steer模式」）。
   *  返回这句话有没有被接走（接走了输入框才清空）。遇到迟到的拒绝也保留原稿，不自动改发。 */
  async function steer(text: string, wasEdited = () => false): Promise<boolean> {
    if (cardCheck()) return false;
    const epoch = steerEpoch;
    const clean = text.trim();
    const data = active;
    const run = runs.get(data);
    if (!clean) return false;
    if (!run) { toast('未确认这轮收到补充，没有另发。'); return false; }
    // 插话不带页面上下文。只在本机能核对正在回答的就是同一项时，才插入这条拍板追问。
    if (topic?.scope.area === 'desk' && topic.focus.kind === 'butler_item') {
      const target = data.nodes.get(run.key)?.draft?.page?.scope;
      if (target?.area !== 'desk' || target.object !== topic.scope.object) {
        toast('上一轮还在回复，这件事还没发。等回复结束后再发。');
        return false;
      }
    }
    // 刚发出去、还没拿到这条回复的编号：等它一下（最多两秒）
    for (let i = 0; i < 20 && data.nodes.get(run.key)?.id == null && runs.get(data) === run; i++) await new Promise(r => setTimeout(r, 100));
    const reply = data.nodes.get(run.key);
    const id = reply?.id;
    if (!reply || id == null) { toast('她这一轮还没起来，稍等一下再说'); return false; }
    const priorCount = steerCount(reply, clean);
    try {
      const got = await chatApi.steer(id, clean);
      const cur = data.nodes.get(run.key);
      // 服务端随后会推一份带着这句话的快照；先照它回的画上，不等
      if (cur?.status === 'streaming') patchNode(data, run.key, {live: {said: '', status: '', steps: [], ops: [], ...cur.live, steers: got.steers || []}});
      emit();
      return true;
    } catch (e: any) {
      if (disposed || epoch !== steerEpoch) return false;
      if ([401, 403, 404].includes(e?.status)) {
        forgetSteers();
        emit();
        if (data === active) toast(e.message, 'error');
        return false;
      }
      if (wasEdited() && data.nodes.get(run.key)?.id === id) {
        const prior = retained.filter(s => s.uid !== data.uid || s.id !== id || s.text !== text);
        retained = [{uid: data.uid, id, text, priorCount}, ...prior].slice(0, 8);
        emit();
      }
      if (data !== active || !pageActive) return false;
      // 新的一轮由用户另发。旧版 409 也可能是队列拒绝，不根据终帧猜先后。
      const conflict = e?.code === 'reply_finished' ? '这轮已答完，补充没有另发。' : '未确认这轮收到补充，没有另发。';
      toast(e?.status === 409 || !e?.status || e.status >= 500 ? conflict : `没插进去：${e.message}`, 'error');
      return false;
    }
  }

  /** 在她的一句话上点「懂我 / 没懂 / 别发这种」，空串是收回。先在界面上改，没存上就改回去 */
  async function setMark(key: string, verdict: Mark | '') {
    const data = active;
    const cur = data.nodes.get(key);
    if (!cur || cur.id == null) return;
    const before = cur.mark ?? null;
    patchNode(data, key, {mark: verdict || null});
    emit();
    try {
      await chatApi.mark(cur.id, verdict);
      if (verdict === 'missed' || verdict === 'dont') toast('记下了。她回看的时候要给这句一个说法');
    } catch (e: any) {
      patchNode(data, key, {mark: before});
      emit();
      toast(`没记上：${e.message}`, 'error');
    }
  }

  /** 撤销她直接做了的一件事。状态以服务端为准：成了就把这条回复里的那一项改成已撤销，没成就重新对一遍这段对话 */
  async function undoItem(key: string, itemId: number) {
    const data = active;
    const mark = (parts: Part[]) => parts.map(p => (p.type === 'items' && Array.isArray(p.items)
      ? {...p, items: (p.items as OpItem[]).map(it => (it.id === itemId ? {...it, state: 'undone' as const, can_undo: false} : it))} : p));
    try {
      await chatApi.undoItem(itemId);
      const cur = data.nodes.get(key);
      if (cur) patchNode(data, key, {parts: mark(cur.parts), ...(cur.live ? {live: {...cur.live, ops: mark(cur.live.ops)}} : {})});
      toast('已撤销');
      try { onRunFinished(); } catch { /* 同上 */ }
    } catch (e: any) {
      toast(`没撤销成：${e.message}`, 'error');
      if (!runs.has(data)) void sync(data);
    }
    emit();
  }

  /** 提交内联/弹窗选项卡（支持单选、多选、多题问卷）：原子更新卡片状态并开启下一轮流式回答；失败则回滚卡片 */
  function submitWidget(
    key: string,
    widgetId: string,
    submission: {value?: string; values?: string[]; answers?: Record<string, string | string[]>; custom?: string; label?: string; summary?: string},
  ) {
    const data = active;
    const node = data.nodes.get(key);
    if (!node || node.role !== 'assistant' || node.id == null || runs.has(data)) return;
    const sourceId = node.id;
    const prevParts = node.parts;
    const prevPick = data.picks.get(key);
    const card = node.parts.find(p => p.type === 'widget' && p.id === widgetId) as {prompt?: string; mode?: string; t3_target?: unknown} | undefined;
    const isT3Widget = Boolean(card?.t3_target);
    if (isT3Widget && node.awaitingServer) return;
    const attachParentKey = isT3Widget ? (headOf(data) ?? key) : key;
    const prevAttachPick = data.picks.get(attachParentKey);
    const promptTxt = ordinaryChoice(card) ? Array.from(card?.prompt || '').slice(0, 200).join('') : String(card?.prompt || '').slice(0, 40);
    const chosenSummary = (submission.summary || submission.label || submission.value || (submission.values || []).join('、') || '已提交').trim();
    const userSay = promptTxt ? `（就「${promptTxt}」我选：${chosenSummary}）` : chosenSummary;
    patchNode(data, key, {
      parts: node.parts.map(p => {
        if (p.type === 'widget' && p.id === widgetId) {
          return isT3Widget ? {...p, state: 'submitting', chosen: ''} : {...p, state: 'answered', chosen: chosenSummary};
        }
        if (p.type === 'suggestions' && (p.state ?? 'open') === 'open') return {...p, state: 'dismissed'};
        return p;
      }),
    });
    const userKey = nextKey('m');
    const replyKey = nextKey('m');
    const now = new Date();
    data.nodes.set(userKey, {key: userKey, id: null, parentKey: attachParentKey, role: 'user', model: '', parts: [{type: 'text', text: userSay}], status: 'done', error: '', createdAt: now, hasTime: true});
    data.nodes.set(replyKey, {key: replyKey, id: null, parentKey: userKey, role: 'assistant', model, parts: [], status: 'streaming', error: '', createdAt: now, hasTime: true});
    data.picks.set(attachParentKey, userKey);
    const run: Run = {data, key: replyKey, userKey, abort: new AbortController(), seq: 0};
    runs.set(data, run);
    emit();
    const payload = {
      widget_id: widgetId,
      ...('value' in submission ? {value: submission.value} : {}),
      ...('values' in submission ? {values: submission.values} : {}),
      ...('answers' in submission ? {answers: submission.answers} : {}),
      ...(submission.custom ? {custom: submission.custom} : {}),
      ...(submission.label ? {label: submission.label} : {}),
      model,
    };
    void follow(run, () => chatApi.submitWidget(sourceId, payload, run.abort.signal)).then(async () => {
      const made = data.nodes.get(replyKey);
      if (made && made.id == null && made.status === 'failed') {
        data.nodes.delete(replyKey);
        data.nodes.delete(userKey);
        if (prevAttachPick === undefined) data.picks.delete(attachParentKey);
        else data.picks.set(attachParentKey, prevAttachPick);
        if (prevPick === undefined) data.picks.delete(key);
        else data.picks.set(key, prevPick);
        if (!isT3Widget) patchNode(data, key, {parts: prevParts});
        emit();
        const synced = await sync(data, {silent: true, force: true});
        const detail = isT3Widget && !synced ? '暂时无法核对提交结果，请刷新对话或到工坊查看' : made.error;
        toast(`没能确认选项提交：${detail}`, 'error');
      } else if (isT3Widget && made && (made.id != null || made.status === 'done')) {
        const latest = data.nodes.get(key);
        if (latest) {
          patchNode(data, key, {
            parts: latest.parts.map(p => (p.type === 'widget' && p.id === widgetId ? {...p, state: 'answered', chosen: chosenSummary} : p)),
          });
          emit();
        }
      }
    });
  }

  async function dismissWidget(key: string, widgetId: string, opts?: {discuss?: boolean}) {
    const data = active;
    const node = data.nodes.get(key);
    if (!node || node.id == null) return;
    if (node.awaitingServer && node.parts.some(p => p.type === 'widget' && p.id === widgetId && p.t3_target)) return;
    const discuss = Boolean(opts?.discuss);
    const prevParts = node.parts;
    patchNode(data, key, {
      parts: node.parts.map(p => (
        (p.type === 'widget' || p.type === 'suggestions') && p.id === widgetId
          ? {...p, state: 'dismissed', ...(discuss ? {discussed: true} : {})}
          : p
      )),
    });
    emit();
    try {
      await chatApi.dismissWidget(node.id, widgetId, opts);
    } catch (e: any) {
      patchNode(data, key, {parts: prevParts});
      toast(`没能略过：${e?.message || '请重试'}`, 'error');
      emit();
    }
  }

  async function reopenWidget(key: string, widgetId: string) {
    const data = active;
    const node = data.nodes.get(key);
    if (!node || node.id == null) return;
    try {
      await chatApi.reopenWidget(node.id, widgetId);
      const latest = data.nodes.get(key);
      if (latest) {
        patchNode(data, key, {
          parts: latest.parts.map(p => {
            if (p.type !== 'widget' || p.id !== widgetId) return p;
            const next = {...p, state: 'open'};
            delete (next as Record<string, unknown>).discussed;
            delete (next as Record<string, unknown>).reopenable;
            return next;
          }),
        });
        emit();
      }
      void sync(data, {silent: true, force: true});
    } catch (e: any) {
      const msg = String(e?.message || '这条提问已更新，请到工坊查看');
      if (msg.includes('已处理') || msg.includes('新问题') || msg.includes('409') || msg.includes('dismissed')) {
        const latest = data.nodes.get(key);
        if (latest) {
          patchNode(data, key, {
            parts: latest.parts.map(p => (p.type === 'widget' && p.id === widgetId ? {...p, reopenable: false} : p)),
          });
          emit();
        }
      }
      toast(msg, 'error');
      void sync(data, {silent: true, force: true});
    }
  }

  async function reconcileWidget(key: string, widgetId: string) {
    const data = active;
    const node = data.nodes.get(key);
    if (!node || node.id == null) return;
    try {
      const res = await chatApi.reconcileWidget(node.id, widgetId);
      const latest = data.nodes.get(key);
      if (latest) {
        patchNode(data, key, {
          parts: latest.parts.map(p => {
            if (p.type !== 'widget' || p.id !== widgetId) return p;
            if (res.state === 'open') {
              const next = {...p, state: 'open'};
              delete (next as Record<string, unknown>).delivery_detail;
              return next;
            }
            if (res.state === 'answered' || res.state === 'accepted') {
              return {...p, state: 'answered', ...(res.chosen ? {chosen: res.chosen} : {})};
            }
            return {...p, state: 'unknown', ...(res.detail ? {delivery_detail: res.detail} : {})};
          }),
        });
        emit();
      }
      if (res.detail) toast(res.detail, res.ok ? 'info' : 'error');
      void sync(data, {silent: true, force: true});
      try { onRunFinished(); } catch { /* ignore */ }
    } catch (e: any) {
      toast(`核对失败：${e?.message || '请稍后再试'}`, 'error');
    }
  }

  /** 提交零知识密钥（响应虹夏的 secret_request）：明文只经单次 POST 直达一次性加密转交，绝不进消息树与日志 */
  function submitSecret(
    key: string,
    secretId: string,
    opts: {value?: string; useVault?: boolean; saveToVault?: boolean; note?: string; labelText: string; secretName: string},
  ) {
    const data = active;
    const node = data.nodes.get(key);
    const trimmed = (opts.value || '').trim();
    if (!node || node.role !== 'assistant' || node.id == null || (!opts.useVault && !trimmed) || runs.has(data)) return;
    const sourceId = node.id;
    const prevParts = node.parts;
    const prevPick = data.picks.get(key);
    const savedFlag = Boolean(opts.saveToVault || opts.useVault);
    patchNode(data, key, {
      parts: node.parts.map(p => (p.type === 'secret_request' && p.id === secretId ? {...p, state: 'provided', saved_to_vault: savedFlag} : p)),
    });
    const userKey = nextKey('m');
    const replyKey = nextKey('m');
    const now = new Date();
    const noteClean = (opts.note || '').trim();
    const userParts: Part[] = [
      {type: 'secret_sent', label: opts.labelText || opts.secretName, name: opts.secretName, saved_to_vault: savedFlag, from_vault: Boolean(opts.useVault)},
      ...(noteClean ? [{type: 'text', text: noteClean} as Part] : []),
    ];
    data.nodes.set(userKey, {key: userKey, id: null, parentKey: key, role: 'user', model: '', parts: userParts, status: 'done', error: '', createdAt: now, hasTime: true});
    data.nodes.set(replyKey, {key: userKey === replyKey ? nextKey('m') : replyKey, id: null, parentKey: userKey, role: 'assistant', model, parts: [], status: 'streaming', error: '', createdAt: now, hasTime: true});
    data.picks.set(key, userKey);
    const run: Run = {data, key: replyKey, userKey, abort: new AbortController(), seq: 0};
    runs.set(data, run);
    emit();
    void follow(run, () => chatApi.submitSecret(sourceId, {
      secret_id: secretId,
      ...(opts.useVault ? {use_vault: true} : {value: trimmed}),
      save_to_vault: Boolean(opts.saveToVault),
      ...(noteClean ? {note: noteClean} : {}),
      model,
    }, run.abort.signal)).then(() => {
      const made = data.nodes.get(replyKey);
      if (made && made.id == null && made.status === 'failed') {
        patchNode(data, key, {parts: prevParts});
        data.nodes.delete(replyKey);
        data.nodes.delete(userKey);
        if (prevPick === undefined) data.picks.delete(key);
        else data.picks.set(key, prevPick);
        toast(`没能安全递交密钥：${made.error}`, 'error');
        emit();
        if (!runs.has(data)) void sync(data);
      }
    });
  }

  async function skipSecret(key: string, secretId: string) {
    const data = active;
    const node = data.nodes.get(key);
    if (!node || node.id == null) return;
    const prevParts = node.parts;
    patchNode(data, key, {
      parts: node.parts.map(p => (p.type === 'secret_request' && p.id === secretId ? {...p, state: 'skipped'} : p)),
    });
    emit();
    try {
      await chatApi.skipSecret(node.id, secretId);
    } catch (e: any) {
      patchNode(data, key, {parts: prevParts});
      toast(`没能跳过：${e?.message || '请重试'}`, 'error');
      emit();
    }
  }

  /** 用户主动点击输入框小锁按钮安全递交密钥或从保险箱递交 */
  function sendSecret(opts: {label?: string; secretName?: string; value?: string; useVault?: boolean; saveToVault?: boolean; note?: string}) {
    const data = active;
    if (runs.has(data)) return;
    const trimmed = (opts.value || '').trim();
    if (!opts.useVault && !trimmed) return;
    pickedNow();
    const parentKey = headOf(data);
    if (parentKey) {
      const pNode = data.nodes.get(parentKey);
      if (pNode && pNode.parts.some(p => (p.type === 'widget' || p.type === 'suggestions') && (p.state ?? 'open') === 'open' && p.dismiss_on_move_on !== false)) {
        patchNode(data, parentKey, {
          parts: pNode.parts.map(p => ((p.type === 'widget' || p.type === 'suggestions') && (p.state ?? 'open') === 'open' && p.dismiss_on_move_on !== false ? {...p, state: 'dismissed'} : p)),
        });
      }
    }
    const labelText = (opts.label || opts.secretName || '临时密钥').trim();
    const secName = (opts.secretName || '').trim();
    const noteClean = (opts.note || '').trim();
    const savedFlag = Boolean(opts.saveToVault || opts.useVault);
    const userKey = nextKey('m');
    const replyKey = nextKey('m');
    const now = new Date();
    const userParts: Part[] = [
      {type: 'secret_sent', label: labelText, name: secName || 'SECRET', saved_to_vault: savedFlag, from_vault: Boolean(opts.useVault)},
      ...(noteClean ? [{type: 'text', text: noteClean} as Part] : []),
    ];
    data.nodes.set(userKey, {key: userKey, id: null, parentKey, role: 'user', model: '', parts: userParts, status: 'done', error: '', createdAt: now, hasTime: true});
    data.nodes.set(replyKey, {key: replyKey, id: null, parentKey: userKey, role: 'assistant', model, parts: [], status: 'streaming', error: '', createdAt: now, hasTime: true});
    data.picks.set(parentKey ?? '', userKey);
    const run: Run = {data, key: replyKey, userKey, abort: new AbortController(), seq: 0};
    runs.set(data, run);
    const sentTopic = topic;
    emit();
    void follow(run, async () => {
      if (data.id == null) {
        const made = (await chatApi.createThread()).thread;
        data.id = made.id;
        cache.set(made.id, data);
        if (active === data) remember(THREAD_KEY, String(made.id));
      }
      const parentId = parentKey ? data.nodes.get(parentKey)?.id ?? null : null;
      const page = sentTopic ? {focus: sentTopic.focus, scope: sentTopic.scope} : {};
      return chatApi.sendThreadSecret(data.id!, {
        parent_id: parentId,
        label: labelText,
        ...(secName ? {secret_name: secName} : {}),
        ...(opts.useVault ? {use_vault: true} : {value: trimmed}),
        save_to_vault: Boolean(opts.saveToVault),
        ...(noteClean ? {note: noteClean} : {}),
        model,
        ...page,
      }, run.abort.signal);
    });
  }

  /** 对话内拍板弹窗确认完一条 butler_items 后同步刷新消息内显示与顶部「等你定」计数 */
  function markItemDecided(key: string, itemId: number, resultLabel: string, decisionState: string) {
    const data = active;
    const node = data.nodes.get(key);
    if (node) {
      const updateParts = (pts: Part[]): Part[] => pts.map(p => {
        if (p.type === 'approval' && p.item_id === itemId) return {...p, state: decisionState, status: decisionState, result: resultLabel};
        if (p.type === 'items' && Array.isArray(p.items)) {
          return {
            ...p,
            items: (p.items as OpItem[]).map(it => (it.id === itemId && it.state === 'ask'
              ? {...it, state: 'decided' as const, decisionState, result: resultLabel}
              : it)),
          };
        }
        return p;
      });
      patchNode(data, key, {
        parts: updateParts(node.parts),
        ...(node.live ? {live: {...node.live, ops: updateParts(node.live.ops)}} : {}),
      });
      emit();
    }
    try { onRunFinished(); } catch { /* 刷新外部失败不影响对话 */ }
  }

  /** 打开旧对话里的一段：台面气泡的「整页」认的是旧对话的根。找不到（还没说过话的新气泡）就开一段新的 */
  async function openRoot(rootId: number) {
    try { open((await chatApi.byRoot(rootId)).thread.id); }
    catch (e: any) { if (e?.status === 404) open(null); else toast(`那段对话没取到：${e.message}`, 'error'); }
  }

  /** 从别处带进来的字和已上传附件（台面气泡点「整页」）：等输入框拿走或随下一句发出 */
  function setDraft(text: string) { draft = text || null; emit(); }
  function setDraftFiles(files: UploadedFile[]) {
    const valid = (files || []).filter(f => f && typeof f.id === 'string' && f.id);
    draftFiles = valid.map(f => ({
      id: f.id,
      name: f.name || '附件',
      mime: f.mime || '',
      size: f.size || 0,
      kind: f.kind === 'image' ? 'image' : 'file',
      ...(f.chars != null ? {chars: f.chars} : {}),
    }));
    emit();
  }
  function removeDraftFile(id: string) {
    draftFiles = draftFiles.filter(f => f.id !== id);
    emit();
  }
  function cancelCardCheck(editing = false) {
    if (!cardCheck()) return;
    // 冷开还停在空白页时，迟到的主聊列表不能切走已开始写的稿。
    if (active.id == null && (editing || draft || draftFiles.length)) explicitBlank = true;
    explicitOpenSeq++;
    emit();
  }
  // 点选只关联下一句。核对回执的父子两行、当前可见支；不定位到别支，也不用开屏缓存认领。
  async function continueCard(id: number, card: AnsweredCard, editing: () => boolean) {
    const original = active, epoch = steerEpoch;
    const data = active.id === id ? active : cache.get(id) ?? {...blank(), id, loaded: false};
    const blocked = () => {
      if (runs.has(active) || runs.has(data)) return '这段对话还在回复，等回复结束再接着聊';
      if (topic || (active.id !== id && (draft || draftFiles.length || editing()))) return '先处理输入框里的草稿或引用，再接着聊';
      return '';
    };
    const why = blocked();
    if (why) return toast(why);
    // 核对期间可写草稿，不把“就这条”发到上次看的对话，也不帮用户排队发送。
    const seq = checkingCard = ++explicitOpenSeq;
    emit();
    const ok = await sync(data, {silent: true, force: true, card});
    if (seq !== explicitOpenSeq) return;
    checkingCard = -1;
    const reject = (reason?: string) => {
      if (active === original && (draft || draftFiles.length || editing())) {
        rejectedCard = seq;
        if (active.id == null) explicitBlank = true;
      }
      emit();
      if (reason) toast(reason);
    };
    if (!chatVisible() || active !== original) return reject();
    if (epoch !== steerEpoch) return reject('当前无法查看原对话，未带上卡片');
    const later = blocked();
    if (later) return reject(later);
    if (!ok) return reject('还没核对到这次回答的完整回复，未带上卡片');
    let node = data.nodes.get(headOf(data) ?? '');
    while (node && node.id !== card.messageId) node = data.nodes.get(node.parentKey ?? '');
    if (!node) return reject('这次回答不在当前分支，未带上卡片');
    if (active !== data) {
      cache.set(id, data);
      open(id, {synced: true});
    }
    const object = 'item:' + card.itemId, title = card.title;
    const chars = Array.from(card.answer);
    const answer = chars.length > 20 ? chars.slice(0, 9).join('') + '…' + chars.slice(-9).join('') : card.answer;
    setTopic({cardHead: headOf(data)!, label: '台面 · 当时答：' + answer + ' · ' + title,
      scope: {area: 'desk', object}, focus: {kind: 'butler_item', id: object, title, app_label: '台面'}});
  }

  function setTopic(next: Topic | null) { topic = next && next.label ? next : null; emit(); }
  function takeDraft(): string | null { const text = draft; if (text != null) { draft = null; emit(); } return text; }
  function takeDraftFiles(): UploadedFile[] {
    if (!draftFiles.length) return [];
    const out = [...draftFiles];
    draftFiles = [];
    emit();
    return out;
  }
  function setEffort(next: Effort) {
    effort = next === 'fast' || next === 'deep' ? next : 'auto';
    remember(EFFORT_KEY, effort === 'auto' ? null : effort);
    emit();
  }

  function reportStopOutcome(res: any) {
    if (res?.status === 'stopping') {
      toast(res?.detail || '已发出停止指令，正在等待后台安全停下…');
    } else if (res?.stopped === false && res?.status === 'done') {
      toast(res?.detail || '这一轮已完成，已保留完整回答');
    } else if (res?.stopped === false && res?.status === 'failed') {
      toast(res?.detail || '这一轮已结束，已保留原始状态');
    }
  }

  function stop() {
    const run = runs.get(active);
    if (!run) return;
    const id = active.nodes.get(run.key)?.id;
    if (id == null) { run.stopWanted = true; return; }
    void chatApi.stop(id)
      .then(reportStopOutcome)
      .catch((e: any) => toast(`没停下来：${e.message}`, 'error'));
  }

  /** 界面切了分支：把现在看到的这条路记成各层的选择 */
  function pickPath(keys: readonly string[]) {
    let changed = false;
    for (const key of keys) {
      const node = active.nodes.get(key);
      if (!node) continue;
      const slot = node.parentKey ?? '';
      if (active.picks.get(slot) !== key) { active.picks.set(slot, key); changed = true; }
    }
    if (changed) emit();
  }

  /** 按消息编号定位节点，若不在当前可见分支上则自动切换各层选择以展开该分支 */
  function focusMessageId(messageId: number): boolean {
    let target: Node | undefined;
    for (const n of active.nodes.values()) {
      if (n.id === messageId) { target = n; break; }
    }
    if (!target) return false;
    const keys: string[] = [];
    let cur: Node | undefined = target;
    const seen = new Set<string>();
    while (cur && !seen.has(cur.key)) {
      seen.add(cur.key);
      keys.push(cur.key);
      cur = cur.parentKey ? active.nodes.get(cur.parentKey) : undefined;
    }
    pickPath(keys.reverse());
    return true;
  }

  // ---- 模型 ----
  /** 她在不在线（家里离线时话排着等她，计划阶段 2.4）。读不到就不显示，不猜 */
  async function loadHer() {
    herAbort?.abort();
    const ctl = (herAbort = new AbortController());
    try {
      const got = await chatApi.her(ctl.signal);
      if (ctl.signal.aborted || herAbort !== ctl) return;
      const wasOffline = localOffline;
      markNetOk();
      if ((got.line || '') !== away || wasOffline !== localOffline) {
        away = got.line || '';
        emit();
      }
    } catch (e: any) {
      if (e?.name !== 'AbortError' && isLocalNetError(e) && !localOffline) {
        localOffline = true;
        emit();
      }
    } finally {
      if (herAbort === ctl) herAbort = null;
    }
  }
  async function loadModels({force = false} = {}) {
    if (modelsAbort && !force) return;
    modelsAbort?.abort();
    const ctl = (modelsAbort = new AbortController());
    try {
      const got = await chatApi.models(ctl.signal);
      if (ctl.signal.aborted || modelsAbort !== ctl) return;
      const def = (got.default || '').trim();
      const isSlotDef = def.toLowerCase().startsWith('slot/');
      defaultModel = def;
      defaultMeta = got.default_meta
        ?? (isSlotDef ? {managed: true, resolved_model: '', display_name: '默认模型', fallbacks: []} : null);
      models = (got.models || []).filter(m => !m.toLowerCase().startsWith('slot/') || m === def);
      if (def && !models.includes(def)) models = [def, ...models];   // default 不保证在列表里
      else if (isSlotDef && models[0] !== def) models = [def, ...models.filter(m => m !== def)];   // 托管默认项始终置顶
      modelsState = got.error ? 'partial' : 'ready';
      // 服务端给的 default 就是设置里的「虹夏对话模型」：照它显示（在设置页改了，回到这一页也跟着变）。
      // 只有刚在胶囊里换过、还没发出去的那一下留着你选的
      if (!picked || !model) model = def || models[0] || '';
      if (model && !models.includes(model)) models = [model, ...models];   // 列表没取全时也不丢掉正在用的那个
      saveBootCache();
    } catch (e: any) {
      if (e?.name === 'AbortError' || modelsAbort !== ctl) return;
      if (e?.status === 401 || e?.status === 403) forgetSteers();
      if (e?.status === 401) clearBootCache();
      modelsState = 'failed';
    } finally {
      if (modelsAbort === ctl) modelsAbort = null;
    }
    emit();
  }
  /** 换她用的模型：对下一句生效，那一句发出去时服务端把它存成她的对话模型 */
  function setModel(name: string) { model = name; picked = true; emit(); }

  // ---- 进出 ----
  function recoverIfNeeded(resumed = false) {
    if (disposed || !pageActive || (typeof document !== 'undefined' && document.visibilityState === 'hidden')) return;
    const now = Date.now();
    if (threadsState === 'failed' || (threadsState === 'loading' && listStartedAt > 0 && now - listStartedAt >= 4000)) {
      void loadThreads({silent: threads.length > 0 || pinned.length > 0});
    }
    if (resumed) runs.get(active)?.checkFinal?.();
    if (active.id != null && !runs.has(active)) {
      const stalled = active.loading && (active.syncStartedAt || 0) > 0 && now - (active.syncStartedAt || 0) >= 4000;
      // 离开前发出的 GET 可能只含旧回执；回到前台时用一次新核对取代它，不等下一轮轮询。
      if (active.error || stalled || (resumed && !localOffline)) void sync(active, {silent: active.nodes.size > 0, force: true});
      else if (!localOffline && [...active.nodes.values()].some(n => n.id != null && n.retry === 'sync')) {
        // 已有消息号、只是断流的回复：恢复联网时只读核对，不重发草稿，也不打断在途同步。
        void sync(active, {silent: true});
      }
    }
    if (modelsState === 'failed' || (!model && !modelsAbort)) {
      void loadModels({force: true});
    }
  }
  const onVisibleOrOnline = (event: Event) => {
    // 先回前台、后恢复网络时，也只在真正恢复那一次补读。
    const resumed = chatVisible() && (event.type === 'visibilitychange' || localOffline);
    if (typeof navigator === 'undefined' || navigator.onLine !== false) {
      if (localOffline) { localOffline = false; emit(); }
      void loadHer();
    }
    recoverIfNeeded(resumed);
    if (resumed && active.id == null && !localOffline && !runs.has(active) && !explicitBlank && !listAbort) {
      void loadThreads({silent: true});   // 首次列表在隐藏时到达，回来再选常驻话题。
    }
  };
  const onBrowserOffline = () => {
    if (!localOffline) { localOffline = true; emit(); }
  };
  const onShellConnChange = (ev: Event) => {
    const next = Boolean((ev as CustomEvent<{offline?: boolean}>).detail?.offline);
    if (next !== localOffline) {
      localOffline = next;
      emit();
      // 外壳确认重连时已有合并刷新；这里只恢复异常，本地离线标清掉后 online 不会再补拉。
      if (!next) { void loadHer(); recoverIfNeeded(); runs.get(active)?.checkFinal?.(); }
    }
  };

  let resourceRefreshTimer: ReturnType<typeof setTimeout> | undefined;
  const onResourceChanged = (ev: Event) => {
    const detail = (ev as CustomEvent<{collection?: string; chat_widgets_settled?: number} | undefined>).detail;
    const coll = String(detail?.collection || '');
    const settledWidgets = Number(detail?.chat_widgets_settled || 0);
    if (coll !== 'chat' && !(coll === 'workshop' && settledWidgets > 0)) return;
    if (active.id == null || runs.has(active)) return;
    clearTimeout(resourceRefreshTimer);
    resourceRefreshTimer = setTimeout(() => {
      if (chatVisible() && active.id != null && !runs.has(active)) {
        void sync(active, {silent: true, force: true});
      }
    }, 200);
  };

  function setActive(on: boolean) {
    const next = Boolean(on);
    if (pageActive === next) return;
    if (!next) { explicitOpenSeq++; if (topic?.cardHead) topic = null; }
    pageActive = next;
    if (next) runs.get(active)?.checkFinal?.();
    emit();
  }

  function retryLoad() {
    void loadThreads({silent: threads.length > 0 || pinned.length > 0});
    void loadHer();
    void loadModels({force: true});
    if (active.id != null && !runs.has(active)) void sync(active, {silent: active.nodes.size > 0, force: true});
    void adoptCurrent();
  }

  function start() {
    for (const key of STALE_KEYS) remember(key, null);
    const boot = readBootCache();
    const last = Number(recall(THREAD_KEY));
    const at = recall(THREAD_AT_KEY);
    if (boot) {
      if (boot.pinned.length) pinned = seenNow(boot.pinned);
      if (boot.threads.length) threads = seenNow(boot.threads);
      if (pinned.length || threads.length) threadsState = 'ready';
      if (boot.defaultModel) defaultModel = boot.defaultModel;
      if (boot.defaultMeta) defaultMeta = boot.defaultMeta;
      if (boot.model) {
        model = boot.model;
        models = [boot.model];
      }
      if (boot.active && Number.isInteger(last) && last > 0 && boot.active.id === last && boot.active.messages.length) {
        hydrateThreadFromMessages(boot.active.id, boot.active.messages, boot.active.hasMore, boot.active.earliestId);
      }
    }
    void loadThreads({silent: Boolean(pinned.length || threads.length)});
    void loadModels();
    void loadHer();
    awayTimer = setInterval(() => {
      if (pageActive && document.visibilityState !== 'hidden') {
        void loadHer();
        if (active.id != null && !runs.has(active)) void sync(active, {silent: true});
      }
    }, 12_000);
    if (typeof window !== 'undefined') {
      window.addEventListener('online', onVisibleOrOnline);
      window.addEventListener('offline', onBrowserOffline);
      window.addEventListener('hakoniwa:conn-change', onShellConnChange);
      window.addEventListener('hakoniwa:resource-changed', onResourceChanged);
    }
    if (typeof document !== 'undefined') document.addEventListener('visibilitychange', onVisibleOrOnline);
    const mainPin = pinned.find(t => t.pin === 'main') ?? pinned[0];
    if (Number.isInteger(last) && last > 0) { open(last); remember(THREAD_AT_KEY, at); }   // 恢复上次那段不算他刚点的
    else if (mainPin && !explicitBlank && !draft && !draftFiles.length) { open(mainPin.id, {userPicked: false}); }
    void adoptCurrent();
  }
  function refresh() {
    if (!chatVisible()) return;
    void loadThreads({silent: threads.length > 0 || pinned.length > 0});
    void loadHer();
    void loadModels({force: true});   // 回到这一页时再对一遍：她的对话模型可能在设置页改过，或者上次没取到
    if (active.id != null && !runs.has(active)) void sync(active, {silent: active.nodes.size > 0, force: true});
    void adoptCurrent();
  }

  return {
    subscribe(fn: () => void) { listeners.add(fn); return () => { listeners.delete(fn); }; },
    getSnapshot: () => snapshot,
    start, refresh, retryLoad, setActive, open, openRoot, continueCard, cancelCardCheck, send, steer, localSteers, undoItem, setMark,
    submitWidget, dismissWidget, reopenWidget, reconcileWidget, submitSecret, skipSecret, sendSecret, markItemDecided,
    setDraft, setDraftFiles, removeDraftFile, setTopic, takeDraft, takeDraftFiles, edit, regenerate, retry, stop, pickPath, focusMessageId,
    loadEarlierMessages, search, loadMore, loadArchived, hideArchived, rename, setArchived, setModel, setEffort, loadModels,
    isBusy: () => runs.has(active),
    dispose() {
      disposed = true;
      forgetSteers();
      clearInterval(awayTimer);
      clearTimeout(followupTimer);
      clearTimeout(resourceRefreshTimer);
      listAbort?.abort();
      archiveAbort?.abort();
      modelsAbort?.abort();
      herAbort?.abort();
      for (const item of cache.values()) item.syncAbort?.abort();
      active.syncAbort?.abort();
      if (typeof window !== 'undefined') {
        window.removeEventListener('online', onVisibleOrOnline);
        window.removeEventListener('offline', onBrowserOffline);
        window.removeEventListener('hakoniwa:conn-change', onShellConnChange);
        window.removeEventListener('hakoniwa:resource-changed', onResourceChanged);
      }
      if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', onVisibleOrOnline);
      clearTimeout(searchTimer);
      for (const run of following) run.abort.abort();   // 只是不再听：生成在服务端照常跑完，下次打开能接上
      following.clear();
      runs.clear();
      listeners.clear();
    },
  };
}

export type AskStore = ReturnType<typeof createAskStore>;
