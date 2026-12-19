import { api, clock, el, post } from '../lib.js';
import { spIcon } from './space-icons.js';

const labels = { weekly: '本周', gemini_weekly: '本周', gemini_5h: '5 小时', five_hour: '5 小时',
  total: '总额', grok_bot: 'GrokBot', cursor_models: 'Cursor 模型', other_models: '其他模型',
  third_party_5h: '其他模型 5 小时', third_party_weekly: '其他模型本周', free_usage: '赠送' };
const providers = { codex: 'Codex', claude: 'Claude', antigravity: 'Gemini', grok: 'Grok', cursor: 'Cursor' };
const sources = { hg: 'HG', cockpit: 'Cockpit', magpie: 'Magpie', grok: 'Grok CLI' };
const web = { 'chatgpt-web': 'https://example.com/', 'muse-web': 'https://muse.ai/' };
const states = { running: '进行中', waiting: '待回复', completed: '已结束', idle: '空闲', failed: '出错' };
const gaps = { stale: '采样已过期', past_reset: '已过重置点', auth_error: '授权失效', source_error: '同步失败', error: '采集失败' };
const pct = n => Number.isFinite(n) ? (n > 0 && n < 0.1 ? '<0.1%' : Number(n.toFixed(1)) + '%') : '未知';
const text = (...parts) => parts.filter(Boolean).join(' · ');
const small = (...parts) => el('small', {}, text(...parts));
const button = (label, onclick, cls = '', icon = '') => el('button', { type: 'button', class: cls, onclick },
  icon && spIcon(icon), label);
const line = (...items) => el('div', { class: 'air-line' }, items);
const available = p => Boolean(p.ready && p.remaining > 0);
const link = (label, href) => el('a', { href, target: '_blank', rel: 'noopener noreferrer' }, label, spIcon('arrowUpRight'));
const options = (label, items) => el('select', { 'aria-label': label },
  items.map(([value, name]) => el('option', { value }, name)));

function channel(p, online) {
  if (p.channel === '工坊') {
    if (!online) return '工坊离线';
    if (!p.ready) return '未就绪';
    if (p.remaining === 0) return '额度已尽';
    if (p.ambiguous) return '账号待核';
    if (p.remaining == null) {
      const window = p.accounts.flatMap(a => a.windows).find(w => gaps[w.status]);
      return gaps[window?.status] || '额度待核';
    }
    if (p.remaining <= 20) return '余量紧张';
    return '可委托';
  }
  if (web[p.id]) return p.mailbox ? '可留言' : '网页转交';
  return p.relay ? '小夏转达' : '手动转交';
}

function readings(account) {
  return account.windows.map(w => line(el('div', {}, labels[w.window] || w.window,
    small(sources[w.source] || w.source, w.observed_at && clock(w.observed_at) + ' 采样',
      w.remaining != null && w.resets_at && clock(w.resets_at) + ' 重置')),
  el('b', { class: 'air-reading' }, w.remaining == null ? gaps[w.status] || '等待读数'
    : w.unit === '%' ? pct(w.remaining) : text(w.remaining + (w.unit || '')))));
}

function windowSummary(a) {
  if (!a) return null;
  const keys = a.windows.some(w => w.window === 'total') ? ['total'] :
    ['five_hour', 'gemini_5h', 'weekly', 'gemini_weekly', 'grok_bot'];
  const windows = keys.map(key => {
    const w = a.windows.find(w => w.window === key);
    return w?.unit === '%' && w.remaining != null &&
      el('span', {}, key !== 'grok_bot' && el('span', {}, labels[key] + ' '), el('b', {}, pct(w.remaining)));
  }).filter(Boolean);
  return windows.length ? el('span', { class: 'air-windows' }, windows) : null;
}

function subscriptions(accounts) {
  const live = a => a.windows.some(w => Number.isFinite(w.remaining));
  const ordered = [...accounts].sort((a, b) => Number(live(b)) - Number(live(a))
    || Number(!!b.aliases?.length) - Number(!!a.aliases?.length));
  return el('section', { class: 'air-subs' },
    !ordered.length && el('p', {}, '暂时没有同步到订阅额度。'),
    ordered.map(a => el('details', {},
      el('summary', {}, el('span', {}, el('strong', {}, text(providers[a.provider] || a.provider,
        a.aliases?.[0] || a.plan)), small(a.name, ...new Set(a.windows.map(w => sources[w.source] || w.source)))),
      el('span', { class: 'air-reading' }, windowSummary(a) || (live(a) ? '查看明细' : '暂无新读数')),
      spIcon('chevronDown')), readings(a))));
}

