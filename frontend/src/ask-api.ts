// 新对话页的接口层（/api/chat/*，后端是 hakoniwa/plain_chat.py）。这一页只和虹夏说话。
// 发一句是 POST 返回的事件流，所以用 fetch 读流，不用 EventSource（它只能 GET）。

import { createParser } from '../../hakoniwa/static/vendor/eventsource-parser/index.js';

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
  decisionState?: string;
  can_undo?: boolean;
  kind?: string;
  due?: string | null;
  did?: string;
  high_risk?: boolean;
  high_impact_reason?: string;
  can_allow_24h?: boolean;
  options?: OpItemOption[];
  result?: string;
};

/** 虹夏这一轮里的一步：做了什么、成没成 */
export type Step = {label: string; ok: boolean};

/** 他对她某一句话的态度（2026-11-22，后端 hakoniwa/growth.py）：got 懂我、missed 没懂、dont 别发这种 */
export type Mark = 'got' | 'missed' | 'dont';

export type Msg = {
  dispatch_check?: string;
  card_followup?: string;
  id: number;
  parent_id: number | null;
  role: 'user' | 'assistant';
  speaker?: string;
  model?: string;
  parts: Part[];
  status: 'streaming' | 'done' | 'failed' | 'stopped';
  error?: string;
  created_at?: string;
  /** 钥匙经代理对话说的，例如 agent:grokbot。本人的话没有这项。 */
  author?: string;
  mark?: Mark;
};

export type TaskPlanStep = {
  id: string;
  label: string;
  status: 'pending' | 'active' | 'done' | 'blocked';
  detail?: string;
  blocked_reason?: string;
  updated_at?: string;
};

export type TaskPlanProgress = {
  total: number;
  done: number;
  blocked: number;
  active_label: string;
  blocked_reason: string;
  badge: string;
};

export type TaskDeliverable = {
  id?: string;
  artifact_uid?: string;
  title: string;
  kind: 'markdown' | 'diff' | 'email_draft' | 'table' | 'link' | 'file' | 'note' | 'report' | 'commit' | 'artifact' | string;
  detail?: string;
  url?: string;
  provenance?: 'verified_server' | 'model_output' | 'model_candidate' | string;
  verification_level?: 'unverified' | 'pending_verify' | 'source_verified' | 'acceptance_verified' | string;
  delivery_state?: 'candidate' | 'delivered' | 'stale' | 'revoked' | string;
  status?: 'ready' | 'truncated' | 'stale' | 'revoked' | string;
  truncated?: boolean;
  content_bytes?: number;
  has_content?: boolean;
  generation?: number;
  meta_summary?: Record<string, any>;
  updated_at?: string | null;
};

export type TaskDeliverableDetail = TaskDeliverable & {
  content: string;
  meta: Record<string, any>;
  source_ref?: string;
};

export type TaskThreadStatus = 'running' | 'stopping' | 'waiting_user' | 'done' | 'failed' | 'stopped';

export type TaskThreadSummary = {
  id: number;
  thread_id: number;
  title: string;
  thread_kind: 'task';
  status: TaskThreadStatus;
  raw_status: 'running' | 'waiting_user' | 'done' | 'failed' | 'stopped' | string;
  specialist: string;
  task_domain?: string;
  execution_profile?: string;
  specialist_label: string;
  profile_label?: string;
  goal: string;
  summary: string;
  progress_label: string;
  plan_steps?: TaskPlanStep[];
  steps_revision?: number;
  plan_progress?: TaskPlanProgress;
  workshop_id?: string;
  task_source?: 'user' | 'event' | string;
  execution_identity?: 'owner_task' | 'event_prepare' | string;
  deliverables: TaskDeliverable[];
  deliverables_count: number;
  parent_thread_id: number | null;
  parent_message_id: number | null;
  active_message_id: number | null;
  generation: number;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string | null;
  unread: boolean;
  stoppable: boolean;
  stopping: boolean;
};

export type TaskCardPart = {
  type: 'task_card';
  task_thread_id: number;
  title: string;
  specialist?: string;
  specialist_label?: string;
  status: TaskThreadStatus | string;
  progress_label?: string;
  summary?: string;
  deliverables_count?: number;
  generation?: number;
};

export type EventTasksMode = 'off' | 'observe' | 'prepare';

