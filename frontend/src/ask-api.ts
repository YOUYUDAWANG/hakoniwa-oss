// 新对话页的接口层（/api/chat/*，后端是 hakoniwa/plain_chat.py）。这一页只和助手说话。
// 发一句是 POST 返回的事件流，所以用 fetch 读流，不用 EventSource（它只能 GET）。

export type Part =
  | {type: 'text'; text: string}
  | {type: 'thinking'; text: string}
  | {type: 'image'; file_id: string; name?: string}
  | {type: 'file'; file_id: string; name?: string; chars?: number}
  // 别的部件按类型分发，不认识的忽略：tool（她做过的步骤汇成的一条）、steer（她答这一轮时你插的话）、
  // page（她做了或改了的作品）、goto（她写过的页面）、items（她直接做了的事、提了等你定的事）
  | {type: string; [key: string]: unknown};

export type Effort = 'auto' | 'fast' | 'deep';

/** 她这一轮留下的一件事：done 直接做了（can_undo 时能撤销）、undone 已经撤销、ask 等你定 */
export type OpItemOption = {label: string; does: 'accept' | 'reject' | 'later' | 'answer' | string; recommended?: boolean; then?: string; url?: string};
export type OpItem = {
  id: number;
  title: string;
  state: 'done' | 'undone' | 'ask' | 'decided';
  can_undo?: boolean;
  kind?: string;
  due?: string | null;
  did?: string;
  high_risk?: boolean;
  options?: OpItemOption[];
  result?: string;
};

/** 助手这一轮里的一步：做了什么、成没成 */
export type Step = {label: string; ok: boolean};

/** 他对她某一句话的态度（2026-11-22，后端 hakoniwa/growth.py）：got 懂我、missed 没懂、dont 别发这种 */
export type Mark = 'got' | 'missed' | 'dont';

export type Msg = {
  id: number;
  parent_id: number | null;
  role: 'user' | 'assistant';
  speaker?: string;
  model?: string;
  parts: Part[];
  status: 'streaming' | 'done' | 'failed' | 'stopped';
  error?: string;
  created_at?: string;
  mark?: Mark;
};

export type ThreadInfo = {
  id: number;
  title: string;
  model?: string;
  archived?: boolean;
  updated_at?: string;
  preview?: string;
  hit?: string;   // 搜索时命中消息正文的那一小段
  unread?: boolean; // 她先开口写进来、他还没打开看过（计划阶段 1.3）
  pin?: string | null; // 常驻对话的键（计划阶段 2.5：mercari / hakoniwa / music）；普通对话是 null
};

export type UploadedFile = {id: string; name: string; mime: string; size: number; kind: 'image' | 'file'; chars?: number; truncated?: boolean};

