// 工坊产物页（2026-12-13，kettu 移植清单第 3 项）：agent 交出的网页、图片、文档，按项目或会话归档，按版本查看。
// 数据来自 /api/workshop/artifacts（后端 hakoniwa/workshop_artifacts.py）；读不到就写读不到，不拿假数据垫。
// 网页和 SVG 在 sandbox iframe 里开（不带 allow-same-origin），后端原件接口另有 CSP sandbox 头，两道都在。

import { api, el, post, toast } from '../lib.js';
import { isImeProtected } from './overlay-primitives.js';
import { isFixtureMode } from './space-api.js';
import { isImeEvent } from './space-back.js';

const BASE = '/api/workshop/artifacts';
const STYLE_ID = 'hk-wa-style';
const STYLE = `
.sp-wa{position:fixed;inset:0;z-index:65;display:flex;flex-direction:column;background:var(--sp-surface-0,#17130f);color:var(--sp-ink-1,#fffdf8)}
.sp-wa-head{display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:12px 16px;border-bottom:1px solid var(--sp-line,rgba(255,248,235,.12))}
.sp-wa-head h2{margin:0 12px 0 0;font-size:16px;font-weight:600}
.sp-wa-head input,.sp-wa-head select{font:inherit;font-size:13px;padding:5px 8px;border-radius:8px;border:1px solid var(--sp-line,rgba(255,248,235,.18));background:transparent;color:inherit}
.sp-wa-head input{flex:1 1 160px;min-width:120px}
.sp-wa-btn{font:inherit;font-size:13px;padding:5px 10px;border-radius:8px;border:1px solid var(--sp-line,rgba(255,248,235,.18));background:transparent;color:inherit;cursor:pointer}
.sp-wa-btn[aria-pressed="true"]{background:var(--sp-accent-soft,rgba(255,196,132,.2))}
.sp-wa-meta{font-size:12px;color:var(--sp-ink-3,rgba(255,248,235,.64));padding:6px 16px}
.sp-wa-body{flex:1;overflow:auto;padding:0 16px 24px}
.sp-wa-body.is-viewing{display:flex;flex-direction:column;padding:0;overflow:hidden}
.sp-wa-group h3{font-size:13px;font-weight:600;margin:16px 0 8px;color:var(--sp-ink-2,rgba(255,250,240,.84))}
.sp-wa-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:8px}
.sp-wa-card{text-align:left;font:inherit;color:inherit;padding:10px 12px;border-radius:10px;border:1px solid var(--sp-line,rgba(255,248,235,.12));background:var(--sp-surface-1,rgba(255,248,235,.04));cursor:pointer}
.sp-wa-card b{display:block;font-size:14px;font-weight:600;margin-bottom:4px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sp-wa-card span{font-size:12px;color:var(--sp-ink-3,rgba(255,248,235,.64))}
.sp-wa-empty{padding:24px 0;color:var(--sp-ink-3,rgba(255,248,235,.64))}
.sp-wa-viewer{flex:1;display:flex;min-height:0}
.sp-wa-versions{width:200px;flex:none;overflow:auto;border-right:1px solid var(--sp-line,rgba(255,248,235,.12));padding:8px}
.sp-wa-versions button{display:block;width:100%;text-align:left;font:inherit;font-size:12px;color:inherit;background:transparent;border:0;border-radius:8px;padding:6px 8px;cursor:pointer}
.sp-wa-versions button[aria-current="true"]{background:var(--sp-accent-soft,rgba(255,196,132,.2))}
.sp-wa-stage{flex:1;min-width:0;display:flex;align-items:stretch;justify-content:center;overflow:auto;background:#fff}
.sp-wa-stage iframe{flex:1;border:0;background:#fff}
.sp-wa-stage img{max-width:100%;max-height:100%;object-fit:contain;align-self:center}
.sp-wa-stage pre{flex:1;margin:0;padding:16px;white-space:pre-wrap;color:#1c1b19;font-size:13px}
@media (max-width:640px){.sp-wa-viewer{flex-direction:column}.sp-wa-versions{width:auto;max-height:120px;border-right:0;border-bottom:1px solid var(--sp-line,rgba(255,248,235,.12))}}
`;