export type ProactivityPolicy = {
  version: number;
  event_tasks_mode: EventTasksMode;
  dnd_active?: boolean;
  dnd_until?: string | null;
  quiet_hours_enabled?: boolean;
};

export type DecideSuggestedItem = {
  id: number | string;
  kind?: string;
  title: string;
  why?: string;
  did?: string;
  due?: string | null;
  source?: string;
};

export type SpaceDecideResponse = {
  sampled_at?: string;
  pending?: DecideSuggestedItem[];
  cards?: Array<{id: number | string; title?: string; summary?: string; body?: string; source?: string}>;
  promises?: Array<{id?: number | string; title?: string; who?: string; due?: string; in_days?: number}>;
  mail_todo?: Array<{id?: number | string; title?: string; subject?: string; sender?: string; summary?: string}>;
};

export type RoutineMineItem = {
  id: number;
  title?: string;
  name?: string;
  prompt?: string;
  enabled: boolean;
  times?: string[];
  weekdays?: number[] | null;
  last_run_at?: string | null;
  next_run_at?: string | null;
};

export type RoutineBuiltinItem = {
  job: string;
  label?: string;
  title?: string;
  description?: string;
  schedule?: string;
  enabled: boolean;
  last_run_at?: string | null;
};

export type WorkshopSessionItem = {
  thread_id: string;
  environment_id: string;
  environment_label?: string;
  title: string;
  project?: string;
  status?: string;
  lane: 'waiting' | 'running' | 'done' | string;
  reason?: string;
  question?: string;
  updated_ago?: string;
  updated_at?: string;
};

export type WorkshopBoardResponse = {
  ok: boolean;
  configured?: boolean;
  reachable?: boolean;
  primary_reachable?: boolean;
  counts?: {waiting?: number; running?: number; done?: number};
  lanes?: Array<{
    key: string;
    label: string;
    count: number;
    machines?: Array<{items?: WorkshopSessionItem[]}>;
  }>;
};

export type RoutinesResponse = {
  mine: RoutineMineItem[];
  builtin: RoutineBuiltinItem[];
};

export type ChatTasksResponse = {
  ok: boolean;
  tasks: TaskThreadSummary[];
  counts: {
    waiting_user: number;
    running: number;
    done: number;
    failed: number;
    stopped: number;
    total_active: number;
  };
};

export type ThreadInfo = {
  persona_id?: string;
  persona_name?: string;
  id: number;
  title: string;
  model?: string;
  archived?: boolean;
  updated_at?: string;
  preview?: string;
  hit?: string;   // 搜索时命中消息正文的那一小段
  unread?: boolean; // 她先开口写进来、他还没打开看过（计划阶段 1.3）
  pin?: string | null; // 常驻对话的键（计划阶段 2.5：mercari / hakoniwa / music）；普通对话是 null
  /** 这段对话是哪把钥匙开的，例如 agent:grokbot。本人的对话没有这项。 */
  by?: string;
  thread_kind?: 'main' | 'chat' | 'task' | string;
  parent_thread_id?: number | null;
  parent_message_id?: number | null;
  task_status?: TaskThreadStatus | string;
  task_specialist?: string;
  task_domain?: string;
  task_execution_profile?: string;
  task_specialist_label?: string;
  task_goal?: string;
  task_summary?: string;
  task_progress_label?: string;
  task_plan_steps?: TaskPlanStep[];
  task_steps_revision?: number;
  task_plan_progress?: TaskPlanProgress;
  task_workshop_id?: string;
  task_source?: 'user' | 'event' | string;
  task_execution_identity?: 'owner_task' | 'event_prepare' | string;
  task_deliverables?: TaskDeliverable[];
  task_active_message_id?: number | null;
  task_generation?: number;
};

export type UploadedFile = {id: string; name: string; mime: string; size: number; kind: 'image' | 'file'; chars?: number; truncated?: boolean};

