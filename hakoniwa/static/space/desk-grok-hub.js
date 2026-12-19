// 箱庭 2.0 · 台面无边界主动脉搏区（desk-grok-hub.js）
// 严格遵循 Principal UI/UX 规范：
// 1. 绝不画黑底大盒子、绝不占右半画幅（锁定 grid-area: grok，max-width: 28rem）、绝不重复顶栏导航按钮；
// 2. 与原版台面左栏「字直接浮在画上」完全同源：仅在有活跃/待拍板任务或近期成品时以无框极简细行呈现；
// 3. 彻底移除台面常驻底栏，底部 0px 遮挡，永不与画作或 macOS 指挥岛冲突。

import { api, el, toast } from '../lib.js';

const MODE_META = {
  off: { short: '预备已关', label: '自动预备：暂停', tone: 'off', next: 'prepare', hint: '点击开启事件自动预备（只读起草，绝不外发）' },
  observe: { short: '观察模式', label: '自动预备：观察中', tone: 'obs', next: 'prepare', hint: '仅记录命中事件，点击开启自动起草预备' },
  prepare: { short: '自动预备', label: '自动预备：已开启', tone: 'prep', next: 'observe', hint: '重要邮件/事件来时自动只读预备草稿，点击切到观察模式' },
};

function kindLabel(kind) {
  switch (String(kind || '').toLowerCase()) {
    case 'table': return '表格';
    case 'diff': return 'DIFF';
    case 'report': return '报告';
    case 'email_draft': return '草稿';
    case 'file': return '文件';
    case 'markdown': return '文档';
    default: return '成品';
  }
}

