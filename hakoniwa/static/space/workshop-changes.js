// 工坊只读改动面板：保留原 T3 对话并按轮次查看 Diff、折叠文件、引用选区请小夏看。
import { el } from '../lib.js';

const MAX_QUOTE = 600;
const RUNNING = new Set(['running', 'preparing', 'starting', 'queued', 'waiting']);
const STATUS_TEXT = { added: '新增', deleted: '删除', renamed: '重命名', modified: '修改' };

const isFile = (f) => f && typeof f === 'object' && typeof f.path === 'string' && f.path
  && typeof f.patch === 'string' && Number.isFinite(f.additions) && Number.isFinite(f.deletions) && typeof f.status === 'string';

export function parseTurnMeta(detail, envId, threadId) {
  const m = detail?.meta;
  if (!m || typeof m !== 'object') throw new Error('会话元信息缺失');
  if (typeof m.environment_id !== 'string' || !m.environment_id || (envId && m.environment_id !== envId)) throw new Error('会话环境不匹配');
  const bare = envId && threadId.startsWith(`${envId}:`) ? threadId.slice(envId.length + 1) : threadId;
  if (typeof m.thread_id !== 'string' || !m.thread_id || (m.thread_id !== threadId && m.thread_id !== bare)) throw new Error('会话编号不匹配');
  if (!Number.isInteger(m.run_count) || m.run_count < 0 || typeof m.status !== 'string') throw new Error('轮次状态无效');
  return { envId: m.environment_id, threadId: m.thread_id, runCount: m.run_count, status: m.status.toLowerCase(), latestRunId: String(m.latest_run_id || '') };
}

export function parseTurnDiff(res, envId, threadId, turn) {
  if (!res || typeof res !== 'object' || res.environment_id !== envId || res.thread_id !== threadId
    || res.from_turn !== turn - 1 || res.to_turn !== turn || !Array.isArray(res.diff_files) || !res.diff_files.every(isFile)) {
    throw new Error('改动响应格式无效');
  }
  return res.diff_files;
}

function readPatchSelection(patchEl) {
  const sel = window.getSelection?.();
  if (!sel || sel.isCollapsed || !sel.rangeCount || !patchEl.contains(sel.getRangeAt(0).commonAncestorContainer)) return '';
  const text = sel.toString().trim();
  return text ? text.slice(0, MAX_QUOTE) : '';
}

function buildPatch(patchText) {
  const pre = el('pre', { class: 'swc-patch' });
  for (const line of String(patchText || '').split('\n')) {
    const cls = line.startsWith('+') && !line.startsWith('+++ ') ? 'swc-line swc-add'
      : line.startsWith('-') && !line.startsWith('--- ') ? 'swc-line swc-del'
        : line.startsWith('@@ ') ? 'swc-line swc-hunk' : 'swc-line';
    pre.append(el('div', { class: cls }, line || '\n'));
  }
  return pre;
}

