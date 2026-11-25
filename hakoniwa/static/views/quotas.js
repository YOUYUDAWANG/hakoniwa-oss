// 额度：Colab CU、Grok、各家模型 API 的余额或配额。资源页的「额度」分页和设置页的「额度采集」都在这里。
// 自动采的（CPA 的账号窗口、填了 key 的 API 余额）由采集器写，手工的走通用的集合表单（/api/c/quotas）。
import { el, api, clock, left, section, toast, confirmDialog } from '../lib.js';
import { form, collapsible, remove } from '../forms.js';

const FIELDS = ['service', 'name', 'unit', 'remaining', 'total', 'resets_on', 'reset_kind', 'warn_below', 'note', 'archived'];
const post = (path, body) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
const STATUS = {
  exhausted: ['用完了', 'bad'], expired: ['已过期', 'bad'], low: ['快用完', 'warn'], expiring: ['快作废', 'warn'],
  low_soon_reset: ['快用完 · 一天内重置', null], past_reset: ['已过重置点', null], gone: ['没采到', null],
};

const num = (v) => (v == null ? '—' : Number(v).toLocaleString(undefined, { maximumFractionDigits: 2 }));
const withUnit = (v, unit) => (v == null ? '—' : unit === '%' ? `${num(v)}%` : `${num(v)}${unit ? ` ${unit}` : ''}`);

function ageText(iso) {
  const m = Math.round((Date.now() - new Date(iso)) / 60000);
  return m < 1 ? '刚刚' : m < 60 ? `${m} 分钟前` : m < 1440 ? `${Math.round(m / 60)} 小时前` : `${Math.round(m / 1440)} 天前`;
}

function resetCell(q) {
  if (!q.resets_on) return el('td', { class: 'nowrap' }, q.reset_kind === '不重置' ? '不重置' : '—');
  const when = q.resets_at ? clock(q.resets_at) : q.resets_on;
  const verb = q.reset_kind === '到期作废' ? '作废' : q.reset_kind === '定期重置' ? '重置' : '';
  const rel = q.days_left == null ? '' : q.days_left < 0 ? `已过 ${-q.days_left} 天` : q.days_left === 0 ? `今天${verb}` : `${q.days_left} 天后${verb}`;
  return el('td', { class: 'nowrap' }, when, el('small', { class: q.status === 'expiring' || q.status === 'expired' ? 'warn' : null }, rel));
}

function remainCell(q) {
  const ratio = q.ratio != null ? Math.max(0, Math.min(1, q.ratio)) : null;
  const hot = ['exhausted', 'low', 'expired'].includes(q.status);
  return el('td', { class: 'nowrap num' },
    el('span', { class: hot ? 'warn' : null, style: 'font-weight:600' }, withUnit(q.remaining, q.unit)),
    q.total != null && q.unit !== '%' ? el('small', {}, `/ ${withUnit(q.total, q.unit)}`) : null,
    ratio != null ? el('div', { class: 'bar' + (q.status === 'exhausted' ? ' over' : hot || q.status === 'low_soon_reset' ? ' warn' : ''), style: 'margin:4px 0 0;min-inline-size:80px' },
      el('i', { style: `width:${Math.round(ratio * 100)}%` })) : null);
}

