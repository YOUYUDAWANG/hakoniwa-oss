// 回顾：早报、晚间整理、周回顾、月报、年度回顾，以及助手 agent_host_15 自由时间制物与深研手记阅读台。
import { el, api, render, toast } from '../lib.js';
import { marked } from '../vendor/marked.esm.js';
import DOMPurify from '../vendor/purify.es.js';
import { briefCard, waitRun } from './butler.js';

const KINDS = ['全部', '自由时间', '早报', '晚间整理', '周回顾', '月报', '年度回顾'];
const GEN_JOBS = [
  ['morning', '写今日早报'],
  ['evening', '做晚间整理'],
  ['weekly', '写本周回顾'],
  ['monthly', '写月报'],
  ['yearly', '写年度回顾'],
];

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

export function makingArticleCard(b) {
  const raw = b.clean_body || b.body || '';
  const mdBody = renderMakingMarkdown(raw);
  const isLong = String(raw).length > 640;
  let expanded = !isLong;
  let markedSeen = Boolean(b.seen_at);
  const markSeenOnce = () => {
    if (markedSeen || !b.id) return;
    markedSeen = true;
    api(`/api/briefs/${b.id}/seen`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }).catch(() => {});
  };
  if (isLong) mdBody.classList.add('is-folded');
  // 仅在用户主动点击/展开/围绕这篇聊聊时标已读，避免列表初渲染时批量 POST /seen
  const toggleBtn = isLong ? el('button', {
    type: 'button',
    class: 'btn quiet sm',
    'aria-expanded': 'false',
    onclick: () => {
      expanded = !expanded;
      if (expanded) markSeenOnce();
      mdBody.classList.toggle('is-folded', !expanded);
      toggleBtn.textContent = expanded ? '收起长文' : '展开读全文';
      toggleBtn.setAttribute('aria-expanded', String(expanded));
    },
  }, '展开读全文') : null;

  const askHref = `#/chat?ask=${encodeURIComponent(`刚读了你写的《${b.title}》（${b.on_date}），想和你聊聊里面的细节：`)}`;
  return el('article', { class: 'brief panel-card is-making-article', 'data-brief-id': b.id, onclick: markSeenOnce },
    el('header', { class: 'os-making-article-head' },
      el('div', { class: 'os-making-article-badges' },
        el('span', { class: 'pill gold' }, b.kind || '自由时间制物'),
        el('span', { class: 'meta num' }, b.on_date),
        null),
      el('h3', { class: 'os-making-article-title' }, b.title)),
    mdBody,
    Array.isArray(b.meta_lines) && b.meta_lines.length
      ? el('details', { class: 'os-making-meta-fold' },
        el('summary', {}, '查看底稿背景与关联编号'),
        el('ul', {}, b.meta_lines.map((ln) => el('li', {}, ln))))
      : null,
    el('footer', { class: 'card-acts os-making-article-foot' },
      toggleBtn,
      el('a', { class: 'btn ghost sm', href: askHref, onclick: markSeenOnce }, '围绕这篇和她聊聊 ›')));
}

