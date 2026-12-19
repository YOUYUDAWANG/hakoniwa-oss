// 箱庭新空间 · 复盘第 5 子页「阶段回顾」（合并自旧 #/reviews：早报/晚间整理/周/月/年回顾 + 自由时间手记）
import { el, toast } from '../lib.js';
import { createScopedFeed } from './async-state.js';
import { marked } from '../vendor/marked.esm.js';
import DOMPurify from '../vendor/purify.es.js';
import {
  fetchReviewBriefs,
  markReviewBriefSeen,
  runReviewButlerJob,
  cancelReviewButlerRun,
  getReviewButlerRun,
} from './space-api.js';

const PURIFY_OPTS = {
  USE_PROFILES: { html: true },
  FORBID_TAGS: ['style', 'script', 'iframe', 'form', 'input'],
  FORBID_ATTR: ['style', 'onerror', 'onload'],
};

export function renderMakingMarkdown(rawMd) {
  const box = el('div', { class: 'os-making-md chat-md' });
  const text = String(rawMd || '').trim();
  if (!text) return box;
  try {
    box.innerHTML = DOMPurify.sanitize(marked.parse(text), PURIFY_OPTS);
  } catch {
    for (const line of text.split('\n')) {
      if (line.trim()) box.append(el('p', { class: 'chat-p' }, line));
    }
  }
  for (const a of box.querySelectorAll('a')) {
    const href = a.getAttribute('href') || '';
    if (!/^(https?:|mailto:|#|\/)/i.test(href)) { a.removeAttribute('href'); continue; }
    a.target = '_blank';
    a.rel = 'noopener';
  }
  return box;
}

const BRIEF_KINDS = ['全部', '自由时间', '早报', '晚间整理', '周回顾', '月报', '年度回顾'];
const GEN_JOBS = [
  ['morning', '写今日早报'],
  ['evening', '做晚间整理'],
  ['weekly', '写本周回顾'],
  ['monthly', '写月报'],
  ['yearly', '写年度回顾'],
];

export function createReviewBriefsView({ onAskNijika = null, onJumpDate = null } = {}) {
  let kind = '全部';
  let query = '';
  let briefs = [];
  let loaded = false;
  let disposed = false;
  let runningJob = null;
  const briefsFeed = createScopedFeed();

  const root = el('div', { class: 'sp-rev-briefs-root' });
  const runStatusHost = el('div', { class: 'sp-rev-briefs-run', hidden: true });
  const listHost = el('div', { class: 'sp-rev-briefs-list' });
  const countBadge = el('span', { class: 'sp-rev-briefs-count num' }, '');

  const searchInput = el('input', {
    type: 'search',
    class: 'sp-rev-briefs-search',
    placeholder: '搜周报、月报、自由时间手记里的关键词或日期…',
    'aria-label': '搜索阶段回顾',
  });

  const filterBar = el('div', { class: 'sp-rev-briefs-filters', role: 'group', 'aria-label': '回顾类型筛选' });
  const renderFilters = () => {
    filterBar.replaceChildren(...BRIEF_KINDS.map((k) => el('button', {
      type: 'button',
      class: `sp-rev-chip-btn${kind === k ? ' is-active' : ''}`,
      'aria-pressed': String(kind === k),
      'data-brief-kind': k,
      onclick: () => {
        if (kind === k) return;
        kind = k;
        renderFilters();
        void load();
      },
    }, k)));
  };

  async function triggerJob(jobKey, label, btn) {
    if (runningJob || disposed) return;
    runningJob = jobKey;
    btn.disabled = true;
    const orig = btn.textContent;
    btn.textContent = `${label}中…`;
    let curRunId = null;
    const msg = el('span', { class: 'sp-rev-briefs-run-msg' }, `正在${label}…`);
    const stopBtn = el('button', {
      type: 'button',
      class: 'sp-rev-link-btn',
      onclick: async () => {
        if (!curRunId) return;
        stopBtn.disabled = true;
        stopBtn.textContent = '正在停下…';
        try {
          await cancelReviewButlerRun(curRunId);
        } catch (err) {
          if (!disposed) toast(err?.message || '停止失败', 'error');
          stopBtn.disabled = false;
          stopBtn.textContent = '停下';
        }
      },
    }, '停下');
    runStatusHost.hidden = false;
    runStatusHost.replaceChildren(msg, stopBtn);

    try {
      const res = await runReviewButlerJob(jobKey);
      if (disposed) return;
      curRunId = res?.run;
      if (res?.status === 'done' || !curRunId) {
        toast(`已生成：${label}`);
        runStatusHost.hidden = true;
        await load();
        return;
      }
      for (let step = 0; step < 120; step += 1) {
        await new Promise((r) => setTimeout(r, 1500));
        if (disposed) return;
        const st = await getReviewButlerRun(curRunId);
        if (disposed) return;
        if (st?.status === 'done') {
          toast(`已生成：${label}`);
          runStatusHost.hidden = true;
          await load();
          return;
        }
        if (st?.status === 'cancelled') {
          msg.textContent = `已停下${label}。`;
          stopBtn.hidden = true;
          return;
        }
        if (st?.status === 'error' || st?.status === 'failed') {
          throw new Error(st?.error || '生成未完成');
        }
        msg.textContent = `正在${label}${'.'.repeat((step % 3) + 1)}`;
      }
      throw new Error('等待超时，稍后刷新查看');
    } catch (err) {
      if (!disposed) {
        toast(err?.message || `${label}失败`, 'error');
        runStatusHost.replaceChildren(el('span', { class: 'sp-rev-briefs-err' }, err?.message || '生成失败'));
      }
    } finally {
      runningJob = null;
      if (!disposed) {
        btn.disabled = false;
        btn.textContent = orig;
      }
    }
  }

  const genRow = el('div', { class: 'sp-rev-briefs-gen', role: 'group', 'aria-label': '立即生成阶段回顾' },
    ...GEN_JOBS.map(([jobKey, label]) => {
      const b = el('button', {
        type: 'button',
        class: 'sp-rev-chip-btn',
        'data-brief-gen': jobKey,
        onclick: () => void triggerJob(jobKey, label, b),
      }, label);
      return b;
    }));

  const searchForm = el('form', {
    class: 'sp-rev-briefs-search-form',
    onsubmit: (e) => {
      e.preventDefault();
      query = searchInput.value.trim();
      void load();
    },
  },
  searchInput,
  el('button', { type: 'submit', class: 'sp-rev-chip-btn' }, '筛选'),
  el('button', {
    type: 'button',
    class: 'sp-rev-link-btn',
    onclick: () => {
      if (!query && !searchInput.value) return;
      searchInput.value = '';
      query = '';
      void load();
    },
  }, '清除'));

  function renderCard(b) {
    const raw = b.clean_body || b.body || '';
    const mdNode = renderMakingMarkdown(raw);
    const isLong = String(raw).length > 560;
    let expanded = !isLong;
    let seen = Boolean(b.seen_at);
    const markSeenOnce = () => {
      if (seen || !b.id) return;
      seen = true;
      void markReviewBriefSeen(b.id).catch(() => {});
    };
    if (isLong) mdNode.classList.add('is-folded');
    // 仅在用户主动点击/展开/聊这篇时标记已读，避免列表初渲染时自动批量标记 seen

    const toggleBtn = isLong ? el('button', {
      type: 'button',
      class: 'sp-rev-link-btn',
      'aria-expanded': 'false',
      onclick: () => {
        expanded = !expanded;
        if (expanded) markSeenOnce();
        mdNode.classList.toggle('is-folded', !expanded);
        toggleBtn.textContent = expanded ? '收起长文' : '展开全文';
        toggleBtn.setAttribute('aria-expanded', String(expanded));
      },
    }, '展开全文') : null;

    const askPrompt = `刚读了《${b.title || b.kind}》（${b.on_date || ''}），想和你聊聊里面的细节：`;
    const askBtn = el('button', {
      type: 'button',
      class: 'sp-rev-link-btn',
      onclick: () => {
        markSeenOnce();
        if (typeof onAskNijika === 'function') {
          const title = b.title || b.kind || '简报';
          onAskNijika({
            area: '复盘',
            title,
            prompt: askPrompt,
            scope: { area: 'review', object: b.id ? `brief:${b.id}` : '' },
            focus: {
              app_label: '复盘',
              ...(b.id ? { collection: 'briefs', id: String(b.id) } : {}),
              title,
            },
            focusInput: true,
          });
        }
        else location.hash = `#/chat?ask=${encodeURIComponent(askPrompt)}`;
      },
    }, '围绕这篇聊聊 →');

    const dateBtn = b.on_date && typeof onJumpDate === 'function'
      ? el('button', {
        type: 'button',
        class: 'sp-rev-brief-date num',
        onclick: () => onJumpDate(b.on_date),
      }, b.on_date)
      : el('span', { class: 'sp-rev-brief-date num' }, b.on_date || '');

    return el('article', {
      class: `sp-rev-brief-item${b.is_making ? ' is-making' : ''}`,
      'data-brief-id': String(b.id || ''),
      onclick: (e) => {
        markSeenOnce();
        const badge = e.currentTarget?.querySelector('.sp-rev-brief-unread');
        if (badge) badge.remove();
      },
    },
      el('header', { class: 'sp-rev-brief-head' },
        el('span', { class: 'sp-rev-brief-kind' }, b.is_making ? '自由时间' : (b.kind || '回顾')),
        dateBtn,
        !seen ? el('span', { class: 'sp-rev-brief-unread' }, '未读') : null,
      ),
      el('h3', { class: 'sp-rev-brief-title' }, b.title || `${b.on_date || ''} ${b.kind || '阶段回顾'}`),
      mdNode,
      Array.isArray(b.meta_lines) && b.meta_lines.length
        ? el('details', { class: 'sp-rev-brief-meta' },
          el('summary', {}, '背景附注'),
          el('ul', {}, ...b.meta_lines.map((ln) => el('li', {}, ln))))
        : null,
      el('footer', { class: 'sp-rev-brief-foot' }, toggleBtn, askBtn));
  }

  function renderList() {
    countBadge.textContent = briefs.length ? `${briefs.length} 份` : '';
    if (!briefs.length) {
      listHost.replaceChildren(el('p', { class: 'sp-rev-empty-hint' }, '没找到匹配的回顾或手记。'));
      return;
    }
    listHost.replaceChildren(...briefs.map(renderCard));
  }

  async function load() {
    if (disposed) return;
    listHost.replaceChildren(el('p', { class: 'sp-rev-empty-hint' }, '正在读取阶段回顾…'));
    const res = await briefsFeed.run(`${kind}:${query}`, ({ signal }) => fetchReviewBriefs({ kind, q: query, limit: 60, signal }));
    if (disposed || res.stale) return;
    if (!res.ok) {
      listHost.replaceChildren(el('p', { class: 'sp-rev-briefs-err' }, res.error?.message || '读取阶段回顾失败'));
      return;
    }
    briefs = Array.isArray(res.data?.briefs) ? res.data.briefs : [];
    loaded = true;
    renderList();
  }

  renderFilters();
  root.append(
    el('div', { class: 'sp-rev-briefs-top' },
      el('div', { class: 'sp-rev-briefs-heading' },
        el('h2', {}, '阶段回顾与手记'),
        countBadge),
      genRow),
    runStatusHost,
    el('div', { class: 'sp-rev-briefs-controls' }, filterBar, searchForm),
    listHost,
  );

  return {
    root,
    ensureLoaded() {
      if (!loaded) void load();
    },
    refresh() {
      void load();
    },
    dispose() {
      disposed = true;
      briefsFeed.dispose();
    },
  };
}
