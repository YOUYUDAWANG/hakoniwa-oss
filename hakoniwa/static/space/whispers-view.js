// 新空间 · 她们的悄悄话（2026-11-22）：翻看虹夏和爱丽丝两个人之间的对话。后端是 /api/together/talks（hakoniwa/together.py）。
// 设计约定：「让虹夏也可以主动去找爱丽丝 然后还有我可以看他们聊天的地方」「用她们之间的小对话」。
// 样子照「待着」那一类（箱庭新空间）加歌词页的排法：壁纸是主角，不套卡片、没有气泡框；一次对话是一小段，
// 虹夏的话靠左、爱丽丝的话靠右，名字是小淡字；最近的一次最清楚，往前的淡一档。
// 不另开一页：挂在自留地里（sanctuary-view.js），入口在左栏最下面，点了右边换成这里。
// 这一页不猜：读不到就写读不到；她留的话爱丽丝还没看到，就照实写还没看到（后端规范第 1 条）。
import { api, el } from '../lib.js';
import { ensureCss } from './space-loader.js';

const PAGE = 20;
const loadStyles = () => ensureCss('/static/space/space-whispers.css', { marker: 'data-hk-whispers-css', required: true });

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
  const opener = talk.started_by === 'nijika' ? '小夏先开的口' : '爱丽丝先开的口';
  const lines = (talk.lines || []).map((line) => {
    const isHer = line.who === '虹夏' || line.who === '小夏';
    return el('p', { class: `wh-line ${isHer ? 'is-nijika' : 'is-alice'}` },
      el('span', { class: 'wh-who' }, isHer ? '小夏' : line.who), el('span', { class: 'wh-text' }, line.text));
  });
  const pending = talk.state === 'waiting' ? '爱丽丝还没看到' : talk.state === 'taken' ? '爱丽丝看到了，还在回' : '';
  const title = `${whenLabel(talk.started_at, now)} · ${opener}`;
  return el('article', { class: 'wh-talk', 'data-talk-id': talk.id, 'data-state': talk.state, tabindex: -1, 'aria-label': title },
    el('header', { class: 'wh-when' }, title),
    ...lines,
    pending ? el('p', { class: 'wh-pending' }, pending) : null);
}

export function createWhispersView() {
  const list = el('div', { class: 'wh-list' });
  const note = el('p', { class: 'wh-note', role: 'status', tabindex: -1, hidden: true });
  const more = el('button', { type: 'button', class: 'wh-more', hidden: true,
    onclick: () => { void load(action === 'older'); } }, '更早的');
  const root = el('section', { class: 'sp-whispers', 'aria-label': '悄悄话' },
    el('h1', { class: 'wh-title' }, '悄悄话'), list, note, more);

  let before = null;
  let action = null;
  let loading = false;
  let disposed = false;
  const renderKey = new WeakMap();

  function paint(talks, older) {
    const current = new Map(Array.from(list.children, node => [node.dataset.talkId, node]));
    const last = talks.at(-1);
    // Keep only a continuous already-read tail. A disjoint latest page may
    // have a gap; never silently join it to previously read entries.
    const keepTail = !older && talks.length === PAGE
      && talks.some(talk => current.has(String(talk.id)));
    const tail = keepTail ? Array.from(current.values())
      .filter(node => Number(node.dataset.talkId) < last.id) : [];
    const now = new Date();
    const active = document.activeElement;
    let restore = null;
    const items = talks.map(talk => {
      const key = JSON.stringify([whenLabel(talk.started_at, now), talk.started_by, talk.state, talk.lines]);
      const old = current.get(String(talk.id));
      if (old && renderKey.get(old) === key) return old;
      const node = talkNode(talk, now);
      renderKey.set(node, key);
      if (old && old === active) restore = node;
      return node;
    });
    if (older) {
      list.append(...items);
    } else {
      const next = [...items, ...tail];
      const retained = new Set(next);
      for (const node of current.values()) if (!retained.has(node)) node.remove();
      let cursor = list.firstElementChild;
      for (const node of next) {
        if (node === cursor) cursor = cursor.nextElementSibling;
        else list.insertBefore(node, cursor);
      }
      if (restore && document.activeElement === document.body) restore.focus({ preventScroll: true });
    }
    if (!tail.length) before = talks.length === PAGE ? last.id : null;
    return items;
  }

  function feedback(message, next, label = '更早的') {
    note.textContent = message;
    note.hidden = !message;
    action = next;
    more.textContent = label;
    more.hidden = !next;
  }

  async function load(older = false) {
    if (loading || disposed || (older && before == null)) return;
    loading = true;
    more.setAttribute('aria-disabled', 'true');
    if (!list.childElementCount) { note.textContent = '正在读取悄悄话…'; note.hidden = false; }
    const params = new URLSearchParams({ limit: PAGE });
    if (older) params.set('before', before);
    try {
      const { talks } = await api(`/api/together/talks?${params}`);
      if (disposed) return;
      if (!Array.isArray(talks)) throw new Error('Unexpected talks');
      const keepReading = document.activeElement === more;
      const items = paint(talks, older);
      feedback(list.childElementCount ? '' : '她们还没聊过。', before == null ? null : 'older');
      if (keepReading && (older || more.hidden)) {
        (items[0] || list.lastElementChild || note).focus();
      }
    } catch (err) {
      if (disposed) return;
      if (err?.status === 401 || err?.status === 403) {
        const needsFocus = root.contains(document.activeElement);
        before = null;
        list.replaceChildren();
        feedback('当前不能查看悄悄话。', null);
        if (needsFocus) note.focus();
      } else if (older) {
        feedback('没能读到更早的记录。', 'older', '重试更早的');
      } else {
        feedback(list.childElementCount ? '暂时无法刷新，保留上次读到的记录。' : '没能读到悄悄话。', 'reload', '重试读取');
      }
    } finally {
      loading = false;
      more.removeAttribute('aria-disabled');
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
