/** Core Profile（Wave 33）与主动性度量（Wave 32）强类型客户端。 */

export type CoreProfileCategory = 'preferences' | 'habits' | 'style' | 'rules' | 'other';

export interface CoreProfileItem {
  key: string;
  value: string;
  category: CoreProfileCategory;
  source_layer: 'private_editable';
  source_table: 'butler_notes';
  editable: true;
  project: string | null;
  by_user: boolean;
  revision: number;
  write_token: string;
  effective_at: string;
  observed_at: string;
  shareable_to_nenrin: boolean;
  share_project: string | null;
  synced_to_nenrin: boolean;
  nenrin_fact: number | null;
  nenrin_version: number | null;
}

export interface SubjectiveItem {
  id: number;
  kind: 'feel' | 'view';
  about: string;
  text: string;
  source_layer: 'subjective_readonly';
  source_table: 'nijika_inner';
  editable: false;
  effective_at: string;
  observed_at: string;
}

export interface CoreProfileData {
  ok: boolean;
  schema_version: number;
  categories: Record<CoreProfileCategory, CoreProfileItem[]>;
  items: CoreProfileItem[];
  subjective_layer: {
    source_layer: 'subjective_readonly';
    source_table: 'nijika_inner';
    editable: false;
    included: boolean;
    feel: SubjectiveItem[];
    views: SubjectiveItem[];
    total: number;
  };
  stats: {
    total_items: number;
    user_authored: number;
    shareable_count: number;
    subjective_count: number;
    by_category: Record<CoreProfileCategory, number>;
    generated_at: string;
  };
  total_items: number;
  user_authored: number;
  shareable_count: number;
  generated_at: string;
}

export interface UpsertCoreProfileInput {
  value: string;
  project?: string | null;
  expected_revision?: number | null;
  effective_at?: string | null;
}

export interface UpsertCoreProfileResponse {
  ok: boolean;
  created: boolean;
  item: CoreProfileItem;
}

export interface DeleteCoreProfileResponse {
  ok: boolean;
  deleted: boolean;
  key: string;
  previous_revision: number | null;
}

export interface ProactivitySourceMetric {
  source: string;
  candidates: number;
  sent: number;
  suppressed: number;
  sent_tracked: number;
  replied_2h: number;
  replied_12h: number;
  reply_rate_2h: number | null;
  reply_rate_12h: number | null;
  median_reply_seconds: number | null;
  median_reply_minutes: number | null;
  suppressed_by_reason: Record<string, number>;
  flags: string[];
}

export interface ProactivityAlert {
  code: string;
  source: string;
  detail: string;
}

export interface ProactivityMetricsReport {
  ok: boolean;
  days: number;
  window_start: string;
  window_end: string;
  totals: {
    candidates: number;
    sent: number;
    suppressed: number;
    sent_tracked: number;
    replied_2h: number;
    replied_12h: number;
    reply_rate_2h: number | null;
    reply_rate_12h: number | null;
    median_reply_seconds: number | null;
    median_reply_minutes: number | null;
    suppressed_by_reason: Record<string, number>;
  };
  sources: ProactivitySourceMetric[];
  alerts: ProactivityAlert[];
}

export type Fetcher = typeof fetch;

export class ApiRequestError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = 'ApiRequestError';
    this.status = status;
    this.code = code;
  }
}

export class RevisionConflictError extends ApiRequestError {
  readonly key: string;
  readonly expectedRevision: number | null;
  readonly actualRevision: number | null;

  constructor(opts: {
    key: string;
    expectedRevision: number | null;
    actualRevision: number | null;
    detail: string;
  }) {
    super(409, 'revision_conflict', opts.detail);
    this.name = 'RevisionConflictError';
    this.key = opts.key;
    this.expectedRevision = opts.expectedRevision;
    this.actualRevision = opts.actualRevision;
  }
}

function encodeProfileKeyPath(key: string): string {
  return key
    .split('/')
    .map((seg) => encodeURIComponent(seg).replace(/%3A/gi, ':'))
    .join('/');
}

async function parseJsonSafe(res: Response): Promise<Record<string, unknown>> {
  try {
    const parsed = await res.json();
    return parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

async function requestJson<T>(
  fetcher: Fetcher,
  url: string,
  init: RequestInit = {},
): Promise<T> {
  const res = await fetcher(url, {
    credentials: 'same-origin',
    ...init,
    headers: {
      ...(init.body ? { 'Content-Type': 'application/json' } : {}),
      ...(init.headers || {}),
    },
  });
  const body = await parseJsonSafe(res);
  if (res.ok) {
    return body as T;
  }
  const code = typeof body.error === 'string' ? body.error : `http_${res.status}`;
  const detail =
    typeof body.detail === 'string' && body.detail.trim()
      ? body.detail.trim()
      : res.status === 401
        ? '请先登录箱庭本人账号。'
        : res.status === 403
          ? '仅本人登录可访问此区域。'
          : `请求失败（HTTP ${res.status}）`;
  if (res.status === 409 && code === 'revision_conflict') {
    throw new RevisionConflictError({
      key: typeof body.key === 'string' ? body.key : '',
      expectedRevision: typeof body.expected_revision === 'number' ? body.expected_revision : null,
      actualRevision: typeof body.actual_revision === 'number' ? body.actual_revision : null,
      detail,
    });
  }
  throw new ApiRequestError(res.status, code, detail);
}

export function fetchCoreProfile(
  fetcher: Fetcher = globalThis.fetch.bind(globalThis),
  signal?: AbortSignal,
): Promise<CoreProfileData> {
  return requestJson<CoreProfileData>(fetcher, '/api/profile/core', { method: 'GET', signal });
}

export function upsertCoreProfileItem(
  key: string,
  payload: UpsertCoreProfileInput,
  fetcher: Fetcher = globalThis.fetch.bind(globalThis),
  signal?: AbortSignal,
): Promise<UpsertCoreProfileResponse> {
  const body: Record<string, unknown> = { value: payload.value };
  if (payload.project !== undefined && payload.project !== null && payload.project.trim()) {
    body.project = payload.project.trim();
  }
  if (payload.expected_revision !== undefined && payload.expected_revision !== null) {
    body.expected_revision = payload.expected_revision;
  }
  if (payload.effective_at !== undefined && payload.effective_at !== null && payload.effective_at.trim()) {
    body.effective_at = payload.effective_at.trim();
  }
  return requestJson<UpsertCoreProfileResponse>(
    fetcher,
    `/api/profile/core/items/${encodeProfileKeyPath(key)}`,
    { method: 'PUT', body: JSON.stringify(body), signal },
  );
}

export function deleteCoreProfileItem(
  key: string,
  expectedRevision?: number | null,
  fetcher: Fetcher = globalThis.fetch.bind(globalThis),
  signal?: AbortSignal,
): Promise<DeleteCoreProfileResponse> {
  const qs =
    expectedRevision !== undefined && expectedRevision !== null
      ? `?expected_revision=${encodeURIComponent(String(expectedRevision))}`
      : '';
  return requestJson<DeleteCoreProfileResponse>(
    fetcher,
    `/api/profile/core/items/${encodeProfileKeyPath(key)}${qs}`,
    { method: 'DELETE', signal },
  );
}

export function fetchProactivityMetrics(
  days: number,
  fetcher: Fetcher = globalThis.fetch.bind(globalThis),
  signal?: AbortSignal,
): Promise<ProactivityMetricsReport> {
  return requestJson<ProactivityMetricsReport>(
    fetcher,
    `/api/proactivity/metrics?days=${encodeURIComponent(String(days))}`,
    { method: 'GET', signal },
  );
}
