// 工坊三栏工作台右栏 Diff 面板（workshop-desk-diff.js）
// 共享 workshop-changes.js 的元信息与响应校验逻辑，请求 /diff?...&full=1，
// 提供轮次切换、文件折叠、行号与加减色、轻量安全高亮、以及选中代码行号引用问小夏。

import { el } from '../lib.js';
import { parseTurnDiff, parseTurnMeta } from './workshop-changes.js';

const MAX_QUOTE = 600;
const RUNNING = new Set(['running', 'preparing', 'starting', 'queued', 'waiting']);

const KEYWORDS = new Set([
  'async', 'await', 'break', 'case', 'catch', 'class', 'const', 'continue', 'def', 'default',
  'delete', 'do', 'elif', 'else', 'export', 'extends', 'false', 'finally', 'for', 'from',
  'function', 'if', 'import', 'in', 'instanceof', 'let', 'new', 'none', 'None', 'null',
  'of', 'pass', 'raise', 'return', 'self', 'super', 'switch', 'throw', 'true', 'True',
  'False', 'try', 'typeof', 'undefined', 'var', 'void', 'while', 'with', 'yield',
]);

const TOKEN_RE = /(\/\/[^\n]*|#[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|\b\d+(?:\.\d+)?\b|\b[A-Za-z_$][\w$]*\b(?=\s*\()|\b[A-Za-z_$][\w$]*\b|[{}()[\].,:;+-/*=<>!&|?]+)/g;

function highlightLine(text) {
  const frag = document.createDocumentFragment();
  if (!text) {
    frag.append(document.createTextNode('\n'));
    return frag;
  }
  let last = 0;
  TOKEN_RE.lastIndex = 0;
  let m;
  while ((m = TOKEN_RE.exec(text)) !== null) {
    if (m.index > last) frag.append(document.createTextNode(text.slice(last, m.index)));
    const tok = m[0];
    let cls = '';
    if (tok.startsWith('//') || (tok.startsWith('#') && !tok.startsWith('#!'))) cls = 'wk-tok-comment';
    else if (tok.startsWith('"') || tok.startsWith("'") || tok.startsWith('`')) cls = 'wk-tok-string';
    else if (/^\d/.test(tok)) cls = 'wk-tok-number';
    else if (KEYWORDS.has(tok)) cls = 'wk-tok-keyword';
    else if (/^[A-Za-z_$]/.test(tok)) {
      const nextCh = text[TOKEN_RE.lastIndex];
      if (nextCh === '(') cls = 'wk-tok-function';
    } else {
      cls = 'wk-tok-punctuation';
    }
    if (cls) frag.append(el('span', { class: cls }, tok));
    else frag.append(document.createTextNode(tok));
    last = TOKEN_RE.lastIndex;
  }
  if (last < text.length) frag.append(document.createTextNode(text.slice(last)));
  return frag;
}

function buildDiffLines(patchText) {
  const linesWrap = el('div', { class: 'wk-lines' });
  let plus = 0;
  let minus = 0;
  let inHunk = false;
  const rawLines = String(patchText || '').replace(/\n$/, '').split('\n');
  for (const line of rawLines) {
    const hunkMatch = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$/);
    if (hunkMatch) {
      inHunk = true;
      minus = Number(hunkMatch[1]);
      plus = Number(hunkMatch[2]);
      linesWrap.append(el('div', { class: 'wk-hunk' }, line));
      continue;
    }
    if (!inHunk) continue;
    if (line.startsWith('\\')) continue;
    const ch = line[0] || ' ';
    const cls = ch === '+' ? 'is-add' : ch === '-' ? 'is-del' : 'is-ctx';
    const num = ch === '-' ? minus : plus;
    const mark = ch === '+' ? '+' : ch === '-' ? '−' : '';
    if (ch !== '+') minus += 1;
    if (ch !== '-') plus += 1;
    const row = el('div', {
      class: `wk-codeLine ${cls}`,
      'data-number': String(num),
      'data-mark': mark,
    });
    const span = el('span');
    span.append(highlightLine(line.slice(1)));
    row.append(span);
    linesWrap.append(row);
  }
  if (!linesWrap.childNodes.length && patchText) {
    linesWrap.append(el('div', { class: 'wk-hunk' }, '无行级差异正文'));
  }
  return el('div', { class: 'wk-code' }, linesWrap);
}

