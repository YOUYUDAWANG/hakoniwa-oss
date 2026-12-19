// 箱庭 · 工坊（Mac Studio Kettu 原生三栏工作台 + 看板与轻量会话快览）
// 严守后端规范第 1 条与设计系统：
// - 状态、采样时间与可达性全照 /api/t3/overview 如实展示，连不上就写连不上，绝不回落成假空列表；
// - 默认进入原生三栏工坊（desk），可随时切换至看板/会话快览（cards），从项目页与交付抽屉直达对应会话。

import { api, el, post, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { isFixtureMode } from './space-api.js';
import { openWorkshopArtifacts } from './workshop-artifacts.js';
import { createWorkshopBoard } from './workshop-board.js';
import { createWorkshopDesk } from './workshop-desk.js';

const DEFAULT_PROJECTS = ['箱庭', '年轮', '抽卡工坊', '日谷自拼盒'];
const VIEW_MODE_KEY = 'hk.t3.view-mode';
const VALID_VIEW_MODES = new Set(['cards', 'desk']);
const START_DRAFT_CHANGED = 't3:start-draft-changed';
let pendingStartDraft = null;

function readSavedViewMode() {
  try {
    const raw = localStorage.getItem(VIEW_MODE_KEY);
    if (raw === 'embed') {
      localStorage.setItem(VIEW_MODE_KEY, 'desk');
      return 'desk';
    }
    return VALID_VIEW_MODES.has(raw) ? raw : '';
  } catch {
    return '';
  }
}

function saveViewMode(nextMode) {
  if (!VALID_VIEW_MODES.has(nextMode)) return;
  try {
    localStorage.setItem(VIEW_MODE_KEY, nextMode);
  } catch { /* ignore */ }
}

const RUNNING_STATUSES = new Set(['running', 'preparing', 'starting', 'queued']);
const STATUS_META = {
  preparing: { label: '准备中', tone: 'is-live' },
  running: { label: '进行中', tone: 'is-live' },
  starting: { label: '启动中', tone: 'is-live' },
  queued: { label: '排队中', tone: 'is-live' },
  waiting: { label: '等答复', tone: 'is-warn' },
  failed: { label: '出错了', tone: 'is-danger' },
  interrupted: { label: '已中断', tone: 'is-muted' },
  cancelled: { label: '已取消', tone: 'is-muted' },
  completed: { label: '刚跑完', tone: 'is-done' },
  idle: { label: '待命', tone: 'is-muted' },
};

export function openInT3Workspace({ threadId = '', envId = '', project = '', mode = '' } = {}) {
  window.dispatchEvent(new CustomEvent('hakoniwa:open-t3', {
    detail: {
      threadId: String(threadId || '').trim(),
      envId: String(envId || '').trim(),
      project: String(project || '').trim(),
      mode,
    },
  }));
}

/**
 * 后台温和关注守望：当任意未归档 T3 会话「新进入」waiting（等用户答复）或 failed（报错）时，
 * 在其他页面弹一条不打断当前操作的轻浮条（首轮只记基线，绝不翻旧账刷屏）。
 */
export function startT3AttentionWatch({ getPosture, onAttention, onWaitingCount } = {}) {
  if (isFixtureMode()) return { dispose() {} };
  const seen = new Map();
  let primed = false;
  let stopped = false;
  let pushTimer = null;

  async function checkOnce() {
    if (stopped || document.visibilityState === 'hidden') return;
    const ov = await fetchT3Overview();
    if (stopped || !ov?.reachable || !Array.isArray(ov.threads)) return;
    const waitingCount = ov.threads.filter((t) => t?.thread_id && !t.settled && !t.archived && t.status === 'waiting').length;
    onWaitingCount?.(waitingCount);
    if (!primed) {
      for (const t of ov.threads) {
        if (t?.thread_id) seen.set(t.thread_id, `${t.status || ''}:${t.updated_at || ''}`);
      }
      primed = true;
      return;
    }
    let notified = false;
    for (const t of ov.threads) {
      if (!t?.thread_id || t.settled) continue;
      const key = `${t.status || ''}:${t.updated_at || ''}`;
      const prev = seen.get(t.thread_id) || '';
      const prevStatus = prev.split(':', 1)[0];
      seen.set(t.thread_id, key);
      if (!notified && (t.status === 'waiting' || t.status === 'failed') && prev !== key && prevStatus !== t.status) {
        notified = true;
        if (typeof getPosture !== 'function' || getPosture() !== 'workshop') {
          onAttention?.(t);
        }
      }
    }
  }

  const onResChanged = (ev) => {
    const d = ev?.detail;
    const coll = String(d?.collection || '');
    if (coll && coll !== 'workshop' && d?.reason !== 'space_resync') return;
    clearTimeout(pushTimer);
    pushTimer = setTimeout(() => { void checkOnce(); }, 300);
  };
  if (typeof window !== 'undefined' && window.addEventListener) {
    window.addEventListener('hakoniwa:resource-changed', onResChanged);
  }
  const initTimer = setTimeout(() => { void checkOnce(); }, 1200);
  initTimer?.unref?.();
  const loopTimer = setInterval(() => { void checkOnce(); }, 45000);
  loopTimer?.unref?.();
  return {
    dispose() {
      stopped = true;
      clearTimeout(initTimer);
      clearTimeout(pushTimer);
      clearInterval(loopTimer);
      if (typeof window !== 'undefined' && window.removeEventListener) {
        window.removeEventListener('hakoniwa:resource-changed', onResChanged);
      }
    },
  };
}

function relTimeLabel(isoStr) {
  if (!isoStr) return '';
  const ts = Date.parse(isoStr);
  if (!Number.isFinite(ts)) return '';
  const diffSec = Math.max(0, Math.round((Date.now() - ts) / 1000));
  if (diffSec < 45) return '刚刚';
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)} 分钟前`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)} 小时前`;
  return `${Math.floor(diffSec / 86400)} 天前`;
}

function statusMeta(thread) {
  const raw = String(thread?.status || 'idle').toLowerCase();
  if (thread?.settled && !RUNNING_STATUSES.has(raw) && raw !== 'waiting') {
    return { label: '已收尾', tone: 'is-muted' };
  }
  return STATUS_META[raw] || { label: '待命', tone: 'is-muted' };
}

function fixtureOverview() {
  return {
    ok: true,
    configured: false,
    reachable: false,
    sampled_at: new Date().toISOString(),
    detail: '演示环境未连接实时工作台',
    environment: null,
    pool: null,
    projects: [],
    threads: [],
  };
}

export async function fetchT3Overview() {
  if (isFixtureMode()) return fixtureOverview();
  try {
    return await api('/api/t3/overview');
  } catch (err) {
    return {
      ok: false,
      configured: true,
      reachable: false,
      sampled_at: '',
      detail: err?.message || '工作台状态暂时读不到',
      environment: null,
      pool: null,
      projects: [],
      threads: [],
    };
  }
}

/**
 * 轻量会话卡片与中途插话面板（供「项目」页与「工坊 · 会话快览」共用）。
 */