function ensureStyle() {
  if (document.getElementById(STYLE_ID)) return;
  document.head.append(el('style', { id: STYLE_ID }, STYLE));
}

export function rawUrl(id, version) {
  return `${BASE}/${encodeURIComponent(id)}/versions/${encodeURIComponent(version)}/raw`;
}

export function listUrl({ q = '', kind = '', group = 'project', archived = false } = {}) {
  const p = new URLSearchParams({ group });
  if (q) p.set('q', q);
  if (kind) p.set('kind', kind);
  if (archived) p.set('archived', '1');
  return `${BASE}?${p}`;
}

function formatSize(n) {
  if (n >= 1048576) return `${(n / 1048576).toFixed(1)} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${n} B`;
}

// 一个版本在查看区里怎么开：网页和 SVG 进沙箱 iframe，图片用 img，PDF 用不带脚本权限的 iframe，文本取回来放 pre。
export function renderVersion(stage, item, version) {
  const url = rawUrl(item.id, version.version);
  stage.replaceChildren();
  if (item.kind === 'html' || item.kind === 'svg') {
    stage.append(el('iframe', { src: url, sandbox: 'allow-scripts', referrerpolicy: 'no-referrer', title: item.title }));
  } else if (item.kind === 'image') {
    stage.append(el('img', { src: url, alt: item.title }));
  } else if (item.kind === 'pdf') {
    stage.append(el('iframe', { src: url, title: item.title }));
  } else {
    const pre = el('pre', {}, '正在读…');
    stage.append(pre);
    fetch(url, { credentials: 'same-origin' })
      .then((r) => (r.ok ? r.text() : Promise.reject(new Error(`读不到这一版（${r.status}）`))))
      .then((t) => { pre.textContent = t; })
      .catch((e) => { pre.textContent = e.message || '读不到这一版'; });
  }
}

