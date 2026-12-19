// 箱庭 2.0 · Claude Duet 风格主从任务工作台（Master-Detail Tasks Workbench）与成品画廊（Make）
// 零重复设计：
// - 左栏负责导航（小夏 / 任务 / 成品 / 常驻频道 / 历史话题），绝不重复列任务；
// - 「任务」视图为经典 Master-Detail：中列（全部任务 / 建议一键开始 / 定时任务 + 成品微缩图）+ 右列（当前任务详情、置顶成品、折叠步骤、实时次对话与「回复任务」输入框 + 1/N 连续拍板）。
import { useCallback, useEffect, useMemo, useState } from 'react';
import { chatApi } from './ask-api';
import type {
  RoutineBuiltinItem,
  RoutineMineItem,
  SpaceDecideResponse,
  TaskDeliverable,
  TaskThreadSummary,
  WorkshopSessionItem,
} from './ask-api';
import { cleanDeliverableSnippet, deliverableKindLabel, TaskDeliverablePreview } from './ask-deliverables';
import { TaskStatusRing, taskStatusMeta, type ChatTasksState, type EventModeState } from './ask-tasks';

export type AskViewMode = 'chat' | 'tasks' | 'deliverables';

export type SuggestedTaskItem = {
  id: string;
  title: string;
  summary: string;
  sourceLabel: string;
  due?: string | null;
  prompt: string;
  existingTaskThreadId?: number;
};

export type WorkbenchDataState = {
  suggestions: SuggestedTaskItem[];
  mineRoutines: RoutineMineItem[];
  builtinRoutines: RoutineBuiltinItem[];
  loading: boolean;
  refresh: () => void;
  toggleMine: (id: number, enabled: boolean) => Promise<void>;
  toggleBuiltin: (job: string, enabled: boolean) => Promise<void>;
};

const WEEKDAY_CN = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

function formatRelativeAge(iso?: string | null): string {
  if (!iso) return '';
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return '';
  const sec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (sec < 60) return '刚刚';
  const min = Math.floor(sec / 60);
  if (min < 60) return `${min}分钟前`;
  const hr = Math.floor(min / 60);
  if (hr < 24) return `${hr}小时前`;
  const day = Math.floor(hr / 24);
  if (day < 7) return `${day}天前`;
  const wk = Math.floor(day / 7);
  return `${wk}周前`;
}

function formatRoutineCadence(r: RoutineMineItem): string {
  const days = Array.isArray(r.weekdays) && r.weekdays.length > 0 && r.weekdays.length < 7
    ? r.weekdays.map((d) => WEEKDAY_CN[d % 7] || '').filter(Boolean).join('、')
    : '每天';
  const times = Array.isArray(r.times) && r.times.length > 0 ? r.times.join(' / ') : '';
  return [days, times].filter(Boolean).join(' · ') || '定时执行';
}

function buildSuggestions(decide: SpaceDecideResponse | null, tasks: TaskThreadSummary[]): SuggestedTaskItem[] {
  const out: SuggestedTaskItem[] = [];
  const seen = new Set<string>();
  const push = (item: SuggestedTaskItem) => {
    const key = item.title.trim().toLowerCase();
    if (!key || seen.has(key)) return;
    seen.add(key);
    out.push(item);
  };

  for (const t of tasks) {
    if (t.task_source === 'event' && (t.raw_status === 'waiting_user' || t.raw_status === 'done')) {
      push({
        id: `event-${t.thread_id}`,
        title: t.title,
        summary: t.summary || t.goal || '已提前为你预备好方案与草稿，点开即可审阅。',
        sourceLabel: '自动预备',
        prompt: '',
        existingTaskThreadId: t.thread_id,
      });
    }
  }

  for (const p of decide?.pending ?? []) {
    const title = String(p?.title || '').trim();
    if (!title) continue;
    const why = String(p?.why || p?.did || '').trim();
    push({
      id: `pending-${p.id}`,
      title,
      summary: why || '管家提议事项，点击开始由小夏拆成独立任务推进。',
      sourceLabel: '待拍板建议',
      due: p?.due ?? null,
      prompt: `帮我起一个独立任务推进这件事：「${title}」。${why ? `背景：${why}` : ''}`,
    });
  }

  for (const m of decide?.mail_todo ?? []) {
    const title = String(m?.title || m?.subject || '').trim();
    if (!title) continue;
    const summary = String(m?.summary || (m?.sender ? `来自 ${m.sender}` : '')).trim();
    push({
      id: `mail-${m.id ?? title}`,
      title: `处理邮件：${title}`,
      summary: summary || '近期需要回复的邮件，小夏可先核对上下文并起草回复（绝不自动发送）。',
      sourceLabel: '邮件待办',
      prompt: `帮我起一个独立任务：查一下关于「${title}」的邮件全文，整理回复要点并起草一版回复草稿供我审阅（绝不发送）。`,
    });
  }

  for (const pr of decide?.promises ?? []) {
    const title = String(pr?.title || '').trim();
    if (!title) continue;
    push({
      id: `promise-${pr.id ?? title}`,
      title,
      summary: pr.who ? `答应 ${pr.who}${pr.due ? ` · 截止 ${pr.due}` : ''}` : (pr.due ? `截止 ${pr.due}` : '近期承诺事项'),
      sourceLabel: '承诺提醒',
      due: pr.due ?? null,
      prompt: `帮我起一个独立任务推进我的承诺事项：「${title}」，先帮我整理准备清单和初稿。`,
    });
  }

  for (const c of decide?.cards ?? []) {
    const title = String(c?.title || '').trim();
    if (!title) continue;
    push({
      id: `card-${c.id}`,
      title,
      summary: String(c?.summary || c?.body || '').trim() || '等待确认的外部协作卡片。',
      sourceLabel: c?.source ? `来自 ${c.source}` : '协作建议',
      prompt: `帮我起一个独立任务跟进这张卡片：「${title}」。`,
    });
  }

  return out;
}

