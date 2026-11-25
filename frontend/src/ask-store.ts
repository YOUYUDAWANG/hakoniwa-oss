// 新对话页的状态：会话列表、每段对话的消息树、助手正在答的那一轮。
// 界面只读快照、调方法；和服务端怎么对话都收在这里。
import { ApiError, OFFLINE_WORDS, chatApi, readEvents } from './ask-api';
import type { DefaultModelMeta, Effort, Mark, Msg, OpItem, Part, Step, StreamEvent, ThreadInfo, UploadedFile } from './ask-api';

/** 树上的一条消息。key 从本地先画出来到服务端落库都不变，界面不会因为换了编号重画一遍。 */
export type Node = {
  key: string;
  id: number | null;            // 服务端编号；还没拿到时是 null
  parentKey: string | null;
  rawParentId?: number | null;  // 分页窗口顶部的父消息若尚未加载，记下原始 parent_id 以便加载更早消息后重连
  role: 'user' | 'assistant';
  model: string;                // 她答这一条时用的模型
  parts: Part[];
  status: Msg['status'];
  error: string;
  createdAt: Date;
  hasTime?: boolean;            // 是否有真实时间戳（区分夹具假消息与真实落库消息）
  /** 助手还在答的时候：实时思考、调工具前说的那句、多拍播报、在做哪一步、做过的步骤、你插的话、她已经做了什么。 */
  live?: {thinking?: string; said: string; beats?: string[]; status: string; steps: Step[]; steers: string[]; ops: Part[]; screen?: boolean};
  note?: string;                // 一句过程话，比如「连接断了，正在重连…」
  /** 失败后「重试」做什么：resend 原话再发一次（没送到）；sync 回服务端对一遍（送到了但没收完）；没有就是重新生成 */
  retry?: 'resend' | 'sync';
  draft?: {text: string; files: UploadedFile[]};   // resend 用
  mark?: Mark | null;           // 他在她这句话上点的：懂我 / 没懂 / 别发这种
};

export type ThreadView = {
  uid: string;                  // 这段对话在本页的稳定标识（新对话落库前后不变），界面按它整段重挂
  id: number | null;            // 服务端编号；null = 还没发过话的新对话
  nodes: Node[];                // 整棵树，父在前
  headKey: string | null;       // 当前看的这条路的最后一条
  loading: boolean;
  hasMore: boolean;             // 是否还有更早的历史消息可按需加载
  loadingEarlier: boolean;
  error: string;                // 这段对话没取到时的一句话
  running: boolean;
};

/** 从别的页面带进整页对话的那一页（计划阶段 2.2/2.6）：输入框上一个「在看：日历 11-18」，能去掉。
 * 带着它发的那一句照旧按页面话题隔离（用户 11-16：「同一段，那句照旧隔离」），所以一定要看得见、能去掉。 */
export type Topic = {label: string; focus: Record<string, unknown>; scope: {area: string; object: string}};

export type AskSnapshot = {
  threads: ThreadInfo[];
  threadsState: 'loading' | 'ready' | 'failed';
  more: boolean;
  query: string;
  searching: boolean;
  archived: ThreadInfo[] | null;   // null = 还没展开看过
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
  topic: Topic | null;
  pinned: ThreadInfo[];   // 顶置唯一常驻主对话：「助手」（pin='main'）
};

type ThreadData = {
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
};

type Run = {
  data: ThreadData;
  key: string;                  // 正在生成的那条回复
  abort: AbortController;
  seq: number;                  // 收到的最后一个事件号，断了从这里接
  userKey?: string;             // 这一轮本地先画的那句话
  stopWanted?: boolean;         // 还没拿到编号就点了停止：拿到后补发
  fromStart?: boolean;          // 从头接（after=0）：第一段增量来之前先清掉已有的半截文字，不然会重复
};