export type WidgetOption = {label: string; value: string; description?: string; style?: 'default' | 'primary' | 'danger'; recommended?: boolean};
export type WidgetQuestion = {
  id: string;
  prompt: string;
  help_text?: string;
  multi?: boolean;
  allow_custom?: boolean;
  options: WidgetOption[];
};
export type WidgetPart = {
  type: 'widget';
  id: string;
  mode?: 'single' | 'multi' | 'form';
  presentation?: 'inline' | 'modal';
  prompt: string;
  help_text?: string;
  options: WidgetOption[];
  questions?: WidgetQuestion[];
  min_select?: number;
  max_select?: number;
  allow_custom?: boolean;
  dismiss_on_move_on?: boolean;
  state?: 'open' | 'answered' | 'dismissed';
  chosen?: string;
  answers?: Record<string, unknown>;
};
export type SecretRequestPart = {
  type: 'secret_request';
  id: string;
  label: string;
  name: string;
  description?: string;
  placeholder?: string;
  url?: string;
  multiline?: boolean;
  allow_save?: boolean;
  default_save?: boolean;
  in_vault?: boolean;
  saved_to_vault?: boolean;
  state?: 'open' | 'provided' | 'skipped';
};
export type SecretSentPart = {
  type: 'secret_sent';
  label: string;
  name: string;
  saved_to_vault?: boolean;
  from_vault?: boolean;
};
export type SuggestionItem = {label: string; text: string; mode?: 'send' | 'fill'};
export type SuggestionsPart = {
  type: 'suggestions';
  id: string;
  items: SuggestionItem[];
  dismiss_on_move_on?: boolean;
  state?: 'open' | 'dismissed';
};
export type ApprovalPart = {
  type: 'approval';
  id: string;
  item_id: number;
  kind?: string;
  title: string;
  did?: string;
  why?: string;
  due?: string | null;
  high_risk?: boolean;
  options?: OpItemOption[];
  state?: string;
  status?: string;
  result?: string;
};
export type VaultEntry = {name: string; label: string; updated_at?: string | null};
export type ButlerItemDetail = {
  id: number;
  kind: string;
  title: string;
  why?: string;
  did?: string;
  detail?: string;
  due?: string | null;
  status: string;
  result?: string;
  can_undo?: boolean;
  evidence?: {label: string; text: string}[];
  options?: OpItemOption[];
  action?: {type?: string; [key: string]: unknown};
};
export type OutlineItem = {message_id: number; summary: string; at: string};

export type StreamEvent =
  | {seq: number; name: 'start'; data: {thread?: ThreadInfo; user?: Msg | null; assistant: Msg}}
  // 她的进度是整份快照（她说的那句、多拍过渡播报、实时思考、在做哪一步、已出的正文、做过的步骤），收到就整份替换
  | {seq: number; name: 'nijika'; data: {message_id: number; thinking?: string; said?: string; beats?: string[]; status?: string; text?: string; steps?: Step[]; steers?: string[]; ops?: Part[]; screen?: boolean}}
  | {seq: number; name: 'title'; data: {thread_id: number; title: string}}
  | {seq: number; name: 'done'; data: {message: Msg; usage?: {in: number; out: number}}}
  | {seq: number; name: 'error'; data: {message: Msg}};

export class ApiError extends Error {
  status: number;
  /** 请求根本没到服务端（断网、网关没回）：这种可以原样再发一次 */
  offline: boolean;
  constructor(message: string, status = 0, offline = false) {
    super(message);
    this.status = status;
    this.offline = offline;
  }
}

// 部署重启时 Cloudflare 替箱庭回的 502/52x 正文是英文，换成和别的页同一句人话（lib.js 的 GATEWAY_WORDS）
const GATEWAY = new Set([502, 503, 504, 520, 521, 522, 523, 524, 530]);
const GATEWAY_WORDS = '箱庭正在更新，过几秒会自己好';
export const OFFLINE_WORDS = '网络断了，没连上箱庭';

async function failure(res: Response): Promise<ApiError> {
  const body = await res.json().catch(() => ({} as any));
  // 箱庭自己回的错都带 detail 或 error（重启中发消息的 503 也是）：照它说的显示。两样都没有才是网关替它回的
  if (GATEWAY.has(res.status) && !body?.error && !body?.detail) return new ApiError(GATEWAY_WORDS, res.status, true);
  if (res.status === 503) return new ApiError(String(body.detail || body.error), 503, true);   // 没处理这句话，可以原样再发
  if (res.status === 401) return new ApiError('登录过期了，刷新页面重新登录', 401);
  return new ApiError(String(body?.detail || body?.error || `请求没成功（${res.status}）`), res.status);
}

async function call(path: string, init: RequestInit = {}): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(path, {credentials: 'same-origin', ...init});
  } catch (err: any) {
    if (err?.name === 'AbortError') throw err;
    throw new ApiError(OFFLINE_WORDS, 0, true);
  }
  if (!res.ok) throw await failure(res);
  return res;
}

async function json<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await call(path, {...init, headers: {Accept: 'application/json', ...(init.headers || {})}});
  return res.json() as Promise<T>;
}