export function useWorkbenchData(enabled: boolean, tasks: TaskThreadSummary[]): WorkbenchDataState {
  const [decide, setDecide] = useState<SpaceDecideResponse | null>(null);
  const [mineRoutines, setMineRoutines] = useState<RoutineMineItem[]>([]);
  const [builtinRoutines, setBuiltinRoutines] = useState<RoutineBuiltinItem[]>([]);
  const [loading, setLoading] = useState(false);

  const load = useCallback(() => {
    if (!enabled) return;
    setLoading(true);
    void Promise.allSettled([
      chatApi.decideSummary(),
      chatApi.routines(),
    ]).then(([dRes, rRes]) => {
      if (dRes.status === 'fulfilled' && dRes.value) setDecide(dRes.value);
      if (rRes.status === 'fulfilled' && rRes.value) {
        setMineRoutines(Array.isArray(rRes.value.mine) ? rRes.value.mine : []);
        setBuiltinRoutines(Array.isArray(rRes.value.builtin) ? rRes.value.builtin : []);
      }
      setLoading(false);
    });
  }, [enabled]);

  useEffect(() => {
    if (enabled) load();
  }, [enabled, load]);

  const toggleMine = useCallback(async (id: number, next: boolean) => {
    setMineRoutines((prev) => prev.map((r) => (r.id === id ? {...r, enabled: next} : r)));
    try {
      await chatApi.toggleRoutine(id, next);
    } catch {
      load();
    }
  }, [load]);

  const toggleBuiltin = useCallback(async (job: string, next: boolean) => {
    setBuiltinRoutines((prev) => prev.map((r) => (r.job === job ? {...r, enabled: next} : r)));
    try {
      await chatApi.toggleBuiltinRoutine(job, next);
    } catch {
      load();
    }
  }, [load]);

  const suggestions = useMemo(() => buildSuggestions(decide, tasks), [decide, tasks]);

  return {
    suggestions,
    mineRoutines,
    builtinRoutines,
    loading,
    refresh: load,
    toggleMine,
    toggleBuiltin,
  };
}

const EVENT_MODE_COPY: Record<string, {label: string; tone: 'off' | 'obs' | 'prep'; hint: string}> = {
  off: {label: '自动预备 · 关', tone: 'off', hint: '不自动预备事件任务（点击切换）'},
  observe: {label: '仅观察', tone: 'obs', hint: '只记录事件，不自动跑预备（点击切为自动预备）'},
  prepare: {label: '自动预备 · 开', tone: 'prep', hint: '邮件/日历触发时自动只读预备（点击切换）'},
};

export function humanTaskSubline(t: TaskThreadSummary, isStopping: boolean): {prefix: string; detail: string; tone: 'wait' | 'run' | 'done' | 'fail' | 'stop'} {
  const effStatus = isStopping && t.raw_status === 'running' ? 'stopping' : t.status;
  const meta = taskStatusMeta(effStatus);
  if (t.raw_status === 'waiting_user') {
    return {prefix: '需要您输入', detail: t.summary || t.progress_label || '等你确认后继续推进', tone: 'wait'};
  }
  if (t.raw_status === 'running') {
    return {
      prefix: isStopping ? '正在安全停下' : '正在推进',
      detail: isStopping ? '等待当前步骤收尾…' : (t.progress_label || t.plan_progress?.active_label || t.specialist_label || '后台执行中…'),
      tone: 'run',
    };
  }
  if (t.raw_status === 'done') {
    return {
      prefix: t.unread ? '待审阅' : '已完成',
      detail: t.summary || (t.deliverables_count ? `${t.deliverables_count} 份成品已就绪` : t.specialist_label),
      tone: 'done',
    };
  }
  if (t.raw_status === 'failed') {
    return {prefix: '未跑通', detail: t.summary || '点开查看卡点并重试', tone: 'fail'};
  }
  return {prefix: meta.label, detail: t.summary || t.specialist_label, tone: meta.tone};
}

export type WorkshopSessionsState = {
  sessions: WorkshopSessionItem[];
  waitingCount: number;
  runningCount: number;
  reachable: boolean;
  refresh: () => void;
};

export function useWorkshopSessions(enabled: boolean): WorkshopSessionsState {
  const [sessions, setSessions] = useState<WorkshopSessionItem[]>([]);
  const [waitingCount, setWaitingCount] = useState(0);
  const [runningCount, setRunningCount] = useState(0);
  const [reachable, setReachable] = useState(false);

  const load = useCallback(() => {
    if (!enabled) return;
    void chatApi.workshopBoard().then((res) => {
      if (!res) return;
      setReachable(Boolean(res.reachable || res.primary_reachable));
      setWaitingCount(Number(res.counts?.waiting || 0));
      setRunningCount(Number(res.counts?.running || 0));
      const order = ['waiting', 'running', 'done'];
      const lanes = Array.isArray(res.lanes) ? res.lanes : [];
      const flat: WorkshopSessionItem[] = [];
      const seen = new Set<string>();
      for (const key of order) {
        const lane = lanes.find((l) => l.key === key);
        for (const m of lane?.machines ?? []) {
          for (const it of m.items ?? []) {
            if (!it?.thread_id) continue;
            const k = `${it.environment_id || ''}:${it.thread_id}`;
            if (seen.has(k)) continue;
            seen.add(k);
            flat.push({...it, lane: it.lane || key});
          }
        }
      }
      setSessions(flat.slice(0, 6));
    }).catch(() => {});
  }, [enabled]);

  useEffect(() => {
    if (!enabled) return undefined;
    load();
    const timer = window.setInterval(load, 30_000);
    const onSpaceEvent = (ev: Event) => {
      const col = (ev as CustomEvent)?.detail?.collection;
      if (col === 'workshop' || col === 't3' || col === 'projects') load();
    };
    window.addEventListener('hk-space-event', onSpaceEvent);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener('hk-space-event', onSpaceEvent);
    };
  }, [enabled, load]);

  return {sessions, waitingCount, runningCount, reachable, refresh: load};
}

