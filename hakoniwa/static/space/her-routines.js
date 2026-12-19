// 设置里「她定期做的事」（计划阶段 4.3）：程序写死的那几样（早报、摆台面……）和她替你建的例行列在一起，
// 每样一行：做什么、什么时候、开关；她建的还能改时间、删掉。数据来自 GET /api/routines（hakoniwa/routines.py）。
// 一行一件事、不套卡片，开关用系统的 switch（和设置里其它开关一样）。
import { el, api, toast } from '../lib.js';

const post = (path, body) => api(path, { method: 'POST', body: JSON.stringify(body || {}), headers: { 'Content-Type': 'application/json' } });

function toggle(label, on, onChange) {
  return el('input', { type: 'checkbox', role: 'switch', class: 'ui-switch', 'aria-label': `${label}：${on ? '开着' : '停了'}`, checked: on, onchange: onChange });
}

function builtinRow(b, reload) {
  return el('li', { class: 'sp-rt-row', 'data-job': b.job },
    el('div', { class: 'sp-rt-main' },
      el('span', { class: 'sp-rt-name' }, b.label),
      el('span', { class: 'sp-rt-sub' }, `${b.when} · 箱庭自带的`)),
    toggle(b.label, b.enabled, async (e) => {
      try { await post(`/api/routines/builtin/${encodeURIComponent(b.job)}`, { enabled: e.target.checked }); toast(e.target.checked ? `「${b.label}」开了` : `「${b.label}」停了`); }
      catch (err) { e.target.checked = !e.target.checked; toast(err?.message || '没改成'); }
      reload();
    }));
}

function mineRow(r, reload) {
  const val = (r.times || []).join('、');
  const timesInput = el('input', {
    type: 'text',
    class: 'sp-rt-times',
    value: val,
    size: String(Math.max(12, val.length + 4)),
    'aria-label': `「${r.title}」的时间`,
    inputmode: 'numeric',
  });
  let saving = false;
  let lastSaved = val;
  const save = async () => {
    const raw = timesInput.value.trim();
    if (saving || raw === lastSaved) return;
    saving = true;
    const times = raw.split(/[、,，\s]+/).filter(Boolean);
    try {
      await post(`/api/routines/${r.id}`, { times });
      lastSaved = raw;
      toast('时间改好了');
      reload();
    } catch (err) {
      toast(err?.message || '没改成');
    } finally {
      saving = false;
    }
  };
  timesInput.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); timesInput.blur(); void save(); } });
  timesInput.addEventListener('change', () => void save());
  return el('li', { class: 'sp-rt-row', 'data-id': String(r.id) },
    el('div', { class: 'sp-rt-main' },
      el('span', { class: 'sp-rt-name' }, r.title),
      el('span', { class: 'sp-rt-sub sp-rt-sub-edit' },
        el('span', {}, r.weekdays.length ? r.when.split(' ')[0] : '每天'),
        timesInput,
        r.last_run_at ? el('span', { class: 'sp-rt-last num' }, `上次 ${r.last_run_at.slice(5, 16).replace('T', ' ')}`) : null)),
    el('div', { class: 'sp-rt-acts' },
      el('button', { type: 'button', class: 'btn quiet sp-rt-del', 'aria-label': `删掉「${r.title}」`, onclick: async () => {
        try { await api(`/api/routines/${r.id}`, { method: 'DELETE' }); toast(`删掉了「${r.title}」`); reload(); }
        catch (err) { toast(err?.message || '没删掉'); }
      } }, '删掉'),
      toggle(r.title, r.enabled, async (e) => {
        try { await post(`/api/routines/${r.id}`, { enabled: e.target.checked }); }
        catch (err) { e.target.checked = !e.target.checked; toast(err?.message || '没改成'); }
        reload();
      })));
}

export function renderHerRoutines({ loadImpl = () => api('/api/routines') } = {}) {
  const mineList = el('ul', { class: 'sp-rt-list' });
  const builtinList = el('ul', { class: 'sp-rt-list' });
  const mineNote = el('p', { class: 'hint' });
  const root = el('div', { class: 'sp-rt' },
    el('h2', {}, '定时任务'),
    el('h3', { class: 'sp-rt-h' }, '自定义任务'),
    mineList, mineNote,
    el('h3', { class: 'sp-rt-h' }, '系统内置'),
    builtinList,
    el('p', { class: 'hint' }, '在对话里说一句「每天早上八点帮我看一眼煤炉的新订单」就能建一条。'));
  const reload = async () => {
    try {
      const { mine = [], builtin = [] } = await loadImpl();
      mineList.replaceChildren(...mine.map((r) => mineRow(r, reload)));
      mineNote.textContent = mine.length ? '' : '还没有。';
      builtinList.replaceChildren(...builtin.map((b) => builtinRow(b, reload)));
    } catch (err) {
      mineNote.textContent = `读不到：${err?.message || '网络断了'}`;
    }
  };
  reload();
  return root;
}
