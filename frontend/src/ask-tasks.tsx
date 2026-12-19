// 主对话 + 独立任务次对话前端交互（Slice 1 · R10 / R11）：
// 1. TaskCapsuleBar：对话顶栏轻胶囊 + 毛玻璃浮层分组清单（待确认 → 进行中 → 已结束），平时不占画布、绝不压底部输入框；
// 2. TaskThreadHeader：进入任务次对话后的精简头栏（← 回主对话 / 专才标签 / 人话实时进度 / 诚实 Stop / 可折叠交付物区）；
// 3. TaskCardInline：主对话回复内嵌实时 TaskCard，刷新不丢卡并按 task_thread_id 自动水合。

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { chatApi } from './ask-api';
import type { ChatTasksResponse, EventTasksMode, TaskCardPart, TaskDeliverable, TaskPlanStep, TaskReceiptPart, TaskThreadSummary, ThreadInfo, UnbackedPromisePart } from './ask-api';
import { TaskDeliverablePreview, deliverableKindLabel } from './ask-deliverables';

const STOP_NEGATION_RE = /(?:不要|别|不用|勿|别去|先别|暂不|切勿|don'?t|do\s+not|never|not)\s*(?:停|停止|取消|终止|stop|cancel)/i;
const STOP_CMD_RE = /^(?:先|现在|立刻|马上|请|帮我|直接|赶紧|给我|都)?(?:别跑了?|不用跑了?|不要跑了?|停一下|停掉(?:吧|任务|这个任务|它)?|停止(?:运行|执行|任务|这个任务|吧)?|取消(?:当前|这个|全部)?任务|我自己(?:去)?(?:做|解决|处理)(?:吧)?|stop(?:\s+(?:it|now|this|all|running|tasks?))?|cancel(?:\s+(?:it|this|all|current|tasks?))?)[！!。.~～，,\s]*$/i;

export function isStopTaskPrompt(text: string): boolean {
  const cleaned = text.replace(/\s+/g, ' ').trim();
  if (!cleaned || cleaned.length > 36) return false;
  if (STOP_NEGATION_RE.test(cleaned)) return false;
  return STOP_CMD_RE.test(cleaned);
}

export function isTaskCardPart(p: unknown): p is TaskCardPart {
  return Boolean(p && typeof p === 'object' && (p as any).type === 'task_card' && typeof (p as any).task_thread_id === 'number');
}

export function isTaskReceiptPart(p: unknown): p is TaskReceiptPart {
  return Boolean(p && typeof p === 'object' && (p as any).type === 'task_receipt' && typeof (p as any).task_thread_id === 'number');
}

export function isUnbackedPromisePart(p: unknown): p is UnbackedPromisePart {
  return Boolean(p && typeof p === 'object' && (p as any).type === 'unbacked_promise' && typeof (p as any).message === 'string');
}

export function taskStatusMeta(status: string): {label: string; tone: 'wait' | 'run' | 'done' | 'fail' | 'stop'} {
  switch (status) {
    case 'waiting_user': return {label: '待确认', tone: 'wait'};
    case 'stopping': return {label: '停止中…', tone: 'stop'};
    case 'running': return {label: '进行中', tone: 'run'};
    case 'done': return {label: '已完成', tone: 'done'};
    case 'failed': return {label: '未跑通', tone: 'fail'};
    case 'stopped': return {label: '已停止', tone: 'stop'};
    default: return {label: '进行中', tone: 'run'};
  }
}

export type ChatTasksState = {
  tasks: TaskThreadSummary[];
  counts: ChatTasksResponse['counts'];
  loading: boolean;
  stoppingIds: ReadonlySet<number>;
  refresh: () => void;
  stopTask: (threadId: number, messageId?: number | null) => Promise<boolean>;
  byThreadId: ReadonlyMap<number, TaskThreadSummary>;
};

const EMPTY_COUNTS: ChatTasksResponse['counts'] = {
  waiting_user: 0, running: 0, done: 0, failed: 0, stopped: 0, total_active: 0,
};

export function useChatTasks(
  enabled: boolean,
  toast: (msg: string, kind?: string) => void,
): ChatTasksState {
  const [tasks, setTasks] = useState<TaskThreadSummary[]>([]);
  const [counts, setCounts] = useState<ChatTasksResponse['counts']>(EMPTY_COUNTS);
  const [loading, setLoading] = useState(false);
  const [stoppingIds, setStoppingIds] = useState<Set<number>>(() => new Set());
  const abortRef = useRef<AbortController | null>(null);
  const loadSeqRef = useRef<number>(0);

  const load = useCallback(() => {
    if (!enabled) return;
    abortRef.current?.abort();
    const ac = new AbortController();
    abortRef.current = ac;
    const seq = ++loadSeqRef.current;
    setLoading(true);
    void chatApi.tasks(ac.signal).then((res) => {
      if (ac.signal.aborted || seq !== loadSeqRef.current) return;
      const list = Array.isArray(res?.tasks) ? res.tasks : [];
      setTasks(list);
      setCounts(res?.counts ?? EMPTY_COUNTS);
      setStoppingIds((prev) => {
        if (!prev.size) return prev;
        const next = new Set(prev);
        for (const id of prev) {
          const item = list.find((t) => t.thread_id === id);
          if (!item || (item.raw_status !== 'running' && !item.stopping)) {
            next.delete(id);
          }
        }
        return next;
      });
    }).catch(() => {
      // 静默跳过瞬时拉取失败，保持上一份有效任务快照
    }).finally(() => {
      if (!ac.signal.aborted && seq === loadSeqRef.current) setLoading(false);
    });
  }, [enabled]);

  const lastSseVersionRef = useRef<number>(0);

  useEffect(() => {
    if (!enabled) return;
    load();
    const onSpaceEvent = (ev: Event) => {
      const detail = (ev as CustomEvent)?.detail;
      if (detail?.event === 'tasks_changed' || detail?.type === 'tasks_changed') {
        const ver = typeof detail?.version === 'number' ? detail.version : Number(detail?.data?.version || 0);
        if (ver > 0) {
          if (ver < lastSseVersionRef.current) return;
          lastSseVersionRef.current = ver;
        }
        load();
      }
    };
    window.addEventListener('hk-space-event', onSpaceEvent);
    window.addEventListener('hk-tasks-changed', load);
    return () => {
      window.removeEventListener('hk-space-event', onSpaceEvent);
      window.removeEventListener('hk-tasks-changed', load);
      abortRef.current?.abort();
    };
  }, [enabled, load]);

  // 有活跃任务时轻量 6 秒轮询实时人话进度，空闲时零轮询开销
  const hasActive = counts.total_active > 0 || stoppingIds.size > 0;
  useEffect(() => {
    if (!enabled || !hasActive) return;
    const t = window.setInterval(load, 6000);
    return () => window.clearInterval(t);
  }, [enabled, hasActive, load]);

  const stopTask = useCallback(async (threadId: number, messageId?: number | null): Promise<boolean> => {
    setStoppingIds((prev) => new Set(prev).add(threadId));
    try {
      const {status, body} = await chatApi.stopTask(threadId, messageId);
      if (status === 200) {
        if (body.stopped === false && body.status) {
          toast(`该任务已结束（${taskStatusMeta(String(body.status)).label}）`, 'info');
        } else {
          toast('任务已停止', 'info');
        }
        load();
        return true;
      } else if (status === 202) {
        toast(String(body.detail || '已发出停止指令，正在安全收尾…'), 'info');
        load();
        return true;
      } else {
        setStoppingIds((prev) => { const n = new Set(prev); n.delete(threadId); return n; });
        toast(String(body.detail || body.error || `停止未确认（HTTP ${status}）`), 'error');
        load();
        return false;
      }
    } catch {
      setStoppingIds((prev) => { const n = new Set(prev); n.delete(threadId); return n; });
      toast('停止请求发送失败，后台可能仍在运行', 'error');
      return false;
    }
  }, [load, toast]);

  const byThreadId = useMemo(() => {
    const m = new Map<number, TaskThreadSummary>();
    for (const t of tasks) m.set(t.thread_id, t);
    return m;
  }, [tasks]);

  return {tasks, counts, loading, stoppingIds, refresh: load, stopTask, byThreadId};
}

export type EventModeState = {
  mode: EventTasksMode;
  version: number;
  saving: boolean;
  cycle: () => void;
  setMode: (next: EventTasksMode) => void;
};

const EVENT_MODE_META: Record<EventTasksMode, {label: string; short: string; tone: 'off' | 'obs' | 'prep'; hint: string}> = {
  off: {label: '自动预备：暂停', short: '预备暂停', tone: 'off', hint: '点击切到「观察模式」或「自动预备」'},
  observe: {label: '自动预备：观察中', short: '观察模式', tone: 'obs', hint: '仅记录命中事件，点击开启自动起草预备'},
  prepare: {label: '自动预备：已开启', short: '自动预备', tone: 'prep', hint: '重要邮件/事件来时自动只读预备草稿（绝不外发），点击切换'},
};

const NEXT_EVENT_MODE: Record<EventTasksMode, EventTasksMode> = {
  off: 'prepare',
  observe: 'prepare',
  prepare: 'observe',
};

export function useEventTasksMode(
  enabled: boolean,
  toast: (msg: string, kind?: string) => void,
): EventModeState {
  const [mode, setModeState] = useState<EventTasksMode>('off');
  const [version, setVersion] = useState<number>(1);
  const [saving, setSaving] = useState<boolean>(false);

  const load = useCallback(() => {
    if (!enabled) return;
    void chatApi.proactivityPolicy().then((res) => {
      const p = res?.policy ?? res;
      const m = p?.event_tasks_mode;
      if (m === 'off' || m === 'observe' || m === 'prepare') setModeState(m);
      if (typeof p?.version === 'number' && p.version > 0) setVersion(p.version);
    }).catch(() => {});
  }, [enabled]);

  useEffect(() => {
    if (!enabled) return;
    load();
    const onSync = () => load();
    window.addEventListener('hk-proactivity-changed', onSync);
    return () => window.removeEventListener('hk-proactivity-changed', onSync);
  }, [enabled, load]);

  const setMode = useCallback((next: EventTasksMode) => {
    if (!enabled || saving) return;
    setSaving(true);
    void chatApi.setEventTasksMode(next, version).then((res) => {
      if (res.ok) {
        const updated = res.policy?.event_tasks_mode ?? next;
        setModeState(updated);
        if (typeof res.policy?.version === 'number') setVersion(res.policy.version);
        toast(EVENT_MODE_META[updated].label, 'info');
        window.dispatchEvent(new CustomEvent('hk-proactivity-changed'));
      } else if (res.status === 409) {
        load();
        toast('配置刚被其他设备更新，已同步最新状态', 'info');
      } else {
        toast(res.error || '切换自动预备模式未成功', 'error');
      }
    }).catch(() => {
      toast('网络异常，切换自动预备模式未送达', 'error');
    }).finally(() => setSaving(false));
  }, [enabled, saving, version, load, toast]);

  const cycle = useCallback(() => {
    setMode(NEXT_EVENT_MODE[mode]);
  }, [mode, setMode]);

  return {mode, version, saving, cycle, setMode};
}

export function TaskCapsuleBar({
  state,
  activeThreadId,
  onOpenTask,
  onOpenHistory,
  eventMode,
  showHistoryButton = true,
  readOnly = false,
}: {
  state: ChatTasksState;
  activeThreadId: number | null;
  onOpenTask: (threadId: number) => void;
  onOpenHistory?: () => void;
  onQuickLaunch?: (prompt: string, mode: 'fill' | 'send') => void;
  eventMode?: EventModeState;
  showHistoryButton?: boolean;
  readOnly?: boolean;
}) {
  const [hubOpen, setHubOpen] = useState(false);
  const [inlinePreview, setInlinePreview] = useState<{threadId: number; generation?: number; item: TaskDeliverable} | null>(null);
  const hostRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!hubOpen) return;
    const onDown = (e: MouseEvent) => {
      if (hostRef.current && !hostRef.current.contains(e.target as Node)) {
        setHubOpen(false);
        setInlinePreview(null);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (inlinePreview) setInlinePreview(null);
        else setHubOpen(false);
      }
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [hubOpen, inlinePreview]);

  const waiting = state.tasks.filter((t) => t.raw_status === 'waiting_user');
  const running = state.tasks.filter((t) => t.raw_status === 'running');
  const finished = state.tasks.filter((t) => t.raw_status !== 'waiting_user' && t.raw_status !== 'running');

  const hasActive = waiting.length > 0 || running.length > 0;
  const hasTasks = state.tasks.length > 0;
  const tone = waiting.length ? 'wait' : running.length ? 'run' : 'done';
  const headlineParts: string[] = [];
  if (waiting.length) headlineParts.push(`${waiting.length} 待确认`);
  if (running.length) headlineParts.push(`${running.length} 进行中`);
  const activePreview = waiting[0]?.title || running[0]?.progress_label || running[0]?.title || '';

  const recentDeliverables = useMemo(() => {
    const out: {threadId: number; taskTitle: string; generation?: number; item: TaskDeliverable}[] = [];
    for (const t of state.tasks) {
      for (const d of (t.deliverables || [])) {
        out.push({threadId: t.thread_id, taskTitle: t.title, generation: t.generation, item: d});
        if (out.length >= 8) return out;
      }
    }
    return out;
  }, [state.tasks]);

  const evMeta = eventMode ? EVENT_MODE_META[eventMode.mode] : null;

  const renderGroup = (label: string, items: TaskThreadSummary[]) => {
    if (!items.length) return null;
    return <div className="ask-grok-group" key={label}>
      <div className="ask-grok-group-head">{label}（{items.length}）</div>
      {items.map((item) => {
        const isStopping = item.stopping || state.stoppingIds.has(item.thread_id);
        const effStatus = isStopping && item.raw_status === 'running' ? 'stopping' : item.status;
        const meta = taskStatusMeta(effStatus);
        const isCurrent = activeThreadId === item.thread_id;
        const metaBits = [
          item.specialist_label || '',
          item.task_source === 'event' ? '自动预备' : '',
          item.plan_progress?.badge || '',
          item.raw_status === 'running'
            ? (isStopping ? '正在安全停下…' : item.progress_label || '正在推进')
            : (item.summary || meta.label),
        ].filter(Boolean);
        return <div key={item.thread_id} className={`ask-grok-row${isCurrent ? ' is-current' : ''}`}>
          <button type="button" className="ask-grok-row-main" onClick={() => { setHubOpen(false); setInlinePreview(null); onOpenTask(item.thread_id); }}>
            <span className={`ask-tk-dot is-${meta.tone}`} aria-hidden="true" />
            <span className="ask-grok-row-body">
              <span className="ask-grok-row-title">{item.title}</span>
              <span className="ask-grok-row-sub">{metaBits.join(' · ')}</span>
            </span>
          </button>
          {item.stoppable ? (
            <button
              type="button"
              className="ask-tk-stop-btn"
              disabled={isStopping}
              onClick={(e) => { e.stopPropagation(); void state.stopTask(item.thread_id, item.active_message_id); }}
            >
              {isStopping ? '停…' : '停止'}
            </button>
          ) : (
            <button
              type="button"
              className="ask-grok-row-go"
              onClick={() => { setHubOpen(false); setInlinePreview(null); onOpenTask(item.thread_id); }}
            >
              {item.raw_status === 'waiting_user' ? '去确认 ›' : '查看 ›'}
            </button>
          )}
        </div>;
      })}
    </div>;
  };

  return <div className="ask-grok-bar-wrap" ref={hostRef}>
    <div className="ask-grok-bar">
      <div className="ask-grok-bar-left">
        {showHistoryButton && onOpenHistory && (
          <button type="button" className="ask-grok-link" aria-label="对话列表" title="历史话题与收藏" onClick={onOpenHistory}>
            <span>历史</span>
          </button>
        )}
      </div>

      <div className="ask-grok-bar-center">
        {hasActive ? (
          <button
            type="button"
            className={`ask-tk-capsule is-${tone}`}
            aria-expanded={hubOpen}
            onClick={() => { setHubOpen((v) => !v); setInlinePreview(null); }}
          >
            <span className={`ask-tk-dot is-${tone}`} aria-hidden="true" />
            <span className="ask-tk-capsule-count">{headlineParts.join(' · ')}</span>
            {activePreview && <span className="ask-tk-capsule-preview">{activePreview}</span>}
            <span className="ask-tk-caret" aria-hidden="true">{hubOpen ? '▴' : '▾'}</span>
          </button>
        ) : (
          <button
            type="button"
            className={`ask-grok-quiet-trigger${hubOpen ? ' is-open' : ''}`}
            aria-expanded={hubOpen}
            onClick={() => { setHubOpen((v) => !v); setInlinePreview(null); }}
          >
            <span className="ask-grok-idle-dot" aria-hidden="true" />
            <span>{finished.length ? `任务记录 (${finished.length})` : '小夏在线值守'}</span>
            <span className="ask-tk-caret" aria-hidden="true">{hubOpen ? '▴' : '▾'}</span>
          </button>
        )}
      </div>

      <div className="ask-grok-bar-right">
        {eventMode && evMeta && !readOnly && (
          <button
            type="button"
            className={`ask-grok-mode-link is-mode-${evMeta.tone}`}
            disabled={eventMode.saving}
            title={evMeta.hint}
            onClick={() => eventMode.cycle()}
          >
            <span className={`ask-grok-mode-dot is-${evMeta.tone}`} aria-hidden="true" />
            <span>{eventMode.saving ? '切换…' : evMeta.short}</span>
          </button>
        )}
      </div>
    </div>

    {hubOpen && <div className="ask-grok-overlay" role="dialog" aria-label="任务与成品工作台">
      {inlinePreview ? (
        <div className="ask-grok-overlay-preview">
          <button type="button" className="ask-grok-back-btn" onClick={() => setInlinePreview(null)}>‹ 返回清单</button>
          <TaskDeliverablePreview
            threadId={inlinePreview.threadId}
            generation={inlinePreview.generation}
            item={inlinePreview.item}
            onClose={() => setInlinePreview(null)}
          />
        </div>
      ) : (
        <>
          <div className="ask-grok-overlay-head">
            <span>任务与交付</span>
            <button type="button" className="ask-tk-refresh" onClick={() => state.refresh()}>
              {state.loading ? '核对中…' : '刷新'}
            </button>
          </div>
          <div className="ask-grok-overlay-body">
            {hasTasks ? <>
              {renderGroup('待确认', waiting)}
              {renderGroup('进行中', running)}
              {renderGroup('最近完成', finished.slice(0, 6))}
            </> : <div className="ask-tk-pop-empty">暂无进行中任务，直接跟小夏交代即可自动拆分专道执行。</div>}

            {recentDeliverables.length > 0 && (
              <div className="ask-grok-group">
                <div className="ask-grok-group-head">近期成品（{recentDeliverables.length}）</div>
                <div className="ask-grok-deliv-list">
                  {recentDeliverables.map(({threadId, generation, item}, idx) => (
                    <button
                      key={item.id || `${threadId}-${idx}`}
                      type="button"
                      className="ask-grok-deliv-row"
                      onClick={() => setInlinePreview({threadId, generation, item})}
                    >
                      <span className={`ask-grok-deliv-tag is-${item.kind || 'note'}`}>{deliverableKindLabel(item.kind)}</span>
                      <span className="ask-grok-deliv-name">{item.title}</span>
                      <span className="ask-grok-deliv-open" aria-hidden="true">预览 ›</span>
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>
        </>
      )}
    </div>}
  </div>;
}

export function TaskThreadHeader({
  threadInfo,
  liveTask,
  running,
  stopping,
  onBackToMain,
  onStop,
}: {
  threadInfo: ThreadInfo;
  liveTask?: TaskThreadSummary;
  running: boolean;
  stopping: boolean;
  onBackToMain: () => void;
  onStop: () => void;
}) {
  const [planOpen, setPlanOpen] = useState(false);
  const [delivOpen, setDelivOpen] = useState(false);
  const [previewItem, setPreviewItem] = useState<TaskDeliverable | null>(null);
  const threadId = liveTask?.thread_id ?? threadInfo.id;

  // 切换任务线程或代际时立即清空上一任务的成品预览与展开态（Gate 4：零残留）
  useEffect(() => {
    setPreviewItem(null);
    setPlanOpen(false);
  }, [threadId, liveTask?.generation]);

  const title = liveTask?.title || threadInfo.title || '任务次对话';
  const specLabel = liveTask?.specialist_label || threadInfo.task_specialist_label || '通用执行';
  const rawStatus = liveTask?.raw_status || threadInfo.task_status || (running ? 'running' : 'done');
  const effStatus = stopping && rawStatus === 'running' ? 'stopping' : rawStatus;
  const meta = taskStatusMeta(effStatus);
  const progress = liveTask?.progress_label || threadInfo.task_progress_label || (rawStatus === 'running' ? '正在推进任务…' : '');
  const planSteps: TaskPlanStep[] = liveTask?.plan_steps ?? threadInfo.task_plan_steps ?? [];
  const planProg = liveTask?.plan_progress ?? threadInfo.task_plan_progress;
  const taskSource = liveTask?.task_source ?? threadInfo.task_source ?? 'user';
  const workshopId = liveTask?.workshop_id ?? threadInfo.task_workshop_id ?? '';
  const deliverables: TaskDeliverable[] = liveTask?.deliverables ?? threadInfo.task_deliverables ?? [];
  // 红队 P2-1：本地已有活跃流时输入框已提供「停止 + Esc」，页头仅在脱离本地流的运行中任务上展示停止入口，避免双按钮
  const canStop = rawStatus === 'running' && !running;

  return <header className="ask-tk-head">
    <div className="ask-tk-head-row">
      <button type="button" className="ask-tk-back" onClick={onBackToMain}>← 回主对话</button>
      <div className="ask-tk-head-meta">
        <span className="ask-tk-head-title">{title}</span>
        <span className="ask-tk-spec">{specLabel}</span>
        {taskSource === 'event' && <span className="ask-tk-spec is-event">自动预备</span>}
        {workshopId && <span className="ask-tk-spec is-workshop">工坊联动</span>}
        <span className={`ask-tk-badge is-${meta.tone}`}>
          <span className={`ask-tk-dot is-${meta.tone}`} aria-hidden="true" />
          <span>{rawStatus === 'running' && progress ? progress : meta.label}</span>
        </span>
      </div>
      {canStop && (
        <button type="button" className="ask-tk-stop-btn" disabled={stopping} onClick={onStop}>
          {stopping ? '停止中…' : '停止任务'}
        </button>
      )}
    </div>

    {planSteps.length > 0 && <div className="ask-tk-plan">
      <button type="button" className="ask-tk-plan-toggle" aria-expanded={planOpen} onClick={() => setPlanOpen((v) => !v)}>
        <span className="ask-tk-plan-summary">
          <span className="ask-tk-plan-badge">{planProg?.badge || `${planSteps.filter((s) => s.status === 'done').length}/${planSteps.length} 步`}</span>
          <span className="ask-tk-plan-cur">
            {planProg?.blocked_reason
              ? `阻塞：${planProg.blocked_reason}`
              : (planProg?.active_label || (rawStatus === 'done' ? '全部步骤已完成' : planSteps[0]?.label || ''))}
          </span>
        </span>
        <span>{planOpen ? '收起步骤 ▴' : '查看蓝图 ▾'}</span>
      </button>
      {planOpen && <ol className="ask-tk-plan-list">
        {planSteps.map((st) => {
          const glyph = st.status === 'done' ? '✓' : (st.status === 'active' ? '●' : (st.status === 'blocked' ? '!' : '○'));
          return <li key={st.id} className={`ask-tk-plan-step is-${st.status}`}>
            <span className="ask-tk-step-glyph" aria-hidden="true">{glyph}</span>
            <span className="ask-tk-step-copy">
              <span className="ask-tk-step-label">{st.label}</span>
              {st.blocked_reason && <span className="ask-tk-step-blocked">阻塞原因：{st.blocked_reason}</span>}
              {!st.blocked_reason && st.detail && <span className="ask-tk-step-detail">{st.detail}</span>}
            </span>
          </li>;
        })}
      </ol>}
    </div>}

    {deliverables.length > 0 && <div className="ask-tk-deliv">
      <button type="button" className="ask-tk-deliv-toggle" aria-expanded={delivOpen} onClick={() => setDelivOpen((v) => !v)}>
        <span>成品与交付物（{deliverables.length}）</span>
        <span>{delivOpen ? '收起 ▴' : '展开 ▾'}</span>
      </button>
      {delivOpen && <div className="ask-tk-deliv-pills">
        {deliverables.map((d, idx) => {
          const activeUid = previewItem?.artifact_uid || previewItem?.id || previewItem?.title;
          const myUid = d.artifact_uid || d.id || d.title;
          const selected = Boolean(previewItem && activeUid === myUid);
          return <button
            key={`${myUid}-${idx}`}
            type="button"
            className={`ask-tk-deliv-pill${selected ? ' is-selected' : ''}`}
            onClick={() => setPreviewItem(selected ? null : d)}
          >
            <span className="ask-tk-deliv-kind">{deliverableKindLabel(d.kind)}</span>
            <span className="ask-tk-deliv-title">{d.title}</span>
            {d.truncated && <span className="ask-mk-flag is-warn">摘要</span>}
          </button>;
        })}
      </div>}
      {previewItem && (
        <TaskDeliverablePreview
          threadId={threadId}
          item={previewItem}
          generation={previewItem.generation ?? liveTask?.generation ?? threadInfo.task_generation}
          onClose={() => setPreviewItem(null)}
        />
      )}
    </div>}
  </header>;
}

/** Claude Duet 风格轻量内联任务链接（取代对话流里笨重的黑底任务大卡片） */
export function TaskCardInline({
  part,
  liveTask,
  onOpenTask,
}: {
  part: TaskCardPart;
  liveTask?: TaskThreadSummary;
  onOpenTask: (threadId: number) => void;
}) {
  const status = liveTask?.status || part.status || 'running';
  const meta = taskStatusMeta(status);
  const title = liveTask?.title || part.title || '后台任务';
  const stepText = liveTask?.plan_progress?.badge || '';
  const stateLabel = liveTask?.raw_status === 'waiting_user'
    ? '需要你确认'
    : liveTask?.raw_status === 'running'
      ? (stepText ? `进行中 · ${stepText}` : '进行中')
      : liveTask?.raw_status === 'done'
        ? (liveTask.deliverables_count ? `待审阅 · ${liveTask.deliverables_count} 份成品` : '已完成')
        : meta.label;
  const sub = liveTask
    ? (liveTask.raw_status === 'running' ? (liveTask.progress_label || '') : (liveTask.summary || ''))
    : (part.progress_label || part.summary || '');

  return <div className={`ask-inline-task is-${meta.tone}`}>
    <button
      type="button"
      className="ask-inline-task-link"
      onClick={() => onOpenTask(part.task_thread_id)}
    >
      <span className="ask-inline-task-ico" aria-hidden="true"><TaskStatusRing tone={meta.tone} /></span>
      <span className="ask-inline-task-title">{title}</span>
      <span className={`ask-inline-task-state is-${meta.tone}`}>{stateLabel}</span>
      <span className="ask-inline-task-go" aria-hidden="true">↗</span>
    </button>
    {sub && <p className="ask-inline-task-sub">{sub}</p>}
  </div>;
}

const RECEIPT_LABEL: Record<string, {label: string; tone: 'wait' | 'run' | 'done' | 'fail' | 'stop'}> = {
  done: {label: '待审阅', tone: 'done'},
  failed: {label: '未跑通', tone: 'fail'},
  stopped: {label: '已停止', tone: 'stop'},
  waiting_user: {label: '需要你确认', tone: 'wait'},
  stalled: {label: '暂停等待', tone: 'wait'},
};

export function TaskReceiptInline({
  part,
  onOpenTask,
}: {
  part: TaskReceiptPart;
  onOpenTask: (threadId: number) => void;
}) {
  const [previewItem, setPreviewItem] = useState<TaskDeliverable | null>(null);
  const meta = RECEIPT_LABEL[part.receipt_kind] ?? RECEIPT_LABEL.done;
  const delivs = Array.isArray(part.deliverables) ? part.deliverables : [];

  return <div className={`ask-inline-task is-receipt is-${meta.tone}`}>
    <button
      type="button"
      className="ask-inline-task-link"
      onClick={() => onOpenTask(part.task_thread_id)}
    >
      <span className="ask-inline-task-ico" aria-hidden="true"><TaskStatusRing tone={meta.tone} /></span>
      <span className="ask-inline-task-title">{part.title}</span>
      <span className={`ask-inline-task-state is-${meta.tone}`}>{meta.label}</span>
      <span className="ask-inline-task-go" aria-hidden="true">↗</span>
    </button>
    {part.summary && <p className="ask-inline-task-sub">{part.summary}</p>}
    {delivs.length > 0 && <div className="ask-tk-receipt-delivs">
      {delivs.map((d, idx) => {
        const key = d.artifact_uid || d.id || `${d.title}-${idx}`;
        const activeKey = previewItem?.artifact_uid || previewItem?.id || previewItem?.title;
        const selected = Boolean(previewItem && activeKey === (d.artifact_uid || d.id || d.title));
        return <button
          key={key}
          type="button"
          className={`ask-tk-deliv-pill${selected ? ' is-selected' : ''}`}
          onClick={() => setPreviewItem(selected ? null : d)}
        >
          <span className={`ask-tk-deliv-kind is-${d.kind || 'note'}`}>{deliverableKindLabel(d.kind)}</span>
          <span className="ask-tk-deliv-title">{d.title}</span>
        </button>;
      })}
    </div>}
    {previewItem && (
      <TaskDeliverablePreview
        threadId={part.task_thread_id}
        item={previewItem}
        generation={part.generation}
        onClose={() => setPreviewItem(null)}
      />
    )}
  </div>;
}

export function UnbackedPromiseNotice({part}: {part: UnbackedPromisePart}) {
  return <div className="ask-tk-promise" role="status">
    <span className="ask-tk-dot is-wait" aria-hidden="true" />
    <span>{part.message}</span>
  </div>;
}


// ---------- Grok Bot 左侧栏任务列表 + Claude Duet 右侧 Tasks & 成品专栏 ----------

export function TaskStatusRing({tone}: {tone: 'wait' | 'run' | 'done' | 'fail' | 'stop'}) {
  if (tone === 'done') {
    return <svg className="ask-duet-ring is-done" viewBox="0 0 18 18" aria-hidden="true">
      <circle cx="9" cy="9" r="7" fill="none" stroke="currentColor" strokeWidth="1.8" />
      <path d="M5.8 9.2l2.1 2.1 4.3-4.4" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>;
  }
  if (tone === 'wait') {
    return <svg className="ask-duet-ring is-wait" viewBox="0 0 18 18" aria-hidden="true">
      <circle cx="9" cy="9" r="7" fill="none" stroke="currentColor" strokeWidth="1.8" strokeOpacity="0.28" />
      <path d="M9 2 A7 7 0 0 1 16 9" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      <circle cx="9" cy="9" r="2.2" fill="currentColor" />
    </svg>;
  }
  if (tone === 'run') {
    return <svg className="ask-duet-ring is-run" viewBox="0 0 18 18" aria-hidden="true">
      <circle cx="9" cy="9" r="7" fill="none" stroke="currentColor" strokeWidth="1.8" strokeDasharray="3.2 2.8" strokeLinecap="round" />
    </svg>;
  }
  if (tone === 'fail') {
    return <svg className="ask-duet-ring is-fail" viewBox="0 0 18 18" aria-hidden="true">
      <circle cx="9" cy="9" r="7" fill="none" stroke="currentColor" strokeWidth="1.8" />
      <path d="M9 5.5v4.2M9 12.4h.01" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
    </svg>;
  }
  return <svg className="ask-duet-ring is-stop" viewBox="0 0 18 18" aria-hidden="true">
    <circle cx="9" cy="9" r="7" fill="none" stroke="currentColor" strokeWidth="1.6" strokeDasharray="2.4 2.4" />
  </svg>;
}

/** Grok Bot 风格左侧栏任务清单：彩色状态徽标 + 标题 + 一行实时进展，点击即切次对话 */
export function SidebarTasksSection({
  state,
  activeThreadId,
  onOpenTask,
  onPicked,
}: {
  state: ChatTasksState;
  activeThreadId: number | null;
  onOpenTask: (threadId: number) => void;
  onPicked?: () => void;
}) {
  if (!state.tasks.length) return null;
  const activeCount = state.counts.waiting_user + state.counts.running;
  const ordered = useMemo(() => {
    const wait = state.tasks.filter((t) => t.raw_status === 'waiting_user');
    const run = state.tasks.filter((t) => t.raw_status === 'running');
    const rest = state.tasks.filter((t) => t.raw_status !== 'waiting_user' && t.raw_status !== 'running');
    return [...wait, ...run, ...rest].slice(0, 10);
  }, [state.tasks]);

  return <section className="ask-group ask-sb-tasks" aria-label="任务频道">
    <div className="ask-sb-sec-head">
      <h2 className="ask-group-label">任务</h2>
      {activeCount > 0 && <span className="ask-sb-count">{activeCount}</span>}
    </div>
    {ordered.map((t) => {
      const isStopping = t.stopping || state.stoppingIds.has(t.thread_id);
      const effStatus = isStopping && t.raw_status === 'running' ? 'stopping' : t.status;
      const meta = taskStatusMeta(effStatus);
      const active = activeThreadId === t.thread_id;
      const preview = t.raw_status === 'running'
        ? (isStopping ? '正在安全停下…' : (t.progress_label || '正在推进中…'))
        : (t.summary || (t.deliverables_count ? `${meta.label} · ${t.deliverables_count} 份成品` : meta.label));
      return <button
        key={t.thread_id}
        type="button"
        className={`ask-sb-task${active ? ' is-active' : ''}`}
        aria-current={active ? 'true' : undefined}
        title={t.title}
        onClick={() => { onOpenTask(t.thread_id); onPicked?.(); }}
      >
        <span className={`ask-sb-task-ico is-${meta.tone}`} aria-hidden="true">
          <TaskStatusRing tone={meta.tone} />
        </span>
        <span className="ask-sb-task-body">
          <span className="ask-sb-task-title">{t.title}</span>
          <span className="ask-sb-task-sub">{preview}</span>
        </span>
      </button>;
    })}
  </section>;
}

/** Claude Duet 风格右侧 Tasks & 成品专栏（含快速派单、状态圆环列表、内嵌成品缩略卡与栏内预览） */
export function DuetTasksRail({
  state,
  eventMode,
  activeThreadId,
  onOpenTask,
  onQuickSpawn,
  readOnly = false,
}: {
  state: ChatTasksState;
  eventMode: EventModeState;
  activeThreadId: number | null;
  onOpenTask: (threadId: number) => void;
  onQuickSpawn: (text: string) => void;
  readOnly?: boolean;
}) {
  const [filter, setFilter] = useState<'all' | 'active' | 'deliverables'>('all');
  const [draft, setDraft] = useState('');
  const [preview, setPreview] = useState<{threadId: number; generation?: number; item: TaskDeliverable} | null>(null);

  const waiting = useMemo(() => state.tasks.filter((t) => t.raw_status === 'waiting_user'), [state.tasks]);
  const running = useMemo(() => state.tasks.filter((t) => t.raw_status === 'running'), [state.tasks]);
  const finished = useMemo(() => state.tasks.filter((t) => t.raw_status !== 'waiting_user' && t.raw_status !== 'running'), [state.tasks]);
  const allDeliverables = useMemo(() => {
    const out: {threadId: number; taskTitle: string; generation?: number; item: TaskDeliverable}[] = [];
    for (const t of state.tasks) {
      for (const d of (t.deliverables || [])) {
        out.push({threadId: t.thread_id, taskTitle: t.title, generation: t.generation, item: d});
      }
    }
    return out;
  }, [state.tasks]);

  const evMeta = EVENT_MODE_META[eventMode.mode];

  const submitQuick = () => {
    const clean = draft.trim();
    if (!clean) return;
    setDraft('');
    onQuickSpawn(`帮我起一个独立任务：${clean}`);
  };

  if (preview) {
    return <div className="ask-duet-pane">
      <div className="ask-duet-preview-head">
        <button type="button" className="ask-grok-back-btn" onClick={() => setPreview(null)}>‹ 返回 Tasks</button>
        <button type="button" className="ask-grok-row-go" onClick={() => onOpenTask(preview.threadId)}>进任务 ›</button>
      </div>
      <TaskDeliverablePreview
        threadId={preview.threadId}
        generation={preview.generation}
        item={preview.item}
        onClose={() => setPreview(null)}
      />
    </div>;
  }

  const visibleTasks = filter === 'active'
    ? [...waiting, ...running]
    : [...waiting, ...running, ...finished];

  return <div className="ask-duet-pane">
    <div className="ask-duet-filters">
      <div className="ask-duet-tabs" role="tablist" aria-label="任务筛选">
        <button type="button" role="tab" aria-selected={filter === 'all'} className={`ask-duet-tab${filter === 'all' ? ' is-on' : ''}`} onClick={() => setFilter('all')}>全部</button>
        <button type="button" role="tab" aria-selected={filter === 'active'} className={`ask-duet-tab${filter === 'active' ? ' is-on' : ''}`} onClick={() => setFilter('active')}>
          进行中{waiting.length + running.length > 0 ? ` · ${waiting.length + running.length}` : ''}
        </button>
        <button type="button" role="tab" aria-selected={filter === 'deliverables'} className={`ask-duet-tab${filter === 'deliverables' ? ' is-on' : ''}`} onClick={() => setFilter('deliverables')}>
          成品{allDeliverables.length > 0 ? ` · ${allDeliverables.length}` : ''}
        </button>
      </div>
      {!readOnly && (
        <button
          type="button"
          className={`ask-grok-mode-link is-mode-${evMeta.tone}`}
          disabled={eventMode.saving}
          title={evMeta.hint}
          onClick={() => eventMode.cycle()}
        >
          <span className={`ask-grok-mode-dot is-${evMeta.tone}`} aria-hidden="true" />
          <span>{eventMode.saving ? '…' : evMeta.short}</span>
        </button>
      )}
    </div>

    {!readOnly && filter !== 'deliverables' && (
      <form className="ask-duet-add" onSubmit={(e) => { e.preventDefault(); submitQuick(); }}>
        <span className="ask-duet-add-plus" aria-hidden="true">+</span>
        <input
          type="text"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="添加一个任务，小夏立刻后台开跑…"
          aria-label="添加新任务"
        />
      </form>
    )}

    {filter === 'deliverables' ? (
      <div className="ask-duet-feed">
        {allDeliverables.length ? allDeliverables.map(({threadId, taskTitle, generation, item}, idx) => (
          <button
            key={item.id || `${threadId}-${idx}`}
            type="button"
            className="ask-duet-doc-card is-standalone"
            onClick={() => setPreview({threadId, generation, item})}
          >
            <span className="ask-duet-doc-title">{item.title}</span>
            <span className="ask-duet-doc-meta">
              <span className={`ask-duet-doc-kind is-${item.kind || 'note'}`}>{deliverableKindLabel(item.kind)}</span>
              <span>· {taskTitle}</span>
            </span>
          </button>
        )) : <p className="ask-duet-empty">还没有交付成品，派一个任务后成品会自动汇总到这里。</p>}
      </div>
    ) : (
      <div className="ask-duet-feed">
        {visibleTasks.length ? visibleTasks.map((t) => {
          const isStopping = t.stopping || state.stoppingIds.has(t.thread_id);
          const effStatus = isStopping && t.raw_status === 'running' ? 'stopping' : t.status;
          const meta = taskStatusMeta(effStatus);
          const isCurrent = activeThreadId === t.thread_id;
          const delivs = (t.deliverables || []).slice(0, 2);
          const statusLine = t.raw_status === 'running'
            ? (isStopping ? '正在安全停下…' : (t.progress_label || '正在后台推进中…'))
            : t.raw_status === 'waiting_user'
              ? `等待确认 · ${t.summary || '成品已预备好'}`
              : `${meta.label} · ${t.summary || t.specialist_label}`;

          return <article key={t.thread_id} className={`ask-duet-item${isCurrent ? ' is-current' : ''}`}>
            <div className="ask-duet-item-row">
              <button type="button" className="ask-duet-item-btn" onClick={() => onOpenTask(t.thread_id)}>
                <span className="ask-duet-item-ico"><TaskStatusRing tone={meta.tone} /></span>
                <span className="ask-duet-item-copy">
                  <span className="ask-duet-item-head">
                    <span className="ask-duet-item-title">{t.title}</span>
                    {t.plan_progress?.badge && <span className="ask-duet-item-age">{t.plan_progress.badge}</span>}
                  </span>
                  <span className={`ask-duet-item-sub is-${meta.tone}`}>
                    {t.task_source === 'event' ? '自动预备 · ' : ''}{statusLine}
                  </span>
                </span>
              </button>
              {t.stoppable && (
                <button
                  type="button"
                  className="ask-duet-stop"
                  disabled={isStopping}
                  onClick={() => { void state.stopTask(t.thread_id, t.active_message_id); }}
                >
                  {isStopping ? '停…' : '停止'}
                </button>
              )}
            </div>
            {delivs.length > 0 && (
              <div className="ask-duet-tree">
                {delivs.map((d, idx) => (
                  <button
                    key={d.id || `${t.thread_id}-${idx}`}
                    type="button"
                    className="ask-duet-doc-card"
                    onClick={() => setPreview({threadId: t.thread_id, generation: t.generation, item: d})}
                  >
                    <span className="ask-duet-doc-title">{d.title}</span>
                    <span className={`ask-duet-doc-kind is-${d.kind || 'note'}`}>{deliverableKindLabel(d.kind)}</span>
                  </button>
                ))}
              </div>
            )}
          </article>;
        }) : (
          <div className="ask-duet-empty-box">
            <p className="ask-duet-empty">当前没有运行中的任务。</p>
            {!readOnly && (
              <div className="ask-duet-suggests">
                <button type="button" className="ask-duet-suggest" onClick={() => onQuickSpawn('帮我起一个独立任务：查一下最近 3 天需要我回复的重要邮件，整理成优先级表格，并为最紧急的那封起草一版回复草稿供我审阅（绝不发送）。')}>
                  <span>↗ 整理近 3 天重要邮件并起草回复</span>
                </button>
                <button type="button" className="ask-duet-suggest" onClick={() => onQuickSpawn('帮我起一个独立任务：结合我这周的日程、账目和近期记录，梳理一份本周重点复盘简报和下周准备清单。')}>
                  <span>↗ 梳理本周日程与重点复盘简报</span>
                </button>
              </div>
            )}
          </div>
        )}
      </div>
    )}
  </div>;
}