// 编辑表单开在表格上方的面板里（表格里塞隐藏的编辑行会留下空行）
function openEditor(editorHost, title, node) {
  editorHost.replaceChildren(el('div', { class: 'panel-card', style: 'margin-bottom:12px' }, el('p', { class: 'q-title', style: 'margin-bottom:8px' }, title), node));
  editorHost.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function quotaRows(q, reload, editorHost) {
  const label = [q.service, q.name].filter(Boolean).join(' · ');
  const close = () => editorHost.replaceChildren();
  const st = STATUS[q.status];
  const tip = [q.why_manual, q.note, q.reset_kind && q.reset_kind !== '不重置' ? `到那天会：${q.reset_kind}` : null].filter(Boolean).join('\n');
  const row = el('tr', { class: st && st[1] ? 'soon' : null, title: tip || null },
    el('td', {}, q.service, q.name ? el('small', {}, q.name) : null, st ? el('span', { class: 'pill' + (st[1] ? ` ${st[1]}` : '') }, st[0]) : null),
    remainCell(q),
    resetCell(q),
    el('td', { class: 'nowrap' }, el('span', { title: clock(q.checked_at) }, ageText(q.checked_at)),
      el('small', {}, q.auto ? '采集看到' : '手工确认')),
    el('td', { class: 'nowrap' }, q.auto ? el('span', { class: 'pill ok', title: q.how }, '自动') : el('span', { class: 'pill', title: q.why_manual || '手工录的' }, '手工')),
    el('td', { class: 'nowrap row-act-cell' }, q.auto
      ? el('button', { class: 'act-pill', type: 'button', title: '自动采的数下次采集会覆盖；这里只改提醒线、备注或不再跟踪', onclick: async () => openEditor(editorHost, `${label}：提醒线和备注（数由采集器更新）`,
        await form('quotas', { values: q, fields: ['warn_below', 'note', 'archived'], submit: '保存', compact: true, onCancel: close, onDone: reload })) }, '提醒线')
      : el('span', { class: 'item-acts' },
        el('button', { class: 'act-pill', type: 'button', onclick: async () => openEditor(editorHost, `修改额度：${label}`,
          await form('quotas', { values: q, fields: FIELDS, submit: '保存修改', compact: true, onCancel: close, onDone: reload })) }, '编辑'),
        el('button', { class: 'act-pill danger', type: 'button', onclick: async () => {
          if (!await confirmDialog(`删掉「${label}」？`, { confirm: '删除', destructive: true })) return;
          await remove('quotas', q.id); reload();
        } }, '删除'))));
  return [row];
}

function table(items, reload, editorHost) {
  return el('div', { class: 'acct-wrap', tabindex: '0', role: 'region', 'aria-label': '额度表' },
    el('table', { class: 'acct' },
      el('thead', {}, el('tr', {}, ['服务与账号', '还剩', '重置/到期', '最后确认', '来源', ''].map((h) => el('th', {}, h)))),
      el('tbody', {}, items.flatMap((q) => quotaRows(q, reload, editorHost)))));
}

function addForm(values, reload, close) {
  return form('quotas', { values, fields: FIELDS.filter((f) => f !== 'archived'), submit: '记下', compact: true, onCancel: close, onDone: reload });
}

export function quotasTab(j, reload) {
  const live = j.items.filter((q) => !q.archived && !['past_reset', 'gone'].includes(q.status));
  const old = j.items.filter((q) => !q.archived && ['past_reset', 'gone'].includes(q.status));
  const archived = j.items.filter((q) => q.archived);
  const quickHost = el('div', {});
  const refreshOut = el('span', { class: 'meta' });
  const canRefresh = (j.sources || []).some((s) => s.refreshable || (s.needs_key && s.has_key));
  const refreshBtn = canRefresh ? el('button', { class: 'btn quiet sm', type: 'button', title: 'Colab 各账号的 CU 和填了 key 的 API 余额；CPA 和 Grok 由 MacBook 每小时采', onclick: async () => {
    refreshBtn.disabled = true; refreshOut.textContent = '正在查各家余额…';
    try {
      const r = await post('/api/quotas/refresh');
      const bad = Object.entries(r.refreshed || {}).filter(([, v]) => typeof v === 'string');
      toast(bad.length ? `有 ${bad.length} 家没查到` : '已刷新', bad.length ? 'warn' : 'ok');
      setTimeout(reload, 300);
    } catch (e) { refreshOut.textContent = e.message; refreshBtn.disabled = false; }
  } }, '立即刷新') : null;

  const alerts = j.alerts.length ? el('div', { class: 'panel-card', style: 'margin-bottom:12px' },
    el('p', { class: 'q-title', style: 'margin-bottom:6px' }, `要留意的 ${j.alerts.length} 项（早报和周回顾会提）`),
    el('ul', { class: 'svcs', style: 'margin:0' }, j.alerts.map((a) => el('li', {},
      el('span', { class: 'pill ' + ((STATUS[a.status] || [])[1] || '') }, (STATUS[a.status] || [a.status])[0]),
      el('span', {}, a.text))))) : null;

  const srcList = el('ul', { class: 'svcs', style: 'margin:0' }, (j.sources || []).map((s) => {
    const r = s.run;
    const state = s.needs_key && !s.has_key ? el('span', { class: 'pill' }, '没填 key，没采')
      : !r ? el('span', { class: 'pill' }, '还没采过')
        : r.ok && r.error ? el('span', { class: 'pill warn', title: r.error }, `${ageText(r.collected_at)} · ${r.items} 项，有的没查到`)
          : r.ok ? el('span', { class: 'pill ok', title: r.via }, `${ageText(r.collected_at)} · ${r.items} 项`)
            : el('span', { class: 'pill bad', title: r.error }, `上次失败 · ${ageText(r.collected_at)}`);
    return el('li', {}, el('span', { class: 'sname' }, s.label), state,
      el('small', {}, r && r.error ? r.error : s.how));
  }));
  const manualList = el('ul', { class: 'svcs', style: 'margin:0' }, (j.manual || []).map((m) => el('li', {},
    el('span', { class: 'sname' }, m.service),
    el('small', {}, m.why),
    el('button', { class: 'act-pill', type: 'button', onclick: async () => {
      const close = () => quickHost.replaceChildren();
      quickHost.replaceChildren(el('div', { class: 'panel-card', style: 'margin-bottom:12px' },
        el('p', { class: 'q-title', style: 'margin-bottom:8px' }, `登记 ${m.service} 的额度（看了网页上的数再填，不知道的空着）`),
        await addForm({ service: m.service, unit: m.unit, reset_kind: m.reset_kind }, reload, close)));
      quickHost.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    } }, '登记'))));

  return [
    el('div', { class: 'sec-bar' },
      el('span', { class: 'meta' }, live.length ? `${live.length} 项在跟踪${j.alerts.length ? ` · ${j.alerts.length} 项要留意` : ''}` : '还没有额度记录'),
      el('div', { class: 'card-acts', style: 'margin:0' },
        collapsible('登记额度', async (close) => addForm({}, reload, close)),
        refreshBtn, refreshOut)),
    alerts,
    quickHost,
    live.length ? table(live, reload, quickHost) : el('div', { class: 'panel-card' }, el('p', { class: 'hint' }, '还没有额度。CPA 的账号窗口和 Grok 由 MacBook 每小时采一次，Colab 由 cloud_server 每 30 分钟采一次；采不到的在下面点「登记」手工填。')),
    old.length ? el('details', { class: 'q-more', style: 'margin-top:10px' }, el('summary', {}, `已过重置点或没再采到的（${old.length}）：记的是旧数，只作参考`), table(old, reload, quickHost)) : null,
    archived.length ? el('details', { class: 'q-more' }, el('summary', {}, `不再跟踪的（${archived.length}）`), table(archived, reload, quickHost)) : null,
    section('自动采集'),
    el('div', { class: 'panel-card' }, srcList,
      el('p', { class: 'meta', style: 'margin-top:8px' }, '模型 API 的 key 在「设置 → 额度采集」里填；自动采的数每次采集都会覆盖，看到多少记多少。')),
    section('采不到、要手工录的'),
    el('div', { class: 'panel-card' }, manualList),
  ];
}

// 设置页：各家余额接口的 key
export async function quotaKeySettings(reload) {
  let j;
  try { j = await api('/api/quotas/keys'); } catch (e) { return [el('p', { class: 'error' }, e.message)]; }
  const rows = j.sources.filter((s) => s.needs_key).map((s) => {
    const input = el('input', { type: 'password', autocomplete: 'new-password', placeholder: s.has_key ? `已存（尾号 ${s.key_tail}），换新的就粘贴` : '粘贴 API Key' });
    const msg = el('span', { class: 'meta' });
    const save = el('button', { class: 'btn sm', type: 'submit' }, '保存');
    const clear = s.has_key ? el('button', { class: 'btn quiet sm', type: 'button', onclick: async () => {
      if (!await confirmDialog(`删掉 ${s.label} 的 key？`, { detail: '之后就不再采它的余额。', confirm: '删掉 key', destructive: true })) return;
      try { await post('/api/quotas/keys', { provider: s.source, clear: true }); toast('已删掉'); reload(); } catch (e) { msg.textContent = e.message; }
    } }, '删掉') : null;
    return el('form', { class: 'dform compact', onsubmit: async (e) => {
      e.preventDefault();
      if (!input.value.trim()) { msg.textContent = '先粘贴 key'; return; }
      save.disabled = true; msg.textContent = '保存中…';
      try { await post('/api/quotas/keys', { provider: s.source, api_key: input.value.trim() }); toast(`已保存 ${s.label} 的 key`); reload(); }
      catch (err) { msg.textContent = err.message; save.disabled = false; }
    } },
      el('label', { class: 'fld wide' }, el('span', { class: 'fld-label' }, s.label), input,
        el('small', {}, `去 ${s.where} 单独建一把 key 给「箱庭」（「箱庭」只拿它查余额，不调模型；这种 key 一般也能直接调模型花钱，不用了就删）。${s.run ? (s.run.ok ? `上次 ${ageText(s.run.collected_at)} 采到 ${s.run.items} 项` : `上次失败：${s.run.error}`) : ''}`)),
      el('div', { class: 'fld wide' }, el('div', { class: 'card-acts' }, save, clear, msg)));
  });
  return [
    section('模型 API 余额', `${j.sources.filter((s) => s.needs_key && s.has_key).length}/${rows.length} 已填`),
    el('div', { class: 'panel-card' },
      el('p', { class: 'meta', style: 'margin-bottom:8px' }, '这几家有公开的余额接口。填了 key 的，cloud_server 每 30 分钟查一次，结果在「资源 → 额度」。key 加密保存，页面上只显示尾号。'),
      rows),
    section('订阅账号的额度窗口'),
    el('div', { class: 'panel-card' }, el('p', { class: 'meta' }, '不用填 key：workstation_3 每 5 分钟把 HG 管理台额度页显示的条目推过来，HG 显示什么这里就记什么。')),
  ];
}