export function openWorkshopArtifacts({ initialQuery = '' } = {}) {
  ensureStyle();
  const state = { q: initialQuery, kind: '', group: 'project', archived: false, seq: 0 };
  const search = el('input', { type: 'search', placeholder: '搜标题或项目', value: initialQuery, 'aria-label': '搜产物' });
  const kindSel = el('select', { 'aria-label': '按种类筛' }, el('option', { value: '' }, '全部种类'));
  const groupBtns = ['project', 'thread'].map((g) => el('button', {
    type: 'button', class: 'sp-wa-btn', 'aria-pressed': String(g === state.group),
    onclick: () => { state.group = g; groupBtns.forEach((b, i) => b.setAttribute('aria-pressed', String(['project', 'thread'][i] === g))); void load(); },
  }, g === 'project' ? '按项目' : '按会话'));
  const archivedBtn = el('button', {
    type: 'button', class: 'sp-wa-btn', 'aria-pressed': 'false',
    onclick: () => { state.archived = !state.archived; archivedBtn.setAttribute('aria-pressed', String(state.archived)); void load(); },
  }, '含已归档');
  const closeBtn = el('button', { type: 'button', class: 'sp-wa-btn', onclick: () => close() }, '关闭');
  const meta = el('div', { class: 'sp-wa-meta', role: 'status' });
  const body = el('div', { class: 'sp-wa-body' });
  const root = el('section', { class: 'sp-wa', role: 'dialog', 'aria-modal': 'true', 'aria-label': '工坊产物' },
    el('div', { class: 'sp-wa-head' }, el('h2', {}, '产物'), search, kindSel, ...groupBtns, archivedBtn, closeBtn),
    meta, body);

  let debounce = 0;
  search.addEventListener('input', () => {
    clearTimeout(debounce);
    debounce = setTimeout(() => { state.q = search.value.trim(); void load(); }, 250);
  });
  kindSel.addEventListener('change', () => { state.kind = kindSel.value; void load(); });
  const onKey = (ev) => {
    if (ev.key === 'Escape' && !isImeEvent(ev) && !isImeProtected(ev)) {
      ev.preventDefault();
      ev.stopImmediatePropagation();
      close();
    }
  };
  document.addEventListener('keydown', onKey);

  function close() {
    document.removeEventListener('keydown', onKey);
    root.remove();
  }
  root.__hkCloseArtifacts = close;

  async function load() {
    const seq = ++state.seq;
    body.classList.remove('is-viewing');
    if (isFixtureMode()) {
      meta.textContent = '';
      body.replaceChildren(el('p', { class: 'sp-wa-empty' }, '产物页读不到：现在是演示数据模式，没有连箱庭。'));
      return;
    }
    meta.textContent = '正在读…';
    let data;
    try {
      data = await api(listUrl(state));
    } catch (e) {
      if (seq !== state.seq) return;
      meta.textContent = '';
      body.replaceChildren(el('p', { class: 'sp-wa-empty' }, `产物页读不到：${e.message || '接口没有回应'}`));
      return;
    }
    if (seq !== state.seq) return;
    if (kindSel.options.length === 1) {
      for (const k of data.kinds || []) kindSel.append(el('option', { value: k.kind }, k.label));
    }
    const when = data.sampled_at ? new Date(data.sampled_at).toLocaleTimeString() : '';
    meta.textContent = `${data.count} 份${data.count >= data.truncated_at ? `（只列最近 ${data.truncated_at} 份）` : ''}${when ? ` · ${when} 读的` : ''}`;
    if (!data.groups?.length) {
      body.replaceChildren(el('p', { class: 'sp-wa-empty' }, state.q || state.kind ? '没有符合条件的产物。' : '还没有 agent 交过产物。'));
      return;
    }
    body.replaceChildren(...data.groups.map((g) => el('div', { class: 'sp-wa-group' },
      el('h3', {}, `${g.label} · ${g.items.length}`),
      el('div', { class: 'sp-wa-grid' }, ...g.items.map((it) => el('button', {
        type: 'button', class: 'sp-wa-card', onclick: () => void openItem(it.id),
      }, el('b', {}, it.title), el('span', {}, `${it.kind_label} · 第 ${it.latest_version} 版 · ${it.updated_ago}${it.archived ? ' · 已归档' : ''}`)))))));
  }

  async function openItem(id) {
    let item;
    try {
      item = await api(`${BASE}/${encodeURIComponent(id)}`);
    } catch (e) {
      toast(`打不开这份产物：${e.message || '接口没有回应'}`, 'error');
      return;
    }
    const stage = el('div', { class: 'sp-wa-stage' });
    const versionBtns = item.versions.map((v) => el('button', {
      type: 'button', 'aria-current': 'false', title: v.note || '',
      onclick: () => pick(v),
    }, `第 ${v.version} 版 · ${formatSize(v.size)}`, v.note ? el('div', {}, v.note) : null));
    const pick = (v) => {
      versionBtns.forEach((b, i) => b.setAttribute('aria-current', String(item.versions[i] === v)));
      renderVersion(stage, item, v);
    };
    const back = el('button', { type: 'button', class: 'sp-wa-btn', onclick: () => { void load(); } }, '返回列表');
    const archiveBtn = el('button', {
      type: 'button', class: 'sp-wa-btn',
      onclick: async () => {
        try {
          await post(`${BASE}/${encodeURIComponent(item.id)}/archive`, { archived: !item.archived });
          toast(item.archived ? '已取消归档' : '已归档');
          void load();
        } catch (e) { toast(`没改成：${e.message || '接口没有回应'}`, 'error'); }
      },
    }, item.archived ? '取消归档' : '归档');
    meta.textContent = `${item.kind_label} · ${item.project || '没写项目'} · 交的人：${item.created_by}`;
    body.classList.add('is-viewing');
    body.replaceChildren(
      el('div', { class: 'sp-wa-head' }, back, el('h2', {}, item.title), archiveBtn),
      el('div', { class: 'sp-wa-viewer' }, el('div', { class: 'sp-wa-versions' }, ...versionBtns), stage));
    if (item.versions.length) pick(item.versions[0]);
  }

  document.body.append(root);
  search.focus();
  void load();
  return { root, close, reload: load };
}
