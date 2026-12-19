// 工坊会话纯渲染与安全文本格式化模块（workshop-session-render.js）
// 仅使用 .wk-s-* 类名；无内嵌 HTML 拼接与本地持久化访问。

import { openImageViewer } from '../image-viewer.js';
import { marked } from '../vendor/marked.esm.js';
import DOMPurify from '../vendor/purify.es.js';

const SVG_NS = 'http://www.w3.org/2000/svg';
export const RUNNING_STATUSES = new Set(['running', 'preparing', 'starting', 'queued']);

export const STATUS_TEXT = {
  preparing: '准备中',
  running: '正在推进',
  starting: '启动中',
  queued: '排队中',
  waiting: '正在等你的选择',
  failed: '出错了',
  interrupted: '已中断',
  cancelled: '已取消',
  completed: '本轮已结束',
  idle: '待命',
  rolled_back: '已回退',
};

const ICON_PATHS = {
  'chevron-right': ['m9 6 6 6-6 6'],
  'chevron-down': ['m6 9 6 6 6-6'],
  'arrow-up': ['M12 19V5', 'M6 11l6-6 6 6'],
  'arrow-down': ['M12 5v14', 'm6 13 6 6 6-6'],
  plus: ['M12 5v14', 'M5 12h14'],
  x: ['M6 6l12 12', 'M18 6 6 18'],
  check: ['M5 12.5l4.5 4.5L19 7.5'],
  'circle-dot': ['M12 12m-8 0a8 8 0 1 0 16 0a8 8 0 1 0-16 0', 'M12 12m-2 0a2 2 0 1 0 4 0a2 2 0 1 0-4 0'],
  search: ['M10.5 10.5m-6.5 0a6.5 6.5 0 1 0 13 0a6.5 6.5 0 1 0-13 0', 'M15.5 15.5 20 20'],
  'file-code': ['M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z', 'M14 3v6h6', 'm10 13-2 2 2 2', 'm14 13 2 2-2 2'],
  files: ['M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z', 'M14 3v6h6', 'M8 13h8', 'M8 17h5'],
  terminal: ['m4 17 6-6-6-6', 'M12 19h8'],
  laptop: ['M4 6a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v9H4z', 'M2 18h20'],
  'git-branch': ['M6 3v12', 'M18 6a3 3 0 1 0 0 .01', 'M6 18a3 3 0 1 0 0 .01', 'M18 9a9 9 0 0 1-9 9'],
  'text-quote': ['M17 6H3', 'M21 12H8', 'M21 18H8', 'M3 12v6'],
  copy: ['M9 9h11a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H9a2 2 0 0 1-2-2v-9a2 2 0 0 1 2-2z', 'M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1'],
  stop: ['M7 7h10v10H7z'],
  alert: ['M12 12m-9 0a9 9 0 1 0 18 0a9 9 0 1 0-18 0', 'M12 8v4', 'M12 16h.01'],
  refresh: ['M20 11a8 8 0 0 0-14.5-4.6L4 8', 'M4 4v4h4', 'M4 13a8 8 0 0 0 14.5 4.6L20 16', 'M20 20v-4h-4'],
  expand: ['M14 4h6v6', 'M10 20H4v-6', 'M20 4l-7 7', 'M4 20l7-7'],
  sparkles: ['M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z'],
  queue: ['M4 6h11', 'M4 11h11', 'M4 16h7', 'M17 12.5v6l4-3z'],
  paperclip: ['M20 11.5l-8.2 8.2a5 5 0 0 1-7.1-7.1l8.6-8.6a3.4 3.4 0 0 1 4.8 4.8l-8.5 8.5a1.8 1.8 0 0 1-2.5-2.5l7.6-7.6'],
};

export function setChildren(parent, ...kids) {
  if (!parent) return;
  const nodes = kids.flat(Infinity).filter((c) => c != null && c !== false);
  parent.replaceChildren(...nodes);
}

export function compactModelName(sess, rawModel, capabilitiesCache) {
  const s = String(rawModel || '').trim();
  if (!s) return '模型';
  const cap = sess ? capabilitiesCache?.get(sess.envId) : null;
  if (cap?.providers) {
    for (const p of cap.providers) {
      for (const m of p?.models || []) {
        if (m?.id === s && m?.label && String(m.label).length <= s.length) {
          return String(m.label);
        }
      }
    }
  }
  const gemMatch = s.match(/^gemini-(?:\d+(?:\.\d+)?-)?([a-z]+)(?:-([a-z0-9-]+))?$/i);
  if (gemMatch) {
    const family = gemMatch[1].charAt(0).toUpperCase() + gemMatch[1].slice(1).toLowerCase();
    return gemMatch[2] ? `${family} ${gemMatch[2]}` : family;
  }
  return s;
}

