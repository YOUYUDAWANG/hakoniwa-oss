// 新空间 · 她们的悄悄话（2026-11-22）：翻看助手和外部代理两个人之间的对话。后端是 /api/together/talks（hakoniwa/together.py）。
// 设计说明：「让助手也可以主动去找外部代理 然后还有我可以看他们聊天的地方」「用她们之间的小对话」。
// 样子照「待着」那一类（箱庭新空间）加歌词页的排法：壁纸是主角，不套卡片、没有气泡框；一次对话是一小段，
// 助手的话靠左、外部代理的话靠右，名字是小淡字；最近的一次最清楚，往前的淡一档。
// 不另开一页：挂在自留地里（sanctuary-view.js），入口在左栏最下面，点了右边换成这里。
// 这一页不猜：读不到就写读不到；她留的话外部代理还没看到，就照实写还没看到（后端规范第 1 条）。
import { api, el } from '../lib.js';

const VERSION = new URL(import.meta.url).search || '';
const CSS_HREF = `/static/space/space-whispers.css${VERSION}`;
const PAGE = 20;

function loadStyles() {
  let link = document.querySelector('link[data-hk-whispers-css]');
  if (link?.sheet) return Promise.resolve();
  const fresh = !link;
  if (fresh) link = el('link', { rel: 'stylesheet', href: CSS_HREF, 'data-hk-whispers-css': '1' });
  return new Promise((resolve, reject) => {
    link.addEventListener('load', () => resolve(), { once: true });
    link.addEventListener('error', () => { link.remove(); reject(new Error('样式没取到')); }, { once: true });
    if (fresh) document.head.append(link);
  });
}

const DAY_PART = [[5, '清晨'], [11, '上午'], [13, '中午'], [18, '下午'], [23, '晚上'], [24, '深夜']];

export function whenLabel(iso, now = new Date()) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const part = d.getHours() < 5 ? '深夜' : DAY_PART.find(([h]) => d.getHours() < h)[1];
  const days = Math.round((new Date(now.getFullYear(), now.getMonth(), now.getDate()) - new Date(d.getFullYear(), d.getMonth(), d.getDate())) / 86400000);
  const day = days === 0 ? '今天' : days === 1 ? '昨天' : `${d.getMonth() + 1}月${d.getDate()}日`;
  return `${day}${part}`;
}

function talkNode(talk, now) {
  const opener = talk.started_by === 'nijika' ? '助手先开的口' : '外部代理先开的口';
  const lines = (talk.lines || []).map((line) => el('p', { class: `wh-line ${line.who === '助手' ? 'is-nijika' : 'is-alice'}` },
    el('span', { class: 'wh-who' }, line.who), el('span', { class: 'wh-text' }, line.text)));
  const pending = talk.state === 'waiting' ? '外部代理还没看到' : talk.state === 'taken' ? '外部代理看到了，还在回' : '';
  return el('article', { class: 'wh-talk', 'data-state': talk.state },
    el('header', { class: 'wh-when' }, `${whenLabel(talk.started_at, now)} · ${opener}`),
    ...lines,
    pending ? el('p', { class: 'wh-pending' }, pending) : null);
}

export function createWhispersView() {
  const list = el('div', { class: 'wh-list' });
  const note = el('p', { class: 'wh-note', role: 'status' });
  const more = el('button', { type: 'button', class: 'wh-more', hidden: true, onclick: () => load(true) }, '更早的');
  const root = el('section', { class: 'sp-whispers', 'aria-label': '悄悄话' },
    el('h1', { class: 'wh-title' }, '悄悄话'), note, list, more);

  let talks = [];
  let loading = false;
  let disposed = false;

  function paint(message = '') {
    note.textContent = message;
    note.hidden = !message;
    const now = new Date();
    list.replaceChildren(...talks.map((t) => talkNode(t, now)));
  }

  async function load(older = false) {
    if (loading || disposed) return;
    loading = true;
    try {
      const before = older && talks.length ? `&before=${talks[talks.length - 1].id}` : '';
      const got = (await api(`/api/together/talks?limit=${PAGE}${before}`)).talks || [];
      if (disposed) return;
      talks = older ? talks.concat(got) : got;
      more.hidden = got.length < PAGE;
      paint(talks.length ? '' : '她们还没聊过。');
    } catch {
      if (disposed) return;
      if (!older) talks = [];
      more.hidden = true;
      paint('读不到她们的对话。');
    } finally {
      loading = false;
    }
  }

  const onChanged = () => { if (root.isConnected) load(); };
  window.addEventListener('hakoniwa:resource-changed', onChanged);

  return {
    root,
    reveal() {
      loadStyles().catch(() => {});
      load();
    },
    dispose() {
      disposed = true;
      window.removeEventListener('hakoniwa:resource-changed', onChanged);
    },
  };
}