function fileExtBadge(filePath) {
  const base = String(filePath || '').split('/').pop() || '';
  const dot = base.lastIndexOf('.');
  if (dot <= 0 || dot === base.length - 1) return 'TXT';
  return base.slice(dot + 1, dot + 5).toUpperCase();
}

function statNode(adds, dels) {
  return el('span', { class: 'wk-stats' },
    el('span', { class: 'wk-ins' }, `+${adds}`),
    el('span', { class: 'wk-deltext' }, `−${dels}`));
}

export function createWorkshopDeskDiff({ api, icon, sunGlyph, toolsEl, detailEl, onQuote } = {}) {
  let seq = 0;
  let wrap = true;
  let cur = null; // { envId, threadId, title, runCount, status, turn, files, truncated, collapsed, loading, error }

  const completedMax = () => (cur ? (RUNNING.has(cur.status) ? Math.max(0, cur.runCount - 1) : cur.runCount) : 0);

  function renderMessage(msg, retryFn = null) {
    detailEl.replaceChildren(el('div', { class: 'wk-stage' },
      el('p', { class: 'wk-lead' }, msg),
      retryFn ? el('button', { type: 'button', class: 'wk-secondary', onclick: retryFn }, '重试') : null));
  }

  function renderToolbar() {
    if (!cur?.turn) {
      toolsEl.replaceChildren();
      return;
    }
    const max = completedMax();
    const files = cur.files || [];
    const adds = files.reduce((n, f) => n + f.additions, 0);
    const dels = files.reduce((n, f) => n + f.deletions, 0);
    const allFolded = files.length > 0 && cur.collapsed.size === files.length;

    const turnOptions = [];
    for (let t = 1; t <= max; t += 1) {
      const opt = el('option', { value: String(t) }, `第 ${t} 轮${t === max ? '（最新）' : ''}`);
      if (t === cur.turn) opt.selected = true;
      turnOptions.push(opt);
    }
    const turnSelect = el('select', {
      class: 'wk-turn-select',
      'aria-label': '选择改动轮次',
      onchange: () => {
        const nextTurn = Number(turnSelect.value);
        if (Number.isInteger(nextTurn) && nextTurn >= 1 && nextTurn <= max) {
          void loadTurn(nextTurn);
        }
      },
    }, ...turnOptions);

    const prevBtn = el('button', {
      type: 'button',
      class: 'wk-ib',
      title: '上一轮',
      'aria-label': '上一轮',
      disabled: cur.turn <= 1,
      onclick: () => { void loadTurn(cur.turn - 1); },
    }, icon('chevron-left'));

    const nextBtn = el('button', {
      type: 'button',
      class: 'wk-ib',
      title: '下一轮',
      'aria-label': '下一轮',
      disabled: cur.turn >= max,
      onclick: () => { void loadTurn(cur.turn + 1); },
    }, icon('chevron-right'));

    const wrapBtn = el('button', {
      type: 'button',
      class: `wk-ib${wrap ? ' is-active' : ''}`,
      title: '切换代码折行',
      'aria-label': '切换代码折行',
      'aria-pressed': String(wrap),
      onclick: () => {
        wrap = !wrap;
        detailEl.classList.toggle('is-wrap', wrap);
        wrapBtn.classList.toggle('is-active', wrap);
        wrapBtn.setAttribute('aria-pressed', String(wrap));
      },
    }, icon('wrap-text'));

    const foldAllBtn = el('button', {
      type: 'button',
      class: 'wk-ib',
      title: allFolded ? '展开所有文件' : '折叠所有文件',
      'aria-label': allFolded ? '展开所有文件' : '折叠所有文件',
      disabled: !files.length,
      onclick: () => {
        cur.collapsed = allFolded ? new Set() : new Set(files.map((f) => f.path));
        renderToolbar();
        renderFiles(0);
      },
    }, icon(allFolded ? 'chevrons-up-down' : 'chevrons-up'));

    toolsEl.replaceChildren(el('div', { class: 'wk-row wk-toolbar' },
      el('div', { class: 'wk-row', style: 'gap:2px' }, prevBtn, turnSelect, nextBtn),
      RUNNING.has(cur.status) ? el('span', { class: 'wk-small' }, `第 ${cur.runCount} 轮进行中`) : null,
      cur.files ? el('span', { class: 'wk-small' }, `${files.length} 个文件`) : null,
      cur.files ? statNode(adds, dels) : null,
      el('span', { class: 'wk-flex1' }),
      wrapBtn,
      foldAllBtn));
  }

  function readSelection() {
    const sel = window.getSelection?.();
    if (!sel || sel.isCollapsed || !sel.rangeCount || !cur?.turn) return null;
    const range = sel.getRangeAt(0);
    const root = range.commonAncestorContainer;
    const node = root.nodeType === 1 ? root : root.parentElement;
    if (!node || !detailEl.contains(node)) return null;
    const codeEl = node.closest('.wk-code');
    const fileEl = codeEl?.closest('.wk-file');
    if (!codeEl || codeEl.hidden || !fileEl) return null;
    const text = sel.toString().trim();
    if (!text) return null;
    const loc = (n) => (n.nodeType === 1 ? n : n.parentElement)?.closest('.wk-codeLine');
    const a = loc(range.startContainer);
    const b = loc(range.endContainer);
    const fmt = (line) => `${line.classList.contains('is-del') ? '旧' : '新'} L${line.dataset.number}`;
    const lineLabel = a ? (b && b !== a ? `${fmt(a)}–${fmt(b)}` : fmt(a)) : '';
    return {
      envId: cur.envId,
      threadId: cur.threadId,
      turn: cur.turn,
      path: fileEl.dataset.path || '',
      lineLabel,
      text: text.slice(0, MAX_QUOTE),
    };
  }

  function quoteFile(filePath) {
    if (!cur?.turn) return;
    const sel = readSelection();
    if (sel && sel.path === filePath) {
      onQuote?.(sel);
      return;
    }
    onQuote?.({
      envId: cur.envId,
      threadId: cur.threadId,
      turn: cur.turn,
      path: filePath,
      lineLabel: '',
      text: '',
    });
  }

  function renderFiles(restoreScrollTop = 0) {
    const files = cur?.files || [];
    detailEl.classList.toggle('is-wrap', wrap);
    if (!files.length) {
      renderMessage(`第 ${cur.turn} 轮没有文件改动。`);
      return;
    }
    const frag = document.createDocumentFragment();
    if (cur.truncated) {
      frag.append(el('div', { class: 'wk-diff-note' }, '本轮改动较多，部分内容已按接口上限截断。'));
    }
    for (const f of files) {
      const folded = cur.collapsed.has(f.path);
      const codeEl = buildDiffLines(f.patch);
      codeEl.hidden = folded;
      const baseName = f.path.split('/').pop() || f.path;
      const foldIco = icon(folded ? 'chevron-right' : 'chevron-down');
      const foldBtn = el('button', {
        type: 'button',
        class: 'wk-filename',
        title: f.path,
        'aria-expanded': String(!folded),
        onclick: () => {
          const next = !cur.collapsed.has(f.path);
          if (next) cur.collapsed.add(f.path);
          else cur.collapsed.delete(f.path);
          codeEl.hidden = next;
          foldBtn.setAttribute('aria-expanded', String(!next));
          foldBtn.querySelector('.wk-icon')?.replaceWith(icon(next ? 'chevron-right' : 'chevron-down'));
          renderToolbar();
        },
      }, foldIco, el('span', { class: 'wk-ftype' }, fileExtBadge(f.path)), el('span', { class: 'wk-ell wk-filelabel' }, baseName));
      const askBtn = el('button', {
        type: 'button',
        class: 'wk-askfile',
        title: `引用 ${baseName} 问小夏`,
        onmousedown: (e) => e.preventDefault(),
        onclick: () => quoteFile(f.path),
      }, sunGlyph(), '问小夏');
      const head = el('div', { class: 'wk-filehead' }, foldBtn, statNode(f.additions, f.deletions), askBtn);
      frag.append(el('section', { class: 'wk-file', 'data-path': f.path }, head, codeEl));
    }
    detailEl.replaceChildren(frag);
    detailEl.scrollTop = restoreScrollTop;
  }

  async function loadTurn(turn, restoreScrollTop = 0) {
    if (!cur) return;
    const token = ++seq;
    Object.assign(cur, { turn, files: null, truncated: false, loading: true, error: false, collapsed: new Set() });
    renderToolbar();
    renderMessage(`正在读取第 ${turn} 轮完整改动…`);
    try {
      const q = `env=${encodeURIComponent(cur.envId)}&from_turn=${turn - 1}&to_turn=${turn}&full=1`;
      const res = await api(`/api/t3/threads/${encodeURIComponent(cur.threadId)}/diff?${q}`);
      if (token !== seq || !cur) return;
      cur.files = parseTurnDiff(res, cur.envId, cur.threadId, turn);
      cur.truncated = Boolean(res.diff_truncated || res.truncated);
      cur.loading = false;
      renderToolbar();
      renderFiles(restoreScrollTop);
    } catch (err) {
      if (token !== seq || !cur) return;
      cur.loading = false;
      cur.error = true;
      renderToolbar();
      renderMessage(err?.message || '读取改动失败', () => { void loadTurn(turn); });
    }
  }

  async function show({ envId = '', threadId = '', title = '', turn = null, restoreScrollTop = 0, forceRender = false } = {}) {
    if (!envId || !threadId) {
      toolsEl.replaceChildren();
      renderMessage('当前还没有可查看改动的会话。');
      return;
    }
    const sameLoaded = cur && cur.envId === envId && cur.threadId === threadId && cur.files && !cur.error && (turn == null || turn === cur.turn);
    if (sameLoaded) {
      cur.title = title || cur.title;
      if (forceRender) {
        renderToolbar();
        renderFiles(restoreScrollTop);
      }
      return;
    }
    const token = ++seq;
    cur = {
      envId, threadId, title: title || threadId,
      runCount: 0, status: '', latestRunId: '', turn: null,
      files: null, truncated: false, collapsed: new Set(), loading: true, error: false,
    };
    toolsEl.replaceChildren();
    renderMessage('正在读取本轮改动…');
    try {
      const detailUrl = `/api/t3/threads/${encodeURIComponent(threadId)}?env=${encodeURIComponent(envId)}&include_diff=0&max_messages=1`;
      const m = parseTurnMeta(await api(detailUrl), envId, threadId);
      if (token !== seq || !cur) return;
      Object.assign(cur, m);
      const max = completedMax();
      if (max < 1) {
        cur.loading = false;
        renderToolbar();
        renderMessage(RUNNING.has(m.status) && m.runCount > 0 ? `第 ${m.runCount} 轮进行中，暂无已完成改动。` : '这一会话暂时还没有可查看的代码改动。');
        return;
      }
      if (turn != null && (!Number.isSafeInteger(turn) || turn < 1 || turn > max)) {
        throw new Error('这轮改动还没就绪，请稍后重试');
      }
      await loadTurn(turn ?? max, restoreScrollTop);
    } catch (err) {
      if (token !== seq || !cur) return;
      cur.loading = false;
      cur.error = true;
      renderToolbar();
      renderMessage(err?.message || '读取会话详情失败', () => { void show({ envId, threadId, title, turn }); });
    }
  }

  function reset() {
    seq += 1;
    cur = null;
  }

  function quoteSelection() {
    const sel = readSelection();
    if (!sel) return false;
    onQuote?.(sel);
    return true;
  }

  return {
    show,
    reset,
    readSelection,
    quoteSelection,
    getState: () => cur,
  };
}