const THREAD_KEY = 'hk.ask.thread';
const EFFORT_KEY = 'hk.ask.effort';
const PAGE_MSG_LIMIT = 120;
// 这一页最后一次由他自己定下「看哪一段」的时刻（点开一段、点新对话、在这里发话）。比它更晚他在气泡里说过话，
// 这一页就跟到那一段去（两个入口认同一个「当前这一段」，2026-11-22）；他自己后点开的不被抢走
const THREAD_AT_KEY = 'hk.ask.thread.at';
const pickedNow = () => remember(THREAD_AT_KEY, String(Date.now()));
const readEffort = (): Effort => {
  const raw = recall(EFFORT_KEY);
  return raw === 'fast' || raw === 'deep' ? raw : 'auto';
};
// 这一页早先的版本在本机记过「上次用的模型」和「助手开关」：现在她用哪个模型只有服务端设置里那一份，开关也没有了。start() 里把旧的清掉
const STALE_KEYS = ['hk.ask.model', 'hk.ask.nijika'];
const RETRY_MS = [1000, 2000, 4000];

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
  let models: string[] = [];
  let modelsState: AskSnapshot['modelsState'] = 'loading';
  let defaultModel = '';
  let defaultMeta: DefaultModelMeta | null = null;
  let away = '';
  // 打开过的那段什么时候看的：列表刷新拿回来的「未读」要是早于这个时刻，是服务端清标记之前取的旧状态，不算（2026-11-16 线上验收看到）
  const seenAt = new Map<number, number>();
  const seenNow = (list: ThreadInfo[]) => list.map(t => (t.unread && (seenAt.get(t.id) ?? 0) >= Date.parse(t.updated_at || '') ? {...t, unread: false} : t));
  let awayTimer: ReturnType<typeof setInterval> | undefined;
  let model = '';       // 胶囊里现在显示的：她用哪个模型。真源是服务端设置里的「助手对话模型」，这里不另记一份
  let picked = false;   // 刚在胶囊里换过、还没随一句话发出去（发出去时服务端才把它存成她的对话模型）
  let effort: Effort = readEffort();
  let draft: string | null = null;
  let draftFiles: UploadedFile[] = [];
  let topic: Topic | null = null;
  let explicitBlank = false;   // 用户主动点了「+ 新开话题」时留在新次对话，不被默认主对话覆盖
  let listAbort: AbortController | null = null;
  let disposed = false;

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
  /** 从给定节点往下走默认路径到叶子 */
  const walkLeaf = (data: ThreadData, startKey: string): Node => {
    let cur = data.nodes.get(startKey)!;
    for (;;) {
      const kids = childrenOf(data, cur.key);
      if (!kids.length) return cur;
      const picked = data.picks.get(cur.key);
      cur = kids.find(k => k.key === picked) ?? kids[kids.length - 1];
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
  const build = (): AskSnapshot => ({
    threads, threadsState, more, query, searching, archived, models, modelsState, defaultModel, defaultMeta, model, effort, draft, draftFiles, away, topic, pinned,
    active: {
      uid: active.uid, id: active.id, nodes: nodesOf(active), headKey: headOf(active),
      loading: active.loading, hasMore: active.hasMore, loadingEarlier: active.loadingEarlier,
      error: active.error, running: runs.has(active),
    },
  });
  snapshot = build();
  const emit = () => { if (disposed) return; snapshot = build(); listeners.forEach(fn => fn()); };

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
  });

  // ---- 会话列表 ----
  const upsertThread = (t: ThreadInfo, {toTop = false} = {}) => {
    if (pins && t.pin) { pinned = pinned.map(x => (x.id === t.id ? {...x, ...t} : x)); return; }   // 常驻的留在自己那一组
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
    const cur = threads.find(x => x.id === id) ?? archived?.find(x => x.id === id);
    upsertThread({...(cur ?? {id, title: ''}), ...patch}, opts);
  };

  async function loadThreads({silent = false} = {}) {
    listAbort?.abort();
    const ctl = (listAbort = new AbortController());
    if (!silent && !threads.length) threadsState = 'loading';
    if (query) searching = true;
    emit();
    try {
      const got = await chatApi.threads({q: query || undefined, pins: pins && !query, signal: ctl.signal});
      if (ctl.signal.aborted) return;
      threads = seenNow(got.threads || []);
      if (got.pinned) {
        pinned = seenNow(got.pinned);
        if (pinned.length > 0 && active.id == null && !active.nodes.size && !explicitBlank && !runs.has(active) && !draft && !draftFiles.length) {
          open(pinned[0].id, {userPicked: false});
        }
      }
      more = Boolean(got.more);
      threadsState = 'ready';
    } catch (e: any) {
      if (e?.name === 'AbortError') return;
      if (!threads.length) threadsState = 'failed';
      if (!silent) toast(`对话列表没取到：${e.message}`, 'error');
    } finally {
      if (listAbort === ctl) { searching = false; listAbort = null; }
      emit();
    }
  }

  async function loadMore() {
    const last = threads[threads.length - 1];
    if (!last?.updated_at || !more) return;
    try {
      const got = await chatApi.threads({q: query || undefined, before: last.updated_at});
      const seen = new Set(threads.map(t => t.id));
      threads = [...threads, ...(got.threads || []).filter(t => !seen.has(t.id))];
      more = Boolean(got.more);
    } catch (e: any) { toast(`更早的对话没取到：${e.message}`, 'error'); }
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
    try { archived = (await chatApi.threads({archived: true, limit: 100})).threads || []; }
    catch (e: any) { toast(`归档的对话没取到：${e.message}`, 'error'); }
    emit();
  }
  function hideArchived() { archived = null; emit(); }

  async function rename(id: number, title: string) {
    const clean = title.replace(/\s+/g, ' ').trim().slice(0, 80);   // 留空 = 恢复成没起名，下次回复后会自动再起
    const cur = threads.find(t => t.id === id) ?? archived?.find(t => t.id === id);
    if (!cur || clean === cur.title) return;
    try { upsertThread((await chatApi.patchThread(id, {title: clean})).thread); }
    catch (e: any) { toast(`没改成：${e.message}`, 'error'); }
    emit();
  }

  async function setArchived(id: number, value: boolean) {
    try {
      const got = (await chatApi.patchThread(id, {archived: value})).thread;
      upsertThread({...got, archived: value}, {toTop: !value});
      if (value && active.id === id) open(pinned[0]?.id ?? null);
    } catch (e: any) { toast(`没${value ? '归档' : '找回'}：${e.message}`, 'error'); }
    emit();
  }

  // ---- 打开一段对话 ----
  function open(id: number | null, {userPicked = true}: {userPicked?: boolean} = {}) {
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
    if (active.id === id) {   // 已经开着（比如点推送回到正开着的这一段）：再对一遍，她刚写进来的那条才看得到
      if (!runs.has(active)) void sync(active);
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
    remember(THREAD_KEY, String(id));
    if (userPicked) pickedNow();
    emit();
    void sync(data);
  }

  // 他在气泡里（或别的设备上）说过话、比这一页上次定下看哪一段更晚：跟到那一段。这一页正在出字时不动
  async function adoptCurrent() {
    try {
      const cur = await chatApi.current();
      const spoken = cur.thread && cur.spoken_at ? Date.parse(cur.spoken_at) : NaN;
      if (!cur.thread || !(spoken > (Number(recall(THREAD_AT_KEY)) || 0))) return;
      if (active.id === cur.thread.id || runs.has(active)) return;
      open(cur.thread.id);
    } catch { /* 取不到就留在原来那一段 */ }
  }

  /** 和服务端对一遍这段对话：取最新一页窗口，发现还在生成的那条就接上 */
  async function sync(data: ThreadData) {
    if (data.id == null || data.loading || runs.has(data)) return;
    data.loading = true; data.error = '';
    emit();
    try {
      const got = await chatApi.thread(data.id, {limit: PAGE_MSG_LIMIT});
      if (runs.has(data)) return;   // 等的这一下里又发了话：以正在进行的为准
      const sorted = [...(got.messages || [])].sort((a, b) => a.id - b.id);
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
      const next = new Map<string, Node>();
      for (const old of keptOlder) next.set(old.key, old);
      for (const m of sorted) {
        const key = keyById.get(m.id)!;
        const pKey = m.parent_id == null || !keyById.has(m.parent_id) ? null : keyById.get(m.parent_id)!;
        next.set(key, {...fromMsg(data, m, key), parentKey: pKey, rawParentId: m.parent_id});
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
    } catch (e: any) {
      if (e?.status === 404) {   // 记着的那段已经不在了：回到主对话或新对话，不停在一页错误上
        cache.delete(data.id);
        threads = threads.filter(t => t.id !== data.id);
        if (active === data) {
          if (pinned[0] && pinned[0].id !== data.id) open(pinned[0].id, {userPicked: false});
          else { active = blank(); remember(THREAD_KEY, null); }
        }
      } else data.error = e.message || OFFLINE_WORDS;
    } finally {
      data.loading = false;
      emit();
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
        // 标题要等第一条回复结束才起：这之前列表里先用你的第一句顶着
        const said = user ? textOf(user.parts).slice(0, 60) : '';
        touchThread(thread.id, {...thread, ...(!thread.preview && said ? {preview: said} : {})}, {toTop: true});
      }
      if (user && run.userKey) data.nodes.set(run.userKey, {...fromMsg(data, user, run.userKey), parentKey: data.nodes.get(run.userKey)?.parentKey ?? null});
      const mine = data.nodes.get(run.key);
      // 服务端的编号可能对应一条已经在树上的记录（接着读流时）：只补编号和模型，内容由后面的快照来写
      patchNode(data, run.key, {id: assistant.id, model: assistant.model || mine?.model || '', createdAt: assistant.created_at ? new Date(assistant.created_at) : mine?.createdAt ?? new Date()});
      if (run.fromStart) { patchNode(data, run.key, {parts: []}); run.fromStart = false; }
      if (run.stopWanted) {
        run.stopWanted = false;
        void chatApi.stop(assistant.id).catch((e: any) => toast(`没停下来：${e?.message || '请重试'}`, 'error'));
      }
      picked = false;   // 这一句送到了：选的模型服务端已经存成她的对话模型，往后以它那边为准
    } else if (ev.name === 'nijika') {
      // 整份快照：正文、实时思考、她说的那句、状态、步骤、你插的话、她做了什么都照它的换，不往上叠
      const {thinking = '', said = '', beats, status = '', text = '', steps, steers, ops, screen} = ev.data;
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
          screen: screen === true,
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
    }
  }

  /** 读一条事件流直到结束；中途断了就从断的地方接，接不上再说人话 */
  async function follow(run: Run, connect: () => Promise<Response>) {
    const {data} = run;
    let finished = false;
    let attempt = 0;
    let next = connect;
    following.add(run);
    // 回复一结束这一轮就算完（可以接着发下一句）；流还开着是在等标题，标题在 done 之后才来
    const settle = () => {
      finished = true;
      if (runs.get(data) === run) runs.delete(data);
      const parts = data.nodes.get(run.key)?.parts;
      try { onRunFinished(parts); } catch { /* 壳那边刷新出错不该影响这一页 */ }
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
          const node = data.nodes.get(run.key);
          const started = node?.id != null;
          // 请求被服务端明确拒了（参数不对、模型不可用……）：重连没用，直接说原因
          if (e instanceof ApiError && !e.offline && e.status) { fail(run, e.message, started ? undefined : 'resend'); return; }
          if (!started) { fail(run, e instanceof ApiError ? e.message : OFFLINE_WORDS, 'resend'); return; }
          if (attempt >= RETRY_MS.length) { fail(run, '网络断了，这条回复没收完', 'sync'); return; }
          patchNode(data, run.key, {note: '连接断了，正在重连…'});
          emit();
          await sleep(RETRY_MS[attempt++], run.abort.signal);
          if (run.abort.signal.aborted) return;
          const id = node!.id!;
          next = () => chatApi.events(id, run.seq, run.abort.signal);
        }
      }
    } finally {
      following.delete(run);
      if (runs.get(data) === run) runs.delete(data);
      emit();
      // 标题没等到（连接先断了，或这一轮是接着读的）：过一会儿对一下列表
      const info = data.id != null ? threads.find(t => t.id === data.id) : null;
      if (finished && info && !info.title && !disposed) setTimeout(() => { if (!disposed) void loadThreads({silent: true}); }, 1500);
    }
  }

  function fail(run: Run, message: string, retry?: Node['retry']) {
    patchNode(run.data, run.key, {status: 'failed', error: message, retry, note: ''});
  }

  type Outgoing = {text: string; files: UploadedFile[]; parentKey: string | null; topic?: Topic | null};
  async function post(data: ThreadData, out: Outgoing) {
    if (runs.has(data)) return;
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
    data.nodes.set(replyKey, {key: replyKey, id: null, parentKey: userKey, role: 'assistant', model, parts: [], status: 'streaming', error: '', createdAt: now, hasTime: true,
      draft: {text: out.text, files: out.files}});
    data.picks.set(out.parentKey ?? '', userKey);
    const run: Run = {data, key: replyKey, userKey, abort: new AbortController(), seq: 0};
    runs.set(data, run);
    emit();
    const sentEffort = effort;
    void follow(run, async () => {
      if (data.id == null) {
        const made = (await chatApi.createThread()).thread;
        data.id = made.id;
        cache.set(made.id, data);
        if (active === data) remember(THREAD_KEY, String(made.id));
      }
      const parent = out.parentKey ? data.nodes.get(out.parentKey)?.id ?? null : null;
      const page = out.topic ? {focus: out.topic.focus, scope: out.topic.scope} : {};
      return chatApi.send(
        data.id!,
        {parent_id: parent, text: out.text, file_ids: out.files.map(f => f.id), model, ...(sentEffort !== 'auto' ? {effort: sentEffort} : {}), ...page},
        run.abort.signal,
      );
    });
  }

  function send(text: string, files: UploadedFile[]) {
    pickedNow();
    const allFiles = draftFiles.length ? [...draftFiles, ...files] : files;
    if (draftFiles.length) draftFiles = [];
    const clean = text.trim();
    if (!clean && !allFiles.length) return;
    void post(active, {text: clean, files: allFiles, parentKey: headOf(active), topic});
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
      data.nodes.delete(key);
      if (user) data.nodes.delete(user.key);
      void post(data, {text: node.draft.text, files: node.draft.files, parentKey: user?.parentKey ?? null});
    } else if (node.retry === 'sync') {
      void sync(data);
    } else regenerate(key);
  }

  /** 插话：她还在答的时候又说一句，插进当前这一轮（用户 2026-11-14：「和她对话的时候默认就是要steer模式」）。
   *  返回这句话有没有被接走（接走了输入框才清空）。她其实刚答完时改成发新的一句。 */
  async function steer(text: string): Promise<boolean> {
    const clean = text.trim();
    const data = active;
    const run = runs.get(data);
    if (!clean) return false;
    if (!run) { send(clean, []); return true; }
    // 刚发出去、还没拿到这条回复的编号：等它一下（最多两秒）
    for (let i = 0; i < 20 && data.nodes.get(run.key)?.id == null && runs.get(data) === run; i++) await new Promise(r => setTimeout(r, 100));
    const id = data.nodes.get(run.key)?.id;
    if (id == null) { toast('她这一轮还没起来，稍等一下再说'); return false; }
    try {
      const got = await chatApi.steer(id, clean);
      const cur = data.nodes.get(run.key);
      // 服务端随后会推一份带着这句话的快照；先照它回的画上，不等
      if (cur?.status === 'streaming') patchNode(data, run.key, {live: {said: '', status: '', steps: [], ops: [], ...cur.live, steers: got.steers || []}});
      emit();
      return true;
    } catch (e: any) {
      if (e?.status === 409 && !runs.has(data)) { void post(data, {text: clean, files: [], parentKey: headOf(data)}); return true; }   // 她刚好答完：当成新的一句
      toast(e?.status === 409 ? '她刚答完这一轮，再发一次就是新的一句' : `没插进去：${e.message}`, 'error');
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
    const card = node.parts.find(p => p.type === 'widget' && p.id === widgetId) as {prompt?: string; mode?: string} | undefined;
    const promptTxt = String(card?.prompt || '');
    const chosenSummary = (submission.summary || submission.label || submission.value || (submission.values || []).join('、') || '已提交').trim();
    const userSay = promptTxt ? `（就「${promptTxt.slice(0, 40)}」我选：${chosenSummary}）` : chosenSummary;
    patchNode(data, key, {
      parts: node.parts.map(p => {
        if (p.type === 'widget' && p.id === widgetId) return {...p, state: 'answered', chosen: chosenSummary};
        if (p.type === 'suggestions' && (p.state ?? 'open') === 'open') return {...p, state: 'dismissed'};
        return p;
      }),
    });
    const userKey = nextKey('m');
    const replyKey = nextKey('m');
    const now = new Date();
    data.nodes.set(userKey, {key: userKey, id: null, parentKey: key, role: 'user', model: '', parts: [{type: 'text', text: userSay}], status: 'done', error: '', createdAt: now, hasTime: true});
    data.nodes.set(replyKey, {key: replyKey, id: null, parentKey: userKey, role: 'assistant', model, parts: [], status: 'streaming', error: '', createdAt: now, hasTime: true});
    data.picks.set(key, userKey);
    const run: Run = {data, key: replyKey, userKey, abort: new AbortController(), seq: 0};
    runs.set(data, run);
    emit();
    const payload = {
      widget_id: widgetId,
      ...(submission.value ? {value: submission.value} : {}),
      ...(submission.values ? {values: submission.values} : {}),
      ...(submission.answers ? {answers: submission.answers} : {}),
      ...(submission.custom ? {custom: submission.custom} : {}),
      ...(submission.label ? {label: submission.label} : {}),
      model,
    };
    void follow(run, () => chatApi.submitWidget(sourceId, payload, run.abort.signal)).then(() => {
      const made = data.nodes.get(replyKey);
      if (made && made.id == null && made.status === 'failed') {
        patchNode(data, key, {parts: prevParts});
        data.nodes.delete(replyKey);
        data.nodes.delete(userKey);
        if (prevPick === undefined) data.picks.delete(key);
        else data.picks.set(key, prevPick);
        toast(`没能提交选项：${made.error}`, 'error');
        emit();
        if (!runs.has(data)) void sync(data);
      }
    });
  }

  async function dismissWidget(key: string, widgetId: string) {
    const data = active;
    const node = data.nodes.get(key);
    if (!node || node.id == null) return;
    const prevParts = node.parts;
    patchNode(data, key, {
      parts: node.parts.map(p => ((p.type === 'widget' || p.type === 'suggestions') && p.id === widgetId ? {...p, state: 'dismissed'} : p)),
    });
    emit();
    try {
      await chatApi.dismissWidget(node.id, widgetId);
    } catch (e: any) {
      patchNode(data, key, {parts: prevParts});
      toast(`没能略过：${e?.message || '请重试'}`, 'error');
      emit();
    }
  }

  /** 提交零知识密钥（响应助手的 secret_request）：明文只经单次 POST 直达一次性加密转交，绝不进消息树与日志 */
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
  function markItemDecided(key: string, itemId: number, resultLabel: string) {
    const data = active;
    const node = data.nodes.get(key);
    if (node) {
      const updateParts = (pts: Part[]): Part[] => pts.map(p => {
        if (p.type === 'approval' && p.item_id === itemId) return {...p, state: 'decided', status: 'decided', result: resultLabel};
        if (p.type === 'items' && Array.isArray(p.items)) {
          return {
            ...p,
            items: (p.items as OpItem[]).map(it => (it.id === itemId && it.state === 'ask'
              ? {...it, state: 'decided' as const, result: resultLabel}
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
  function setTopic(next: Topic | null) { topic = next && next.label ? next : null; emit(); }
  function takeDraft(): string | null { const text = draft; if (text != null) { draft = null; emit(); } return text; }
  function setEffort(next: Effort) {
    effort = next === 'fast' || next === 'deep' ? next : 'auto';
    remember(EFFORT_KEY, effort === 'auto' ? null : effort);
    emit();
  }

  function stop() {
    const run = runs.get(active);
    if (!run) return;
    const id = active.nodes.get(run.key)?.id;
    if (id == null) { run.stopWanted = true; return; }
    void chatApi.stop(id).catch((e: any) => toast(`没停下来：${e.message}`, 'error'));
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
    try {
      const got = await chatApi.her();
      if ((got.line || '') !== away) { away = got.line || ''; emit(); }
    } catch { /* 下一次再看 */ }
  }
  async function loadModels() {
    try {
      const got = await chatApi.models();
      const def = (got.default || '').trim();
      const isSlotDef = def.toLowerCase().startsWith('slot/');
      defaultModel = def;
      defaultMeta = got.default_meta
        ?? (isSlotDef ? {managed: true, resolved_model: '', display_name: '默认模型', fallbacks: []} : null);
      models = (got.models || []).filter(m => !m.toLowerCase().startsWith('slot/') || m === def);
      if (def && !models.includes(def)) models = [def, ...models];   // default 不保证在列表里
      else if (isSlotDef && models[0] !== def) models = [def, ...models.filter(m => m !== def)];   // 托管默认项始终置顶
      modelsState = got.error ? 'partial' : 'ready';
      // 服务端给的 default 就是设置里的「助手对话模型」：照它显示（在设置页改了，回到这一页也跟着变）。
      // 只有刚在胶囊里换过、还没发出去的那一下留着你选的
      if (!picked || !model) model = def || models[0] || '';
      if (model && !models.includes(model)) models = [model, ...models];   // 列表没取全时也不丢掉正在用的那个
    } catch { modelsState = 'failed'; }
    emit();
  }
  /** 换她用的模型：对下一句生效，那一句发出去时服务端把它存成她的对话模型 */
  function setModel(name: string) { model = name; picked = true; emit(); }

  // ---- 进出 ----
  function start() {
    for (const key of STALE_KEYS) remember(key, null);
    void loadThreads();
    void loadModels();
    void loadHer();
    awayTimer = setInterval(() => { if (document.visibilityState !== 'hidden') void loadHer(); }, 30_000);
    const last = Number(recall(THREAD_KEY));
    const at = recall(THREAD_AT_KEY);
    if (Number.isInteger(last) && last > 0) { open(last); remember(THREAD_AT_KEY, at); }   // 恢复上次那段不算他刚点的
    void adoptCurrent();
  }
  function refresh() {
    void loadThreads({silent: true});
    void loadHer();
    void loadModels();   // 回到这一页时再对一遍：她的对话模型可能在设置页改过，或者上次没取到
    if (active.id != null && !runs.has(active)) void sync(active);
    void adoptCurrent();
  }

  return {
    subscribe(fn: () => void) { listeners.add(fn); return () => { listeners.delete(fn); }; },
    getSnapshot: () => snapshot,
    start, refresh, open, openRoot, send, steer, undoItem, setMark,
    submitWidget, dismissWidget, submitSecret, skipSecret, sendSecret, markItemDecided,
    setDraft, setDraftFiles, removeDraftFile, setTopic, takeDraft, edit, regenerate, retry, stop, pickPath, focusMessageId,
    loadEarlierMessages, search, loadMore, loadArchived, hideArchived, rename, setArchived, setModel, setEffort, loadModels,
    isBusy: () => runs.has(active),
    dispose() {
      disposed = true;
      clearInterval(awayTimer);
      listAbort?.abort();
      clearTimeout(searchTimer);
      for (const run of following) run.abort.abort();   // 只是不再听：生成在服务端照常跑完，下次打开能接上
      following.clear();
      runs.clear();
      listeners.clear();
    },
  };
}

export type AskStore = ReturnType<typeof createAskStore>;