/** 左侧栏活跃工坊会话区（Claude Duet Sessions 精髓：直挂 Kettu / T3 会话，需要输入时亮蓝点） */
export function SidebarWorkshopSessions({
  state,
  onOpenSession,
  onOpenAll,
}: {
  state: WorkshopSessionsState;
  onOpenSession: (s: WorkshopSessionItem) => void;
  onOpenAll: () => void;
}) {
  const shown = state.sessions.slice(0, 4);
  return <section className="ask-group ask-sb-sessions" aria-label="工坊会话">
    <div className="ask-sb-sec-head">
      <h2 className="ask-group-label">工坊会话</h2>
      <button type="button" className="ask-sb-sec-act" onClick={onOpenAll}>全部 ›</button>
    </div>
    {shown.length > 0 ? shown.map((s) => {
      const needsInput = s.lane === 'waiting';
      const isRun = s.lane === 'running';
      const sub = needsInput
        ? `需要您回复${s.project ? ` · ${s.project}` : ''}`
        : isRun
          ? `运行中${s.project ? ` · ${s.project}` : ''}`
          : [s.project, s.updated_ago].filter(Boolean).join(' · ') || '最近会话';
      return <button
        key={`${s.environment_id}:${s.thread_id}`}
        type="button"
        className={`ask-sb-sess${needsInput ? ' is-wait' : isRun ? ' is-run' : ''}`}
        title={s.question ? `${s.title}\n${s.question}` : s.title}
        onClick={() => onOpenSession(s)}
      >
        <span className="ask-sb-sess-ico" aria-hidden="true">
          <svg viewBox="0 0 18 18" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.6">
            <path d="M6.2 5.4 2.8 9l3.4 3.6M11.8 5.4 15.2 9l-3.4 3.6M10 4.2 8 13.8" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </span>
        <span className="ask-sb-sess-copy">
          <span className="ask-sb-sess-title">{s.title}</span>
          <span className={`ask-sb-sess-sub${needsInput ? ' is-wait' : isRun ? ' is-run' : ''}`}>{sub}</span>
        </span>
        {needsInput && <span className="ask-sb-sess-dot" title="需要您回复" />}
      </button>;
    }) : (
      <button type="button" className="ask-sb-sess-empty" onClick={onOpenAll}>
        打开 Kettu 工坊 ›
      </button>
    )}
  </section>;
}