const body = (data: unknown): RequestInit => ({
  method: 'POST',
  headers: {'Content-Type': 'application/json'},
  body: JSON.stringify(data ?? {}),
});
const streamInit = (init: RequestInit, signal: AbortSignal): RequestInit => ({
  ...init, signal, headers: {...(init.headers || {}), Accept: 'text/event-stream'},
});

export const fileUrl = (id: string) => `/api/chat/files/${encodeURIComponent(id)}`;

/** 整页对话右边「她这边」（计划阶段 2.6）：这段对话带着的页面、她挂着的事、她在不在线在不在忙、她做过的东西、后台任务进度 */
export type SideMemory = {kind: 'portrait' | 'note' | 'journal' | string; text: string; meta: string};

export type TaskPhase = 'running' | 'queued' | 'waiting' | 'stalled' | 'failed' | 'done';

export type BackgroundTask = {
  id: string;
  kind: 'gdrive' | 'dispatch' | 'deliverable' | 't3' | string;
  kind_label: string;
  title: string;
  phase: TaskPhase;
  status_text: string;
  detail: string;
  progress: number | null;
  progress_label: string;
  updated_at: string | null;
  started_at: string | null;
  age_label: string;
  stale: boolean;
  here: boolean;
  item_id?: number;
  deliverable_id?: number;
};

export type HerSide = {
  topics: {label: string; at: string}[];
  outline?: OutlineItem[];
  memories?: SideMemory[];
  remembers: {id: number; title: string; next_look: string | null; waiting_for: string; status: string; here: boolean}[];
  remembers_total: number;
  her: {online: boolean; ever: boolean; last_seen_at: string | null; busy: boolean; line: string};
  made: {kind: 'page' | 'file' | 'image'; slug?: string; file_id?: string; name: string; at: string}[];
  tasks?: BackgroundTask[];
  tasks_sampled_at?: string;
};
/** 她的屏幕（助手的电脑）：连不上不算出错，reachable=false */
export type HerScreen = {configured: boolean; reachable: boolean; running?: boolean; sampled_at: string; lease?: {holder: string}; detail?: string};

export type DefaultModelMeta = {
  managed: boolean;
  resolved_model: string;
  display_name: string;
  fallbacks?: string[];
};