export function createDeskGrokHub({
  onOpenTaskThread,
  onVisibilityChange = null,
  isViewer = false,
} = {}) {
  let disposed = false;
  let tasks = [];
  let counts = { waiting_user: 0, running: 0, done: 0, total_active: 0 };
  let eventMode = 'off';
  let policyVersion = 1;
  let savingMode = false;
  let stoppingIds = new Set();
  let pollTimer = 0;
  let lastVisible = false;

  const hubRoot = el('section', { class: 'sp-grok-hub', 'aria-label': '小夏正在推进的事', hidden: true });

  function computeVisible() {
    if (isViewer) return false;
    const active = tasks.some((t) => t.raw_status === 'waiting_user' || t.raw_status === 'running');
    if (active) return true;
    return tasks.some((t) => Array.isArray(t.deliverables) && t.deliverables.length > 0);
  }

  function notifyVisibility() {
    const next = computeVisible();
    hubRoot.hidden = !next;
    if (next !== lastVisible) {
      lastVisible = next;
      onVisibilityChange?.(next);
    }
  }

  async function loadTasks() {
    if (disposed || isViewer) return;
    try {
      const res = await api('/api/chat/tasks');
      if (disposed) return;
      tasks = Array.isArray(res?.tasks) ? res.tasks : [];
      counts = res?.counts || counts;
      renderHub();
      notifyVisibility();
      schedulePoll();
    } catch { /* 静默保留上次快照 */ }
  }

  async function loadPolicy() {
    if (disposed || isViewer) return;
    try {
      const res = await api('/api/proactivity/policy');
      if (disposed) return;
      const p = res?.policy || res || {};
      if (p.event_tasks_mode && MODE_META[p.event_tasks_mode]) eventMode = p.event_tasks_mode;
      if (typeof p.version === 'number' && p.version > 0) policyVersion = p.version;
      renderHub();
    } catch { /* ignore */ }
  }

  function schedulePoll() {
    if (pollTimer) { clearInterval(pollTimer); pollTimer = 0; }
    const active = (counts.total_active || 0) > 0 || stoppingIds.size > 0;
    if (!disposed && !isViewer && active) {
      pollTimer = setInterval(() => {
        if (document.visibilityState !== 'hidden') void loadTasks();
      }, 7000);
    }
  }

  async function toggleEventMode() {
    if (disposed || isViewer || savingMode) return;
    const cur = MODE_META[eventMode] || MODE_META.off;
    const next = cur.next;
    savingMode = true;
    renderHub();
    try {
      const resp = await fetch('/api/proactivity/policy', {
        method: 'PUT',
        headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
        body: JSON.stringify({ event_tasks_mode: next, expected_version: policyVersion }),
      });
      const data = await resp.json().catch(() => ({}));
      if (resp.ok && data?.ok !== false) {
        const p = data?.policy || data || {};
        eventMode = p.event_tasks_mode || next;
        if (typeof p.version === 'number') policyVersion = p.version;
        toast((MODE_META[eventMode] || MODE_META.off).label);
        window.dispatchEvent(new CustomEvent('hk-proactivity-changed'));
      } else if (resp.status === 409) {
        await loadPolicy();
        toast('配置已同步最新状态');
      } else {
        toast(data?.error || '切换自动预备模式失败', 'error');
      }
    } catch {
      toast('网络异常，切换未送达', 'error');
    } finally {
      savingMode = false;
      if (!disposed) renderHub();
    }
  }

  async function stopTask(task) {
    if (!task?.thread_id || stoppingIds.has(task.thread_id)) return;
    stoppingIds.add(task.thread_id);
    renderHub();
    try {
      const payload = typeof task.active_message_id === 'number' && task.active_message_id > 0
        ? { message_id: task.active_message_id }
        : {};
      const resp = await fetch(`/api/chat/tasks/${task.thread_id}/stop`, {
        method: 'POST',
        headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await resp.json().catch(() => ({}));
      if (resp.status === 200) toast('任务已停止');
      else if (resp.status === 202) toast(data?.detail || '已发出停止指令，正在收尾…');
      else toast(data?.detail || data?.error || '未能停止该任务', 'error');
    } catch {
      toast('停止请求发送失败', 'error');
    } finally {
      stoppingIds.delete(task.thread_id);
      if (!disposed) void loadTasks();
    }
  }

  function renderHub() {
    const waiting = tasks.filter((t) => t.raw_status === 'waiting_user');
    const running = tasks.filter((t) => t.raw_status === 'running');
    const activeItems = [...waiting, ...running].slice(0, 3);

    const recentDelivs = [];
    for (const t of tasks) {
      for (const d of (t.deliverables || [])) {
        recentDelivs.push({ threadId: t.thread_id, item: d });
        if (recentDelivs.length >= 3) break;
      }
      if (recentDelivs.length >= 3) break;
    }

    if (!activeItems.length && !recentDelivs.length) {
      hubRoot.hidden = true;
      hubRoot.replaceChildren();
      return;
    }
    hubRoot.hidden = false;

    const modeMeta = MODE_META[eventMode] || MODE_META.off;
    const statusParts = [];
    if (waiting.length) statusParts.push(`${waiting.length} 件待拍板`);
    if (running.length) statusParts.push(`${running.length} 件正在推进`);
    if (!statusParts.length) statusParts.push(`刚交回 ${recentDelivs.length} 份成品`);
    const statusTone = waiting.length ? 'wait' : running.length ? 'run' : 'idle';

    const eyebrow = el('div', { class: 'sp-grok-head' },
      el('div', { class: 'sp-grok-title-group' },
        el('span', { class: `sp-grok-pulse is-${statusTone}`, 'aria-hidden': 'true' }),
        el('span', { class: 'sp-grok-eyebrow' }, `小夏后台 · ${statusParts.join(' · ')}`),
      ),
      !isViewer ? el('button', {
        type: 'button',
        class: `sp-grok-mode-link is-${modeMeta.tone}`,
        disabled: savingMode,
        title: modeMeta.hint,
        onclick: () => { void toggleEventMode(); },
      },
        el('span', { class: `sp-grok-mode-dot is-${modeMeta.tone}`, 'aria-hidden': 'true' }),
        el('span', {}, savingMode ? '切换中…' : modeMeta.short),
      ) : null,
    );

    const listNode = activeItems.length ? el('div', { class: 'sp-grok-list' },
      ...activeItems.map((t) => {
        const isWait = t.raw_status === 'waiting_user';
        const isStopping = Boolean(t.stopping) || stoppingIds.has(t.thread_id);
        const tone = isWait ? 'wait' : 'run';
        const metaBits = [
          t.specialist_label || '',
          t.task_source === 'event' ? '自动预备' : '',
          t.plan_progress?.badge || '',
          isWait
            ? (t.summary || '预备成品已就绪')
            : (isStopping ? '正在安全停下…' : (t.progress_label || '正在专道推进')),
        ].filter(Boolean);

        return el('div', { class: `sp-grok-row is-${tone}` },
          el('button', {
            type: 'button',
            class: 'sp-grok-row-main',
            onclick: () => onOpenTaskThread?.(t.thread_id),
          },
            el('div', { class: 'sp-grok-row-title-line' },
              el('span', { class: `sp-grok-dot is-${tone}`, 'aria-hidden': 'true' }),
              el('span', { class: 'sp-grok-row-title' }, t.title || '进行中任务'),
            ),
            el('p', { class: 'sp-grok-row-meta' }, metaBits.join(' · ')),
          ),
          t.stoppable
            ? el('button', {
                type: 'button',
                class: 'sp-grok-stop',
                disabled: isStopping,
                onclick: (ev) => { ev.stopPropagation(); void stopTask(t); },
              }, isStopping ? '停…' : '停止')
            : el('button', {
                type: 'button',
                class: 'sp-grok-go',
                onclick: () => onOpenTaskThread?.(t.thread_id),
              }, isWait ? '去拍板 ›' : '查看 ›'),
        );
      }),
    ) : null;

    const delivNode = recentDelivs.length ? el('div', { class: 'sp-grok-delivs' },
      el('span', { class: 'sp-grok-delivs-label' }, '近期成品'),
      ...recentDelivs.map(({ threadId, item }) => el('button', {
        type: 'button',
        class: 'sp-grok-deliv-link',
        onclick: () => onOpenTaskThread?.(threadId),
      },
        el('span', { class: 'sp-grok-deliv-kind' }, kindLabel(item.kind)),
        el('span', { class: 'sp-grok-deliv-name' }, item.title || item.label || '查看成品'),
      )),
    ) : null;

    hubRoot.replaceChildren(...[eyebrow, listNode, delivNode].filter(Boolean));
  }

  const onTasksEvent = (ev) => {
    const d = ev?.detail;
    if (!d || d.event === 'tasks_changed' || d.type === 'tasks_changed') {
      void loadTasks();
    }
  };
  const onPolicyEvent = () => { void loadPolicy(); };

  window.addEventListener('hk-space-event', onTasksEvent);
  window.addEventListener('hk-tasks-changed', onTasksEvent);
  window.addEventListener('hk-proactivity-changed', onPolicyEvent);

  void loadTasks();
  void loadPolicy();

  return {
    hubRoot,
    hasVisibleContent: computeVisible,
    refresh() {
      void loadTasks();
      void loadPolicy();
    },
    dispose() {
      disposed = true;
      if (pollTimer) { clearInterval(pollTimer); pollTimer = 0; }
      window.removeEventListener('hk-space-event', onTasksEvent);
      window.removeEventListener('hk-tasks-changed', onTasksEvent);
      window.removeEventListener('hk-proactivity-changed', onPolicyEvent);
    },
  };
}