export function createWorkshopChanges({ api, onQuote, onClose, keyboard = true } = {}) {
  let seq = 0, sessionSeq = 0, cur = null;
  const titleEl = el('h2', { class: 'swc-title' }, '本轮改动');
  const turnBar = el('div', { class: 'swc-turnbar' });
  const bodyEl = el('div', { class: 'swc-body' });
  const root = el('aside', { class: 'sp-workshop-changes', hidden: true, 'aria-label': '本轮改动' },
    el('header', { class: 'swc-head' }, titleEl, el('div', { class: 'swc-head-acts' },
      el('button', { type: 'button', class: 'swc-btn swc-close', 'aria-label': '关闭改动面板', onclick: () => { hide(); onClose?.(); } }, '关闭'))),
    turnBar, bodyEl);

  const completedMax = () => (cur ? (RUNNING.has(cur.status) ? Math.max(0, cur.runCount - 1) : cur.runCount) : 0);
  const renderState = (cls, text, onRetry = null) => bodyEl.replaceChildren(el('div', { class: `swc-state ${cls}` },
    el('p', { class: 'swc-state-text' }, text),
    onRetry ? el('button', { type: 'button', class: 'swc-btn swc-retry', onclick: onRetry }, '重试') : null));
  const emitQuote = (path, patchEl) => cur?.turn && onQuote?.({ envId: cur.envId, threadId: cur.threadId, turn: cur.turn, path, text: readPatchSelection(patchEl) });

  function renderTurnBar() {
    if (!cur?.turn) { turnBar.replaceChildren(); return; }
    const max = completedMax(), files = cur.files;
    const adds = files ? files.reduce((n, f) => n + f.additions, 0) : 0;
    const dels = files ? files.reduce((n, f) => n + f.deletions, 0) : 0;
    const hint = RUNNING.has(cur.status) ? `（第 ${cur.runCount} 轮进行中）` : '';
    turnBar.replaceChildren(
      el('div', { class: 'swc-turn-nav' },
        el('button', { type: 'button', class: 'swc-btn swc-turn-prev', disabled: cur.turn <= 1, onclick: () => { void loadTurn(cur.turn - 1); } }, '上一轮'),
        el('span', { class: 'swc-turn-label' }, `第 ${cur.turn} / ${max} 轮${hint}`),
        el('button', { type: 'button', class: 'swc-btn swc-turn-next', disabled: cur.turn >= max, onclick: () => { void loadTurn(cur.turn + 1); } }, '下一轮'),
        max > cur.turn ? el('button', { type: 'button', class: 'swc-btn swc-turn-latest', onclick: () => { void loadTurn(max); } }, `最新第 ${max} 轮`) : null),
      files ? el('span', { class: 'swc-stats' },
        el('span', { class: 'swc-stat-files' }, `${files.length} 文件`),
        el('span', { class: 'swc-stat-add' }, `+${adds}`),
        el('span', { class: 'swc-stat-del' }, `-${dels}`)) : null);
  }

  function renderFiles() {
    const files = cur?.files || [];
    if (!files.length) { renderState('swc-empty', `第 ${cur.turn} 轮没有文件改动`); return; }
    bodyEl.replaceChildren(el('div', { class: 'swc-files' }, files.map((f) => {
      const collapsed = cur.collapsed.has(f.path), patchEl = buildPatch(f.patch);
      patchEl.hidden = collapsed;
      const slash = f.path.lastIndexOf('/') + 1;
      const toggleBtn = el('button', {
        type: 'button', class: 'swc-file-toggle', 'aria-expanded': String(!collapsed),
        onclick: () => {
          const next = !cur.collapsed.has(f.path);
          if (next) cur.collapsed.add(f.path); else cur.collapsed.delete(f.path);
          card.classList.toggle('swc-collapsed', next);
          toggleBtn.setAttribute('aria-expanded', String(!next));
          patchEl.hidden = next;
        },
      }, el('span', { class: 'swc-file-status', 'data-status': f.status }, STATUS_TEXT[f.status] || f.status),
      el('span', { class: 'swc-file-path', title: f.path },
        slash ? el('span', { class: 'swc-file-dir' }, f.path.slice(0, slash)) : null,
        el('span', { class: 'swc-file-name' }, f.path.slice(slash))),
      el('span', { class: 'swc-file-stats' }, el('span', { class: 'swc-stat-add' }, `+${f.additions}`), el('span', { class: 'swc-stat-del' }, `-${f.deletions}`)));
      const card = el('section', { class: `swc-file${collapsed ? ' swc-collapsed' : ''}`, 'data-path': f.path },
        el('div', { class: 'swc-file-head' }, toggleBtn,
          el('button', { type: 'button', class: 'swc-btn swc-quote-btn', onmousedown: (e) => e.preventDefault(), onclick: () => emitQuote(f.path, patchEl) }, '问小夏')),
        patchEl);
      return card;
    })));
  }

  async function loadTurn(turn) {
    if (!cur) return;
    const token = ++seq;
    Object.assign(cur, { turn, files: null, error: false, loading: true, collapsed: new Set() });
    renderTurnBar();
    renderState('swc-loading', `正在读取第 ${turn} 轮改动…`);
    try {
      const q = `env=${encodeURIComponent(cur.envId)}&from_turn=${turn - 1}&to_turn=${turn}`;
      const res = await api(`/api/t3/threads/${encodeURIComponent(cur.threadId)}/diff?${q}`);
      if (token !== seq || root.hidden || !cur) return;
      cur.files = parseTurnDiff(res, cur.envId, cur.threadId, turn);
      cur.loading = false;
      renderTurnBar();
      renderFiles();
    } catch (err) {
      if (token !== seq || root.hidden || !cur) return;
      cur.loading = false;
      cur.error = true;
      renderTurnBar();
      renderState('swc-error', err?.message || '读取改动失败', () => { void loadTurn(turn); });
    }
  }

  function hide() {
    document.removeEventListener('keydown', onKey);
    seq += 1;
    sessionSeq += 1;
    cur = null;
    root.hidden = true;
    turnBar.replaceChildren();
    bodyEl.replaceChildren();
  }

  async function show({ envId = '', threadId = '', title = '', turn = null } = {}) {
    const reqEnv = String(envId ?? ''), reqTid = String(threadId ?? '');
    const detailUrl = `/api/t3/threads/${encodeURIComponent(reqTid)}?env=${encodeURIComponent(reqEnv)}&include_diff=0&max_messages=1`;
    const sameOpen = !root.hidden && cur && cur.reqEnv === reqEnv && cur.reqTid === reqTid && cur.turn != null && !cur.error;
    const label = String(title || (sameOpen ? cur.title : '') || reqTid || '本轮改动');
    if (keyboard) document.addEventListener('keydown', onKey);
    root.hidden = false;
    titleEl.textContent = label;
    if (sameOpen && turn == null) {
      cur.title = label;
      const sToken = sessionSeq;
      try {
        const m = parseTurnMeta(await api(detailUrl), reqEnv, reqTid);
        if (sToken !== sessionSeq || root.hidden || !cur) return;
        Object.assign(cur, { runCount: m.runCount, status: m.status, latestRunId: m.latestRunId });
        renderTurnBar();
      } catch { /* 保持当前已读轮次 */ }
      return;
    }
    const token = ++seq, sToken = ++sessionSeq;
    cur = { reqEnv, reqTid, envId: reqEnv, threadId: reqTid, title: label, runCount: 0, status: '', latestRunId: '', turn: null, files: null, collapsed: new Set(), loading: true, error: false };
    turnBar.replaceChildren();
    renderState('swc-loading', '正在读取改动…');
    try {
      const m = parseTurnMeta(await api(detailUrl), reqEnv, reqTid);
      if (token !== seq || sToken !== sessionSeq || root.hidden || !cur) return;
      Object.assign(cur, m);
      const max = completedMax();
      if (max < 1) {
        cur.loading = false;
        renderTurnBar();
        renderState('swc-empty', RUNNING.has(m.status) && m.runCount > 0 ? `第 ${m.runCount} 轮进行中，暂无已完成改动` : '暂无已完成轮次的改动');
        return;
      }
      if (turn != null && (!Number.isSafeInteger(turn) || turn < 1 || turn > max)) {
        throw new Error('这轮改动还没就绪，请稍后重试');
      }
      await loadTurn(turn ?? max);
    } catch (err) {
      if (token !== seq || sToken !== sessionSeq || root.hidden || !cur) return;
      cur.loading = false;
      cur.error = true;
      renderTurnBar();
      renderState('swc-error', err?.message || '读取会话详情失败', () => { void show({ envId: reqEnv, threadId: reqTid, title: label, turn }); });
    }
  }

  function onKey(e) {
    if (root.hidden || !root.isConnected || !cur?.turn || e.isComposing || e.keyCode === 229) return;
    if (!(e.metaKey || e.ctrlKey) || e.altKey || e.shiftKey || e.key.toLowerCase() !== 'k') return;
    if (quoteSelection()) e.preventDefault();
  }

  function quoteSelection() {
    if (!cur?.turn || root.hidden) return false;
    for (const card of bodyEl.querySelectorAll('.swc-file')) {
      const patchEl = card.querySelector('.swc-patch');
      if (!patchEl || patchEl.hidden) continue;
      if (readPatchSelection(patchEl)) { emitQuote(card.dataset.path, patchEl); return true; }
    }
    return false;
  }

  return { root, show, hide, quoteSelection };
}