export const chatApi = {
  models: () => json<{models: string[]; default: string; default_meta?: DefaultModelMeta; error?: string}>('/api/chat/models'),
  /** 「当前这一段」：他最后说过话的那一段。气泡和这一页都认它（2026-11-22） */
  current: () => json<{thread: ThreadInfo | null; spoken_at: string | null; fresh: boolean}>('/api/chat/current'),
  /** 她在不在线；不在线时 line 是那一行「助手现在不在线（最后在线 …）」（计划阶段 2.4） */
  her: () => json<{online: boolean; ever: boolean; last_seen_at: string | null; line: string}>('/api/chat/her'),
  side: (threadId: number | null, signal?: AbortSignal, headId?: number | null) => {
    const q = new URLSearchParams();
    if (threadId != null) q.set('thread', String(threadId));
    if (threadId != null && headId != null) q.set('head', String(headId));
    const qs = q.toString();
    return json<HerSide>(`/api/chat/side${qs ? `?${qs}` : ''}`, {signal});
  },
  screen: (signal?: AbortSignal) => json<HerScreen>('/api/nijika/screen', {signal}),
  screenThumb: (signal?: AbortSignal) => json<{data_url?: string; suppressed?: string | boolean}>('/api/nijika/screen/thumbnail', {signal}),
  threads: (opts: {archived?: boolean; q?: string; before?: string; limit?: number; pins?: boolean; signal?: AbortSignal} = {}) => {
    const p = new URLSearchParams({archived: opts.archived ? '1' : '0', limit: String(opts.limit ?? 50)});
    if (opts.q) p.set('q', opts.q);
    if (opts.before) p.set('before', opts.before);
    if (opts.pins) p.set('pins', '1');   // 常驻对话单独一组 pinned，列表里不再出现（计划阶段 2.5）
    return json<{threads: ThreadInfo[]; more: boolean; pinned?: ThreadInfo[]}>(`/api/chat/threads?${p}`, {signal: opts.signal});
  },
  createThread: () => json<{thread: ThreadInfo}>('/api/chat/threads', body({})),
  thread: (id: number, opts?: AbortSignal | {limit?: number; beforeId?: number; signal?: AbortSignal}) => {
    const isSig = opts && typeof (opts as AbortSignal).aborted === 'boolean';
    const o = isSig ? {signal: opts as AbortSignal} : (opts as {limit?: number; beforeId?: number; signal?: AbortSignal} | undefined) || {};
    const q = new URLSearchParams();
    if (o.limit != null) q.set('limit', String(o.limit));
    if (o.beforeId != null) q.set('before_id', String(o.beforeId));
    const qs = q.toString();
    return json<{thread: ThreadInfo; messages: Msg[]; has_more?: boolean; earliest_id?: number | null}>(`/api/chat/threads/${id}${qs ? `?${qs}` : ''}`, {signal: o.signal});
  },
  patchThread: (id: number, patch: {title?: string; archived?: boolean}) =>
    json<{thread: ThreadInfo}>(`/api/chat/threads/${id}`, {...body(patch), method: 'PATCH'}),
  upload: (file: File, name: string, signal?: AbortSignal) =>
    json<{file: UploadedFile}>(`/api/chat/files?name=${encodeURIComponent(name)}`, {
      method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: file, signal,
    }),
  stop: (messageId: number) => json<{ok: boolean}>(`/api/chat/messages/${messageId}/stop`, body({})),
  /** 插话：她还在答这一条时又说一句，插进同一轮（不另开一轮、不打断）。这一轮已经结束时是 409 */
  steer: (messageId: number, text: string) => json<{ok: boolean; steers: string[]}>(`/api/chat/messages/${messageId}/steer`, body({text})),
  /** 台面气泡和旧整页对话认的是旧对话的根（butler_runs 的编号）：拿它找到并进来的那一段 */
  byRoot: (rootId: number) => json<{thread: ThreadInfo}>(`/api/chat/threads/by-root/${rootId}`),
  /** 撤销她直接做了的一件事：和旧整页对话、「等你定」用的是同一个接口 */
  /** 在她的一句话上点「懂我 / 没懂 / 别发这种」；verdict 给空串是收回 */
  mark: (messageId: number, verdict: Mark | '') => json<{message_id: number; mark: Mark | null}>(
    `/api/chat/messages/${messageId}/mark`, {...body({verdict}), method: 'PUT'}),
  undoItem: (itemId: number) => json<{item: unknown}>(`/api/butler/items/${itemId}/undo`, body({})),
  send: (threadId: number, payload: {parent_id: number | null; text: string; file_ids: string[]; model: string; effort?: Effort; focus?: Record<string, unknown>; scope?: {area: string; object: string}}, signal: AbortSignal) =>
    call(`/api/chat/threads/${threadId}/messages`, streamInit(body(payload), signal)),
  submitWidget: (
    messageId: number,
    payload: {widget_id: string; value?: string; values?: string[]; answers?: Record<string, string | string[]>; custom?: string; label?: string; model: string},
    signal: AbortSignal,
  ) => call(`/api/chat/messages/${messageId}/widget`, streamInit(body(payload), signal)),
  dismissWidget: (messageId: number, widgetId: string) =>
    json<{ok: boolean; state: string}>(`/api/chat/messages/${messageId}/widget`, body({widget_id: widgetId, dismiss: true})),
  submitSecret: (
    messageId: number,
    payload: {secret_id: string; value?: string; use_vault?: boolean; save_to_vault?: boolean; note?: string; model: string},
    signal: AbortSignal,
  ) => call(`/api/chat/messages/${messageId}/secret`, streamInit(body(payload), signal)),
  skipSecret: (messageId: number, secretId: string) =>
    json<{ok: boolean; state: string}>(`/api/chat/messages/${messageId}/secret`, body({secret_id: secretId, skip: true})),
  sendThreadSecret: (
    threadId: number,
    payload: {parent_id: number | null; label?: string; secret_name?: string; value?: string; use_vault?: boolean; save_to_vault?: boolean; note?: string; model: string; focus?: Record<string, unknown>; scope?: {area: string; object: string}},
    signal: AbortSignal,
  ) => call(`/api/chat/threads/${threadId}/secret`, streamInit(body(payload), signal)),
  vaultList: () => json<{items: VaultEntry[]}>('/api/secrets/vault'),
  getButlerItem: (itemId: number) => json<{item: ButlerItemDetail}>(`/api/butler/items/${itemId}`),
  decideButlerItem: (itemId: number, payload: {decision: string; reason?: string; only?: number[]}) =>
    json<{item: ButlerItemDetail; invite_code?: string; invite_minutes?: number}>(`/api/butler/items/${itemId}/decide`, body(payload)),
  replyButlerItem: (itemId: number, answer: string) =>
    json<{item: ButlerItemDetail; run?: number}>(`/api/butler/items/${itemId}/reply`, body({answer})),
  regenerate: (messageId: number, model: string, signal: AbortSignal, effort?: Effort) =>
    call(`/api/chat/messages/${messageId}/regenerate`, streamInit(body({model, ...(effort && effort !== 'auto' ? {effort} : {})}), signal)),
  events: (messageId: number, after: number, signal: AbortSignal) =>
    call(`/api/chat/messages/${messageId}/events?after=${after}`, streamInit({}, signal)),
};