export type WidgetOption = {label: string; value: string; description?: string; style?: 'default' | 'primary' | 'danger'; recommended?: boolean};
export type WidgetQuestion = {
  id: string;
  prompt: string;
  help_text?: string;
  multi?: boolean;
  allow_custom?: boolean;
  required?: boolean;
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
  required?: boolean;
  dismiss_on_move_on?: boolean;
  state?: 'open' | 'submitting' | 'dispatching' | 'answered' | 'accepted' | 'dismissed' | 'unknown';
  chosen?: string;
  discussed?: boolean;
  reopenable?: boolean;
  delivery_detail?: string;
  t3_target?: Record<string, unknown>;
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
  high_impact_reason?: string;
  can_allow_24h?: boolean;
  options?: OpItemOption[];
  state?: string;
  status?: string;
  result?: string;
};
export type PlaceMapPoint = {
  id: string;
  name: string;
  lat: number;
  lon: number;
  address?: string;
  note?: string;
  tag?: string;
  url?: string;
  primary?: boolean;
};
export type PlaceMapPart = {
  type: 'place_map';
  id: string;
  title: string;
  subtitle?: string;
  zoom?: number;
  show_home?: boolean;
  places: PlaceMapPoint[];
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
  revision?: string;
  evidence?: {label: string; text: string}[];
  options?: OpItemOption[];
  action?: {type?: string; [key: string]: unknown};
  high_risk?: boolean;
  high_impact_reason?: string;
  can_allow_24h?: boolean;
};
export type TaskReceiptPart = {
  type: 'task_receipt';
  id: string;
  receipt_id: number;
  task_thread_id: number;
  generation: number;
  receipt_kind: 'done' | 'failed' | 'stopped' | 'waiting_user' | 'stalled';
  title: string;
  specialist?: string;
  summary?: string;
  deliverables_count?: number;
  deliverables?: TaskDeliverable[];
  created_at?: string | null;
};
export type UnbackedPromisePart = {
  type: 'unbacked_promise';
  reason: string;
  message: string;
};
export type OutlineItem = {message_id: number; summary: string; at: string};

export type StreamEvent =
  | {seq: number; name: 'start'; data: {thread?: ThreadInfo; user?: Msg | null; assistant: Msg}}
  // 她的进度是整份快照（她说的那句、多拍过渡播报、实时思考、在做哪一步、已出的正文、做过的步骤），收到就整份替换
  | {seq: number; name: 'nijika'; data: {message_id: number; thinking?: string; said?: string; beats?: string[]; status?: string; text?: string; steps?: Step[]; steers?: string[]; ops?: Part[]}}
  | {seq: number; name: 'title'; data: {thread_id: number; title: string}}
  | {seq: number; name: 'done'; data: {message: Msg; usage?: {in: number; out: number}; pending_followup?: boolean; presentation_pending?: boolean}}
  | {seq: number; name: 'error'; data: {message: Msg}};

export class ResumeHeaderTimeout extends Error {}

export class ApiError extends Error {
  status: number;
  /** 请求根本没到服务端（断网、网关没回）：这种可以原样再发一次 */
  offline: boolean;
  constructor(message: string, status = 0, offline = false, readonly code?: string) {
    super(message);
    this.status = status;
    this.offline = offline;
  }
}

// 部署重启时 Cloudflare 替箱庭回的 502/52x 正文是英文，换成和别的页同一句人话（lib.js 的 GATEWAY_WORDS）。
// 524 是源站已等满 100s 的超时，不再叠加重试以免卡住几分钟。
const GATEWAY = new Set([502, 503, 504, 520, 521, 522, 523, 524, 530]);
const GATEWAY_RETRYABLE = new Set([502, 503, 504, 520, 521, 522, 523, 530]);
const GATEWAY_RETRY_MS = [600, 1500];
const DEFAULT_TIMEOUT_MS = 10_000;
const UPLOAD_TIMEOUT_MS = 60_000;
const GATEWAY_WORDS = '箱庭正在更新，过几秒会自己好';
const TIMEOUT_WORDS = '连箱庭有点慢，没取回来';
export const OFFLINE_WORDS = '网络断了，没连上箱庭';
const sleep = (ms: number, signal?: AbortSignal | null) => new Promise<void>((resolve) => {
  if (signal?.aborted) { resolve(); return; }
  const t = setTimeout(() => { signal?.removeEventListener('abort', onAbort); resolve(); }, ms);
  const onAbort = () => { clearTimeout(t); resolve(); };
  signal?.addEventListener('abort', onAbort, {once: true});
});

