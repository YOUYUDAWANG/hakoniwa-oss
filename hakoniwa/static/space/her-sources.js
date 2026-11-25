// 设置里「她连着什么」（计划阶段 3.1，对应 Grok Bot 的「连接应用」）：箱庭采集的每一样数据一行，
// 写最近更新到什么时候、正常还是旧了、没接上的话怎么接。数据来自登记表（GET /api/sources，hakoniwa/data_sources.py）。
// 一行一件事、不套卡片（user-taste 样板 2 的排法，放在新空间的设置里）；状态只用字和低饱和的颜色。
import { el, api } from '../lib.js';

const STATE = {
  ok: { word: '正常', cls: 'is-ok' },
  stale: { word: '旧了', cls: 'is-stale' },
  empty: { word: '没有数据', cls: 'is-empty' },
  unknown: { word: '读不到', cls: 'is-empty' },
};

export function agoText(iso, now = Date.now()) {
  if (!iso) return '';
  const t = Date.parse(iso);
  if (!Number.isFinite(t)) return '';
  const s = Math.max(0, (now - t) / 1000);
  if (s < 90) return '刚刚';
  if (s < 3600) return `${Math.round(s / 60)} 分钟前`;
  if (s < 86400) return `${Math.round(s / 3600)} 小时前`;
  const days = Math.round(s / 86400);
  if (days < 30) return `${days} 天前`;
  const d = new Date(t);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

export function summaryLine(sources) {
  const n = sources.length;
  const stale = sources.filter((s) => s.state === 'stale').length;
  const empty = sources.filter((s) => s.state === 'empty' || s.state === 'unknown').length;
  return [`连着 ${n} 样`, stale ? `${stale} 样旧了` : '', empty ? `${empty} 样没有数据` : ''].filter(Boolean).join(' · ');
}

function row(s, now) {
  const st = STATE[s.state] || STATE.unknown;
  const when = agoText(s.latest_at, now);
  const showHow = (s.state === 'stale' || s.state === 'empty') && s.how && s.how !== s.cadence;
  const sub = [s.cadence, s.not_for_her ? `禁止读取：${s.not_for_her}` : '',
    showHow ? `怎么接：${s.how}` : ''].filter(Boolean).join(' · ');
  return el('li', { class: 'sp-src-row', 'data-key': s.key },
    el('div', { class: 'sp-src-main' },
      el('span', { class: 'sp-src-name' }, s.label),
      el('span', { class: 'sp-src-sub' }, sub)),
    el('div', { class: 'sp-src-state' },
      el('span', { class: `sp-src-word ${st.cls}` }, st.word),
      when ? el('span', { class: 'sp-src-when', title: s.latest_at || '' }, when) : null));
}

/** 设置里的一页。loadImpl 测试时换掉；超过 8 项时默认展示全部异常 + 前 6 条正常，可展开全部 */
export function renderHerSources({ loadImpl = () => api('/api/sources'), heading = '数据连接', collapseAfter = 6 } = {}) {
  const head = el('p', { class: 'sp-src-head' }, '正在检查数据连接…');
  const list = el('ul', { class: 'sp-src-list' });
  const moreWrap = el('div', { class: 'sp-src-more' });
  let expanded = false;
  let cached = [];
  const root = el('div', { class: 'sp-src' },
    heading ? el('h2', {}, heading) : null,
    head,
    list,
    moreWrap,
    el('p', { class: 'hint' }, '标了「禁止读取」的不会提供给对话。「旧了」指比平时更新得晚。'));

  const paint = () => {
    const now = Date.now();
    const abnormal = cached.filter((s) => s.state !== 'ok');
    const normal = cached.filter((s) => s.state === 'ok');
    const needFold = !expanded && collapseAfter > 0 && cached.length > collapseAfter + 2 && normal.length > collapseAfter;
    const shown = needFold ? [...abnormal, ...normal.slice(0, collapseAfter)] : cached;
    list.replaceChildren(...shown.map((s) => row(s, now)));
    if (needFold) {
      const hiddenCount = cached.length - shown.length;
      moreWrap.replaceChildren(el('button', {
        type: 'button', class: 'sp-set-pill-btn',
        onclick: () => { expanded = true; paint(); },
      }, `展开其余 ${hiddenCount} 项正常连接`));
    } else if (expanded && cached.length > collapseAfter + 2 && normal.length > collapseAfter) {
      moreWrap.replaceChildren(el('button', {
        type: 'button', class: 'sp-set-pill-btn',
        onclick: () => { expanded = false; paint(); },
      }, '收起正常连接'));
    } else {
      moreWrap.replaceChildren();
    }
  };

  const load = async () => {
    try {
      const { sources = [] } = await loadImpl();
      head.textContent = summaryLine(sources);
      const rank = { stale: 0, empty: 1, unknown: 1, ok: 2 };
      cached = [...sources].sort((a, b) => (rank[a.state] ?? 2) - (rank[b.state] ?? 2));
      paint();
    } catch (err) {
      head.textContent = `读不到：${err?.message || '网络断了'}`;
      moreWrap.replaceChildren();
      list.replaceChildren(el('li', {}, el('button', { type: 'button', class: 'btn quiet', onclick: load }, '再试一次')));
    }
  };
  load();
  return root;
}