/** 服务端 15 秒发一行 keepalive；这么久一个字节都没来，当成连接已经断了（不然会一直停在等她的那一行上） */
export const STALL_MS = 45_000;
export class StallError extends Error {}

/** 逐个读出事件流里的事件。注释行（: keepalive）只用来续命，不往外给。 */
export async function* readEvents(res: Response, stallMs = STALL_MS): AsyncGenerator<StreamEvent> {
  const reader = res.body?.getReader();
  if (!reader) throw new ApiError('这个浏览器读不了流式回复');
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    for (;;) {
      let timer: ReturnType<typeof setTimeout> | undefined;
      const stalled = new Promise<never>((_, reject) => { timer = setTimeout(() => reject(new StallError('stalled')), stallMs); });
      let chunk: ReadableStreamReadResult<Uint8Array>;
      try { chunk = await Promise.race([reader.read(), stalled]); } finally { clearTimeout(timer); }
      if (chunk.done) break;
      buffer += decoder.decode(chunk.value, {stream: true}).replace(/\r\n?/g, '\n');
      for (;;) {
        const cut = buffer.indexOf('\n\n');
        if (cut < 0) break;
        const block = buffer.slice(0, cut);
        buffer = buffer.slice(cut + 2);
        const event = parseBlock(block);
        if (event) yield event;
      }
    }
  } finally {
    reader.cancel().catch(() => {});
  }
}

function parseBlock(block: string): StreamEvent | null {
  let seq = 0;
  let name = '';
  const data: string[] = [];
  for (const line of block.split('\n')) {
    if (!line || line.startsWith(':')) continue;
    const colon = line.indexOf(':');
    const field = colon < 0 ? line : line.slice(0, colon);
    const value = colon < 0 ? '' : line.slice(colon + 1).replace(/^ /, '');
    if (field === 'id') seq = Number(value) || 0;
    else if (field === 'event') name = value;
    else if (field === 'data') data.push(value);
  }
  if (!name || !data.length) return null;
  try { return {seq, name, data: JSON.parse(data.join('\n'))} as StreamEvent; } catch { return null; }   // 坏帧跳过，不让一帧拖垮整条回复
}