/** 任务工作台 · 中列（Claude Duet Master Queue：全部任务 / 建议 / 定时任务 + 快速派单 + 成品微缩图） */
export function TasksQueueColumn({
  tasksState,
  workbench,
  eventMode,
  selectedTaskId,
  onSelectTask,
  onSelectDeliverable,
  onQuickSpawn,
  onExpandSidebar,
  readOnly = false,
}: {
  tasksState: ChatTasksState;
  workbench: WorkbenchDataState;
  eventMode: EventModeState;
  selectedTaskId: number | null;
  onSelectTask: (threadId: number) => void;
  onSelectDeliverable: (threadId: number, item: TaskDeliverable, generation?: number) => void;
  onQuickSpawn: (prompt: string) => void;
  onExpandSidebar?: () => void;
  readOnly?: boolean;
}) {
  const [tab, setTab] = useState<'all' | 'suggested' | 'scheduled'>('all');
  const [query, setQuery] = useState('');
  const [showSearch, setShowSearch] = useState(false);
  const [draft, setDraft] = useState('');
  const [doneFolded, setDoneFolded] = useState(false);

  const q = query.trim().toLowerCase();
  const filteredTasks = useMemo(() => {
    if (!q) return tasksState.tasks;
    return tasksState.tasks.filter((t) =>
      `${t.title} ${t.summary} ${t.goal} ${t.specialist_label}`.toLowerCase().includes(q),
    );
  }, [tasksState.tasks, q]);

  const activeGroup = useMemo(() => {
    const wait = filteredTasks.filter((t) => t.raw_status === 'waiting_user');
    const run = filteredTasks.filter((t) => t.raw_status === 'running');
    const unreadDone = filteredTasks.filter((t) => t.raw_status === 'done' && t.unread);
    return [...wait, ...run, ...unreadDone];
  }, [filteredTasks]);

  const archiveGroup = useMemo(() => {
    const activeIds = new Set(activeGroup.map((t) => t.thread_id));
    return filteredTasks.filter((t) => !activeIds.has(t.thread_id));
  }, [filteredTasks, activeGroup]);

  const filteredSuggestions = useMemo(() => {
    if (!q) return workbench.suggestions;
    return workbench.suggestions.filter((s) => `${s.title} ${s.summary}`.toLowerCase().includes(q));
  }, [workbench.suggestions, q]);

  const unstartedSuggestions = useMemo(
    () => filteredSuggestions.filter((s) => !s.existingTaskThreadId),
    [filteredSuggestions],
  );

  const evCopy = EVENT_MODE_COPY[eventMode.mode] ?? EVENT_MODE_COPY.off;

  const submitAdd = () => {
    const clean = draft.trim();
    if (!clean) return;
    setDraft('');
    onQuickSpawn(`帮我起一个独立任务：${clean}`);
  };

  const renderTaskRow = (t: TaskThreadSummary) => {
    const isStopping = t.stopping || tasksState.stoppingIds.has(t.thread_id);
    const sub = humanTaskSubline(t, isStopping);
    const selected = selectedTaskId === t.thread_id;
    const delivs = (t.deliverables || []).slice(0, 2);
    const age = formatRelativeAge(t.updated_at || t.finished_at || t.started_at);

    return <div key={t.thread_id} className={`ask-wb-row${selected ? ' is-selected' : ''}`}>
      <button
        type="button"
        className="ask-wb-row-main"
        aria-current={selected ? 'true' : undefined}
        onClick={() => onSelectTask(t.thread_id)}
      >
        <span className="ask-wb-row-ico"><TaskStatusRing tone={sub.tone} /></span>
        <span className="ask-wb-row-copy">
          <span className="ask-wb-row-top">
            <span className="ask-wb-row-title">{t.title}</span>
            {age && <span className="ask-wb-row-age">{age}</span>}
          </span>
          <span className="ask-wb-row-sub">
            <span className={`ask-wb-row-prefix is-${sub.tone}`}>{sub.prefix}</span>
            {sub.detail && <span className="ask-wb-row-detail"> · {sub.detail}</span>}
          </span>
        </span>
      </button>

      {delivs.length > 0 && (
        <div className="ask-wb-thumb-tree">
          {delivs.map((d, idx) => {
            const snippet = cleanDeliverableSnippet(d.detail);
            const showStepBadge = t.raw_status !== 'done' && Boolean(t.plan_progress?.badge);
            return <button
              key={d.artifact_uid || d.id || `${t.thread_id}-${idx}`}
              type="button"
              className="ask-wb-doc-thumb"
              onClick={() => {
                onSelectTask(t.thread_id);
                onSelectDeliverable(t.thread_id, d, t.generation);
              }}
            >
              <span className="ask-wb-doc-thumb-title">{d.title}</span>
              {snippet && <span className="ask-wb-doc-thumb-snippet">{snippet}</span>}
              <span className="ask-wb-doc-thumb-meta">
                <span className={`ask-wb-doc-kind is-${d.kind || 'note'}`}>{deliverableKindLabel(d.kind)}</span>
                {showStepBadge && <span className="ask-wb-doc-step">{t.plan_progress?.badge}</span>}
              </span>
            </button>;
          })}
        </div>
      )}
    </div>;
  };

  return <section className="ask-wb-queue" aria-label="任务队列">
    <header className="ask-wb-qhead">
      <div className="ask-wb-qhead-left">
        {onExpandSidebar && (
          <button
            type="button"
            className="ask-wb-icon-btn"
            aria-label="展开左侧栏"
            title="展开左侧栏"
            onClick={onExpandSidebar}
          >
            <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
              <rect x="3" y="4" width="14" height="12" rx="2.5" /><path d="M8 4v12" />
            </svg>
          </button>
        )}
        <h1 className="ask-wb-qtitle">任务</h1>
        {!readOnly && (
          <button
            type="button"
            className={`ask-wb-ev-pill is-${evCopy.tone}`}
            disabled={eventMode.saving}
            title={evCopy.hint}
            onClick={() => eventMode.cycle()}
          >
            <span className={`ask-wb-ev-dot is-${evCopy.tone}`} aria-hidden="true" />
            <span>{eventMode.saving ? '保存中…' : evCopy.label}</span>
          </button>
        )}
      </div>
      <button
        type="button"
        className={`ask-wb-icon-btn${showSearch ? ' is-on' : ''}`}
        aria-label="筛选任务"
        title="筛选任务"
        onClick={() => { setShowSearch((v) => !v); if (showSearch) setQuery(''); }}
      >
        <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
          <circle cx="9" cy="9" r="5.8" /><path d="M13.6 13.6 17 17" strokeLinecap="round" />
        </svg>
      </button>
    </header>

    <div className="ask-wb-tabs" role="tablist" aria-label="任务视图分类">
      <button type="button" role="tab" aria-selected={tab === 'all'} className={`ask-wb-tab${tab === 'all' ? ' is-on' : ''}`} onClick={() => setTab('all')}>
        全部任务
      </button>
      <button type="button" role="tab" aria-selected={tab === 'suggested'} className={`ask-wb-tab${tab === 'suggested' ? ' is-on' : ''}`} onClick={() => setTab('suggested')}>
        <span>建议</span>
        {workbench.suggestions.length > 0 && <span className="ask-wb-tab-count">{workbench.suggestions.length}</span>}
      </button>
      <button type="button" role="tab" aria-selected={tab === 'scheduled'} className={`ask-wb-tab${tab === 'scheduled' ? ' is-on' : ''}`} onClick={() => setTab('scheduled')}>
        定时任务
      </button>
    </div>

    {showSearch && (
      <div className="ask-wb-search">
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="搜索任务标题、摘要或专才…"
          aria-label="搜索任务"
          autoFocus
        />
      </div>
    )}

    {!readOnly && tab !== 'scheduled' && (
      <form className="ask-wb-add" onSubmit={(e) => { e.preventDefault(); submitAdd(); }}>
        <span className="ask-wb-add-plus" aria-hidden="true">+</span>
        <input
          type="text"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="添加任务，小夏便会开始处理…"
          aria-label="添加新任务"
        />
      </form>
    )}

    <div className="ask-wb-list">
      {tab === 'all' && (
        <>
          {unstartedSuggestions.length > 0 && !q && (
            <div className="ask-wb-sec">
              <div className="ask-wb-sec-label">
                <span>主动建议 · {unstartedSuggestions.length}</span>
              </div>
              {unstartedSuggestions.slice(0, 2).map((s) => (
                <div key={s.id} className="ask-wb-suggest-row">
                  <span className="ask-wb-suggest-ico" aria-hidden="true">
                    <svg viewBox="0 0 18 18" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.6">
                      <path d="M6.6 13.4h4.8M7.4 15.6h3.2M9 2.3a4.6 4.6 0 0 0-2.7 8.3c.5.4.8 1 .8 1.6h3.8c0-.6.3-1.2.8-1.6A4.6 4.6 0 0 0 9 2.3Z" strokeLinecap="round" strokeLinejoin="round" />
                    </svg>
                  </span>
                  <div className="ask-wb-suggest-copy">
                    <div className="ask-wb-suggest-title">{s.title}</div>
                    <div className="ask-wb-suggest-sub">{s.summary}</div>
                  </div>
                  {!readOnly && (
                    <button
                      type="button"
                      className="ask-wb-start-btn"
                      onClick={() => {
                        if (s.existingTaskThreadId) onSelectTask(s.existingTaskThreadId);
                        else onQuickSpawn(s.prompt);
                      }}
                    >
                      {s.existingTaskThreadId ? '审阅' : '开始'}
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}

          {activeGroup.length > 0 && (
            <div className="ask-wb-sec">
              <div className="ask-wb-sec-label"><span>重要任务 · {activeGroup.length}</span></div>
              {activeGroup.map(renderTaskRow)}
            </div>
          )}

          {archiveGroup.length > 0 && (
            <div className="ask-wb-sec">
              <button
                type="button"
                className="ask-wb-sec-toggle"
                aria-expanded={!doneFolded}
                onClick={() => setDoneFolded((v) => !v)}
              >
                <span>最近完成 · {archiveGroup.length}</span>
                <span>{doneFolded ? '▸' : '▾'}</span>
              </button>
              {!doneFolded && archiveGroup.map(renderTaskRow)}
            </div>
          )}

          {filteredTasks.length === 0 && filteredSuggestions.length === 0 && (
            <div className="ask-wb-empty">
              <p>现在还没有后台任务。</p>
              <p className="ask-wb-empty-sub">在上方输入一件事按回车，小夏就会自动挑最合适的专才在后台推进。</p>
            </div>
          )}
        </>
      )}

      {tab === 'suggested' && (
        <div className="ask-wb-sec">
          {filteredSuggestions.length > 0 ? filteredSuggestions.map((s) => (
            <div key={s.id} className="ask-wb-suggest-row is-full">
              <span className="ask-wb-suggest-ico" aria-hidden="true">
                <svg viewBox="0 0 18 18" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.6">
                  <path d="M6.6 13.4h4.8M7.4 15.6h3.2M9 2.3a4.6 4.6 0 0 0-2.7 8.3c.5.4.8 1 .8 1.6h3.8c0-.6.3-1.2.8-1.6A4.6 4.6 0 0 0 9 2.3Z" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
              </span>
              <div className="ask-wb-suggest-copy">
                <div className="ask-wb-suggest-title">{s.title}</div>
                <div className="ask-wb-suggest-sub">{s.summary}</div>
                <div className="ask-wb-suggest-meta">{s.sourceLabel}{s.due ? ` · ${s.due}` : ''}</div>
              </div>
              {!readOnly && (
                <button
                  type="button"
                  className="ask-wb-start-btn"
                  onClick={() => {
                    if (s.existingTaskThreadId) onSelectTask(s.existingTaskThreadId);
                    else onQuickSpawn(s.prompt);
                  }}
                >
                  {s.existingTaskThreadId ? '审阅' : '开始'}
                </button>
              )}
            </div>
          )) : (
            <div className="ask-wb-empty">
              <p>当前没有新的主动建议。</p>
              <p className="ask-wb-empty-sub">小夏会在新邮件、临近日程或待拍板事项出现时，自动把建议摆到这里等你一键开始。</p>
            </div>
          )}
        </div>
      )}

      {tab === 'scheduled' && (
        <div className="ask-wb-sec">
          {workbench.mineRoutines.length > 0 && (
            <>
              <div className="ask-wb-sec-label"><span>我的定时例行 · {workbench.mineRoutines.length}</span></div>
              {workbench.mineRoutines.map((r) => (
                <div key={`mine-${r.id}`} className="ask-wb-routine-row">
                  <div className="ask-wb-routine-copy">
                    <div className="ask-wb-routine-title">{r.title || r.name || `例行 #${r.id}`}</div>
                    <div className="ask-wb-routine-sub">
                      {formatRoutineCadence(r)}
                      {r.last_run_at ? ` · 上次 ${formatRelativeAge(r.last_run_at)}` : ''}
                    </div>
                  </div>
                  {!readOnly && (
                    <button
                      type="button"
                      role="switch"
                      aria-checked={r.enabled}
                      className={`ask-wb-switch${r.enabled ? ' is-on' : ''}`}
                      onClick={() => void workbench.toggleMine(r.id, !r.enabled)}
                    >
                      <span className="ask-wb-switch-knob" />
                    </button>
                  )}
                </div>
              ))}
            </>
          )}

          {workbench.builtinRoutines.length > 0 && (
            <>
              <div className="ask-wb-sec-label"><span>箱庭自带巡检 · {workbench.builtinRoutines.length}</span></div>
              {workbench.builtinRoutines.map((b) => (
                <div key={`builtin-${b.job}`} className="ask-wb-routine-row">
                  <div className="ask-wb-routine-copy">
                    <div className="ask-wb-routine-title">{b.label || b.title || b.job}</div>
                    <div className="ask-wb-routine-sub">
                      {b.description || b.schedule || '系统周期任务'}
                    </div>
                  </div>
                  {!readOnly && (
                    <button
                      type="button"
                      role="switch"
                      aria-checked={b.enabled}
                      className={`ask-wb-switch${b.enabled ? ' is-on' : ''}`}
                      onClick={() => void workbench.toggleBuiltin(b.job, !b.enabled)}
                    >
                      <span className="ask-wb-switch-knob" />
                    </button>
                  )}
                </div>
              ))}
            </>
          )}

          {workbench.mineRoutines.length === 0 && workbench.builtinRoutines.length === 0 && (
            <div className="ask-wb-empty">
              <p>{workbench.loading ? '正在读取定时任务…' : '还没有配置定时例行任务。'}</p>
              <p className="ask-wb-empty-sub">在主对话跟小夏说「每天早上 8:30 帮我汇总邮件与日程」，就会出现在这里。</p>
            </div>
          )}
        </div>
      )}
    </div>
  </section>;
}

type SanitizedBrief = {
  kind: 'json' | 'prompt' | 'plain' | 'none';
  params?: Array<{label: string; value: string}>;
  intentText?: string;
  rawText?: string;
  rawLabel?: string;
};

const JSON_FIELD_LABELS: Array<[string, string]> = [
  ['merchant', '商户'],
  ['vendor', '商户'],
  ['subject', '主题'],
  ['sender', '发件人'],
  ['from', '发件人'],
  ['title', '事项'],
  ['date', '日期'],
  ['due', '截止'],
  ['category', '分类'],
  ['account', '账户'],
];

/** 净化任务目标中的原始 JSON 载荷与 700 字系统委托 Prompt，仅首屏展示人类可读意图/参数，原始细节折叠收纳 */
function sanitizeTaskBrief(task: TaskThreadSummary): SanitizedBrief {
  const raw = String(task.goal || '').trim();
  if (!raw) return {kind: 'none'};

  // 1. 原始 JSON 载荷（如事件触发的账务核对对象）
  if (/^\s*[\[{]/.test(raw)) {
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        const params: Array<{label: string; value: string}> = [];
        for (const [k, label] of JSON_FIELD_LABELS) {
          const v = parsed[k];
          if (v != null && String(v).trim() !== '') params.push({label, value: String(v).trim()});
        }
        const amtJpy = parsed.amount_jpy ?? (parsed.currency === 'JPY' ? parsed.amount : null);
        if (typeof amtJpy === 'number' && Number.isFinite(amtJpy)) {
          params.push({label: '金额', value: `¥${Math.round(amtJpy).toLocaleString('ja-JP')}`});
        } else if (parsed.amount != null && String(parsed.amount).trim() !== '') {
          params.push({label: '金额', value: `${parsed.amount}${parsed.currency ? ` ${parsed.currency}` : ''}`});
        }
        const detail = typeof parsed.detail === 'string' ? parsed.detail.trim() : '';
        const dateMatch = detail.match(/\b(20\d{2}-\d{2}-\d{2})\b/);
        if (dateMatch && !params.some((p) => p.label === '日期')) {
          params.push({label: '日期', value: dateMatch[1]});
        }
        return {
          kind: 'json',
          params: params.slice(0, 5),
          rawText: JSON.stringify(parsed, null, 2),
          rawLabel: '原始触发载荷',
        };
      }
    } catch {
      // fall through
    }
  }

  // 2. 系统委托长 Prompt（包含【他的原话】/【范围】/【红线】/【产出】/【诚实要求】或超长指令）
  const hasScaffold = /【(?:他的原话|范围|要判断的事|必须排除|产出|红线|诚实要求|背景|约束|执行要求)】/.test(raw);
  if (hasScaffold || raw.length > 160) {
    let intent = '';
    const quoteMatch = raw.match(/【他的原话】[^「“"”\n]*[「“"]([^」”"]+)[」”"]/);
    if (quoteMatch && quoteMatch[1]) {
      intent = quoteMatch[1].trim();
    } else if (hasScaffold) {
      const firstLine = raw.split(/\n/)[0].replace(/【[^】]+】\s*/g, '').trim();
      intent = firstLine.slice(0, 140);
    } else {
      intent = raw;
    }
    return {
      kind: 'prompt',
      intentText: intent,
      rawText: raw,
      rawLabel: hasScaffold ? '任务约束与指令' : '展开完整目标',
    };
  }

  return {kind: 'plain', intentText: raw};
}

/** 任务工作台 · 右列顶部固定 48px 极简操作条（始终固定不随内容滚走；窄屏含返回列表按钮） */
export function TaskDetailTopBar({
  task,
  allTasks,
  running,
  stopping,
  onBackToList,
  onStepTask,
  onOpenOriginChat,
  onStop,
}: {
  task: TaskThreadSummary;
  allTasks: TaskThreadSummary[];
  running: boolean;
  stopping: boolean;
  onBackToList?: () => void;
  onStepTask: (threadId: number) => void;
  onOpenOriginChat: () => void;
  onStop: () => void;
}) {
  const idx = allTasks.findIndex((t) => t.thread_id === task.thread_id);
  const total = allTasks.length;
  const hasPrev = idx > 0;
  const hasNext = idx >= 0 && idx < total - 1;
  const sub = humanTaskSubline(task, stopping);
  const canStop = task.raw_status === 'running' && !running;

  return <header className="ask-wb-triage-bar">
    <div className="ask-wb-triage-tags">
      {onBackToList && (
        <button type="button" className="ask-wb-back-list" onClick={onBackToList} aria-label="返回任务列表">
          ‹ 列表
        </button>
      )}
      <span className={`ask-wb-state-chip is-${sub.tone}`}>
        <TaskStatusRing tone={sub.tone} />
        <span>{sub.prefix}</span>
      </span>
      <span className="ask-wb-spec-chip">{task.specialist_label || '通用执行'}</span>
      {task.task_source === 'event' && <span className="ask-wb-spec-chip is-event">自动预备</span>}
      {task.workshop_id && <span className="ask-wb-spec-chip is-workshop">Kettu 工坊</span>}
    </div>
    <div className="ask-wb-triage-acts">
      {total > 1 && idx >= 0 && (
        <div className="ask-wb-pager" aria-label="切换任务">
          <span className="ask-wb-pager-num">{idx + 1} / {total}</span>
          <button
            type="button"
            className="ask-wb-pager-btn"
            disabled={!hasPrev}
            aria-label="上一个任务"
            title="上一个任务"
            onClick={() => hasPrev && onStepTask(allTasks[idx - 1].thread_id)}
          >‹</button>
          <button
            type="button"
            className="ask-wb-pager-btn"
            disabled={!hasNext}
            aria-label="下一个任务"
            title="下一个任务"
            onClick={() => hasNext && onStepTask(allTasks[idx + 1].thread_id)}
          >›</button>
        </div>
      )}
      <button type="button" className="ask-wb-origin-btn" onClick={onOpenOriginChat} title="回到发起该任务的源对话">
        打开源对话
      </button>
      {canStop && (
        <button type="button" className="ask-wb-stop-btn" disabled={stopping} onClick={onStop}>
          {stopping ? '停止中…' : '停止'}
        </button>
      )}
    </div>
  </header>;
}

/** 任务工作台 · 统一滚动流头部（随消息流一起滚动，绝不挤压底部回复输入框） */
export function TaskDetailHero({
  task,
  stopping,
  focusedDeliverable,
  onClearFocusedDeliverable,
}: {
  task: TaskThreadSummary;
  stopping: boolean;
  focusedDeliverable: {threadId: number; generation?: number; item: TaskDeliverable} | null;
  onClearFocusedDeliverable: () => void;
}) {
  const [stepsOpen, setStepsOpen] = useState(false);
  const [rawOpen, setRawOpen] = useState(false);
  const [inlinePreview, setInlinePreview] = useState<TaskDeliverable | null>(null);

  useEffect(() => {
    setStepsOpen(false);
    setRawOpen(false);
    setInlinePreview(null);
  }, [task.thread_id]);

  const activePreview = focusedDeliverable && focusedDeliverable.threadId === task.thread_id
    ? focusedDeliverable.item
    : inlinePreview;

  useEffect(() => {
    if (!activePreview) return undefined;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setInlinePreview(null);
        onClearFocusedDeliverable();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [activePreview, onClearFocusedDeliverable]);

  const brief = useMemo(() => sanitizeTaskBrief(task), [task]);
  const sub = humanTaskSubline(task, stopping);
  const planSteps = task.plan_steps ?? [];
  const delivs = task.deliverables ?? [];
  const age = formatRelativeAge(task.updated_at || task.finished_at || task.started_at);
  const stepCountText = planSteps.length > 0
    ? (task.raw_status === 'done' ? `共 ${planSteps.length} 步` : (task.plan_progress?.badge || `${planSteps.filter((s) => s.status === 'done').length}/${planSteps.length} 步`))
    : '';

  return <section className="ask-wb-hero" aria-label="任务概览">
    <div className="ask-wb-brief">
      <h2 className="ask-wb-brief-title">{task.title}</h2>
      <div className="ask-wb-brief-meta">
        <span>{sub.prefix}</span>
        {stepCountText && <span> · {stepCountText}</span>}
        {delivs.length > 0 && <span> · {delivs.length} 份成品</span>}
        {age && <span> · 更新于 {age}</span>}
      </div>

      {brief.kind === 'json' && brief.params && brief.params.length > 0 && (
        <div className="ask-wb-param-strip" aria-label="触发参数">
          {brief.params.map((p, i) => (
            <span key={i} className="ask-wb-param-pill">
              <span className="ask-wb-param-k">{p.label}</span>
              <span className="ask-wb-param-v">{p.value}</span>
            </span>
          ))}
        </div>
      )}

      {(brief.kind === 'plain' || brief.kind === 'prompt') && brief.intentText && (
        <p className={`ask-wb-intent-quote${brief.kind === 'prompt' && !rawOpen ? ' is-clamped' : ''}`}>
          {brief.intentText}
        </p>
      )}
    </div>

    {delivs.length > 0 && (
      <div className="ask-wb-pinned-delivs">
        {delivs.map((d, i) => {
          const uid = d.artifact_uid || d.id || `${d.title}-${i}`;
          const curUid = activePreview?.artifact_uid || activePreview?.id || activePreview?.title;
          const isSel = Boolean(activePreview && curUid === (d.artifact_uid || d.id || d.title));
          const snippet = cleanDeliverableSnippet(d.detail);
          return <button
            key={uid}
            type="button"
            className={`ask-wb-pinned-card${isSel ? ' is-selected' : ''}`}
            onClick={() => {
              if (isSel) { setInlinePreview(null); onClearFocusedDeliverable(); }
              else { onClearFocusedDeliverable(); setInlinePreview(d); }
            }}
          >
            <span className="ask-wb-pinned-title">{d.title}</span>
            {snippet && <span className="ask-wb-pinned-snippet">{snippet}</span>}
            <span className="ask-wb-pinned-kind">{deliverableKindLabel(d.kind)}</span>
          </button>;
        })}
      </div>
    )}

    {activePreview && (
      <div className="ask-wb-preview-box">
        <TaskDeliverablePreview
          threadId={task.thread_id}
          item={activePreview}
          generation={activePreview.generation ?? task.generation}
          taskDone={task.raw_status === 'done'}
          onClose={() => { setInlinePreview(null); onClearFocusedDeliverable(); }}
        />
      </div>
    )}

    {(planSteps.length > 0 || brief.rawText) && (
      <div className="ask-wb-disclosures">
        {planSteps.length > 0 && (
          <button
            type="button"
            className={`ask-wb-steps-toggle${stepsOpen ? ' is-open' : ''}`}
            aria-expanded={stepsOpen}
            onClick={() => setStepsOpen((v) => !v)}
          >
            <span className="ask-wb-steps-chev" aria-hidden="true">{stepsOpen ? '▾' : '▸'}</span>
            <span>
              {task.raw_status === 'done'
                ? `较早的 ${planSteps.length} 个步骤（全部完成）`
                : `执行步骤 · ${task.plan_progress?.badge || `${planSteps.filter((s) => s.status === 'done').length}/${planSteps.length}`}`}
            </span>
            {!stepsOpen && task.plan_progress?.active_label && task.raw_status === 'running' && (
              <span className="ask-wb-steps-cur">· {task.plan_progress.active_label}</span>
            )}
          </button>
        )}
        {brief.rawText && (
          <button
            type="button"
            className={`ask-wb-steps-toggle${rawOpen ? ' is-open' : ''}`}
            aria-expanded={rawOpen}
            onClick={() => setRawOpen((v) => !v)}
          >
            <span className="ask-wb-steps-chev" aria-hidden="true">{rawOpen ? '▾' : '▸'}</span>
            <span>{brief.rawLabel || '完整委托说明'}</span>
          </button>
        )}
      </div>
    )}

    {stepsOpen && planSteps.length > 0 && (
      <ol className="ask-wb-steps-list">
        {planSteps.map((st) => {
          const glyph = st.status === 'done' ? '✓' : (st.status === 'active' ? '●' : (st.status === 'blocked' ? '!' : '○'));
          return <li key={st.id} className={`ask-wb-step is-${st.status}`}>
            <span className="ask-wb-step-g" aria-hidden="true">{glyph}</span>
            <span className="ask-wb-step-t">
              <span>{st.label}</span>
              {st.blocked_reason && <span className="ask-wb-step-note is-err">阻塞：{st.blocked_reason}</span>}
              {!st.blocked_reason && st.detail && <span className="ask-wb-step-note">{st.detail}</span>}
            </span>
          </li>;
        })}
      </ol>
    )}

    {rawOpen && brief.rawText && (
      <pre className="ask-wb-raw-box">{brief.rawText}</pre>
    )}
  </section>;
}

/** 成品画廊视图（Claude Duet Make 风格：集中展示所有任务产出的文档、表格、邮件草稿与代码 Diff） */
export function DeliverablesGalleryView({
  tasksState,
  onOpenTask,
  onQuickCreate,
  onExpandSidebar,
  readOnly = false,
}: {
  tasksState: ChatTasksState;
  onOpenTask: (threadId: number) => void;
  onQuickCreate: (prompt: string) => void;
  onExpandSidebar?: () => void;
  readOnly?: boolean;
}) {
  const [query, setQuery] = useState('');
  const [draft, setDraft] = useState('');
  const [selected, setSelected] = useState<{threadId: number; taskTitle: string; taskDone: boolean; generation?: number; item: TaskDeliverable} | null>(null);

  useEffect(() => {
    if (!selected) return undefined;
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setSelected(null); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [selected]);

  const items = useMemo(() => {
    const out: {threadId: number; taskTitle: string; taskDone: boolean; updatedAt: string | null; generation?: number; item: TaskDeliverable}[] = [];
    for (const t of tasksState.tasks) {
      for (const d of (t.deliverables || [])) {
        out.push({threadId: t.thread_id, taskTitle: t.title, taskDone: t.raw_status === 'done', updatedAt: d.updated_at || t.updated_at, generation: t.generation, item: d});
      }
    }
    const q = query.trim().toLowerCase();
    if (!q) return out;
    return out.filter((x) => `${x.item.title} ${x.item.detail || ''} ${x.taskTitle}`.toLowerCase().includes(q));
  }, [tasksState.tasks, query]);

  const submitMake = () => {
    const clean = draft.trim();
    if (!clean) return;
    setDraft('');
    onQuickCreate(`帮我起一个独立任务制作成品：${clean}`);
  };

  return <section className="ask-make-view" aria-label="成品画廊">
    <header className="ask-make-head">
      <div className="ask-wb-qhead-left">
        {onExpandSidebar && (
          <button
            type="button"
            className="ask-wb-icon-btn"
            aria-label="展开左侧栏"
            title="展开左侧栏"
            onClick={onExpandSidebar}
          >
            <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
              <rect x="3" y="4" width="14" height="12" rx="2.5" /><path d="M8 4v12" />
            </svg>
          </button>
        )}
        <h1 className="ask-make-title">成品</h1>
      </div>
      <div className="ask-make-search">
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="搜索报告、草稿、表格或代码…"
          aria-label="搜索成品"
        />
      </div>
    </header>

    {!readOnly && (
      <div className={`ask-make-hero${selected ? ' is-compact' : ''}`}>
        {!selected && <p className="ask-make-hero-h">制作对你有用的成品</p>}
        <form className="ask-make-hero-form" onSubmit={(e) => { e.preventDefault(); submitMake(); }}>
          <input
            type="text"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder="描述你想让小夏生成的报告、邮件草稿、对比表或调研页…"
            aria-label="描述要制作的成品"
          />
          <button type="submit" disabled={!draft.trim()}>开始制作</button>
        </form>
      </div>
    )}

    {selected && (
      <div className="ask-make-preview">
        <div className="ask-make-preview-bar">
          <span className="ask-make-preview-from">来自任务：{selected.taskTitle}</span>
          <div className="ask-make-preview-acts">
            <button type="button" className="ask-wb-origin-btn" onClick={() => onOpenTask(selected.threadId)}>在任务中打开 ›</button>
          </div>
        </div>
        <TaskDeliverablePreview
          threadId={selected.threadId}
          generation={selected.generation}
          taskDone={selected.taskDone}
          item={selected.item}
          onClose={() => setSelected(null)}
        />
      </div>
    )}

    <div className="ask-make-sec-h">最近交付 · {items.length}</div>
    {items.length > 0 ? (
      <div className="ask-make-grid">
        {items.map((x, idx) => {
          const snippet = cleanDeliverableSnippet(x.item.detail);
          return <button
            key={x.item.artifact_uid || x.item.id || `${x.threadId}-${idx}`}
            type="button"
            className={`ask-make-card${selected?.item === x.item ? ' is-active' : ''}`}
            onClick={() => setSelected({threadId: x.threadId, taskTitle: x.taskTitle, taskDone: x.taskDone, generation: x.generation, item: x.item})}
          >
            <div className="ask-make-card-paper">
              <div className="ask-make-card-title">{x.item.title}</div>
              <div className="ask-make-card-snippet">{snippet || `由任务「${x.taskTitle}」交付，点击展开排版全文。`}</div>
            </div>
            <div className="ask-make-card-foot">
              <span className={`ask-wb-doc-kind is-${x.item.kind || 'note'}`}>{deliverableKindLabel(x.item.kind)}</span>
              <span className="ask-make-card-task">{x.taskTitle}</span>
              {x.updatedAt && <span className="ask-make-card-age">{formatRelativeAge(x.updatedAt)}</span>}
            </div>
          </button>;
        })}
      </div>
    ) : (
      <div className="ask-wb-empty">
        <p>还没有交付成品。</p>
        <p className="ask-wb-empty-sub">任务生成的邮件草稿、核验表格、代码 Diff 和调研文档都会自动沉淀在这里。</p>
      </div>
    )}
  </section>;
}