export function createT3CardsSection({
  projectFilter = '',
  maxVisible = 6,
  quietWhenIdle = false,
  compact = false,
  onOpenEmbed = null,
  onOpenDesk = null,
  onRefresh = null,
  onFocusChange = null,
  leading = null,
} = {}) {
  const root = el('section', { class: `sp-glass-card sp-t3-card-section${compact ? ' is-compact' : ''}`, 'aria-label': '近期会话' });
  const moreBody = el('div', { class: 'sp-t3-more-body' });
  const moreTools = el('details', {}, el('summary', {}, '更多'), moreBody);
  if (quietWhenIdle) root.hidden = true;
  let snap = null;
  let loading = false;
  let showAll = false;
  let composeOpen = false;
  let startDraft = null;
  let seenStartDraft = null;
  let preferredProject = String(projectFilter || '').trim();
  let envFilter = '';
  let settlingBatch = false;
  const drafts = new Map();
  const replies = new Map();
  let expandedKey = '';
  let expandedRoute = '';
  let expandedDetail = null;
  let expandedLoading = false;
  let previewRequest = 0;
  let lastFocusSig = '';

  function emitFocus(visible = [], envId = '') {
    const hit = expandedKey
      ? visible.find((t) => JSON.stringify([t.environment_id || envId, t.thread_id]) === expandedKey)
      : null;
    const focus = hit?.thread_id
      ? { threadId: String(hit.thread_id).trim(), envId: String(hit.environment_id || envId || '').trim() }
      : null;
    const sig = focus
      ? JSON.stringify([focus.envId, focus.threadId, hit.project || '', hit.title || '', hit.branch || '', hit.environment_label || ''])
      : '';
    if (sig !== lastFocusSig) {
      lastFocusSig = sig;
      onFocusChange?.(focus);
    }
  }

  const goEmbed = (opts) => {
    if (typeof onOpenEmbed === 'function') onOpenEmbed(opts);
    else openInT3Workspace(opts);
  };

  function syncStartDraft() {
    if (pendingStartDraft || seenStartDraft) paint();
  }

  function publishStartDraft(next) {
    pendingStartDraft = seenStartDraft = next;
    paint();
    for (const card of document.querySelectorAll('.sp-t3-card-section')) {
      if (card !== root) card.dispatchEvent(new Event(START_DRAFT_CHANGED));
    }
  }

  async function refresh() {
    if (onRefresh) return onRefresh();
    if (loading) return snap;
    loading = true;
    if (!snap) paint();
    snap = await fetchT3Overview();
    loading = false;
    paint();
    return snap;
  }

  async function toggleThreadPreview(tid, key, envId) {
    const selector = `[data-thread="${CSS.escape(tid)}"]`;
    const hadFocus = document.activeElement?.dataset.thread === tid;
    if (expandedKey === key) {
      previewRequest++;
      expandedKey = '';
      expandedDetail = null;
      paint();
      if (hadFocus) root.querySelector(selector)?.focus({ preventScroll: true });
      return;
    }
    expandedKey = key;
    expandedRoute = '';
    expandedDetail = null;
    expandedLoading = true;
    paint();
    if (hadFocus) root.querySelector(selector)?.focus({ preventScroll: true });
    await readPreview(tid, key, envId);
  }

  async function readPreview(tid, key, envId) {
    // 收起再展开仍是同一个 tid，更新戳也可能相同或为空；只有当前这次读取可以落屏。
    const request = ++previewRequest;
    const hadQuestion = expandedDetail?.pending_requests?.length || root.querySelector('.is-expanded .sp-t3-waiting-bar');
    try {
      const scope = envId ? `?env=${encodeURIComponent(envId)}` : '';
      const detail = await api(`/api/t3/threads/${encodeURIComponent(tid)}${scope}`);
      if (request === previewRequest && expandedKey === key) expandedDetail = detail;
    } catch (err) {
      if (request === previewRequest && expandedKey === key) expandedDetail = { error: err?.message || '没读到这段会话的消息' };
    } finally {
      if (request === previewRequest && expandedKey === key) {
        expandedLoading = false;
        // 详情可能比概览先看到换题或问题关闭；只有这一张展开卡可使用它。
        if (hadQuestion || expandedDetail?.pending_requests?.length || expandedDetail?.meta?.status === 'waiting') {
          paint();
          return;
        }
        // 预览内容到了只换正文，避免用户已经开始输入时失焦或丢字。
        const card = root.querySelector('.sp-t3-thread-card.is-expanded');
        const pane = card?.querySelector('.sp-t3-thread-expand');
        pane?.firstElementChild?.replaceWith(renderExpandedMessages());
      }
    }
  }

  function renderPoolStrip(pool) {
    const provs = Array.isArray(pool?.providers) ? pool.providers : [];
    if (!provs.length) return null;
    return el('div', { class: 'sp-t3-pool-strip', 'aria-label': '账号顺位池' },
      ...provs.map((p) => {
        const cooling = p.state === 'cooling';
        const tip = cooling
          ? `${p.label}：冷却中（剩 ${p.cooldown_remaining || '片刻'}）${p.last_error ? ` · ${p.last_error}` : ''}`
          : `${p.label}：就绪 · 今日完成 ${p.today_ok || 0} 次`;
        return el('span', {
          class: `sp-t3-pool-pill${cooling ? ' is-cooling' : ' is-ready'}`,
          title: tip,
        },
          el('span', { class: 'sp-t3-pool-dot', 'aria-hidden': 'true' }),
          el('span', {}, p.label || p.provider),
          cooling && p.cooldown_remaining ? el('small', { class: 'num' }, p.cooldown_remaining) : null,
        );
      }),
    );
  }

  function renderComposer() {
    if (!composeOpen) return null;
    const knownProjects = (() => {
      const names = new Set(DEFAULT_PROJECTS);
      if (preferredProject) names.add(preferredProject);
      for (const p of (snap?.projects || [])) {
        if (p?.project) names.add(p.project);
      }
      return [...names];
    })();
    const draft = pendingStartDraft ?? (startDraft ??= {
      project: preferredProject || projectFilter || knownProjects[0] || '箱庭',
      environment_id: envFilter || '',
      worktree: true,
      prompt: '',
      attempt: null,
      submitting: false,
      uncertain: false,
    });
    if (!knownProjects.includes(draft.project)) knownProjects.push(draft.project);

    const envOptions = [];
    if (snap?.environment?.id) {
      envOptions.push({ id: '', label: `${snap.environment.label || 'WSL'}（默认顺位池）` });
    }
    for (const p of (snap?.peers || [])) {
      if (p?.connected && p?.environment_id) {
        envOptions.push({ id: p.environment_id, label: p.label || p.environment_id });
      }
    }

    const selectedEnv = draft.attempt?.payload.environment_id ?? draft.environment_id;
    if (draft.attempt) {
      envOptions.splice(0, envOptions.length, { id: selectedEnv, label: draft.attempt.deviceLabel });
    }

    const projSelect = el('select', { class: 'sp-edit-input sp-t3-proj-select', 'aria-label': '选择项目' },
      ...knownProjects.map((name) => {
        const opt = el('option', { value: name }, name);
        if (name === draft.project) opt.selected = true;
        return opt;
      }),
    );
    projSelect.addEventListener('change', () => { draft.project = projSelect.value; });

    const envSelect = (envOptions.length > 1 || draft.attempt)
      ? el('select', { class: 'sp-edit-input sp-t3-proj-select', 'aria-label': '选择设备' },
          ...envOptions.map((ev) => {
            const opt = el('option', { value: ev.id }, ev.label);
            if (ev.id === selectedEnv) opt.selected = true;
            return opt;
          }),
        )
      : null;
    envSelect?.addEventListener('change', () => { draft.environment_id = envSelect.value; });

    const wtCheck = el('input', { type: 'checkbox' });
    wtCheck.checked = draft.worktree;
    wtCheck.addEventListener('change', () => { draft.worktree = wtCheck.checked; });

    const promptInput = el('textarea', {
      class: 'sp-edit-input sp-t3-compose-input',
      rows: '2',
      placeholder: '直接写想让 T3 推进或排查的事…',
      'aria-label': '新会话任务说明',
    });

    promptInput.value = draft.prompt;
    promptInput.addEventListener('input', () => { draft.prompt = promptInput.value; });

    const submitStart = async (jumpAfter) => {
      if (draft.submitting || (pendingStartDraft ?? startDraft) !== draft) return;
      const prompt = draft.prompt.trim();
      if (!prompt) { promptInput.focus(); return; }
      if (!draft.attempt) {
        const environment_id = draft.environment_id || snap?.environment?.id || envOptions[0]?.id;
        if (!environment_id) {
          toast('暂时没读到目标设备，请刷新列表后再试', 'error');
          return;
        }
        draft.attempt = {
          payload: { project: draft.project, environment_id, prompt, worktree: draft.worktree,
            initial_message_id: crypto.randomUUID() },
          deviceLabel: envOptions.find((ev) => ev.id === draft.environment_id)?.label || environment_id,
        };
      }
      const {payload} = draft.attempt;
      draft.submitting = true;
      startDraft = null;
      publishStartDraft(draft);
      let res;
      try {
        res = await post('/api/t3/threads/start', payload);
        if (!res?.thread_id) throw new Error('开单回执缺少会话编号');
      } catch (err) {
        const rejected = err?.accepted === false && !err?.uncertain && !err?.conflict;
        draft.submitting = false;
        draft.uncertain = !rejected;
        if (rejected) {
          draft.attempt = null;
          startDraft = draft;
        }
        toast(err?.message || '没能启动新会话，请核对后再试', 'error');
        publishStartDraft(rejected ? null : draft);
        return;
      }
      composeOpen = false;
      publishStartDraft(null);
      toast(`已在「${res.project || payload.project}」启动 T3 会话`);
      void refresh();
      if (jumpAfter) {
        goEmbed({ threadId: res.thread_id, envId: res.environment_id || payload.environment_id, project: payload.project });
      }
    };

    const bgBtn = draft.uncertain ? null : el('button', {
      type: 'button',
      class: 'sp-btn sp-btn-secondary sp-btn-sm',
      disabled: draft.submitting ? 'disabled' : null,
      onclick: () => submitStart(false),
    }, '后台开跑');
    const openBtn = el('button', {
      type: 'button',
      class: 'sp-btn sp-btn-primary sp-btn-sm',
      disabled: draft.submitting ? 'disabled' : null,
      onclick: () => submitStart(true),
    }, draft.uncertain ? '在原设备重试' : '开跑并进工坊');
    const cancelBtn = el('button', {
      type: 'button',
      class: 'sp-ghost-link',
      onclick: () => {
        composeOpen = false;
        startDraft = null;
        if (draft === pendingStartDraft) publishStartDraft(null);
        else paint();
      },
    }, draft.uncertain ? '重置草稿' : '收起');
    const locked = draft.submitting || draft.uncertain;
    for (const control of [projSelect, envSelect, wtCheck, promptInput]) {
      if (control) control.disabled = locked;
    }
    cancelBtn.disabled = draft.submitting;

    return el('div', { class: 'sp-t3-composer' },
      el('div', { class: 'sp-t3-composer-top' },
        projSelect,
        envSelect,
        el('label', { class: 'sp-t3-wt-toggle' }, wtCheck, el('span', {}, '独立分支副本')),
      ),
      promptInput,
      draft.uncertain ? el('p', { class: 'sp-card-caption', role: 'status' },
        `开单结果待确认，可在原设备重试，或刷新列表核对。编号 ${draft.attempt.payload.initial_message_id}`) : null,
      el('div', { class: 'sp-t3-composer-actions' }, cancelBtn,
        draft.uncertain ? el('button', {
          type: 'button', class: 'sp-ghost-link', onclick: () => refresh(),
        }, '刷新列表') : null,
        bgBtn, openBtn,
      ),
    );
  }

  async function refreshQuestion(apiTid, key, envId) {
    const before = previewRequest;
    await refresh();
    // 概览仍可能是上一轮，不能只等列表里的状态变化。
    if (expandedKey === key && previewRequest === before) await readPreview(apiTid, key, envId);
  }

  const replyKey = (key, req) => JSON.stringify([key, req?.request_id, req?.request_version]);

  function renderPendingBar(req, apiTid, key, envId, isExpanded, enter) {
    if (!req) return null;
    const { request_id, request_version, is_approval } = req;
    const questions = Array.isArray(req.questions) ? req.questions : [];
    const q = questions[0];
    const prompt = [req.prompt || req.title, ...questions.map(item => item.question), is_approval && req.detail].filter(Boolean);
    const bar = el('div', { class: 'sp-t3-waiting-bar' },
      el('p', { class: 'sp-t3-waiting-prompt' }, [...new Set(prompt)].join(' · ') || '这条会话正等你答复'));
    // 只从本题的完整选项取答复值。旧概览的 options 可能只是节选，不能把显示文字当作原值。
    const items = Array.isArray(q?.option_items) ? q.option_items : [];
    const captions = items.map(item => [item?.label, item?.description].filter(Boolean).join(' · '));
    const ambiguous = new Set(captions.map(s => s.trim().replace(/\s+/g, ' '))).size !== items.length
      || items.some(item => !item?.label || typeof item.value !== 'string' || item.preview)
      || new Set(items.map(item => item.value)).size !== items.length
      || (!items.length && (q?.options?.length || req.options?.length || req.option_items?.length));
    // 同名且说明相同、含预览、多题、多选：快览无法准确选择，直接打开原设备上的完整题目。
    if (!prompt.length || !envId || !request_id || !request_version || typeof is_approval !== 'boolean' ||
        (!is_approval && (questions.length !== 1 || !q?.id || !q.question || q.multi_select || q.requires_full_form || ambiguous))) {
      bar.append(isExpanded && !is_approval && request_version && envId
        ? el('button', { type: 'button', class: 'sp-chip-btn', onclick: enter }, '进工坊查看完整题目')
        : el('span', { class: 'sp-muted-note' }, isExpanded ? '请进工坊核对并答复' : '展开查看'));
      return bar;
    }
    const id = replyKey(key, req);
    if (!replies.has(id)) replies.set(id, { key, prompt: q?.question || req.prompt, version: 0 });
    const reply = replies.get(id);
    const sendDecision = async (payload, okMsg, text = '') => {
      if (!bar.isConnected || reply.busy) return;
      const version = reply.version;
      reply.busy = true;
      reply.sync();
      try {
        await post(`/api/t3/threads/${encodeURIComponent(apiTid)}/respond`, {
          environment_id: envId, request_id, request_version, ...payload,
        });
        if (text && version === reply.version) reply.input.value = '';
        if (reply.failed === text) reply.failed = '';
        toast(okMsg);
      } catch (err) {
        if (text && reply.input.value.trim() !== text) reply.failed = text;
        toast(err?.message || '回复没送过去，请先查看会话回执', 'error');
        if (err?.status === 409) await refreshQuestion(apiTid, key, envId);
        reply.busy = false;
        paint();
        return;
      }
      await refreshQuestion(apiTid, key, envId);
    };
    const actBtns = [];
    const option = (label, payload, okMsg) => actBtns.push(el('button', {
      type: 'button', class: 'sp-chip-btn', onclick: () => sendDecision(payload, okMsg),
    }, label));
    if (is_approval) {
      option('批准继续', { decision: 'accept' }, '已批准继续');
      option('拒绝', { decision: 'decline' }, '已拒绝此操作');
    } else {
      items.forEach((item, i) => {
        const caption = captions[i];
        option(caption, { answers: { [q.id]: item.value } },
          caption.length <= 32 ? `已回复「${caption}」` : '已答复');
      });
    }
    if (actBtns.length) bar.append(el('div', { class: 'sp-t3-waiting-acts' }, ...actBtns));
    if (!is_approval && isExpanded && q.allow_custom_answer !== false) {
      // 答复和补充是两份独立草稿。旧回答不随同一轮换题迁移，也不带入另一台设备。
      const input = reply.input ??= el('input', { class: 'sp-edit-input sp-t3-answer-input',
        type: 'text', 'aria-label': '回答：' + q.question, placeholder: '只回答上面的问题…' });
      input.oninput = () => reply.version++;
      const submit = el('button', { type: 'button', class: 'sp-btn sp-btn-primary sp-btn-sm', onclick: () => {
        const text = input.value.trim();
        if (!text) { input.focus(); return; }
        void sendDecision({ answers: { [q.id]: text } }, '已答复', text);
      } }, '答复');
      input.onkeydown = e => {
        if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); submit.click(); }
      };
      actBtns.push(submit);
      bar.append(el('div', { class: 'sp-t3-steer-row sp-t3-answer-row' }, input, submit));
    }
    reply.sync = () => { for (const b of actBtns) b.disabled = Boolean(reply.busy); };
    reply.sync();
    return bar;
  }

  function renderExpandedPane(thread, apiTid, runTarget, key, req) {
    const waiting = Boolean(req) || (thread.status === 'waiting' && !Array.isArray(expandedDetail?.pending_requests));
    const isRunning = RUNNING_STATUSES.has(String(thread.status || '').toLowerCase());
    const target = isRunning ? 'steer:' + runTarget.active_run_id : 'auto:' + (thread.latest_run_id || '');
    // 卡片会随采样重建。草稿只属于这台设备上的这条会话；同文重输也是一次新编辑。
    if (!drafts.has(key)) drafts.set(key, {
      input: el('input', { type: 'text', class: 'sp-edit-input sp-t3-steer-input', 'aria-label': '给这条会话发消息' }),
      notice: el('div', { role: 'status', hidden: true }),
      version: 0, sending: false, target: '',
    });
    const draft = drafts.get(key);
    const { input, notice } = draft;
    input.placeholder = waiting ? '另存补充草稿，不会作为答复…' : isRunning ? '运行中插话纠偏（回车直接送入当前轮）…' : '顺手插一句或补充要求（回车直接送进这条会话）…';
    const label = el('span');
    const changed = () => draft.target && draft.target !== target;
    const sendBtn = el('button', {
      type: 'button',
      class: 'sp-btn sp-btn-primary sp-btn-sm',
      onclick: async () => {
        if (waiting || draft.sending || !sendBtn.isConnected) return;
        const txt = input.value.trim();
        if (!txt) { input.focus(); return; }
        if (changed()) {
          draft.target = target;
          draft.sync();
          input.focus();
          toast('已切换发送目标，核对后再发送');
          return;
        }
        const version = draft.version;
        const preview = previewRequest;
        draft.sending = true;
        draft.sync();
        try {
          await post(`/api/t3/threads/${encodeURIComponent(apiTid)}/send`, {
            message: txt,
            mode: isRunning ? 'steer' : 'auto',
            ...(isRunning ? runTarget : { environment_id: runTarget.environment_id }),
          });
          if (version === draft.version && input.value.trim() === txt) {
            input.value = '';
            draft.target = '';
          }
          if (draft.failedText === txt) {
            draft.failedText = '';
            notice.hidden = true;
            notice.replaceChildren();
          }
          toast(isRunning ? '已插话纠偏' : '已送进这条 T3 会话');
          if (input.isConnected && preview === previewRequest && expandedKey === key) await readPreview(apiTid, key, runTarget.environment_id);
          void refresh();
        } catch (err) {
          const rejected = err?.status === 409;
          const hint = err?.code === 'pending_request' ? '工坊正等你答复，补充未发送' : rejected ? '会话状态已变，此前一条未发送' : '此前一条送达未确认，请先查看会话回执';
          draft.failedText = txt;
          notice.hidden = false;
          notice.replaceChildren(el('details', {}, el('summary', { class: 'sp-muted-note' }, hint + ' · 查看原文'),
            el('p', { class: 'sp-t3-msg-text' }, txt)));
          toast(hint, 'error');
          if (rejected && expandedKey === key) await refreshQuestion(apiTid, key, runTarget.environment_id);
        } finally {
          draft.sending = false;
          draft.sync();
        }
      },
    }, spIcon('send'), label);
    draft.sync = () => {
      sendBtn.disabled = waiting || draft.sending;
      label.textContent = waiting ? '待答复' : changed() ? (isRunning ? '切到当前轮' : '改作新消息') : (isRunning ? '纠偏' : '发送');
    };
    draft.sync();
    input.oninput = () => {
      draft.version++;
      draft.target = input.value ? draft.target || target : '';
      draft.sync();
    };
    input.onkeydown = (e) => {
      if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229) {
        e.preventDefault();
        if (waiting) toast('请在问题下方答复，补充草稿会保留');
        else if (changed()) toast('这一轮已变化，请先核对发送目标');
        else sendBtn.click();
      }
    };

    return el('div', { class: 'sp-t3-thread-expand' },
      renderExpandedMessages(), notice,
      ...[...replies].filter(([, r]) => r.key === key).flatMap(([id, r]) =>
        [r.failed, id !== replyKey(key, req) && r.input?.value].filter(Boolean).map(text =>
          el('details', {}, el('summary', { class: 'sp-muted-note' }, '此前答复草稿 · ' + r.prompt),
            el('p', { class: 'sp-t3-msg-text' }, text)))),
      el('div', { class: 'sp-t3-steer-row' }, input, sendBtn),
    );
  }

  function renderExpandedMessages() {
    if (expandedLoading) {
      return el('p', { class: 'sp-muted-note' }, '正在读取最近几轮对话…');
    }
    const msgs = Array.isArray(expandedDetail?.messages) ? expandedDetail.messages.slice(-6) : [];
    return msgs.length
      ? el('div', { class: 'sp-t3-msg-list' },
        ...msgs.map((m) => el('div', { class: `sp-t3-msg is-${m.role === 'user' ? 'user' : 'assistant'}` },
          el('span', { class: 'sp-t3-msg-role' }, m.role === 'user' ? '指令' : 'T3'),
          el('p', { class: 'sp-t3-msg-text' }, m.text),
        )),
      )
      : el('p', { class: 'sp-muted-note' }, expandedDetail?.error || '这条会话暂时还没有可展示的正文。');
  }

  function renderThreadRow(t, envId) {
    const isPeer = Boolean(t.environment_id && envId && t.environment_id !== envId);
    const apiTid = isPeer ? `${t.environment_id}:${t.thread_id}` : t.thread_id;
    const key = JSON.stringify([t.environment_id || envId, t.thread_id]);
    const isExpanded = expandedKey === key;
    const isRunning = RUNNING_STATUSES.has(String(t.status || '').toLowerCase());
    const runTarget = { environment_id: t.environment_id || envId || '', active_run_id: t.active_run_id || '' };
    if (isExpanded) {
      // 主设备切换会改变裸 ID 的指向。旧预览、待答复与迟到回执都不能借用新地址。
      const route = JSON.stringify([apiTid, t.status, runTarget.active_run_id || t.latest_run_id || '', t.pending_request]);
      if (expandedRoute && expandedRoute !== route) {
        expandedDetail = null;
        expandedLoading = true;
        void readPreview(apiTid, key, runTarget.environment_id);
      }
      expandedRoute = route;
    }
    const req = isExpanded && Array.isArray(expandedDetail?.pending_requests)
      ? expandedDetail.pending_requests[0] : (t.status === 'waiting' ? t.pending_request : null);
    const st = statusMeta(req ? { ...t, status: 'waiting' } : t);
    const when = relTimeLabel(t.updated_at);
    const metaParts = [
      t.project || '',
      t.environment_label ? t.environment_label : '',
      t.provider_label && t.provider_label !== t.environment_label ? t.provider_label : '',
      t.branch ? `分支 ${t.branch}` : '',
      when,
    ].filter(Boolean);

    const stopBtn = isRunning
      ? el('button', {
          type: 'button',
          class: 'sp-chip-btn',
          onclick: async (e) => {
            const btn = e.currentTarget;
            if (btn.disabled) return;
            btn.disabled = true;
            try {
              await post(`/api/t3/threads/${encodeURIComponent(apiTid)}/interrupt`, runTarget);
              toast('已向原来那一轮发出停止请求');
              void refresh();
            } catch (err) {
              toast(err?.message || '叫停失败', 'error');
              if (err?.status === 409) void refresh();
              btn.disabled = false;
            }
          },
        }, '叫停')
      : null;

    const settleBtn = !req && !t.settled && !isRunning && t.status !== 'waiting'
      ? el('button', {
          type: 'button',
          class: 'sp-chip-btn',
          onclick: async (e) => {
            const btn = e.currentTarget;
            if (btn.disabled) return;
            btn.disabled = true;
            try {
              await post(`/api/t3/threads/${encodeURIComponent(apiTid)}/organize`, { action: 'settle' });
              toast('已收尾');
              void refresh();
            } catch (err) {
              toast(err?.message || '收尾失败', 'error');
              btn.disabled = false;
            }
          },
        }, '收尾')
      : null;

    const enter = () => goEmbed({ threadId: t.thread_id, envId: t.environment_id || envId, project: t.project });
    const enterBtn = el('button', {
      type: 'button',
      class: 'sp-chip-btn is-accent',
      onclick: enter,
    }, spIcon('code'), el('span', {}, '进工坊'));
    const previewBtn = el('button', {
      type: 'button',
      class: compact ? 'sp-t3-thread-trigger' : 'sp-chip-btn',
      'aria-expanded': String(isExpanded),
      'data-thread': apiTid,
      onclick: () => toggleThreadPreview(apiTid, key, runTarget.environment_id),
    }, ...(compact ? [
      el('strong', { class: 'sp-t3-thread-title' }, t.title),
      el('span', { class: `sp-t3-status-badge ${st.tone}` }, st.label),
      el('time', { class: 'sp-t3-thread-meta num', datetime: t.updated_at || '' }, when),
    ] : [isExpanded ? '收起' : '插话 / 看进展']));
    const actions = el('div', { class: 'sp-t3-thread-acts' }, stopBtn, settleBtn, compact ? null : previewBtn, enterBtn);

    return el('div', { class: `sp-t3-thread-card ${st.tone}${isExpanded ? ' is-expanded' : ''}` },
      compact ? previewBtn :
      el('div', { class: 'sp-t3-thread-main' },
        el('div', { class: 'sp-t3-thread-info' },
          el('div', { class: 'sp-t3-thread-title-row' },
            el('span', { class: `sp-t3-status-badge ${st.tone}` }, st.label),
            el('strong', { class: 'sp-t3-thread-title' }, t.title),
          ),
          el('small', { class: 'sp-t3-thread-meta num' }, metaParts.join(' · ')),
          !isExpanded && t.latest_message
            ? el('p', { class: 'sp-t3-thread-excerpt' }, t.latest_message)
            : null,
        ),
        actions,
      ),
      compact && isExpanded ? el('div', { class: 'sp-t3-thread-main' },
        el('small', { class: 'sp-t3-thread-meta' }, metaParts.join(' · ')),
        el('details', {}, el('summary', { 'aria-label': '更多会话操作' }, '更多'), actions),
      ) : null,
      (!compact || isExpanded) ? renderPendingBar(req, apiTid, key, runTarget.environment_id, isExpanded, enter) : null,
      isExpanded ? renderExpandedPane(t, apiTid, runTarget, key, req) : null,
    );
  }

  // `leading`（如全局状态板）是外面传进来的常驻块：每次重画后放回最前面，保留它自己的展开状态。
  function paint() {
    paintCards();
    if (leading && root.firstChild !== leading) root.prepend(leading);
  }

  function paintCards() {
    if (seenStartDraft !== pendingStartDraft) {
      seenStartDraft = pendingStartDraft;
      composeOpen = Boolean(pendingStartDraft);
      if (composeOpen && compact) moreTools.open = true;
    }
    if (!snap && loading && !pendingStartDraft) {
      emitFocus([], '');
      if (quietWhenIdle) {
        root.hidden = true;
        root.replaceChildren();
        return;
      }
      root.replaceChildren(
        el('div', { class: 'sp-card-head-compact' },
          el('h2', { class: 'sp-card-h2' }, 'T3 编码工坊'),
          el('span', { class: 'sp-card-caption' }, '正在读取实时会话…'),
        ),
      );
      return;
    }

    const sampledTxt = snap?.sampled_at ? `${relTimeLabel(snap.sampled_at)}采样` : '';
    const reachable = Boolean(snap?.reachable);
    const configured = Boolean(snap?.configured);
    if (quietWhenIdle && !composeOpen && !pendingStartDraft) {
      const activeList = Array.isArray(snap?.threads)
        ? snap.threads.filter((t) => (!projectFilter || t.project === projectFilter) && !t.settled)
        : [];
      if (!reachable || !activeList.length) {
        emitFocus([], '');
        root.hidden = true;
        root.replaceChildren();
        return;
      }
    }
    if (quietWhenIdle) root.hidden = false;

    const headTools = el('div', { class: 'sp-t3-head-tools' },
      sampledTxt ? el('span', { class: 'sp-card-caption num' }, sampledTxt) : null,
      (reachable || pendingStartDraft) ? el('button', {
        type: 'button',
        class: 'sp-chip-btn',
        disabled: pendingStartDraft?.submitting ? 'disabled' : null,
        onclick: () => {
          composeOpen = !composeOpen;
          if (!composeOpen && !pendingStartDraft) startDraft = null;
          paint();
        },
      }, pendingStartDraft?.uncertain ? (composeOpen ? '收起草稿' : '查看待确认开单') : (composeOpen ? '取消新建' : '+ 新开会话')) : null,
      el('button', {
        type: 'button',
        class: 'sp-chip-btn is-accent',
        onclick: () => (typeof onOpenDesk === 'function' ? onOpenDesk() : goEmbed({ mode: 'desk' })),
      }, spIcon('code'), el('span', {}, '进入三栏工坊')),
      leading ? el('button', { type: 'button', class: 'sp-chip-btn', onclick: () => openWorkshopArtifacts() }, '产物') : null,
    );

    const peers = Array.isArray(snap?.peers) ? snap.peers : [];
    const peerTags = peers.filter((p) => p?.connected).map((p) =>
      el('span', { class: 'sp-pill-tag is-emerald' }, `${p.label} 在线`),
    );

    const head = el('div', { class: 'sp-card-head-compact sp-t3-card-head' },
      el('div', { class: 'sp-t3-title-wrap' },
        el('h2', { class: 'sp-card-h2' }, 'T3 编码工坊 · 实时会话'),
        reachable && snap?.environment?.label
          ? el('span', { class: 'sp-pill-tag is-emerald' }, `${snap.environment.label} 在线`)
          : null,
        ...peerTags,
      ),
      headTools,
    );

    if (!reachable) {
      emitFocus([], '');
      const note = !configured
        ? (snap?.detail || '尚未配置家里电脑的 T3 工作台连接。')
        : (snap?.detail || '暂时连不上家里电脑上的 T3 工作台。');
      root.replaceChildren(
        head,
        pendingStartDraft ? renderComposer() : null,
        el('div', { class: 'sp-t3-offline-row' },
          el('p', { class: 'sp-muted-note' }, note),
          configured ? el('button', {
            type: 'button',
            class: 'sp-chip-btn',
            onclick: () => refresh(),
          }, spIcon('refresh'), el('span', {}, '再试一次')) : null,
        ),
      );
      return;
    }

    const rawThreads = (Array.isArray(snap?.threads) ? snap.threads : []).filter((t) =>
      !projectFilter || t.project === projectFilter
    );
    const envId = snap?.environment?.id || '';
    const completedUnsettledCount = rawThreads.filter((t) => t.status === 'completed' && !t.settled && !t.pinned).length;
    const envChoices = [];
    if (envId) envChoices.push({ id: envId, label: snap.environment?.label || 'WSL' });
    for (const p of peers) {
      if (p?.connected && p?.environment_id && !envChoices.some((e) => e.id === p.environment_id)) {
        envChoices.push({ id: p.environment_id, label: p.label || p.environment_id });
      }
    }
    const envFilterBar = envChoices.length > 1
      ? el('div', { class: 'sp-t3-env-filters', role: 'tablist', 'aria-label': '按设备筛选' },
          el('button', {
            type: 'button',
            class: `sp-chip-btn${!envFilter ? ' is-accent' : ''}`,
            onclick: () => { envFilter = ''; paint(); },
          }, `全部 (${rawThreads.length})`),
          ...envChoices.map((ec) => {
            const cnt = rawThreads.filter((t) => t.environment_id === ec.id).length;
            return el('button', {
              type: 'button',
              class: `sp-chip-btn${envFilter === ec.id ? ' is-accent' : ''}`,
              onclick: () => { envFilter = ec.id; paint(); },
            }, `${ec.label} (${cnt})`);
          }),
          completedUnsettledCount > 0
            ? el('button', {
                type: 'button',
                class: 'sp-chip-btn sp-t3-batch-settle-btn',
                disabled: settlingBatch,
                onclick: async () => {
                  if (settlingBatch) return;
                  settlingBatch = true;
                  paint();
                  try {
                    const res = await post('/api/t3/threads/settle-completed', { environment_id: envFilter });
                    toast(res.settled ? `已批量收尾 ${res.settled} 条已完成会话` : '目前没有可收尾的已完成会话');
                    await refresh();
                  } catch (err) {
                    toast(err?.message || '批量收尾失败', 'error');
                  } finally {
                    settlingBatch = false;
                    paint();
                  }
                },
              }, settlingBatch ? '收尾中…' : `收尾已完成 (${completedUnsettledCount})`)
            : null,
        )
      : null;

    const allThreads = rawThreads.filter((t) => !envFilter || t.environment_id === envFilter);
    if (!compact) allThreads.sort((a, b) => Number(b.status === 'waiting') - Number(a.status === 'waiting'));
    const visible = showAll ? allThreads : allThreads.slice(0, maxVisible);

    const focused = root.querySelector('.sp-t3-steer-input:focus, .sp-t3-answer-input:focus');
    const selection = focused && [focused.selectionStart, focused.selectionEnd, focused.selectionDirection];
    const deliveries = (snap.deliveries || []).filter(d => (!envFilter || d.environment_id === envFilter)
      && (!projectFilter || d.project === projectFilter));
    const handoffs = !compact && deliveries.length ? el('div', { class: 'sp-t3-handoffs', 'aria-label': '小夏的委托' },
      deliveries.map(d => el('details', { class: 'sp-t3-handoff' },
        el('summary', {}, el('strong', {}, d.pending ? '核对回执' : d.label), ' · ', d.title.replace(/^虹夏派活 · /, ''),
          d.head ? el('code', {}, d.head.slice(0, 8)) : null),
        d.reason ? el('p', {}, d.reason) : null,
        d.engine === 'kettu' ? el('div', { class: 'sp-t3-handoff-steps' },
          el('span', {}, d.environment_id === 'kettu-studio' ? 'Kettu · Mac Studio' : 'Kettu'), d.session_title ? el('code', {}, d.session_title) : null,
          ...d.steps.map(step => el('span', {}, [step.label, step.head?.slice(0, 8)].filter(Boolean).join(' · '))))
        : el('div', { class: 'sp-t3-handoff-steps' }, [...d.steps, ...(!['done', 'blocked'].includes(d.phase) && !d.pending
          ? [{ thread: d.current, label: d.label }] : [])].map(step => el('button',
          { class: 'sp-chip-btn', type: 'button', onclick: () => goEmbed({ envId: d.environment_id, threadId: step.thread }) },
          [step.label || step.role, step.head?.slice(0, 8), step.result === 'blocked' ? '有阻塞' : ''].filter(Boolean).join(' · '))))))) : null;
    const tools = [envFilterBar, handoffs, renderPoolStrip(snap?.pool), renderComposer()].filter(Boolean);
    if (compact) moreBody.replaceChildren(head, ...tools);
    root.replaceChildren(...[
      ...(compact ? [el('h2', { class: 'sp-card-h2' }, '近期会话')] : [head, ...tools]),
      visible.length
        ? el('div', { class: 'sp-t3-thread-list' }, ...visible.map((t) => renderThreadRow(t, envId)))
        : el('p', { class: 'sp-muted-note' }, '没有近期会话。'),
      allThreads.length > maxVisible
        ? el('button', {
            type: 'button',
            class: 'sp-ghost-link sp-t3-more-btn',
            onclick: () => { showAll = !showAll; paint(); },
          }, showAll ? '收起较早的会话' : `展开其余 ${allThreads.length - maxVisible} 条近期会话`)
        : null,
      compact ? moreTools : null,
    ].filter(Boolean));
    if (focused?.isConnected) {
      focused.focus({ preventScroll: true });
      focused.setSelectionRange(...selection);
    }
    emitFocus(visible, envId);
  }

  root.addEventListener(START_DRAFT_CHANGED, paint);
  paint();
  return {
    root,
    refresh,
    syncStartDraft,
    setSnapshot: (next) => { snap = next; paint(); },
    setPreferredProject: (name, { openComposer = false } = {}) => {
      preferredProject = String(name || '').trim();
      if (openComposer) composeOpen = true;
      paint();
    },
  };
}

