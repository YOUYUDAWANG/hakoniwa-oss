// 邮箱：设置页的连接向导（Gmail 和别的邮箱都能读能发，你和 agent 共用；别的邮箱用授权码连），资源页的收据订阅表。
import { el, api, clock, left, section, confirmDialog, toast } from '../lib.js';

const post = (path, body) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
const PERIOD = { month: '每月', year: '每年', quarter: '每季', week: '每周', none: '' };
const money = (v, c) => (v == null ? '—' : `${c === 'JPY' ? Math.round(v).toLocaleString() : v.toLocaleString(undefined, { maximumFractionDigits: 2 })} ${c || ''}`.trim());

export async function mailSettings(reload) {
  let j;
  try { j = await api('/api/mail'); } catch (e) { return [el('p', { class: 'error' }, e.message)]; }
  const params = new URLSearchParams((location.hash.split('?')[1]) || '');
  const flash = params.get('mail') === 'ok' ? el('p', { class: 'meta' }, '已连接，正在后台初次同步收据。')
    : params.get('mail_error') ? el('p', { class: 'error' }, `连接失败：${params.get('mail_error')}`) : params.get('mail') ? el('p', { class: 'error' }, `Google 返回：${params.get('mail')}`) : null;
  const id = el('input', { type: 'text', value: j.client_id, placeholder: 'xxx.apps.googleusercontent.com', autocomplete: 'off' });
  const secret = el('input', { type: 'password', autocomplete: 'new-password', placeholder: j.has_secret ? '已存，不改留空' : '客户端密钥' });
  const msg = el('p', { class: 'meta' });
  const form = el('form', { class: 'dform', onsubmit: async (e) => {
    e.preventDefault(); msg.textContent = '保存中…';
    try { await post('/api/mail/config', { client_id: id.value, client_secret: secret.value }); msg.textContent = '已保存'; setTimeout(reload, 500); }
    catch (err) { msg.textContent = err.message; }
  } },
    el('label', { class: 'fld' }, 'Google OAuth 客户端 ID', id), el('label', { class: 'fld' }, '客户端密钥', secret),
    el('div', { class: 'fld wide' }, el('div', { class: 'card-acts' }, el('button', { class: 'btn quiet sm', type: 'submit' }, '保存凭证'), msg)));
  const steps = el('details', { class: 'more', open: !j.client_id || null }, el('summary', {}, 'Google OAuth 客户端配置步骤（仅需一次）'),
    el('ol', { class: 'steps' },
      el('li', {}, el('a', { href: 'https://console.cloud.google.com/projectcreate', target: '_blank', rel: 'noopener' }, '新建项目'), '（名称填 hakoniwa）并', el('a', { href: 'https://console.cloud.google.com/apis/library/gmail.googleapis.com', target: '_blank', rel: 'noopener' }, '启用 Gmail API'), ' 和 ', el('a', { href: 'https://console.cloud.google.com/apis/library/calendar-json.googleapis.com', target: '_blank', rel: 'noopener' }, 'Google Calendar API'), '。'),
      el('li', {}, el('a', { href: 'https://console.cloud.google.com/auth/branding', target: '_blank', rel: 'noopener' }, 'Google Auth Platform'), ' 选择「外部」，然后一定要点「发布应用」：停在「测试」的话，授权 7 天就失效。'),
      el('li', {}, '创建 Web 应用客户端，重定向 URI 填 ', el('code', {}, j.redirect_uri), '，把客户端 ID 和密钥填到上面。'),
      el('li', {}, '点「连接 Gmail」。Google 会提示「此应用未经验证」，点「高级 → 继续」；勾上「查看邮件」「代你发送邮件」和「查看日历」三项。')));
  // 主邮箱：邮箱页默认看它、agent 不指定邮箱时搜它、新写的信默认从它发。连了不止一个邮箱才显示；重新连接不会改它。
  const mainPick = (a) => (j.accounts.length < 2 ? null : a.primary ? el('span', { class: 'pill' }, '主邮箱')
    : el('button', { class: 'act-pill', type: 'button', title: '邮箱页默认看它，新写的信默认从它发', onclick: async (e) => {
      const btn = e.currentTarget; btn.disabled = true;
      try { await post('/api/mail/primary', { email: a.email }); reload(); } catch (err) { btn.disabled = false; btn.textContent = err.message; }
    } }, '设为主邮箱'));
  const accounts = j.accounts.length ? el('ul', { class: 'svcs' }, j.accounts.map((a) => el('li', {}, el('span', { class: 'sname' }, a.email), el('small', {}, a.provider),
    mainPick(a),
    el('span', { class: 'pill' + (a.can_send ? '' : ' warn') }, a.can_send ? '能读能发' : '只读'),
    a.kind === 'gmail' ? el('span', { class: 'pill' + (a.can_modify ? '' : ' warn') }, a.can_modify ? '能归档删除' : '不能归档删除') : null,
    a.needs_reauth ? el('span', { class: 'pill bad' }, '授权失效') : null,
    a.kind === 'gmail' ? el('span', { class: 'pill' + (a.calendar ? '' : ' warn') }, a.calendar ? '含日历' : '没有日历权限') : null,
    a.kind === 'gmail' && (a.needs_reauth || !a.can_send || !a.can_modify || !a.calendar) ? el('a', { class: 'act-pill', href: '/api/connect/gmail/start' }, '重新连接') : null,
    el('small', {}, a.last_sync ? `同步于 ${clock(a.last_sync)}` : '待同步'), el('small', {}, `收了 ${a.messages} 封`),
    a.last_error ? el('span', { class: 'pill bad', title: a.last_error }, '同步异常') : null,
    el('button', { class: 'act-pill danger', type: 'button', style: 'margin-left:auto', onclick: async (e) => {
      const btn = e.currentTarget;
      if (!await confirmDialog(`断开 ${a.email}？`, { detail: '已提取的扣费记录会保留。', confirm: '断开', destructive: true })) return;
      btn.disabled = true;
      try { await post(`/api/mail/accounts/${encodeURIComponent(a.email)}/delete`); reload(); } catch (err) { btn.textContent = err.message; }
    } }, '断开')))) : null;

  const prov = el('select', {}, j.imap_providers.map((p) => el('option', { value: p.id }, p.label)));
  const how = el('small', {}, j.imap_providers[0].how);
  const addr = el('input', { type: 'email', placeholder: '邮箱地址', autocomplete: 'off' });
  const code = el('input', { type: 'password', placeholder: '授权码 / 应用专用密码', autocomplete: 'new-password' });
  const host = el('input', { type: 'text', placeholder: 'imap.example.com', hidden: true });
  const port = el('input', { type: 'number', value: '993', hidden: true });
  prov.addEventListener('change', () => { const p = j.imap_providers.find((x) => x.id === prov.value); how.textContent = p.how; host.hidden = port.hidden = p.id !== 'custom'; });
  const imsg = el('p', { class: 'meta' });
  const imap = el('form', { class: 'dform', onsubmit: async (e) => {
    e.preventDefault(); imsg.textContent = '连接验证中…'; for (const x of imap.querySelectorAll('button')) x.disabled = true;
    try {
      const r = await post('/api/mail/imap', { provider: prov.value, email: addr.value, password: code.value, host: host.value, port: Number(port.value) || 993 });
      imsg.textContent = `已连接：${r.email}（${r.inbox} 封），正在后台同步。`; addr.value = ''; code.value = '';
    } catch (err) { imsg.textContent = err.message; } finally { for (const x of imap.querySelectorAll('button')) x.disabled = false; }
  } },
    el('label', { class: 'fld' }, '服务商', prov, how), el('label', { class: 'fld' }, '邮箱地址', addr), el('label', { class: 'fld' }, '授权码', code),
    el('label', { class: 'fld' }, host, port),
    el('div', { class: 'fld wide' }, el('div', { class: 'card-acts' }, el('button', { class: 'btn quiet sm', type: 'submit' }, '添加邮箱'), imsg)));
  const m = j.messages || {};
  return [
    el('div', { class: 'panel-card' },
      accounts || el('p', { class: 'hint' }, '还没连邮箱。连上主 Gmail 以后，你和 agent 都能在「邮箱」页看信；agent 拟的信要你点「发送」才发；收据里的订阅和扣费也会自动抽出来。'),
      j.client_id && j.has_secret ? el('div', { class: 'card-acts' }, el('a', { class: 'btn sm', href: '/api/connect/gmail/start' }, j.accounts.length ? '添加 Gmail' : '连接 Gmail'),
        j.accounts.length ? el('button', { class: 'btn quiet sm', type: 'button', onclick: async (e) => { e.target.disabled = true; await post('/api/mail/sync'); e.target.textContent = '同步中…'; } }, '立即同步') : null) : null,
      j.accounts.length ? el('p', { class: 'meta' }, el('span', {}, `收据 ${(m.done || 0) + (m.skip || 0) + (m.new || 0) + (m.failed || 0)} 封`), el('span', {}, `提取扣费 ${j.charges} 笔`)) : null),
    flash,
    el('details', { class: 'more' }, el('summary', {}, '配置 Gmail OAuth 凭证'), form, steps),
    el('details', { class: 'more' }, el('summary', {}, '加别的邮箱（QQ、163、iCloud、雅虎……）：能在「邮箱」页看信、收信，也能发信'), imap),
  ];
}