async function failure(res: Response): Promise<ApiError> {
  const body = await res.json().catch(() => ({} as any));
  // 箱庭自己回的错都带 detail 或 error（重启中发消息的 503 也是）：照它说的显示。两样都没有才是网关替它回的
  if (GATEWAY.has(res.status) && !body?.error && !body?.detail) return new ApiError(GATEWAY_WORDS, res.status, true);
  if (res.status === 503) return new ApiError(String(body.detail || body.error), 503, true);   // 没处理这句话，可以原样再发
  if (res.status === 401) return new ApiError('登录过期了，刷新页面重新登录', 401);
  return new ApiError(String(body?.detail || body?.error || `请求没成功（${res.status}）`), res.status, false, body?.error);
}

type CallInit = RequestInit & {timeoutMs?: number};

async function fetchOnce(path: string, init: RequestInit, timeoutMs: number): Promise<Response> {
  if (!(timeoutMs > 0)) return fetch(path, {credentials: 'same-origin', ...init});
  const ctl = new AbortController();
  let timedOut = false;
  const outer = init.signal;
  const onOuterAbort = () => ctl.abort();
  if (outer) {
    if (outer.aborted) ctl.abort();
    else outer.addEventListener('abort', onOuterAbort, {once: true});
  }
  const timer = setTimeout(() => { timedOut = true; ctl.abort(); }, timeoutMs);
  try {
    return await fetch(path, {credentials: 'same-origin', ...init, signal: ctl.signal});
  } catch (err: any) {
    if (timedOut && !outer?.aborted) throw new ApiError(TIMEOUT_WORDS, 0, true);
    throw err;
  } finally {
    clearTimeout(timer);
    outer?.removeEventListener('abort', onOuterAbort);
  }
}

async function call(path: string, init: CallInit = {}): Promise<Response> {
  const {timeoutMs = DEFAULT_TIMEOUT_MS, ...reqInit} = init;
  const method = String(reqInit.method || 'GET').toUpperCase();
  const retries = method === 'GET' ? GATEWAY_RETRY_MS : [];
  for (let attempt = 0; ; attempt++) {
    let res: Response;
    try {
      res = await fetchOnce(path, reqInit, timeoutMs);
    } catch (err: any) {
      if (err?.name === 'AbortError') throw err;
      // 单次超时说明连路可能卡死或半开：最多再轻试 1 次，避免叠等太久
      const maxRetries = err instanceof ApiError && err.message === TIMEOUT_WORDS ? Math.min(1, retries.length) : retries.length;
      if (attempt < maxRetries && !reqInit.signal?.aborted) { await sleep(retries[attempt], reqInit.signal); continue; }
      if (reqInit.signal?.aborted) {
        const ab = new Error('Aborted'); ab.name = 'AbortError'; throw ab;
      }
      if (err instanceof ApiError) throw err;
      throw new ApiError(OFFLINE_WORDS, 0, true);
    }
    if (res.ok) return res;
    if (GATEWAY_RETRYABLE.has(res.status) && attempt < retries.length && !reqInit.signal?.aborted) {
      await sleep(retries[attempt], reqInit.signal);
      continue;
    }
    throw await failure(res);
  }
}

async function json<T>(path: string, init: CallInit = {}): Promise<T> {
  const res = await call(path, {...init, headers: {Accept: 'application/json', ...(init.headers || {})}});
  return res.json() as Promise<T>;
}

const body = (data: unknown): CallInit => ({
  method: 'POST',
  headers: {'Content-Type': 'application/json'},
  body: JSON.stringify(data ?? {}),
});
const streamInit = (init: CallInit, signal: AbortSignal): CallInit => ({
  ...init, signal, timeoutMs: 0, headers: {...(init.headers || {}), Accept: 'text/event-stream'},
});

export const fileUrl = (id: string) => `/api/chat/files/${encodeURIComponent(id)}`;

/** 整页对话右边「她这边」（计划阶段 2.6）：这段对话带着的页面、她挂着的事、她在不在线在不在忙、她做过的东西、后台任务进度 */
export type SideMemory = {kind: 'portrait' | 'note' | 'journal' | string; text: string; meta: string};

export type TaskPhase = 'running' | 'queued' | 'waiting' | 'stalled' | 'failed' | 'done';

export type BackgroundTask = {
  id: string;
  task_id?: number;
  kind: 'gdrive' | 'dispatch' | 'deliverable' | 't3' | 'subconscious' | string;
  kind_label: string;
  workspace?: string;
  workspace_label?: string;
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
  stopping?: boolean;
  stoppable?: boolean;
  item_id?: number;
  deliverable_id?: number;
  needs_owner?: boolean;
  project?: string;
  t3_thread_id?: string;
  t3_env_id?: string;
  round?: number;
};