function quotas(p) {
  if (!p.accounts.length) return null;
  if (p.ambiguous) return el('section', {}, small('以下是同服务的订阅，尚未确认这个入口用的是哪一个。'),
    subscriptions(p.accounts.map(a => ({ ...a, provider: p.provider }))));
  return el('section', {}, el('h3', {}, '账号额度'), p.accounts.map(a =>
    el('div', { class: 'air-account' }, small(a.name, a.plan), readings(a))));
}

export function createResources(ask, scroller) {
  const root = el('div', { class: 'air' });
  const controller = new AbortController();
  let data, selected = '', work = '调研', filter = '全部', scroll = 0, busy = false;
  let timer, effort = '日常', expires = 0;
  const drafts = new Map(), chosenModels = new Map();
  const ledger = el('div', { class: 'air-panel air' });
  const status = el('span', { role: 'status' });
  const refresh = button('', () => load(), 'air-refresh', 'refresh');
  refresh.setAttribute('aria-label', '刷新 AI 资源');
  const stamp = el('div', { class: 'air-stamp' }, status, refresh);
  const back = button('全部助手', () => {
    const previous = selected;
    selected = '';
    render();
    scroller.scrollTop = scroll;
    Array.from(root.querySelectorAll('[data-id]')).find(b => b.dataset.id === previous)?.focus({ preventScroll: true });
  }, 'air-back', 'chevronLeft');
  const node = el('div', { class: 'air-panel' }, back, root);

  function desk(detail) {
    if (detail.assistant && Date.now() >= expires) {
      void load('已更新，请重新核对');
      return;
    }
    window.dispatchEvent(new CustomEvent('hakoniwa:open-t3', {
      detail: { mode: 'desk', envId: 'kettu-studio', ...detail },
    }));
  }
  function select(id) {
    scroll = scroller.scrollTop;
    selected = id;
    render();
    scroller.scrollTop = 0;
    back.focus({ preventScroll: true });
  }
  function segment(items, active, set, label) {
    return el('div', { class: 'air-segment', role: 'group', 'aria-label': label },
      items.map(name => el('button', { type: 'button', 'aria-pressed': String(name === active),
        onclick: () => {
          set(name);
          render();
          root.querySelector(`[aria-label="${label}"] [aria-pressed="true"]`)?.focus({ preventScroll: true });
        } }, name)));
  }
  function picker(label, values, active, change) {
    const select = options(label, values.map(v => [v, v]));
    select.value = active;
    select.onchange = () => {
      change(select.value);
      render();
      root.querySelector(`[aria-label="${label}"]`)?.focus({ preventScroll: true });
    };
    return el('label', { class: 'air-picker' }, active, spIcon('chevronDown'), select);
  }
  function overview(pick) {
    const rec = data.rows.find(p => p.id === pick?.id);
    const reviewer = data.rows.find(p => p.id === pick?.reviewer?.id);
    const title = rec && button(rec.name, () => select(rec.id), 'air-title');
    if (title) {
      title.dataset.id = rec.id;
      title.append(spIcon('chevronRight'));
    }
    const top = el('section', { class: 'air-hero' },
      el('div', { class: 'air-task' },
        segment(Object.keys(data.suggestions), work, v => { work = v; }, '任务类型'),
        picker('任务强度', ['日常', ...Object.keys(data.plans || {})], effort, v => { effort = v; })),
      rec ? el('div', { class: 'air-pick', 'aria-live': 'polite' },
        title, el('p', {}, (pick.reason || rec.suggested_work || '').split(' · ')[0]),
        el('div', { class: 'air-reading' }, el('strong', {}, `剩余 ${pct(rec.remaining)}`),
          rec.resets_at && el('span', {}, clock(rec.resets_at) + ' 重置')),
        el('div', { class: 'air-send' },
          button('准备委托', () => desk({ assistant: { agent: rec.id, model: pick.model } }), 'air-primary', 'arrowUpRight'),
          !['default', 'auto'].includes(pick.model) && small(pick.model)))
        : el('p', {}, data.online ? '还没有余量和分工都合适的助手。' : '工坊暂时离线，可用网页或机器人转交。'),
      reviewer && button(`独立复核可选 ${reviewer.name}`, () => {
        chosenModels.set(reviewer.id, pick.reviewer.model);
        select(reviewer.id);
      }, 'air-pair', 'chevronRight'));
    const rows = data.rows.filter(p => p.id !== rec?.id && (filter === '全部' || filter === p.channel))
      .sort((a, b) => Number(available(b)) - Number(available(a))
        || (b.remaining ?? -1) - (a.remaining ?? -1));
    return [top, el('section', { class: 'air-list' },
      el('div', { class: 'air-list-head' }, el('h3', {}, rec ? '其他助手' : '助手'),
        picker('筛选入口', ['全部', '工坊', '对话', '机器人'], filter, v => { filter = v; })),
      !rows.length && small('没有其他匹配的助手'),
      rows.map(p => {
        const state = channel(p, data.online);
        const summary = !p.ambiguous && windowSummary(p.accounts[0]);
        return el('button', { class: 'air-row', type: 'button', 'data-id': p.id, onclick: () => select(p.id) },
          el('span', {}, el('strong', {}, p.name), small(p.suggested_work)),
          el('span', { class: 'air-reading' },
            summary || (p.remaining != null && pct(p.remaining)),
            (!summary || state !== '可委托') && small(state)));
      }))];
  }

  function performance(p) {
    const reviews = p.reviews.filter(r => r.work === work);
    const models = [...new Set(reviews.map(r => r.model))];
    const sessions = p.sessions.map(t => {
      const rating = p.reviews.find(r => r.session_id === t.thread_id && r.model === t.model);
      const rate = async accepted => {
        if (busy) return;
        busy = true;
        try {
          await post('/api/ai-resources/review', { session_id: t.thread_id, agent: p.id, model: t.model, work, accepted });
          busy = false;
          await load();
        } catch (err) { status.textContent = err.message; } finally { busy = false; }
      };
      return line(el('div', {}, button(t.title || '查看会话', () => desk({ threadId: t.thread_id }), 'air-thread'),
        small(t.model, states[t.status], clock(t.updated_at), rating && `${rating.work} · ${rating.accepted ? '采纳' : '返工'}`)),
      ['completed', 'idle', 'failed'].includes(t.status) && t.model &&
        el('div', { class: 'air-vote' }, ...[true, false].map(v => el('button', {
          type: 'button', onclick: () => rate(v), 'aria-pressed': String(rating?.work === work && rating.accepted === v),
        }, v ? '采纳' : '返工'))));
    });
    return el('section', {}, line(el('h3', {}, '个人实测'), small('近 90 天')),
      segment(Object.keys(data.suggestions), work, v => { work = v; }, '任务类型'),
      models.map(model => {
        const items = reviews.filter(r => r.model === model);
        return line(el('strong', {}, model), `采纳 ${items.filter(r => r.accepted).length} / ${items.length}`);
      }),
      small(!reviews.length && `还没有${work}评价`, sessions.length > 0 && '按所选任务评价，每个会话只记一次，可改'),
      sessions);
  }

  function handoff(p) {
    const draft = drafts.get(p.id) || { value: '', id: crypto.randomUUID() };
    drafts.set(p.id, draft);
    const input = el('textarea', { rows: '4', 'aria-label': '转交内容', maxlength: p.relay ? 400 : 2000,
      placeholder: '想请它帮你做什么？', oninput: () => {
        draft.value = input.value;
        draft.id = crypto.randomUUID();
        draft.result = message.textContent = '';
      } }, draft.value);
    const message = el('p', { role: 'status' }, draft.result || '');
    function content() {
      if (!input.value.trim()) input.focus();
      return input.value.trim();
    }
    const copy = button('复制任务', async () => {
      if (!content()) return;
      try {
        await navigator.clipboard.writeText(content());
        message.textContent = `已复制，请在 ${p.name} 粘贴发送。`;
      } catch { input.select(); message.textContent = '已选中，请手动复制。'; }
    }, '', 'copy');
    const send = button('投递到信箱', async () => {
      if (!content() || busy) return;
      busy = input.disabled = send.disabled = true;
      try {
        const res = await post('/api/ai-resources/letter', { id: p.id, text: content(), request_id: draft.id });
        draft.value = input.value = '';
        draft.result = message.textContent = clock(res.at) + ' 已存入信箱。请在网页让助手查收箱庭留言。';
      } catch (err) { message.textContent = err.message; }
      finally { busy = input.disabled = send.disabled = false; }
    }, 'air-primary', 'mail');
    const relay = button('请小夏转达', () => {
      if (content()) ask({ title: '转交 GrokBot', area: 'AI 资源',
        prompt: `请通过协作者信箱给 GrokBot 留言，收到回执后告诉我：\n${content()}`, preserveDraft: true });
    }, 'air-primary', 'chat');
    return el('section', {}, el('h3', {}, '转交任务'),
      small(p.mailbox ? '助手按需查收，投递不会自动开对话。' : p.relay ? '先在小夏对话里确认发送。'
        : web[p.id] ? '未检测到有效授权，可复制后在网页发送。' : '暂无直连通道，复制后手动发送。',
      p.last_sent && '上次投递 ' + clock(p.last_sent)),
      input, el('div', { class: 'air-send' }, p.mailbox && send, p.relay && relay, copy,
        web[p.id] && link('打开网页', web[p.id])), message);
  }

  function detail(p, pick) {
    const models = options('选择模型', p.models?.map(m => [m.id, m.name]) || []);
    const chosen = chosenModels.get(p.id);
    if (chosen && p.models?.some(m => m.id === chosen)) models.value = chosen;
    else if (pick?.id === p.id) models.value = pick.model;
    models.onchange = () => chosenModels.set(p.id, models.value);
    const workshop = p.channel === '工坊';
    return [line(el('div', {}, small(p.channel, channel(p, data.online)), el('h2', {}, p.name),
      small(p.suggested_work)), p.remaining != null && el('strong', { class: 'air-reading' }, pct(p.remaining))),
    small(p.note, workshop && !data.online && data.workshop_at && `上次同步 ${clock(data.workshop_at)}`),
    workshop ? line(p.models.length ? models : small('没有模型清单'),
      p.ready && p.remaining !== 0 && button(p.remaining == null ? '手动核对' : '准备委托', () => desk({ assistant: {
        agent: p.id, model: models.value,
      } }), 'air-primary', 'arrowUpRight')) : handoff(p),
    quotas(p), workshop && performance(p)];
  }

  function render() {
    const current = data.rows.find(p => p.id === selected);
    const pick = (data.plans?.[effort] || data.suggestions)[work];
    back.hidden = !current;
    root.replaceChildren(...(current ? detail(current, pick) : overview(pick)).filter(Boolean));
  }

  function refreshIfDue() {
    if (stamp.hidden || document.hidden || Date.now() < expires) return;
    if (node.contains(document.activeElement) || ledger.contains(document.activeElement)) return;
    void load();
  }

  async function load(notice = '') {
    if (busy || controller.signal.aborted) return;
    clearTimeout(timer);
    busy = refresh.disabled = true;
    status.textContent = '核对中…';
    try {
      data = await api('/api/ai-resources', { signal: controller.signal });
      if (controller.signal.aborted) return;
      status.textContent = notice || clock(data.sampled_at).slice(-5);
      const resets = (data.subscriptions || data.rows.flatMap(p => p.accounts)).flatMap(a => a.windows)
        .filter(w => w.remaining != null && w.resets_at).map(w => Date.parse(w.resets_at)).filter(Number.isFinite);
      const nextReset = Math.min(...resets) - Date.parse(data.sampled_at);
      const delay = Math.max(1000, Math.min(60000, nextReset || 60000));
      expires = Date.now() + delay;
      timer = setTimeout(() => {
        status.textContent = '待刷新';
        root.classList.add('air-stale');
        ledger.classList.add('air-stale');
        if ((!scroller.hidden && selected) || (!ledger.parentElement?.hidden && ledger.querySelector('details[open]'))) return;
        refreshIfDue();
      }, delay);
      root.classList.remove('air-stale');
      ledger.classList.remove('air-stale');
      ledger.replaceChildren(subscriptions(data.subscriptions || []));
      render();
    } catch {
      if (controller.signal.aborted) return;
      status.textContent = '未能刷新';
      selected = '';
      back.hidden = true;
      for (const container of [root, ledger]) {
        container.replaceChildren(el('p', { role: 'alert' }, '暂时读不到资源，请重新刷新。'));
      }
    } finally { busy = refresh.disabled = false; }
  }
  document.addEventListener('visibilitychange', refreshIfDue, { signal: controller.signal });
  back.hidden = true;
  return { node, ledger, stamp, setActive(active) {
    stamp.hidden = !active;
    if (active) refreshIfDue();
  }, dispose() {
    clearTimeout(timer);
    controller.abort();
    node.remove();
    ledger.remove();
    stamp.remove();
  } };
}