export function h(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') n.className = v;
    else if (k === 'dataset' && typeof v === 'object') {
      for (const [dk, dv] of Object.entries(v)) {
        if (dv != null) n.dataset[dk] = String(dv);
      }
    } else if (k.startsWith('on') && typeof v === 'function') {
      n.addEventListener(k.slice(2), v);
    } else {
      n.setAttribute(k, v === true ? '' : String(v));
    }
  }
  for (const c of kids.flat(Infinity)) {
    if (c == null || c === false) continue;
    n.append(c.nodeType ? c : document.createTextNode(String(c)));
  }
  return n;
}

function svgEl(tag, attrs = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v != null) node.setAttribute(k, String(v));
  }
  return node;
}

export function ico(name, extraClass = '') {
  const svg = svgEl('svg', {
    class: ('wk-s-icon ' + extraClass).trim(),
    viewBox: '0 0 24 24',
    'aria-hidden': 'true',
  });
  for (const d of ICON_PATHS[name] || ICON_PATHS.sparkles) {
    svg.append(svgEl('path', name === 'stop' ? { d, fill: 'currentColor', stroke: 'none' } : { d }));
  }
  return svg;
}

export function sunGlyph(extraClass = '') {
  const svg = svgEl('svg', {
    class: ('wk-s-glyph ' + extraClass).trim(),
    viewBox: '0 0 24 24',
    'aria-hidden': 'true',
  });
  const g = svgEl('g', { stroke: '#ed893f', 'stroke-width': '2.4', 'stroke-linecap': 'round' });
  for (let n = 0; n < 10; n += 1) {
    g.append(svgEl('path', { d: 'M12 2v3.2', transform: `rotate(${36 * n} 12 12)` }));
  }
  svg.append(g, svgEl('circle', { cx: '12', cy: '12', r: '4.7', fill: '#f39b44' }));
  return svg;
}

export function folderGlyph() {
  const svg = svgEl('svg', { class: 'wk-s-folder', viewBox: '0 0 22 17', 'aria-hidden': 'true' });
  svg.append(
    svgEl('path', { fill: '#2593ed', d: 'M0 2Q0 0 2 0h6l2 2h9q2 0 2 2v9q0 2-2 2H2q-2 0-2-2z' }),
    svgEl('rect', { x: '1.3', y: '3.3', width: '18', height: '8', rx: '1.2', fill: '#bee4ff' }),
    svgEl('rect', { width: '21.6', height: '11.8', y: '4.6', rx: '2.1', fill: '#55b5fa' }),
  );
  return svg;
}

export function liveDots() {
  const span = h('span', { class: 'wk-s-dots', 'aria-label': '运行中' });
  for (let i = 0; i < 9; i += 1) {
    const dot = document.createElement('i');
    dot.style.setProperty('--n', String(i));
    span.append(dot);
  }
  return span;
}