export default async function reviews(host, kind = '全部', q = '') {
  const qs = new URLSearchParams({ limit: '60' });
  if (kind !== '全部') qs.set('kind', kind);
  if (q.trim()) qs.set('q', q.trim());
  const j = await api(`/api/briefs?${qs.toString()}`);
  const reload = () => reviews(host, kind, q);

  const runOut = el('div', {});
  const genBar = el('div', { class: 'prompt-chips reviews-gen-row', role: 'group', 'aria-label': '现在生成' },
    ...GEN_JOBS.map(([jobKey, label]) => {
      const btn = el('button', { type: 'button', class: 'prompt-chip', onclick: async () => {
        btn.disabled = true;
        const orig = btn.textContent;
        btn.textContent = `${orig}中…`;
        let curRun = null;
        const stopBtn = el('button', { class: 'btn quiet sm', type: 'button', onclick: async () => {
          stopBtn.disabled = true; stopBtn.textContent = '正在停下…';
          try { await api(`/api/butler/runs/${curRun}/cancel`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }); } catch (e) { stopBtn.textContent = e.message; }
        } }, '停下');
        try {
          const { run } = await api('/api/butler/run', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ job: jobKey }),
          });
          curRun = run;
          const waitMsg = el('span', {}, `管家正在${orig}…`);
          runOut.replaceChildren(el('div', { class: 'ask-reply', style: 'margin-bottom:12px' }, el('div', { class: 'card-acts', style: 'margin-top:0' }, waitMsg, stopBtn)));
          const r = await waitRun(run, (n) => { waitMsg.textContent = `管家正在${orig}${'.'.repeat((n % 3) + 1)}`; });
          if (r.status === 'cancelled') {
            runOut.replaceChildren(el('p', { class: 'meta', style: 'margin-bottom:10px' }, `已停下${orig}。`));
          } else if (r.status !== 'done') {
            throw new Error(r.error || '生成未完成');
          } else {
            toast(`已生成：${orig}`);
            reload();
          }
        } catch (e) {
          toast(e.message, 'error');
          runOut.replaceChildren(el('p', { class: 'error', style: 'margin-bottom:10px' }, e.message));
        } finally {
          btn.disabled = false;
          btn.textContent = orig;
        }
      } }, label);
      return btn;
    }));

  const searchInput = el('input', {
    type: 'search',
    value: q,
    placeholder: '在历史回顾与自由时间长文里搜关键词、项目名、目标或日期…',
    'aria-label': '搜索历史回顾',
    style: 'flex:1;min-width:200px',
  });
  const searchForm = el('form', {
    class: 'card-free',
    style: 'flex:0 0 auto;margin:4px 0 12px;display:flex;gap:8px;align-items:center',
    onsubmit: (e) => { e.preventDefault(); reviews(host, kind, searchInput.value); },
  },
  searchInput,
  el('button', { class: 'btn quiet sm', type: 'submit' }, '筛选'),
  q ? el('button', { class: 'btn ghost sm', type: 'button', onclick: () => reviews(host, kind, '') }, '清除') : null);

  const makingCount = j.briefs.filter((b) => b.is_making).length;
  const reviewsBanner = el('div', { class: 'panel-card nijika-companion-banner reviews-banner', style: 'margin-bottom:14px' },
    el('div', { class: 'companion-scene-art companion-only', 'aria-hidden': 'true' },
      el('img', { src: '/static/icon.svg', alt: '', loading: 'lazy' })),
    el('div', { class: 'companion-main' },
      el('div', { class: 'nijika-ribbon-tag companion-only' },
        el('span', {}, '🕯️ 台灯阅读角 · 阶段复盘与书房制物'),
        el('img', { class: 'subpage-mini-chibi', src: '/static/icon.svg', alt: '', width: 48, height: 34, loading: 'lazy' }),
        el('img', { class: 'subpage-mini-sticker', src: '/static/icon.svg', alt: '', width: 40, height: 28, loading: 'lazy' })),
      el('p', { class: 'q-title', style: 'font-size:15.5px' }, '把走过的每一段路与自由时间写下的手记装订成册 ♪'),
      el('p', { class: 'q-sub' }, `当前共 ${j.briefs.length} 份记录（含 ${makingCount} 篇自由时间制物与手记）· 可检索对照或安静阅读全文。`)),
    el('img', { class: 'companion-chibi-sub companion-only', src: '/static/icon.svg', alt: '', width: 72, height: 72, loading: 'lazy' }),
    el('img', { class: 'companion-sprite', src: '/static/icon.svg', alt: '', width: 138, height: 152, loading: 'lazy' }));

  render(host,
    el('div', { class: 'head' }, el('h1', {}, '回顾与阅读台'), el('span', { class: 'chip num' }, `${j.briefs.length} 份`)),
    reviewsBanner,
    genBar,
    runOut,
    el('div', { class: 'subtabs', role: 'tablist', style: 'flex:0 0 auto;margin-bottom:8px' }, KINDS.map((k) => el('button', {
      type: 'button',
      role: 'tab',
      'aria-selected': k === kind ? 'true' : 'false',
      class: k === kind ? 'on' : null,
      onclick: () => reviews(host, k, searchInput.value),
    }, k))),
    searchForm,
    j.briefs.length
      ? el('div', { class: 'briefs reviews-binder-spread' }, j.briefs.map((b) => (b.is_making ? makingArticleCard(b) : briefCard(b, null, reload))))
      : el('div', { class: 'panel-card' }, el('p', { class: 'hint' }, '暂无匹配的简报或自由时间制物记录。')));
}