export async function subscriptionsSection(reload) {
  let j;
  try { j = await api('/api/subscriptions'); } catch { return []; }
  const subs = j.subscriptions || [];
  const recent = j.recent || [];
  const total = Object.entries(j.monthly_total || {}).map(([c, v]) => money(v, c)).join(' + ');
  const refresh = () => { if (typeof reload === 'function') reload(); };
  let editing = null;
  const service = el('input', { type: 'text', placeholder: '服务名，如 Claude / Grok / Google One' });
  const plan = el('input', { type: 'text', placeholder: '套餐，如 Max / SuperGrok / 30 TB' });
  const amount = el('input', { type: 'number', step: 'any', placeholder: '金额' });
  const currency = el('select', {}, ['USD', 'JPY', 'TRY', 'CNY', 'GBP'].map((c) => el('option', { value: c, selected: c === 'JPY' || null }, c)));
  const period = el('select', {}, [['month', '每月'], ['year', '每年'], ['quarter', '每季'], ['week', '每周']].map(([v, label]) => el('option', { value: v }, label)));
  const next = el('input', { type: 'date' });
  const owner = el('select', {}, ['个人', '公司'].map((o) => el('option', { value: o }, o)));
  const msg = el('span', { class: 'meta' });
  const submitBtn = el('button', { class: 'btn sm', type: 'submit' }, '记下');

  function fill(s) {
    editing = s;
    service.value = s?.merchant || '';
    plan.value = s?.product || '';
    amount.value = s?.amount ?? '';
    currency.value = ['USD', 'JPY', 'TRY', 'CNY', 'GBP'].includes(s?.currency) ? s.currency : 'JPY';
    period.value = s?.period && PERIOD[s.period] ? s.period : 'month';
    next.value = String(s?.next_renewal || '').slice(0, 10);
    owner.value = s?.owner === '公司' ? '公司' : '个人';
    submitBtn.textContent = s ? '保存校准' : '记下';
    msg.textContent = s ? `正在改「${s.merchant || '这份订阅'}」` : '';
  }

  const form = el('form', { class: 'dform compact', onsubmit: async (e) => {
    e.preventDefault();
    if (!service.value.trim() || amount.value === '') { msg.textContent = '先写服务名和金额'; service.focus(); return; }
    msg.textContent = '保存中…';
    const body = {
      service: service.value.trim(),
      plan: plan.value.trim(),
      amount: Number(amount.value),
      currency: currency.value,
      period: period.value,
      owner: owner.value,
    };
    if (next.value) body.next_renewal = next.value;
    if (editing?.manual && editing.manual_id != null) {
      body.id = editing.manual_id;
      if (editing.replaces_key) body.replaces_key = editing.replaces_key;
    } else if (editing) body.replaces_key = editing.sub_key || '';
    try {
      await post('/api/subscriptions/manual', body);
      toast('订阅记好了');
      refresh();
    } catch (err) { msg.textContent = err.message; }
  } },
    el('label', { class: 'fld' }, '服务名，如 Claude / Grok / Google One', service),
    el('label', { class: 'fld' }, '套餐，如 Max / SuperGrok / 30 TB', plan),
    el('label', { class: 'fld' }, '金额', amount),
    el('label', { class: 'fld' }, '币种', currency),
    el('label', { class: 'fld' }, '周期', period),
    el('label', { class: 'fld' }, '下次续费日', next),
    el('label', { class: 'fld' }, '个人 / 公司', owner),
    el('div', { class: 'fld wide' }, el('div', { class: 'card-acts' }, submitBtn, el('button', { class: 'btn quiet sm', type: 'button', onclick: () => fill(null) }, '清空'), msg)));

  const activeSubs = subs.filter((s) => !s.lapsed);
  const lapsedSubs = subs.filter((s) => s.lapsed);
  const renderSubTable = (rows) => el('div', { class: 'acct-wrap', tabindex: '0', role: 'region', 'aria-label': '订阅表' }, el('table', { class: 'acct' },
    el('thead', {}, el('tr', {}, ['商家与套餐', '金额', '上次扣费', '下次续费', '月折合', ''].map((h) => el('th', {}, h)))),
    el('tbody', {}, rows.map((s) => el('tr', { class: !s.lapsed && s.days_left != null && s.days_left <= 7 ? 'soon' : null },
      el('td', {}, s.merchant, s.product ? el('small', {}, s.product) : null,
        s.via_store ? el('small', {}, `经 ${s.via_store} 代扣`) : (s.manual ? el('small', {}, '手动登记') : null),
        s.owner ? el('small', {}, s.owner) : null,
        s.lapsed ? el('small', { class: 'warn' }, '疑似已取消') : null),
      el('td', { class: 'nowrap' }, money(s.amount, s.currency), el('small', {}, PERIOD[s.period] || '')),
      el('td', { class: 'nowrap' }, s.last_charged || '—'),
      el('td', { class: 'nowrap' }, s.next_renewal || '—', s.days_left != null && !s.lapsed ? el('small', { class: s.days_left <= 7 ? 'warn' : null }, `${left(s.days_left)}${s.estimated ? '（推算）' : ''}`) : null),
      el('td', { class: 'nowrap' }, s.monthly != null ? money(s.monthly, s.currency) : '—'),
      el('td', { class: 'nowrap' },
        el('button', { class: 'act-pill', type: 'button', onclick: () => { fill(s); form.scrollIntoView({ block: 'nearest' }); } }, '校准套餐/金额'),
        el('button', { class: 'act-pill danger', type: 'button', onclick: async (e) => {
          const btn = e.currentTarget;
          if (!await confirmDialog(`不再计入「${s.merchant || '这份订阅'}」？`, { detail: '之后不算进每月花费。', confirm: '不再计入' })) return;
          btn.disabled = true;
          try {
            await post('/api/subscriptions/mute', { sub_key: s.sub_key });
            toast('不再计入这份订阅');
            refresh();
          } catch (err) { btn.disabled = false; toast(err.message, 'error'); }
        } }, '已退订')))))));

  const nodes = [section('订阅', activeSubs.length, total ? el('span', { class: 'meta act num' }, `月折合 ${total}`) : null)];
  nodes.push(el('div', { class: 'panel-card' },
    el('p', { class: 'hint' }, '邮件里认出来的列在下面。Claude、Grok 这种，或者要把套餐和金额改准，记在这里。'),
    form));
  if (activeSubs.length) {
    nodes.push(renderSubTable(activeSubs));
  }
  if (lapsedSubs.length) {
    nodes.push(el('details', { class: 'more' }, el('summary', {}, `很久没再扣费、已不计入月费的旧记录（${lapsedSubs.length} 项）`), renderSubTable(lapsedSubs)));
  }
  if (recent.length) {
    nodes.push(el('details', { class: 'more' }, el('summary', {}, `近 60 天收据扣费明细（${recent.length} 笔）`),
      el('ul', { class: 'others' }, recent.map((r) => el('li', {}, el('p', { class: 'text' }, `${r.merchant}${r.product ? ` · ${r.product}` : ''}：${money(r.amount, r.currency)}`),
        el('p', { class: 'meta' }, el('span', {}, r.charged_on), el('span', {}, { subscription: '订阅', one_time: '单次', refund: '退款', trial: '试用', renewal_notice: '提醒' }[r.kind])))))));
  }
  return nodes;
}