export function fastHash(str) {
  let hash = 2166136261;
  const s = String(str || '');
  for (let i = 0; i < s.length; i += 1) {
    hash ^= s.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return `${s.length}:${hash >>> 0}`;
}

export function bareThreadId(envId, threadId) {
  const tid = String(threadId || '').trim();
  const eid = String(envId || '').trim();
  if (eid && tid.startsWith(`${eid}:`)) return tid.slice(eid.length + 1);
  return tid;
}

export function isRunningStatus(status) {
  return RUNNING_STATUSES.has(String(status || '').toLowerCase());
}

export function prefersReducedMotion() {
  return typeof window !== 'undefined'
    && typeof window.matchMedia === 'function'
    && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

export function formatDurationMs(ms) {
  if (!Number.isFinite(ms) || ms < 1000) return '';
  const totalSec = Math.floor(ms / 1000);
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  if (mins >= 60) {
    const hrs = Math.floor(mins / 60);
    return `${hrs} 小时 ${mins % 60} 分`;
  }
  if (mins > 0) return `${mins} 分 ${secs} 秒`;
  return `${secs} 秒`;
}

export function formatBytes(n) {
  const bytes = Number(n) || 0;
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function runDurationLabel(run, isLive) {
  if (!run?.created_at) return '';
  const start = Date.parse(run.created_at);
  if (!Number.isFinite(start)) return '';
  const end = isLive ? Date.now() : Date.parse(run.completed_at || '');
  if (!Number.isFinite(end) || end <= start) return '';
  return formatDurationMs(end - start);
}

function isSafeHref(raw) {
  const s = String(raw || '').trim();
  if (!s) return false;
  if (s.startsWith('#') || (s.startsWith('/') && !s.startsWith('//'))) return true;
  try {
    const u = new URL(s, 'https://example.invalid');
    return u.protocol === 'http:' || u.protocol === 'https:' || u.protocol === 'mailto:';
  } catch {
    return false;
  }
}

function isSafeOwnImageSrc(raw) {
  const s = String(raw || '').trim();
  return /^\/api\/(?:t3\/attachments\/[^/?#]+(?:\?[^\s#]*)?|chat\/files\/[\w-]+|atelier\/images\/\d+\/image)$/.test(s);
}

marked.setOptions({ gfm: true, breaks: true });
const PURIFY_CFG = {
  USE_PROFILES: { html: true },
  FORBID_TAGS: ['style', 'script', 'iframe', 'object', 'embed', 'form', 'input', 'textarea', 'select', 'button', 'picture', 'source', 'video', 'audio', 'svg', 'math'],
  FORBID_ATTR: ['style', 'onerror', 'onload', 'onclick', 'onmouseover', 'srcset', 'poster', 'background'],
  RETURN_DOM_FRAGMENT: true,
};

export function renderMarkdownFragment(rawText, onCopySuccess) {
  const text = String(rawText || '').trim();
  const wrap = h('div', { class: 'wk-s-md' });
  if (!text) return wrap;
  let frag = null;
  try {
    const parsedHtml = marked.parse(text);
    frag = DOMPurify.sanitize(parsedHtml, PURIFY_CFG);
  } catch {
    frag = null;
  }
  if (!frag) {
    for (const line of text.split('\n')) {
      wrap.append(h('p', {}, line || '\u00a0'));
    }
    return wrap;
  }
  wrap.append(frag);
  for (const a of [...wrap.querySelectorAll('a')]) {
    const href = a.getAttribute('href') || '';
    if (!isSafeHref(href)) {
      const span = h('span', {}, a.textContent || '');
      a.replaceWith(span);
    } else if (/^https?:\/\//i.test(href)) {
      a.setAttribute('target', '_blank');
      a.setAttribute('rel', 'noopener noreferrer');
    }
  }
  for (const img of [...wrap.querySelectorAll('img')]) {
    const src = img.getAttribute('src') || '';
    const alt = img.getAttribute('alt') || '';
    if (isSafeOwnImageSrc(src)) {
      img.setAttribute('loading', 'lazy');
      img.classList.add('wk-s-md-img');
      img.addEventListener('click', () => openImageViewer(src, alt));
    } else if (isSafeHref(src)) {
      img.replaceWith(h('a', { href: src, target: '_blank', rel: 'noopener noreferrer' }, alt || '图片链接'));
    } else {
      img.remove();
    }
  }
  for (const pre of [...wrap.querySelectorAll('pre')]) {
    const codeEl = pre.querySelector('code');
    const codeText = codeEl ? codeEl.textContent || '' : pre.textContent || '';
    const langMatch = (codeEl?.className || '').match(/language-([\w+-]+)/i);
    const lang = langMatch ? langMatch[1] : '';
    if (codeEl && codeEl.className) {
      codeEl.className = 'wk-s-code-inner';
    }
    const copyBtn = h('button', {
      type: 'button',
      class: 'wk-s-code-copy',
      'aria-label': '复制代码',
      onclick: async () => {
        try {
          await navigator.clipboard?.writeText(codeText);
          copyBtn.textContent = '已复制';
          setTimeout(() => { if (copyBtn.isConnected) copyBtn.textContent = '复制'; }, 1600);
          onCopySuccess?.();
        } catch {
          copyBtn.textContent = '请手动复制';
        }
      },
    }, '复制');
    const head = h('div', { class: 'wk-s-code-head' },
      h('span', { class: 'wk-s-code-lang' }, lang || 'code'),
      copyBtn);
    const block = h('div', { class: 'wk-s-codeblock' }, head);
    pre.parentNode?.insertBefore(block, pre);
    block.append(pre);
  }
  return wrap;
}

function attachmentUrl(envId, att) {
  const id = String(att?.id || '').trim();
  if (!id || id.includes('/') || id.includes('..')) return '';
  const qs = new URLSearchParams({ env: envId });
  if (att?.mime_type) qs.set('mime', att.mime_type);
  return `/api/t3/attachments/${encodeURIComponent(id)}?${qs.toString()}`;
}

export function renderAttachmentsList(sess, atts) {
  if (!Array.isArray(atts) || !atts.length) return null;
  return h('div', { class: 'wk-s-msg-atts' },
    ...atts.map((att) => {
      const url = attachmentUrl(sess.envId, att);
      const isImg = att.type === 'image' || String(att.mime_type || '').startsWith('image/');
      if (isImg && url) {
        const img = h('img', { class: 'wk-s-att-thumb', src: url, alt: att.name || '图片附件', loading: 'lazy' });
        return h('button', {
          type: 'button',
          class: 'wk-s-att-img-btn',
          title: att.name || '查看大图',
          onclick: () => openImageViewer(url, att.name || '附件图片'),
        }, img);
      }
      return h('a', {
        class: 'wk-s-att-file',
        href: url || '#',
        target: '_blank',
        rel: 'noopener noreferrer',
        download: att.name || '',
        onclick: (e) => { if (!url) e.preventDefault(); },
      }, ico('paperclip'), h('span', { class: 'wk-s-ell' }, att.name || '附件'),
      att.size_bytes > 0 ? h('small', {}, formatBytes(att.size_bytes)) : null);
    }));
}

function actIconName(act) {
  const t = String(act?.type || '');
  if (act?.status === 'failed') return 'alert';
  if (t === 'web_search' || t === 'reasoning') return 'search';
  if (t === 'command_execution') return 'terminal';
  if (t === 'file_change' || t === 'dynamic_tool' || t === 'tool_call' || t === 'mcp_tool') return 'file-code';
  return 'check';
}

export function buildStepsNode(sess, item, { onToggle } = {}) {
  const { runId, run, activities, isLiveTurn } = item;
  const stepKey = runId || 'orphan';
  const open = sess.expandedSteps.has(stepKey);
  const dur = runDurationLabel(run, isLiveTurn);
  const runningAct = isLiveTurn ? [...activities].reverse().find((a) => a.status === 'running') : null;
  const labelText = runningAct
    ? `${runningAct.title || '正在执行'} · ${activities.length} 个步骤`
    : `${dur ? `已工作 ${dur} · ` : ''}${activities.length} 个步骤`;

  const toggleBtn = h('button', {
    type: 'button',
    class: 'wk-s-thought',
    'aria-expanded': String(open),
    onclick: () => {
      if (sess.expandedSteps.has(stepKey)) sess.expandedSteps.delete(stepKey);
      else sess.expandedSteps.add(stepKey);
      const nowOpen = sess.expandedSteps.has(stepKey);
      toggleBtn.setAttribute('aria-expanded', String(nowOpen));
      toggleBtn.querySelector('.wk-s-icon')?.replaceWith(ico(nowOpen ? 'chevron-down' : 'chevron-right'));
      worklogBox.hidden = !nowOpen;
      onToggle?.(nowOpen);
    },
  }, ico(open ? 'chevron-down' : 'chevron-right'), h('span', {}, labelText));

  const worklogBox = h('div', { class: 'wk-s-worklog', hidden: !open },
    ...activities.map((act) => {
      const hasDetail = Boolean(act.detail && String(act.detail).trim());
      const detailOpen = hasDetail && sess.expandedActDetails.has(act.id);
      const detailPre = hasDetail ? h('pre', { class: 'wk-s-step-detail', hidden: !detailOpen }, act.detail) : null;
      const rowHead = hasDetail
        ? h('button', {
            type: 'button',
            class: `wk-s-step-btn wk-s-is-${act.status || 'completed'}`,
            'aria-expanded': String(detailOpen),
            onclick: () => {
              if (sess.expandedActDetails.has(act.id)) sess.expandedActDetails.delete(act.id);
              else sess.expandedActDetails.add(act.id);
              const nowD = sess.expandedActDetails.has(act.id);
              rowHead.setAttribute('aria-expanded', String(nowD));
              if (detailPre) detailPre.hidden = !nowD;
              onToggle?.(nowD);
            },
          }, act.status === 'running' ? liveDots() : ico(actIconName(act)),
          h('span', { class: 'wk-s-step-title' }, act.title || act.type || '步骤'),
          act.exit_code != null && act.exit_code !== 0 ? h('small', { class: 'wk-s-deltext' }, `退出 ${act.exit_code}`) : null)
        : h('div', { class: `wk-s-step-row wk-s-is-${act.status || 'completed'}` },
            act.status === 'running' ? liveDots() : ico(actIconName(act)),
            h('span', { class: 'wk-s-step-title' }, act.title || act.type || '步骤'));
      return h('div', { class: 'wk-s-step-item' }, rowHead, detailPre);
    }));

  return h('div', { class: 'wk-s-turn-steps', dataset: { wkKey: item.key } }, toggleBtn, worklogBox);
}

export function buildPlanNode(sess, item, { onCopyCode, onToggle } = {}) {
  const p = item.plan;
  const steps = Array.isArray(p.steps) ? p.steps : [];
  const hasBody = Boolean(p.markdown || steps.length || p.explanation);
  if (!hasBody) return h('div', { hidden: true, dataset: { wkKey: item.key } });
  const planKey = String(p.id || item.key);
  const expanded = sess.expandedPlans.has(planKey);
  const body = h('div', { class: 'wk-s-plan-body', hidden: !expanded },
    p.explanation ? h('p', { class: 'wk-s-muted' }, p.explanation) : null,
    steps.length ? h('ul', { class: 'wk-s-plan-steps' },
      ...steps.map((s) => h('li', { class: `wk-s-is-${s.status || 'pending'}` },
        ico(s.status === 'completed' ? 'check' : 'circle-dot'),
        h('span', {}, s.text)))) : null,
    p.markdown ? renderMarkdownFragment(p.markdown, onCopyCode) : null);
  const toggle = h('button', {
    type: 'button',
    class: 'wk-s-thought',
    'aria-expanded': String(expanded),
    onclick: () => {
      if (sess.expandedPlans.has(planKey)) sess.expandedPlans.delete(planKey);
      else sess.expandedPlans.add(planKey);
      const nowOpen = sess.expandedPlans.has(planKey);
      toggle.setAttribute('aria-expanded', String(nowOpen));
      toggle.querySelector('.wk-s-icon')?.replaceWith(ico(nowOpen ? 'chevron-down' : 'chevron-right'));
      body.hidden = !nowOpen;
      onToggle?.(nowOpen);
    },
  }, ico(expanded ? 'chevron-down' : 'chevron-right'), h('span', {}, `执行计划${p.title ? ` · ${p.title}` : ''}`));
  return h('div', { class: 'wk-s-plan', dataset: { wkKey: item.key } }, toggle, body);
}

export function buildSubagentNode(item) {
  const sa = item.subagent;
  const isLive = isRunningStatus(sa.status);
  return h('div', { class: 'wk-s-subagent', dataset: { wkKey: item.key } },
    isLive ? liveDots() : ico(sa.status === 'failed' ? 'alert' : 'circle-dot'),
    h('span', { class: 'wk-s-ell wk-s-flex1' }, sa.title || '子代理任务'),
    sa.provider_label ? h('small', {}, sa.provider_label) : null);
}

export function buildTurnFilesNode(sess, item, { onChanges } = {}) {
  const t = item.turn;
  return h('button', {
    type: 'button',
    class: 'wk-s-file-jump',
    dataset: { wkKey: item.key },
    onclick: () => onChanges?.({ envId: sess.envId, threadId: sess.bareId, turn: t.turn }),
  }, ico('files'),
  h('span', {}, `查看 ${t.file_count} 个文件的改动`),
  ico('chevron-right'));
}

export function buildMessageNode(sess, item, { onCopyCode } = {}) {
  const m = item.msg;
  if (m.role === 'user') {
    const box = h('div', {
      class: 'wk-s-utter',
      dataset: { wkKey: item.key, wkMsgId: m.id, role: 'user' },
    });
    if (m.text) box.append(h('div', { class: 'wk-s-utter-text' }, m.text));
    const atts = renderAttachmentsList(sess, m.attachments);
    if (atts) box.append(atts);
    if (m.text_truncated) box.append(h('div', { class: 'wk-s-trunc-note' }, '正在读取完整内容…'));
    return box;
  }
  const box = h('div', {
    class: `wk-s-reply${m.role === 'system' ? ' wk-s-is-system' : ''}`,
    dataset: { wkKey: item.key, wkMsgId: m.id, role: m.role },
  });
  if (m.text) box.append(renderMarkdownFragment(m.text, onCopyCode));
  const atts = renderAttachmentsList(sess, m.attachments);
  if (atts) box.append(atts);
  if (m.text_truncated) box.append(h('div', { class: 'wk-s-trunc-note' }, '正在补充完整回复…'));
  return box;
}
