import { api, el } from '../lib.js';
import { spIcon } from './space-icons.js';

const groups = [
  ['decision', '等你决定'], ['queue', '还没接单'], ['issues', '需要核对'],
  ['active', '正在办'], ['results', '最近交付'],
];
const button = (label, onclick, cls = '', icon = '') => el('button',
  { type: 'button', class: cls, onclick }, icon && spIcon(icon), label);
const date = time => time ? new Date(time).toLocaleString('zh-CN', {
  month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit',
}) : '';
const key = item => item.environment_id + ':' + item.thread_id;
const mark = name => spIcon(/音栖|音乐/.test(name) ? 'disc' : /箱庭/.test(name) ? 'home'
  : /年轮/.test(name) ? 'sprout' : /煤炉|Mercari|代行/.test(name) ? 'store'
  : /抽卡/.test(name) ? 'ticket' : /书/.test(name) ? 'book' : 'layers');

// 项目快照与执行回执独立刷新，不重新挂载搜索框、目标编辑器或开发会话。
export function createCommissions({ desk, ask, chat, records, pulse }) {
  let items = [], projects = [], selected = '', project = '', tab = '概览';
  let timer, controller, last = '', read, response;
  const current = () => items.find(i => key(i) === selected);
  const caption = el('small', { class: 'sp-card-caption sp-obs-asof' });
  const sync = el('small', { role: 'status' });
  const rail = el('nav', { class: 'wc-rail', 'aria-label': '选择项目' });
  const tabs = el('nav', { class: 'wc-tabs', 'aria-label': '项目内容' });
  const content = el('div', { class: 'wc-content' });
  const search = el('input', { type: 'search', placeholder: '搜索委托或结果', 'aria-label': '搜索项目或委托', oninput: filter });
  const pending = el('input', { type: 'checkbox', onchange: filter });
  const tools = el('div', { class: 'wc-tools' }, spIcon('search'), search, el('label', {}, pending, ' 未解决'));
  const title = el('h2', {});
  const root = el('section', { class: 'wc sp-projects-card', 'aria-label': '项目与委托' },
    el('aside', {}, el('h2', {}, '我的项目'), caption, rail),
    el('div', { class: 'wc-stage' },
      el('header', {}, title, button('工作台', () => desk({ mode: 'desk', project }), '', 'code'),
        button('交给虹夏', () => ask(context()), 'wc-primary', 'plus')),
      tabs, tools, content,
      el('footer', {}, sync, button('核对进度', () => refresh(true), '', 'refresh'))));
  function context(item) {
    const name = item?.project || project;
    const label = item?.title || (name ? name + ' · 新委托' : '新委托');
    return { area: '工坊', title: label,
      context: item ? [name, item.title, item.status, item.goal, item.result, '委托编号 ' + key(item)].filter(Boolean).join('\n') : label,
      scope: { area: 'workshop', object: item?.session ? item.environment_id + ':' + item.session : '' },
      focus: { app_label: '工坊', title: label, project: name, domain: item ? 'workshop_quote' : 'workshop_delegate' } };
  }
  function choose(name, view) {
    project = name;
    tab = view;
    search.value = '';
    pending.checked = false;
    filter();
  }
  function filter() { selected = ''; paint(); }
  function open(i) { selected = key(i); paint(); }
  function row(i) {
    return el('button', { type: 'button', class: 'wc-row', onclick: () => open(i) },
      el('span', {}, el('strong', {}, i.title), el('small', {}, [!project && i.project, i.status, i.reason].filter(Boolean).join(' · '))),
      el('time', {}, date(i.updated)), spIcon('chevronRight'));
  }
  function showDetail(i) {
    const session = id => button('查看会话', () => desk({ threadId: id, envId: i.environment_id, mode: 'desk' }), '', 'arrowUpRight');
    const reply = el('p', {}, response?.key === key(i) && response.session === i.session ? response.text : i.result || '');
    const pull = async () => {
      read?.abort();
      const req = read = new AbortController();
      reply.textContent = '正在读取最近回复…';
      try {
        const q = new URLSearchParams({ env: i.environment_id, include_diff: '0', max_messages: '6', full_text: '1' });
        const data = await api('/api/t3/threads/' + encodeURIComponent(i.session) + '?' + q, { signal: req.signal });
        if (req.signal.aborted) return;
        if (data.meta?.environment_id !== i.environment_id || data.meta?.thread_id !== i.session) throw Error();
        const msg = data.messages?.findLast(m => m.role === 'assistant' && m.text);
        reply.textContent = msg?.text || '最近几条消息里还没有回复。';
        if (msg) response = { key: key(i), session: i.session, text: msg.text };
      } catch {
        if (!req.signal.aborted) reply.textContent = '暂时读不到该会话。' + (i.result || '');
      }
    };
    content.replaceChildren(el('article', { class: 'wc-detail' },
      button('返回列表', filter, '', 'chevronLeft'), el('h3', {}, i.title),
      el('small', {}, [i.project, i.status, i.source, date(i.started)].filter(Boolean).join(' · ')),
      i.reason && el('p', {}, i.reason), i.goal && el('p', {}, i.goal),
      el('div', { class: 'wc-actions' }, button('和虹夏继续聊', () => ask(context({ ...i, result: response?.key === key(i) && response.session === i.session ? response.text.slice(0, 1600) : i.result })), '', 'chat'),
        i.chat && button('原对话', () => chat(i.chat)), i.session && session(i.session)),
      i.claimed && el('small', {}, date(i.claimed), ' 本轮已接单'),
      i.session && button('读取最近回复', pull, '', 'refresh'), reply,
      i.steps.map(s => el('section', {}, el('strong', {}, s.label, ' · ', s.result),
        el('p', {}, s.evidence), session(s.thread), el('code', {}, s.head))),
      el('details', {}, el('summary', {}, '委托编号'), el('code', {}, i.thread_id))));
  }
  function paint() {
    read?.abort();
    if (selected && !current()) selected = '';
    const names = [...new Set([...projects.map(p => p.name), ...items.map(i => i.project), project].filter(Boolean))];
    const scoped = items.filter(i => !project || project === i.project);
    const p = projects.find(x => x.name === project);
    const done = scoped.filter(i => i.group === 'results' || i.steps.length);
    const attention = scoped.filter(i => ['decision','issues','queue'].includes(i.group));
    const scroll = [rail.scrollTop, rail.scrollLeft];
    rail.replaceChildren(...['', ...names].map(name => {
      const n = items.filter(i => (!name || i.project === name) && i.group === 'decision').length;
      return el('button', { type: 'button', 'aria-pressed': String(name === project),
        onclick: () => choose(name, '概览') }, name ? mark(name) : spIcon('grid'),
        el('span', {}, name || '全部项目'), n ? el('b', {}, String(n)) : null);
    }));
    [rail.scrollTop, rail.scrollLeft] = scroll;
    title.textContent = project || '全部项目';
    tabs.replaceChildren(...['概览', '计划', '委托', '成果', '记录'].map(label =>
      el('button', { type: 'button', 'aria-pressed': String(tab === label), onclick: () => choose(project, label) },
        label, label === '委托' && scoped.length ? el('small', {}, String(scoped.length)) : null)));
    tools.hidden = tab !== '委托' || !!current();
    if (current()) return showDetail(current());
    const visible = project ? (p ? [p] : []) : projects;
    const children = [];
    if (tab === '委托' || tab === '成果') {
      const query = search.value.trim().toLowerCase();
      const matches = (tab === '成果' ? done : scoped).filter(i => (!pending.checked || i.phase !== 'done') &&
        [i.project, i.title, i.goal, i.thread_id, i.source, i.result].join(' ').toLowerCase().includes(query));
      for (const [id, label] of groups) {
        const rows = matches.filter(i => i.group === id);
        if (rows.length) children.push(el('section', {}, el('h4', {}, label), rows.map(row)));
      }
      if (tab === '成果') children.push(...visible.map(x => button(x.name + ' · 历史成果与对比', () => records(x), 'wc-link', 'layers')));
      if (last && !matches.length) children.unshift(el('p', {}, query || pending.checked ? '没有匹配的委托' : tab === '成果' ? '暂无近期交付' : '还没有委托'));
    } else {
      if (tab === '概览' && attention.length) children.push(el('section', {}, el('h4', {}, '需要关注'), attention.slice(0, 3).map(row),
        attention.length > 3 && button('查看全部委托', () => choose(project, '委托'))));
      if (tab === '概览' && !project) children.push(el('h4', {}, '项目进展'));
      for (const x of visible) {
        if (tab === '计划') {
          if (x.nextPreview || x.failuresPreview?.length) children.push(el('section', {},
            el('h4', {}, x.name), x.nextPreview && el('p', {}, x.nextPreview),
            (x.failuresPreview || []).map(f => el('p', {}, '卡点 · ', f)),
            button('和虹夏讨论', () => ask({ area: '项目', title: x.name, context: [x.nextPreview, ...x.failuresPreview || []].join('\n'), scope: { area: 'projects', object: x.slug || x.name } }), '', 'chat')));
          continue;
        }
        const primary = x.milestone || x.nextPreview || x.failuresPreview?.[0];
        children.push(el('button', { type: 'button', class: 'wc-row wc-project', onclick: () => {
          if (project || tab === '记录') records(x); else choose(x.name, '概览');
        } }, el('span', {}, el('strong', {}, x.name), el('small', {}, x.statusLabel),
          primary && el('p', {}, primary)), el('span', {}, x.series?.some(v => v > 0) && pulse(x.series),
          el('small', {}, x.activityLabel)), spIcon('chevronRight')));
        if (project && tab === '概览' && x.nextPreview && x.nextPreview !== primary) children.push(el('p', {}, '下一步 · ', x.nextPreview));
      }
      if (tab === '概览') {
        const recent = scoped.filter(i => !attention.includes(i)).slice(0, 3);
        if (recent.length) children.push(el('h4', {}, '近期委托'), ...recent.map(row));
      }
      if (!children.length) children.push(el('p', {}, tab === '计划' ? '暂无登记的下一步或卡点' : '暂无项目记录'));
    }
    content.replaceChildren(...children);
  }
  async function refresh(force = false) {
    if (controller) return;
    const request = controller = new AbortController();
    try {
      const data = await api('/api/t3/commissions', { signal: request.signal });
      if (request.signal.aborted) return;
      if (!Array.isArray(data.items)) throw Error();
      const changed = JSON.stringify(items) !== JSON.stringify(data.items);
      items = data.items;
      last = date(data.sampled_at);
      sync.textContent = (data.online ? '' : 'Studio 离线 · ') + last + ' 核对';
      if (changed || force) paint();
    } catch (error) {
      if (request.signal.aborted) return;
      if ([401, 403].includes(error.status)) { items = []; response = null; last = ''; filter(); }
      sync.textContent = '同步失败' + (last ? ' · 上次 ' + last : '，请重试');
    } finally { if (controller === request) controller = null; }
  }
  function hide() {
    clearInterval(timer);
    controller?.abort();
    read?.abort();
    controller = null;
  }
  function show(commissions, name) {
    hide();
    if (commissions) choose(name || '', '委托');
    if (!last) sync.textContent = '正在核对…';
    void refresh(true);
    timer = setInterval(() => { if (root.isConnected && !document.hidden) void refresh(); }, 20000);
    timer?.unref?.();
  }
  function update(next, at, warning) {
    projects = next;
    caption.textContent = [warning, at].filter(Boolean).join(' · ');
    paint();
  }
  return { root, show, hide, update, current, context: () => context(current()) };
}