export type BackgroundReceipt = {
  stale_stop_requested?: boolean;
  id: string;
  title: string;
  outcome: 'not_started' | 'partial' | 'started' | 'previous_goal' | 'completed' | 'completed_before_stop' | 'unknown';
  updated_at: string;
  files?: {file_id: string; name: string}[];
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
  collaboration_receipts?: BackgroundReceipt[];
};

export type DefaultModelMeta = {
  managed: boolean;
  resolved_model: string;
  display_name: string;
  fallbacks?: string[];
};

export const chatApi = {
  models: (signal?: AbortSignal) => json<{models: string[]; default: string; default_meta?: DefaultModelMeta; error?: string}>('/api/chat/models', {signal}),
  /** 「当前这一段」：他最后说过话的那一段。气泡和这一页都认它（2026-11-22） */
  current: (signal?: AbortSignal) => json<{thread: ThreadInfo | null; spoken_at: string | null; fresh: boolean}>('/api/chat/current', {signal}),
  /** 她在不在线；不在线时 line 是那一行「虹夏现在不在线（最后在线 …）」（计划阶段 2.4） */
  her: (signal?: AbortSignal) => json<{online: boolean; ever: boolean; last_seen_at: string | null; line: string}>('/api/chat/her', {signal}),
  side: (threadId: number | null, signal?: AbortSignal, headId?: number | null) => {
    const q = new URLSearchParams();
    if (threadId != null) { q.set('thread', String(threadId)); q.set('collaboration', '1'); }
    if (threadId != null && headId != null) q.set('head', String(headId));
    const qs = q.toString();
    return json<HerSide>(`/api/chat/side${qs ? `?${qs}` : ''}`, {signal});
  },
  threads: (opts: {archived?: boolean; q?: string; before?: string; beforeId?: number; limit?: number; pins?: boolean; signal?: AbortSignal} = {}) => {
    const p = new URLSearchParams({archived: opts.archived ? '1' : '0', limit: String(opts.limit ?? 50)});
    if (opts.q) p.set('q', opts.q);
    if (opts.before) p.set('before', opts.before);
    if (opts.beforeId != null) p.set('before_id', String(opts.beforeId));
    if (opts.pins) p.set('pins', '1');   // 常驻对话单独一组 pinned，列表里不再出现（计划阶段 2.5）
    return json<{threads: ThreadInfo[]; more: boolean; pinned?: ThreadInfo[]}>(`/api/chat/threads?${p}`, {signal: opts.signal});
  },
  progress: (thread: number, id: number, signal: AbortSignal) =>
    json<{line: string; reply?: string; files: {name: string; url: string}[]}>(
      `/api/chat/threads/${thread}/messages/${id}/progress`, {signal}),
  createThread: () => json<{thread: ThreadInfo}>('/api/chat/threads', body({})),
  thread: (id: number, opts?: AbortSignal | {limit?: number; beforeId?: number; signal?: AbortSignal}) => {
    const isSig = opts && typeof (opts as AbortSignal).aborted === 'boolean';
    const o = isSig ? {signal: opts as AbortSignal} : (opts as {limit?: number; beforeId?: number; signal?: AbortSignal} | undefined) || {};
    const q = new URLSearchParams();
    if (o.limit != null) q.set('limit', String(o.limit));
    if (o.beforeId != null) q.set('before_id', String(o.beforeId));
    const qs = q.toString();
    return json<{thread: ThreadInfo; messages: Msg[]; has_more?: boolean; earliest_id?: number | null; pending_followup?: boolean; presentation_pending?: boolean}>(`/api/chat/threads/${id}${qs ? `?${qs}` : ''}`, {signal: o.signal});
  },
  patchThread: (id: number, patch: {title?: string; archived?: boolean}) =>
    json<{thread: ThreadInfo}>(`/api/chat/threads/${id}`, {...body(patch), method: 'PATCH'}),
  upload: (file: File, name: string, signal?: AbortSignal) =>
    json<{file: UploadedFile}>(`/api/chat/files?name=${encodeURIComponent(name)}`, {
      method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: file, signal, timeoutMs: UPLOAD_TIMEOUT_MS,
    }),
  stop: (messageId: number) =>
    json<{ok: boolean; stopped?: boolean; status?: string; cancel_requested?: boolean; detail?: string}>(
      `/api/chat/messages/${messageId}/stop`,
      body({}),
    ),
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
  dismissWidget: (messageId: number, widgetId: string, opts?: {discuss?: boolean}) =>
    json<{ok: boolean; state: string; discussed?: boolean}>(
      `/api/chat/messages/${messageId}/widget`,
      body({widget_id: widgetId, dismiss: true, ...(opts?.discuss ? {discuss: true} : {})}),
    ),
  reopenWidget: (messageId: number, widgetId: string) =>
    json<{ok: boolean; state: string; detail?: string}>(
      `/api/chat/messages/${messageId}/widget`,
      body({widget_id: widgetId, reopen: true}),
    ),
  reconcileWidget: (messageId: number, widgetId: string) =>
    json<{ok: boolean; state: string; chosen?: string; detail?: string}>(
      `/api/chat/messages/${messageId}/widget`,
      body({widget_id: widgetId, reconcile: true}),
    ),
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
  decideButlerItem: (itemId: number, payload: {decision: string; allow_24h?: boolean; reason?: string; only?: number[]}) =>
    json<{item: ButlerItemDetail; grant_created?: boolean; grant_expires_at?: string | null; resumed_task_threads?: number[]; invite_code?: string; invite_minutes?: number}>(`/api/butler/items/${itemId}/decide`, body(payload)),
  replyButlerItem: (itemId: number, answer: string, expectedRevision?: string) =>
    json<{item: ButlerItemDetail; run?: number}>(`/api/butler/items/${itemId}/reply`, body({
      answer, ...(expectedRevision ? {expected_revision: expectedRevision} : {}),
    })),
  stopBackgroundTask: (taskId: number, threadId: number) =>
    json<{ok: boolean; task_id?: number; stopped?: boolean; state?: string; cancel_requested?: boolean; detail?: string; error?: string}>(
      `/api/chat/background-tasks/${taskId}/stop`,
      body({thread_id: threadId}),
    ),
  regenerate: (messageId: number, model: string, signal: AbortSignal, effort?: Effort) =>
    call(`/api/chat/messages/${messageId}/regenerate`, streamInit(body({model, ...(effort && effort !== 'auto' ? {effort} : {})}), signal)),
  // 只给已编号回复的续流 GET 等响应头设限。读到头后仍由外层信号控制原流，慢正文交给 readEvents。
  tasks: (signal?: AbortSignal) => json<ChatTasksResponse>('/api/chat/tasks', {signal}),
  createChannel: (title: string) =>
    json<{thread: ThreadInfo}>('/api/chat/threads', body({title, channel: true})),
  workshopBoard: (signal?: AbortSignal) =>
    json<WorkshopBoardResponse>('/api/t3/board', {signal}),
  decideSummary: (signal?: AbortSignal) => json<SpaceDecideResponse>('/api/space/decide', {signal}),
  routines: (signal?: AbortSignal) => json<RoutinesResponse>('/api/routines', {signal}),
  toggleRoutine: (id: number, enabled: boolean) =>
    json<{routine?: RoutineMineItem}>(`/api/routines/${id}`, body({enabled})),
  toggleBuiltinRoutine: (job: string, enabled: boolean) =>
    json<{ok: boolean}>(`/api/routines/builtin/${encodeURIComponent(job)}`, body({enabled})),
  proactivityPolicy: (signal?: AbortSignal) =>
    json<{ok: boolean; policy?: ProactivityPolicy; version?: number; event_tasks_mode?: EventTasksMode}>('/api/proactivity/policy', {signal}),
  setEventTasksMode: async (mode: EventTasksMode, expectedVersion?: number): Promise<{ok: boolean; status: number; policy?: ProactivityPolicy; error?: string}> => {
    const payload: Record<string, any> = {event_tasks_mode: mode};
    if (typeof expectedVersion === 'number' && expectedVersion > 0) payload.expected_version = expectedVersion;
    const res = await fetchOnce('/api/proactivity/policy', {
      method: 'PUT',
      headers: {Accept: 'application/json', 'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    }, DEFAULT_TIMEOUT_MS);
    const data = await res.json().catch(() => ({}));
    return {
      ok: res.ok && data?.ok !== false,
      status: res.status,
      policy: (data?.policy && typeof data.policy === 'object' ? data.policy : data) as ProactivityPolicy | undefined,
      error: typeof data?.error === 'string' ? data.error : undefined,
    };
  },
  taskDeliverable: (threadId: number, artifactUid: string, generation?: number, signal?: AbortSignal) => {
    const q = typeof generation === 'number' ? `?generation=${generation}` : '';
    return json<{ok: boolean; deliverable: TaskDeliverableDetail}>(
      `/api/chat/tasks/${threadId}/deliverables/${encodeURIComponent(artifactUid)}${q}`,
      {signal},
    );
  },
  stopTask: async (threadId: number, messageId?: number | null): Promise<{status: number; body: Record<string, any>}> => {
    const payload = typeof messageId === 'number' && messageId > 0 ? {message_id: messageId} : {};
    const res = await fetchOnce(`/api/chat/tasks/${threadId}/stop`, {
      method: 'POST',
      headers: {Accept: 'application/json', 'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    }, DEFAULT_TIMEOUT_MS);
    const data = await res.json().catch(() => ({}));
    return {status: res.status, body: data && typeof data === 'object' ? data : {}};
  },
  steerTask: (threadId: number, text: string) =>
    json<{ok: boolean; steers?: string[]; status?: string; stopped?: boolean}>(`/api/chat/tasks/${threadId}/steer`, body({text})),
  events: async (messageId: number, after: number, signal: AbortSignal) => {
    const path = `/api/chat/messages/${messageId}/events?after=${after}`;
    const deadline = new AbortController();
    const joined = AbortSignal.any?.([signal, deadline.signal]) ?? deadline.signal;
    if (joined === deadline.signal) {
      if (signal.aborted) deadline.abort();
      else signal.addEventListener('abort', () => deadline.abort(), {once: true, signal: deadline.signal});
    }
    const timer = setTimeout(() => deadline.abort(), DEFAULT_TIMEOUT_MS);
    try {
      return await call(path, streamInit({}, joined));
    } catch (e: any) {
      if (e?.name === 'AbortError' && deadline.signal.aborted && !signal.aborted) throw new ResumeHeaderTimeout();
      throw e;
    } finally {
      clearTimeout(timer);
    }
  },
};

function parseEventSeq(id: string | undefined): number {
  if (!id) return 0;
  const tail = id.includes(':') ? id.slice(id.lastIndexOf(':') + 1) : id;
  return Number(tail) || 0;
}

/** 服务端 15 秒发一行 keepalive；这么久一个字节都没来，当成连接已经断了（不然会一直停在等她的那一行上） */
export const STALL_MS = 45_000;
export class StallError extends Error {}

/** 逐个读出事件流里的事件。注释行（: keepalive）只用来续命，不往外给。 */
export async function* readEvents(res: Response, stallMs = STALL_MS): AsyncGenerator<StreamEvent> {
  const reader = res.body?.getReader();
  if (!reader) throw new ApiError('这个浏览器读不了流式回复');
  const decoder = new TextDecoder();
  const pending: StreamEvent[] = [];
  const parser = createParser({
    onEvent(ev) {
      const name = ev.event || '';
      if (!name || !ev.data) return;
      try {
        pending.push({seq: parseEventSeq(ev.id), name, data: JSON.parse(ev.data)} as StreamEvent);
      } catch {
        // 坏帧跳过，不让一帧拖垮整条回复
      }
    },
  });
  try {
    for (;;) {
      let timer: ReturnType<typeof setTimeout> | undefined;
      const stalled = new Promise<never>((_, reject) => { timer = setTimeout(() => reject(new StallError('stalled')), stallMs); });
      let chunk: ReadableStreamReadResult<Uint8Array>;
      try { chunk = await Promise.race([reader.read(), stalled]); } finally { clearTimeout(timer); }
      if (chunk.done) break;
      parser.feed(decoder.decode(chunk.value, {stream: true}));
      while (pending.length) yield pending.shift()!;
    }
    const tail = decoder.decode();
    if (tail) parser.feed(tail);
    parser.feed('\n\n');
    parser.reset();
    while (pending.length) yield pending.shift()!;
  } finally {
    reader.cancel().catch(() => {});
  }
}