/**
 * 顶栏「工坊」整页视图（Mac Studio Kettu 原生三栏工作台 + 看板与轻量会话快览）。
 */
export function createT3WorkspaceView({
  getReturnSource = null,
  onReturnSource = null,
  initialThreadId = '',
  initialEnvId = '',
  onPresenceChange = null,
  onAskNijika = null,
} = {}) {
  const savedMode = readSavedViewMode();
  let mode = savedMode || 'desk';     // 'desk' (default Kettu-native) | 'cards'
  let targetThreadId = String(initialThreadId || '').trim();
  let targetEnvId = String(initialEnvId || '').trim();
  let snap = null;
  let pendingNavThreadId = String(initialThreadId || '').trim();
  let pendingProject = '';
  let pendingAssistant = null;
  let pollTimer = 0;
  let lastPresenceKey = '';
  let activeFocus = null;
  let cardsFocus = null;
  let deskFocus = null;
  const knownThreadMeta = new Map();
  const lastSession = 'hk.t3.last-session';
  let restoreSession = !initialThreadId && !initialEnvId && mode === 'desk';

  function quoteSelection() {
    if (mode === 'desk') return deskPane.quoteSelection();
    return false;
  }

  const talkSize = new ResizeObserver(([entry]) => {
    if (!entry?.target.isConnected || !entry.target.offsetHeight) return;
    const px = `${entry.target.offsetHeight + 8}px`;
    root.style.setProperty('--hk-talk-height', px);
    root.closest('.hk-space-root')?.style.setProperty('--hk-talk-height', px);
  });
  function setConversation(open) {
    talkSize.disconnect();
    const spaceRootEl = root.closest('.hk-space-root');
    const talk = open && spaceRootEl?.querySelector('.sp-omni-dock');
    if (talk) {
      talkSize.observe(talk);
      if (talk.offsetHeight) {
        const px = `${talk.offsetHeight + 8}px`;
        root.style.setProperty('--hk-talk-height', px);
        spaceRootEl?.style.setProperty('--hk-talk-height', px);
      }
    } else {
      root.style.removeProperty('--hk-talk-height');
      spaceRootEl?.style.removeProperty('--hk-talk-height');
    }
  }

  function returnToThread() {
    if (mode === 'desk') {
      deskPane.focus();
    }
  }

  function closeChanges() {
    if (mode === 'desk') return deskPane.dismissLayer();
    return false;
  }

  const stageHost = el('div', { class: 'sp-t3-stage' });

  const statusDot = el('span', { class: 'sp-t3-float-dot', 'aria-hidden': 'true' });
  const modeLabel = el('span', {}, '快览');
  const modeToggleBtn = el('button', {
    type: 'button',
    class: 'sp-t3-float-btn',
    'aria-pressed': 'false',
    title: '正在连接工作台…',
    onclick: () => switchMode(mode === 'desk' ? 'cards' : 'desk'),
  }, statusDot, modeLabel);

  // 产物页：agent 交出的网页、图片、文档（workshop-artifacts.js）
  const artifactsBtn = el('button', {
    type: 'button',
    class: 'sp-t3-float-btn sp-t3-artifacts',
    title: 'agent 交出的网页、图片和文档，按版本看',
    onclick: () => openWorkshopArtifacts(),
  }, '产物');

  const floatDock = el('div', {
    class: 'sp-t3-float-dock',
    role: 'toolbar',
    'aria-label': '工坊视图切换',
  }, modeToggleBtn, artifactsBtn);

  const boardPane = createWorkshopBoard({
    onOpenThread: ({ threadId, envId }) => {
      openThread({ threadId, envId, viewMode: 'desk' });
    },
  });

  const cardsPane = createT3CardsSection({
    maxVisible: 16,
    leading: boardPane.root,
    onRefresh: () => syncOverview(),
    onOpenEmbed: ({ threadId, envId }) => {
      openThread({ threadId, envId, viewMode: 'desk' });
    },
    onOpenDesk: () => switchMode('desk'),
    onFocusChange: (next) => {
      cardsFocus = next;
      if (mode === 'cards') emitPresence();
    },
  });
  cardsPane.root.classList.add('is-in-workspace');
  cardsPane.root.hidden = true;

  function buildDeskAskContext(info = {}) {
    if (info.detached || info.scope?.object === '') {
      const proj = String(info.project || '').trim();
      const title = String(info.title || (proj ? `新委托 · ${proj}` : '工坊')).trim();
      const ctxText = String(info.context || (proj ? `工坊新开委托 · 项目「${proj}」` : '工坊新事项委托')).trim();
      return {
        area: '工坊',
        title,
        context: ctxText,
        scope: { area: 'workshop', object: '' },
        focus: {
          app_label: '工坊',
          title,
          ...(proj ? { project: proj } : {}),
          ...(info.summary ? { domain: 'workshop_delegate', summary: info.summary } : {}),
        },
        ...(info.prompt ? { prompt: info.prompt } : {}),
      };
    }
    const baseCtx = getTalkContext();
    const envId = String(info.envId || activeFocus?.envId || '').trim();
    const bareTid = String(info.threadId || activeFocus?.bareThreadId || '').trim();
    const t = info.thread || null;
    const envLabel = String(info.envLabel || resolveEnvLabel(envId, t) || '').trim();
    const fullId = envId && bareTid ? `${envId}:${bareTid}` : bareTid;
    const display = t
      ? [t.project, t.title, envLabel].filter(Boolean).join(' · ')
      : (baseCtx.title || '会话中');
    const cardTitle = t
      ? `${t.project || '工坊'} · ${t.title || bareTid}${t.branch ? ` (${t.branch})` : ''}${envLabel ? ` · ${envLabel}` : ''}`
      : (baseCtx.focus?.title || display);
    const ctx = fullId ? {
      area: '工坊',
      title: display,
      context: info.context || baseCtx.context || `当前工坊会话：${display}`,
      scope: { area: 'workshop', object: fullId },
      focus: {
        app_label: '工坊',
        kind: 't3_thread',
        collection: 'workshop',
        id: fullId,
        env_id: envId,
        title: cardTitle,
        ...(envLabel ? { subtitle: envLabel } : {}),
      },
    } : baseCtx;
    return {
      ...ctx,
      ...(info.prompt ? { prompt: info.prompt } : {}),
      ...(info.title ? { title: info.title } : {}),
      ...(info.context ? { context: info.context } : {}),
      focus: {
        ...(ctx.focus || {}),
        ...(info.summary ? { domain: 'workshop_quote', summary: info.summary } : {}),
      },
    };
  }

  const deskPane = createWorkshopDesk({
    api,
    post,
    toast,
    getReturnSource,
    onReturnSource,
    onAskNijika: (info) => {
      onAskNijika?.(buildDeskAskContext(info));
    },
    onSwitchMode: (nextMode, target = {}) => {
      if (target.threadId) {
        targetThreadId = String(target.threadId).trim();
        pendingNavThreadId = targetThreadId;
      }
      if (target.envId) targetEnvId = String(target.envId).trim();
      switchMode(nextMode === 'embed' ? 'desk' : nextMode);
    },
    onRefreshOverview: () => syncOverview(),
    onPresenceChange: (next) => {
      if (next?.thread && next?.envId && next?.threadId) {
        knownThreadMeta.set(`${next.envId}:${next.threadId}`, next.thread);
      }
      deskFocus = next ? {
        envId: next.envId || '',
        threadId: next.threadId || '',
        thread: next.thread || null,
        envLabel: next.envLabel || '',
      } : null;
      if (mode === 'desk') {
        if (deskFocus?.threadId) {
          targetThreadId = deskFocus.threadId;
          if (deskFocus.envId) targetEnvId = deskFocus.envId;
        } else if (next === null) {
          targetThreadId = '';
          pendingNavThreadId = '';
        }
        emitPresence();
      }
    },
  });
  deskPane.root.hidden = true;

  const root = el('section', {
    class: 'sp-t3-posture',
    'aria-label': '工坊',
  }, stageHost);

  stageHost.append(floatDock, cardsPane.root, deskPane.root);

  function resolveEnvLabel(envId, matchedThread) {
    if (matchedThread?.environment_label) return String(matchedThread.environment_label).trim();
    if (!envId) return '';
    if (snap?.environment?.id === envId && snap.environment?.label) return String(snap.environment.label).trim();
    const peer = (Array.isArray(snap?.peers) ? snap.peers : []).find((p) => p?.environment_id === envId);
    if (peer?.label) return String(peer.label).trim();
    return envId.slice(0, 8);
  }

  function emitPresence({ force = false } = {}) {
    const tid = mode === 'desk'
      ? (deskFocus ? deskFocus.threadId : targetThreadId)
      : (cardsFocus?.threadId || '');
    const envHint = mode === 'desk'
      ? (deskFocus ? deskFocus.envId : targetEnvId)
      : (cardsFocus?.envId || '');
    if (!tid) {
      activeFocus = null;
      const key = `${mode}|none`;
      if (!force && key === lastPresenceKey) return;
      lastPresenceKey = key;
      onPresenceChange?.({ label: '工坊', focus: '工坊', focusCard: null });
      return;
    }
    const reachable = Boolean(snap?.reachable);
    const primaryEnvId = reachable ? (snap.environment?.id || '') : '';
    const threads = (reachable && Array.isArray(snap?.threads)) ? snap.threads : [];
    const rowEnv = (t) => String(t?.environment_id || primaryEnvId || '').trim();
    if (reachable) {
      for (const t of threads) {
        if (t?.thread_id) {
          const k = `${rowEnv(t)}:${t.thread_id}`;
          knownThreadMeta.set(k, t);
        }
      }
    }
    let matched = null;
    let effEnvId = envHint || primaryEnvId;
    if (envHint) {
      matched = threads.find((t) => t?.thread_id === tid && rowEnv(t) === envHint) || null;
      effEnvId = envHint;
    } else if (primaryEnvId) {
      matched = threads.find((t) => t?.thread_id === tid && rowEnv(t) === primaryEnvId) || null;
      effEnvId = primaryEnvId;
    } else {
      const hits = threads.filter((t) => t?.thread_id === tid);
      matched = hits.length === 1 ? hits[0] : null;
      effEnvId = matched ? rowEnv(matched) : '';
    }
    if (!matched && effEnvId) {
      matched = (mode === 'desk' && deskFocus?.thread && deskFocus.threadId === tid && deskFocus.envId === effEnvId
        ? deskFocus.thread
        : null) || knownThreadMeta.get(`${effEnvId}:${tid}`) || null;
    }
    const envLabel = resolveEnvLabel(effEnvId, matched);
    const hasDupTitle = Boolean(matched && threads.some(
      (t) => t !== matched && t?.thread_id !== tid && rowEnv(t) === effEnvId
        && String(t?.project || '') === String(matched.project || '')
        && String(t?.title || '') === String(matched.title || ''),
    ));
    const baseTitle = matched
      ? [matched.project, matched.title].filter(Boolean).join(' · ')
      : `工坊会话 ${tid.slice(0, 8)}`;
    const disambig = hasDupTitle ? `#${tid.slice(0, 8)}` : '';
    const displayTitle = [baseTitle, envLabel, disambig].filter(Boolean).join(' · ');
    const focusText = `工坊 · ${displayTitle}`;
    const cardTitle = matched
      ? `${matched.project} · ${matched.title}${matched.branch ? ` (${matched.branch})` : ''}${envLabel ? ` · ${envLabel}` : ''}${disambig ? ` ${disambig}` : ''}`
      : displayTitle;
    const focusId = (tid && effEnvId) ? `${effEnvId}:${tid}` : tid;
    const focusCard = { kind: 't3_thread', id: focusId, env_id: effEnvId, title: cardTitle };
    activeFocus = {
      threadId: focusId,
      bareThreadId: tid,
      envId: effEnvId,
      envLabel,
      title: matched?.title || baseTitle,
      project: matched?.project || '',
      branch: matched?.branch || '',
      displayTitle,
      cardTitle,
      label: focusText,
    };
    if (mode === 'desk' && matched && effEnvId && !matched.archived) {
      try { sessionStorage.setItem(lastSession, JSON.stringify([effEnvId, tid])); } catch { /* ephemeral tab */ }
    }
    const key = `${mode}|${focusId}|${displayTitle}|${cardTitle}`;
    if (!force && key === lastPresenceKey) return;
    lastPresenceKey = key;
    onPresenceChange?.({ label: displayTitle, focus: focusText, focusCard });
  }

  function renderChrome() {
    const inCards = mode === 'cards';
    const inDesk = mode === 'desk';
    root.classList.toggle('is-cards-mode', inCards);
    root.classList.toggle('is-desk-mode', inDesk);
    const activeCnt = (snap?.threads || []).filter((t) => RUNNING_STATUSES.has(t.status) || t.status === 'waiting').length;
    modeLabel.textContent = inCards ? '三栏工坊' : (activeCnt > 0 ? `快览 · ${activeCnt}` : '快览');
    modeToggleBtn.classList.toggle('is-active', inCards);
    modeToggleBtn.setAttribute('aria-pressed', String(inCards));

    const reachable = Boolean(snap?.reachable);
    statusDot.className = `sp-t3-float-dot ${reachable ? 'is-on' : (snap ? 'is-off' : '')}`;
    if (!snap) {
      modeToggleBtn.title = '正在连接工作台…';
    } else if (!reachable) {
      modeToggleBtn.title = snap.configured ? '未连上工坊设备（点击切换视图）' : '尚未配置连接';
    } else {
      const runningCnt = (snap.threads || []).filter((t) => RUNNING_STATUSES.has(t.status) || t.status === 'waiting').length;
      const tipParts = [
        `${snap.environment?.label || 'Mac Studio · Kettu'} 已连通`,
        runningCnt > 0 ? `${runningCnt} 条进行中` : '空闲待命',
        inCards ? '点击回到三栏工坊' : '点击切换看板与快览',
      ].filter(Boolean);
      modeToggleBtn.title = tipParts.join(' · ');
    }

    cardsPane.root.hidden = !inCards;
    deskPane.root.hidden = !inDesk;
    if (inCards) cardsPane.syncStartDraft();
  }

  function tryResolvePendingProject() {
    if (!pendingProject || !snap || mode === 'cards') return;
    const want = pendingProject;
    pendingProject = '';
    const threads = Array.isArray(snap.threads) ? snap.threads : [];
    const hit = threads.find((t) => t?.project === want && !t.settled)
      || threads.find((t) => t?.project === want);
    if (hit?.thread_id) {
      openThread({ threadId: hit.thread_id, envId: hit.environment_id || snap.environment?.id || '', viewMode: 'desk' });
    }
  }

  let overviewRequest = 0;
  async function syncOverview() {
    const request = ++overviewRequest;
    const next = await fetchT3Overview();
    if (request !== overviewRequest) return;
    snap = next;
    let restoredFromSession = false;
    if (restoreSession && snap?.reachable) {
      restoreSession = false;
      if (!targetThreadId && !pendingProject && !pendingNavThreadId && mode === 'desk') {
        try {
          const [env, id] = JSON.parse(sessionStorage.getItem(lastSession) || '[]');
          if (env && id && snap.threads?.some(t => t.environment_id === env && t.thread_id === id && !t.archived && !t.settled)) {
            targetEnvId = env;
            pendingNavThreadId = targetThreadId = id;
            restoredFromSession = true;
          }
        } catch { /* ignore expired state */ }
      }
    }
    if (snap?.environment?.id && !targetEnvId && !targetThreadId) {
      targetEnvId = snap.environment.id;
    }
    cardsPane.setSnapshot(snap);
    if (mode === 'cards') void boardPane.refresh();
    tryResolvePendingProject();
    if (mode === 'desk') {
      deskPane.setSnapshot(snap, restoredFromSession ? { preferredEnvId: targetEnvId, preferredThreadId: targetThreadId } : {});
    } else {
      deskPane.setSnapshot(snap);
    }
    renderChrome();
    emitPresence();
    if (pendingAssistant && mode === 'desk' && root.isConnected) {
      const assistant = pendingAssistant;
      pendingAssistant = null;
      deskPane.prepareSession(assistant);
    }
  }

  function switchMode(nextMode, { persist = true } = {}) {
    const normalized = nextMode === 'embed' ? 'desk' : nextMode;
    if (!VALID_VIEW_MODES.has(normalized)) return;
    const prevMode = mode;
    mode = normalized;
    if (persist) saveViewMode(normalized);
    if (prevMode === 'desk' && normalized !== 'desk') deskPane.hide();
    renderChrome();
    if (mode === 'cards') void boardPane.refresh();
    else if (mode === 'desk') {
      const proj = snap ? pendingProject : '';
      if (snap) pendingProject = '';
      deskPane.reveal({ snap, envId: targetEnvId, threadId: targetThreadId, project: proj });
    }
    emitPresence({ force: true });
  }

  function openThread({ threadId = '', envId = '', viewMode = '' } = {}) {
    if (threadId) {
      targetThreadId = String(threadId).trim();
      pendingNavThreadId = targetThreadId;
      targetEnvId = String(envId || '').trim();
    } else if (envId) {
      targetEnvId = String(envId).trim();
    }
    const nextMode = VALID_VIEW_MODES.has(viewMode) ? viewMode : 'desk';
    if (mode === 'desk' && nextMode !== 'desk') deskPane.hide();
    mode = nextMode;
    if (mode === 'desk') deskPane.reveal({ snap, envId: targetEnvId, threadId: targetThreadId });
    renderChrome();
    emitPresence({ force: true });
    if (pendingNavThreadId && !targetEnvId && !snap?.environment?.id) {
      void syncOverview();
    }
  }

  function reveal(extra = {}) {
    if (extra.assistant) pendingAssistant = extra.assistant;
    const wantOverview = Boolean(extra.overview) && !(extra.threadId || extra.thread || extra.project);
    if (wantOverview || extra.threadId || extra.thread || extra.project || extra.envId || extra.env || extra.mode === 'cards') restoreSession = false;
    if (wantOverview) {
      targetThreadId = '';
      pendingNavThreadId = '';
      pendingProject = '';
      targetEnvId = String(extra.envId || extra.env || '').trim();
    } else if (extra.threadId || extra.thread) {
      targetThreadId = String(extra.threadId || extra.thread || '').trim();
      pendingNavThreadId = targetThreadId;
      pendingProject = '';
      targetEnvId = String(extra.envId || extra.env || '').trim();
    } else if (extra.project) {
      const proj = String(extra.project).trim();
      if (proj) {
        pendingProject = proj;
        cardsPane.setPreferredProject(proj, { openComposer: extra.mode === 'cards' });
        if (snap) tryResolvePendingProject();
      }
      if (extra.envId || extra.env) {
        targetEnvId = String(extra.envId || extra.env || '').trim();
      }
    } else if (extra.envId || extra.env) {
      targetEnvId = String(extra.envId || extra.env || '').trim();
    }
    const prevMode = mode;
    const requested = extra.mode === 'embed' ? 'desk' : extra.mode;
    if (VALID_VIEW_MODES.has(requested)) {
      mode = requested;
    } else if (wantOverview || extra.threadId || extra.thread) {
      mode = 'desk';
    } else if (readSavedViewMode()) {
      mode = readSavedViewMode();
    }
    if (prevMode === 'desk' && mode !== 'desk') deskPane.hide();
    lastPresenceKey = '';
    if (mode === 'desk') {
      const proj = snap ? pendingProject : '';
      if (snap) pendingProject = '';
      deskPane.reveal({ snap, envId: targetEnvId, threadId: targetThreadId, project: proj, overview: wantOverview });
    }
    renderChrome();
    emitPresence({ force: true });
    void syncOverview();
    if (!pollTimer && !isFixtureMode()) {
      pollTimer = setInterval(() => {
        if (root.isConnected && document.visibilityState !== 'hidden') {
          void syncOverview();
        }
      }, 20000);
      pollTimer?.unref?.();
    }
  }

  function conceal() {
    pendingAssistant = null;
    clearInterval(pollTimer);
    pollTimer = 0;
    if (mode === 'desk') deskPane.hide();
  }

  function getTalkContext() {
    if (activeFocus?.threadId) {
      const summaryParts = [
        activeFocus.displayTitle,
        activeFocus.branch ? `分支 ${activeFocus.branch}` : '',
        `thread=${activeFocus.bareThreadId}`,
        activeFocus.envId ? `env=${activeFocus.envId}` : '',
      ].filter(Boolean);
      return {
        area: '工坊',
        title: activeFocus.displayTitle || '会话中',
        context: `当前工坊会话：${summaryParts.join(' · ')}`,
        scope: { area: 'workshop', object: activeFocus.threadId },
        focus: {
          app_label: '工坊',
          kind: 't3_thread',
          collection: 'workshop',
          id: activeFocus.threadId,
          env_id: activeFocus.envId,
          title: activeFocus.cardTitle || activeFocus.displayTitle || '会话中',
          ...(activeFocus.envLabel ? { subtitle: activeFocus.envLabel } : {}),
        },
      };
    }
    return { area: '工坊', title: '工坊', scope: { area: 'workshop', object: '' } };
  }

  function getCurrentTarget() {
    if (mode === 'desk') {
      const cur = deskPane.getCurrentTarget?.() || {};
      return {
        envId: cur.envId || '',
        threadId: cur.threadId || '',
        mode,
        ...(cur.overview ? { overview: true } : {}),
      };
    }
    return { envId: targetEnvId, threadId: targetThreadId, mode };
  }

  function dispose() {
    conceal();
    talkSize.disconnect();
    deskPane.dispose?.();
    cardsPane.dispose?.();
  }

  return {
    root,
    reveal,
    conceal,
    openThread,
    quoteSelection,
    closeChanges,
    returnToThread,
    setConversation,
    getTalkContext,
    getCurrentTarget,
    dispose,
    refresh: () => syncOverview(),
  };
}
